const crypto = require('crypto');

const text = value => value === null || value === undefined || value === '' ? null : String(value);
const success = value => [0, '0', '200', 200].includes(value);
function normalizeOrderId(value) {
  const shopify = typeof value === 'string' && /^#?(SV\d+)$/i.exec(value);
  return shopify ? shopify[1].toUpperCase() : value;
}
function amount(value) {
  const s = text(value);
  return s !== null && /^\d+(?:\.\d+)?$/.test(s) ? s : null;
}
function quantity(value) {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(value);
  return Number.isSafeInteger(n) && n >= 0 ? n : null;
}

function normalizeOrderItems(orderId, result) {
  if (!success(result?.code) || !Array.isArray(result.data)) throw new Error('invalid_order_response');
  const records = [], keys = new Set();
  for (const order of result.data) {
    const source = order._source === 'mcf' ? 'lingxing_mcf'
      : order._source === 'multi_platform' ? 'lingxing_multi_platform' : 'lingxing_amazon';
    const responseId = source === 'lingxing_amazon' ? order.amazon_order_id : order._requested_order_id;
    if (responseId !== orderId) throw new Error('order_identity_mismatch');
    const shopId = text(order.sid);
    if (!shopId) throw new Error('missing_shop_id');
    if (!Array.isArray(order.item_list)) throw new Error('missing_item_list');
    for (const item of order.item_list) {
      const localSku = text(item.sku); // seller_sku is NOT a product master key.
      const msku = text(item.seller_sku);
      const asin = text(item.asin);
      let identityKind = 'lingxing_item_id';
      let sourceItemId = text(item.id);
      if (!sourceItemId) {
        identityKind = 'platform_item_id';
        sourceItemId = text(item.order_item_id);
      }
      if (!sourceItemId) {
        // MCF product responses do not expose an item ID. Preserve a derived
        // identity explicitly; never merge repeated identical lines silently.
        if (!msku && !localSku && !asin) throw new Error('missing_item_identity');
        identityKind = 'derived';
        sourceItemId = crypto.createHash('sha256').update(JSON.stringify([localSku, msku, asin])).digest('hex');
      }
      const key = JSON.stringify([source, shopId, sourceItemId]);
      if (keys.has(key)) throw new Error('duplicate_item_identity');
      keys.add(key);
      records.push({
        order_id: orderId, source, shop_id: shopId, source_item_id: sourceItemId,
        identity_kind: identityKind, platform_item_id: text(item.order_item_id),
        sku: localSku, seller_sku: msku, asin,
        product_name: text(item.product_name || item.title), quantity: quantity(item.quantity_ordered),
        product_title: text(item.product_title || item.title),
        local_product_name: text(item.local_product_name || item.local_name ||
          (source === 'lingxing_amazon' ? item.product_name : null)),
        purchase_at: text(order.purchase_date_local), purchase_at_utc: text(order.purchase_date_local_utc),
        // This API documents expected arrival, not actual receipt. Never substitute.
        received_at: null, received_at_source: null,
        estimated_arrival_at: text(order.estimated_arrival_date),
        item_paid_amount: amount(item.item_price_amount),
        promotion_discount_amount: amount(item.promotion_discount_amount),
        item_tax_amount: amount(item.item_tax_amount), currency: text(item.currency || order.currency),
        // Payment amount is retained as reported, not guessed to be a net unit price.
        unit_price: null, order_status: text(order.order_status || order._order_status),
        source_updated_at: text(order.last_update_date_utc),
      });
    }
  }
  return records;
}

function associatedOrderIds(db, conversationId) {
  const conv = db.prepare('SELECT order_ids FROM conversations WHERE conversation_id=?').get(conversationId);
  if (!conv) throw new Error('no_conversation');
  const values = [conv.order_ids || ''];
  for (const row of db.prepare('SELECT order_ids FROM emails WHERE conversation_id=?').all(conversationId)) values.push(row.order_ids || '');
  for (const row of db.prepare('SELECT order_id FROM orders WHERE conversation_id=?').all(conversationId)) values.push(row.order_id || '');
  return [...new Set(values.flatMap(v => String(v).split(/[,，\s]+/)).filter(Boolean))];
}

