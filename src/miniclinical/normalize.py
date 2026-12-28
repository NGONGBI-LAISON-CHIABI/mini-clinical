"""Cleaning rules. Every removed row goes to the 'removed' table; every change is counted."""

from .database import Connection, fetch_row, fetch_value
from .drugs import generic_name
from .reference import load_reference, read_reference
from .units import Counts, standardize_units

# One LOINC code used for two different tests: keep the description as written.
TWO_MEANINGS = ("5767-9",)


def add_macros(con: Connection) -> None:
    """Add to_day(text) and full_years(birth, day) to the database connection."""
    # "Use the calendar dates as written": take the date part and never convert time zones.
    con.execute(
        r"""CREATE MACRO to_day(x) AS CASE WHEN regexp_full_match(x,
              '\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?')
            THEN TRY_CAST(x[1:10] AS DATE) END"""
    )
    # Birthdays, not just years. Someone born on 29 February turns a year older on 1 March.
    con.execute(
        """CREATE MACRO full_years(birth, day) AS year(day) - year(birth)
             - CASE WHEN strftime(day, '%m%d') < strftime(birth, '%m%d') THEN 1 ELSE 0 END"""
    )


def clean_patients(con: Connection) -> Counts:
    """Create ok_patients: one row per patient ID, with checked birth and death dates."""
    con.execute(
        f"""CREATE TABLE checked_patients AS SELECT * REPLACE (lower(Id) AS Id),
              to_day(BIRTHDATE) AS b, to_day(DEATHDATE) AS d,
              row_number() OVER (PARTITION BY {all_columns(con, "raw_patients")} ORDER BY src_line) AS copy
            FROM raw_patients"""
    )
    con.execute(
        """CREATE TABLE verdict AS SELECT src_line, CASE
             WHEN Id IS NULL THEN 'MISSING_PATIENT_ID'
             WHEN copy > 1 THEN 'EXACT_REPEAT'
             WHEN row_number() OVER (PARTITION BY Id ORDER BY src_line) > 1 THEN 'CONFLICTING_PATIENT_ID'
             END AS rule FROM checked_patients"""
    )
    con.execute("INSERT INTO removed SELECT 'patients', src_line, rule FROM verdict WHERE rule IS NOT NULL")
    con.execute(
        """CREATE TABLE ok_patients AS SELECT * EXCLUDE (b, d, copy, rule),
             CASE WHEN b <= current_date THEN b END AS birth,
             CASE WHEN d <= current_date AND (b IS NULL OR d >= b) THEN d END AS death
           FROM checked_patients JOIN verdict USING (src_line) WHERE rule IS NULL"""
    )
    bad_birth, bad_death = fetch_row(
        con,
        """SELECT count(*) FILTER (birth IS NULL), count(*) FILTER (DEATHDATE IS NOT NULL AND death IS NULL)
           FROM ok_patients""",
    )
    con.execute("DROP TABLE verdict; DROP TABLE checked_patients")
    return {"BAD_BIRTH_DATE": bad_birth, "BAD_DEATH_DATE": bad_death}


def all_columns(con: Connection, table: str, prefix: str = "") -> str:
    """List the original columns, for finding rows that are equal in every one of them."""
    names = [r[0] for r in con.execute(f"DESCRIBE {table}").fetchall() if r[0] != "src_line"]
    return ", ".join(prefix + '"' + n.replace('"', '""') + '"' for n in names)


def clean_events(con: Connection, table: str, extra_rules: str = "") -> Counts:
    """Create ok_<table>, using the rules shared by conditions, medications and observations.

    A removed row is logged under the first rule it breaks.
    """
    date = "DATE" if table == "observations" else "START"
    con.execute(
        f"""CREATE TABLE checked AS
            SELECT r.* REPLACE (lower(PATIENT) AS PATIENT), to_day(r."{date}") AS day, p.birth, p.death,
                   p.Id IS NOT NULL AS known,
                   row_number() OVER (PARTITION BY {all_columns(con, "raw_" + table, "r.")}
                                      ORDER BY r.src_line) AS copy
            FROM raw_{table} r LEFT JOIN ok_patients p ON p.Id = lower(r.PATIENT)"""
    )
    con.execute(
        f"""CREATE TABLE verdict AS SELECT src_line, CASE
              WHEN PATIENT IS NULL THEN 'MISSING_PATIENT_ID'
              WHEN copy > 1 THEN 'EXACT_REPEAT'
              WHEN NOT known THEN 'UNKNOWN_PATIENT'
              WHEN CODE IS NULL THEN 'MISSING_CODE'
              WHEN "{date}" IS NULL THEN 'MISSING_DATE'
              WHEN day IS NULL THEN 'IMPOSSIBLE_DATE'
              WHEN day > current_date THEN 'FUTURE_DATE'
              WHEN day < birth THEN 'BEFORE_BIRTH'
              {extra_rules} END AS rule FROM checked"""
    )
    con.execute(f"INSERT INTO removed SELECT '{table}', src_line, rule FROM verdict WHERE rule IS NOT NULL")
    con.execute(
        f"""CREATE TABLE ok_{table} AS SELECT * EXCLUDE (known, copy, rule), full_years(birth, day) AS age
            FROM checked JOIN verdict USING (src_line) WHERE rule IS NULL"""
    )
    con.execute("DROP TABLE checked; DROP TABLE verdict")
    after, blank, timed = fetch_row(
        con,
        f"""SELECT count(*) FILTER (day > death), count(*) FILTER (ENCOUNTER IS NULL),
                   count(*) FILTER (length("{date}") > 10) FROM ok_{table}""",
    )
    return {"AFTER_DEATH": after, "BLANK_VISIT": blank, "TIME_REMOVED": timed}


