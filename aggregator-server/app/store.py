"""Shared database operations used by the API and the worker."""

import hashlib
from datetime import datetime

from psycopg.types.json import Jsonb

from . import db

DEFAULT_SETTINGS = {
    "notifications": True,          # push a notification for each new relevant item
    "link_exploration": True,       # follow links found in relevant items
    "max_link_depth": 1,            # 1 = links in the item; 2 = also links found on those pages
    "max_links_per_item": 3,
    "allowed_domains": [],          # empty = any public website (blocked list still applies)
    "matching": True,               # detect the same fact across sources
    "classroom_poll_minutes": 15,
    "classroom_backfill_days": 120,  # how far back to import when a course is added
    "gmail_poll_seconds": 120,
    "website_poll_hours": 3,
    "website_backfill_days": 120,
}


def content_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).lower().encode()).hexdigest()


def get_settings(user_id: int) -> dict:
    with db.pool().connection() as conn:
        rows = conn.execute("SELECT key, value FROM user_settings WHERE user_id = %s", (user_id,)).fetchall()
    merged = dict(DEFAULT_SETTINGS)
    merged.update({r["key"]: r["value"] for r in rows if r["key"] in DEFAULT_SETTINGS})
    return merged


def update_settings(user_id: int, changes: dict) -> dict:
    with db.pool().connection() as conn:
        for key, value in changes.items():
            if key not in DEFAULT_SETTINGS:
                continue
            conn.execute(
                """INSERT INTO user_settings (user_id, key, value) VALUES (%s, %s, %s)
                   ON CONFLICT (user_id, key) DO UPDATE SET value = EXCLUDED.value""",
                (user_id, key, Jsonb(value)),
            )
        conn.commit()
    return get_settings(user_id)


# The user a job belongs to, worked out from its payload (fair turns and weekly caps use it).
_JOB_OWNER = """COALESCE(
    (SELECT user_id FROM sources WHERE id = (%(p)s::jsonb->>'source_id')::bigint),
    (SELECT s.user_id FROM raw_items r JOIN sources s ON s.id = r.source_id
      WHERE r.id = (%(p)s::jsonb->>'raw_item_id')::bigint),
    (SELECT s.user_id FROM linked_resources l JOIN raw_items r ON r.id = l.raw_item_id
       JOIN sources s ON s.id = r.source_id WHERE l.id = (%(p)s::jsonb->>'resource_id')::bigint),
    (SELECT user_id FROM google_accounts WHERE id = (%(p)s::jsonb->>'account_id')::bigint))"""


def enqueue(kind: str, payload: dict, *, unique: bool = False, conn=None) -> bool:
    """Queue a job. With unique=True, skip if an identical job is already queued or running."""
    params = {"k": kind, "p": Jsonb(payload)}
    if unique:
        sql = f"""INSERT INTO jobs (kind, payload, user_id)
                  SELECT %(k)s, %(p)s, {_JOB_OWNER}
                  WHERE NOT EXISTS (SELECT 1 FROM jobs
                                     WHERE kind = %(k)s AND payload = %(p)s AND status IN ('queued', 'running'))
                  RETURNING id"""
    else:
        sql = f"INSERT INTO jobs (kind, payload, user_id) VALUES (%(k)s, %(p)s, {_JOB_OWNER}) RETURNING id"

    def run(c):
        return c.execute(sql, params).fetchone() is not None

    if conn is not None:
        return run(conn)
    with db.pool().connection() as c:
        created = run(c)
        c.commit()
        return created


def store_item(
    source: dict,
    *,
    external_id: str,
    body: str,
    author: str | None = None,
    published_at: datetime | None = None,
    url: str | None = None,
    metadata: dict | None = None,
    analyze: bool = True,
) -> tuple[str, int | None]:
    """Store one raw item for an enabled source and queue its analysis.

    Returns (status, raw_item_id): 'queued', or 'duplicate' when already stored.
    """
    digest = content_hash(body)
    with db.pool().connection() as conn:
        # deleted by the user earlier: don't bring it back (same id, or for chats the same
        # message re-posted by a notification; for courses the same text)
        gone = conn.execute(
            """SELECT 1 FROM deleted_items
                WHERE source_id = %(s)s
                  AND (external_id = %(x)s
                       OR (content_hash = %(h)s
                           AND (%(classroom)s
                                OR (author IS NOT DISTINCT FROM %(a)s
                                    AND abs(extract(epoch FROM item_at - COALESCE(%(p)s::timestamptz, now()))) < 60))))
                LIMIT 1""",
            {"s": source["id"], "x": external_id, "h": digest, "classroom": source["kind"] == "classroom",
             "a": author, "p": published_at},
        ).fetchone()
        if gone:
            return "deleted", None
        if source["kind"] == "classroom":
            # an edited post gets a new external id; same text means nothing new to analyse
            dup = conn.execute(
                "SELECT id FROM raw_items WHERE source_id = %s AND content_hash = %s LIMIT 1",
                (source["id"], digest),
            ).fetchone()
        else:
            # chats: short replies ("yes", "room 204") repeat over time and are new messages;
            # only drop the same text from the same sender sent at (about) the same moment,
            # i.e. the same message re-posted by the notification
            dup = conn.execute(
                """SELECT id FROM raw_items
                    WHERE source_id = %s AND content_hash = %s AND author IS NOT DISTINCT FROM %s
                      AND abs(extract(epoch FROM COALESCE(published_at, collected_at)
                                              - COALESCE(%s::timestamptz, now()))) < 60
                    LIMIT 1""",
                (source["id"], digest, author, published_at),
            ).fetchone()
        if dup:
            return "duplicate", dup["id"]
        row = conn.execute(
            """INSERT INTO raw_items (source_id, external_id, author, published_at, body, url, metadata, content_hash)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (source_id, external_id) DO NOTHING
               RETURNING id""",
            (source["id"], external_id, author, published_at, body, url, Jsonb(metadata or {}), digest),
        ).fetchone()
        if row is None:
            return "duplicate", None
        if analyze:
            enqueue("analyze_item", {"raw_item_id": row["id"]}, conn=conn)
        conn.commit()
        return ("queued" if analyze else "stored"), row["id"]


