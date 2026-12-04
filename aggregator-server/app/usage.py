"""Usage meter: tokens and API-equivalent cost of every Claude call, per source and purpose.

The Claude CLI reports usage with each answer. Anthropic doesn't publish how many tokens a Pro
week holds, so this shows what the app spends; compare it with Claude's own usage page.
"""

import contextvars
import logging
import os
import threading
import time
from datetime import timedelta

from . import claude_runner, db

log = logging.getLogger("usage")

# Weekly caps. Anthropic doesn't publish a plan's weekly limit, so this is an estimate in
# API-equivalent dollars (what the meter counts); a user's cap is a percentage of it.
WEEKLY_LIMIT_USD = float(os.environ.get("CLAUDE_WEEKLY_LIMIT_USD", "50"))
WEEK_RESET = os.environ.get("AI_WEEK_RESET", "mon 00:00")   # when the weekly share starts again
TIMEZONE = os.environ.get("APP_TIMEZONE", "Europe/Sofia")
_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_ctx: contextvars.ContextVar[dict] = contextvars.ContextVar("ai_usage_ctx", default={})

PURPOSE_LABELS = {
    "triage": "Message checks",
    "extract": "Summaries",
    "explore_link": "Reading links",
    "compare": "Matching",
    "title_triage": "Headline filter",
}


