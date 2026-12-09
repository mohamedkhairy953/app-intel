import pytest

from app_intel.callgraph import (
    CallGraphError,
    find_callees,
    find_callers,
    find_methods,
)


def _seed_graph(conn):
    conn.execute("INSERT INTO apps (package) VALUES ('com.example.app')")
    vid = conn.execute(
        "INSERT INTO app_versions (package, version_name, status) VALUES ('com.example.app', '1.0', 'acquired') RETURNING id"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO analyses (version_id, status, apk_package, version_code, version_name, source_dir) VALUES (%s, 'done', 'com.example.app', 10, '1.0', 'src1')",
        (vid,),
    )
    conn.execute(
        "INSERT INTO deep_indexes (version_id, status, methods_count, edges_count, code_methods_count, mapped_lines_count) VALUES (%s, 'done', 9, 7, 8, 8)",
        (vid,),
    )

    classes = [
        (vid, "com.example.app.Runnable", None, [], False),
        (vid, "com.example.app.BaseHandler", None, [], True),
        (vid, "com.example.app.ImplHandler", "com.example.app.BaseHandler", [], True),
        (vid, "com.example.app.Host$1", None, ["com.example.app.Runnable"], True),
        (vid, "com.example.app.Host", None, [], True),
        (vid, "com.example.app.EntryPoint", None, [], True),
    ]
    for row in classes:
        conn.execute(
            "INSERT INTO dex_classes (version_id, class_name, superclass, interfaces, is_app) VALUES (%s, %s, %s, %s, %s)",
            row,
        )

    methods_data = [
        ("com.example.app.EntryPoint", "onStart", "()V", True, True, "com/example/app/EntryPoint.java", 10),
        ("com.example.app.Host", "launch", "()V", True, True, "com/example/app/Host.java", 20),
        ("com.example.app.Host", "helper", "(I)V", True, True, "com/example/app/Host.java", 30),
        ("com.example.app.Host", "helper", "(Ljava/lang/String;)V", True, True, "com/example/app/Host.java", 35),
        ("com.example.app.Host$1", "<init>", "(Lcom/example/app/Host;)V", True, True, "com/example/app/Host.java", 22),
        ("com.example.app.Host$1", "run", "()V", True, True, "com/example/app/Host.java", 24),
        ("com.example.app.Runnable", "run", "()V", False, False, None, None),
        ("com.example.app.BaseHandler", "handle", "()V", True, True, "com/example/app/BaseHandler.java", 12),
        ("com.example.app.ImplHandler", "handle", "()V", True, True, "com/example/app/ImplHandler.java", 15),
        ("com.example.app.Host", "dispatch", "(Lcom/example/app/BaseHandler;)V", True, True, "com/example/app/Host.java", 40),
        ("com.example.app.Host", "cycleA", "()V", True, True, "com/example/app/Host.java", 50),
        ("com.example.app.Host", "cycleB", "()V", True, True, "com/example/app/Host.java", 55),
    ]
    ids = {}
    for cls, name, desc, has_code, is_app, f, line in methods_data:
        mid = conn.execute(
            """
            INSERT INTO methods (version_id, class_name, method_name, descriptor, has_code, is_app, file, line)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (vid, cls, name, desc, has_code, is_app, f, line),
        ).fetchone()[0]
        ids[(cls, name, desc)] = mid

    edges = [
        (("com.example.app.EntryPoint", "onStart", "()V"), ("com.example.app.Host", "launch", "()V"), ["virtual"], 1),
        (("com.example.app.Host", "launch", "()V"), ("com.example.app.Host$1", "<init>", "(Lcom/example/app/Host;)V"), ["direct"], 1),
        (("com.example.app.Host", "launch", "()V"), ("com.example.app.Runnable", "run", "()V"), ["interface"], 1),
        (("com.example.app.Host$1", "run", "()V"), ("com.example.app.Host", "helper", "(I)V"), ["virtual"], 1),
        (("com.example.app.Host", "dispatch", "(Lcom/example/app/BaseHandler;)V"), ("com.example.app.BaseHandler", "handle", "()V"), ["virtual"], 1),
        (("com.example.app.ImplHandler", "handle", "()V"), ("com.example.app.Host", "helper", "(Ljava/lang/String;)V"), ["virtual"], 2),
        (("com.example.app.Host", "cycleA", "()V"), ("com.example.app.Host", "cycleB", "()V"), ["direct"], 1),
        (("com.example.app.Host", "cycleB", "()V"), ("com.example.app.Host", "cycleA", "()V"), ["direct"], 1),
    ]
    for caller, callee, kinds, count in edges:
        conn.execute(
            "INSERT INTO call_edges (version_id, caller_id, callee_id, invoke_kinds, call_count) VALUES (%s, %s, %s, %s, %s)",
            (vid, ids[caller], ids[callee], kinds, count),
        )
    conn.commit()


def test_find_methods_supports_exact_qualified_short_and_bare_queries(conn):
    _seed_graph(conn)

    assert len(find_methods(conn, "com.example.app", "com.example.app.Host.helper(I)V")) == 1
    assert len(find_methods(conn, "com.example.app", "com.example.app.Host.helper")) == 2
    assert len(find_methods(conn, "com.example.app", "Host.helper")) == 2
    assert len(find_methods(conn, "com.example.app", "launch")) == 1
    assert find_methods(conn, "com.example.app", "Host.1.run")[0].class_name == "com.example.app.Host$1"


def test_find_callees_walks_multihop_and_avoids_cycles(conn):
    _seed_graph(conn)

    res = find_callees(conn, "com.example.app", "EntryPoint.onStart", depth=2)
    assert [(h.method.class_name, h.method.method_name, h.depth) for h in res.hops] == [
        ("com.example.app.Host", "launch", 1),
        ("com.example.app.Host$1", "<init>", 2),
        ("com.example.app.Runnable", "run", 2),
    ]

    cycle = find_callees(conn, "com.example.app", "Host.cycleA", depth=4)
    assert [(h.method.method_name, h.depth) for h in cycle.hops] == [("cycleB", 1)]


def test_find_callers_follows_inferred_override_and_creation_hops_at_every_level(conn):
    _seed_graph(conn)

    # Host.helper(I)V <-direct- Host$1.run <-override(Runnable) & creation(Host$1)- Host.launch <-direct- EntryPoint.onStart
    res = find_callers(conn, "com.example.app", "Host.helper(I)V", depth=3)

    summary = [(h.method.class_name, h.method.method_name, h.depth, h.via, h.via_detail) for h in res.hops]
    assert summary == [
        ("com.example.app.Host$1", "run", 1, "direct", None),
        ("com.example.app.Host", "launch", 2, "creation", "com.example.app.Host$1"),
        ("com.example.app.EntryPoint", "onStart", 3, "direct", None),
    ]

    # Override hop for class inheritance: ImplHandler.handle <-override(BaseHandler)- Host.dispatch
    ov = find_callers(conn, "com.example.app", "ImplHandler.handle", depth=1)
    assert [(h.method.method_name, h.via, h.via_detail) for h in ov.hops] == [
        ("dispatch", "override", "com.example.app.BaseHandler")
    ]


def test_find_callers_handles_defpackage_and_r8_inlined_callbacks(conn):
    _seed_graph(conn)
    vid = conn.execute("SELECT id FROM app_versions WHERE package = 'com.example.app'").fetchone()[0]

    for row in [
        (vid, "hxv", "java.lang.Object", ["com.example.app.Runnable"], True),
        (vid, "if", "java.lang.Object", ["com.example.app.Runnable"], True),
    ]:
        conn.execute(
            "INSERT INTO dex_classes (version_id, class_name, superclass, interfaces, is_app) VALUES (%s, %s, %s, %s, %s)",
            row,
        )

    ids = {}
    for cls, name, desc, f, line in [
        ("hxv", "<init>", "(Lcom/example/app/Host;)V", "com/example/app/Host.java", 60),
        ("hxv", "run", "()V", "com/example/app/Host.java", 62),
        ("if", "<init>", "()V", "defpackage/C0001if.java", 3),
        ("if", "run", "()V", "defpackage/C0001if.java", 4),
    ]:
        ids[(cls, name)] = conn.execute(
            """
            INSERT INTO methods (version_id, class_name, method_name, descriptor, has_code, is_app, file, line)
            VALUES (%s, %s, %s, %s, true, true, %s, %s)
            RETURNING id
            """,
            (vid, cls, name, desc, f, line),
        ).fetchone()[0]

    entry_id = conn.execute(
        "SELECT id FROM methods WHERE version_id = %s AND class_name = 'com.example.app.EntryPoint' AND method_name = 'onStart'",
        (vid,),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO call_edges (version_id, caller_id, callee_id, invoke_kinds, call_count) VALUES (%s, %s, %s, %s, 1)",
        (vid, entry_id, ids[("hxv", "<init>")], ["direct"]),
    )
    conn.execute(
        "INSERT INTO call_edges (version_id, caller_id, callee_id, invoke_kinds, call_count) VALUES (%s, %s, %s, %s, 1)",
        (vid, entry_id, ids[("if", "<init>")], ["direct"]),
    )
    conn.commit()

    # Both bare `hxv.run` and jadx-style `defpackage.hxv.run` resolve.
    assert len(find_methods(conn, "com.example.app", "hxv.run")) == 1
    assert len(find_methods(conn, "com.example.app", "defpackage.hxv.run")) == 1

    # R8-repackaged inlined callback `hxv` prioritizes creation site before generic Runnable override.
    res = find_callers(conn, "com.example.app", "defpackage.hxv.run", depth=1)
    assert [(h.method.class_name, h.method.method_name, h.via, h.via_detail) for h in res.hops] == [
        ("com.example.app.EntryPoint", "onStart", "creation", "hxv"),
        ("com.example.app.Host", "launch", "override", "com.example.app.Runnable"),
    ]

    # Jadx keyword-renamed class `if` in `C0001if.java` is NOT misclassified as an inlined anonymous class.
    kw_res = find_callers(conn, "com.example.app", "if.run", depth=1)
    assert [(h.method.class_name, h.method.method_name, h.via, h.via_detail) for h in kw_res.hops] == [
        ("com.example.app.Host", "launch", "override", "com.example.app.Runnable"),
    ]


def test_find_callers_on_entry_point_returns_explicit_note(conn):
    _seed_graph(conn)

    res = find_callers(conn, "com.example.app", "EntryPoint.onStart")

    assert res.hops == []
    assert res.note and "No static callers" in res.note


def test_requires_deep_index_and_existing_method(conn):
    conn.execute("INSERT INTO apps (package) VALUES ('com.example.plain')")
    conn.commit()
    with pytest.raises(CallGraphError, match="analyze"):
        find_callers(conn, "com.example.plain", "foo")

    _seed_graph(conn)
    with pytest.raises(CallGraphError, match="Method not found"):
        find_callees(conn, "com.example.app", "noSuchMethod")
