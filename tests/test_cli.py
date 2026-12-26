from datetime import datetime, timezone

import pytest

from app_intel import cli
from app_intel.acquire import DownloadError
from app_intel.jadx import DecompileError, Decompiled
from app_intel.playstore import StoreListing
from conftest import TEST_DB_URL


@pytest.fixture
def project(conn, tmp_path, monkeypatch):
    """A project folder with an app list, pointed at the test database."""
    (tmp_path / "apps.txt").write_text("com.example.app\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_INTEL_DB", TEST_DB_URL)
    monkeypatch.setenv("APP_INTEL_DELAY", "0")
    monkeypatch.setenv("APP_INTEL_SOURCE", "apk-pure")
    for name in ("APP_INTEL_DATA", "APP_INTEL_APPS"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture
def fake_store(monkeypatch):
    def fetch(package):
        return StoreListing(
            package=package,
            title="Example",
            developer="Example Ltd",
            category="Tools",
            installs=5000,
            rating=4.5,
            version_name="1.0",
            updated_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
        )

    monkeypatch.setattr(cli, "fetch_listing", fetch)


@pytest.fixture
def fake_apkeep(monkeypatch):
    class Downloader:
        def __init__(self, *args, **kwargs):
            pass

        def download(self, package, dest_dir):
            if package == "com.broken":
                raise DownloadError("com.broken is not available")
            path = dest_dir / f"{package}.apk"
            path.write_bytes(b"apk")
            return path

    monkeypatch.setattr(cli, "ApkeepDownloader", Downloader)


MANIFEST = """<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    android:versionCode="42" android:versionName="1.0" package="com.example.app"/>"""


@pytest.fixture
def fake_jadx(monkeypatch):
    class Decompiler:
        def __init__(self, *args, **kwargs):
            pass

        def decompile(self, apk, out_dir):
            if b"broken" in apk.read_bytes():
                raise DecompileError("jadx produced no sources")
            (out_dir / "sources" / "com" / "example" / "app").mkdir(parents=True)
            (out_dir / "sources" / "com" / "example" / "app" / "Main.java").write_text("class Main {}")
            (out_dir / "resources").mkdir()
            (out_dir / "resources" / "AndroidManifest.xml").write_text(MANIFEST)
            return Decompiled(out_dir / "sources", out_dir / "resources", errors=0)

    monkeypatch.setattr(cli, "JadxDecompiler", Decompiler)


def test_analyze_reports_what_it_analyzed(project, fake_store, fake_apkeep, fake_jadx, capsys):
    cli.main(["discover"])
    cli.main(["acquire"])
    capsys.readouterr()

    exit_code = cli.main(["analyze"])

    assert exit_code == 0
    assert "analyzed: com.example.app 1.0" in capsys.readouterr().out
    assert len(list((project / "data" / "sources").rglob("Main.java"))) == 1


def test_analyze_says_when_there_is_nothing_to_do(project, fake_jadx, capsys):
    cli.main(["analyze"])

    assert "Nothing to analyze" in capsys.readouterr().out


def test_analyze_reports_failures_and_fails(project, fake_store, fake_jadx, monkeypatch, capsys):
    class BrokenApk:
        def __init__(self, *args, **kwargs):
            pass

        def download(self, package, dest_dir):
            path = dest_dir / f"{package}.apk"
            path.write_bytes(b"broken")
            return path

    monkeypatch.setattr(cli, "ApkeepDownloader", BrokenApk)
    cli.main(["discover"])
    cli.main(["acquire"])
    capsys.readouterr()

    exit_code = cli.main(["analyze"])

    assert exit_code == 1
    assert "failed: com.example.app: jadx produced no sources" in capsys.readouterr().out


def test_status_shows_analyzed_versions_with_their_class_count(
    project, fake_store, fake_apkeep, fake_jadx, capsys
):
    cli.main(["discover"])
    cli.main(["acquire"])
    cli.main(["analyze"])
    capsys.readouterr()

    cli.main(["status"])

    line = next(l for l in capsys.readouterr().out.splitlines() if "com.example.app" in l)
    assert line.split() == ["com.example.app", "1.0", "analyzed", "3", "B", "1", "app", "classes"]


def test_discover_reports_new_versions(project, fake_store, capsys):
    exit_code = cli.main(["discover"])

    assert exit_code == 0
    assert "new version: com.example.app 1.0" in capsys.readouterr().out


def test_discover_says_when_nothing_changed(project, fake_store, capsys):
    cli.main(["discover"])
    capsys.readouterr()

    cli.main(["discover"])

    assert "No new versions" in capsys.readouterr().out


def test_discover_reports_apps_it_could_not_look_up_and_fails(project, monkeypatch, capsys):
    def fetch(package):
        raise LookupError("App not found")

    monkeypatch.setattr(cli, "fetch_listing", fetch)

    exit_code = cli.main(["discover"])

    assert exit_code == 1
    assert "could not look up com.example.app: LookupError: App not found" in capsys.readouterr().out


def test_discover_explains_a_missing_app_list(project, fake_store, capsys):
    (project / "apps.txt").unlink()

    exit_code = cli.main(["discover"])

    assert exit_code == 2
    out = capsys.readouterr().out
    assert "App list not found" in out
    assert "one package name per line" in out


def test_acquire_downloads_what_discover_queued(project, fake_store, fake_apkeep, capsys):
    cli.main(["discover"])
    capsys.readouterr()

    exit_code = cli.main(["acquire"])

    assert exit_code == 0
    assert "acquired: com.example.app 1.0" in capsys.readouterr().out
    assert len(list((project / "data" / "apks").rglob("*.apk"))) == 1


def test_acquire_reports_failures_and_fails(project, fake_store, fake_apkeep, capsys):
    (project / "apps.txt").write_text("com.broken\n", encoding="utf-8")
    cli.main(["discover"])
    capsys.readouterr()

    exit_code = cli.main(["acquire"])

    assert exit_code == 1
    assert "failed: com.broken: com.broken is not available" in capsys.readouterr().out


def test_acquire_says_when_the_queue_is_empty(project, fake_apkeep, capsys):
    cli.main(["acquire"])

    assert "Nothing to download" in capsys.readouterr().out


def test_status_lists_each_version_and_its_state(project, fake_store, fake_apkeep, capsys):
    cli.main(["discover"])
    cli.main(["acquire"])
    capsys.readouterr()

    cli.main(["status"])

    line = next(l for l in capsys.readouterr().out.splitlines() if "com.example.app" in l)
    assert line.split() == ["com.example.app", "1.0", "acquired", "3", "B"]


def test_status_on_an_empty_catalog_points_to_discover(project, capsys):
    cli.main(["status"])

    assert "No apps yet. Run: app-intel discover" in capsys.readouterr().out


def test_search_runs_ripgrep_on_analyzed_source(project, fake_store, fake_apkeep, fake_jadx, capsys):
    cli.main(["discover"])
    cli.main(["acquire"])
    cli.main(["analyze"])
    capsys.readouterr()

    exit_code = cli.main(["search", "com.example.app", "Main"])

    assert exit_code == 0
    assert "com/example/app/Main.java:1: class Main {}" in capsys.readouterr().out


def test_index_callers_callees_and_status(project, fake_store, monkeypatch, capsys):
    import shutil
    import zipfile
    from pathlib import Path

    fixture_dex = Path(__file__).parent / "fixtures" / "sample.dex"
    fixture_src = Path(__file__).parent / "fixtures" / "dex_sample"

    class SampleDownloader:
        def __init__(self, *args, **kwargs):
            pass

        def download(self, package, dest_dir):
            path = dest_dir / f"{package}.apk"
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("classes.dex", fixture_dex.read_bytes())
            return path

    class SampleDecompiler:
        def __init__(self, *args, **kwargs):
            pass

        def decompile(self, apk, out_dir):
            shutil.copytree(fixture_src, out_dir / "sources", dirs_exist_ok=True)
            (out_dir / "resources").mkdir(parents=True, exist_ok=True)
            (out_dir / "resources" / "AndroidManifest.xml").write_text(MANIFEST, encoding="utf-8")
            return Decompiled(out_dir / "sources", out_dir / "resources", errors=0)

    monkeypatch.setattr(cli, "ApkeepDownloader", SampleDownloader)
    monkeypatch.setattr(cli, "JadxDecompiler", SampleDecompiler)

    cli.main(["discover"])
    cli.main(["acquire"])
    cli.main(["analyze"])
    capsys.readouterr()

    assert cli.main(["index", "com.example.app"]) == 0
    assert "indexed: com.example.app 1.0" in capsys.readouterr().out

    assert cli.main(["callees", "com.example.app", "SampleApp.execute"]) == 0
    callees_out = capsys.readouterr().out
    assert "okhttp3.FakeClient.fetch" in callees_out
    assert "SampleApp.switchBranch" in callees_out

    assert cli.main(["callers", "com.example.app", "SampleApp.switchBranch"]) == 0
    callers_out = capsys.readouterr().out
    assert "com.example.sample.SampleApp.execute" in callers_out

    assert cli.main(["status"]) == 0
    status_out = capsys.readouterr().out
    assert "indexed" in status_out



def test_summarize_takes_a_workers_option_that_defaults_to_six():
    parser = cli._build_parser()
    assert parser.parse_args(["summarize", "com.example.app"]).workers == 6
    assert parser.parse_args(["summarize", "com.example.app", "--workers", "1"]).workers == 1
