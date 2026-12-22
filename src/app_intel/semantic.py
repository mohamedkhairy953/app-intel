"""Query the embedded class summaries by meaning."""

from dataclasses import dataclass

import psycopg

from app_intel.embeddings import Embedder, vector_literal


@dataclass(frozen=True)
class SemanticHit:
    file: str
    class_name: str
    suggested_name: str
    summary: str
    similarity: float


def count_summaries(conn: psycopg.Connection, version_id: int) -> int:
    row = conn.execute(
        "SELECT count(*) FROM class_summaries WHERE version_id = %s AND embedding IS NOT NULL",
        (version_id,),
    ).fetchone()
    return int(row[0])


def semantic_search(
    conn: psycopg.Connection, embedder: Embedder, version_id: int, query: str, limit: int = 8
) -> list[SemanticHit]:
    """Return the summaries closest in meaning to `query`, best first."""
    vec = vector_literal(embedder.embed([query])[0])
    rows = conn.execute(
        """
        SELECT file, class_name, suggested_name, summary, 1 - (embedding <=> %s::vector) AS sim
        FROM class_summaries
        WHERE version_id = %s AND embedding IS NOT NULL
        ORDER BY embedding <=> %s::vector
        LIMIT %s
        """,
        (vec, version_id, vec, limit),
    ).fetchall()
    return [SemanticHit(f, c, n, s, float(sim)) for f, c, n, s, sim in rows]
