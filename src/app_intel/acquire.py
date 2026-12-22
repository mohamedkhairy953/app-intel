"""Acquire: download the APK of every queued version into the APK store."""

import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import psycopg

from app_intel.apkstore import ApkStore


class DownloadError(Exception):
    """An APK could not be downloaded. The message is stored with the version."""


class Downloader(Protocol):
    def download(self, package: str, dest_dir: Path) -> Path:
        """Download the app into `dest_dir` and return the file, or raise DownloadError."""


@dataclass
class AcquireResult:
    acquired: list[tuple[str, str]] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


def acquire(
    conn: psycopg.Connection,
    downloader: Downloader,
    store: ApkStore,
    incoming: Path,
    delay: float = 0,
    sleep: Callable[[float], None] = time.sleep,
) -> AcquireResult:
    """Download every pending version, and retry the ones that failed before.

    Each file lands in a scratch folder under `incoming`, then moves into the
    store under its sha256. `delay` is the pause in seconds between downloads.
    """
    incoming = Path(incoming)
    incoming.mkdir(parents=True, exist_ok=True)
    queued = conn.execute(
        """
        SELECT id, package, version_name FROM app_versions
        WHERE status IN ('pending', 'failed')
        ORDER BY id
        """
    ).fetchall()

    result = AcquireResult()
    for position, (version_id, package, version_name) in enumerate(queued):
        if position and delay:
            sleep(delay)

        with tempfile.TemporaryDirectory(dir=incoming) as scratch:
            try:
                stored = store.add(downloader.download(package, Path(scratch)))
            except DownloadError as exc:
                conn.execute(
                    "UPDATE app_versions SET status = 'failed', error = %s WHERE id = %s",
                    (str(exc), version_id),
                )
                conn.commit()
                result.failed[package] = str(exc)
                continue

        conn.execute(
            """
            UPDATE app_versions
            SET status = 'acquired', apk_sha256 = %s, apk_size = %s, apk_file = %s,
                acquired_at = now(), error = NULL
            WHERE id = %s
            """,
            (stored.sha256, stored.size, stored.path.name, version_id),
        )
        conn.commit()
        result.acquired.append((package, version_name))
    return result
