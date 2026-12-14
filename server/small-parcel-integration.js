const { execFileSync } = require('node:child_process');
const { createHash, randomUUID } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { Router } = require('express');
const { isDeepStrictEqual } = require('node:util');
const { issueTypes } = require('../table-manager/issue-type');
const {
  ShipmentInputError, createSmallParcelService, initializeCatalog, initializeOrderStore,
} = require('./small-parcel');
const { createOrderPreparation } = require('./small-parcel/order-preparation');
const { channelUsageCategory } = require('./small-parcel/order-store');
const { createFourPxQuoteClient } = require('./small-parcel/fourpx-quote-client');
const { createFourPxRpc } = require('./small-parcel/fourpx-rpc');
const { createFourPxOrderClient } = require('./small-parcel/fourpx-order-client');
const { createShipmentWorkflow } = require('./small-parcel/shipment-workflow');
const { createShipmentNotifications } = require('./small-parcel/shipment-notifications');
const {createCustomerNumberAllocator,wrapCustomerReferenceCarrier,createCustomerReferencePreparation}=require('./small-parcel/customer-number');

const missingSettings = '实时比价可用。配置发件人、交仓、税费和退件设置后才能创建正式货件。';
const parcelReference = (scope) => 'SP-' + createHash('sha256').update(JSON.stringify(scope)).digest('hex').slice(0, 25);
const clean = (value) => typeof value === 'string' ? value.trim() : '';
const addressChanged = '收货地址已变化，请重新识别或确认地址后再查询报价';
const useNewParcel = '这个原订单已有发货记录。要发另一票，请点击「新增一票」。';
const noteLengthLimit = 2000;
const originalItemChanged='原订单商品已变化，请重新选择商品并查询报价。';
const originalItemLocked='本票已受理，不能更换原订单商品。请使用「新增一票」。';

function readOriginalItem(db,conversationId,orderId,itemId){
  if(itemId!==undefined&&(!Number.isSafeInteger(itemId)||itemId<=0))throw new ShipmentInputError('请选择有效的原订单商品。');
  const rows=db.prepare('SELECT * FROM order_item WHERE conversation_id=? AND order_id=? AND active=1').all(conversationId,orderId);
  const item=itemId===undefined ? rows.length===1&&rows[0] : rows.find(row=>row.id===itemId);
  if(!item)throw new ShipmentInputError('请选择当前原订单中的有效商品。');
  const snapshot={id:item.id};
  for(const key of ['order_id','product_name','sku','seller_sku','platform_item_id','purchase_at','warranty_expires_on'])snapshot[key]=clean(item[key])||null;
  return snapshot;
}

function readShipmentNotes(input) {
  const notes = {};
  const issueType = clean(input.issue_type);
  if ((input.issue_type !== undefined && typeof input.issue_type !== 'string') ||
      (issueType && !issueTypes.includes(issueType))) return { error: '请选择有效的问题类型。' };
  if (issueType) notes.issue_type = issueType;
  for (const [key, label] of [['issue_detail', '详情'], ['resolution', '处理措施']]) {
    const value = input[key];
    if (value === undefined) continue;
    const note = clean(value);
    if (typeof value !== 'string' || note.length > noteLengthLimit) {
      return { error: label + '须为文本，且不能超过 ' + noteLengthLimit + ' 个字符。' };
    }
    if (note) notes[key] = note;
  }
  return { notes };
}

function matchesAddress(addresses, selection) {
  return Boolean(addresses.selected_id && addresses.candidates_version &&
    addresses.selected_id === selection.id && addresses.candidates_version === selection.version);
}

function addressText({ candidates, selected_id: selectedId }) {
  const selected = candidates.find((item) => item.id === selectedId && item.eligible);
  if (!selected || !selected.receiver || !selected.phone || selected.country_code !== 'US') {
    throw new ShipmentInputError('请核对并确认当前订单的美国收件地址和联系电话');
  }
  const oneLine = (value) => clean(value).replace(/[\r\n]+/g, ' ');
  return [
    'Recipient name: ' + oneLine(selected.receiver),
    'Shipping address:',
    oneLine(selected.address1),
    oneLine(selected.address2),
    `${oneLine(selected.city)}, ${oneLine(selected.region)} ${oneLine(selected.postcode)}`,
    'Phone number: ' + oneLine(selected.phone),
  ].filter(Boolean).join('\n');
}

