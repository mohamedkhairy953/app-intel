"""Build the Tier 2 deep index (DEX class hierarchy, methods, call graph, and line map)."""

from dataclasses import dataclass, field
from pathlib import Path

import psycopg

from app_intel.apkstore import ApkStore
from app_intel.dex import CallGraphExtractor, DexCallGraph, DexParseError
from app_intel.javalines import map_method_locations


class DeepIndexError(Exception):
    """Deep indexing could not run for the requested app."""


@dataclass
class IndexResult:
    indexed: list[tuple[str, str]] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


def build_deep_index(
    conn: psycopg.Connection,
    apks: ApkStore,
    sources_root: Path,
    extractor: CallGraphExtractor,
    *,
    package: str | None = None,
    force: bool = False,
) -> IndexResult:
    """Index analyzed versions into `dex_classes`, `methods`, `call_edges`, and `deep_indexes`."""
    sources_root = Path(sources_root)

    sql = """
        SELECT v.id, v.package, v.version_name, v.apk_file, a.source_dir
        FROM app_versions v
        JOIN analyses a ON a.version_id = v.id
        LEFT JOIN deep_indexes d ON d.version_id = v.id
        WHERE a.status = 'done'
    """
    params: list[object] = []
    if package is not None:
        sql += " AND v.package = %s"
        params.append(package)
    if not force:
        sql += " AND (d.status IS NULL OR d.status = 'failed')"
    sql += " ORDER BY a.version_code DESC NULLS LAST, v.id DESC"

    queued = conn.execute(sql, params).fetchall()
    if package is not None and not queued:
        has_analysis = conn.execute(
            """
            SELECT 1
            FROM app_versions v
            JOIN analyses a ON a.version_id = v.id
            WHERE v.package = %s AND a.status = 'done'
            LIMIT 1
            """,
            (package,),
        ).fetchone()
        if has_analysis is None:
            raise DeepIndexError(f"No finished analysis for {package}. Run: app-intel analyze")

    result = IndexResult()
    for version_id, pkg, version_name, apk_file, source_dir in queued:
        if not apk_file or not source_dir:
            msg = "Missing APK file or source_dir on analyzed version"
            _record_failure(conn, version_id, msg)
            result.failed[pkg] = msg
            continue

        apk_path = apks.path_for(apk_file)
        app_dir = sources_root / source_dir
        if not apk_path.is_file():
            msg = f"APK missing on disk: {apk_path}"
            _record_failure(conn, version_id, msg)
            result.failed[pkg] = msg
            continue

        try:
            graph = extractor.extract(apk_path)
        except DexParseError as exc:
            _record_failure(conn, version_id, str(exc))
            result.failed[pkg] = str(exc)
            continue

        class_files = dict(
            conn.execute(
                "SELECT name, file FROM classes WHERE version_id = %s", (version_id,)
            ).fetchall()
        )
        locations = map_method_locations(
            app_dir,
            graph.methods,
            {c.class_name for c in graph.classes},
            class_files=class_files,
        )
        _store(conn, version_id, graph, locations)
        result.indexed.append((pkg, version_name))
    return result


def _record_failure(conn: psycopg.Connection, version_id: int, error: str) -> None:
    conn.execute(
        """
        INSERT INTO deep_indexes (version_id, status, error) VALUES (%s, 'failed', %s)
        ON CONFLICT (version_id) DO UPDATE
            SET status = 'failed', error = EXCLUDED.error, indexed_at = now()
        """,
        (version_id, error),
    )
    conn.commit()


def _store(
    conn: psycopg.Connection,
    version_id: int,
    graph: DexCallGraph,
    locations: dict,
) -> None:
    code_methods_count = sum(1 for m in graph.methods if m.is_app and m.has_code)
    mapped_lines_count = sum(
        1
        for m in graph.methods
        if m.is_app and m.has_code and locations[(m.class_name, m.method_name, m.descriptor)].line is not None
    )

    try:
        conn.execute("DELETE FROM call_edges WHERE version_id = %s", (version_id,))
        conn.execute("DELETE FROM methods WHERE version_id = %s", (version_id,))
        conn.execute("DELETE FROM dex_classes WHERE version_id = %s", (version_id,))

        cursor = conn.cursor()
        with cursor.copy(
            "COPY dex_classes (version_id, class_name, superclass, interfaces, is_app) FROM STDIN"
        ) as copy:
            for cls in graph.classes:
                copy.write_row(
                    (version_id, cls.class_name, cls.superclass, list(cls.interfaces), cls.is_app)
                )

        with cursor.copy(
            "COPY methods (version_id, class_name, method_name, descriptor, has_code, is_app, file, line) FROM STDIN"
        ) as copy:
            for m in graph.methods:
                loc = locations[(m.class_name, m.method_name, m.descriptor)]
                copy.write_row(
                    (
                        version_id,
                        m.class_name,
                        m.method_name,
                        m.descriptor,
                        m.has_code,
                        m.is_app,
                        loc.file,
                        loc.line,
                    )
                )

        id_rows = cursor.execute(
            "SELECT class_name, method_name, descriptor, id FROM methods WHERE version_id = %s",
            (version_id,),
        ).fetchall()
        method_ids = {(cls, name, desc): mid for cls, name, desc, mid in id_rows}

        with cursor.copy(
            "COPY call_edges (version_id, caller_id, callee_id, invoke_kinds, call_count) FROM STDIN"
        ) as copy:
            for edge in graph.edges:
                copy.write_row(
                    (
                        version_id,
                        method_ids[edge.caller],
                        method_ids[edge.callee],
                        list(edge.invoke_kinds),
                        edge.call_count,
                    )
                )

        conn.execute(
            """
            INSERT INTO deep_indexes (
                version_id, status, error, methods_count, edges_count,
                code_methods_count, mapped_lines_count
            )
            VALUES (%s, 'done', NULL, %s, %s, %s, %s)
            ON CONFLICT (version_id) DO UPDATE SET
                status = 'done',
                error = NULL,
                indexed_at = now(),
                methods_count = EXCLUDED.methods_count,
                edges_count = EXCLUDED.edges_count,
                code_methods_count = EXCLUDED.code_methods_count,
                mapped_lines_count = EXCLUDED.mapped_lines_count
            """,
            (
                version_id,
                len(graph.methods),
                len(graph.edges),
                code_methods_count,
                mapped_lines_count,
            ),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
