-- Verified shipping facts are separate from purchase/receipt estimates.
CREATE TABLE IF NOT EXISTS order_item_shipping (
 order_item_id INTEGER PRIMARY KEY REFERENCES order_item(id) ON DELETE CASCADE,
 shipped_at TEXT NOT NULL,
 shipped_at_source TEXT NOT NULL,
 verified_at TEXT NOT NULL DEFAULT (datetime('now'))
);
