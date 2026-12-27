"""Deliberately bad inputs, built from invented patients only, and what the pipeline does with them."""
import csv
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

import duckdb
from pydantic import ValidationError

from .api import research_question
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
GOOD_PATIENTS = 12
METFORMIN = "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"


def new_id(label):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "invented:" + str(label)))


def patient(n, born="1970-05-17"):
    return [new_id(n), born, "", f"999-00-{n:04}", f"S9900{n:04}", f"X9900{n:04}X", "", f"Testfirst{n}",
            f"Testlast{n}", "", "", "", "", "", "F" if n % 2 else "M", "", f"{n} Invented Street", "Nowhere",
            "", "", "", "", "", "", ""]


def diabetes(n):
    return ["2009-01-10", "", new_id(n), new_id(f"visit{n}"), "44054006", "Diabetes"]


def metformin(n, start="2010-03-01T09:00:00Z"):
    return [start, "", new_id(n), new_id("payer"), new_id(f"visit{n}"), "860975", METFORMIN,
            "1", "0", "1", "1", "44054006", "Diabetes"]


def hba1c(n, value="7.1", unit="%", date="2011-03-01T09:00:00Z"):
    return [date, new_id(n), new_id(f"visit{n}"), "4548-4", "Hemoglobin A1c/Hemoglobin.total in Blood",
            value, unit, "numeric"]


def good_rows():
    people = range(1, GOOD_PATIENTS + 1)
    return {"patients": [patient(n) for n in people], "conditions": [diabetes(n) for n in people],
            "medications": [metformin(n) for n in people], "observations": [hba1c(n) for n in people]}


def write_folder(folder, rows):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for table, header in HEADERS.items():
        with open(folder / f"{table}.csv", "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(header.split(","))
            writer.writerows(rows[table])
    return folder


@dataclass
class BadRow:
    title: str
    row: list
    rule: str              # the rule that should catch it
    counted: bool = False  # should this patient still count in the research question?


def bad_rows():
    """Patients 101+ would each count in the answer if their one bad HbA1c row were believed."""
    return [
        BadRow("HbA1c of 48 in mmol/mol, another country's unit", hba1c(101, "48", "mmol/mol"),
               "UNIT_CONVERTED", counted=True),
        BadRow("HbA1c of 48 labelled as %", hba1c(102, "48", "%"), "IMPLAUSIBLE_VALUE"),
        BadRow("HbA1c in mg/dL, a unit it is never measured in", hba1c(103, "7.1", "mg/dL"), "UNKNOWN_UNIT"),
        BadRow("HbA1c with no unit", hba1c(104, "7.1", ""), "MISSING_UNIT"),
        BadRow("Impossible date, 30 February", hba1c(105, date="2011-02-30T09:00:00Z"), "IMPOSSIBLE_DATE"),
        BadRow("Test dated before the patient was born", hba1c(106, date="1950-01-01T09:00:00Z"), "BEFORE_BIRTH"),
        BadRow("Test dated in the future", hba1c(107, date="2999-01-01T09:00:00Z"), "FUTURE_DATE"),
        BadRow("Record for a patient who does not exist", hba1c(999), "UNKNOWN_PATIENT"),
        BadRow("Result that is a word, not a number", hba1c(108, "high"), "NOT_A_NUMBER"),
        BadRow("Line with an extra column", hba1c(109) + ["surprise"], "UNREADABLE_LINE"),
    ]


def bad_folder(folder):
    rows, cases = good_rows(), bad_rows()
    for n in range(101, 110):
        rows["patients"].append(patient(n))
        rows["conditions"].append(diabetes(n))
        rows["medications"].append(metformin(n))
    rows["observations"] += [case.row for case in cases]
    rows["observations"].append(hba1c(1))      # an exact repeat of a good row
    return write_folder(folder, rows), cases


BAD_QUERIES = [
    ("Ask for one patient by ID", {"patient_id": "x", "criteria": [{"type": "diagnosis", "code": "44054006"}]}, "invalid"),
    ("Match one exact lab value", {"criteria": [{"type": "lab", "code": "4548-4", "op": "=", "value": 7.1}]}, "invalid"),
    ("Slip SQL into a code", {"criteria": [{"type": "diagnosis", "code": "x' OR '1'='1"}]}, "refused"),
    ("Narrow down until one patient is left",
     {"index": {"type": "drug", "name": "metformin"},
      "criteria": [{"type": "lab", "code": "4548-4", "op": ">", "value": 6, "when": "after"},
                   {"type": "lab", "code": "4548-4", "op": "<", "value": 7, "when": "after"}]}, "refused"),
]


def try_query(con, body):
    try:
        return answer(con, Question.model_validate(body))["status"]
    except ValidationError:
        return "invalid"


def demo(say=print):
    """Run everything and return True if every bad input was handled as intended."""
    good = True

    def show(title, result, passed):
        nonlocal good
        good = good and passed
        say(f"  [{'OK' if passed else 'WRONG'}] {title}\n        -> {result}")

    with tempfile.TemporaryDirectory() as scratch:
        scratch = Path(scratch)
        folder, cases = bad_folder(scratch / "data")
        report = run(folder, scratch / "out", scratch / "demo.key", say=lambda _: None)
        with open(scratch / "out" / "removed_rows.csv", newline="") as handle:
            removed = {(r["file"], int(r["line"])): r["rule"] for r in csv.DictReader(handle)}
        changed = report["files"]["observations"]["changed_or_flagged"]
        say("\nBad records (all patients invented)")
        first_line = 2 + GOOD_PATIENTS
        for line, case in enumerate(cases, first_line):
            rule = removed.get(("observations", line))
            if rule is None and changed.get(case.rule):
                rule = case.rule
            show(case.title, f"line {line}: {rule}", rule == case.rule)
        repeat = removed.get(("observations", first_line + len(cases)))
        show("The same row twice", f"line {first_line + len(cases)}: {repeat}", repeat == "EXACT_REPEAT")

        with duckdb.connect(str(scratch / "out" / "clinical.duckdb"), read_only=True) as con:
            say("\nBad queries")
            for title, body, expected in BAD_QUERIES:
                result = try_query(con, body)
                show(title, result, result == expected)
            expected = GOOD_PATIENTS + sum(c.counted for c in cases)
            found = exact_count(con, research_question())
            say("\nResearch question on this folder")
            show(f"{GOOD_PATIENTS} good patients plus the 1 convertible result", f"{found} patients", found == expected)
    say("\nAll bad inputs were handled as intended." if good else "\nSomething was not handled as intended.")
    return good
