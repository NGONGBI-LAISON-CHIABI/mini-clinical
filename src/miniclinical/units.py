"""Bring every numeric lab result to one unit per test."""

from .database import Connection, fetch_row, fetch_value

Counts = dict[str, int]  # {rule: number of rows}


def standardize_units(con: Connection) -> Counts:
    """Bring every numeric result to one unit per LOINC code, or remove it with a reason.

    Return how many rows each unit rule changed or flagged.
    """
    choose_standard_units(con)
    convert(con)
    judge(con)
    counts = count_changes(con)
    keep_accepted(con)
    return counts


def choose_standard_units(con: Connection) -> None:
    """Take the unit from the reference list, or else the most common unit for that test in this folder."""
    con.execute(
        """CREATE TABLE lab AS SELECT src_line, CODE, TRY_CAST(VALUE AS DOUBLE) AS v, UNITS,
             coalesce(s.standard, CASE WHEN lower(UNITS) <> 'null' THEN UNITS END) AS u
           FROM ok_observations LEFT JOIN unit_lookup s ON s.spelling = lower(UNITS)
           WHERE is_number"""
    )
    con.execute(
        """CREATE TABLE standard AS SELECT code, unit, false AS guessed FROM ref_lab_units
           UNION ALL
           SELECT CODE, u, true FROM (SELECT CODE, u, count(*) AS n FROM lab
             WHERE u IS NOT NULL AND CODE NOT IN (SELECT code FROM ref_lab_units) GROUP BY ALL)
           QUALIFY row_number() OVER (PARTITION BY CODE ORDER BY n DESC, u) = 1"""
    )


def convert(con: Connection) -> None:
    """Apply the conversion for this test (a), or else the one for any test (b)."""

    def conversion(alias: str, code: str) -> str:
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
            FROM lab l LEFT JOIN standard s USING (CODE) {conversion("a", "l.CODE")} {conversion("b", "'*'")}"""
    )


def judge(con: Connection) -> None:
    """Decide which results cannot be believed, and log them as removed."""
    con.execute(
        """CREATE TABLE judged AS SELECT c.*, CASE
             WHEN u IS NULL THEN 'MISSING_UNIT' WHEN number IS NULL THEN 'UNKNOWN_UNIT'
             WHEN p.action = 'reject' AND NOT number BETWEEN p.min_value::DOUBLE AND p.max_value::DOUBLE
               THEN 'IMPLAUSIBLE_VALUE' END AS rule,
             coalesce(p.action = 'flag' AND NOT number BETWEEN p.min_value::DOUBLE AND p.max_value::DOUBLE,
                      false) AS suspicious
           FROM converted c LEFT JOIN ref_plausible_values p ON p.code = c.CODE"""
    )
    con.execute("INSERT INTO removed SELECT 'observations', src_line, rule FROM judged WHERE rule IS NOT NULL")


def count_changes(con: Connection) -> Counts:
    """Count the accepted results that each unit rule changed or flagged."""
    counts: Counts = dict(
        con.execute(
            "SELECT change, count(*) FROM judged WHERE rule IS NULL AND change IS NOT NULL GROUP BY 1"
        ).fetchall()
    )
    spelling, guessed, suspicious = fetch_row(
        con,
        """SELECT count(*) FILTER (u <> UNITS), count(*) FILTER (guessed), count(*) FILTER (suspicious)
           FROM judged WHERE rule IS NULL""",
    )
    null_words = fetch_value(con, "SELECT count(*) FROM ok_observations WHERE lower(UNITS) = 'null'")
    return counts | {
        "UNIT_SPELLING": spelling,
        "UNIT_GUESSED_FROM_DATA": guessed,
        "SUSPICIOUS_VALUE": suspicious,
        "NULL_WORD_AS_BLANK": null_words,
    }


def keep_accepted(con: Connection) -> None:
    """Rebuild ok_observations from the accepted results, with their standard value and unit."""
    con.execute(
        """CREATE TABLE kept AS SELECT o.*, j.number, coalesce(j.suspicious, false) AS suspicious,
             CASE WHEN o.is_number THEN j.unit WHEN lower(o.UNITS) <> 'null' THEN o.UNITS END AS unit
           FROM ok_observations o LEFT JOIN judged j USING (src_line) WHERE j.rule IS NULL"""
    )
    con.execute("DROP TABLE ok_observations; ALTER TABLE kept RENAME TO ok_observations")
