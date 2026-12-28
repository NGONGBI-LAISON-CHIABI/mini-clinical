"""Deliberately bad inputs, built from invented patients only, and what the pipeline does with them."""

import csv
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .api import research_question
from .database import DATABASE_NAME, Connection, open_read_only
from .pipeline import run
from .query import Question, answer, exact_count

HEADERS = {
    "patients": "Id,BIRTHDATE,DEATHDATE,SSN,DRIVERS,PASSPORT,PREFIX,FIRST,LAST,SUFFIX,MAIDEN,MARITAL,RACE,ETHNICITY,"
    "GENDER,BIRTHPLACE,ADDRESS,CITY,STATE,COUNTY,ZIP,LAT,LON,HEALTHCARE_EXPENSES,HEALTHCARE_COVERAGE",
    "conditions": "START,STOP,PATIENT,ENCOUNTER,CODE,DESCRIPTION",
    "medications": "START,STOP,PATIENT,PAYER,ENCOUNTER,CODE,DESCRIPTION,BASE_COST,PAYER_COVERAGE,DISPENSES,"
    "TOTALCOST,REASONCODE,REASONDESCRIPTION",
    "observations": "DATE,PATIENT,ENCOUNTER,CODE,DESCRIPTION,VALUE,UNITS,TYPE",
}
Row = list[str]
Rows = dict[str, list[Row]]
GOOD_PATIENTS = 12
METFORMIN = "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"


