BEGIN;

CREATE TABLE IF NOT EXISTS after_sales.table_views (
    view_key text PRIMARY KEY,
    layout jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT, UPDATE ON after_sales.table_views TO after_sales_app;

COMMIT;