function quoteChoices(eligibleQuotes, uses, preset) {
  const cheapest = eligibleQuotes[0];
  if (!cheapest) return [];
  const fastest = eligibleQuotes.reduce((best, quote) => quote.maxDays < best.maxDays ? quote : best);
  const count = quote => (uses.get(quote?.channelCode) ?? 0)
    + (preset && quote?.channelCode === preset.channelCode ? preset.initialUses ?? 0 : 0);
  const popular = eligibleQuotes.reduce((best, quote) => {
    const usesForQuote = count(quote);
    const bestCount = count(best);
    return usesForQuote > bestCount || (usesForQuote > 0 && usesForQuote === bestCount && quote.channelCode === preset?.channelCode)
      ? quote : best;
  }, null);
  const choices = new Map();
  for (const [category, quote] of [['cheapest', cheapest], ['fastest', fastest], ['popular', popular]]) {
    if (!quote) continue;
    const name = quote.channelCode === preset?.channelCode ? clean(preset.name) : '';
    const choice = choices.get(quote.channelCode) ?? { ...quote, ...(name && { channelName: name }), categories: [] };
    choice.categories.push(category);
    choices.set(quote.channelCode, choice);
  }
  return [...choices.values()];
}

function createSmallParcelRouter({
  db, catalog, service, resolveAddresses, carrier, workflow, recordSmallParcel, listSmallParcels = () => [],
  popularChannels = {}, readChannelUses = () => new Map(), readShipmentQuote = () => null,
  executionMessage = missingSettings, reconcileIntervalMs = 0, registerShipmentNotification,
  prepareCustomerReference=async()=>null,
}) {
  const router = Router({ mergeParams: true });
  const prepare = createOrderPreparation({ service });
  const cases = db.prepare('SELECT 1 FROM conversations WHERE conversation_id = ?');
  const messages = db.prepare('SELECT 1 FROM emails WHERE conversation_id = ? AND message_id = ?');
  db.exec(`
    CREATE TABLE IF NOT EXISTS small_parcel_after_sales_attempts (
      conversation_id TEXT NOT NULL,
      original_order_id TEXT NOT NULL,
      reference TEXT NOT NULL,
      PRIMARY KEY (conversation_id, original_order_id, reference)
    );
  `);
  db.exec(`
    CREATE TABLE IF NOT EXISTS small_parcel_original_items (
      reference TEXT PRIMARY KEY,snapshot TEXT NOT NULL,locked INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS small_parcel_pending_ledger (
      reference TEXT PRIMARY KEY,
      detail TEXT NOT NULL,
      next_check INTEGER NOT NULL
    );
  `);
  const savePendingLedger = db.prepare(`
    INSERT INTO small_parcel_pending_ledger VALUES (?, ?, ?)
    ON CONFLICT(reference) DO UPDATE SET detail=excluded.detail, next_check=excluded.next_check WHERE ?
  `);
  const getPendingLedger = db.prepare('SELECT detail FROM small_parcel_pending_ledger WHERE reference=?');
  const removePendingLedger = db.prepare('DELETE FROM small_parcel_pending_ledger WHERE reference=?');
  const scheduleLedgerCheck = db.prepare('UPDATE small_parcel_pending_ledger SET next_check=? WHERE reference=?');
  const dueLedger = db.prepare('SELECT reference FROM small_parcel_pending_ledger WHERE next_check<=? ORDER BY next_check LIMIT 8');
  const activeSubmissions = new Set();
  const activeOrders=new Map();
  const {hasUnresolvedFulfillment,createFulfillmentLock}=require('./operation-attempts');
  const fulfillmentLock=createFulfillmentLock(db);
  // The carrier workflow uses a separate database in production. Mirror only
  // unresolved historical claims into the shared lock, without submitting.
  const historicalReferences=[...db.prepare('SELECT original_order_id,reference FROM small_parcel_after_sales_attempts').all(),
    ...db.prepare("SELECT json_extract(detail,'$.original_order_id') AS original_order_id,reference FROM small_parcel_pending_ledger").all()];
  if(workflow?.find)for(const row of historicalReferences){
    if(!row.original_order_id)continue;
    let stored;
    try{stored=workflow.find(row.reference);}catch{fulfillmentLock.claim(row.original_order_id,'parcel','parcel',row.reference);continue;}
    if(stored&&!stored.carrierOrderId&&stored.recovery?.can_retry!==true)fulfillmentLock.claim(row.original_order_id,'parcel','parcel',row.reference);
  }
  const blockedFulfillment=(orderId,reference)=>hasUnresolvedFulfillment(db,orderId,{kind:'parcel',key:reference})||db.prepare('SELECT reference FROM small_parcel_after_sales_attempts WHERE original_order_id=?').all(orderId).some(({reference:ref})=>{
    const record=workflow?.find?.(ref);return ref!==reference&&record&&!record.carrierOrderId&&record.recovery?.can_retry!==true;
  });
  const savedOriginal=db.prepare('SELECT snapshot,locked FROM small_parcel_original_items WHERE reference=?');
  const saveOriginal=db.prepare(`INSERT INTO small_parcel_original_items(reference,snapshot) VALUES(?,?)
    ON CONFLICT(reference) DO UPDATE SET snapshot=excluded.snapshot WHERE locked=0`);
  const lockOriginal=db.prepare('UPDATE small_parcel_original_items SET locked=1 WHERE reference=?');
  function selectionState(reference,conversationId,orderId){
    const stored=savedOriginal.get(reference);
    const receipt=listSmallParcels(conversationId,orderId).find(row=>row.reference===reference);
    const pending=getPendingLedger.get(reference);
    return {locked:Boolean(stored?.locked||workflow?.find?.(reference)||receipt||activeSubmissions.has(reference)),
      original:stored ? JSON.parse(stored.snapshot) : receipt?.originalItem || (pending&&JSON.parse(pending.detail).original_item)};
  }

  function syncReceipt(reference, record) {
    if(record?.carrierOrderId){
      const linked=db.prepare('SELECT original_order_id FROM small_parcel_after_sales_attempts WHERE reference=? LIMIT 1').get(reference);
      if(linked)fulfillmentLock.release(linked.original_order_id,'parcel','parcel',reference);
    }
    const pending = getPendingLedger.get(reference);
    if (!pending || !record?.carrierOrderId || !recordSmallParcel) return;
    recordSmallParcel({ ...JSON.parse(pending.detail), small_parcel:record });
    if (record.status === 'completed') removePendingLedger.run(reference);
  }

  if (reconcileIntervalMs > 0 && workflow?.reconcile && recordSmallParcel) {
    let running = false;
    const timer = setInterval(async () => {
      if (running) return;
      running = true;
      try {
        for (const { reference } of dueLedger.all(Date.now())) {
          if (activeSubmissions.has(reference)) continue;
          scheduleLedgerCheck.run(Date.now() + reconcileIntervalMs * 4, reference);
          try {
            const stored = workflow.find(reference);
            if (!stored) {
              removePendingLedger.run(reference);
              continue;
            }
            if (stored.reason === 'carrier_rejected' && !stored.carrierOrderId) {
              scheduleLedgerCheck.run(Number.MAX_SAFE_INTEGER, reference);
              continue;
            }
            syncReceipt(reference, await workflow.reconcile(reference));
          } catch (error) {
            console.warn('[Small Parcel] Ledger reconciliation failed', reference, error.code || error.name);
          }
        }
      } catch (error) {
        console.warn('[Small Parcel] Ledger scan failed', error.code || error.name);
      } finally {
        running = false;
      }
    }, reconcileIntervalMs);
    timer.unref();
    router.stopParcelReconciliation = () => clearInterval(timer);
  }
  const linkAttempt = db.prepare(`
    INSERT OR IGNORE INTO small_parcel_after_sales_attempts VALUES (?, ?, ?)
  `);
  const listAttempts = db.prepare(`
    SELECT reference FROM small_parcel_after_sales_attempts WHERE conversation_id = ? AND original_order_id = ?
  `);
  const listMessages = db.prepare('SELECT message_id FROM emails WHERE conversation_id = ?');
  const drafts = new Map();
  const draftLifetimeMs = 30 * 60 * 1000;
  const canSubmit = Boolean(carrier && workflow);

  router.use((req, res, next) => {
    res.set('Cache-Control', 'no-store');
    if (!cases.get(req.params.id)) return res.status(404).json({ error: '未找到对应售后会话' });
    const origin = req.get('origin');
    if (req.method === 'POST' && origin && origin !== `${req.protocol}://${req.get('host')}`) {
      return res.status(403).json({ error: '请在售后工作台操作' });
    }
    next();
  });
  router.get('/catalog', (_req, res) => res.json({
    items: catalog.list(), canSubmit, ...(!canSubmit && { executionMessage }),
  }));

  function shipmentLogistics(trackingNumber, trackingEvents = [], queryStatus = 'pending') {
    return { query_status: queryStatus,
      packages: trackingNumber ? [{ tracking_number: trackingNumber, tracking_events: trackingEvents }] : [] };
  }

  function attemptReferences(conversationId, orderId) {
    const references = new Set(listAttempts.all(conversationId, orderId).map(row => row.reference));
    references.add(parcelReference([conversationId, orderId, null]));
    // Earlier first shipments used a reference derived from the conversation, order, and email.
    for (const { message_id } of listMessages.all(conversationId)) {
      if (message_id) references.add(parcelReference([conversationId, orderId, message_id]));
    }
    return references;
  }

  router.get('/shipments', (req, res) => {
    const orderId = clean(req.query.original_order_id);
    if (!orderId) return res.json({ records: [] });
    const rows = listSmallParcels(req.params.id, orderId);
    const records = rows.map(row => {
      const quote = readShipmentQuote(row.reference);
      return {
        provider: '4px', request_key: row.reference, order_id: row.carrierOrderId,
        original_order_id: row.originalOrderId, status: 'created', logistics: shipmentLogistics(row.trackingNumber),
        items: row.items, channelCode: row.selectedChannelCode,
        ...(workflow?.find?.(row.reference)?.reason === 'label_pending' && { labelPending: true }),
        ...(quote && { estimatedFee: { amountMinor: quote.amountMinor, currency: quote.currency } }),
      };
    });
    const references = attemptReferences(req.params.id, orderId);
    const created = new Set(rows.map(row => row.reference));
    for (const reference of references) {
      if (created.has(reference)) continue;
      const attempt = workflow?.find?.(reference);
      if (!attempt) continue;
      const quote = readShipmentQuote(reference);
      records.push({
        provider: '4px', request_key: reference, original_order_id: orderId,
        status: attempt.carrierOrderId ? 'created' : attempt.reason === 'carrier_rejected' ? 'failed' : 'unconfirmed',
        ...(attempt.carrierOrderId && {
          order_id: attempt.carrierOrderId, logistics: shipmentLogistics(attempt.trackingNumber),
        }),
        reason: attempt.reason, channelCode: attempt.selectedChannelCode,recovery:attempt.recovery,
        ...(attempt.reason === 'label_pending' && { labelPending: true }),
        ...(quote && { estimatedFee: { amountMinor: quote.amountMinor, currency: quote.currency } }),
      });
    }
    return res.json({ records });
  });

  router.post('/shipments/:reference/reconcile', async (req, res) => {
    const orderId = clean(req.body?.orderId);
    const { id, reference } = req.params;
    if (!orderId || !attemptReferences(id, orderId).has(reference) || !workflow?.find?.(reference)) {
      return res.status(404).json({ error: '未找到对应的递四方补发记录' });
    }
    if (!workflow.reconcile) return res.status(409).json({ error: executionMessage });
    try {
      const record = await workflow.reconcile(reference);
      syncReceipt(reference, record);
      return res.json({ found: Boolean(record?.carrierOrderId) });
    } catch {
      return res.status(502).json({ error: '暂时无法核对递四方运单，请稍后再查' });
    }
  });

  router.get('/shipments/:reference/logistics', async (req, res) => {
    const orderId = clean(req.query.original_order_id);
    const row = orderId && listSmallParcels(req.params.id, orderId).find(item => item.reference === req.params.reference);
    const attempt = !row && orderId && attemptReferences(req.params.id, orderId).has(req.params.reference)
      ? workflow?.find?.(req.params.reference) : null;
    if (!row && !attempt?.carrierOrderId) return res.status(404).json({ error: '未找到对应的递四方补发单' });
    const linked = row ?? attempt;
    let trackingNumber = linked.trackingNumber;
    if (!carrier) return res.json(shipmentLogistics(trackingNumber, [], 'unavailable'));
    const checked_at = new Date().toISOString();
    try {
      if (!trackingNumber) trackingNumber = (await carrier.lookupOrder(linked.reference))?.trackingNumber;
      const events = trackingNumber ? await carrier.getTracking(trackingNumber) : [];
      return res.json({ ...shipmentLogistics(trackingNumber, events, events.length ? 'available' : 'pending'), checked_at });
    } catch {
      return res.json({ ...shipmentLogistics(trackingNumber, [], 'unavailable'), checked_at });
    }
  });

  router.post('/preview', async (req, res, next) => {
    try {
      const { id } = req.params;
      const orderId = clean(req.body?.orderId);
      const rawMessageId = req.body?.messageId;
      const messageId = clean(rawMessageId) || null;
      if (!orderId || orderId.length > 100) throw new ShipmentInputError('请先关联原订单');
      if ((rawMessageId != null && typeof rawMessageId !== 'string') || (messageId && !messages.get(id, messageId))) {
        throw new ShipmentInputError('请先关联原订单并选中当前来信');
      }
      const originalItem=readOriginalItem(db,id,orderId,req.body?.originalItemId);
      let addresses;
      try { addresses = resolveAddresses(db, id, orderId); }
      catch (error) {
        if (error.message !== 'address_order_not_associated') throw error;
        throw new ShipmentInputError('原订单未关联到当前售后会话');
      }
      const pasted = clean(req.body?.recipientText);
      const selection = req.body?.addressCandidateId !== undefined || req.body?.addressCandidatesVersion !== undefined
        ? { id: clean(req.body.addressCandidateId), version: clean(req.body.addressCandidatesVersion) } : null;
      if (selection && !matchesAddress(addresses, selection)) return res.status(409).json({ error: addressChanged });
      if (pasted.length > 4000) throw new ShipmentInputError('请粘贴收件地址和电话段落');
      const newShipmentId = req.body?.newShipmentId;
      if (newShipmentId !== undefined && (typeof newShipmentId !== 'string' || !/^[a-f0-9]{32}$/.test(newShipmentId))) {
        throw new ShipmentInputError('新增一票的编号无效，请重新开始');
      }
      const refScope = [id, orderId, messageId];
      if (newShipmentId) refScope.push(newShipmentId);
      const retryReference=clean(req.body?.retryReference);
      if(retryReference&&!attemptReferences(id,orderId).has(retryReference))return res.status(404).json({error:'未找到原小件发货申请'});
      const reference = retryReference||parcelReference(refScope);
      if(activeOrders.has(orderId)&&activeOrders.get(orderId)!==reference)return res.status(409).json({error:'原小件发货正在提交，请先核对原单'});
      const unresolved=blockedFulfillment(orderId,reference);
      if(unresolved)return res.status(409).json({error:'原小件发货结果尚未核实，请先核对原单，不能换号重提'});
      const recovery=workflow?.find?.(reference)?.recovery;
      if(retryReference&&!recovery?.can_retry)return res.status(409).json({error:'原发货申请尚不能重试，请先核对结果'});
      const frozen=selectionState(reference,id,orderId);
      if(frozen.locked&&!isDeepStrictEqual(frozen.original,originalItem))return res.status(409).json({error:originalItemLocked});
      const input = {
        reference, recipientText: !selection && pasted ? pasted : addressText(addresses), urgent: req.body?.urgent,
        parcel: { weightGrams: req.body?.weightGrams }, items: req.body?.items,
      };
      const { eligibleQuotes, ...result } = await prepare(input);
      const category = channelUsageCategory(result.shipment);
      const choices = result.status === 'ready_to_submit'
        ? quoteChoices(eligibleQuotes, readChannelUses(category), popularChannels[category]) : [];
      const review = { ...result, originalItem,quoteChoices: choices,recovery };
      if (!canSubmit || result.status !== 'ready_to_submit') {
        return res.json({ ...review, canSubmit: false, ...(!canSubmit && { executionMessage }) });
      }
      if (!newShipmentId && listSmallParcels(id, orderId).some(row => row.reference !== reference)) {
        return res.json({ ...review, canSubmit: false, executionMessage: useNewParcel });
      }
      try {
        carrier.validateOrder({
          idempotencyKey: reference, shipment: result.shipment,
          recipient: result.recipient, quote: result.selectedQuote,
        });
      } catch (error) {
        if (!(error instanceof ShipmentInputError)) throw error;
        return res.json({ ...review, canSubmit: false, executionMessage: error.message });
      }
      for (const [key, draft] of drafts) {
        if (draft.expires < Date.now() && !draft.running) drafts.delete(key);
      }
      if (drafts.size >= 1000) return res.status(503).json({ error: '比价确认过多，请稍后再试' });
      const token = randomUUID();
      drafts.set(token, {
        id, orderId, messageId, selection, originalItem,newShipmentId, expires: Date.now() + draftLifetimeMs,
        input, recipient:result.recipient, choices, defaultChannel: result.selectedQuote.channelCode,retryToken:recovery?.can_retry?recovery.retry_token:null,
      });
      return res.json({ ...review, canSubmit: true, token });
    } catch (error) {
      if (error instanceof ShipmentInputError) return res.status(400).json({ error: error.message });
      return next(error);
    }
  });

  router.post('/submit', async (req, res, next) => {
    if (!canSubmit) return res.status(409).json({ error: executionMessage });
    const draft = drafts.get(clean(req.body?.token));
    if (!draft || draft.id !== req.params.id || draft.expires < Date.now()) {
      return res.status(409).json({ error: '报价确认已过期，请重新试算' });
    }
    const requestedChannel = req.body?.selectedChannelCode;
    const channel = requestedChannel === undefined ? draft.chosenChannel ?? draft.defaultChannel : clean(requestedChannel);
    const chosen = draft.choices.find(quote => quote.channelCode === channel);
    if (!chosen || (draft.chosenChannel && draft.chosenChannel !== channel)) {
      return res.status(409).json({ error: '该渠道无法用于当前这票，请重新查询报价。' });
    }
    try {
      if (draft.completed) return res.json(draft.completed);
      if (!draft.running) {
        const { reference } = draft.input;
        if (activeSubmissions.has(reference)) {
          return res.status(409).json({ error: '当前这票正在提交，请稍后核对发货记录。' });
        }
        const frozen=selectionState(reference,draft.id,draft.orderId);
        if(frozen.locked){
          if(!isDeepStrictEqual(frozen.original,draft.originalItem))return res.status(409).json({error:originalItemLocked});
        }else{
          let current;
          try{current=readOriginalItem(db,draft.id,draft.orderId,draft.originalItem.id);}catch{return res.status(409).json({error:originalItemChanged,code:'original_item_changed'});}
          if(!isDeepStrictEqual(current,draft.originalItem))return res.status(409).json({error:originalItemChanged,code:'original_item_changed'});
        }
        // The workflow claims the reference before calling the carrier.
        const canReviseNotes = typeof workflow.find === 'function' && !workflow.find(reference);
        const { notes, error } = draft.notes && !canReviseNotes ? { notes: draft.notes } : readShipmentNotes(req.body ?? {});
        if (error) return res.status(400).json({ error });
        if (!draft.newShipmentId && listSmallParcels(draft.id, draft.orderId).some(row => row.reference !== draft.input.reference)) {
          return res.status(409).json({ error: useNewParcel });
        }
        const blocked=blockedFulfillment(draft.orderId,reference);
        const activeReference=activeOrders.get(draft.orderId);
        if(blocked||activeReference&&activeReference!==reference)throw new ShipmentInputError('原小件发货结果尚未核实，请先核对原单，不能换号重提');
        if (draft.selection) {
          try {
            const addresses = resolveAddresses(db, draft.id, draft.orderId);
            if (!matchesAddress(addresses, draft.selection)) return res.status(409).json({ error: addressChanged });
          } catch (error) {
            if (error.message !== 'address_order_not_associated') throw error;
            return res.status(409).json({ error: addressChanged });
          }
        }
        draft.chosenChannel = channel;
        draft.notes = notes;
        draft.running = (async () => {
          activeSubmissions.add(reference);
          activeOrders.set(draft.orderId,reference);
          try {
            if(blockedFulfillment(draft.orderId,reference)||!fulfillmentLock.claim(draft.orderId,'parcel','parcel',reference))throw new ShipmentInputError('原订单已有发货处理中，请先核对原单');
            const customerReference=await prepareCustomerReference(reference,{conversationId:draft.id,orderId:draft.orderId});
            saveOriginal.run(reference,JSON.stringify(draft.originalItem));
            linkAttempt.run(draft.id, draft.orderId, reference);
            if (registerShipmentNotification && !workflow.find?.(reference)) {
              registerShipmentNotification(reference, draft.orderId);
            }
            if (recordSmallParcel) savePendingLedger.run(reference, JSON.stringify({
              conversation_id: draft.id, request_key: reference, original_order_id: draft.orderId,
              message_id: draft.messageId, items: draft.input.items, ...draft.notes,
              original_item:draft.originalItem,
              ...(customerReference&&{customer_reference:customerReference.customerNumber,submitted_at:customerReference.allocatedAt}),
              address:{receiver:draft.recipient.name,phone:draft.recipient.phone,
                address1:draft.recipient.street,address2:draft.recipient.addressLine2,
                city:draft.recipient.city,region:draft.recipient.state,
                postcode:draft.recipient.postalCode,country_code:draft.recipient.countryCode},
            }), Date.now() + reconcileIntervalMs, canReviseNotes ? 1 : 0);
            const result = await workflow.fulfill({ ...draft.input, selectedChannelCode: channel,
              confirmedQuote: { amountMinor: chosen.amountMinor, currency: chosen.currency },
              ...(draft.retryToken&&{retryToken:draft.retryToken}),
            });
            if(result.carrierOrderId||workflow.find?.(reference))lockOriginal.run(reference);
            syncReceipt(reference, result);
            if (result.status === 'completed') draft.completed = result;
            return result;
          } finally {
            const stored=workflow.find?.(reference);
            if(!stored||stored.carrierOrderId||stored.recovery?.can_retry)fulfillmentLock.release(draft.orderId,'parcel','parcel',reference);
            activeSubmissions.delete(reference);
            if(activeOrders.get(draft.orderId)===reference)activeOrders.delete(draft.orderId);
          }
        })().finally(() => { draft.running = null; });
      }
      return res.json(await draft.running);
    } catch (error) {
      if (error instanceof ShipmentInputError) return res.status(409).json({ error: error.message });
      return next(error);
    }
  });
  return router;
}

