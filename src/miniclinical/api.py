"""The query service. Three routes, all returning counts or refusals."""
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path

import duckdb
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .query import SMALLEST_COUNT, Question, answer

RESEARCH_QUESTION = Path(__file__).parent / "questions" / "metformin_hba1c.json"
STATIC = Path(__file__).parent / "static"


def research_question():
    return Question.model_validate_json(RESEARCH_QUESTION.read_text())


def create_app(database):
    @asynccontextmanager
    async def lifespan(app):
        app.state.db = duckdb.connect(str(database), read_only=True)
        yield
        app.state.db.close()

    app = FastAPI(title="Mini Clinical Data Platform", lifespan=lifespan, docs_url=None,
                  version=version("miniclinical"),
                  description=f"Counts only. Any count under {SMALLEST_COUNT} is refused.")

    @app.exception_handler(RequestValidationError)
    async def explain(_, error):
        # Say which field is wrong without echoing what was typed.
        problems = [{"field": ".".join(str(p) for p in e["loc"][1:]), "problem": e["msg"]} for e in error.errors()]
        return JSONResponse({"status": "invalid", "problems": problems}, status_code=422)

    def reply(request, question):
        result = answer(request.app.state.db.cursor(), question)
        return JSONResponse(result, status_code=200 if result["status"] == "ok" else 403)

    # Swagger UI is served from this package, so the page works offline or when the CDN is blocked.
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/docs", include_in_schema=False)
    def docs():
        return get_swagger_ui_html(openapi_url=app.openapi_url, title=app.title,
                                   swagger_js_url="/static/swagger-ui-bundle.js",
                                   swagger_css_url="/static/swagger-ui.css",
                                   swagger_favicon_url="/static/favicon-32x32.png")

    @app.get("/", include_in_schema=False)
    def home():
        return RedirectResponse("/docs")

    @app.post("/count", summary="Count patients by diagnosis, drug or lab value")
    def count(request: Request, question: Question):
        return reply(request, question)

    @app.get("/research-question", summary="Answer the hackathon question")
    def research(request: Request):
        return reply(request, research_question())

    @app.get("/catalog", summary="Diagnoses, drugs and labs you can ask about")
    def catalog(request: Request):
        """Only entries with enough patients are listed, so a rare one is not revealed."""
        db, result = request.app.state.db.cursor(), {}
        for key, table, columns in (("diagnoses", "conditions", "code, name"),
                                    ("drugs", "medications", "generic_name"),
                                    ("labs", "observations", "code, name, unit")):
            rows = db.execute(
                f"""SELECT {columns} FROM {table} WHERE {columns.split(', ')[0]} IS NOT NULL
                    GROUP BY {columns} HAVING count(DISTINCT patient_id) >= {SMALLEST_COUNT} ORDER BY ALL""")
            names = [c[0] for c in rows.description]
            result[key] = [dict(zip(names, row)) for row in rows.fetchall()]
        return result

    return app
