CREATE TABLE IF NOT EXISTS product_issue_taxonomy (
 record_id TEXT NOT NULL,
 record_version TEXT NOT NULL,
 category_code TEXT NOT NULL,
 subcategory_code TEXT NOT NULL,
 reference_hash TEXT NOT NULL,
 taxonomy_hash TEXT NOT NULL,
 mapping_method TEXT NOT NULL,
 PRIMARY KEY(record_id,record_version),
 FOREIGN KEY(record_id,record_version) REFERENCES product_issue_reference(record_id,version),
 FOREIGN KEY(category_code) REFERENCES problem_taxonomy(code),
 FOREIGN KEY(subcategory_code) REFERENCES problem_taxonomy(code)
);
