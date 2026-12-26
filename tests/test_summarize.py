import json
import re

from app_intel import db
from app_intel.ask import AskError, ModelTurn
from app_intel.summarize import (
    MAX_SEND_CHARS,
    RATE_LIMIT_WAITS,
    FileJob,
    build_prompt,
    condense,
    embed_pending,
    estimate,
    is_generated,
    pack,
    parse_reply,
    select_files,
    summarize_version,
)


def big(name: str, extra: str = "") -> str:
    body = "".join(f"    int field{i} = {i};\n" for i in range(40))
    return f"package p;\npublic class {name} {{\n{body}{extra}}}\n"


def add_class(conn, version_id, app_dir, class_name, file, text):
    path = app_dir / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    conn.execute(
        "INSERT INTO classes (version_id, name, file) VALUES (%s, %s, %s)",
        (version_id, class_name, file),
    )
    conn.commit()


def test_is_generated():
    assert is_generated("com.x.R", "com/x/R.java")
    assert is_generated("com.x.R$id", "com/x/R.java")
    assert is_generated("com.x.BuildConfig", "com/x/BuildConfig.java")
    assert is_generated("com.x.FooBinding", "com/x/FooBinding.java")
    assert is_generated("com.x.FooFragmentDirections", "com/x/FooFragmentDirections.java")
    assert is_generated("com.x.FooArgs", "com/x/FooArgs.java")
    assert is_generated("com.x.Thing", "com/x/databinding/Thing.java")
    assert not is_generated("com.x.TokenManager", "com/x/TokenManager.java")
    assert not is_generated("a.b.c", "a/b/c.java")


def test_condense_leaves_short_text_alone():
    assert condense("short") == "short"


def test_condense_trims_long_text_and_keeps_late_signatures():
    head = "x" * 5000
    tail = "    public void lateMethod(int a) {\n        doStuff();\n    }\n" + "y" * 3000
    out = condense(head + "\n" + tail)
    assert len(out) <= MAX_SEND_CHARS
    assert out.startswith("x" * 100)
    assert "lateMethod(int a)" in out
    assert "truncated" in out


def test_select_files_filters_and_skips_summarized(conn, seed_version):
    app_dir = seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    add_class(conn, version.version_id, app_dir, "a.b.c", "a/b/c.java", big("c"))
    add_class(conn, version.version_id, app_dir, "a.b.c$d", "a/b/c.java", big("c"))  # same file
    add_class(conn, version.version_id, app_dir, "a.b.tiny", "a/b/tiny.java", "class tiny {}\n")
    add_class(conn, version.version_id, app_dir, "a.b.R", "a/b/R.java", big("R"))
    add_class(conn, version.version_id, app_dir, "a.b.done", "a/b/done.java", big("done"))
    conn.execute(
        "INSERT INTO class_summaries (version_id, file, class_name, suggested_name, summary, model)"
        " VALUES (%s, 'a/b/done.java', 'a.b.done', 'Done', 'did it', 'm')",
        (version.version_id,),
    )
    conn.commit()

    jobs, stats = select_files(conn, app_dir, version.version_id)

    assert [j.file for j in jobs] == ["a/b/c.java"]
    assert jobs[0].class_name == "a.b.c"
    assert stats.generated == 1
    assert stats.too_small == 1
    assert stats.already_done == 1


def job(file, size=100):
    return FileJob(file=file, class_name=file.replace("/", ".").removesuffix(".java"), text="x" * size)


def test_pack_groups_files_up_to_the_character_limit():
    jobs = [job("a.java", 5000), job("b.java", 5000), job("c.java", 5000), job("d.java", 100)]
    batches = pack(jobs, max_chars=12000)
    assert [[j.file for j in b] for b in batches] == [["a.java", "b.java"], ["c.java", "d.java"]]


def test_pack_puts_an_oversized_file_in_its_own_batch():
    batches = pack([job("big.java", 20000), job("s.java", 10)], max_chars=12000)
    assert [[j.file for j in b] for b in batches] == [["big.java"], ["s.java"]]


