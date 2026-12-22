from app_intel import db


def _tables(conn) -> set[str]:
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
    ).fetchall()
    return {r[0] for r in rows}


def test_init_creates_the_catalog_tables(conn):
    assert {"apps", "app_versions"} <= _tables(conn)


import pytest


def test_init_can_run_again_without_losing_data(conn):
    conn.execute("INSERT INTO apps (package) VALUES ('com.example.app')")

    db.init(conn)

    assert conn.execute("SELECT package FROM apps").fetchall() == [("com.example.app",)]


def test_resolve_version_prefers_highest_version_code(conn):
    conn.execute("INSERT INTO apps (package) VALUES ('com.example.app')")
    v1 = conn.execute(
        "INSERT INTO app_versions (package, version_name, status) VALUES ('com.example.app', '1.0', 'acquired') RETURNING id"
    ).fetchone()[0]
    v2 = conn.execute(
        "INSERT INTO app_versions (package, version_name, status) VALUES ('com.example.app', '2.0', 'acquired') RETURNING id"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO analyses (version_id, status, version_code, source_dir) VALUES (%s, 'done', 10, 'dir1')",
        (v1,),
    )
    conn.execute(
        "INSERT INTO analyses (version_id, status, version_code, source_dir) VALUES (%s, 'done', 20, 'dir2')",
        (v2,),
    )
    conn.commit()

    assert db.resolve_version(conn, "com.example.app").version_name == "2.0"
    assert db.resolve_version(conn, "com.example.app", "1.0").version_id == v1


def test_resolve_version_raises_when_missing(conn):
    with pytest.raises(db.VersionNotFoundError):
        db.resolve_version(conn, "com.example.missing")
