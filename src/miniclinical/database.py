"""Small helpers shared by every module that talks to DuckDB."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import duckdb

DATABASE_NAME = "clinical.duckdb"

Connection = duckdb.DuckDBPyConnection


def open_read_only(path: str | Path) -> Connection:
    return duckdb.connect(str(path), read_only=True)


def fetch_row(con: Connection, sql: str, params: Sequence[Any] = ()) -> tuple[Any, ...]:
    """Run a query that returns exactly one row, such as a count, and return that row."""
    # fetchall, not fetchone: DuckDB refuses further work on a connection with a half-read result.
    [row] = con.execute(sql, params).fetchall()
    return tuple(row)


def fetch_value(con: Connection, sql: str, params: Sequence[Any] = ()) -> Any:
    return fetch_row(con, sql, params)[0]
