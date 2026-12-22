import subprocess
from pathlib import Path

import pytest

from app_intel.jadx import DecompileError, JadxDecompiler

APK = Path("C:/store/ab/abc.apk")


def fake_jadx(writes_sources=True, output="", returncode=0):
    """A stand-in for running jadx: optionally writes a small decompiled tree."""
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        out_dir = Path(command[command.index("-d") + 1])
        if writes_sources:
            (out_dir / "sources" / "com" / "example").mkdir(parents=True)
            (out_dir / "sources" / "com" / "example" / "Main.java").write_text("class Main {}")
            (out_dir / "resources").mkdir()
            (out_dir / "resources" / "AndroidManifest.xml").write_text("<manifest/>")
        return subprocess.CompletedProcess(command, returncode, stdout=output)

    run.calls = calls
    return run


def test_runs_jadx_on_the_apk(tmp_path):
    run = fake_jadx()

    JadxDecompiler("jadx", threads=4, run=run).decompile(APK, tmp_path / "out")

    assert run.calls == [
        ["jadx", "-d", str(tmp_path / "out"), "-j", "4", "--log-level", "ERROR", str(APK)]
    ]


def test_returns_where_the_sources_and_resources_are(tmp_path):
    decompiled = JadxDecompiler("jadx", run=fake_jadx()).decompile(APK, tmp_path / "out")

    assert decompiled.sources_dir == tmp_path / "out" / "sources"
    assert decompiled.resources_dir == tmp_path / "out" / "resources"
    assert decompiled.errors == 0


def test_partial_decompile_errors_are_counted_not_fatal(tmp_path):
    # jadx exits non-zero whenever any method fails to decompile, which is routine.
    run = fake_jadx(output="ERROR - Method: a.b()\nERROR - finished with errors, count: 347\n", returncode=3)

    decompiled = JadxDecompiler("jadx", run=run).decompile(APK, tmp_path / "out")

    assert decompiled.errors == 347


def test_no_sources_means_the_decompile_failed(tmp_path):
    run = fake_jadx(writes_sources=False, output="ERROR - File not found: abc.apk\n", returncode=1)

    with pytest.raises(DecompileError, match="File not found: abc.apk"):
        JadxDecompiler("jadx", run=run).decompile(APK, tmp_path / "out")
