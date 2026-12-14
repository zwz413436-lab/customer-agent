CREATE TABLE IF NOT EXISTS agent_mail_runs (
    message_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    token TEXT UNIQUE,
    attempt INTEGER NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    error_code TEXT,
    suggestion_id INTEGER,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS agent_mail_runs_conversation ON agent_mail_runs(conversation_id);