def test_build_prompt_lists_every_file():
    prompt = build_prompt([job("a/b.java"), job("c/d.java")])
    assert "=== FILE: a/b.java ===" in prompt
    assert "=== FILE: c/d.java ===" in prompt
    assert "JSON array" in prompt


def test_parse_reply_reads_plain_and_fenced_json():
    expected = {"a.java", "b.java"}
    plain = '[{"file": "a.java", "suggested_name": "Alpha", "summary": "Does A."}]'
    fenced = "```json\n" + plain + "\n```"
    assert parse_reply(plain, expected) == {"a.java": ("Alpha", "Does A.")}
    assert parse_reply(fenced, expected) == {"a.java": ("Alpha", "Does A.")}


def test_parse_reply_drops_unknown_files_and_empty_fields_and_junk():
    expected = {"a.java"}
    reply = (
        '[{"file": "zzz.java", "suggested_name": "Z", "summary": "no"},'
        ' {"file": "a.java", "suggested_name": "", "summary": "x"}]'
    )
    assert parse_reply(reply, expected) == {}
    assert parse_reply("not json at all", expected) == {}
    assert parse_reply("", expected) == {}


class FakeSummaryModel:
    """Replies with valid JSON for every file in the prompt, except those in `skip`."""

    def __init__(self, skip=(), fail=False):
        self.skip = set(skip)
        self.fail = fail
        self.calls = []

    def start_session(self, model_name, system_prompt, tool_schemas):
        assert tool_schemas == []
        return {"model": model_name}

    def send(self, session, user_message=None, tool_results=None):
        if self.fail:
            raise AskError("boom")
        files = re.findall(r"=== FILE: (.+?) ===", user_message)
        self.calls.append(files)
        entries = [
            {"file": f, "suggested_name": f"Name{i}", "summary": f"Does thing {f}."}
            for i, f in enumerate(files)
            if f not in self.skip or len(files) == 1
        ]
        return ModelTurn(text=json.dumps(entries), tool_calls=[], input_tokens=1000, output_tokens=100)


def seed_three(conn, seed_version):
    app_dir = seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    for name in ("a.b.one", "a.b.two", "a.b.three"):
        file = name.replace(".", "/") + ".java"
        add_class(conn, version.version_id, app_dir, name, file, big(name))
    return app_dir, version


def test_summarize_version_stores_embeds_and_records_usage(conn, seed_version, tmp_path, fake_embedder):
    app_dir, version = seed_three(conn, seed_version)
    model = FakeSummaryModel()

    report = summarize_version(
        conn, tmp_path, model, version, model_name="gemini-3.5-flash-lite", embedder=fake_embedder
    )

    assert report.summarized == 3
    assert report.failed == 0
    assert report.embedded == 3
    rows = conn.execute(
        "SELECT file, suggested_name, summary, embedding IS NOT NULL FROM class_summaries ORDER BY file"
    ).fetchall()
    assert len(rows) == 3 and all(r[3] for r in rows)
    usage = conn.execute("SELECT kind, package, model FROM llm_usage").fetchall()
    assert usage and all(u == ("summarize", "com.example.demo", "gemini-3.5-flash-lite") for u in usage)
    assert report.cost_usd > 0


