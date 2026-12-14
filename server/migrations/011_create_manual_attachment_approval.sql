CREATE TABLE IF NOT EXISTS manual_attachment_approval (
    suggestion_id INTEGER PRIMARY KEY REFERENCES agent_suggestions(id),
    review_id INTEGER NOT NULL REFERENCES service_review(id),
    preview_id TEXT NOT NULL,
    sku TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    approved_text TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'ready' CHECK(state IN ('ready','reserved','sent')),
    message_id TEXT
);
