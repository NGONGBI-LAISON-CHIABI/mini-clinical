"""Load the four CSV files exactly as written, and log lines that cannot be read."""
import csv
from pathlib import Path

COLUMNS = {
    "patients": ["Id", "BIRTHDATE", "DEATHDATE", "SSN", "DRIVERS", "PASSPORT", "FIRST", "LAST",
                 "MAIDEN", "GENDER", "ADDRESS"],
    "conditions": ["START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"],
    "medications": ["START", "STOP", "PATIENT", "PAYER", "ENCOUNTER", "CODE", "DESCRIPTION",
                    "DISPENSES", "REASONCODE"],
    "observations": ["DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"],
}


class InputError(Exception):
    """The data folder cannot be used at all."""


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def read_header(path):
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return [name.strip() for name in next(csv.reader(handle), [])]


def check_folder(folder):
    """Return {table: header}. Fail early, with every problem listed."""
    folder, problems, headers = Path(folder), [], {}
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


def load(con, folder):
    """Create raw_<table> with every value as trimmed text and blanks as NULL.

    src_line is the line number in the CSV file. It assumes no value contains a line break.
    """
    con.execute("CREATE TABLE removed (file VARCHAR, line BIGINT, rule VARCHAR)")
    for table, header in check_folder(folder).items():
        types = "{" + ", ".join("'" + c.replace("'", "''") + "': 'VARCHAR'" for c in header) + "}"
        con.execute("DROP TABLE IF EXISTS bad_lines; DROP TABLE IF EXISTS bad_scans")
        con.execute(
            f"""CREATE TABLE loading AS SELECT row_number() OVER () AS n, * FROM read_csv(?,
                  columns = {types}, header = true, delim = ',', quote = '"', escape = '"',
                  auto_detect = false, store_rejects = true,
                  rejects_table = 'bad_lines', rejects_scan = 'bad_scans')""",
            [str(Path(folder) / f"{table}.csv")])
        con.execute("INSERT INTO removed SELECT DISTINCT ?, line, 'UNREADABLE_LINE' FROM bad_lines", [table])
        # Unreadable lines are skipped by the reader, so add them back when numbering the good ones.
        con.execute(
            """CREATE OR REPLACE TABLE skipped AS
               SELECT line - 1 - row_number() OVER (ORDER BY line) AS good_before
               FROM (SELECT DISTINCT line FROM bad_lines)""")
        cleaned = ", ".join(f"nullif(trim({quote(c)}), '') AS {quote(c)}" for c in header)
        con.execute(
            f"""CREATE TABLE raw_{table} AS
                SELECT n + 1 + (SELECT count(*) FROM skipped WHERE good_before < n) AS src_line, {cleaned}
                FROM loading""")
        con.execute("DROP TABLE loading")
