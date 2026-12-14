CREATE TABLE IF NOT EXISTS product_issue_reference (
  record_id TEXT NOT NULL, version TEXT NOT NULL, issue_type TEXT NOT NULL,
  full_text TEXT NOT NULL, source_trace TEXT NOT NULL, source_file TEXT NOT NULL,
  scope_status TEXT NOT NULL, review_status TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(record_id,version)
);
CREATE TABLE IF NOT EXISTS product_issue_sku (
  record_id TEXT NOT NULL, version TEXT NOT NULL, sku TEXT NOT NULL,
  PRIMARY KEY(record_id,version,sku),
  FOREIGN KEY(record_id,version) REFERENCES product_issue_reference(record_id,version)
);
CREATE INDEX IF NOT EXISTS idx_product_issue_sku ON product_issue_sku(sku);
CREATE TABLE IF NOT EXISTS troubleshooting_plan (
  plan_id TEXT NOT NULL, version TEXT NOT NULL, record_id TEXT NOT NULL,
  record_version TEXT NOT NULL, coverage TEXT NOT NULL,
  review_status TEXT NOT NULL, source_file TEXT NOT NULL, source_quote TEXT NOT NULL,
  steps_json TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY(plan_id,version),
  FOREIGN KEY(record_id,record_version) REFERENCES product_issue_reference(record_id,version)
);
CREATE TABLE IF NOT EXISTS service_issue (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id),
  order_item_id INTEGER NOT NULL REFERENCES order_item(id),
  record_id TEXT NOT NULL, record_version TEXT NOT NULL,
  plan_id TEXT, plan_version TEXT,
  status TEXT NOT NULL DEFAULT 'open', is_current INTEGER NOT NULL DEFAULT 0,
  fault_status TEXT NOT NULL DEFAULT 'unresolved',
  last_message_id TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(conversation_id,order_item_id,record_id),
  FOREIGN KEY(plan_id,plan_version) REFERENCES troubleshooting_plan(plan_id,version)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_service_issue_current ON service_issue(conversation_id) WHERE is_current=1;
CREATE TABLE IF NOT EXISTS service_issue_event (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER NOT NULL REFERENCES service_issue(id),
  message_id TEXT NOT NULL, event_key TEXT NOT NULL, payload TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(issue_id,message_id,event_key)
);
CREATE TABLE IF NOT EXISTS service_step (
  issue_id INTEGER NOT NULL REFERENCES service_issue(id), step_id TEXT NOT NULL,
  ordinal INTEGER NOT NULL, instruction TEXT NOT NULL, required INTEGER NOT NULL,
  completion_json TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'pending', draft_source_message_id TEXT,
  sent_message_id TEXT, completed_message_id TEXT, result_quote TEXT,
  PRIMARY KEY(issue_id,step_id)
);
CREATE TABLE IF NOT EXISTS service_issue_request (
  id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id),
  message_id TEXT NOT NULL, ordinal INTEGER NOT NULL, sku TEXT, description TEXT NOT NULL,
  record_id TEXT, issue_id INTEGER REFERENCES service_issue(id),
  UNIQUE(conversation_id,message_id,ordinal)
);