def set_context(**values) -> None:
    """Attribute the following Claude calls (in this job/request) to a user/source/item."""
    base = {} if "source_id" in values else _ctx.get()  # a new source starts a fresh attribution
    _ctx.set({**base, **values})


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
                """INSERT INTO ai_usage (user_id, source_id, raw_item_id, purpose, model, input_tokens,
                                         cache_write_tokens, cache_read_tokens, output_tokens, cost_usd, ok)
                   VALUES (COALESCE((SELECT user_id FROM sources WHERE id = %s), %s),
                           %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (ctx.get("source_id"), ctx.get("user_id"), ctx.get("source_id"), ctx.get("raw_item_id"), purpose, model,
                 int(usage.get("input_tokens") or 0), int(usage.get("cache_creation_input_tokens") or 0),
                 int(usage.get("cache_read_input_tokens") or 0), int(usage.get("output_tokens") or 0),
                 float(data.get("total_cost_usd") or 0), not data.get("is_error")),
            )
            conn.commit()
    except Exception as exc:  # the meter must never break analysis
        log.debug("could not record usage: %s", exc)
    _blocked_cache["at"] = 0.0  # spending changed: re-check the caps before the next AI job


claude_runner.usage_hook = record


def summary(days: int, user_id: int) -> dict:
    """One user's AI use over the last N days."""
    with db.pool().connection() as conn:
        params = {"days": days, "u": user_id}
        total = conn.execute(
            """SELECT count(*) AS calls, COALESCE(sum(cost_usd), 0) AS cost_usd,
                      COALESCE(sum(input_tokens + cache_write_tokens + cache_read_tokens), 0) AS input_tokens,
                      COALESCE(sum(output_tokens), 0) AS output_tokens
                 FROM ai_usage WHERE user_id = %(u)s AND created_at > now() - make_interval(days => %(days)s)""", params).fetchone()
        by_source = conn.execute(
            """SELECT u.source_id, COALESCE(s.name, 'Other') AS name, s.kind,
                      count(*) AS calls, sum(u.cost_usd) AS cost_usd
                 FROM ai_usage u LEFT JOIN sources s ON s.id = u.source_id
                WHERE u.user_id = %(u)s AND u.created_at > now() - make_interval(days => %(days)s)
                GROUP BY u.source_id, s.name, s.kind ORDER BY sum(u.cost_usd) DESC""", params).fetchall()
        by_purpose = conn.execute(
            """SELECT purpose, count(*) AS calls, sum(cost_usd) AS cost_usd
                 FROM ai_usage WHERE user_id = %(u)s AND created_at > now() - make_interval(days => %(days)s)
                GROUP BY purpose ORDER BY sum(cost_usd) DESC""", params).fetchall()
        by_day = conn.execute(
            """SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD') AS day, count(*) AS calls,
                      sum(cost_usd) AS cost_usd
                 FROM ai_usage WHERE user_id = %(u)s AND created_at > now() - make_interval(days => %(days)s)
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


# ---------- weekly share per user ----------

def _reset_offset() -> timedelta:
    """AI_WEEK_RESET ("mon 00:00", "thu 18:30") as an offset from Monday 00:00."""
    try:
        day, _, clock = WEEK_RESET.strip().lower().partition(" ")
        hours, _, minutes = (clock or "00:00").partition(":")
        return timedelta(days=_DAYS.index(day[:3]), hours=int(hours), minutes=int(minutes or 0))
    except (ValueError, IndexError):
        log.warning("AI_WEEK_RESET=%r not understood (use e.g. 'mon 00:00'); using Monday 00:00", WEEK_RESET)
        return timedelta(0)


_tz_checked: dict = {}


def _timezone() -> str:
    """APP_TIMEZONE if the database knows it, else UTC (checked once)."""
    if "tz" not in _tz_checked:
        tz = TIMEZONE
        try:
            with db.pool().connection() as conn:
                conn.execute("SELECT now() AT TIME ZONE %s", (tz,))
        except Exception:  # noqa: BLE001
            log.warning("time zone %r unknown to the database; weekly shares reset in UTC", tz)
            tz = "UTC"
        _tz_checked["tz"] = tz
    return _tz_checked["tz"]


def week_window(conn) -> dict:
    """This week's start and end (the next reset), in the app's time zone."""
    return conn.execute(
        """SELECT (w.local_start AT TIME ZONE %(tz)s) AS start,
                  ((w.local_start + interval '7 days') AT TIME ZONE %(tz)s) AS ends,
                  to_char(w.local_start + interval '7 days', 'Dy HH24:MI') AS ends_label
             FROM (SELECT date_trunc('week', (now() AT TIME ZONE %(tz)s) - %(off)s) + %(off)s AS local_start) w""",
        {"tz": _timezone(), "off": _reset_offset()},
    ).fetchone()


def _cap_usd(user: dict) -> float | None:
    pct = user.get("weekly_cap_percent")
    return None if pct is None else float(pct) / 100 * WEEKLY_LIMIT_USD


def user_week(user: dict) -> dict:
    """This week's AI use of one user against their cap."""
    with db.pool().connection() as conn:
        w = week_window(conn)
        spent = float(conn.execute(
            "SELECT COALESCE(sum(cost_usd), 0) AS s FROM ai_usage WHERE user_id = %s AND created_at >= %s",
            (user["id"], w["start"])).fetchone()["s"])
    cap = _cap_usd(user)
    return {
        "spent_usd": spent,
        "cap_percent": None if user.get("weekly_cap_percent") is None else float(user["weekly_cap_percent"]),
        "cap_usd": cap,
        "weekly_limit_usd": WEEKLY_LIMIT_USD,
        "paused": cap is not None and spent >= cap,
        "resets_at": w["ends"].isoformat(),
        "resets_label": w["ends_label"],
    }


def all_users_week() -> list[dict]:
    """Everyone's use this week (for the owner/admin)."""
    with db.pool().connection() as conn:
        users = conn.execute("SELECT * FROM users ORDER BY id").fetchall()
    return [{"name": u["name"], "is_admin": u["is_admin"], **user_week(u)} for u in users]


_blocked_cache: dict = {"at": 0.0, "ids": []}
_blocked_lock = threading.Lock()


def blocked_users(max_age: float = 15.0) -> list[int]:
    """Users who used up their weekly share: their AI jobs wait for the reset."""
    with _blocked_lock:
        if time.monotonic() - _blocked_cache["at"] < max_age:
            return _blocked_cache["ids"]
        with db.pool().connection() as conn:
            w = week_window(conn)
            rows = conn.execute(
                """SELECT u.id FROM users u
                    WHERE u.weekly_cap_percent IS NOT NULL
                      AND COALESCE((SELECT sum(a.cost_usd) FROM ai_usage a
                                     WHERE a.user_id = u.id AND a.created_at >= %(start)s), 0)
                          >= u.weekly_cap_percent / 100.0 * %(limit)s""",
                {"start": w["start"], "limit": WEEKLY_LIMIT_USD}).fetchall()
        _blocked_cache.update(at=time.monotonic(), ids=[r["id"] for r in rows])
        return _blocked_cache["ids"]


def is_blocked(user_id: int | None) -> bool:
    return user_id is not None and user_id in blocked_users()


def send_cap_alerts() -> None:
    """Once per week, tell a user on their phone that their AI share is used up."""
    blocked = blocked_users(max_age=0)
    if not blocked:
        return
    from . import config, fcm

    with db.pool().connection() as conn:
        w = week_window(conn)
        due = conn.execute(
            "SELECT * FROM users WHERE id = ANY(%s) AND cap_alert_week IS DISTINCT FROM %s",
            (blocked, w["start"])).fetchall()
    for user in due:
        cap = _cap_usd(user) or 0
        title = f"AI paused until {w['ends_label']}"
        body = (f"This week's AI share is used up (about ${cap:.2f}, {float(user['weekly_cap_percent']):g}% of the "
                f"Claude plan). Messages, posts and grades are still collected; you can read them in the app. "
                f"Summaries and alerts resume {w['ends_label']}.")
        if config.fcm_enabled():
            try:
                fcm.send_to_user(user["id"], title, body, {"source_id": "", "item_id": "", "kind": "ai_paused"})
            except Exception:  # noqa: BLE001 - try again next tick
                log.exception("could not send the cap alert to user %s", user["id"])
                continue
        with db.pool().connection() as conn:
            conn.execute("UPDATE users SET cap_alert_week = %s WHERE id = %s", (w["start"], user["id"]))
            conn.commit()
        log.info("user %s used their weekly AI share; AI paused until %s", user["name"], w["ends_label"])
