import hashlib

import pytest

from app_intel.acquire import DownloadError, acquire
from app_intel.apkstore import ApkStore


class FakeDownloader:
    """Stands in for apkeep: writes `<package>.apk`, or fails for unknown packages."""

    def __init__(self, contents: dict[str, bytes]):
        self.contents = contents
        self.requested: list[str] = []

    def download(self, package, dest_dir):
        self.requested.append(package)
        if package not in self.contents:
            raise DownloadError(f"{package} is not available")
        path = dest_dir / f"{package}.apk"
        path.write_bytes(self.contents[package])
        return path


def queue(conn, package="com.example.app", version="1.0", status="pending"):
    conn.execute(
        "INSERT INTO apps (package) VALUES (%s) ON CONFLICT DO NOTHING", (package,)
    )
    conn.execute(
        "INSERT INTO app_versions (package, version_name, status) VALUES (%s, %s, %s)",
        (package, version, status),
    )
    conn.commit()


def statuses(conn):
    return conn.execute(
        "SELECT package, status FROM app_versions ORDER BY id"
    ).fetchall()


@pytest.fixture
def store(tmp_path):
    return ApkStore(tmp_path / "apks")


@pytest.fixture
def incoming(tmp_path):
    return tmp_path / "incoming"


def test_a_pending_version_is_downloaded_into_the_store(conn, store, incoming):
    content = b"signal apk"
    sha = hashlib.sha256(content).hexdigest()
    queue(conn)

    acquire(conn, FakeDownloader({"com.example.app": content}), store, incoming)

    assert statuses(conn) == [("com.example.app", "acquired")]
    assert (store.root / sha[:2] / f"{sha}.apk").read_bytes() == content


def test_the_stored_file_is_recorded_with_the_version(conn, store, incoming):
    content = b"signal apk"
    sha = hashlib.sha256(content).hexdigest()
    queue(conn)

    acquire(conn, FakeDownloader({"com.example.app": content}), store, incoming)

    row = conn.execute(
        "SELECT apk_sha256, apk_size, apk_file, acquired_at IS NOT NULL FROM app_versions"
    ).fetchone()
    assert row == (sha, len(content), f"{sha}.apk", True)


def test_a_failed_download_is_marked_failed_with_the_reason(conn, store, incoming):
    queue(conn, "com.missing")

    acquire(conn, FakeDownloader({}), store, incoming)

    row = conn.execute("SELECT status, error FROM app_versions").fetchone()
    assert row == ("failed", "com.missing is not available")


def test_a_failed_download_does_not_stop_the_others(conn, store, incoming):
    queue(conn, "com.missing")
    queue(conn, "com.b")

    acquire(conn, FakeDownloader({"com.b": b"b"}), store, incoming)

    assert statuses(conn) == [("com.missing", "failed"), ("com.b", "acquired")]


def test_acquired_versions_are_not_downloaded_again(conn, store, incoming):
    queue(conn)
    acquire(conn, FakeDownloader({"com.example.app": b"x"}), store, incoming)
    second_run = FakeDownloader({"com.example.app": b"x"})

    acquire(conn, second_run, store, incoming)

    assert second_run.requested == []


def test_failed_versions_are_retried_on_the_next_run(conn, store, incoming):
    queue(conn)
    acquire(conn, FakeDownloader({}), store, incoming)

    acquire(conn, FakeDownloader({"com.example.app": b"x"}), store, incoming)

    row = conn.execute("SELECT status, error FROM app_versions").fetchone()
    assert row == ("acquired", None)


def test_reports_what_was_acquired_and_what_failed(conn, store, incoming):
    queue(conn, "com.missing")
    queue(conn, "com.b", "2.0")

    result = acquire(conn, FakeDownloader({"com.b": b"b"}), store, incoming)

    assert result.acquired == [("com.b", "2.0")]
    assert result.failed == {"com.missing": "com.missing is not available"}


def test_nothing_is_left_in_the_incoming_folder(conn, store, incoming):
    queue(conn, "com.missing")
    queue(conn, "com.b")

    acquire(conn, FakeDownloader({"com.b": b"b"}), store, incoming)

    assert list(incoming.iterdir()) == []


def test_pauses_between_downloads_but_not_after_the_last(conn, store, incoming):
    queue(conn, "com.a")
    queue(conn, "com.b")
    queue(conn, "com.c")
    pauses = []

    acquire(
        conn,
        FakeDownloader({"com.a": b"a", "com.b": b"b", "com.c": b"c"}),
        store,
        incoming,
        delay=5,
        sleep=pauses.append,
    )

    assert pauses == [5, 5]
