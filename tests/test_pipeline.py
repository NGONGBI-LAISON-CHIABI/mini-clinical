import csv
import random
from datetime import date, timedelta

import duckdb
import pytest
from plain_answer import plain_answer

from miniclinical import badinputs as bad
from miniclinical.api import research_question
from miniclinical.drugs import generic_name
from miniclinical.ingest import InputError
from miniclinical.pipeline import OUTPUTS, run
from miniclinical.privacy import PrivacyError
from miniclinical.query import Question, answer, exact_count
from miniclinical.reference import read_reference

BRANDS = {r["brand"]: r["generic"] for r in read_reference("brand_names")}


def build(tmp_path, rows, out="out"):
    folder = bad.write_folder(tmp_path / "data", rows)
    report = run(folder, tmp_path / out, tmp_path / "test.key", say=lambda _: None)
    return report, duckdb.connect(str(tmp_path / out / "clinical.duckdb"), read_only=True)


def count(tmp_path, rows):
    _, con = build(tmp_path, rows)
    with con:
        return exact_count(con, research_question())


def add(rows, n, born="1970-05-17", start="2010-03-01T09:00:00Z", **lab):
    rows["patients"].append(bad.patient(n, born))
    rows["conditions"].append(bad.diabetes(n))
    rows["medications"].append(bad.metformin(n, start))
    rows["observations"].append(bad.hba1c(n, **lab))


def test_all_bad_inputs_are_handled():
    assert bad.demo(say=lambda _: None)


@pytest.mark.parametrize(
    "change, counts",
    [
        ({}, True),
        ({"value": "5.7"}, False),  # strictly above
        ({"value": "5.8"}, True),
        ({"date": "2010-03-01T23:59:59Z"}, False),  # later the same day
        ({"date": "2010-03-02T00:00:00Z"}, True),  # the next day, even minutes later
        ({"date": "2010-03-02T00:30:00+05:30"}, True),  # date as written, not converted
        ({"born": "1992-03-01"}, True),  # 18th birthday
        ({"born": "1992-03-02"}, False),  # one day short of 18
        ({"value": "38", "unit": "mmol/mol"}, False),  # 5.63 %
        ({"value": "39", "unit": "mmol/mol"}, True),  # 5.72 %
    ],
)
def test_edges_of_the_research_question(tmp_path, change, counts):
    rows = bad.good_rows()
    add(rows, 50, **change)
    assert count(tmp_path, rows) == bad.GOOD_PATIENTS + counts


def test_first_metformin_is_the_earliest_not_the_first_in_the_file(tmp_path):
    rows = bad.good_rows()
    add(rows, 50, start="2012-01-01T00:00:00Z")
    rows["medications"].append(bad.metformin(50, "2010-01-01T00:00:00Z"))
    assert count(tmp_path, rows) == bad.GOOD_PATIENTS + 1


def test_prediabetes_is_not_diabetes(tmp_path):
    rows = bad.good_rows()
    add(rows, 50)
    rows["conditions"][-1][4:] = ["15777000", "Prediabetes"]
    assert count(tmp_path, rows) == bad.GOOD_PATIENTS


def test_globulin_label_is_judged_by_size(tmp_path):
    rows = bad.good_rows()
    for value, unit in (("2.7", "g/L"), ("27", "g/L"), ("2.8", "g/dL")):
        row = bad.hba1c(1, value, unit)
        row[3:5] = ["10834-0", "Globulin"]
        rows["observations"].append(row)
    _, con = build(tmp_path, rows)
    with con:
        found = con.execute("SELECT value, unit FROM observations WHERE code = '10834-0' ORDER BY 1").fetchall()
    assert found == [(2.7, "g/dL"), (2.7, "g/dL"), (2.8, "g/dL")]


def test_one_code_with_two_meanings_keeps_both_rows(tmp_path):
    rows = bad.good_rows()
    for name, value in (("Appearance of Urine", "Cloudy"), ("Odor of Urine", "Ammonia")):
        row = bad.hba1c(1, value, "")
        row[3:5], row[7] = ["5767-9", name], "text"
        rows["observations"].append(row)
    _, con = build(tmp_path, rows)
    with con:
        assert con.execute("SELECT count(DISTINCT name) FROM observations WHERE code = '5767-9'").fetchone()[0] == 2


def test_repeated_patient_rows(tmp_path):
    rows = bad.good_rows()
    changed = bad.patient(2)
    changed[7] = "Different"
    rows["patients"] += [bad.patient(1), changed]
    report, con = build(tmp_path, rows)
    con.close()
    assert report["files"]["patients"]["removed"] == {"EXACT_REPEAT": 1, "CONFLICTING_PATIENT_ID": 1}


