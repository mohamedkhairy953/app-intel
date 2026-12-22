import hashlib

import pytest

from app_intel.analyze import analyze
from app_intel.apkstore import ApkStore
from app_intel.jadx import DecompileError, Decompiled

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    android:versionCode="42" android:versionName="1.0" package="com.example.app">
    <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="36"/>
    <uses-permission android:name="android.permission.INTERNET"/>
    <application>
        <activity android:name=".MainActivity" android:exported="true"/>
        <service android:name=".SyncService"/>
    </application>
</manifest>
"""

DECOMPILED = {
    "sources/com/example/app/MainActivity.java": (
        'class MainActivity {\n  String api = "https://api.example.com/v1";\n}\n'
    ),
    "sources/okhttp3/OkHttpClient.java": 'class OkHttpClient { String u = "https://square.github.io"; }\n',
    "sources/okhttp3/Request.java": "class Request {}\n",
    "resources/AndroidManifest.xml": MANIFEST,
    "resources/res/values/strings.xml": (
        '<resources><string name="app_name">Example</string></resources>'
    ),
}


class FakeDecompiler:
    """Stands in for jadx: writes the given files as a decompiled tree."""

    def __init__(self, files=DECOMPILED, error=None):
        self.files = files
        self.error = error
        self.calls = []

    def decompile(self, apk, out_dir):
        self.calls.append(apk)
        if self.error:
            raise DecompileError(self.error)
        for relative, text in self.files.items():
            path = out_dir / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return Decompiled(out_dir / "sources", out_dir / "resources", errors=3)


@pytest.fixture
def apks(tmp_path):
    return ApkStore(tmp_path / "apks")


@pytest.fixture
def sources(tmp_path):
    return tmp_path / "sources"


@pytest.fixture
def work(tmp_path):
    return tmp_path / "work"


def acquired(conn, apks, tmp_path, package="com.example.app", content=b"apk-1"):
    """Put a version in the state Acquire leaves it in. Returns the APK's sha256."""
    incoming = tmp_path / f"{package}.apk"
    incoming.write_bytes(content)
    stored = apks.add(incoming)
    conn.execute("INSERT INTO apps (package) VALUES (%s) ON CONFLICT DO NOTHING", (package,))
    conn.execute(
        """
        INSERT INTO app_versions (package, version_name, status, apk_sha256, apk_size, apk_file)
        VALUES (%s, '1.0', 'acquired', %s, %s, %s)
        """,
        (package, stored.sha256, stored.size, stored.path.name),
    )
    conn.commit()
    return stored.sha256


def column(conn, sql):
    return [row[0] for row in conn.execute(sql).fetchall()]


def test_the_apps_own_source_is_kept_and_library_code_is_not(conn, apks, sources, work, tmp_path):
    sha = acquired(conn, apks, tmp_path)

    analyze(conn, FakeDecompiler(), apks, sources, work)

    kept = sorted(p.relative_to(sources / sha[:16]).as_posix() for p in (sources / sha[:16]).rglob("*.*"))
    assert kept == ["AndroidManifest.xml", "com/example/app/MainActivity.java"]


def test_the_analysis_is_recorded_with_the_manifest_facts(conn, apks, sources, work, tmp_path):
    sha = acquired(conn, apks, tmp_path)

    analyze(conn, FakeDecompiler(), apks, sources, work)

    row = conn.execute(
        """
        SELECT status, apk_package, version_code, version_name, min_sdk, target_sdk,
               app_classes, library_classes, decompile_errors, source_dir
        FROM analyses
        """
    ).fetchone()
    assert row == ("done", "com.example.app", 42, "1.0", 24, 36, 1, 2, 3, sha[:16])


def test_permissions_are_recorded(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)

    analyze(conn, FakeDecompiler(), apks, sources, work)

    assert column(conn, "SELECT name FROM permissions") == ["android.permission.INTERNET"]


def test_components_are_recorded(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)

    analyze(conn, FakeDecompiler(), apks, sources, work)

    rows = conn.execute("SELECT kind, name, exported FROM components ORDER BY name").fetchall()
    assert rows == [
        ("activity", "com.example.app.MainActivity", True),
        ("service", "com.example.app.SyncService", None),
    ]


def test_the_libraries_found_are_recorded_as_sdks(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)

    analyze(conn, FakeDecompiler(), apks, sources, work)

    assert conn.execute("SELECT name, classes FROM sdks").fetchall() == [("OkHttp", 2)]


def test_urls_in_the_apps_own_code_are_recorded(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)

    analyze(conn, FakeDecompiler(), apks, sources, work)

    assert conn.execute("SELECT url, host, file, line FROM urls").fetchall() == [
        ("https://api.example.com/v1", "api.example.com", "com/example/app/MainActivity.java", 2)
    ]


