CREATE TABLE IF NOT EXISTS service_review (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id),
 suggestion_id INTEGER NOT NULL REFERENCES agent_suggestions(id),
 request_key TEXT NOT NULL, request_hash TEXT NOT NULL,
 action TEXT NOT NULL, reviewed_by TEXT NOT NULL, reason TEXT NOT NULL,
 previous_version TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')),
 UNIQUE(conversation_id,request_key)
);
