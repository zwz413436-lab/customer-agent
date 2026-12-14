CREATE TABLE IF NOT EXISTS product (
  sku TEXT PRIMARY KEY,
  name_zh TEXT NOT NULL,
  name_en TEXT NOT NULL,
  seller_sku TEXT,
  asin TEXT,
  category_zh TEXT,
  category_en TEXT,
  warranty_kind TEXT NOT NULL CHECK(warranty_kind IN ('fixed_months','limited_lifetime','unknown','review_required')),
  warranty_months INTEGER CHECK(warranty_months IS NULL OR warranty_months > 0),
  warranty_raw_zh TEXT,
  warranty_raw_en TEXT,
  review_reasons TEXT NOT NULL DEFAULT '[]',
  source_version TEXT NOT NULL,
  source_zh TEXT NOT NULL,
  source_en TEXT NOT NULL,
  attributes_zh TEXT NOT NULL,
  attributes_en TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
  imported_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS product_revision (
  sku TEXT NOT NULL,
  source_version TEXT NOT NULL,
  payload TEXT NOT NULL,
  imported_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY(sku, source_version)
);
