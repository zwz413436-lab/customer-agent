function installMcfLogisticsSchema(db) {
  db.exec(`CREATE TABLE IF NOT EXISTS mcf_logistics_snapshot (
    order_id TEXT PRIMARY KEY, shop_id INTEGER NOT NULL, payload TEXT NOT NULL,
    checked_at TEXT NOT NULL, query_status TEXT NOT NULL
  )`);
}

const value = input => input === undefined || input === null || input === '' ? null : input;

function utcDate(input) {
  if (typeof input !== 'string' || !input.trim()) return null;
  let text = input.trim();
  const calendar = /^(\d{4})-(\d{2})-(\d{2})(?:[T ]|$)/.exec(text);
  if (!calendar) return null;
  const [,year,month,day] = calendar;
  const check = new Date(Date.UTC(Number(year),Number(month)-1,Number(day)));
  if (check.getUTCFullYear() !== Number(year) || check.getUTCMonth()+1 !== Number(month) || check.getUTCDate() !== Number(day)) return null;
  text = text.replace(' ','T');
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$/.test(text)) text += 'Z';
  const time = /^\d{4}-\d{2}-\d{2}T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.exec(text);
  if (!time || Number(time[1]) > 23 || Number(time[2]) > 59 || Number(time[3]) > 59) return null;
  const parsed = new Date(text);
  return Number.isFinite(parsed.getTime()) ? parsed.toISOString() : null;
}

function normalizeMcfLogistics(order = {}) {
  const packages = [];
  for (const shipment of Array.isArray(order.shipment_info) ? order.shipment_info : []) {
    if (!shipment || typeof shipment !== 'object') continue;
    const parcels = Array.isArray(shipment.packages) && shipment.packages.length ? shipment.packages : [null];
    for (const input of parcels) {
      const parcel = input || {};
      const shippedAt = utcDate(parcel.ship_date);
      packages.push({
        shipment_id:value(shipment.shipment_id ?? shipment.amazon_shipment_id),
        package_number:value(parcel.package_number),tracking_number:value(parcel.tracking_number),
        carrier:value(parcel.carrier_code ?? parcel.carrier),
        status:value(parcel.current_status),
        tracking_events:(Array.isArray(parcel.tracking_events)?parcel.tracking_events:[])
          .filter(event=>event && typeof event==='object')
          .map(event=>({eventDate:value(event.eventDate),event:value(event.event),eventDescription:value(event.eventDescription)})),
        shipment_status:value(shipment.fulfillment_shipment_status),shipped_at:shippedAt,
        shipped_at_display:shippedAt ? new Date(new Date(shippedAt).getTime()+8*60*60*1000).toISOString().slice(0,19).replace('T',' ')+'（北京时间）' : null,
      });
    }
  }
  return {order_id:value(order.seller_fulfillment_order_id),shop_id:value(order.sid),
    order_status:value(order.order_status),order_shipped_at:utcDate(order.ship_date_utc),packages,
    query_status:'available',checked_at:new Date().toISOString()};
}

function readMcfLogistics(db,orderId,shopId) {
  const record = db.prepare('SELECT * FROM mcf_logistics_snapshot WHERE order_id=? AND shop_id=?').get(orderId,shopId);
  if (record) return {...JSON.parse(record.payload),query_status:record.query_status,checked_at:record.checked_at};
  return {...normalizeMcfLogistics({seller_fulfillment_order_id:orderId,sid:shopId}),query_status:'unavailable',checked_at:null};
}

function saveMcfLogistics(db,row,order) {
  const verified = order?.seller_fulfillment_order_id === row.order_id && order.sid != null && String(order.sid) === String(row.shop_id);
  const snapshot = verified ? normalizeMcfLogistics(order) : {...readMcfLogistics(db,row.order_id,row.shop_id),query_status:'unavailable',checked_at:new Date().toISOString()};
  snapshot.order_id = row.order_id;
  snapshot.shop_id = row.shop_id;
  db.prepare(`INSERT INTO mcf_logistics_snapshot(order_id,shop_id,payload,checked_at,query_status) VALUES (?,?,?,?,?)
    ON CONFLICT(order_id) DO UPDATE SET shop_id=excluded.shop_id,payload=excluded.payload,checked_at=excluded.checked_at,query_status=excluded.query_status
  `).run(row.order_id,row.shop_id,JSON.stringify(snapshot),snapshot.checked_at,snapshot.query_status);
  return snapshot;
}

module.exports = {installMcfLogisticsSchema,normalizeMcfLogistics,saveMcfLogistics,readMcfLogistics};
