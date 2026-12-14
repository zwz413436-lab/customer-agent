"""Small dict-row PostgreSQL adapter for durable conversation memory."""

from __future__ import annotations

from typing import Any

try:
    from app.config import get_settings
except ModuleNotFoundError:
    from agent.app.config import get_settings


MEMORY_PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_threads (
    thread_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL UNIQUE,
    normalized_email TEXT NOT NULL,
    bootstrap_status TEXT NOT NULL DEFAULT 'pending',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_active_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS memory_events (
    id BIGSERIAL PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES memory_threads(thread_id) ON DELETE CASCADE,
    namespace TEXT NOT NULL,
    event_key TEXT NOT NULL,
    event_kind TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    occurred_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    token_estimate INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(thread_id, event_key)
);
CREATE INDEX IF NOT EXISTS idx_memory_events_thread
ON memory_events(thread_id, id);
CREATE INDEX IF NOT EXISTS idx_memory_events_namespace
ON memory_events(thread_id, namespace, id);

CREATE TABLE IF NOT EXISTS memory_summaries (
    thread_id TEXT NOT NULL REFERENCES memory_threads(thread_id) ON DELETE CASCADE,
    namespace TEXT NOT NULL,
    summary_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    summarized_through_event_id BIGINT NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 0,
    token_estimate INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(thread_id, namespace)
);
"""


def _conn_str() -> str:
    settings = get_settings()
    return (
        f"host={settings.postgres_host} port={settings.postgres_port} "
        f"dbname={settings.postgres_db} user={settings.postgres_user} "
        f"password={settings.postgres_password}"
    )


class PgResult:
    def __init__(self, cursor) -> None:
        self.cursor = cursor

    @property
    def rowcount(self) -> int:
        return int(self.cursor.rowcount or 0)

    def fetchone(self):
        return self.cursor.fetchone()

    def fetchall(self):
        return self.cursor.fetchall()


class PostgresMemoryConnection:
    """Expose the tiny sqlite-like surface used by MemoryManager."""

    is_postgres = True

    def __init__(self) -> None:
        self.connection = None
        self._driver = ""

    def __enter__(self):
        try:
            import psycopg
            from psycopg.rows import dict_row

            self.connection = psycopg.connect(_conn_str(), row_factory=dict_row)
            self._driver = "psycopg3"
        except ImportError:
            import psycopg2
            from psycopg2.extras import RealDictCursor

            self.connection = psycopg2.connect(_conn_str(), cursor_factory=RealDictCursor)
            self._driver = "psycopg2"
        return self

    def __exit__(self, exc_type, _exc, _tb):
        if self.connection is None:
            return False
        try:
            if exc_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self.connection.close()
        return False

    @staticmethod
    def _sql(sql: str) -> str:
        return sql.replace("?", "%s")

    def execute(self, sql: str, args: tuple[Any, ...] = ()) -> PgResult:
        cursor = self.connection.cursor()
        cursor.execute(self._sql(sql), args)
        return PgResult(cursor)

    def executescript(self, sql: str) -> None:
        cursor = self.connection.cursor()
        cursor.execute(sql)

    def commit(self) -> None:
        self.connection.commit()

    def rollback(self) -> None:
        self.connection.rollback()


def pg_memory_connection() -> PostgresMemoryConnection:
    return PostgresMemoryConnection()