function readCredentials(directory) {
  const { FOURPX_APP_KEY, FOURPX_APP_SECRET, FOURPX_ACCESS_TOKEN } = process.env;
  if (FOURPX_APP_KEY && FOURPX_APP_SECRET) {
    return { appKey: FOURPX_APP_KEY, appSecret: FOURPX_APP_SECRET, accessToken: FOURPX_ACCESS_TOKEN };
  }
  const file = path.join(directory, '4px.local.psd1');
  if (process.platform !== 'win32' || !fs.existsSync(file)) return {};
  try {
    const output = execFileSync('pwsh.exe', [
      '-NoProfile', '-NonInteractive', '-Command',
      "$ErrorActionPreference='Stop'; Import-PowerShellDataFile -LiteralPath $env:SMALL_PARCEL_CREDENTIAL_FILE | ConvertTo-Json -Compress",
    ], {
      env: { ...process.env, SMALL_PARCEL_CREDENTIAL_FILE: file },
      windowsHide: true, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 10000,
    });
    const { AppKey, AppSecret, AccessToken } = JSON.parse(output);
    return { appKey: AppKey, appSecret: AppSecret, accessToken: AccessToken };
  } catch {
    console.warn('[Small Parcel] Unable to read local 4PX credentials.');
    return {};
  }
}