function itemsForSync(orderId, result, knownShops) {
  return normalizeOrderItems(orderId, result).filter(item => {
    // MCF seller IDs and platform store IDs belong to different namespaces.
    const sourceShops = knownShops.filter(shop => shop.source === item.source);
    return item.source === 'lingxing_mcf' || !sourceShops.length ||
      sourceShops.some(shop => String(shop.shop_id) === item.shop_id);
  });
}

function createOrderItemWriter(db) {
  require('./order-item-names').installOrderItemNameSchema(db);
  const log = db.prepare(`INSERT INTO order_item_sync(conversation_id,order_id,status,item_count,error_code,synced_at)
    VALUES(@conversation_id,@order_id,@status,@item_count,@error_code,datetime('now'))
    ON CONFLICT(conversation_id,order_id) DO UPDATE SET status=excluded.status,item_count=excluded.item_count,
    error_code=excluded.error_code,synced_at=excluded.synced_at`);
  function recordStatus(conversationId, orderId, status, count, error) {
    log.run({ conversation_id: conversationId, order_id: orderId, status, item_count: count, error_code: error || null });
  }
  const columns = ['conversation_id', 'order_id', 'source', 'shop_id', 'source_item_id', 'identity_kind',
    'platform_item_id', 'sku', 'seller_sku', 'asin', 'product_name', 'product_title', 'local_product_name', 'quantity', 'purchase_at', 'purchase_at_utc',
    'received_at', 'received_at_source', 'estimated_arrival_at', 'item_paid_amount', 'promotion_discount_amount',
    'item_tax_amount', 'currency', 'unit_price', 'order_status', 'source_updated_at'];
  const updates = columns.filter(c => !['conversation_id', 'source', 'shop_id', 'order_id', 'source_item_id',
    'received_at', 'received_at_source', 'unit_price'].includes(c));
  const upsert = db.prepare(`INSERT INTO order_item(${columns.join(',')}) VALUES(${columns.map(c => '@' + c).join(',')})
    ON CONFLICT(conversation_id,source,shop_id,order_id,source_item_id) DO UPDATE SET
    ${updates.map(c => c + '=' + (['product_title','local_product_name'].includes(c)
      ? `COALESCE(excluded.${c},order_item.${c})` : 'excluded.' + c)).join(',')},active=1,synced_at=datetime('now')`);
  const persist = db.transaction((conversationId, orderId, records) => {
    db.prepare('UPDATE order_item SET active=0 WHERE conversation_id=? AND order_id=?').run(conversationId, orderId);
    for (const item of records) upsert.run({ product_title:null,local_product_name:null,...item, conversation_id: conversationId });
    recordStatus(conversationId, orderId, 'ok', records.length);
  });
  return persist;
}

