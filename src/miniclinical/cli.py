"""Commands: run, ask, serve, bad-inputs."""
import argparse
import sys
from pathlib import Path

import duckdb
from pydantic import ValidationError

from .api import create_app, research_question
from .ingest import InputError
from .pipeline import ReconciliationError, as_markdown, run
from .privacy import PrivacyError
from .query import Question, answer


def ask(output, question):
    database = Path(output) / "clinical.duckdb"
    if not database.exists():
        raise InputError(f"{database} does not exist yet. Use the run command first")
    with duckdb.connect(str(database), read_only=True) as con:
        result = answer(con, question)
    return f"{result['patients']} patients" if result["status"] == "ok" else result["message"]


def parse(argv):
    parser = argparse.ArgumentParser(prog="miniclinical", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("run", help="build the private dataset and answer the research question")
    p.add_argument("--data", required=True, help="folder holding the four CSV files")
    p.add_argument("--output", default="output")
    p.add_argument("--key-file", help="secret key (default: ~/.config/miniclinical/pseudonym.key)")
    p = commands.add_parser("ask", help="answer a question written as a JSON file")
    p.add_argument("question", help="path to the JSON file")
    p.add_argument("--output", default="output")
    p = commands.add_parser("serve", help="start the query service")
    p.add_argument("--output", default="output")
    p.add_argument("--port", type=int, default=8000)
    commands.add_parser("bad-inputs", help="show how the pipeline handles deliberately bad data")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse(argv)
    try:
        if args.command == "run":
            print("\n" + as_markdown(run(args.data, args.output, args.key_file)))
            print("Adults with type 2 diabetes and an HbA1c above 5.7% after their first metformin date:")
            print("  " + ask(args.output, research_question()))
        elif args.command == "ask":
            print(ask(args.output, Question.model_validate_json(Path(args.question).read_text())))
        elif args.command == "serve":
            import uvicorn
            database = Path(args.output) / "clinical.duckdb"
            if not database.exists():
                raise InputError(f"{database} does not exist yet. Use the run command first")
            print(f"Open http://127.0.0.1:{args.port} in your browser. Press Ctrl+C to stop.")
            uvicorn.run(create_app(database), host="127.0.0.1", port=args.port, log_level="warning")
        else:
            from .badinputs import demo
            return 0 if demo() else 1
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
        print(f"Invalid question: {problems}", file=sys.stderr)
        return 2
    except (InputError, PrivacyError, ReconciliationError, OSError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
