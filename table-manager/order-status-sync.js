const shipped = '已发货';
const delivered = '已签收';
const clean = value => String(value ?? '').trim();
const succeeded = response => [0, '0', 200, '200'].includes(response?.code) && Array.isArray(response.data);
const noEvidence = evidence => ({ status: null, evidence });
const isOfflineShipment = channel => /^(?:2\.\s*)?线下发货$/.test(clean(channel));

function parcelDelivered(parcel) {
  const status = clean(parcel.current_status);
  if (/^(DELIVERED|PACKAGE_DELIVERED|已签收|已送达|配送成功|已妥投|妥投)$/i.test(status)) return true;
  if (status) return false;
  const latest = [...(parcel.tracking_events || [])]
    .filter(event => clean(event.eventDate))
    .sort((a, b) => b.eventDate.localeCompare(a.eventDate))[0];
  return Boolean(latest && (
    clean(latest.eventCode) === 'EVENT_301' ||
    /^(配送成功|已签收|已送达|已妥投|Package delivered)[.。!]?$/i.test(clean(latest.eventDescription)) ||
    /^(配送成功|已签收|已送达|已妥投)[.。!]?$/i.test(clean(latest.event))
  ));
}

function createStatusLookup({ queryOrder, queryOrderWithFallback, queryMcfLogistics }) {
  return async function lookup(row) {
    const mcf = clean(row.mcf_tracking);
    if (mcf) {
      const found = await queryOrderWithFallback(mcf);
      const matches = succeeded(found) ? found.data.filter(order =>
        order._source === 'mcf' && order._requested_order_id === mcf && order.sid
      ) : [];
      if (matches.length !== 1) return noEvidence('mcf_order_unverified');
      const { sid } = matches[0];
      const response = await queryMcfLogistics(mcf, sid);
      const orders = succeeded(response) ? response.data.filter(order =>
        order.seller_fulfillment_order_id === mcf && clean(order.sid) === clean(sid)
      ) : [];
      if (orders.length !== 1) return noEvidence('mcf_logistics_unverified');
      const { order_status: state, shipment_info: shipments } = orders[0];
      if (!Array.isArray(shipments) || !shipments.length) return noEvidence('mcf_shipments_missing');
      const allParcelsDelivered = shipments.every(s => Array.isArray(s.packages) &&
        s.packages.length > 0 && s.packages.every(parcelDelivered));
      if (clean(state).toUpperCase() === 'COMPLETE' && allParcelsDelivered) {
        return { status: delivered, evidence: 'mcf_all_packages_delivered' };
      }
      if (shipments.some(s => clean(s.fulfillment_shipment_status).toUpperCase() === 'SHIPPED')) {
        return { status: shipped, evidence: 'mcf_shipment_shipped' };
      }
      return noEvidence('mcf_status_unverified');
    }

    if (isOfflineShipment(row.resolution_channel)) return noEvidence('offline_shipment_unverified');
    const id = clean(row.order_number);
    if (!id) return noEvidence('no_order_number');
    const response = await queryOrder(id);
    const orders = succeeded(response) ? response.data.filter(order => order.amazon_order_id === id) : [];
    return orders.length === 1 && clean(orders[0].order_status).toUpperCase() === 'SHIPPED'
      ? { status: shipped, evidence: 'sales_order_shipped' }
      : noEvidence('sales_status_unverified');
  };
}

async function syncOrderStatuses(rows, { lookup, write, apply = false }) {
  const results = [];
  const lookups = new Map();
  for (const row of rows) {
    const mcf = clean(row.mcf_tracking);
    const id = mcf || clean(row.order_number);
    const current = row.order_status ?? null;
    const channel = mcf ? 'mcf' : isOfflineShipment(row.resolution_channel) ? 'offline' : 'sales';
    const result = { recordId: row.record_id, order: id, channel, current };
    if (current === delivered || current === '已退款') {
      results.push({ ...result, action: 'unchanged', evidence: 'already_delivered' });
      continue;
    }
    const key = result.channel + ':' + id;
    if (!lookups.has(key)) {
      lookups.set(key, Promise.resolve().then(() => lookup(row)).catch(() => noEvidence('lookup_failed')));
    }
    const { status, evidence } = await lookups.get(key);
    let action = evidence === 'lookup_failed' ? 'lookup_failed' : 'unchanged';
    if (status && status !== current) {
      action = apply ? (await write(row, status) ? 'updated' : 'version_conflict') : 'would_update';
    }
    results.push({ ...result, proposed: status, evidence, action });
  }
  return results;
}

module.exports = { createStatusLookup, syncOrderStatuses, isOfflineShipment };
