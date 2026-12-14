const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

function importReferences(db, manifest) {
  const records = manifest.records;
  if (!Array.isArray(records) || !records.length) throw new Error('empty_reference_manifest');
  const seen = new Set();
  for (const record of records) {
    const m = record.metadata;
    if (!m?.record_id || !m.content_version || typeof record.text !== 'string' || seen.has(m.record_id)) throw new Error('invalid_reference');
    seen.add(m.record_id);
    JSON.parse(record.source_trace || '{}');
  }
  db.exec(fs.readFileSync(path.join(__dirname, 'migrations/006_create_troubleshooting.sql'), 'utf8'));
  const insert = db.prepare(`INSERT INTO product_issue_reference(record_id,version,issue_type,full_text,source_trace,source_file,scope_status,review_status)
    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(record_id,version) DO UPDATE SET active=1`);
  const sku = db.prepare('INSERT OR IGNORE INTO product_issue_sku(record_id,version,sku) VALUES(?,?,?)');
  db.transaction(() => {
    for (const record of records) {
      const m = record.metadata;
      const trace = JSON.parse(record.source_trace || '{}');
      const scope = ['direct', 'merged'].includes(trace.sku_scope_raw?.mode) &&
        m.sku_list.length && !m.review_reasons?.some(r => ['missing_sku','invalid_sku'].includes(r)) ? 'source_verified' : 'pending';
      db.prepare('UPDATE product_issue_reference SET active=0 WHERE record_id=? AND version<>?').run(m.record_id,m.content_version);
      // A revised record must not silently inherit approval of its old plan.
      db.prepare('UPDATE troubleshooting_plan SET active=0 WHERE record_id=? AND record_version<>?').run(m.record_id,m.content_version);
      insert.run(m.record_id,m.content_version,m.issue_type,record.text,record.source_trace || '{}',m.file,scope,m.review_status);
      for (const value of m.sku_list) sku.run(m.record_id,m.content_version,value);
    }
  })();
  return records.length;
}

function importInitialTransformerCheck(db, templateFile) {
  const source = fs.readFileSync(templateFile, 'utf8');
  const start = source.indexOf('### 78.');
  const end = source.indexOf('### 79.', start);
  const section = start >= 0 && end > start ? source.slice(start, end) : '';
  const question = 'Could you confirm the total wattage of the lights on this transformer? Please note that the total wattage of the light cannot exceed 80% of the total wattage of the transformer.';
  if (!section.includes(question)) throw new Error('source_quote_not_found');
  const reference = db.prepare("SELECT * FROM product_issue_reference WHERE record_id='product-issue-power-012' AND active=1 AND scope_status='source_verified'").get();
  if (!reference) throw new Error('transformer_scope_not_verified');
  const steps = [{ id: 'confirm_load', text_en: question, required: true, completion:{kind:'load_ratings'} }];
  const version = crypto.createHash('sha256').update(JSON.stringify({ quote:question,reference:reference.version,steps })).digest('hex');
  const planId = 'transformer-initial-load-check';
  db.transaction(() => {
    db.prepare('UPDATE troubleshooting_plan SET active=0 WHERE plan_id=? AND version<>?').run(planId,version);
    db.prepare(`INSERT INTO troubleshooting_plan(plan_id,version,record_id,record_version,coverage,review_status,source_file,source_quote,steps_json)
      VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(plan_id,version) DO UPDATE SET active=1`).run(
      planId,version,reference.record_id,reference.version,'initial_check','source_verified',templateFile,question,JSON.stringify(steps));
  })();
  return { plan_id:planId,coverage:'initial_check',sku_count:db.prepare('SELECT count(*) n FROM product_issue_sku WHERE record_id=? AND version=?').get(reference.record_id,reference.version).n };
}

module.exports = { importReferences, importInitialTransformerCheck };
