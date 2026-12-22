"""Shared fixtures. Database tests use a separate local database, never the pilot's."""

import os

import psycopg
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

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


@pytest.fixture
def seed_version(conn, tmp_path):
    """Factory: insert one app version (plus its source tree) into the test database."""

    def _seed(
        package: str = "com.example.demo",
        version_name: str = "1.0",
        version_code: int = 10,
        sha: str = "abc1234567890def",
        analyzed: bool = True,
    ):
        app_dir = tmp_path / sha
        java = app_dir / "com" / "example" / "demo" / "SyncWorker.java"
        java.parent.mkdir(parents=True, exist_ok=True)
        java.write_text(
            "package com.example.demo;\n"
            "public class SyncWorker {\n"
            "    public void keepAlive() {\n"
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        conn.execute(
            "INSERT INTO apps (package, title) VALUES (%s, 'Demo') ON CONFLICT (package) DO NOTHING",
            (package,),
        )
        version_id = conn.execute(
            """
            INSERT INTO app_versions (package, version_name, status, apk_sha256, apk_file)
            VALUES (%s, %s, 'acquired', %s, 'ab/demo.apk') RETURNING id
            """,
            (package, version_name, sha),
        ).fetchone()[0]
        if analyzed:
            conn.execute(
                """
                INSERT INTO analyses (version_id, status, apk_package, version_code, version_name,
                                      min_sdk, target_sdk, app_classes, library_classes, source_dir)
                VALUES (%s, 'done', %s, %s, %s, 26, 35, 1, 0, %s)
                """,
                (version_id, package, version_code, version_name, sha),
            )
        conn.commit()
        return app_dir

    return _seed


@pytest.fixture
def fake_embedder():
    """Deterministic bag-of-words embedder so tests never load the real model."""
    import re
    import zlib

    from app_intel.embeddings import EMBEDDING_DIM

    class FakeEmbedder:
        def embed(self, texts):
            out = []
            for text in texts:
                vec = [0.0] * EMBEDDING_DIM
                for word in re.findall(r"[a-z]+", text.lower()):
                    vec[zlib.crc32(word.encode()) % EMBEDDING_DIM] += 1.0
                norm = sum(x * x for x in vec) ** 0.5 or 1.0
                out.append([x / norm for x in vec])
            return out

    return FakeEmbedder()
