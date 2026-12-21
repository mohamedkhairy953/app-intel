"""Local hard spend-cap guard and cumulative LLM usage ledger in PostgreSQL."""

import psycopg


class BudgetExceededError(Exception):
    """Raised before making an LLM API call when cumulative spend reaches the local cap."""


def total_spend_usd(conn: psycopg.Connection) -> float:
    """Return cumulative estimated USD spend recorded in `llm_usage`."""
    row = conn.execute("SELECT COALESCE(SUM(estimated_cost_usd), 0.0) FROM llm_usage").fetchone()
    return float(row[0]) if row and row[0] is not None else 0.0


def check_budget(conn: psycopg.Connection, budget_usd: float | None) -> float:
    """Return current spend, or raise `BudgetExceededError` if `budget_usd` is reached."""
    spent = total_spend_usd(conn)
    if budget_usd is not None and spent >= budget_usd:
        raise BudgetExceededError(
            f"Local LLM spend cap reached: ${spent:.4f} spent >= ${budget_usd:.2f} limit. "
            "Raise APP_INTEL_BUDGET_USD or pass --budget to continue."
        )
    return spent


def record_usage(
    conn: psycopg.Connection,
    *,
    kind: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    estimated_cost_usd: float,
    package: str | None = None,
) -> None:
    """Persist one LLM call's token and cost usage immediately."""
    conn.execute(
        """
        INSERT INTO llm_usage (kind, package, model, input_tokens, output_tokens, estimated_cost_usd)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (kind, package, model, input_tokens, output_tokens, estimated_cost_usd),
    )
    conn.commit()
