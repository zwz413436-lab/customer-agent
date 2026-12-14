-- Durable multi-agent conversation memory (PostgreSQL).
-- Business emails/approvals remain in SQLite; LangGraph checkpoints remain in
-- agent_checkpoints.db. Only the durable event stream and summaries live here.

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
