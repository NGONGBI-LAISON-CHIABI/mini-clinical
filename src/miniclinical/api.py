"""The query service: a web page and an API. Patients only ever appear as counts of 10 or more, or as a refusal."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .database import Connection, open_read_only
from .query import SMALLEST_COUNT, Question, answer
from .rules import RULES

PACKAGE = Path(__file__).parent
RESEARCH_QUESTION = PACKAGE / "questions" / "metformin_hba1c.json"
STATIC = PACKAGE / "static"
TITLE = "Mini Clinical Data Platform"

# What can be asked about: {name in the catalog: (table, columns)}. The first column must not be blank.
LISTINGS = {
    "diagnoses": ("conditions", ("code", "name")),
    "drugs": ("medications", ("generic_name",)),
    "labs": ("observations", ("code", "name", "unit")),
}
Catalog = dict[str, list[dict[str, Any]]]


def research_question() -> Question:
    """The hackathon question, stored as an ordinary question file."""
    return Question.model_validate_json(RESEARCH_QUESTION.read_text(encoding="utf-8"))


def list_catalog(con: Connection) -> Catalog:
    """List what can be asked about. An entry with too few patients is left out, so a rare one is not revealed."""
    catalog = {}
    for key, (table, columns) in LISTINGS.items():
        selected = ", ".join(columns)
        rows = con.execute(
            f"""SELECT {selected} FROM {table} WHERE {columns[0]} IS NOT NULL
                GROUP BY {selected} HAVING count(DISTINCT patient_id) >= {SMALLEST_COUNT} ORDER BY ALL"""
        ).fetchall()
        catalog[key] = [dict(zip(columns, row, strict=True)) for row in rows]
    return catalog


def reply(request: Request, question: Question) -> JSONResponse:
    result = answer(request.app.state.db.cursor(), question)
    return JSONResponse(result, status_code=200 if result["status"] == "ok" else 403)


async def explain_invalid(_: Request, error: Exception) -> JSONResponse:
    """Say which field is wrong without echoing what was typed."""
    assert isinstance(error, RequestValidationError)
    problems = [{"field": ".".join(map(str, e["loc"][1:])), "problem": e["msg"]} for e in error.errors()]
    return JSONResponse({"status": "invalid", "problems": problems}, status_code=422)


def add_pages(app: FastAPI) -> None:
    """Add the web page and the API page. Both load every file from here, so they work offline."""
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    def home() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/docs", include_in_schema=False)
    def docs() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url="/openapi.json",
            title=TITLE,
            swagger_js_url="/static/swagger-ui-bundle.js",
            swagger_css_url="/static/swagger-ui.css",
            swagger_favicon_url="/static/favicon-32x32.png",
        )


def create_app(database: str | Path) -> FastAPI:
    """Serve the dataset built by the pipeline, with the report.json that sits beside it."""
    report_file = Path(database).with_name("report.json")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with open_read_only(database) as app.state.db:
            yield

    app = FastAPI(
        title=TITLE,
        version=version("miniclinical"),
        description=f"Counts only. Any count under {SMALLEST_COUNT} is refused.",
        docs_url=None,
        lifespan=lifespan,
    )
    app.add_exception_handler(RequestValidationError, explain_invalid)
    add_pages(app)

    @app.post("/count", summary="Count patients by diagnosis, drug or lab value")
    def count(request: Request, question: Question) -> JSONResponse:
        return reply(request, question)

    @app.get("/research-question", summary="Answer the hackathon question")
    def research(request: Request) -> JSONResponse:
        return reply(request, research_question())

    @app.get("/catalog", summary="Diagnoses, drugs and labs you can ask about")
    def catalog(request: Request) -> Catalog:
        return list_catalog(request.app.state.db.cursor())

    @app.get("/data-quality", summary="Rows read, kept, removed and changed, with the reason for each")
    def data_quality() -> dict[str, Any]:
        """Row counts from the last pipeline run. They describe the files, not the patients."""
        if not report_file.is_file():
            raise HTTPException(404, "report.json is missing. Use the run command to create it.")
        return {**json.loads(report_file.read_text(encoding="utf-8")), "rules": RULES}

    return app