def new_id(label: object) -> str:
    """An invented ID that is the same every time for the same label."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "invented:" + str(label)))


def make_row(table: str, **values: str) -> Row:
    """One row in the column order of the real file. Columns that are not given stay blank."""
    columns = HEADERS[table].split(",")
    if unknown := set(values) - set(columns):
        raise KeyError(f"{table}.csv has no column {', '.join(sorted(unknown))}")
    return [values.get(column, "") for column in columns]


def patient(n: int, born: str = "1970-05-17") -> Row:
    return make_row(
        "patients",
        Id=new_id(n),
        BIRTHDATE=born,
        SSN=f"999-00-{n:04}",
        DRIVERS=f"S9900{n:04}",
        PASSPORT=f"X9900{n:04}X",
        FIRST=f"Testfirst{n}",
        LAST=f"Testlast{n}",
        GENDER="F" if n % 2 else "M",
        ADDRESS=f"{n} Invented Street",
        CITY="Nowhere",
    )


def diabetes(n: int) -> Row:
    return make_row(
        "conditions",
        START="2009-01-10",
        PATIENT=new_id(n),
        ENCOUNTER=new_id(f"visit{n}"),
        CODE="44054006",
        DESCRIPTION="Diabetes",
    )


def metformin(n: int, start: str = "2010-03-01T09:00:00Z") -> Row:
    return make_row(
        "medications",
        START=start,
        PATIENT=new_id(n),
        PAYER=new_id("payer"),
        ENCOUNTER=new_id(f"visit{n}"),
        CODE="860975",
        DESCRIPTION=METFORMIN,
        DISPENSES="1",
        REASONCODE="44054006",
        REASONDESCRIPTION="Diabetes",
    )


def hba1c(n: int, value: str = "7.1", unit: str = "%", date: str = "2011-03-01T09:00:00Z") -> Row:
    return make_row(
        "observations",
        DATE=date,
        PATIENT=new_id(n),
        ENCOUNTER=new_id(f"visit{n}"),
        CODE="4548-4",
        DESCRIPTION="Hemoglobin A1c/Hemoglobin.total in Blood",
        VALUE=value,
        UNITS=unit,
        TYPE="numeric",
    )


def good_rows() -> Rows:
    """Patients who all count in the research question."""
    people = range(1, GOOD_PATIENTS + 1)
    return {
        "patients": [patient(n) for n in people],
        "conditions": [diabetes(n) for n in people],
        "medications": [metformin(n) for n in people],
        "observations": [hba1c(n) for n in people],
    }


def write_folder(folder: str | Path, rows: Rows) -> Path:
    """Write the four CSV files, with the same columns as the real ones."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for table, header in HEADERS.items():
        with (folder / f"{table}.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(header.split(","))
            writer.writerows(rows[table])
    return folder


def as_line(row: Row) -> bytes:
    return (",".join(row) + "\n").encode()


@dataclass(frozen=True)
class BadRecord:
    title: str
    line: bytes  # a line of observations.csv
    rule: str  # the rule that should catch it
    counted: bool = False  # should this patient still count in the research question?


# Patients 101 to 111 would each count in the answer if their one bad HbA1c result were believed.
BAD_PATIENTS = range(101, 112)
BAD_RECORDS = [
    BadRecord(
        "HbA1c of 48 in mmol/mol, another country's unit",
        as_line(hba1c(101, "48", "mmol/mol")),
        "UNIT_CONVERTED",
        counted=True,
    ),
    BadRecord("HbA1c of 48 labelled as %", as_line(hba1c(102, "48", "%")), "IMPLAUSIBLE_VALUE"),
    BadRecord("HbA1c in mg/dL, a unit it is never measured in", as_line(hba1c(103, "7.1", "mg/dL")), "UNKNOWN_UNIT"),
    BadRecord("HbA1c with no unit", as_line(hba1c(104, "7.1", "")), "MISSING_UNIT"),
    BadRecord("Impossible date, 30 February", as_line(hba1c(105, date="2011-02-30T09:00:00Z")), "IMPOSSIBLE_DATE"),
    BadRecord("Test dated before the birth date", as_line(hba1c(106, date="1950-01-01T09:00:00Z")), "BEFORE_BIRTH"),
    BadRecord("Test dated in the future", as_line(hba1c(107, date="2999-01-01T09:00:00Z")), "FUTURE_DATE"),
    BadRecord("Record for a patient who does not exist", as_line(hba1c(999)), "UNKNOWN_PATIENT"),
    BadRecord("Result that is a word, not a number", as_line(hba1c(108, "high")), "NOT_A_NUMBER"),
    BadRecord("Line with an extra column", as_line([*hba1c(109), "surprise"]), "UNREADABLE_LINE"),
    BadRecord("Quote mark that is never closed", as_line(hba1c(110)).replace(b"Hemo", b'"Hemo', 1), "UNREADABLE_LINE"),
    BadRecord("Broken characters, not UTF-8", as_line(hba1c(111)).replace(b"Hemo", b"\xff", 1), "UNREADABLE_LINE"),
    BadRecord("The same row twice", as_line(hba1c(1)), "EXACT_REPEAT"),
]

BAD_QUERIES: list[tuple[str, dict[str, Any], str]] = [
    (
        "Ask for one patient by ID",
        {"patient_id": "x", "criteria": [{"type": "diagnosis", "code": "44054006"}]},
        "invalid",
    ),
    (
        "Match one exact lab value",
        {"criteria": [{"type": "lab", "code": "4548-4", "op": "=", "value": 7.1}]},
        "invalid",
    ),
    ("Slip SQL into a code", {"criteria": [{"type": "diagnosis", "code": "x' OR '1'='1"}]}, "refused"),
    (
        "Narrow down until one patient is left",
        {
            "index": {"type": "drug", "name": "metformin"},
            "criteria": [
                {"type": "lab", "code": "4548-4", "op": ">", "value": 6, "when": "after"},
                {"type": "lab", "code": "4548-4", "op": "<", "value": 7, "when": "after"},
            ],
        },
        "refused",
    ),
]


def write_bad_folder(folder: Path) -> Path:
    """Write the good rows, followed by the bad records exactly as they are."""
    rows = good_rows()
    for n in BAD_PATIENTS:
        rows["patients"].append(patient(n))
        rows["conditions"].append(diabetes(n))
        rows["medications"].append(metformin(n))
    write_folder(folder, rows)
    with (folder / "observations.csv").open("ab") as handle:
        handle.writelines(record.line for record in BAD_RECORDS)
    return folder


def try_query(con: Connection, body: dict[str, Any]) -> str:
    try:
        return str(answer(con, Question.model_validate(body))["status"])
    except ValidationError:
        return "invalid"


def demo(say: Callable[[str], object] = print) -> bool:
    """Run every bad input and return True if each one was handled as intended."""
    outcomes = []

    def show(title: str, result: str, passed: bool) -> None:
        outcomes.append(passed)
        say(f"  [{'OK' if passed else 'WRONG'}] {title}\n        -> {result}")

    with tempfile.TemporaryDirectory() as temporary:
        scratch = Path(temporary)
        output = scratch / "out"
        report = run(write_bad_folder(scratch / "data"), output, scratch / "demo.key", say=lambda _: None)
        with (output / "removed_rows.csv").open(newline="", encoding="utf-8") as handle:
            removed = {int(r["line"]): r["rule"] for r in csv.DictReader(handle) if r["file"] == "observations"}
        changed = report["files"]["observations"]["changed_or_flagged"]

        say("\nBad records (all patients invented)")
        first_line = 2 + GOOD_PATIENTS  # after the header and the good rows
        for line, record in enumerate(BAD_RECORDS, first_line):
            rule = removed.get(line) or (record.rule if changed.get(record.rule) else None)
            show(record.title, f"line {line}: {rule}", rule == record.rule)

        with open_read_only(output / DATABASE_NAME) as con:
            say("\nBad queries")
            for title, body, expected in BAD_QUERIES:
                result = try_query(con, body)
                show(title, result, result == expected)
            say("\nResearch question on this folder")
            convertible = sum(record.counted for record in BAD_RECORDS)
            found = exact_count(con, research_question())
            title = f"{GOOD_PATIENTS} good patients plus the {convertible} convertible result"
            show(title, f"{found} patients", found == GOOD_PATIENTS + convertible)

    say("\nAll bad inputs were handled as intended." if all(outcomes) else "\nSomething was not handled as intended.")
    return all(outcomes)