def add_stop_day(con: Connection, table: str) -> Counts:
    """Add the stop date, left blank if it is unusable or before the start."""
    con.execute(f"ALTER TABLE ok_{table} ADD COLUMN stop_day DATE")
    con.execute(f"UPDATE ok_{table} SET stop_day = to_day(STOP) WHERE to_day(STOP) >= day")
    bad = fetch_value(con, f"SELECT count(*) FROM ok_{table} WHERE STOP IS NOT NULL AND stop_day IS NULL")
    return {"BAD_STOP_DATE": bad}


def add_standard_name(con: Connection, table: str) -> Counts:
    """Give each code its most common description, except codes that mean two tests."""
    con.execute(
        f"""CREATE TABLE names AS SELECT CODE, DESCRIPTION AS best FROM
              (SELECT CODE, DESCRIPTION, count(*) AS n FROM ok_{table} WHERE DESCRIPTION IS NOT NULL GROUP BY ALL)
            QUALIFY row_number() OVER (PARTITION BY CODE ORDER BY n DESC, DESCRIPTION) = 1"""
    )
    con.execute(f"ALTER TABLE ok_{table} ADD COLUMN name VARCHAR")
    keep = ", ".join(f"'{c}'" for c in TWO_MEANINGS)
    con.execute(
        f"""UPDATE ok_{table} t SET name = CASE WHEN t.CODE IN ({keep}) THEN DESCRIPTION ELSE best END
            FROM names WHERE names.CODE = t.CODE"""
    )
    con.execute("DROP TABLE names")
    changed = fetch_value(con, f"SELECT count(*) FROM ok_{table} WHERE name IS DISTINCT FROM DESCRIPTION")
    return {"NAME_STANDARDIZED": changed}


def add_generic_names(con: Connection) -> Counts:
    """Add the generic drug name, worked out once per distinct product description."""
    brands = {r["brand"]: r["generic"] for r in read_reference("brand_names")}
    found = [d for (d,) in con.execute("SELECT DISTINCT DESCRIPTION FROM ok_medications").fetchall()]
    con.execute("CREATE TABLE generic (DESCRIPTION VARCHAR, generic_name VARCHAR)")
    if found:
        con.executemany("INSERT INTO generic VALUES (?, ?)", [[d, generic_name(d, brands)] for d in found])
    con.execute("ALTER TABLE ok_medications ADD COLUMN generic_name VARCHAR")
    con.execute(
        "UPDATE ok_medications m SET generic_name = g.generic_name FROM generic g WHERE g.DESCRIPTION = m.DESCRIPTION"
    )
    changed = fetch_value(con, "SELECT count(*) FROM ok_medications WHERE generic_name IS DISTINCT FROM DESCRIPTION")
    return {"DRUG_NAME_STANDARDIZED": changed}


def clean_observations(con: Connection) -> Counts:
    """Create ok_observations: checked results, each with a standard unit and name."""
    # A number for a known lab test is a result, even if TYPE is blank or wrongly says text.
    number = """(lower(TYPE) = 'numeric' OR (TRY_CAST(VALUE AS DOUBLE) IS NOT NULL
                 AND (TYPE IS NULL OR CODE IN (SELECT code FROM ref_lab_units))))"""
    counts = clean_events(
        con,
        "observations",
        extra_rules=f"""
              WHEN VALUE IS NULL THEN 'MISSING_VALUE'
              WHEN {number} AND NOT coalesce(isfinite(TRY_CAST(VALUE AS DOUBLE)), false) THEN 'NOT_A_NUMBER'""",
    )
    con.execute("ALTER TABLE ok_observations ADD COLUMN is_number BOOLEAN")
    con.execute(f"UPDATE ok_observations SET is_number = coalesce({number}, false)")
    return counts | standardize_units(con) | add_standard_name(con, "observations")


def normalize(con: Connection) -> dict[str, Counts]:
    """Create ok_<table> for all four files. Return {table: {rule: rows changed or flagged}}."""
    load_reference(con)
    add_macros(con)
    return {
        "patients": clean_patients(con),
        "conditions": clean_events(con, "conditions")
        | add_stop_day(con, "conditions")
        | add_standard_name(con, "conditions"),
        "medications": clean_events(con, "medications") | add_stop_day(con, "medications") | add_generic_names(con),
        "observations": clean_observations(con),
    }
