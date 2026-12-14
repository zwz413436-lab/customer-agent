const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const XLSX = require('xlsx');

const HEADERS = {
  zh: { sku: '内部SKU', name: '产品名称', seller: 'SKU', asin: 'ASIN', warranty: '保修时间', category: '一级分类' },
  en: { sku: 'Internal SKU', name: 'Product Name', seller: 'SKU', asin: 'ASIN', warranty: 'Warranty Period', category: 'Primary Category' },
};
const string = v => v === null || v === undefined ? '' : String(v).trim();

function parseWarranty(value, numericUnit) {
  const raw = string(value);
  if (!raw) return { kind: 'unknown', months: null, reason: 'missing_warranty' };
  if (/^(有限终身保修|limited lifetime warranty)$/i.test(raw)) return { kind: 'limited_lifetime', months: null, reason: 'limited_lifetime_requires_policy' };
  if (/^\d+$/.test(raw)) {
    const n = Number(raw);
    if (n === 0) return { kind: 'review_required', months: null, reason: 'zero_warranty_requires_review' };
    if (numericUnit !== 'months') return { kind: 'review_required', months: null, reason: 'warranty_unit_unconfirmed' };
    if (Number.isSafeInteger(n) && n <= 1200) return { kind: 'fixed_months', months: n, reason: null };
  }
  return { kind: 'review_required', months: null, reason: 'unrecognized_warranty' };
}

function readProducts(file, language) {
  const workbook = XLSX.readFile(file);
  const h = HEADERS[language], records = new Map();
  for (const sheet of workbook.SheetNames) {
    const rows = XLSX.utils.sheet_to_json(workbook.Sheets[sheet], { header: 1, defval: null, blankrows: true });
    const headers = (rows[0] || []).map(string);
    if (![h.sku, h.name, h.warranty].every(key => headers.includes(key))) continue;
    for (let i = 1; i < rows.length; i++) {
      if (!rows[i].some(value => value !== null && string(value))) continue;
      const attributes = Object.fromEntries(headers.map((key, col) => [key, rows[i][col] ?? null]));
      const sku = string(attributes[h.sku]);
      if (!sku || records.has(sku)) throw new Error(`missing_or_duplicate_sku:${language}:${sheet}:${i + 1}`);
      records.set(sku, { sku, name: string(attributes[h.name]), seller_sku: string(attributes[h.seller]),
        asin: string(attributes[h.asin]), category: string(attributes[h.category]),
        warranty: string(attributes[h.warranty]), attributes, source: JSON.stringify({ file: path.resolve(file), sheet, row: i + 1 }) });
    }
  }
  if (!records.size) throw new Error(`no_product_sheet:${language}`);
  return records;
}

function prepareProducts(zhFile, enFile, numericUnit) {
  const zh = readProducts(zhFile, 'zh'), en = readProducts(enFile, 'en');
  return mergeProducts(zh, en, numericUnit);
}

function mergeProducts(zh, en, numericUnit) {
  const records = [];
  const unmatchedZh = [...zh.keys()].filter(sku => !en.has(sku));
  const unmatchedEn = [...en.keys()].filter(sku => !zh.has(sku));
  if (unmatchedZh.length || unmatchedEn.length) throw new Error(`bilingual_sku_set_mismatch:zh_only=${unmatchedZh.length}:en_only=${unmatchedEn.length}`);
  for (const [sku, a] of zh) {
    const b = en.get(sku), reasons = [];
    const wa = parseWarranty(a.warranty, numericUnit), wb = parseWarranty(b.warranty, numericUnit);
    if (a.seller_sku !== b.seller_sku) reasons.push('seller_sku_conflict');
    if (a.asin !== b.asin) reasons.push('asin_conflict');
    if (!a.name || !b.name) reasons.push('missing_product_name');
    if (wa.kind !== wb.kind || wa.months !== wb.months) reasons.push('warranty_conflict');
    for (const w of [wa, wb]) if (w.reason) reasons.push(w.reason);
    const product = { sku, name_zh: a.name, name_en: b.name, seller_sku: a.seller_sku || null,
      asin: a.asin || null, category_zh: a.category, category_en: b.category,
      warranty_kind: reasons.some(r => r.endsWith('_conflict') || r === 'missing_product_name') ? 'review_required' : wa.kind,
      warranty_months: reasons.length ? null : wa.months,
      warranty_raw_zh: a.warranty, warranty_raw_en: b.warranty,
      review_reasons: JSON.stringify([...new Set(reasons)]), source_zh: a.source, source_en: b.source,
      attributes_zh: JSON.stringify(a.attributes), attributes_en: JSON.stringify(b.attributes) };
    product.source_version = crypto.createHash('sha256').update(JSON.stringify({
      sku, zh: a.attributes, en: b.attributes, numericUnit })).digest('hex');
    records.push(product);
  }
  const counts = {};
  for (const record of records) counts[record.warranty_kind] = (counts[record.warranty_kind] || 0) + 1;
  return { record_count: records.length, warranty_counts: counts,
    differing_seller_sku_count: records.filter(p => p.seller_sku && p.seller_sku !== p.sku).length, records };
}

function importProducts(db, manifest) {
  db.exec(fs.readFileSync(path.join(__dirname, 'migrations/005_create_product.sql'), 'utf8'));
  const columns = Object.keys(manifest.records[0] || {});
  if (!columns.length) throw new Error('empty_product_import');
  const insert = db.prepare(`INSERT INTO product(${columns.join(',')}) VALUES(${columns.map(c => '@' + c).join(',')})
    ON CONFLICT(sku) DO UPDATE SET ${columns.filter(c => c !== 'sku').map(c => c + '=excluded.' + c).join(',')},active=1,imported_at=datetime('now')`);
  const revision = db.prepare('INSERT OR IGNORE INTO product_revision(sku,source_version,payload) VALUES(?,?,?)');
  db.transaction(() => {
    for (const record of manifest.records) {
      insert.run(record);
      revision.run(record.sku, record.source_version, JSON.stringify(record));
    }
  })();
  return manifest.record_count;
}

module.exports = { parseWarranty, readProducts, prepareProducts, mergeProducts, importProducts };
