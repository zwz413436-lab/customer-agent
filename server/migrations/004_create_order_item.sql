-- Conversation-scoped Lingxing snapshots; local SKU is separate from seller MSKU.
CREATE TABLE IF NOT EXISTS order_item (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
  order_id TEXT NOT NULL,
  source TEXT NOT NULL,
  shop_id TEXT NOT NULL,
  source_item_id TEXT NOT NULL,
  identity_kind TEXT NOT NULL,
  platform_item_id TEXT,
  sku TEXT,
  seller_sku TEXT,
  asin TEXT,
  product_name TEXT,
  quantity INTEGER CHECK(quantity IS NULL OR quantity >= 0),
  purchase_at TEXT,
  purchase_at_utc TEXT,
  received_at TEXT,
  received_at_source TEXT,
  estimated_arrival_at TEXT,
  item_paid_amount TEXT,
  promotion_discount_amount TEXT,
  item_tax_amount TEXT,
  currency TEXT,
  unit_price TEXT,
  order_status TEXT,
  source_updated_at TEXT,
  active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
  synced_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(conversation_id, source, shop_id, order_id, source_item_id)
);
CREATE INDEX IF NOT EXISTS idx_order_item_conversation_order ON order_item(conversation_id, order_id, active);
CREATE INDEX IF NOT EXISTS idx_order_item_sku ON order_item(sku);
CREATE TABLE IF NOT EXISTS order_item_sync (
  conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
  order_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('ok','not_found','error')),
  item_count INTEGER NOT NULL DEFAULT 0,
  error_code TEXT,
  synced_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY(conversation_id, order_id)
);
