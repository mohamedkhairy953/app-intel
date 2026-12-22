"""PostgreSQL schema setup and shared catalog queries."""

from dataclasses import dataclass
from importlib import resources

import psycopg


class VersionNotFoundError(LookupError):
    """No analyzed version matched the requested package/version."""


@dataclass(frozen=True)
class AnalyzedVersion:
    version_id: int
    package: str
    version_name: str
    version_code: int | None
    apk_file: str | None
    source_dir: str


def init(conn: psycopg.Connection) -> None:
    """Create any missing tables. Existing tables and their rows are left alone."""
    schema = resources.files("app_intel").joinpath("schema.sql").read_text(encoding="utf-8")
    conn.execute(schema)


def resolve_version(
    conn: psycopg.Connection, package: str, version_name: str | None = None
) -> AnalyzedVersion:
    """Return the latest finished analysis for `package` (or the requested `version_name`)."""
    sql = """
        SELECT v.id, v.package, v.version_name, a.version_code, v.apk_file, a.source_dir
        FROM app_versions v
        JOIN analyses a ON a.version_id = v.id
        WHERE v.package = %s AND a.status = 'done'
    """
    params: list[object] = [package]
    if version_name is not None:
        sql += " AND v.version_name = %s"
        params.append(version_name)
    sql += " ORDER BY a.version_code DESC NULLS LAST, v.id DESC LIMIT 1"

    row = conn.execute(sql, params).fetchone()
    if row is None:
        target = f"{package} {version_name}" if version_name else package
        raise VersionNotFoundError(
            f"No finished analysis for {target}. Run: app-intel analyze"
        )
    return AnalyzedVersion(*row)


def list_analyzed_versions(conn: psycopg.Connection) -> dict[str, list[str]]:
    """Map each package with a finished analysis to its version names, newest first."""
    rows = conn.execute(
        """
        SELECT v.package, v.version_name
        FROM app_versions v
        JOIN analyses a ON a.version_id = v.id
        WHERE a.status = 'done'
        ORDER BY v.package, a.version_code DESC NULLS LAST, v.id DESC
        """
    ).fetchall()
    catalog: dict[str, list[str]] = {}
    for package, version_name in rows:
        catalog.setdefault(package, []).append(version_name)
    return catalog

