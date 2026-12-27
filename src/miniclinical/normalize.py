"""Cleaning rules. Every removed row goes to the 'removed' table; every change is counted."""
import csv
from importlib.resources import files

from .drugs import generic_name

REFERENCE = files("miniclinical") / "reference"

# One LOINC code used for two different tests: keep the description as written.
TWO_MEANINGS = ("5767-9",)

RULES = {
    "UNREADABLE_LINE": "Removed: the line does not have the right number of columns or is not valid text",
    "MISSING_PATIENT_ID": "Removed: there is no patient ID, so the row cannot be linked",
    "EXACT_REPEAT": "Removed: every column equals an earlier row",
    "CONFLICTING_PATIENT_ID": "Removed: the same patient ID appears again with different details; first row kept",
    "UNKNOWN_PATIENT": "Removed: the patient is not in patients.csv",
    "MISSING_CODE": "Removed: there is no code, so we cannot tell what was recorded",
    "MISSING_DATE": "Removed: there is no date, so before and after cannot be decided",
    "IMPOSSIBLE_DATE": "Removed: the date does not exist or is not in a known format",
    "FUTURE_DATE": "Removed: the date is after the day the pipeline ran",
    "BEFORE_BIRTH": "Removed: the date is before the patient was born",
    "MISSING_VALUE": "Removed: the result is blank",
    "NOT_A_NUMBER": "Removed: the result should be a number but is not",
    "MISSING_UNIT": "Removed: a numeric result has no unit and guessing would be unsafe",
    "UNKNOWN_UNIT": "Removed: the unit is wrong for this test and no conversion is known",
    "IMPLAUSIBLE_VALUE": "Removed: the value is not possible in the stated unit",
    "UNIT_SPELLING": "Changed: another spelling of the same unit",
    "UNIT_CONVERTED": "Changed: value converted to the standard unit",
    "UNIT_LABEL_CORRECTED": "Changed: the size of the value, or the test's definition, shows the unit label is wrong",
    "UNIT_GUESSED_FROM_DATA": "Changed: test not in our reference list; most common unit in this folder used as standard",
    "NULL_WORD_AS_BLANK": "Changed: the word 'null' as a unit is treated as blank",
    "TIME_REMOVED": "Changed: timestamp cut to its calendar date, with no time zone conversion",
    "DRUG_NAME_STANDARDIZED": "Changed: product description replaced by its generic name",
    "NAME_STANDARDIZED": "Changed: several descriptions for one code replaced by the most common one",
    "RARE_TEXT_WITHHELD": "Changed: text shared by fewer than 10 patients hidden (heart tracings, notes)",
    "BAD_BIRTH_DATE": "Kept: birth date unusable, so age is blank and age questions skip this patient",
    "BAD_DEATH_DATE": "Kept: death date unusable, so it is blank",
    "BAD_STOP_DATE": "Kept: stop date unusable or before the start, so it is blank",
    "AFTER_DEATH": "Kept: dated after the recorded death, as death certificates normally are",
    "SUSPICIOUS_VALUE": "Kept and marked: unusual value whose true unit cannot be proven",
    "BLANK_VISIT": "Kept: no visit ID, which is not needed for any question",
}


def read_reference(name):
    with (REFERENCE / name).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def load_reference(con):
    for name in ("unit_synonyms", "unit_conversions", "plausible_values", "lab_units"):
        rows = read_reference(name + ".csv")
        columns = list(rows[0])
        con.execute(f"CREATE TABLE ref_{name} ({', '.join(c + ' VARCHAR' for c in columns)})")
        con.executemany(f"INSERT INTO ref_{name} VALUES ({', '.join('?' * len(columns))})",
                        [[r[c] or None for c in columns] for r in rows])


