import os
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_pool: ConnectionPool | None = None
_SCHEMA_LOCK_ID = 4815162342  # any constant; serialises schema setup between api and worker


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            os.environ["DATABASE_URL"],
            min_size=1,
            max_size=12,  # api requests, or the worker's AI slots + I/O lane
            kwargs={"row_factory": dict_row},
            open=True,
        )
    return _pool


def init_schema() -> None:
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    with pool().connection() as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (_SCHEMA_LOCK_ID,))
        try:
            conn.execute(sql)
            from . import users

            users.bootstrap(conn)
            conn.commit()
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_SCHEMA_LOCK_ID,))
            conn.commit()