def test_line_numbers_stay_right_after_an_unreadable_line(tmp_path):
    rows = bad.good_rows()
    rows["observations"].insert(0, [*bad.hba1c(1), "extra"])  # line 2
    rows["observations"].append(bad.hba1c(1, "word"))  # last line
    _, con = build(tmp_path, rows)
    con.close()
    with (tmp_path / "out" / "removed_rows.csv").open(newline="") as handle:
        assert [(r["line"], r["rule"]) for r in csv.DictReader(handle)] == [
            ("2", "UNREADABLE_LINE"),
            (str(bad.GOOD_PATIENTS + 3), "NOT_A_NUMBER"),
        ]


def test_no_identifier_reaches_any_output_file(tmp_path):
    rows = bad.good_rows()
    note = bad.hba1c(1, "Seen by Testfirst1 Testlast1", "")
    note[7] = "text"
    rows["observations"].append(note)
    _, con = build(tmp_path, rows)
    with con:
        everything = "".join(str(con.execute(f"SELECT * FROM {t}").fetchall()) for t in bad.HEADERS)
    everything += "".join((tmp_path / "out" / f).read_text() for f in OUTPUTS[1:])
    for row in rows["patients"]:
        for secret in (row[0], row[1], row[3], row[4], row[5], row[7], row[8], row[16]):
            assert secret not in everything
    assert bad.new_id("payer") not in everything and bad.new_id("visit1") not in everything


def test_self_audit_blocks_a_leak_and_keeps_the_old_output(tmp_path):
    _, con = build(tmp_path, bad.good_rows())
    con.close()
    before = (tmp_path / "out" / "clinical.duckdb").read_bytes()
    rows = bad.good_rows()
    rows["medications"][0][11] = rows["patients"][0][3]  # an SSN in the reason code column
    with pytest.raises(PrivacyError, match=r"SSN in medications\.reason_code"):
        build(tmp_path, rows)
    assert (tmp_path / "out" / "clinical.duckdb").read_bytes() == before


def test_ids_and_shifts_are_stable_and_shifts_are_equal_within_a_patient(tmp_path):
    rows = bad.good_rows()
    _, one = build(tmp_path, rows, "one")
    _, two = build(tmp_path, rows, "two")
    sql = "SELECT patient_id, birth_date FROM patients ORDER BY 1"
    with one, two:
        assert one.execute(sql).fetchall() == two.execute(sql).fetchall()
        gaps = one.execute(
            """SELECT DISTINCT m.start_date - c.start_date, o.date - m.start_date, c.start_date - p.birth_date
               FROM patients p JOIN conditions c USING (patient_id) JOIN medications m USING (patient_id)
               JOIN observations o USING (patient_id)"""
        ).fetchall()
        assert len(gaps) == 1
        assert one.execute("SELECT count(DISTINCT birth_date) FROM patients").fetchone()[0] > 1


def test_missing_file_or_column_is_explained(tmp_path):
    folder = bad.write_folder(tmp_path / "data", bad.good_rows())
    (folder / "conditions.csv").unlink()
    (folder / "patients.csv").write_text("Id,FIRST\n")
    with pytest.raises(InputError, match=r"no column.*conditions\.csv is missing"):
        run(folder, tmp_path / "out", tmp_path / "k.key")


def test_nine_is_refused_and_ten_is_answered(tmp_path):
    rows = bad.good_rows()
    rows["conditions"] = rows["conditions"][:10]
    rows["medications"] = rows["medications"][:9]
    _, con = build(tmp_path, rows)
    with con:
        ten = Question(criteria=[{"type": "diagnosis", "code": "44054006"}])
        nine = Question(criteria=[{"type": "drug", "name": "metformin"}])
        unknown = Question(criteria=[{"type": "drug", "name": "no such drug"}])
        assert answer(con, ten) == {"status": "ok", "patients": 10}
        assert answer(con, nine)["status"] == "refused"
        assert answer(con, nine) == answer(con, unknown)


@pytest.mark.parametrize(
    "text, name",
    [
        ("24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet", "metformin"),
        ("Metformin hydrochloride 500 MG / sitagliptin 50 MG Oral Tablet", "metformin / sitagliptin"),
        ("Yaz 28 Day Pack", "drospirenone / ethinyl estradiol"),
        ("Carbamazepine[Tegretol]", "carbamazepine"),
        ("Pulmozyme (Dornase Alfa)", "dornase alfa"),
        ("120 ACTUAT Fluticasone propionate 0.044 MG/ACTUAT Metered Dose Inhaler", "fluticasone"),
        ("Acetaminophen/Hydrocodone", "acetaminophen / hydrocodone"),
        ("METFORMIN HCL 500 MG TAB", "metformin"),
        ("metformin ER 500mg tablet", "metformin"),
        ("Glucophage XR 500 MG", "metformin"),
    ],
)
def test_generic_names(text, name):
    assert generic_name(text, BRANDS) == name


