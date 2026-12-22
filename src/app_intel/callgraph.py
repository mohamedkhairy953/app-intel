"""Query the Tier 2 call graph (methods, callers with hierarchy/creation hops, callees)."""

import re
from dataclasses import dataclass

import psycopg

from app_intel import db

_ANON_OR_LAMBDA_RE = re.compile(r"\$\d+$|\$\$ExternalSyntheticLambda")
_JADX_RENAMED_PREFIX_RE = re.compile(r"^C\d*$")


def _is_anon_or_inlined(node: "MethodNode") -> bool:
    """Return True for `$1`/lambda classes and R8-repackaged classes inlined into another file."""
    if _ANON_OR_LAMBDA_RE.search(node.class_name):
        return True
    if not node.file or "$" in node.class_name:
        return False
    stem = node.file.rsplit("/", 1)[-1].removesuffix(".java")
    simple = node.class_name.rsplit(".", 1)[-1]
    if stem == simple:
        return False
    if stem.endswith(simple) and _JADX_RENAMED_PREFIX_RE.match(stem[: -len(simple)]):
        return False
    return True


class CallGraphError(Exception):
    """The call graph is not ready or the requested method was not found."""


@dataclass(frozen=True)
class MethodNode:
    id: int
    class_name: str
    method_name: str
    descriptor: str
    is_app: bool
    has_code: bool
    file: str | None
    line: int | None


@dataclass(frozen=True)
class CallHop:
    method: MethodNode
    depth: int
    via: str  # "direct", "override", or "creation"
    via_detail: str | None
    invoke_kinds: tuple[str, ...]
    call_count: int


@dataclass(frozen=True)
class CallQueryResult:
    package: str
    version_name: str
    targets: list[MethodNode]
    hops: list[CallHop]
    truncated: bool = False
    note: str | None = None


def _row_to_node(row: tuple) -> MethodNode:
    return MethodNode(
        id=row[0],
        class_name=row[1],
        method_name=row[2],
        descriptor=row[3],
        is_app=row[4],
        has_code=row[5],
        file=row[6],
        line=row[7],
    )


def _require_deep_index(
    conn: psycopg.Connection, package: str, version_name: str | None
) -> db.AnalyzedVersion:
    try:
        resolved = db.resolve_version(conn, package, version_name)
    except db.VersionNotFoundError as exc:
        raise CallGraphError(str(exc)) from exc

    row = conn.execute(
        "SELECT status FROM deep_indexes WHERE version_id = %s",
        (resolved.version_id,),
    ).fetchone()
    if row is None or row[0] != "done":
        raise CallGraphError(
            f"No deep index for {resolved.package} {resolved.version_name}. "
            f"Run: app-intel index {resolved.package}"
        )
    return resolved


def _parse_query(query: str) -> tuple[str | None, str, str | None]:
    """Split `pkg.Cls.method(Desc)`, `Cls.method`, or `method` into `(class_part, method, desc)`."""
    desc: str | None = None
    head = query.strip()
    if "(" in head:
        idx = head.index("(")
        desc = head[idx:]
        head = head[:idx]
    if "." in head:
        class_part, _, method_name = head.rpartition(".")
        return class_part, method_name, desc
    return None, head, desc


def _class_candidates(class_part: str) -> list[str]:
    bases = [class_part]
    if class_part.startswith("defpackage."):
        bases.append(class_part.removeprefix("defpackage."))
    candidates: list[str] = []
    seen: set[str] = set()
    for base in bases:
        for cand in [base]:
            if cand not in seen:
                seen.add(cand)
                candidates.append(cand)
        dollar_cand = base
        while "." in dollar_cand:
            h, _, t = dollar_cand.rpartition(".")
            dollar_cand = f"{h}${t}"
            if dollar_cand not in seen:
                seen.add(dollar_cand)
                candidates.append(dollar_cand)
    return candidates


