from app_intel import db


def _tables(conn) -> set[str]:
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
    ).fetchall()
    return {r[0] for r in rows}


def test_init_creates_the_catalog_tables(conn):
    assert {"apps", "app_versions"} <= _tables(conn)


def test_init_can_run_again_without_losing_data(conn):
    conn.execute("INSERT INTO apps (package) VALUES ('com.example.app')")

    db.init(conn)

    assert conn.execute("SELECT package FROM apps").fetchall() == [("com.example.app",)]
