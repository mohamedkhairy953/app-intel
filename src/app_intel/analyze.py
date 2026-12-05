"""Analyze: decompile each acquired APK, keep the app's own source, store its facts."""

import shutil
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import psycopg

from app_intel.apkstore import ApkStore
from app_intel.jadx import DecompileError, Decompiled
from app_intel.manifest import ManifestFacts, parse_manifest
from app_intel.resources import parse_string_resources
from app_intel.sourcetree import SourceSplit, split_sources
from app_intel.urls import UrlHit, scan_urls

_FACT_TABLES = ("permissions", "components", "sdks", "urls", "strings", "classes")


class AnalysisError(Exception):
    """The decompiled APK could not be analyzed. The message is stored with the version."""


class Decompiler(Protocol):
    def decompile(self, apk: Path, out_dir: Path) -> Decompiled:
        """Decompile `apk` into `out_dir`, or raise DecompileError."""


@dataclass
class AnalyzeResult:
    analyzed: list[tuple[str, str]] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Facts:
    manifest: ManifestFacts
    strings: dict[str, str]
    split: SourceSplit
    urls: list[UrlHit]
    decompile_errors: int


def analyze(
    conn: psycopg.Connection,
    decompiler: Decompiler,
    apks: ApkStore,
    sources_root: Path,
    work_dir: Path,
) -> AnalyzeResult:
    """Analyze every acquired version that has no finished analysis yet.

    The app's own source ends up in `sources_root/<first 16 hex of the APK
    sha256>/`; library code is counted and dropped. `work_dir` holds the raw
    decompiler output while a version is being processed.
    """
    sources_root = Path(sources_root)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    queued = conn.execute(
        """
        SELECT v.id, v.package, v.version_name, v.apk_sha256, v.apk_file
        FROM app_versions v
        LEFT JOIN analyses a ON a.version_id = v.id
        WHERE v.status = 'acquired' AND (a.status IS NULL OR a.status = 'failed')
        ORDER BY v.id
        """
    ).fetchall()

    result = AnalyzeResult()
    for version_id, package, version_name, sha256, apk_file in queued:
        source_dir = sha256[:16]
        try:
            facts = _analyze_one(
                decompiler, apks.path_for(apk_file), sources_root / source_dir, work_dir
            )
        except (DecompileError, AnalysisError) as exc:
            _record_failure(conn, version_id, str(exc))
            result.failed[package] = str(exc)
            continue
        _store(conn, version_id, source_dir, facts)
        result.analyzed.append((package, version_name))
    return result


def _analyze_one(decompiler: Decompiler, apk: Path, app_dir: Path, work_dir: Path) -> _Facts:
    if app_dir.exists():  # a retry starts clean
        shutil.rmtree(app_dir)

    with tempfile.TemporaryDirectory(dir=work_dir) as scratch:
        decompiled = decompiler.decompile(apk, Path(scratch) / "out")

        manifest_file = decompiled.resources_dir / "AndroidManifest.xml"
        if not manifest_file.is_file():
            raise AnalysisError("The decompiled APK has no AndroidManifest.xml")
        strings_file = decompiled.resources_dir / "res" / "values" / "strings.xml"
        try:
            manifest = parse_manifest(manifest_file.read_text(encoding="utf-8", errors="replace"))
            strings = (
                parse_string_resources(strings_file.read_text(encoding="utf-8", errors="replace"))
                if strings_file.is_file()
                else {}
            )
        except ET.ParseError as exc:
            raise AnalysisError(f"A decoded XML file could not be parsed: {exc}") from exc

        split = split_sources(decompiled.sources_dir, app_dir)
        app_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(manifest_file, app_dir / "AndroidManifest.xml")

    return _Facts(
        manifest=manifest,
        strings=strings,
        split=split,
        urls=scan_urls(app_dir),
        decompile_errors=decompiled.errors,
    )


def _record_failure(conn: psycopg.Connection, version_id: int, error: str) -> None:
    conn.execute(
        """
        INSERT INTO analyses (version_id, status, error) VALUES (%s, 'failed', %s)
        ON CONFLICT (version_id) DO UPDATE
            SET status = 'failed', error = EXCLUDED.error, analyzed_at = now()
        """,
        (version_id, error),
    )
    conn.commit()


def _store(conn: psycopg.Connection, version_id: int, source_dir: str, facts: _Facts) -> None:
    manifest, split = facts.manifest, facts.split
    try:
        for table in _FACT_TABLES:
            conn.execute(f"DELETE FROM {table} WHERE version_id = %s", (version_id,))
        conn.execute(
            """
            INSERT INTO analyses (
                version_id, status, error, apk_package, version_code, version_name,
                min_sdk, target_sdk, app_classes, library_classes, decompile_errors, source_dir
            )
            VALUES (%s, 'done', NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (version_id) DO UPDATE SET
                status = 'done', error = NULL, analyzed_at = now(),
                apk_package = EXCLUDED.apk_package, version_code = EXCLUDED.version_code,
                version_name = EXCLUDED.version_name, min_sdk = EXCLUDED.min_sdk,
                target_sdk = EXCLUDED.target_sdk, app_classes = EXCLUDED.app_classes,
                library_classes = EXCLUDED.library_classes,
                decompile_errors = EXCLUDED.decompile_errors, source_dir = EXCLUDED.source_dir
            """,
            (
                version_id,
                manifest.package,
                manifest.version_code,
                manifest.version_name,
                manifest.min_sdk,
                manifest.target_sdk,
                len(split.app_classes),
                sum(split.libraries.values()),
                facts.decompile_errors,
                source_dir,
            ),
        )
        cursor = conn.cursor()
        cursor.executemany(
            "INSERT INTO permissions (version_id, name) VALUES (%s, %s)",
            [(version_id, name) for name in manifest.permissions],
        )
        cursor.executemany(
            """
            INSERT INTO components (version_id, kind, name, exported) VALUES (%s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            [(version_id, c.kind, c.name, c.exported) for c in manifest.components],
        )
        cursor.executemany(
            "INSERT INTO sdks (version_id, name, classes) VALUES (%s, %s, %s)",
            [(version_id, name, count) for name, count in split.libraries.items()],
        )
        cursor.executemany(
            "INSERT INTO urls (version_id, url, host, file, line) VALUES (%s, %s, %s, %s, %s)",
            [(version_id, u.url, u.host, u.file, u.line) for u in facts.urls],
        )
        cursor.executemany(
            "INSERT INTO strings (version_id, name, value) VALUES (%s, %s, %s)",
            [(version_id, name, value) for name, value in facts.strings.items()],
        )
        cursor.executemany(
            "INSERT INTO classes (version_id, name, file) VALUES (%s, %s, %s)",
            [(version_id, c.name, c.file) for c in split.app_classes],
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
