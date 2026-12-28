import re
import socket

import pytest
from fastapi.testclient import TestClient

from miniclinical import badinputs as bad
from miniclinical.api import create_app
from miniclinical.cli import main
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


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"patient_id": "abc", "criteria": [{"type": "diagnosis", "code": "44054006"}]},
        {"criteria": [{"type": "lab", "code": "4548-4", "op": "=", "value": 7.1}]},
        {"criteria": [{"type": "lab", "code": "4548-4", "op": ">"}]},
        {"criteria": [{"type": "diagnosis", "code": "44054006", "when": "after"}]},
    ],
)
def test_invalid_questions_are_explained_without_echoing_input(client, body):
    reply = client.post("/count", json=body)
    assert reply.status_code == 422 and reply.json()["status"] == "invalid" and "abc" not in reply.text


def test_catalog_lists_only_common_entries(client):
    catalog = client.get("/catalog").json()
    assert catalog["drugs"] == [{"generic_name": "metformin"}]
    assert [d["code"] for d in catalog["diagnoses"]] == ["44054006"]


@pytest.mark.parametrize("path", ["/", "/docs"])
def test_pages_load_nothing_from_other_sites(client, path):
    links = re.findall(r'<(?:script|link)[^>]*(?:src|href)="([^"]+)"', client.get(path).text)
    files = [link for link in links if link != "data:,"]
    assert files and all(link.startswith("/static/") for link in files)
    assert all(client.get(link).status_code == 200 for link in files)


def test_data_quality_accounts_for_every_row_and_explains_every_rule(client):
    report = client.get("/data-quality").json()
    for entry in report["files"].values():
        assert entry["rows"]["in"] == entry["rows"]["kept"] + entry["rows"]["removed"]
        assert set(entry["removed"]) | set(entry["changed_or_flagged"]) <= set(report["rules"])


def test_serve_explains_a_busy_port(tmp_path, capsys):
    (tmp_path / "clinical.duckdb").touch()
    with socket.create_server(("127.0.0.1", 0)) as busy:
        port = busy.getsockname()[1]
        assert main(["serve", "--output", str(tmp_path), "--port", str(port)]) == 2
    assert f"port {port} is already in use" in capsys.readouterr().err
