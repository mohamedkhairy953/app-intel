from pathlib import Path
from typing import Any

import pytest

from app_intel.ask import AppToolbox, ModelTurn, ask_app, estimate_cost
from app_intel.budget import BudgetExceededError, check_budget, record_usage, total_spend_usd
from app_intel.citations import extract_citations, verify_citations
from app_intel.eval import EvalQuestion, evaluate_case, load_questions, run_eval
from app_intel.search import RipgrepSearcher
from app_intel.settings import load_settings


class FakeAskModel:
    """Scripted multi-turn model for offline tests of the Ask loop & escalation."""

    def __init__(self, scripts: dict[str, list[ModelTurn]]):
        self.scripts = {k: list(v) for k, v in scripts.items()}
        self.calls: list[tuple[str, str | None, list[tuple[str, dict[str, Any]]] | None]] = []

    def start_session(self, model_name: str, system_prompt: str, tool_schemas: list[dict[str, Any]]) -> dict[str, Any]:
        return {"model": model_name, "step": 0}

    def send(
        self,
        session: dict[str, Any],
        user_message: str | None = None,
        tool_results: list[tuple[str, dict[str, Any]]] | None = None,
    ) -> ModelTurn:
        model_name = session["model"]
        self.calls.append((model_name, user_message, tool_results))
        idx = session["step"]
        session["step"] += 1
        return self.scripts[model_name][idx]


def _seed_analyzed_app(db, tmp_path: Path, package: str = "com.example.demo") -> Path:
    app_dir = tmp_path / "abc1234567890def"
    java_file = app_dir / "com" / "example" / "demo" / "SyncWorker.java"
    java_file.parent.mkdir(parents=True, exist_ok=True)
    java_file.write_text(
        "package com.example.demo;\n"
        "public class SyncWorker {\n"
        "    public void keepAlive() {\n"
        "        // ping every 30s\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    (app_dir / "AndroidManifest.xml").write_text(
        "<manifest package=\"com.example.demo\">\n"
        "    <uses-permission android:name=\"android.permission.INTERNET\"/>\n"
        "</manifest>\n",
        encoding="utf-8",
    )

    db.execute("INSERT INTO apps (package, title) VALUES (%s, %s)", (package, "Demo"))
    vid = db.execute(
        """
        INSERT INTO app_versions (package, version_name, status, apk_sha256, apk_file)
        VALUES (%s, '1.0', 'acquired', 'abc1234567890def', 'ab/demo.apk')
        RETURNING id
        """,
        (package,),
    ).fetchone()[0]
    db.execute(
        """
        INSERT INTO analyses (version_id, status, apk_package, version_code, version_name,
                              min_sdk, target_sdk, app_classes, library_classes, source_dir)
        VALUES (%s, 'done', %s, 10, '1.0', 26, 35, 1, 0, 'abc1234567890def')
        """,
        (vid, package),
    )
    db.execute(
        "INSERT INTO classes (version_id, name, file) VALUES (%s, %s, %s)",
        (vid, "com.example.demo.SyncWorker", "com/example/demo/SyncWorker.java"),
    )
    db.execute(
        "INSERT INTO permissions (version_id, name) VALUES (%s, %s)",
        (vid, "android.permission.INTERNET"),
    )
    db.execute(
        "INSERT INTO urls (version_id, url, host, file, line) VALUES (%s, %s, %s, %s, %s)",
        (vid, "https://api.demo.example/ping", "api.demo.example", "com/example/demo/SyncWorker.java", 4),
    )
    db.commit()
    return tmp_path


def test_extract_and_verify_citations(tmp_path: Path):
    f = tmp_path / "org" / "demo" / "Foo.java"
    f.parent.mkdir(parents=True)
    f.write_text("line1\nline2\nline3\n", encoding="utf-8")

    text = (
        "See `org/demo/Foo.java:2` and `org/demo/Foo.java:1-3`, "
        "plus bad `org/demo/Foo.java:99` and `org/demo/Missing.java:1`."
    )
    extracted = extract_citations(text)
    assert len(extracted) == 4

    report = verify_citations(tmp_path, text)
    assert len(report.verified) == 2
    assert len(report.invalid) == 2
    assert not report.all_valid
    assert report.verified[0].snippet == "line2"


def test_verify_citations_blocks_path_traversal(tmp_path: Path):
    secret = tmp_path / "secret.java"
    secret.write_text("top secret\n", encoding="utf-8")
    app_dir = tmp_path / "app"
    app_dir.mkdir()

    report = verify_citations(app_dir, "Check ../secret.java:1")
    assert len(report.verified) == 0


