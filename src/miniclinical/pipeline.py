"""Run every step in order and publish only if the row counts add up and the self-audit passes."""
import csv
import io
import json
import os
import tempfile
from pathlib import Path

import duckdb

from . import ingest, normalize, privacy

TABLES = tuple(ingest.COLUMNS)
OUTPUTS = ("clinical.duckdb", "removed_rows.csv", "report.json", "report.md")


class ReconciliationError(Exception):
    """Rows went missing without a reason being recorded."""


def reconcile(con):
    """For each file: rows in = rows kept + rows removed."""
    result = {}
    for table in TABLES:
        def one(sql):
            return con.execute(sql).fetchone()[0]
        removed = dict(con.execute(
            "SELECT rule, count(*) FROM removed WHERE file = ? GROUP BY 1 ORDER BY 1", [table]).fetchall())
        rows = {"in": one(f"SELECT count(*) FROM raw_{table}") + removed.get("UNREADABLE_LINE", 0),
                "kept": one(f"SELECT count(*) FROM out.{table}"), "removed": sum(removed.values())}
        if rows["in"] != rows["kept"] + rows["removed"]:
            raise ReconciliationError(f"{table}: {rows}")
        result[table] = {"rows": rows, "removed": removed}
    return result


def as_markdown(report):
    lines = ["# What the pipeline did", "", "| File | Rows in | Kept | Removed |", "|---|---:|---:|---:|"]
    for table in TABLES:
        r = report["files"][table]["rows"]
        lines.append(f"| {table} | {r['in']:,} | {r['kept']:,} | {r['removed']:,} |")
    lines += ["", "| File | Rule | Rows | What we did |", "|---|---|---:|---|"]
    for table in TABLES:
        entry = report["files"][table]
        for rule, rows in [*entry["removed"].items(), *entry["changed_or_flagged"].items()]:
            if rows:
                lines.append(f"| {table} | {rule} | {rows:,} | {normalize.RULES[rule]} |")
    a = report["self_audit"]
    lines += ["", f"Self-audit passed: {a['identifiers']:,} original identifiers were searched for in "
                  f"{a['columns']} text columns and the reports. None were found.", ""]
    return "\n".join(lines)


def removed_as_csv(con):
    """File, line and reason only. No patient ID, because line + made-up ID would link the two."""
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(["file", "line", "rule", "reason"])
    for file, line, rule in con.execute("SELECT * FROM removed ORDER BY file, line").fetchall():
        writer.writerow([file, line, rule, normalize.RULES[rule]])
    return text.getvalue()


def run(data, output, key_file=None, say=print):
    """Build the private dataset. Raw data only ever sits in a temporary folder that is deleted."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    key = privacy.load_key(key_file)
    # The new database is built beside the old one and swapped in only when everything has passed.
    with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory(dir=output) as staging:
        con = duckdb.connect(str(Path(scratch) / "work.duckdb"))
        try:
            con.execute("SET TimeZone = 'UTC'")
            con.execute(f"ATTACH '{str(Path(staging) / OUTPUTS[0]).replace(chr(39), chr(39) * 2)}' AS out")
            say("1/5 Loading the four files")
            ingest.load(con, data)
            say("2/5 Cleaning")
            counts = normalize.normalize(con)
            say("3/5 Replacing identities and shifting dates")
            privacy.register(con, key)
            counts["observations"].update(privacy.publish(con))
            say("4/5 Checking that every row is accounted for")
            files = reconcile(con)
            for table in TABLES:
                files[table]["changed_or_flagged"] = counts[table]
            say("5/5 Self-audit: searching the output for real identities")
            removed = removed_as_csv(con)
            report = {"files": files}
            report["self_audit"] = privacy.audit(con, [("removed_rows.csv", removed), ("report", json.dumps(report))])
            con.execute("DETACH out")
        finally:
            con.close()
        for name, text in zip(OUTPUTS[1:], (removed, json.dumps(report, indent=2), as_markdown(report))):
            (Path(staging) / name).write_text(text, encoding="utf-8")
        for name in OUTPUTS:
            os.replace(Path(staging) / name, output / name)
    return report