@pytest.mark.parametrize("seed", range(4))
def test_pipeline_agrees_with_a_separate_plain_python_answer(tmp_path, seed):
    """Random patients placed close to every limit: age 18, value 5.7 and the first metformin date."""
    pick, rows = random.Random(seed), {table: [] for table in bad.HEADERS}
    for n in range(1, 121):
        start = date(2010, 1, 1) + timedelta(pick.randrange(1500))
        rows["patients"].append(bad.patient(n, str(start - timedelta(18 * 365 + pick.randrange(-6, 16)))))
        if pick.random() < 0.8:
            rows["conditions"].append(bad.diabetes(n))
        for _ in range(pick.randrange(3)):
            rows["medications"].append(bad.metformin(n, f"{start + timedelta(pick.randrange(4))}T09:00:00Z"))
        for _ in range(pick.randrange(4)):
            rows["observations"].append(
                bad.hba1c(
                    n, pick.choice(["5.6", "5.7", "5.8"]), date=f"{start + timedelta(pick.randrange(-1, 4))}T10:00:00Z"
                )
            )
    assert count(tmp_path, rows) == plain_answer(tmp_path / "data") > 0


@pytest.mark.parametrize(
    "damage, kept",
    [
        (lambda line: line.replace(b"Hemo", b'"Hemo', 1), 0),  # a quote that never closes
        (lambda line: line.replace(b"Hemo", b"\xff", 1), 0),  # not UTF-8
        (lambda line: line[:40], 0),  # cut short
        (lambda line: line.replace(b"Hemoglobin A1c/Hemoglobin.total in Blood", b'"Hemo\nglobin"'), 1),
        (lambda line: b"", 0),  # a blank line is not a row
    ],
)
def test_a_damaged_line_never_costs_its_neighbours(tmp_path, damage, kept):
    folder = bad.write_folder(tmp_path / "data", bad.good_rows())
    lines = (folder / "observations.csv").read_bytes().splitlines()
    extra = damage(",".join(bad.hba1c(1, "8.8")).encode())
    (folder / "observations.csv").write_bytes(b"\n".join([*lines[:3], extra, *lines[3:]]) + b"\n")
    rows = run(folder, tmp_path / "out", tmp_path / "k.key", say=lambda _: None)["files"]["observations"]["rows"]
    assert rows["kept"] == bad.GOOD_PATIENTS + kept
    assert rows["in"] == bad.GOOD_PATIENTS + bool(extra)
    assert rows["in"] == rows["kept"] + rows["removed"]


def test_line_numbers_stay_right_after_a_value_with_a_line_break(tmp_path):
    folder = bad.write_folder(tmp_path / "data", bad.good_rows())
    name = "Hemoglobin A1c/Hemoglobin.total in Blood"
    two_lines = ",".join(bad.hba1c(1, "8.8")).replace(name, '"Hemoglobin A1c\nin Blood"')
    with (folder / "observations.csv").open("a") as handle:
        handle.write(two_lines + "\n" + ",".join(bad.hba1c(1, "word")) + "\n")
    run(folder, tmp_path / "out", tmp_path / "k.key", say=lambda _: None)
    with (tmp_path / "out" / "removed_rows.csv").open(newline="") as handle:
        assert [(int(r["line"]), r["rule"]) for r in csv.DictReader(handle)] == [
            (bad.GOOD_PATIENTS + 4, "NOT_A_NUMBER")
        ]


@pytest.mark.parametrize("value, unit, kind", [("54", "mmol/Mol", "numeric"), ("7.1", "%", "text"), ("7.1", "%", "")])
def test_unit_capitals_and_a_wrong_type_label_do_not_lose_a_result(tmp_path, value, unit, kind):
    rows = bad.good_rows()
    add(rows, 50, value=value, unit=unit)
    rows["observations"][-1][7] = kind
    assert count(tmp_path, rows) == bad.GOOD_PATIENTS + 1


def test_a_combination_is_found_by_ingredient_and_by_full_name(tmp_path):
    rows = bad.good_rows()
    for row in rows["medications"]:
        row[6] = "Metformin hydrochloride 500 MG / sitagliptin 50 MG Oral Tablet"
    _, con = build(tmp_path, rows)
    with con:
        for name in ("metformin", "sitagliptin", "metformin / sitagliptin"):
            question = Question(criteria=[{"type": "drug", "name": name}])
            assert answer(con, question) == {"status": "ok", "patients": bad.GOOD_PATIENTS}
