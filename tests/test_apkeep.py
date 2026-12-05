import subprocess
from pathlib import Path

import pytest

from app_intel.acquire import DownloadError
from app_intel.apkeep import ApkeepDownloader

INI = Path("C:/secrets/apkeep.ini")


def fake_apkeep(creates=None, output="", returncode=0):
    """A stand-in for running apkeep: optionally writes a file into the output folder."""
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if creates:
            (Path(command[-1]) / creates).write_bytes(b"apk")
        return subprocess.CompletedProcess(command, returncode, stdout=output)

    run.calls = calls
    return run


def test_google_play_downloads_use_the_credentials_file(tmp_path):
    run = fake_apkeep(creates="com.example.app.apk")
    downloader = ApkeepDownloader("apkeep", source="google-play", ini=INI, run=run)

    downloader.download("com.example.app", tmp_path)

    assert run.calls == [
        ["apkeep", "-a", "com.example.app", "-d", "google-play", "-i", str(INI), str(tmp_path)]
    ]


def test_mirror_downloads_need_no_credentials(tmp_path):
    run = fake_apkeep(creates="com.example.app.xapk")
    downloader = ApkeepDownloader("apkeep", source="apk-pure", run=run)

    downloader.download("com.example.app", tmp_path)

    assert run.calls == [["apkeep", "-a", "com.example.app", "-d", "apk-pure", str(tmp_path)]]


def test_returns_the_downloaded_file(tmp_path):
    downloader = ApkeepDownloader(
        "apkeep", source="apk-pure", run=fake_apkeep(creates="com.example.app.xapk")
    )

    assert downloader.download("com.example.app", tmp_path) == tmp_path / "com.example.app.xapk"


def test_no_file_means_the_download_failed_even_if_apkeep_exits_cleanly(tmp_path):
    run = fake_apkeep(output="Could not download com.example.app. Skipping...\n")
    downloader = ApkeepDownloader("apkeep", source="apk-pure", run=run)

    with pytest.raises(DownloadError, match="Could not download com.example.app"):
        downloader.download("com.example.app", tmp_path)


def test_a_nonzero_exit_is_a_failed_download(tmp_path):
    run = fake_apkeep(creates="com.example.app.apk", output="boom", returncode=2)
    downloader = ApkeepDownloader("apkeep", source="apk-pure", run=run)

    with pytest.raises(DownloadError, match="boom"):
        downloader.download("com.example.app", tmp_path)


def test_the_token_never_appears_in_a_failure_message(tmp_path):
    run = fake_apkeep(output="auth failed for aas_et/SECRET-token_123 at Google\n")
    downloader = ApkeepDownloader("apkeep", source="google-play", ini=INI, run=run)

    with pytest.raises(DownloadError) as failure:
        downloader.download("com.example.app", tmp_path)

    assert "SECRET" not in str(failure.value)
    assert "auth failed" in str(failure.value)


def test_google_play_without_a_credentials_file_is_rejected():
    with pytest.raises(ValueError, match="credentials"):
        ApkeepDownloader("apkeep", source="google-play")
