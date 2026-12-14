const { readFileSync } = require('node:fs');
const { join } = require('node:path');

const catalogColumns = `
  code, name_en AS nameEn, name_zh AS nameZh,
  unit_price_usd_cents AS unitPriceUsdCents, declared_quantity AS declaredQuantity,
  default_destination_unit_price_usd_cents AS defaultDestinationUnitPriceUsdCents,
  has_battery AS hasBattery
`;

function asCatalogItem(row) {
  return { ...row, hasBattery: Boolean(row.hasBattery) };
}

function initializeCatalog(db) {
  const sql = readFileSync(join(__dirname, 'catalog.sql'), 'utf8');
  db.exec('BEGIN IMMEDIATE');
  try {
    db.exec(sql);
    db.exec('COMMIT');
  } catch (error) {
    db.exec('ROLLBACK');
    throw error;
  }

  const list = db.prepare(`
    SELECT ${catalogColumns} FROM small_parcel_customs_items ORDER BY sort_order, code
  `);
  const find = db.prepare(`
    SELECT ${catalogColumns}
    FROM small_parcel_customs_items
    WHERE code = COALESCE(
      (SELECT customs_code FROM small_parcel_product_aliases WHERE product_name = ?),
      (SELECT code FROM small_parcel_customs_items WHERE name_zh = ?),
      (SELECT code FROM small_parcel_customs_items WHERE name_en = ? COLLATE NOCASE),
      ?
    )
  `);
  return {
    list: () => list.all().map(asCatalogItem),
    find(productName) {
      const name = productName.trim();
      const row = find.get(name, name, name, name);
      return row ? asCatalogItem(row) : null;
    },
  };
}

module.exports = { initializeCatalog };