def test_ask_app_runs_tools_and_verifies_citations(conn, tmp_path: Path):
    sources_root = _seed_analyzed_app(conn, tmp_path)
    model = FakeAskModel(
        {
            "gemini-2.5-flash": [
                ModelTurn(
                    text=None,
                    tool_calls=[
                        ("find_classes", {"query": "SyncWorker"}),
                        ("read_file", {"file": "com/example/demo/SyncWorker.java", "start_line": 1, "end_line": 10}),
                    ],
                    input_tokens=500,
                    output_tokens=60,
                ),
                ModelTurn(
                    text="SyncWorker implements keep-alive in `com/example/demo/SyncWorker.java:3`.",
                    tool_calls=[],
                    input_tokens=700,
                    output_tokens=40,
                ),
            ]
        }
    )

    result = ask_app(
        conn,
        sources_root,
        RipgrepSearcher(),
        model,
        "com.example.demo",
        "How does Demo keep its connection alive?",
        model_name="gemini-2.5-flash",
        escalate_model="gemini-2.5-pro",
    )

    assert not result.escalated
    assert result.model_used == "gemini-2.5-flash"
    assert result.citations.all_valid
    assert len(result.tool_calls) == 2
    assert result.input_tokens == 1200
    assert result.output_tokens == 100
    assert result.estimated_cost_usd > 0


def test_ask_app_escalates_when_citation_is_invalid(conn, tmp_path: Path):
    sources_root = _seed_analyzed_app(conn, tmp_path)
    model = FakeAskModel(
        {
            "gemini-2.5-flash": [
                ModelTurn(
                    text="It is in `com/example/demo/SyncWorker.java:999`.",
                    tool_calls=[],
                    input_tokens=200,
                    output_tokens=20,
                )
            ],
            "gemini-2.5-pro": [
                ModelTurn(
                    text="Verified: `com/example/demo/SyncWorker.java:3` implements `keepAlive()`.",
                    tool_calls=[],
                    input_tokens=300,
                    output_tokens=30,
                )
            ],
        }
    )

    result = ask_app(
        conn,
        sources_root,
        RipgrepSearcher(),
        model,
        "com.example.demo",
        "Where is keepAlive?",
        model_name="gemini-2.5-flash",
        escalate_model="gemini-2.5-pro",
    )

    assert result.escalated
    assert result.model_used == "gemini-2.5-pro"
    assert result.citations.all_valid
    assert result.citations.verified[0].line == 3


def test_eval_runs_and_scores_cases(conn, tmp_path: Path):
    sources_root = _seed_analyzed_app(conn, tmp_path)
    model = FakeAskModel(
        {
            "gemini-3.5-flash-lite": [
                ModelTurn(
                    text="The ping endpoint is in `com/example/demo/SyncWorker.java:4` using keepAlive.",
                    tool_calls=[],
                    input_tokens=100,
                    output_tokens=20,
                )
            ]
        }
    )
    q = EvalQuestion(
        id="demo-1",
        package="com.example.demo",
        question="Where is keepAlive?",
        expected_files=("SyncWorker.java",),
        expected_keywords=("keepalive",),
    )
    report = run_eval(conn, sources_root, RipgrepSearcher(), model, [q], escalate_model=None)
    assert report.total == 1
    assert report.passed == 1
    assert report.citation_pass == 1


def test_settings_resolves_gemini_key_from_file_or_env(tmp_path: Path):
    key_file = tmp_path / "gemini.key"
    key_file.write_text("AIza-from-file\n", encoding="utf-8")

    s_file = load_settings(env={"APP_INTEL_GEMINI_KEY_FILE": str(key_file)}, project_dir=tmp_path)
    assert s_file.resolve_gemini_api_key() == "AIza-from-file"

    s_env = load_settings(
        env={"GEMINI_API_KEY": "AIza-from-env", "APP_INTEL_GEMINI_KEY_FILE": str(key_file)},
        project_dir=tmp_path,
    )
    assert s_env.resolve_gemini_api_key() == "AIza-from-env"


def test_pilot_eval_questions_json_loads_cleanly():
    questions = load_questions(Path("eval/questions.json"))
    assert len(questions) == 25
    assert estimate_cost("gemini-2.5-flash-lite", 1_000_000, 1_000_000) == 0.50


def test_budget_blocks_calls_when_cap_reached(conn, tmp_path: Path):
    sources_root = _seed_analyzed_app(conn, tmp_path)
    record_usage(
        conn,
        kind="ask",
        package="com.example.demo",
        model="gemini-2.5-flash",
        input_tokens=1000,
        output_tokens=200,
        estimated_cost_usd=15.0,
    )
    assert total_spend_usd(conn) == 15.0

    model = FakeAskModel({"gemini-2.5-flash": []})
    with pytest.raises(BudgetExceededError):
        ask_app(
            conn,
            sources_root,
            RipgrepSearcher(),
            model,
            "com.example.demo",
            "Where is keepAlive?",
            budget_usd=15.0,
        )
    assert model.calls == []