def _resolve_methods_for_version(
    conn: psycopg.Connection, version_id: int, query: str, limit: int = 50
) -> list[MethodNode]:
    class_part, method_name, descriptor = _parse_query(query)

    base = """
        SELECT id, class_name, method_name, descriptor, is_app, has_code, file, line
        FROM methods
        WHERE version_id = %s AND method_name = %s
    """
    order_limit = " ORDER BY is_app DESC, class_name, method_name, descriptor LIMIT %s"

    if class_part is None:
        params: list[object] = [version_id, method_name]
        sql = base
        if descriptor is not None:
            sql += " AND descriptor = %s"
            params.append(descriptor)
        params.append(limit)
        return [_row_to_node(r) for r in conn.execute(sql + order_limit, params).fetchall()]

    # Try exact class_name first (including dotted inner classes converted to '$'
    # and jadx's synthetic `defpackage.` prefix stripped for default-package classes).
    candidates = _class_candidates(class_part)

    for exact_cls in candidates:
        params = [version_id, method_name, exact_cls]
        sql = base + " AND class_name = %s"
        if descriptor is not None:
            sql += " AND descriptor = %s"
            params.append(descriptor)
        params.append(limit)
        rows = conn.execute(sql + order_limit, params).fetchall()
        if rows:
            return [_row_to_node(r) for r in rows]

    # Fall back to short class match (e.g. `AppInitialization.onFirstEverAppLaunch`
    # or `Outer.Inner.method` -> `%.Outer$Inner`).
    like_patterns = [f"%.{c}" for c in candidates]
    params = [version_id, method_name, like_patterns]
    sql = base + " AND class_name LIKE ANY(%s)"
    if descriptor is not None:
        sql += " AND descriptor = %s"
        params.append(descriptor)
    params.append(limit)
    rows = conn.execute(sql + order_limit, params).fetchall()
    return [_row_to_node(r) for r in rows]


def find_methods(
    conn: psycopg.Connection,
    package: str,
    query: str,
    *,
    version_name: str | None = None,
    limit: int = 50,
) -> list[MethodNode]:
    """Find indexed methods matching `query` (`pkg.Cls.method(Desc)`, `Cls.method`, or `method`)."""
    resolved = _require_deep_index(conn, package, version_name)
    return _resolve_methods_for_version(conn, resolved.version_id, query, limit=limit)


def find_callees(
    conn: psycopg.Connection,
    package: str,
    target: str,
    *,
    version_name: str | None = None,
    depth: int = 1,
    limit: int = 50,
) -> CallQueryResult:
    """Return methods called by `target`, up to `depth` hops."""
    if depth < 1:
        raise ValueError("depth must be at least 1")
    if limit < 1:
        raise ValueError("limit must be at least 1")

    resolved = _require_deep_index(conn, package, version_name)
    targets = _resolve_methods_for_version(conn, resolved.version_id, target)
    if not targets:
        raise CallGraphError(
            f"Method not found in {resolved.package} {resolved.version_name}: {target}"
        )

    target_ids = [t.id for t in targets]
    rows = conn.execute(
        """
        WITH RECURSIVE walk AS (
            SELECT e.callee_id AS method_id,
                   1 AS depth,
                   e.invoke_kinds,
                   e.call_count,
                   ARRAY[e.caller_id, e.callee_id] AS path
            FROM call_edges e
            WHERE e.version_id = %s AND e.caller_id = ANY(%s)
            UNION ALL
            SELECT e.callee_id,
                   w.depth + 1,
                   e.invoke_kinds,
                   e.call_count,
                   w.path || e.callee_id
            FROM walk w
            JOIN call_edges e
              ON e.version_id = %s AND e.caller_id = w.method_id
            WHERE w.depth < %s
              AND NOT (e.callee_id = ANY(w.path))
        ),
        dedup AS (
            SELECT DISTINCT ON (method_id)
                   method_id, depth, invoke_kinds, call_count
            FROM walk
            ORDER BY method_id, depth ASC, call_count DESC
        )
        SELECT m.id, m.class_name, m.method_name, m.descriptor,
               m.is_app, m.has_code, m.file, m.line,
               d.depth, d.invoke_kinds, d.call_count
        FROM dedup d
        JOIN methods m ON m.id = d.method_id
        ORDER BY d.depth, m.is_app DESC, m.class_name, m.method_name, m.descriptor
        LIMIT %s
        """,
        (resolved.version_id, target_ids, resolved.version_id, depth, limit + 1),
    ).fetchall()

    truncated = len(rows) > limit
    hops = [
        CallHop(
            method=_row_to_node(r[:8]),
            depth=r[8],
            via="direct",
            via_detail=None,
            invoke_kinds=tuple(r[9]),
            call_count=r[10],
        )
        for r in rows[:limit]
    ]
    return CallQueryResult(
        package=resolved.package,
        version_name=resolved.version_name,
        targets=targets,
        hops=hops,
        truncated=truncated,
    )


