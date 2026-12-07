import os
from contextlib import contextmanager
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://wallet:secret@localhost:5432/wallet")
pool = ConnectionPool(
    DATABASE_URL,
    min_size=1,
    max_size=20,
    open=False,
    kwargs={"row_factory": dict_row},
)


@contextmanager
def tx(isolation: str | None = None):
    if not pool._opened:
        pool.open()
    with pool.connection() as conn:
        if isolation:
            conn.isolation_level = psycopg.IsolationLevel[isolation.upper().replace(" ", "_")]
        try:
            with conn.cursor() as cur:
                yield conn, cur
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            if isolation:
                conn.isolation_level = None