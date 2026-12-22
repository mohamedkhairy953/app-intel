from app_intel import db
from app_intel.embeddings import vector_literal
from app_intel.semantic import count_summaries, semantic_search


def seed_summaries(conn, version_id, fake_embedder, rows):
    for file, cls, name, summary in rows:
        vec = fake_embedder.embed([f"{name} ({cls}): {summary}"])[0]
        conn.execute(
            """INSERT INTO class_summaries
               (version_id, file, class_name, suggested_name, summary, model, embedding)
               VALUES (%s, %s, %s, %s, %s, 'm', %s::vector)""",
            (version_id, file, cls, name, summary, vector_literal(vec)),
        )
    conn.commit()


def test_semantic_search_ranks_by_meaning_and_scopes_to_the_version(conn, seed_version, fake_embedder):
    seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    seed_version(package="com.example.other", sha="ffff111122223333")
    other_version = db.resolve_version(conn, "com.example.other")
    seed_summaries(
        conn,
        version.version_id,
        fake_embedder,
        [
            ("a/b/c.java", "a.b.c", "TotpCodeGenerator", "Generates one time password codes from a secret."),
            ("a/b/d.java", "a.b.d", "SettingsScreen", "Renders the settings screen."),
        ],
    )
    seed_summaries(
        conn,
        other_version.version_id,
        fake_embedder,
        [("x/y.java", "x.y", "TotpCodeGenerator", "Generates one time password codes.")],
    )

    hits = semantic_search(conn, fake_embedder, version.version_id, "one time password code", limit=5)

    assert [h.file for h in hits] == ["a/b/c.java", "a/b/d.java"]
    assert hits[0].suggested_name == "TotpCodeGenerator"
    assert hits[0].similarity > hits[1].similarity


def test_count_summaries(conn, seed_version, fake_embedder):
    seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    assert count_summaries(conn, version.version_id) == 0
    seed_summaries(conn, version.version_id, fake_embedder, [("a.java", "a", "A", "does a")])
    assert count_summaries(conn, version.version_id) == 1
