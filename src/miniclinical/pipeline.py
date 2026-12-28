"""Run every step in order and publish only if the row counts add up and the self-audit passes."""

import csv
import io
import json
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb

from . import ingest, normalize, privacy
from .database import DATABASE_NAME, Connection, fetch_value
from .rules import RULES

TABLES = tuple(ingest.COLUMNS)
OUTPUTS = (DATABASE_NAME, "removed_rows.csv", "report.json", "report.md")

Report = dict[str, Any]


class ReconciliationError(Exception):
    """Rows went missing without a reason being recorded."""


def reconcile(con: Connection, rows_seen: dict[str, int]) -> dict[str, dict[str, Any]]:
    """Check for each file that rows in = rows kept + rows removed.

    Rows in were counted while reading the original file, so rows lost at any later step are noticed.
    """
    result = {}
    for table in TABLES:
        removed = dict(
            con.execute("SELECT rule, count(*) FROM removed WHERE file = ? GROUP BY 1 ORDER BY 1", [table]).fetchall()
        )
        rows = {
            "in": rows_seen[table],
            "kept": fetch_value(con, f"SELECT count(*) FROM out.{table}"),
            "removed": sum(removed.values()),
        }
        if rows["in"] != rows["kept"] + rows["removed"]:
            raise ReconciliationError(f"{table}: {rows}")
        result[table] = {"rows": rows, "removed": removed}
    return result


def removed_as_csv(con: Connection) -> str:
    """File, line and reason only. No patient ID, because line + made-up ID would link the two."""
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(["file", "line", "rule", "reason"])
    for file, line, rule in con.execute("SELECT * FROM removed ORDER BY file, line").fetchall():
        writer.writerow([file, line, rule, RULES[rule]])
    return text.getvalue()


def as_markdown(report: Report) -> str:
    """Write the report as tables for people to read."""
    lines = ["# What the pipeline did", "", "| File | Rows in | Kept | Removed |", "|---|---:|---:|---:|"]
    for table, entry in report["files"].items():
        rows = entry["rows"]
        lines.append(f"| {table} | {rows['in']:,} | {rows['kept']:,} | {rows['removed']:,} |")
    lines += ["", "| File | Rule | Rows | What we did |", "|---|---|---:|---|"]
    for table, entry in report["files"].items():
        for rule, count in [*entry["removed"].items(), *entry["changed_or_flagged"].items()]:
            if count:
                lines.append(f"| {table} | {rule} | {count:,} | {RULES[rule]} |")
    audit = report["self_audit"]
    lines += [
        "",
        f"Self-audit passed: {audit['identifiers']:,} original identifiers were searched for in "
        f"{audit['columns']} text columns and the reports. None were found.",
        "",
    ]
    return "\n".join(lines)


def build(con: Connection, data: Path, scratch: Path, key: bytes, say: Callable[[str], object]) -> tuple[Report, str]:
    """Fill the attached database 'out'. Return the report and the list of removed rows."""
    say("1/5 Loading the four files")
    rows_seen = ingest.load(con, data, scratch)
    say("2/5 Cleaning")
    changed = normalize.normalize(con)
    say("3/5 Replacing identities and shifting dates")
    privacy.register(con, key)
    changed["observations"] |= privacy.publish(con)
    say("4/5 Checking that every row is accounted for")
    files = reconcile(con, rows_seen)
    for table in TABLES:
        files[table]["changed_or_flagged"] = changed[table]
    say("5/5 Self-audit: searching the output for real identities")
    removed = removed_as_csv(con)
    audit = privacy.audit(con, [("removed_rows.csv", removed), ("report", json.dumps(files))])
    return {"files": files, "self_audit": audit}, removed


def run(
    data: str | Path,
    output: str | Path,
    key_file: str | Path | None = None,
    say: Callable[[str], object] = print,
) -> Report:
    """Build the private dataset and return the report.

    Raw data only ever sits in a temporary folder that is deleted. The new files are made beside the old
    ones and swapped in only when every check has passed.
    """
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    key = privacy.load_key(key_file)
    with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory(dir=output) as staging:
        database = str(Path(staging) / DATABASE_NAME).replace("'", "''")
        with duckdb.connect(str(Path(scratch) / "work.duckdb")) as con:
            con.execute("SET TimeZone = 'UTC'")
            con.execute(f"ATTACH '{database}' AS out")
            report, removed = build(con, Path(data), Path(scratch), key, say)
            con.execute("DETACH out")
        texts = {
            "removed_rows.csv": removed,
            "report.json": json.dumps(report, indent=2),
            "report.md": as_markdown(report),
        }
        for name, text in texts.items():
            (Path(staging) / name).write_text(text, encoding="utf-8")
        for name in OUTPUTS:
            (Path(staging) / name).replace(output / name)
    return report