def known_external_ids(source_id: int, external_ids: list[str]) -> set[str]:
    if not external_ids:
        return set()
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT external_id FROM raw_items WHERE source_id = %(s)s AND external_id = ANY(%(ids)s)
               UNION SELECT external_id FROM deleted_items WHERE source_id = %(s)s AND external_id = ANY(%(ids)s)""",
            {"s": source_id, "ids": external_ids},
        ).fetchall()
    return {r["external_id"] for r in rows}


# ---------- deleting items (with a short undo window) ----------

DELETE_GRACE_SECONDS = 60  # deleted items can be restored this long, then they are purged


_OWN = "source_id IN (SELECT id FROM sources WHERE user_id = %(u)s)"


def delete_items(user_id: int, ids: list[int]) -> list[int]:
    """Hide items now; purge_deleted() removes them for good after the grace period."""
    if not ids:
        return []
    with db.pool().connection() as conn:
        rows = conn.execute(
            f"""UPDATE raw_items SET deleted_at = now()
                 WHERE id = ANY(%(ids)s) AND deleted_at IS NULL AND {_OWN} RETURNING id""",
            {"ids": ids, "u": user_id},
        ).fetchall()
        conn.commit()
    return [r["id"] for r in rows]


def clear_items(user_id: int, source_id: int | None) -> list[int]:
    """Delete every item of one of the user's sources, or of all their sources (None)."""
    with db.pool().connection() as conn:
        rows = conn.execute(
            f"""UPDATE raw_items SET deleted_at = now()
                 WHERE deleted_at IS NULL AND (%(s)s::bigint IS NULL OR source_id = %(s)s) AND {_OWN}
                 RETURNING id""",
            {"s": source_id, "u": user_id},
        ).fetchall()
        conn.commit()
    return [r["id"] for r in rows]


def restore_items(user_id: int, ids: list[int]) -> int:
    """Undo a delete that hasn't been purged yet. Items whose analysis was skipped meanwhile are re-queued."""
    if not ids:
        return 0
    with db.pool().connection() as conn:
        rows = conn.execute(
            f"""UPDATE raw_items r SET deleted_at = NULL
                 WHERE id = ANY(%(ids)s) AND deleted_at IS NOT NULL AND {_OWN}
                 RETURNING id, metadata,
                           EXISTS (SELECT 1 FROM analyses a WHERE a.raw_item_id = r.id) AS analysed""",
            {"ids": ids, "u": user_id},
        ).fetchall()
        for r in rows:
            if not r["analysed"] and not (r["metadata"] or {}).get("prefiltered"):
                enqueue("analyze_item", {"raw_item_id": r["id"]}, unique=True, conn=conn)
        conn.commit()
    return len(rows)


def purge_deleted(grace_seconds: int = DELETE_GRACE_SECONDS) -> int:
    """Remove deleted items for good (with their analyses, links, matches, embeddings) and keep a tombstone."""
    with db.pool().connection() as conn:
        rows = conn.execute(
            """WITH gone AS (
                 DELETE FROM raw_items WHERE deleted_at < now() - make_interval(secs => %s)
                 RETURNING source_id, external_id, content_hash, author, COALESCE(published_at, collected_at) AS item_at)
               INSERT INTO deleted_items (source_id, external_id, content_hash, author, item_at)
               SELECT source_id, external_id, content_hash, author, item_at FROM gone
               ON CONFLICT (source_id, external_id) DO UPDATE SET deleted_at = now()
               RETURNING 1""",
            (grace_seconds,),
        ).fetchall()
        conn.commit()
    return len(rows)


def prune_tombstones(keep_days: int = 365) -> None:
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM deleted_items WHERE deleted_at < now() - make_interval(days => %s)", (keep_days,))
        conn.commit()


def update_source_config(source_id: int, changes: dict) -> None:
    with db.pool().connection() as conn:
        conn.execute("UPDATE sources SET config = config || %s WHERE id = %s", (Jsonb(changes), source_id))
        conn.commit()


def get_source(source_id: int, user_id: int | None = None) -> dict | None:
    """A source by id; with user_id, only if it belongs to that user."""
    with db.pool().connection() as conn:
        return conn.execute("SELECT * FROM sources WHERE id = %s AND (%s::bigint IS NULL OR user_id = %s)",
                            (source_id, user_id, user_id)).fetchone()


def set_source_status(source_id: int, status: str) -> None:
    with db.pool().connection() as conn:
        conn.execute("UPDATE sources SET last_run_at = now(), last_status = %s WHERE id = %s", (status, source_id))
        conn.commit()