function createOrderItemSync({ db, queryOrder, ttlMs = 15 * 60 * 1000 }) {
  const {installMcfNameSchema,saveMcfNames}=require('./mcf-name-store');
  installMcfNameSchema(db);
  const {syncOrderAddresses}=require('./order-addresses');
  require('./address-resolution').installAddressSchema(db);
  const inflight = new Map();
  const persist = createOrderItemWriter(db);
  function recordStatus(conversationId, orderId, status, count, error) {
    db.prepare(`INSERT INTO order_item_sync(conversation_id,order_id,status,item_count,error_code,synced_at)
      VALUES(?,?,?,?,?,datetime('now')) ON CONFLICT(conversation_id,order_id) DO UPDATE SET
      status=excluded.status,item_count=excluded.item_count,error_code=excluded.error_code,synced_at=excluded.synced_at`)
      .run(conversationId,orderId,status,count,error||null);
  }
  async function syncOne(conversationId, orderId, force) {
    const key = JSON.stringify([conversationId, orderId]);
    if (inflight.has(key)) return inflight.get(key);
    const previous = db.prepare('SELECT * FROM order_item_sync WHERE conversation_id=? AND order_id=?').get(conversationId, orderId);
    if (!force && previous?.status === 'ok' && Date.now() - Date.parse(previous.synced_at + 'Z') < ttlMs) {
      return { order_id: orderId, status: 'ok', item_count: previous.item_count, cached: true };
    }
    const task = (async () => {
      const knownShops=db.prepare('SELECT DISTINCT source,shop_id FROM order_item WHERE conversation_id=? AND order_id=? AND active=1').all(conversationId,orderId);
      try {
        const result = await queryOrder(orderId);
        if (result.code === -1 && Array.isArray(result.data) && !result.data.length) {
          saveMcfNames(db,conversationId,orderId,null);
          syncOrderAddresses(db,conversationId,orderId,null,'order_not_found');
          recordStatus(conversationId, orderId, 'not_found', 0);
          return { order_id: orderId, status: 'not_found', item_count: 0 };
        }
        const records = itemsForSync(orderId, result, knownShops);
        if (!records.length) throw new Error('empty_order_items');
        const addressShops = [...new Set(records.map(item => item.shop_id))];
        db.transaction(()=>{persist(conversationId, orderId, records);syncOrderAddresses(db,conversationId,orderId,result,null,addressShops);
          saveMcfNames(db,conversationId,orderId,result.mcf_name_fallback);})();
        return { order_id: orderId, status: 'ok', item_count: records.length, cached: false,
          address_status:db.prepare("SELECT status FROM order_address_snapshot WHERE conversation_id=? AND order_id=? AND source='platform'").get(conversationId,orderId)?.status};
      } catch (e) {
        saveMcfNames(db,conversationId,orderId,null);
        syncOrderAddresses(db,conversationId,orderId,null,'lookup_or_storage_failed');
        const known = new Set(['invalid_order_response', 'order_identity_mismatch', 'missing_shop_id',
          'missing_item_list', 'missing_item_identity', 'duplicate_item_identity', 'empty_order_items']);
        const code = known.has(e.message) ? e.message : 'upstream_or_storage_error';
        recordStatus(conversationId, orderId, 'error', 0, code);
        return { order_id: orderId, status: 'error', error_code: code, item_count: 0 };
      }
    })();
    inflight.set(key, task);
    try { return await task; } finally { inflight.delete(key); }
  }
  async function sync(conversationId, requestedIds, force = false) {
    const allowed = associatedOrderIds(db, conversationId);
    const ids = requestedIds === undefined ? allowed : requestedIds;
    if (!Array.isArray(ids) || ids.length > 20 || ids.some(id => typeof id !== 'string' || !allowed.includes(id))) {
      throw new Error('order_not_associated_or_invalid');
    }
    const results = [];
    for (const id of [...new Set(ids)]) results.push(await syncOne(conversationId, id, force));
    return results;
  }

  const readConversation = db.prepare('SELECT order_ids FROM conversations WHERE conversation_id=?');
  const updateOrders = db.prepare('UPDATE conversations SET order_ids=? WHERE conversation_id=?');
  const associate = db.transaction((conversationId,orderId,records) => {
    const conv = readConversation.get(conversationId);
    if (!conv) throw new Error('no_conversation');
    const ids = new Set(String(conv.order_ids || '').split(/[,，\s]+/).filter(Boolean));
    ids.add(orderId);
    persist(conversationId,orderId,records);
    const orderIds = [...ids].join(',');
    updateOrders.run(orderIds,conversationId);
    return orderIds;
  });

  sync.associate = async (conversationId,orderId) => {
    if (typeof orderId !== 'string' ||
        !/^(?:[A-Za-z0-9][A-Za-z0-9_-]{0,99}|#[Ss][Vv]\d{1,97})$/.test(orderId)) {
      throw new Error('invalid_order_id');
    }
    orderId=normalizeOrderId(orderId);
    if (!readConversation.get(conversationId)) throw new Error('no_conversation');
    const knownShops=db.prepare('SELECT DISTINCT source,shop_id FROM order_item WHERE conversation_id=? AND order_id=? AND active=1').all(conversationId,orderId);
    const result = await queryOrder(orderId);
    if (result?.code === -1 && Array.isArray(result.data) && !result.data.length) throw new Error('order_not_found');
    const records = itemsForSync(orderId, result, knownShops);
    if (!records.length) throw new Error('order_not_found');
    const addressShops = [...new Set(records.map(item => item.shop_id))];
    return db.transaction(()=>{
      const ids=associate(conversationId,orderId,records);
      syncOrderAddresses(db,conversationId,orderId,result,null,addressShops);
      saveMcfNames(db,conversationId,orderId,result.mcf_name_fallback);
      return ids;
    })();
  };
  return sync;
}

module.exports = { normalizeOrderId, normalizeOrderItems, associatedOrderIds, createOrderItemSync, createOrderItemWriter };
