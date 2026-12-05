"""Shared fixtures. Database tests use a separate local database, never the pilot's."""

import os

import psycopg
import pytest

TEST_DB_URL = os.environ.get(
    "APP_INTEL_TEST_DB", "postgresql://postgres@localhost:5432/app_intel_test"
)


def _ensure_test_database() -> None:
    name = TEST_DB_URL.rsplit("/", 1)[1]
    admin_url = TEST_DB_URL.rsplit("/", 1)[0] + "/postgres"
    with psycopg.connect(admin_url, autocommit=True) as admin:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (name,)
        ).fetchone()
        if not exists:
            admin.execute(f'CREATE DATABASE "{name}"')


@pytest.fixture
def conn():
    """A connection to an empty, freshly initialised test database."""
    from app_intel import db

    _ensure_test_database()
    with psycopg.connect(TEST_DB_URL) as connection:
        connection.execute("DROP SCHEMA public CASCADE")
        connection.execute("CREATE SCHEMA public")
        db.init(connection)
        connection.commit()
        yield connection
