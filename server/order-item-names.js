function installOrderItemNameSchema(db) {
  const columns = db.pragma('table_info(order_item)').map(column => column.name);
  if (!columns.length) return;
  db.transaction(() => {
    for (const name of ['product_title', 'local_product_name']) {
      if (!columns.includes(name)) db.exec(`ALTER TABLE order_item ADD COLUMN ${name} TEXT`);
    }
  })();
}

module.exports = {installOrderItemNameSchema};
