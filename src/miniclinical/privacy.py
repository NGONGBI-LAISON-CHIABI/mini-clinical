"""Made-up IDs, date shifting, and the self-audit that tries to find a leak."""

import hashlib
import hmac
import os
import secrets
from collections.abc import Iterable
from pathlib import Path

from .database import Connection, fetch_value

DEFAULT_KEY = Path.home() / ".config" / "miniclinical" / "pseudonym.key"
OLDEST_AGE = 90  # everyone aged 90 or more is stored as 90
RARE_TEXT = 10  # text shared by fewer patients than this is withheld
AGE_LIKE_CODES = ("QALY", "DALY")  # simulator scores that reveal a very old age
FREE_TEXT = ("name", "text_value", "generic_name", "unit")  # columns that could contain a person's name


class PrivacyError(Exception):
    """An identifier was found in the output, so nothing is published."""


def load_key(path: str | Path | None = None) -> bytes:
    """Read the secret key, creating it once. It lives outside the project and the output."""
    path = Path(path) if path else DEFAULT_KEY
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w") as out:
            out.write(secrets.token_hex(32))
    key = path.read_text().strip().encode()
    if len(key) < 32:
        raise PrivacyError(f"The key in {path} is too short; use at least 32 characters")
    return key


def register(con: Connection, key: bytes) -> None:
    """Add made_up_id(kind, value) and shift_days(patient) to the database connection."""

    def digest(text: str) -> hmac.HMAC:
        return hmac.new(key, text.encode(), hashlib.sha256)

    def made_up_id(kind: str, value: str) -> str:
        return f"{kind}_{digest(kind + ':' + value).hexdigest()[:20]}"

    def shift_days(patient: str) -> int:
        # 30 to 1,824 days earlier: never zero, never in the future.
        return -(30 + int.from_bytes(digest("shift:" + patient).digest()[:8], "big") % 1795)

    con.create_function("made_up_id", made_up_id, ["VARCHAR", "VARCHAR"], "VARCHAR")
    con.create_function("shift_days", shift_days, ["VARCHAR"], "INTEGER")


def token(kind: str, column: str) -> str:
    """SQL for the made-up version of an ID column. A blank stays blank."""
    return f"CASE WHEN {column} IS NOT NULL THEN made_up_id('{kind}', {column}) END AS {kind}_id"


def publish(con: Connection) -> dict[str, int]:
    """Write the de-identified tables into the attached database 'out'. Return {rule: rows changed}.

    Sorting by made-up ID means row order says nothing about the order of the source files.
    """
    create_lookups(con)
    publish_patients(con)
    publish_conditions(con)
    publish_medications(con)
    publish_observations(con)
    withheld = fetch_value(
        con,
        "SELECT count(*) FROM ok_observations o ANTI JOIN common_text t USING (CODE, VALUE) WHERE number IS NULL",
    )
    return {"RARE_TEXT_WITHHELD": withheld}


def create_lookups(con: Connection) -> None:
    """Pair each real ID with its made-up ID, and list the text that is common enough to publish."""
    con.execute(
        """CREATE TABLE person AS
           SELECT Id AS id, made_up_id('patient', Id) AS patient_id, shift_days(Id) AS shift FROM ok_patients"""
    )
    con.execute(
        """CREATE TABLE visit AS SELECT ENCOUNTER AS id, made_up_id('visit', ENCOUNTER) AS visit_id FROM (
             SELECT ENCOUNTER FROM ok_conditions UNION SELECT ENCOUNTER FROM ok_medications
             UNION SELECT ENCOUNTER FROM ok_observations) WHERE ENCOUNTER IS NOT NULL"""
    )
    con.execute(
        """CREATE TABLE payer AS SELECT PAYER AS id, made_up_id('payer', PAYER) AS payer_id
           FROM (SELECT DISTINCT PAYER FROM ok_medications WHERE PAYER IS NOT NULL)"""
    )
    con.execute(
        f"""CREATE TABLE common_text AS SELECT CODE, VALUE FROM ok_observations WHERE number IS NULL
            GROUP BY ALL HAVING count(DISTINCT PATIENT) >= {RARE_TEXT}"""
    )


def publish_patients(con: Connection) -> None:
    con.execute(
        f"""CREATE TABLE out.patients AS
            SELECT patient_id, made_up_id('name', concat_ws(' ', FIRST, LAST, MAIDEN)) AS name_id,
                   {token("address", "ADDRESS")}, {token("ssn", "SSN")},
                   {token("drivers", "DRIVERS")}, {token("passport", "PASSPORT")},
                   CASE WHEN GENDER IN ('M', 'F') THEN GENDER END AS sex,
                   CASE WHEN full_years(birth, coalesce(death, current_date)) < {OLDEST_AGE}
                        THEN birth + shift END AS birth_date,
                   death + shift AS death_date
            FROM ok_patients o JOIN person p ON p.id = o.Id ORDER BY patient_id"""
    )


