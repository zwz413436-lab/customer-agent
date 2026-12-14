const {installReshipmentSchema,reshipmentOrderId}=require('./reshipment-identifiers');
const {installMcfLogisticsSchema,saveMcfLogistics} = require('./mcf-logistics');

function createAfterSalesResults(db,{queryLogistics,onLabelsChanged = () => {}}) {
  installReshipmentSchema(db);
  installMcfLogisticsSchema(db);
  db.exec(`
    CREATE TABLE IF NOT EXISTS reshipment_shipping_checks (
      reshipment_order_id TEXT PRIMARY KEY REFERENCES reshipments(reshipment_order_id) ON DELETE CASCADE,
      checked_at INTEGER NOT NULL,
      shipped INTEGER NOT NULL CHECK(shipped IN (0,1))
    )
  `);
  const ensureLabel = db.prepare('INSERT OR IGNORE INTO labels (name) VALUES (?)');
  const attach = db.prepare(`
    INSERT OR IGNORE INTO conversation_labels (conversation_id,label_id)
    SELECT ?,id FROM labels WHERE name=?
  `);
  function addLabel(id,name) {
    ensureLabel.run(name);
    return Boolean(attach.run(id,name).changes);
  }

  const readCheck = db.prepare('SELECT shipped FROM reshipment_shipping_checks WHERE reshipment_order_id=?');
  const saveCheck = db.prepare(`
    INSERT INTO reshipment_shipping_checks (reshipment_order_id,checked_at,shipped) VALUES (?,?,?)
    ON CONFLICT(reshipment_order_id) DO UPDATE SET checked_at=excluded.checked_at,shipped=MAX(shipped,excluded.shipped)
  `);
  const nextOrder = db.prepare(`
    SELECT r.* FROM reshipments r LEFT JOIN reshipment_shipping_checks c USING (reshipment_order_id)
    WHERE r.status='created' AND (c.reshipment_order_id IS NULL OR c.checked_at<=?)
    ORDER BY c.checked_at,r.reshipment_order_id LIMIT 1
  `);
  const saveShippingResult = db.transaction((row,shipped)=>{
    // A verified order is processed once, including after a manual label change.
    const alreadyShipped = readCheck.get(row.reshipment_order_id)?.shipped === 1;
    saveCheck.run(row.reshipment_order_id,Date.now(),Number(shipped));
    return !alreadyShipped && shipped && addLabel(row.conversation_id,'已发货');
  });

  function observeShipping(row,logistics) {
    const id = reshipmentOrderId(row);
    if (typeof id !== 'string' || !id.trim()) throw new Error('reshipment_identity_required');
    row = {...row, reshipment_order_id: id};
    const snapshot = saveMcfLogistics(db,{...row,order_id:reshipmentOrderId(row)},logistics);
    const shipped = snapshot.query_status === 'available' && logistics?.order_status === 'Complete' &&
      logistics.shipment_info?.length > 0 &&
      logistics.shipment_info.every(shipment=>shipment?.fulfillment_shipment_status === 'SHIPPED');
    if (saveShippingResult(row,Boolean(shipped))) onLabelsChanged(row.conversation_id);
    return snapshot;
  }

  let checking = false;
  async function checkNext() {
    if (checking) return;
    const row = nextOrder.get(Date.now()-5*60*1000);
    if (!row) return;
    checking = true;
    try {
      const order = await queryLogistics(row);
      observeShipping(row,order);
    } catch {
      // Keep unverified orders eligible for a later check.
      observeShipping(row,null);
    } finally {
      checking = false;
    }
  }

  return {observeShipping,checkNext,markRefundReceived:id=>addLabel(id,'已退款')};
}

module.exports = {createAfterSalesResults};