def add_macros(con):
    # "Use the calendar dates as written": take the date part and never convert time zones.
    con.execute(
        r"""CREATE MACRO to_day(x) AS CASE WHEN regexp_full_match(x,
              '\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?')
            THEN TRY_CAST(x[1:10] AS DATE) END""")
    # Birthdays, not just years. Someone born on 29 February turns a year older on 1 March.
    con.execute(
        """CREATE MACRO full_years(birth, day) AS year(day) - year(birth)
             - CASE WHEN strftime(day, '%m%d') < strftime(birth, '%m%d') THEN 1 ELSE 0 END""")


def clean_patients(con, counts):
    con.execute(
        f"""CREATE TABLE checked_patients AS SELECT * REPLACE (lower(Id) AS Id),
              to_day(BIRTHDATE) AS b, to_day(DEATHDATE) AS d,
              row_number() OVER (PARTITION BY {all_columns(con, 'raw_patients')} ORDER BY src_line) AS copy
            FROM raw_patients""")
    con.execute(
        """CREATE TABLE verdict AS SELECT src_line, CASE
             WHEN Id IS NULL THEN 'MISSING_PATIENT_ID'
             WHEN copy > 1 THEN 'EXACT_REPEAT'
             WHEN row_number() OVER (PARTITION BY Id ORDER BY src_line) > 1 THEN 'CONFLICTING_PATIENT_ID'
             END AS rule FROM checked_patients""")
    con.execute("INSERT INTO removed SELECT 'patients', src_line, rule FROM verdict WHERE rule IS NOT NULL")
    con.execute(
        """CREATE TABLE ok_patients AS SELECT * EXCLUDE (b, d, copy, rule),
             CASE WHEN b <= current_date THEN b END AS birth,
             CASE WHEN d <= current_date AND (b IS NULL OR d >= b) THEN d END AS death
           FROM checked_patients JOIN verdict USING (src_line) WHERE rule IS NULL""")
    bad_birth, bad_death = con.execute(
        """SELECT count(*) FILTER (birth IS NULL), count(*) FILTER (DEATHDATE IS NOT NULL AND death IS NULL)
           FROM ok_patients""").fetchone()
    counts["patients"] = {"BAD_BIRTH_DATE": bad_birth, "BAD_DEATH_DATE": bad_death}
    con.execute("DROP TABLE verdict; DROP TABLE checked_patients")


def all_columns(con, table, prefix=""):
    names = [r[0] for r in con.execute(f"DESCRIBE {table}").fetchall() if r[0] != "src_line"]
    return ", ".join(prefix + '"' + n.replace('"', '""') + '"' for n in names)


