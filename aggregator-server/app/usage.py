"""Usage meter: tokens and API-equivalent cost of every Claude call, per source and purpose.

The Claude CLI reports usage with each answer. Anthropic doesn't publish how many tokens a Pro
week holds, so this shows what the app spends; compare it with Claude's own usage page.
"""

import contextvars
import logging

from . import claude_runner, db

log = logging.getLogger("usage")
_ctx: contextvars.ContextVar[dict] = contextvars.ContextVar("ai_usage_ctx", default={})

PURPOSE_LABELS = {
    "triage": "Message checks",
    "extract": "Summaries",
    "explore_link": "Reading links",
    "compare": "Matching",
    "title_triage": "Headline filter",
}


def set_context(**values) -> None:
    """Attribute the following Claude calls (in this job/request) to a source/item."""
    _ctx.set({**_ctx.get(), **values})


def clear() -> None:
    _ctx.set({})


def record(purpose: str, model: str, data: dict) -> None:
    usage = data.get("usage") or {}
    if not usage:
        return
    ctx = _ctx.get()
    try:
        with db.pool().connection() as conn:
            conn.execute(
                """INSERT INTO ai_usage (source_id, raw_item_id, purpose, model, input_tokens, cache_write_tokens,
                                         cache_read_tokens, output_tokens, cost_usd, ok)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (ctx.get("source_id"), ctx.get("raw_item_id"), purpose, model,
                 int(usage.get("input_tokens") or 0), int(usage.get("cache_creation_input_tokens") or 0),
                 int(usage.get("cache_read_input_tokens") or 0), int(usage.get("output_tokens") or 0),
                 float(data.get("total_cost_usd") or 0), not data.get("is_error")),
            )
            conn.commit()
    except Exception as exc:  # the meter must never break analysis
        log.debug("could not record usage: %s", exc)


claude_runner.usage_hook = record


def summary(days: int = 7) -> dict:
    with db.pool().connection() as conn:
        params = {"days": days}
        total = conn.execute(
            """SELECT count(*) AS calls, COALESCE(sum(cost_usd), 0) AS cost_usd,
                      COALESCE(sum(input_tokens + cache_write_tokens + cache_read_tokens), 0) AS input_tokens,
                      COALESCE(sum(output_tokens), 0) AS output_tokens
                 FROM ai_usage WHERE created_at > now() - make_interval(days => %(days)s)""", params).fetchone()
        by_source = conn.execute(
            """SELECT u.source_id, COALESCE(s.name, 'Other') AS name, s.kind,
                      count(*) AS calls, sum(u.cost_usd) AS cost_usd
                 FROM ai_usage u LEFT JOIN sources s ON s.id = u.source_id
                WHERE u.created_at > now() - make_interval(days => %(days)s)
                GROUP BY u.source_id, s.name, s.kind ORDER BY sum(u.cost_usd) DESC""", params).fetchall()
        by_purpose = conn.execute(
            """SELECT purpose, count(*) AS calls, sum(cost_usd) AS cost_usd
                 FROM ai_usage WHERE created_at > now() - make_interval(days => %(days)s)
                GROUP BY purpose ORDER BY sum(cost_usd) DESC""", params).fetchall()
        by_day = conn.execute(
            """SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD') AS day, count(*) AS calls,
                      sum(cost_usd) AS cost_usd
                 FROM ai_usage WHERE created_at > now() - make_interval(days => %(days)s)
                GROUP BY 1 ORDER BY 1""", params).fetchall()
    return {
        "days": days,
        **{k: (float(v) if k == "cost_usd" else int(v)) for k, v in total.items()},
        "by_source": [{**r, "cost_usd": float(r["cost_usd"])} for r in by_source],
        "by_purpose": [{**r, "label": PURPOSE_LABELS.get(r["purpose"], r["purpose"]), "cost_usd": float(r["cost_usd"])}
                       for r in by_purpose],
        "by_day": [{**r, "cost_usd": float(r["cost_usd"])} for r in by_day],
    }


def prune(keep_days: int = 120) -> None:
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM ai_usage WHERE created_at < now() - make_interval(days => %s)", (keep_days,))
        conn.commit()