def test_summarize_version_is_resumable(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    summarize_version(conn, tmp_path, FakeSummaryModel(), version, model_name="m", embedder=fake_embedder)
    model = FakeSummaryModel()
    report = summarize_version(conn, tmp_path, model, version, model_name="m", embedder=fake_embedder)
    assert report.summarized == 0
    assert model.calls == []


def test_missing_files_in_a_batch_are_retried_individually(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    model = FakeSummaryModel(skip={"a/b/two.java"})

    report = summarize_version(conn, tmp_path, model, version, model_name="m", embedder=fake_embedder)

    assert report.summarized == 3
    assert ["a/b/two.java"] in model.calls  # the retry


def test_model_errors_count_as_failures_and_stop_the_run(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    report = summarize_version(
        conn, tmp_path, FakeSummaryModel(fail=True), version, model_name="m", embedder=fake_embedder
    )
    assert report.summarized == 0
    assert report.failed == 3
    assert "boom" in report.error


def test_summarize_version_stops_when_the_budget_is_spent(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    conn.execute("INSERT INTO llm_usage (kind, model, estimated_cost_usd) VALUES ('ask', 'm', 5.0)")
    conn.commit()
    model = FakeSummaryModel()

    report = summarize_version(
        conn, tmp_path, model, version, model_name="m", budget_usd=1.0, embedder=fake_embedder
    )

    assert report.stopped_by_budget
    assert report.summarized == 0
    assert model.calls == []


def test_limit_caps_the_number_of_files(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    report = summarize_version(
        conn, tmp_path, FakeSummaryModel(), version, model_name="m", limit=2, embedder=fake_embedder
    )
    assert report.summarized == 2


def test_embed_pending_only_fills_missing_vectors(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    summarize_version(conn, tmp_path, FakeSummaryModel(), version, model_name="m", embedder=None)
    assert conn.execute("SELECT count(*) FROM class_summaries WHERE embedding IS NULL").fetchone()[0] == 3
    assert embed_pending(conn, fake_embedder, version.version_id) == 3
    assert embed_pending(conn, fake_embedder, version.version_id) == 0


def test_estimate_reports_files_and_cost_without_calling_a_model(conn, seed_version, tmp_path):
    _, version = seed_three(conn, seed_version)
    est = estimate(conn, tmp_path, version, model_name="gemini-3.5-flash-lite")
    assert est.files == 3
    assert est.input_tokens > 0
    assert est.cost_usd > 0


def test_select_files_prefix_limits_the_run(conn, seed_version):
    app_dir = seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    add_class(conn, version.version_id, app_dir, "com.app.One", "com/app/One.java", big("One"))
    add_class(conn, version.version_id, app_dir, "com.lib.Two", "com/lib/Two.java", big("Two"))

    jobs, _ = select_files(conn, app_dir, version.version_id, prefix="com/app/")

    assert [j.file for j in jobs] == ["com/app/One.java"]


class RateLimitedModel(FakeSummaryModel):
    """Raises a rate-limit error for the first `blocked` sends, then behaves normally."""

    def __init__(self, blocked):
        super().__init__()
        self.blocked = blocked

    def send(self, session, user_message=None, tool_results=None):
        if self.blocked > 0:
            self.blocked -= 1
            raise AskError("Gemini API call failed (m): 429 RESOURCE_EXHAUSTED. rate-limited")
        return super().send(session, user_message=user_message, tool_results=tool_results)


def test_a_rate_limited_request_waits_and_retries(conn, seed_version, tmp_path, fake_embedder):
    app_dir, version = seed_three(conn, seed_version)
    waits = []
    report = summarize_version(
        conn, tmp_path, RateLimitedModel(blocked=2), version,
        model_name="gemini-3.5-flash-lite", workers=1, embedder=fake_embedder, sleep=waits.append,
    )
    assert report.summarized == 3 and report.failed == 0 and report.error is None
    assert waits == list(RATE_LIMIT_WAITS[:2])


def test_a_rate_limit_that_never_clears_stops_the_run(conn, seed_version, tmp_path, fake_embedder):
    app_dir, version = seed_three(conn, seed_version)
    waits = []
    report = summarize_version(
        conn, tmp_path, RateLimitedModel(blocked=1000), version,
        model_name="gemini-3.5-flash-lite", workers=1, embedder=fake_embedder, sleep=waits.append,
    )
    assert report.summarized == 0 and report.failed == 3 and "429" in report.error
    assert waits == list(RATE_LIMIT_WAITS)


def test_other_model_errors_are_not_retried(conn, seed_version, tmp_path, fake_embedder):
    app_dir, version = seed_three(conn, seed_version)
    waits = []
    summarize_version(
        conn, tmp_path, FakeSummaryModel(fail=True), version,
        model_name="gemini-3.5-flash-lite", workers=1, embedder=fake_embedder, sleep=waits.append,
    )
    assert waits == []