def clean_events(con, table, counts, extra_rules=""):
    """Rules shared by conditions, medications and observations. A row is logged under the first rule it breaks."""
    date = "DATE" if table == "observations" else "START"
    con.execute(
        f"""CREATE TABLE checked AS
            SELECT r.* REPLACE (lower(PATIENT) AS PATIENT), to_day(r."{date}") AS day, p.birth, p.death,
                   p.Id IS NOT NULL AS known,
                   row_number() OVER (PARTITION BY {all_columns(con, 'raw_' + table, 'r.')}
                                      ORDER BY r.src_line) AS copy
            FROM raw_{table} r LEFT JOIN ok_patients p ON p.Id = lower(r.PATIENT)""")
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
              {extra_rules} END AS rule FROM checked""")
    con.execute(f"INSERT INTO removed SELECT '{table}', src_line, rule FROM verdict WHERE rule IS NOT NULL")
    con.execute(
        f"""CREATE TABLE ok_{table} AS SELECT * EXCLUDE (known, copy, rule), full_years(birth, day) AS age
            FROM checked JOIN verdict USING (src_line) WHERE rule IS NULL""")
    con.execute("DROP TABLE checked; DROP TABLE verdict")
    after, blank, timed = con.execute(
        f"""SELECT count(*) FILTER (day > death), count(*) FILTER (ENCOUNTER IS NULL),
                   count(*) FILTER (length("{date}") > 10) FROM ok_{table}""").fetchone()
    counts[table] = {"AFTER_DEATH": after, "BLANK_VISIT": blank, "TIME_REMOVED": timed}


def add_stop_day(con, table, counts):
    con.execute(f"ALTER TABLE ok_{table} ADD COLUMN stop_day DATE")
    con.execute(f"UPDATE ok_{table} SET stop_day = to_day(STOP) WHERE to_day(STOP) >= day")
    counts[table]["BAD_STOP_DATE"] = con.execute(
        f"SELECT count(*) FROM ok_{table} WHERE STOP IS NOT NULL AND stop_day IS NULL").fetchone()[0]


def add_standard_name(con, table, counts):
    """Give each code its most common description, except codes that mean two tests."""
    con.execute(
        f"""CREATE TABLE names AS SELECT CODE, DESCRIPTION AS best FROM
              (SELECT CODE, DESCRIPTION, count(*) AS n FROM ok_{table} WHERE DESCRIPTION IS NOT NULL GROUP BY ALL)
            QUALIFY row_number() OVER (PARTITION BY CODE ORDER BY n DESC, DESCRIPTION) = 1""")
    con.execute(f"ALTER TABLE ok_{table} ADD COLUMN name VARCHAR")
    keep = ", ".join(f"'{c}'" for c in TWO_MEANINGS)
    con.execute(
        f"""UPDATE ok_{table} t SET name = CASE WHEN t.CODE IN ({keep}) THEN DESCRIPTION ELSE best END
            FROM names WHERE names.CODE = t.CODE""")
    counts[table]["NAME_STANDARDIZED"] = con.execute(
        f"SELECT count(*) FROM ok_{table} WHERE name IS DISTINCT FROM DESCRIPTION").fetchone()[0]
    con.execute("DROP TABLE names")


def add_generic_names(con, counts):
    brands = {r["brand"]: r["generic"] for r in read_reference("brand_names.csv")}
    found = [d for (d,) in con.execute("SELECT DISTINCT DESCRIPTION FROM ok_medications").fetchall()]
    con.execute("CREATE TABLE generic (DESCRIPTION VARCHAR, generic_name VARCHAR)")
    if found:
        con.executemany("INSERT INTO generic VALUES (?, ?)", [[d, generic_name(d, brands)] for d in found])
    con.execute("ALTER TABLE ok_medications ADD COLUMN generic_name VARCHAR")
    con.execute("UPDATE ok_medications m SET generic_name = g.generic_name FROM generic g "
                "WHERE g.DESCRIPTION = m.DESCRIPTION")
    counts["medications"]["DRUG_NAME_STANDARDIZED"] = con.execute(
        "SELECT count(*) FROM ok_medications WHERE generic_name IS DISTINCT FROM DESCRIPTION").fetchone()[0]


def standardize_units(con, counts):
    """Bring every numeric result to one unit per LOINC code, or remove it with a reason."""
    con.execute(
        """CREATE TABLE lab AS SELECT src_line, CODE, TRY_CAST(VALUE AS DOUBLE) AS v, UNITS,
             coalesce(s.standard, CASE WHEN lower(UNITS) <> 'null' THEN UNITS END) AS u
           FROM ok_observations LEFT JOIN ref_unit_synonyms s ON s.written_as = UNITS
           WHERE is_number""")
    con.execute(
        """CREATE TABLE standard AS SELECT code, unit, false AS guessed FROM ref_lab_units
           UNION ALL
           SELECT CODE, u, true FROM (SELECT CODE, u, count(*) AS n FROM lab
             WHERE u IS NOT NULL AND CODE NOT IN (SELECT code FROM ref_lab_units) GROUP BY ALL)
           QUALIFY row_number() OVER (PARTITION BY CODE ORDER BY n DESC, u) = 1""")

    def conversion(alias, code):
        return f"""LEFT JOIN ref_unit_conversions {alias} ON {alias}.code = {code}
                   AND {alias}.from_unit = l.u AND {alias}.to_unit = s.unit
                   AND l.v >= coalesce({alias}.min_value::DOUBLE, '-inf'::DOUBLE)
                   AND l.v < coalesce({alias}.max_value::DOUBLE, 'inf'::DOUBLE)"""

    con.execute(
        f"""CREATE TABLE converted AS SELECT l.*, s.unit, s.guessed,
              CASE WHEN a.rule IS NOT NULL THEN round(l.v * a.factor::DOUBLE + a.add_after::DOUBLE, 4)
                   WHEN l.u = s.unit THEN l.v
                   WHEN b.rule IS NOT NULL THEN round(l.v * b.factor::DOUBLE + b.add_after::DOUBLE, 4) END AS number,
              CASE WHEN a.rule IS NOT NULL THEN a.rule WHEN l.u = s.unit THEN NULL ELSE b.rule END AS change
            FROM lab l LEFT JOIN standard s USING (CODE) {conversion('a', 'l.CODE')} {conversion('b', "'*'")}""")
    con.execute(
        """CREATE TABLE judged AS SELECT c.*, CASE
             WHEN u IS NULL THEN 'MISSING_UNIT' WHEN number IS NULL THEN 'UNKNOWN_UNIT'
             WHEN p.action = 'reject' AND NOT number BETWEEN p.min_value::DOUBLE AND p.max_value::DOUBLE
               THEN 'IMPLAUSIBLE_VALUE' END AS rule,
             coalesce(p.action = 'flag' AND NOT number BETWEEN p.min_value::DOUBLE AND p.max_value::DOUBLE,
                      false) AS suspicious
           FROM converted c LEFT JOIN ref_plausible_values p ON p.code = c.CODE""")
    con.execute("INSERT INTO removed SELECT 'observations', src_line, rule FROM judged WHERE rule IS NOT NULL")
    here = counts["observations"]
    here.update(con.execute(
        "SELECT change, count(*) FROM judged WHERE rule IS NULL AND change IS NOT NULL GROUP BY 1").fetchall())
    here["UNIT_SPELLING"], here["UNIT_GUESSED_FROM_DATA"], here["SUSPICIOUS_VALUE"] = con.execute(
        """SELECT count(*) FILTER (u <> UNITS), count(*) FILTER (guessed), count(*) FILTER (suspicious)
           FROM judged WHERE rule IS NULL""").fetchone()
    here["NULL_WORD_AS_BLANK"] = con.execute(
        "SELECT count(*) FROM ok_observations WHERE lower(UNITS) = 'null'").fetchone()[0]
    con.execute(
        """CREATE TABLE kept AS SELECT o.*, j.number, coalesce(j.suspicious, false) AS suspicious,
             CASE WHEN o.is_number THEN j.unit WHEN lower(o.UNITS) <> 'null' THEN o.UNITS END AS unit
           FROM ok_observations o LEFT JOIN judged j USING (src_line) WHERE j.rule IS NULL""")
    con.execute("DROP TABLE ok_observations; ALTER TABLE kept RENAME TO ok_observations")


def normalize(con):
    """Create ok_<table> for all four files. Return {table: {rule: rows changed or flagged}}."""
    counts = {}
    load_reference(con)
    add_macros(con)
    clean_patients(con, counts)
    for table in ("conditions", "medications"):
        clean_events(con, table, counts)
        add_stop_day(con, table, counts)
    add_standard_name(con, "conditions", counts)
    add_generic_names(con, counts)
    number = "(lower(TYPE) = 'numeric' OR (TYPE IS NULL AND TRY_CAST(VALUE AS DOUBLE) IS NOT NULL))"
    clean_events(con, "observations", counts, extra_rules=f"""
              WHEN VALUE IS NULL THEN 'MISSING_VALUE'
              WHEN {number} AND NOT coalesce(isfinite(TRY_CAST(VALUE AS DOUBLE)), false) THEN 'NOT_A_NUMBER'""")
    con.execute("ALTER TABLE ok_observations ADD COLUMN is_number BOOLEAN")
    con.execute(f"UPDATE ok_observations SET is_number = coalesce({number}, false)")
    standardize_units(con, counts)
    add_standard_name(con, "observations", counts)
    return counts
