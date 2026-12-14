-- 001_create_agent_tables.sql
-- Agent 模块 9 张新表 (全部 CREATE, 不 ALTER - 实查 F-2/F-3 证实原表全无)
-- 顺序: 1. 父表 2. 子表 (FK 依赖)

-- 1. agent_intents (UNIQUE 幂等)
CREATE TABLE IF NOT EXISTS agent_intents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL,
  message_id TEXT NOT NULL,
  intent TEXT NOT NULL CHECK(intent IN ('A','B','C','D','E','F')),
  confidence REAL NOT NULL DEFAULT 0,
  urgency TEXT NOT NULL DEFAULT 'normal' CHECK(urgency IN ('normal','high')),
  intent_detail TEXT NOT NULL DEFAULT '{}',
  problem_category_code TEXT DEFAULT '',
  problem_subcategory_code TEXT DEFAULT '',
  raw_request TEXT DEFAULT '',
  raw_response TEXT DEFAULT '',
  tokens_used INTEGER NOT NULL DEFAULT 0,
  latency_ms INTEGER NOT NULL DEFAULT 0,
  error TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  UNIQUE(conversation_id, message_id),
  FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_agent_intents_conv ON agent_intents(conversation_id);
CREATE INDEX IF NOT EXISTS idx_agent_intents_intent ON agent_intents(intent);