function mountSmallParcelWorkbench(app, { db, serviceLedger }) {
  const Database = require('better-sqlite3');
  const directory = fs.realpathSync(process.env.SMALL_PARCEL_DATA_DIR
    || path.join(__dirname, '..', '..', '小件发货', 'small-parcel'));
  const privateRoot = path.relative(fs.realpathSync(path.join(__dirname, '..')), directory);
  if (privateRoot !== '..' && !privateRoot.startsWith('..' + path.sep) && !path.isAbsolute(privateRoot)) {
    throw new Error('小件发货数据目录须在售后静态目录之外');
  }
  const parcelDb = new Database(path.join(directory, 'customs.sqlite3'));
  parcelDb.pragma('busy_timeout = 5000');
  const catalog = initializeCatalog(parcelDb);
  const credentials = readCredentials(directory);
  const configured = clean(credentials.appKey) && clean(credentials.appSecret);
  const options = { ...credentials, sandbox: process.env.FOURPX_SANDBOX === 'true' };
  let carrier;
  let workflow;
  let orderConfig;
  let prepareCustomerReference;
  let executionMessage = configured ? missingSettings : '请先配置递四方实时报价凭据';
  const settingsFile = path.join(directory, '4px-order.local.json');
  if (configured && fs.existsSync(settingsFile)) {
    try {
      orderConfig = JSON.parse(fs.readFileSync(settingsFile, 'utf8'));
      if (!orderConfig || typeof orderConfig !== 'object' || Array.isArray(orderConfig)) {
        throw new TypeError('Invalid 4PX order configuration');
      }
    } catch {
      executionMessage = '请检查本地递四方下单配置';
    }
  }
  let notifications;
  if (orderConfig?.shipmentFeishuWebhook && !options.sandbox) {
    try {
      notifications = createShipmentNotifications({ db: parcelDb, webhook: orderConfig.shipmentFeishuWebhook });
    } catch {
      console.warn('[Small Parcel] Feishu notification configuration unavailable');
    }
  }
  const flushNotifications = () => {
    void notifications?.flush().catch(() => console.warn('[Small Parcel] Feishu notification queue unavailable'));
  };
  const orderStore = initializeOrderStore(parcelDb);
  const service = createSmallParcelService({
    catalog, orderStore,
    fetchQuotes: configured
      ? createFourPxQuoteClient({
        ...options,
        channelRules: orderConfig?.settings?.channelRules ?? {},
        channelAllowlistCountries: orderConfig?.settings?.channelAllowlistCountries ?? [],
      })
      : async () => { throw new Error('递四方凭据未配置'); },
  });
  if (orderConfig) {
    try {
      const { sender, settings, labelDirectory } = orderConfig;
      if (!sender || !settings) throw new TypeError('Order settings incomplete');
      const rawCarrier = createFourPxOrderClient({ call: createFourPxRpc(options), sender, settings,
        reportSubmissionError: detail => console.warn('[Small Parcel] 4PX create failed', JSON.stringify(detail)),
      });
      let numberClient;
      const allocator=createCustomerNumberAllocator({db,listRemote:prefix=>{
        if(!numberClient){
          const config=require('./feishu-after-sales-runtime').readSyncConfig();
          if(!config.appId||!config.appSecret)throw Error('customer_number_credentials_missing');
          numberClient=require('./feishu-after-sales-client').createFeishuAfterSalesClient({appId:config.appId,appSecret:config.appSecret});
        }
        return numberClient.listChildOrderNumbersByPrefix(prefix);
      }});
      carrier=wrapCustomerReferenceCarrier(rawCarrier,reference=>allocator.find('parcel:'+reference)?.customerNumber);
      workflow = createShipmentWorkflow({
        db: parcelDb, service, carrier, labelDirectory, readOrderDate: orderStore.beijingOrderDate,
        onCarrierReceipt: notifications && (record => {
          try {
            notifications.confirm(record);
            flushNotifications();
          } catch {
            console.warn('[Small Parcel] Could not queue Feishu notification', record.reference);
          }
        }),
      });
      prepareCustomerReference=createCustomerReferencePreparation({allocator,findShipment:reference=>workflow.find(reference)||orderStore.find(reference),
        listParcels:(conversation,orderId)=>serviceLedger.listSmallParcels(conversation,orderId)});
    } catch {
      executionMessage = '请检查本地递四方下单配置';
    }
  }
  if (carrier && workflow && !options.sandbox) {
    const refreshReceipts = () => {
      void serviceLedger.refreshSmallParcelReceipts(reference => carrier.lookupOrder(reference))
        .catch(() => console.warn('[Small Parcel] Could not refresh carrier receipts'));
    };
    setInterval(refreshReceipts, 60000).unref();
    refreshReceipts();
  }
  if (notifications && workflow) {
    setInterval(flushNotifications, 30000).unref();
    flushNotifications();
  }
  app.use('/api/conversations/:id/small-parcel', createSmallParcelRouter({
    db, catalog, service, carrier, workflow, executionMessage,prepareCustomerReference,
    resolveAddresses: require('./address-resolution').resolveAddresses,
    recordSmallParcel: (detail) => serviceLedger.recordSmallParcel(detail),
    listSmallParcels: (conversation, orderId) => serviceLedger.listSmallParcels(conversation, orderId),
    popularChannels: orderConfig?.settings?.popularChannels ?? {},
    readChannelUses: orderStore.channelUses,
    readShipmentQuote: reference => orderStore.find(reference)?.quote,
    reconcileIntervalMs: 30000,
    registerShipmentNotification: notifications && ((reference, orderId) => {
      try {
        notifications.register(reference, orderId);
      } catch {
        console.warn('[Small Parcel] Could not register Feishu notification', reference);
      }
    }),
  }));
}

module.exports = { createSmallParcelRouter, mountSmallParcelWorkbench };
