"""Load the four CSV files exactly as written, and log every line that cannot be read.

Each file is first copied line by line to a temporary file that DuckDB can load without guessing.
The copy puts the original line number in front of every row, and leaves out only lines that are logged.
Counting rows here, not in DuckDB, gives the pipeline an independent number to reconcile against.
"""

import csv
import io
from collections import deque
from collections.abc import Iterator
from itertools import islice
from pathlib import Path
from typing import BinaryIO

from .database import Connection

COLUMNS = {
    "patients": [
        "Id",
        "BIRTHDATE",
        "DEATHDATE",
        "SSN",
        "DRIVERS",
        "PASSPORT",
        "FIRST",
        "LAST",
        "MAIDEN",
        "GENDER",
        "ADDRESS",
    ],
    "conditions": ["START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"],
    "medications": ["START", "STOP", "PATIENT", "PAYER", "ENCOUNTER", "CODE", "DESCRIPTION", "DISPENSES", "REASONCODE"],
    "observations": ["DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"],
}
LONGEST_RECORD = 20  # a quoted value may contain line breaks, but only over this many lines
MAX_LINE_BYTES = 16_000_000
csv.field_size_limit(MAX_LINE_BYTES)


class InputError(Exception):
    """The data folder cannot be used at all."""


def quote(name: str) -> str:
    """Quote a column name for use in SQL."""
    return '"' + name.replace('"', '""') + '"'


def read_header(path: Path) -> list[str]:
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return [name.strip() for name in next(csv.reader(handle), [])]


def check_folder(folder: Path) -> dict[str, list[str]]:
    """Return {table: header}. Fail early, with every problem listed."""
    problems, headers = [], {}
    for table, needed in COLUMNS.items():
        path = folder / f"{table}.csv"
        if not path.is_file():
            problems.append(f"{table}.csv is missing")
            continue
        headers[table] = read_header(path)
        missing = [c for c in needed if c not in headers[table]]
        if missing:
            problems.append(f"{table}.csv has no column {', '.join(missing)}")
        if len(set(headers[table])) != len(headers[table]):
            problems.append(f"{table}.csv repeats a column name")
    if problems:
        raise InputError("Cannot use this data folder: " + "; ".join(problems))
    return headers


def parse_record(lines: list[bytes], width: int) -> list[str] | None:
    """Read lines as one CSV record. None if they are not exactly one record of the right width."""
    try:
        records = list(csv.reader(io.StringIO(b"".join(lines).decode(), newline=""), strict=True))
    except (csv.Error, UnicodeDecodeError):
        return None
    return records[0] if len(records) == 1 and len(records[0]) == width else None


def as_csv(record: list[str]) -> bytes:
    """Write a record as one CSV line, with any line breaks inside values turned into spaces."""
    text = io.StringIO()
    csv.writer(text, lineterminator="\n").writerow([" ".join(value.splitlines()) for value in record])
    return text.getvalue().encode()


def is_plain(line: bytes, width: int) -> bool:
    """True for the usual line: no quotes, the right number of commas, and valid UTF-8."""
    if b'"' in line or b"\0" in line or line.count(b",") != width - 1:
        return False
    try:
        line.decode()
    except UnicodeDecodeError:
        return False
    return True


def read_records(reader: BinaryIO, width: int) -> Iterator[tuple[int, bytes | None]]:
    """Yield (line number, clean CSV line) for every record, or (line number, None) if it cannot be read.

    An unclosed quote costs only its own line. A normal CSV reader would swallow the rows after it.
    Blank lines hold no data and are skipped.
    """
    ahead: deque[bytes] = deque()  # lines read while looking for the end of a quoted value
    number = 1  # the header, which the caller has already read
    while line := (ahead.popleft() if ahead else reader.readline()):
        number += 1
        line = line.rstrip(b"\r\n")
        if not line.strip():
            continue
        if is_plain(line, width):
            yield number, line + b"\n"
            continue
        record, extra_lines = parse_record([line], width), 0
        if record is None and b'"' in line:
            ahead.extend(islice(reader, LONGEST_RECORD - len(ahead)))
            record, extra_lines = parse_across_lines(line, list(ahead), width)
        yield number, None if record is None else as_csv(record)
        for _ in range(extra_lines):
            ahead.popleft()
        number += extra_lines


def parse_across_lines(line: bytes, following: list[bytes], width: int) -> tuple[list[str] | None, int]:
    """Read a record whose quoted value contains line breaks. Return it and how many extra lines it used."""
    for extra_lines in range(1, len(following) + 1):
        record = parse_record([line + b"\n", *following[:extra_lines]], width)
        if record is not None:
            return record, extra_lines
    return None, 0


def copy_readable(source: Path, target: Path, width: int) -> tuple[int, list[int]]:
    """Copy readable records with their line numbers. Return (records seen, unreadable line numbers)."""
    seen, unreadable = 0, []
    with source.open("rb") as reader, target.open("wb") as writer:
        reader.readline()
        for number, record in read_records(reader, width):
            seen += 1
            if record is None:
                unreadable.append(number)
            else:
                writer.write(b"%d,%b" % (number, record))
    return seen, unreadable


def load(con: Connection, folder: str | Path, scratch: str | Path) -> dict[str, int]:
    """Create raw_<table> with every value as trimmed text and blanks as NULL. Return rows seen per file.

    The column src_line is the line number in the original CSV file.
    """
    folder, rows_seen = Path(folder), {}
    con.execute("CREATE TABLE removed (file VARCHAR, line BIGINT, rule VARCHAR)")
    for table, header in check_folder(folder).items():
        copy = Path(scratch) / f"{table}.csv"
        rows_seen[table], unreadable = copy_readable(folder / f"{table}.csv", copy, len(header))
        if unreadable:
            con.execute("INSERT INTO removed SELECT ?, unnest(?::BIGINT[]), 'UNREADABLE_LINE'", [table, unreadable])
        types = ", ".join(["'src_line': 'BIGINT'"] + ["'" + c.replace("'", "''") + "': 'VARCHAR'" for c in header])
        cleaned = ", ".join(f"nullif(trim({quote(c)}), '') AS {quote(c)}" for c in header)
        con.execute(
            f"""CREATE TABLE raw_{table} AS SELECT src_line, {cleaned} FROM read_csv(?,
                  columns = {{{types}}}, header = false, delim = ',', quote = '"', escape = '"',
                  auto_detect = false, max_line_size = {MAX_LINE_BYTES})""",
            [str(copy)],
        )
        copy.unlink()
    return rows_seen
