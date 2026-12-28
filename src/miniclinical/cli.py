"""Commands: run, ask, serve, bad-inputs."""

import argparse
import socket
import sys
from collections.abc import Sequence
from pathlib import Path

import uvicorn
from pydantic import ValidationError

from .api import create_app, research_question
from .badinputs import demo
from .database import DATABASE_NAME, open_read_only
from .ingest import InputError
from .pipeline import ReconciliationError, as_markdown, run
from .privacy import PrivacyError
from .query import Question, answer

HOST = "127.0.0.1"  # this computer only, because the service has no login


def find_database(output: str) -> Path:
    database = Path(output) / DATABASE_NAME
    if not database.exists():
        raise InputError(f"{database} does not exist yet. Use the run command first")
    return database


def ask(output: str, question: Question) -> str:
    with open_read_only(find_database(output)) as con:
        result = answer(con, question)
    return f"{result['patients']} patients" if result["status"] == "ok" else str(result["message"])


def serve(output: str, port: int) -> None:
    app = create_app(find_database(output))
    with socket.socket() as probe:
        if probe.connect_ex((HOST, port)) == 0:
            raise InputError(f"port {port} is already in use. Try: miniclinical serve --port {port + 1}")
    print(f"Open http://{HOST}:{port} in your browser. Press Ctrl+C to stop.", flush=True)
    uvicorn.run(app, host=HOST, port=port, log_level="warning")


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="miniclinical", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    with_output = argparse.ArgumentParser(add_help=False)
    with_output.add_argument("--output", default="output", help="folder for the results (default: output)")

    command = commands.add_parser(
        "run", parents=[with_output], help="build the private dataset and answer the research question"
    )
    command.add_argument("--data", required=True, help="folder holding the four CSV files")
    command.add_argument("--key-file", help="secret key (default: ~/.config/miniclinical/pseudonym.key)")

    command = commands.add_parser("ask", parents=[with_output], help="answer a question written as a JSON file")
    command.add_argument("question", help="path to the JSON file")

    command = commands.add_parser("serve", parents=[with_output], help="start the web page and API")
    command.add_argument("--port", type=int, default=8000)

    commands.add_parser("bad-inputs", help="show how the pipeline handles deliberately bad data")
    return parser.parse_args(argv)


def execute(args: argparse.Namespace) -> int:
    """Carry out one command and return the exit code."""
    match args.command:
        case "run":
            print("\n" + as_markdown(run(args.data, args.output, args.key_file)))
            print("Adults with type 2 diabetes and an HbA1c above 5.7% after their first metformin date:")
            print("  " + ask(args.output, research_question()))
        case "ask":
            text = Path(args.question).read_text(encoding="utf-8")
            print(ask(args.output, Question.model_validate_json(text)))
        case "serve":
            serve(args.output, args.port)
        case "bad-inputs":
            return 0 if demo() else 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return execute(parse(argv))
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
        print(f"Invalid question: {problems}", file=sys.stderr)
    except (InputError, PrivacyError, ReconciliationError, OSError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
