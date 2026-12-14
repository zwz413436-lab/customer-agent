const fs = require('node:fs');
const path = require('node:path');

function migrateOrderItemWarranty(db) {
  db.transaction(() => {
    if (!db.pragma('table_info(order_item)').some(({ name }) => name === 'warranty_expires_on')) {
      db.exec('ALTER TABLE order_item ADD COLUMN warranty_expires_on TEXT');
    }
    db.exec(fs.readFileSync(path.join(__dirname, 'migrations', '012_order_item_warranty.sql'), 'utf8'));
  })();
}

module.exports = { migrateOrderItemWarranty };
