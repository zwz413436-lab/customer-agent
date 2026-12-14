CREATE TABLE IF NOT EXISTS image_order_batch (
 message_id TEXT PRIMARY KEY REFERENCES emails(message_id) ON DELETE CASCADE,
 conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
 status TEXT NOT NULL DEFAULT 'pending', reason TEXT, version INTEGER NOT NULL DEFAULT 1,
 fact_revision INTEGER NOT NULL DEFAULT 0,
 snapshot_orders TEXT NOT NULL DEFAULT '', review_revision INTEGER NOT NULL DEFAULT 0,
 actor TEXT, updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS image_order_task (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 message_id TEXT NOT NULL REFERENCES image_order_batch(message_id) ON DELETE CASCADE,
 attachment_id INTEGER, storage_path TEXT NOT NULL, content_hash TEXT NOT NULL,
 content_id TEXT NOT NULL DEFAULT '', is_inline INTEGER NOT NULL DEFAULT 0,
 rule_version TEXT NOT NULL DEFAULT 'image-order-v1',
 status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
 next_at INTEGER NOT NULL DEFAULT 0, lease_until INTEGER, lease_token TEXT,
 result_json TEXT, error_code TEXT,
 UNIQUE(message_id,content_hash,rule_version)
);
CREATE INDEX IF NOT EXISTS idx_image_order_task_due ON image_order_task(status,next_at,lease_until);
CREATE INDEX IF NOT EXISTS idx_image_order_batch_conversation ON image_order_batch(conversation_id);
CREATE TABLE IF NOT EXISTS image_order_resume (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 message_id TEXT NOT NULL REFERENCES image_order_batch(message_id) ON DELETE CASCADE,
 batch_version INTEGER NOT NULL, conversation_id TEXT NOT NULL,
 target_message_id TEXT NOT NULL DEFAULT '',
 status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
 next_at INTEGER NOT NULL DEFAULT 0, error_code TEXT,
 UNIQUE(message_id,batch_version)
);
CREATE TABLE IF NOT EXISTS image_order_run (
 event_id INTEGER PRIMARY KEY, message_id TEXT NOT NULL,
 status TEXT NOT NULL, result_json TEXT, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS image_order_review (
 id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT NOT NULL,
 version INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
 context_message_id TEXT, context_revision INTEGER,
 order_id TEXT, created_at INTEGER NOT NULL
);