-- 2. case_groups (无 FK 依赖, 提前建)
CREATE TABLE IF NOT EXISTS case_groups (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  customer_email TEXT NOT NULL,
  product_sku TEXT DEFAULT '',
  product_series TEXT DEFAULT '',
  first_open_at TEXT NOT NULL,
  last_close_at TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','closed','escalated')),
  total_attempts INTEGER NOT NULL DEFAULT 1,
  root_cause TEXT DEFAULT '',
  notes TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_case_groups_customer ON case_groups(customer_email);
CREATE INDEX IF NOT EXISTS idx_case_groups_product ON case_groups(product_sku);
CREATE INDEX IF NOT EXISTS idx_case_groups_status ON case_groups(status);

-- 3. problem_taxonomy
CREATE TABLE IF NOT EXISTS problem_taxonomy (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  level INTEGER NOT NULL CHECK(level IN (1,2)),
  parent_code TEXT DEFAULT '',
  code TEXT NOT NULL UNIQUE,
  label_zh TEXT NOT NULL,
  label_en TEXT NOT NULL,
  keywords TEXT DEFAULT '',
  example_desc TEXT DEFAULT '',
  source_sheet TEXT NOT NULL,
  source_row INTEGER DEFAULT 0,
  product_series TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_problem_taxonomy_level ON problem_taxonomy(level);
CREATE INDEX IF NOT EXISTS idx_problem_taxonomy_parent ON problem_taxonomy(parent_code);
CREATE INDEX IF NOT EXISTS idx_problem_taxonomy_series ON problem_taxonomy(product_series);

-- 4. agent_suggestions (FK -> case_groups)
CREATE TABLE IF NOT EXISTS agent_suggestions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL,
  agent_intent_id INTEGER NOT NULL,
  suggestion_type TEXT NOT NULL CHECK(suggestion_type IN
    ('reply','status_answer','refund_plan','return_plan','cooperation','test_product','no_order_id','llm_error','follow_up_due')),
  payload TEXT NOT NULL DEFAULT '{}',
  editor_text TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','accepted','rejected','expired')),
  reviewed_by TEXT DEFAULT '',
  reviewed_at TEXT DEFAULT '',
  reject_reason TEXT DEFAULT '',
  problem_category_code TEXT DEFAULT '',
  problem_subcategory_code TEXT DEFAULT '',
  case_group_id INTEGER DEFAULT NULL REFERENCES case_groups(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_agent_suggestions_conv ON agent_suggestions(conversation_id);
CREATE INDEX IF NOT EXISTS idx_agent_suggestions_status ON agent_suggestions(status);

-- 5. agent_handoffs
CREATE TABLE IF NOT EXISTS agent_handoffs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL,
  agent_intent_id INTEGER DEFAULT NULL,
  handoff_reason TEXT NOT NULL,
  urgency TEXT NOT NULL DEFAULT 'normal' CHECK(urgency IN ('normal','high')),
  suggested_action TEXT DEFAULT '',
  deep_link TEXT DEFAULT '',
  product_sku TEXT DEFAULT '',
  product_series TEXT DEFAULT '',
  problem_category_code TEXT DEFAULT '',
  feishu_webhook_sent INTEGER NOT NULL DEFAULT 0,
  feishu_message_id TEXT DEFAULT '',
  feishu_sent_at TEXT DEFAULT '',
  feishu_response TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_agent_handoffs_conv ON agent_handoffs(conversation_id);
CREATE INDEX IF NOT EXISTS idx_agent_handoffs_reason ON agent_handoffs(handoff_reason);

-- 6. refunds
CREATE TABLE IF NOT EXISTS refunds (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL,
  agent_intent_id INTEGER DEFAULT NULL,
  order_id TEXT DEFAULT '',
  refund_method TEXT NOT NULL CHECK(refund_method IN ('online','paypal','gift_card')),
  action_type TEXT NOT NULL CHECK(action_type IN
    ('resend','partial_refund','full_refund','discount','resend_plus_discount',
     'pay_shipping','buy_more','extend_warranty')),
  refund_amount REAL DEFAULT 0,
  currency TEXT DEFAULT 'USD',
  discount_pct REAL DEFAULT 0,
  problem_category_code TEXT DEFAULT '',
  problem_subcategory_code TEXT DEFAULT '',
  case_group_id INTEGER DEFAULT NULL REFERENCES case_groups(id),
  damaged_qty INTEGER DEFAULT 0,
  damaged_pct REAL DEFAULT 0,
  photo_provided INTEGER DEFAULT 0,
  video_provided INTEGER DEFAULT 0,
  warranty_status TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'suggested' CHECK(status IN ('suggested','approved','rejected','processing','completed')),
  approved_by TEXT DEFAULT '',
  notes TEXT DEFAULT '',
  external_refund_id TEXT DEFAULT '',
  completed_at TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_refunds_conv ON refunds(conversation_id);
CREATE INDEX IF NOT EXISTS idx_refunds_status ON refunds(status);

-- 7. returns
CREATE TABLE IF NOT EXISTS returns (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL,
  agent_intent_id INTEGER DEFAULT NULL,
  order_id TEXT DEFAULT '',
  action_type TEXT NOT NULL CHECK(action_type IN
    ('resend','replace','partial_refund','full_refund','discount','resend_plus_discount',
     'pay_shipping','buy_more','extend_warranty')),
  return_method TEXT NOT NULL CHECK(return_method IN ('online','offline','sea_shipping')),
  warehouse TEXT DEFAULT '' CHECK(warehouse IN ('','us_warehouse','cn_warehouse')),
  product_condition TEXT DEFAULT '' CHECK(product_condition IN
    ('','new_unopened','opened_unused','used_minor_damage','used_severe_damage')),
  mcf_tracking_number TEXT DEFAULT '',
  product_sku TEXT DEFAULT '',
  product_name TEXT DEFAULT '',
  problem_category_code TEXT DEFAULT '',
  problem_subcategory_code TEXT DEFAULT '',
  case_group_id INTEGER DEFAULT NULL REFERENCES case_groups(id),
  damaged_qty INTEGER DEFAULT 0,
  damaged_pct REAL DEFAULT 0,
  photo_provided INTEGER DEFAULT 0,
  video_provided INTEGER DEFAULT 0,
  warranty_status TEXT DEFAULT '',
  tracking_number TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'suggested' CHECK(status IN ('suggested','approved','rejected','shipped','received','completed')),
  approved_by TEXT DEFAULT '',
  notes TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_returns_conv ON returns(conversation_id);
CREATE INDEX IF NOT EXISTS idx_returns_status ON returns(status);

-- 8. follow_ups
CREATE TABLE IF NOT EXISTS follow_ups (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL,
  refund_id INTEGER DEFAULT NULL REFERENCES refunds(id) ON DELETE SET NULL,
  return_id INTEGER DEFAULT NULL REFERENCES returns(id) ON DELETE SET NULL,
  case_group_id INTEGER DEFAULT NULL REFERENCES case_groups(id) ON DELETE SET NULL,
  follow_type TEXT NOT NULL CHECK(follow_type IN ('delivery_check','usage_check','satisfaction')),
  scheduled_at TEXT NOT NULL,
  completed_at TEXT DEFAULT '',
  notes TEXT DEFAULT '',
  agent_intent_id INTEGER DEFAULT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_follow_ups_conv ON follow_ups(conversation_id);
CREATE INDEX IF NOT EXISTS idx_follow_ups_due ON follow_ups(scheduled_at) WHERE completed_at = '';

-- 9. review_requests
CREATE TABLE IF NOT EXISTS review_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL,
  order_id TEXT NOT NULL,
  requested_at TEXT NOT NULL,
  channel TEXT NOT NULL DEFAULT 'email' CHECK(channel IN ('email','amazon_insert')),
  message_id TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'sent' CHECK(status IN ('pending','sent','reviewed','declined','expired')),
  reviewed_at TEXT DEFAULT '',
  amazon_review_url TEXT DEFAULT '',
  notes TEXT DEFAULT '',
  case_group_id INTEGER DEFAULT NULL REFERENCES case_groups(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_review_requests_conv ON review_requests(conversation_id);
CREATE INDEX IF NOT EXISTS idx_review_requests_status ON review_requests(status);