def test_ask_records_usage_and_eval_stops_early_on_budget(conn, tmp_path: Path):
    sources_root = _seed_analyzed_app(conn, tmp_path)
    model = FakeAskModel(
        {
            "gemini-3.5-flash-lite": [
                ModelTurn(
                    text="See `com/example/demo/SyncWorker.java:3` keepAlive.",
                    tool_calls=[],
                    input_tokens=1_000_000,  # $0.15
                    output_tokens=0,
                ),
            ]
        }
    )
    q1 = EvalQuestion(id="q1", package="com.example.demo", question="Q1")
    q2 = EvalQuestion(id="q2", package="com.example.demo", question="Q2")

    report = run_eval(
        conn,
        sources_root,
        RipgrepSearcher(),
        model,
        [q1, q2],
        escalate_model=None,
        budget_usd=0.10,
    )
    assert report.total == 2
    assert report.cases[0].passed
    assert not report.cases[1].passed
    assert "spend cap reached" in (report.cases[1].error or "")
    assert total_spend_usd(conn) >= 0.15


def test_settings_budget_parsing(tmp_path: Path):
    assert load_settings(env={}, project_dir=tmp_path).budget_usd == 15.0
    assert load_settings(env={"APP_INTEL_BUDGET_USD": "5.5"}, project_dir=tmp_path).budget_usd == 5.5
    assert load_settings(env={"APP_INTEL_BUDGET_USD": "off"}, project_dir=tmp_path).budget_usd is None


def test_semantic_search_tool_returns_hits(conn, seed_version, fake_embedder):
    from app_intel import db
    from app_intel.embeddings import vector_literal

    app_dir = seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    vec = fake_embedder.embed(["TotpCodeGenerator (a.b.c): makes one time password codes"])[0]
    conn.execute(
        """INSERT INTO class_summaries (version_id, file, class_name, suggested_name, summary, model, embedding)
           VALUES (%s, 'a/b/c.java', 'a.b.c', 'TotpCodeGenerator', 'makes one time password codes', 'm', %s::vector)""",
        (version.version_id, vector_literal(vec)),
    )
    conn.commit()
    toolbox = AppToolbox(conn, version, app_dir, RipgrepSearcher(), embedder=fake_embedder)

    result, summary = toolbox.dispatch("semantic_search", {"query": "one time password"})

    assert result["results"][0]["file"] == "a/b/c.java"
    assert result["results"][0]["suggested_name"] == "TotpCodeGenerator"
    assert summary == "1 results"


def test_semantic_search_tool_explains_when_there_are_no_summaries(conn, seed_version, fake_embedder):
    from app_intel import db

    app_dir = seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    toolbox = AppToolbox(conn, version, app_dir, RipgrepSearcher(), embedder=fake_embedder)

    result, _ = toolbox.dispatch("semantic_search", {"query": "anything"})

    assert result["results"] == []
    assert "app-intel summarize" in result["note"]


def _seed_manifest(conn, seed_version):
    from app_intel import db

    app_dir = seed_version()
    (app_dir / "AndroidManifest.xml").write_text(
        '<manifest>\n'
        '    <uses-permission android:name="android.permission.INTERNET"/>\n'
        '    <application>\n'
        '        <service\n'
        '            android:name="com.example.demo.SyncService"\n'
        '            android:exported="true"/>\n'
        '    </application>\n'
        '</manifest>\n',
        encoding="utf-8",
    )
    version = db.resolve_version(conn, "com.example.demo")
    conn.execute("INSERT INTO permissions (version_id, name) VALUES (%s, 'android.permission.INTERNET')", (version.version_id,))
    conn.execute(
        "INSERT INTO components (version_id, kind, name, exported) VALUES (%s, 'service', 'com.example.demo.SyncService', true)",
        (version.version_id,),
    )
    conn.commit()
    return AppToolbox(conn, version, app_dir, RipgrepSearcher())


def test_get_manifest_reports_the_manifest_line_of_each_item(conn, seed_version):
    toolbox = _seed_manifest(conn, seed_version)

    result, _ = toolbox.dispatch("get_manifest", {})

    assert result["permissions"] == [{"name": "android.permission.INTERNET", "line": 2}]
    assert result["components"][0]["name"] == "com.example.demo.SyncService"
    assert result["components"][0]["line"] == 5


def test_query_facts_components_and_permissions_carry_manifest_lines(conn, seed_version):
    toolbox = _seed_manifest(conn, seed_version)

    comps, _ = toolbox.dispatch("query_facts", {"kind": "components"})
    perms, _ = toolbox.dispatch("query_facts", {"kind": "permissions"})

    assert comps["rows"][0]["line"] == 5 and comps["rows"][0]["file"] == "AndroidManifest.xml"
    assert perms["rows"][0]["line"] == 2
