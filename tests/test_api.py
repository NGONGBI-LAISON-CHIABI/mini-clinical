import re

import pytest
from fastapi.testclient import TestClient

from miniclinical import badinputs as bad
from miniclinical.api import create_app
from miniclinical.pipeline import run


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    folder = tmp_path_factory.mktemp("api")
    bad.write_folder(folder / "data", bad.good_rows())
    run(folder / "data", folder / "out", folder / "k.key", say=lambda _: None)
    with TestClient(create_app(folder / "out" / "clinical.duckdb")) as test_client:
        yield test_client


def test_research_question(client):
    assert client.get("/research-question").json() == {"status": "ok", "patients": bad.GOOD_PATIENTS}


def test_small_count_is_refused_without_the_number(client):
    reply = client.post("/count", json={"sex": "F", "criteria": [{"type": "diagnosis", "code": "44054006"}]})
    assert reply.status_code == 403 and set(reply.json()) == {"status", "message"}


@pytest.mark.parametrize("body", [
    {}, {"patient_id": "abc", "criteria": [{"type": "diagnosis", "code": "44054006"}]},
    {"criteria": [{"type": "lab", "code": "4548-4", "op": "=", "value": 7.1}]},
    {"criteria": [{"type": "lab", "code": "4548-4", "op": ">"}]},
    {"criteria": [{"type": "diagnosis", "code": "44054006", "when": "after"}]},
])
def test_invalid_questions_are_explained_without_echoing_input(client, body):
    reply = client.post("/count", json=body)
    assert reply.status_code == 422 and reply.json()["status"] == "invalid" and "abc" not in reply.text


def test_catalog_lists_only_common_entries(client):
    catalog = client.get("/catalog").json()
    assert catalog["drugs"] == [{"generic_name": "metformin"}]
    assert [d["code"] for d in catalog["diagnoses"]] == ["44054006"]


def test_docs_page_needs_no_internet(client):
    page = client.get("/docs").text
    links = re.findall(r'(?:src|href)="([^"]+)"', page)
    assert len(links) == 3 and all(link.startswith("/static/") for link in links)
    assert all(client.get(link).status_code == 200 for link in links)
