"""PostgreSQL schema setup."""

from importlib import resources

import psycopg


def init(conn: psycopg.Connection) -> None:
    """Create any missing tables. Existing tables and their rows are left alone."""
    schema = resources.files("app_intel").joinpath("schema.sql").read_text(encoding="utf-8")
    conn.execute(schema)
