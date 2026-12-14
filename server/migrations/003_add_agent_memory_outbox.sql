-- Durable bridge from business mutations to PostgreSQL conversation memory.
CREATE TABLE IF NOT EXISTS memory_outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL,
  event_key TEXT NOT NULL UNIQUE,
  namespace TEXT NOT NULL,
  event_kind TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL DEFAULT '',
  metadata TEXT NOT NULL DEFAULT '{}',
  occurred_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',
  processed_at TEXT NOT NULL DEFAULT '',
  FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_memory_outbox_status
ON memory_outbox(status, id);