def _ancestor_classes(
    conn: psycopg.Connection, version_id: int, class_name: str, max_hops: int = 20
) -> list[str]:
    """Return superclasses and implemented interfaces in breadth-first order."""
    seen: set[str] = {class_name}
    ancestors: list[str] = []
    frontier: list[str] = [class_name]

    for _ in range(max_hops):
        if not frontier:
            break
        rows = conn.execute(
            """
            SELECT class_name, superclass, interfaces
            FROM dex_classes
            WHERE version_id = %s AND class_name = ANY(%s)
            """,
            (version_id, frontier),
        ).fetchall()
        next_frontier: list[str] = []
        for _cls, superclass, interfaces in rows:
            parents = ([superclass] if superclass else []) + list(interfaces or ())
            for parent in parents:
                if parent and parent not in seen:
                    seen.add(parent)
                    ancestors.append(parent)
                    next_frontier.append(parent)
        frontier = next_frontier
    return ancestors


def find_callers(
    conn: psycopg.Connection,
    package: str,
    target: str,
    *,
    version_name: str | None = None,
    depth: int = 1,
    limit: int = 50,
) -> CallQueryResult:
    """Return callers of `target` up to `depth` hops, following override/creation hops when direct callers are empty."""
    if depth < 1:
        raise ValueError("depth must be at least 1")
    if limit < 1:
        raise ValueError("limit must be at least 1")

    resolved = _require_deep_index(conn, package, version_name)
    targets = _resolve_methods_for_version(conn, resolved.version_id, target)
    if not targets:
        raise CallGraphError(
            f"Method not found in {resolved.package} {resolved.version_name}: {target}"
        )

    visited: set[int] = {t.id for t in targets}
    frontier: list[MethodNode] = list(targets)
    hops: list[CallHop] = []
    truncated = False

    for level in range(1, depth + 1):
        if not frontier:
            break
        frontier_ids = [n.id for n in frontier]
        direct_rows = conn.execute(
            """
            SELECT e.callee_id,
                   m.id, m.class_name, m.method_name, m.descriptor,
                   m.is_app, m.has_code, m.file, m.line,
                   e.invoke_kinds, e.call_count
            FROM call_edges e
            JOIN methods m ON m.id = e.caller_id
            WHERE e.version_id = %s AND e.callee_id = ANY(%s)
            ORDER BY m.is_app DESC, m.class_name, m.method_name, m.descriptor
            """,
            (resolved.version_id, frontier_ids),
        ).fetchall()

        direct_by_callee: dict[int, list[tuple]] = {}
        for row in direct_rows:
            direct_by_callee.setdefault(row[0], []).append(row)

        next_frontier: list[MethodNode] = []
        for node in frontier:
            if node.id in direct_by_callee:
                for row in direct_by_callee[node.id]:
                    caller = _row_to_node(row[1:9])
                    if caller.id in visited:
                        continue
                    visited.add(caller.id)
                    if len(hops) >= limit:
                        truncated = True
                        break
                    hops.append(
                        CallHop(
                            method=caller,
                            depth=level,
                            via="direct",
                            via_detail=None,
                            invoke_kinds=tuple(row[9]),
                            call_count=row[10],
                        )
                    )
                    next_frontier.append(caller)
                if truncated:
                    break
                continue

            # No direct caller for `node`: follow labelled override & creation hops.
            inferred_found = _collect_inferred_callers(
                conn,
                resolved.version_id,
                node,
                level,
                visited,
                hops,
                next_frontier,
                limit,
            )
            if inferred_found == "truncated":
                truncated = True
                break

        if truncated:
            break
        frontier = next_frontier

    note = None
    if not hops:
        note = "No static callers found (likely a framework entry point, callback, or reflection)."
    return CallQueryResult(
        package=resolved.package,
        version_name=resolved.version_name,
        targets=targets,
        hops=hops,
        truncated=truncated,
        note=note,
    )


