"""Command line for the pilot: `app-intel discover | acquire | analyze | status`."""

import argparse
import shutil

import psycopg

from app_intel import db
from app_intel.acquire import acquire
from app_intel.analyze import analyze
from app_intel.apkeep import ApkeepDownloader
from app_intel.apkstore import ApkStore
from app_intel.applist import read_app_list
from app_intel.discover import discover
from app_intel.jadx import JadxDecompiler
from app_intel.playstore import fetch_listing
from app_intel.settings import Settings, load_settings


def _discover(conn: psycopg.Connection, settings: Settings) -> int:
    try:
        packages = read_app_list(settings.app_list)
    except FileNotFoundError:
        print(f"App list not found: {settings.app_list}")
        print("Create it with one package name per line, for example: com.example.app")
        return 2

    result = discover(conn, packages, fetch_listing)
    for package, version in result.new_versions:
        print(f"new version: {package} {version}")
    if not result.new_versions:
        print("No new versions.")
    for package, error in result.errors.items():
        print(f"could not look up {package}: {error}")
    return 1 if result.errors else 0


def _acquire(conn: psycopg.Connection, settings: Settings) -> int:
    downloader = ApkeepDownloader(
        settings.apkeep, source=settings.source, ini=settings.apkeep_ini
    )
    result = acquire(
        conn,
        downloader,
        ApkStore(settings.apks_dir),
        settings.incoming_dir,
        delay=settings.delay,
    )
    for package, version in result.acquired:
        print(f"acquired: {package} {version}")
    for package, error in result.failed.items():
        print(f"failed: {package}: {error}")
    if not result.acquired and not result.failed:
        print("Nothing to download.")
    return 1 if result.failed else 0


def _analyze(conn: psycopg.Connection, settings: Settings) -> int:
    # On Windows the launcher is jadx.bat, which is only found by a PATH lookup.
    decompiler = JadxDecompiler(
        shutil.which(settings.jadx) or settings.jadx, threads=settings.jadx_threads
    )
    result = analyze(
        conn, decompiler, ApkStore(settings.apks_dir), settings.sources_dir, settings.work_dir
    )
    for package, version in result.analyzed:
        print(f"analyzed: {package} {version}")
    for package, error in result.failed.items():
        print(f"failed: {package}: {error}")
    if not result.analyzed and not result.failed:
        print("Nothing to analyze.")
    return 1 if result.failed else 0


def _size(size: int | None) -> str:
    if size is None:
        return ""
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KB", "MB", "GB"):
        value /= 1024
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
    raise AssertionError("unreachable")


def _status(conn: psycopg.Connection, settings: Settings) -> int:
    rows = conn.execute(
        """
        SELECT v.package, v.version_name, v.status, v.apk_size, a.status, a.app_classes
        FROM app_versions v
        LEFT JOIN analyses a ON a.version_id = v.id
        ORDER BY v.package, v.id
        """
    ).fetchall()
    if not rows:
        print("No apps yet. Run: app-intel discover")
        return 0
    for package, version, status, size, analysis, app_classes in rows:
        detail = ""
        if analysis == "done":
            status, detail = "analyzed", f"{app_classes} app classes"
        elif analysis == "failed":
            status = "analysis-failed"
        print(f"{package:<40} {version:<18} {status:<15} {_size(size):<10} {detail}".rstrip())
    return 0


COMMANDS = {
    "discover": (_discover, "Look up each app in the list and queue versions not seen before"),
    "acquire": (_acquire, "Download the APK of every queued version"),
    "analyze": (_analyze, "Decompile every downloaded APK and store its facts"),
    "status": (_status, "Show every known version and where it stands"),
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app-intel", description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    for name, (_, help_text) in COMMANDS.items():
        subcommands.add_parser(name, help=help_text)
    args = parser.parse_args(argv)

    settings = load_settings()
    with psycopg.connect(settings.database_url) as conn:
        db.init(conn)
        conn.commit()
        return COMMANDS[args.command][0](conn, settings)