def test_string_resources_are_recorded(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)

    analyze(conn, FakeDecompiler(), apks, sources, work)

    assert conn.execute("SELECT name, value FROM strings").fetchall() == [("app_name", "Example")]


def test_the_apps_classes_are_recorded(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)

    analyze(conn, FakeDecompiler(), apks, sources, work)

    assert conn.execute("SELECT name, file FROM classes").fetchall() == [
        ("com.example.app.MainActivity", "com/example/app/MainActivity.java")
    ]


def test_an_app_without_string_resources_is_still_analyzed(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)
    files = {k: v for k, v in DECOMPILED.items() if not k.endswith("strings.xml")}

    analyze(conn, FakeDecompiler(files), apks, sources, work)

    assert column(conn, "SELECT status FROM analyses") == ["done"]
    assert column(conn, "SELECT name FROM strings") == []


def test_a_failed_decompile_is_recorded_with_the_reason(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)

    analyze(conn, FakeDecompiler(error="jadx ran out of memory"), apks, sources, work)

    assert conn.execute("SELECT status, error FROM analyses").fetchall() == [
        ("failed", "jadx ran out of memory")
    ]


def test_an_apk_without_a_manifest_is_a_failed_analysis(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)
    files = {k: v for k, v in DECOMPILED.items() if not k.endswith("AndroidManifest.xml")}

    analyze(conn, FakeDecompiler(files), apks, sources, work)

    status, error = conn.execute("SELECT status, error FROM analyses").fetchone()
    assert status == "failed"
    assert "AndroidManifest.xml" in error


def test_a_manifest_that_cannot_be_read_is_a_failed_analysis(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)
    files = {**DECOMPILED, "resources/AndroidManifest.xml": "<manifest><broken"}

    analyze(conn, FakeDecompiler(files), apks, sources, work)

    status, error = conn.execute("SELECT status, error FROM analyses").fetchone()
    assert status == "failed"
    assert "could not be parsed" in error


def test_one_failure_does_not_stop_the_others(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path, "com.a", b"apk-a")
    acquired(conn, apks, tmp_path, "com.b", b"apk-b")

    class FailsOnFirst(FakeDecompiler):
        def decompile(self, apk, out_dir):
            if not self.calls:
                self.calls.append(apk)
                raise DecompileError("broken apk")
            return super().decompile(apk, out_dir)

    analyze(conn, FailsOnFirst(), apks, sources, work)

    assert column(conn, "SELECT status FROM analyses ORDER BY version_id") == ["failed", "done"]


def test_analyzed_versions_are_not_analyzed_again(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)
    analyze(conn, FakeDecompiler(), apks, sources, work)
    second_run = FakeDecompiler()

    analyze(conn, second_run, apks, sources, work)

    assert second_run.calls == []


def test_a_failed_analysis_is_retried_on_the_next_run(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)
    analyze(conn, FakeDecompiler(error="jadx ran out of memory"), apks, sources, work)

    analyze(conn, FakeDecompiler(), apks, sources, work)

    assert conn.execute("SELECT status, error FROM analyses").fetchall() == [("done", None)]
    assert column(conn, "SELECT name FROM permissions") == ["android.permission.INTERNET"]


def test_versions_not_downloaded_yet_are_skipped(conn, apks, sources, work):
    conn.execute("INSERT INTO apps (package) VALUES ('com.example.app')")
    conn.execute("INSERT INTO app_versions (package, version_name) VALUES ('com.example.app', '1.0')")
    conn.commit()
    decompiler = FakeDecompiler()

    analyze(conn, decompiler, apks, sources, work)

    assert decompiler.calls == []


def test_the_decompiler_is_given_the_stored_apk(conn, apks, sources, work, tmp_path):
    sha = acquired(conn, apks, tmp_path, content=b"the apk")
    decompiler = FakeDecompiler()

    analyze(conn, decompiler, apks, sources, work)

    assert hashlib.sha256(decompiler.calls[0].read_bytes()).hexdigest() == sha


def test_nothing_is_left_in_the_work_folder(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path)

    analyze(conn, FakeDecompiler(), apks, sources, work)

    assert list(work.iterdir()) == []


def test_reports_what_was_analyzed_and_what_failed(conn, apks, sources, work, tmp_path):
    acquired(conn, apks, tmp_path, "com.a", b"apk-a")
    result = analyze(conn, FakeDecompiler(), apks, sources, work)
    assert result.analyzed == [("com.a", "1.0")]

    acquired(conn, apks, tmp_path, "com.b", b"apk-b")
    result = analyze(conn, FakeDecompiler(error="broken apk"), apks, sources, work)
    assert result.failed == {"com.b": "broken apk"}