def publish_conditions(con: Connection) -> None:
    con.execute(
        f"""CREATE TABLE out.conditions AS
            SELECT patient_id, visit_id, CODE AS code, name, day + shift AS start_date,
                   stop_day + shift AS stop_date, least(age, {OLDEST_AGE}) AS age
            FROM ok_conditions c JOIN person p ON p.id = c.PATIENT LEFT JOIN visit v ON v.id = c.ENCOUNTER
            ORDER BY patient_id, start_date, code"""
    )


def publish_medications(con: Connection) -> None:
    con.execute(
        f"""CREATE TABLE out.medications AS
            SELECT patient_id, visit_id, payer_id, CODE AS code, generic_name, day + shift AS start_date,
                   stop_day + shift AS stop_date, least(age, {OLDEST_AGE}) AS age,
                   TRY_CAST(DISPENSES AS INTEGER) AS dispenses, REASONCODE AS reason_code
            FROM ok_medications m JOIN person p ON p.id = m.PATIENT LEFT JOIN visit v ON v.id = m.ENCOUNTER
            LEFT JOIN payer y ON y.id = m.PAYER ORDER BY patient_id, start_date, code"""
    )


def publish_observations(con: Connection) -> None:
    con.execute(
        f"""CREATE TABLE out.observations AS
            SELECT patient_id, visit_id, o.CODE AS code, name, day + shift AS date,
                   CASE WHEN o.CODE IN {AGE_LIKE_CODES} THEN least(number, {OLDEST_AGE}) ELSE number END AS value,
                   unit, t.VALUE AS text_value, least(age, {OLDEST_AGE}) AS age, suspicious
            FROM ok_observations o JOIN person p ON p.id = o.PATIENT LEFT JOIN visit v ON v.id = o.ENCOUNTER
            LEFT JOIN common_text t ON number IS NULL AND t.CODE = o.CODE AND t.VALUE = o.VALUE
            ORDER BY patient_id, date, code"""
    )


def audit(con: Connection, texts: Iterable[tuple[str, str]] = ()) -> dict[str, int]:
    """Look for original identifiers in every published text column and in the (label, text) reports.

    Raise PrivacyError if any appear. Otherwise return how much was searched.
    """
    list_secrets(con)
    columns = con.execute(
        """SELECT table_name, column_name FROM duckdb_columns()
           WHERE database_name = 'out' AND data_type = 'VARCHAR'"""
    ).fetchall()
    found = [leak for table, column in columns for leak in leaks_in_column(con, table, column)]
    # Reports are short, so search inside them for anything that looks like an ID.
    ids = {value for (value,) in con.execute("SELECT value FROM secret").fetchall()}
    for label, text in texts:
        words = set(text.lower().replace(",", " ").replace("|", " ").replace('"', " ").split())
        if words & ids:
            found.append(f"identifier in {label}")
    if found:
        raise PrivacyError("Nothing was published. The self-audit found: " + "; ".join(sorted(set(found))))
    searched = fetch_value(con, "SELECT (SELECT count(*) FROM secret) + (SELECT count(*) FROM full_name)")
    return {"columns": len(columns), "identifiers": searched}


def list_secrets(con: Connection) -> None:
    """Collect the original identifiers and full names that must never be published."""
    con.execute(
        """CREATE TABLE secret AS SELECT DISTINCT what, lower(value) AS value FROM (
             SELECT unnest(['patient ID', 'SSN', 'driving licence', 'passport', 'address']) AS what,
                    unnest([Id, SSN, DRIVERS, PASSPORT, ADDRESS]) AS value FROM raw_patients
             UNION ALL SELECT 'patient ID', PATIENT FROM raw_conditions
             UNION ALL SELECT 'patient ID', PATIENT FROM raw_medications
             UNION ALL SELECT 'patient ID', PATIENT FROM raw_observations
             UNION ALL SELECT 'visit ID', ENCOUNTER FROM raw_conditions
             UNION ALL SELECT 'visit ID', ENCOUNTER FROM raw_medications
             UNION ALL SELECT 'visit ID', ENCOUNTER FROM raw_observations
             UNION ALL SELECT 'payer ID', PAYER FROM raw_medications)
           WHERE length(value) >= 9"""
    )  # shorter ones collide with ordinary clinical codes
    con.execute("""CREATE TABLE full_name AS SELECT DISTINCT lower(FIRST || ' ' || LAST) AS value
                   FROM raw_patients WHERE FIRST IS NOT NULL AND LAST IS NOT NULL""")


def leaks_in_column(con: Connection, table: str, column: str) -> list[str]:
    """Describe any identifier that is a whole value in this column, or any full name inside free text."""
    hits = con.execute(
        f"""SELECT DISTINCT what FROM (SELECT DISTINCT "{column}" AS value FROM out."{table}") c
            JOIN secret s ON s.value = lower(c.value)"""
    ).fetchall()
    leaks = [f"{what} in {table}.{column}" for (what,) in hits]
    if column in FREE_TEXT and fetch_value(
        con,
        f"""SELECT count(*) FROM (SELECT DISTINCT lower("{column}") AS value FROM out."{table}") c
                JOIN full_name f ON contains(c.value, f.value)""",
    ):
        leaks.append(f"name in {table}.{column}")
    return leaks
