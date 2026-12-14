CREATE TABLE IF NOT EXISTS manuals (
    manual_id UUID PRIMARY KEY,
    title TEXT NOT NULL,
    language TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '',
    file_name TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    byte_size BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','ready','retired')),
    active_doc_id TEXT,
    parser_version TEXT,
    artifact_path TEXT,
    replaces_manual_id UUID REFERENCES manuals(manual_id),
    ingestion_status TEXT NOT NULL DEFAULT 'pending',
    pending_doc_id TEXT,
    pending_mappings JSONB NOT NULL DEFAULT '[]',
    last_ingestion_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(file_sha256,language)
);
ALTER TABLE manuals ADD COLUMN IF NOT EXISTS pending_mappings JSONB NOT NULL DEFAULT '[]';
CREATE TABLE IF NOT EXISTS manual_product_mapping (
    manual_id UUID NOT NULL REFERENCES manuals(manual_id),
    product_sku TEXT NOT NULL,
    product_model TEXT,
    product_source_version TEXT NOT NULL,
    mapping_status TEXT NOT NULL DEFAULT 'confirmed' CHECK(mapping_status IN ('confirmed','pending','retired')),
    PRIMARY KEY(manual_id,product_sku)
);
CREATE INDEX IF NOT EXISTS idx_manual_product_sku ON manual_product_mapping(product_sku);
CREATE TABLE IF NOT EXISTS manual_sections (
    manual_id UUID NOT NULL REFERENCES manuals(manual_id),
    doc_id TEXT NOT NULL,
    section_id TEXT NOT NULL,
    section_type TEXT NOT NULL,
    section_title TEXT NOT NULL,
    problem_title TEXT,
    full_text TEXT NOT NULL,
    page_start INTEGER NOT NULL CHECK(page_start>0),
    page_end INTEGER NOT NULL CHECK(page_end>=page_start),
    source_spans JSONB NOT NULL,
    quality_status TEXT NOT NULL,
    applicability_kind TEXT NOT NULL CHECK(applicability_kind IN ('common','specific','unresolved')),
    applicable_skus TEXT[] NOT NULL DEFAULT '{}',
    PRIMARY KEY(doc_id,section_id)
);
