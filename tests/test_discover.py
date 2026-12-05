from datetime import datetime, timezone

from app_intel.discover import discover
from app_intel.playstore import StoreListing


def listing(package="com.example.app", version="1.0", **overrides) -> StoreListing:
    fields = dict(
        package=package,
        title="Example",
        developer="Example Ltd",
        category="Tools",
        installs=5000,
        rating=4.5,
        version_name=version,
        updated_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
    )
    return StoreListing(**{**fields, **overrides})


def store_with(*listings):
    """A stand-in for the Play Store that knows only the given listings."""
    by_package = {item.package: item for item in listings}

    def fetch(package):
        if package not in by_package:
            raise LookupError(f"{package} is not in the store")
        return by_package[package]

    return fetch


def versions(conn):
    return conn.execute(
        "SELECT package, version_name, status FROM app_versions ORDER BY id"
    ).fetchall()


def test_a_new_app_is_added_to_the_catalog(conn):
    discover(conn, ["com.example.app"], store_with(listing()))

    row = conn.execute(
        "SELECT package, title, developer, category, installs, rating FROM apps"
    ).fetchone()
    assert row == ("com.example.app", "Example", "Example Ltd", "Tools", 5000, 4.5)


def test_a_new_app_gets_a_pending_version(conn):
    discover(conn, ["com.example.app"], store_with(listing(version="1.0")))

    assert versions(conn) == [("com.example.app", "1.0", "pending")]


def test_an_unchanged_version_is_not_queued_again(conn):
    store = store_with(listing(version="1.0"))
    discover(conn, ["com.example.app"], store)

    discover(conn, ["com.example.app"], store)

    assert versions(conn) == [("com.example.app", "1.0", "pending")]


def test_a_new_version_is_queued_alongside_the_old_one(conn):
    discover(conn, ["com.example.app"], store_with(listing(version="1.0")))

    discover(conn, ["com.example.app"], store_with(listing(version="1.1")))

    assert versions(conn) == [
        ("com.example.app", "1.0", "pending"),
        ("com.example.app", "1.1", "pending"),
    ]


def test_catalog_details_are_refreshed_on_every_run(conn):
    discover(conn, ["com.example.app"], store_with(listing(installs=5000)))

    discover(conn, ["com.example.app"], store_with(listing(installs=9000)))

    assert conn.execute("SELECT installs FROM apps").fetchone() == (9000,)


def test_reports_which_versions_are_new(conn):
    store = store_with(listing("com.a", "1.0"), listing("com.b", "2.0"))
    discover(conn, ["com.a"], store)

    result = discover(conn, ["com.a", "com.b"], store)

    assert result.new_versions == [("com.b", "2.0")]


def test_an_app_the_store_cannot_find_does_not_stop_the_others(conn):
    store = store_with(listing("com.b", "2.0"))

    result = discover(conn, ["com.missing", "com.b"], store)

    assert versions(conn) == [("com.b", "2.0", "pending")]
    assert list(result.errors) == ["com.missing"]
    assert "not in the store" in result.errors["com.missing"]


def test_the_store_update_time_is_kept_with_the_version(conn):
    discover(conn, ["com.example.app"], store_with(listing()))

    assert conn.execute("SELECT store_updated_at FROM app_versions").fetchone() == (
        datetime(2026, 11, 1, tzinfo=timezone.utc),
    )
