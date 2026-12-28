"""The research question answered a second way: plain Python on the raw files, sharing no code with the pipeline.

It assumes clean files with HbA1c in %. Run it on a folder with: uv run python tests/plain_answer.py /path/to/folder
"""

import csv
import sys
from datetime import date
from pathlib import Path


def plain_answer(folder):
    def rows(name):
        with (Path(folder) / f"{name}.csv").open(encoding="utf-8", newline="") as handle:
            yield from csv.DictReader(handle)

    def day(text):
        return date.fromisoformat(text[:10])

    born = {r["Id"]: day(r["BIRTHDATE"]) for r in rows("patients")}
    diabetic = {r["PATIENT"] for r in rows("conditions") if r["CODE"] == "44054006"}
    first = {}
    for r in rows("medications"):
        if "metformin" in r["DESCRIPTION"].lower():
            first[r["PATIENT"]] = min(day(r["START"]), first.get(r["PATIENT"], date.max))
    high_later = {
        r["PATIENT"]
        for r in rows("observations")
        if r["CODE"] == "4548-4"
        and float(r["VALUE"]) > 5.7
        and r["PATIENT"] in first
        and day(r["DATE"]) > first[r["PATIENT"]]
    }

    def age(patient):
        birth, start = born[patient], first[patient]
        return start.year - birth.year - ((start.month, start.day) < (birth.month, birth.day))

    return sum(age(p) >= 18 for p in diabetic & high_later)


if __name__ == "__main__":
    answer = plain_answer(sys.argv[1])
    print(f"{answer} patients" if answer >= 10 else "Refused: fewer than 10 patients match.")