def _collect_inferred_callers(
    conn: psycopg.Connection,
    version_id: int,
    node: MethodNode,
    level: int,
    visited: set[int],
    hops: list[CallHop],
    next_frontier: list[MethodNode],
    limit: int,
) -> str:
    if node.method_name in ("<init>", "<clinit>"):
        return "ok"

    # 1. Anonymous / lambda / R8-inlined creation site (`<init>` callers) first,
    #    so specific creation sites are not drowned out by generic interface callers.
    if _is_anon_or_inlined(node):
        creation_rows = conn.execute(
            """
            SELECT m.id, m.class_name, m.method_name, m.descriptor,
                   m.is_app, m.has_code, m.file, m.line,
                   e.invoke_kinds, e.call_count
            FROM methods init_m
            JOIN call_edges e ON e.version_id = init_m.version_id AND e.callee_id = init_m.id
            JOIN methods m ON m.id = e.caller_id
            WHERE init_m.version_id = %s
              AND init_m.class_name = %s
              AND init_m.method_name = '<init>'
            ORDER BY m.is_app DESC, m.class_name, m.method_name, m.descriptor
            """,
            (version_id, node.class_name),
        ).fetchall()
        for row in creation_rows:
            caller = _row_to_node(row[:8])
            if caller.id in visited:
                continue
            visited.add(caller.id)
            if len(hops) >= limit:
                return "truncated"
            hops.append(
                CallHop(
                    method=caller,
                    depth=level,
                    via="creation",
                    via_detail=node.class_name,
                    invoke_kinds=tuple(row[8]),
                    call_count=row[9],
                )
            )
            next_frontier.append(caller)

    # 2. Override / supertype dispatch
    ancestors = _ancestor_classes(conn, version_id, node.class_name)
    if ancestors:
        override_rows = conn.execute(
            """
            SELECT sm.class_name AS supertype,
                   m.id, m.class_name, m.method_name, m.descriptor,
                   m.is_app, m.has_code, m.file, m.line,
                   e.invoke_kinds, e.call_count
            FROM methods sm
            JOIN call_edges e ON e.version_id = sm.version_id AND e.callee_id = sm.id
            JOIN methods m ON m.id = e.caller_id
            WHERE sm.version_id = %s
              AND sm.class_name = ANY(%s)
              AND sm.method_name = %s
              AND sm.descriptor = %s
            ORDER BY m.is_app DESC, m.class_name, m.method_name, m.descriptor
            """,
            (version_id, ancestors, node.method_name, node.descriptor),
        ).fetchall()
        for row in override_rows:
            caller = _row_to_node(row[1:9])
            if caller.id in visited:
                continue
            visited.add(caller.id)
            if len(hops) >= limit:
                return "truncated"
            hops.append(
                CallHop(
                    method=caller,
                    depth=level,
                    via="override",
                    via_detail=row[0],
                    invoke_kinds=tuple(row[9]),
                    call_count=row[10],
                )
            )
            next_frontier.append(caller)

    return "ok"
