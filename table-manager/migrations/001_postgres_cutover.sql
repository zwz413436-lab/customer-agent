BEGIN;

ALTER TABLE after_sales.records
    ALTER COLUMN source_sqlite_id DROP NOT NULL,
    ALTER COLUMN import_batch_id DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS deleted_at timestamptz;

CREATE INDEX IF NOT EXISTS after_sales_records_active_order
    ON after_sales.records (source_sqlite_id NULLS LAST, created_at, record_id)
    WHERE deleted_at IS NULL;

COMMIT;
