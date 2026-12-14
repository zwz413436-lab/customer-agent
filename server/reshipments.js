const {createHash, randomInt, randomUUID} = require('node:crypto');
const {Router} = require('express');
const {associatedOrderIds} = require('./order-item-sync');
const {installMcfLogisticsSchema,readMcfLogistics,saveMcfLogistics} = require('./mcf-logistics');
const {readCaseNotes}=require('./after-sales-notes');
const {createOperationAttempts,definiteRejection,hasUnresolvedFulfillment,createFulfillmentLock}=require('./operation-attempts');

const {schema,installReshipmentSchema,reshipmentOrderId}=require('./reshipment-identifiers');
const success = code => code === 0 || code === '0';
const validKey = key => typeof key === 'string' && /^[A-Za-z0-9_-]{1,100}$/.test(key);
const clean = value => typeof value === 'string' ? value.trim() : '';
const shopNameForLingxing = value => clean(value) === 'URTOM' ? 'URTOM-US' : clean(value);

function readInput(body) {
  const address = Object.fromEntries(['receiver','country_code','region','city','address1','address2','postcode','phone_number']
    .map(key => [key, clean(body.address?.[key])]));
  address.country_code = address.country_code.toUpperCase();
  const original = clean(body.original_msku);
  const orderId = clean(body.order_id);
  const replacement = clean(body.replacement_msku) || original;
  const rawItems = Object.hasOwn(body,'items') ? body.items : [{
    replacement_sku:body.replacement_sku,replacement_msku:replacement,quantity:body.quantity,
  }];
  if (!Array.isArray(rawItems) || !rawItems.length || rawItems.length > 50) return null;
  const items = rawItems.map(item => ({replacement_sku:clean(item?.replacement_sku),
    replacement_msku:clean(item?.replacement_msku),quantity:item?.quantity}));
  const form = body.submission_source === 'review_form';
  if (items.some(item => !(form ? item.replacement_sku : item.replacement_sku || item.replacement_msku) ||
      !Number.isSafeInteger(item.quantity) || item.quantity < 1 ||
      item.replacement_sku.length > 300 || item.replacement_msku.length > 300) ||
      new Set(items.map(item=>item.replacement_sku || item.replacement_msku)).size !== items.length) return null;
  items.sort((a,b)=>(a.replacement_sku || a.replacement_msku).localeCompare(b.replacement_sku || b.replacement_msku,'en'));
  const service = body.delivery_service ?? '标准配送';
  if (!validKey(body.request_key) || !orderId || !original ||
      !['保留订单','立即配送'].includes(body.delivery_operation) || !['标准配送','加急配送','优先配送'].includes(service) ||
      !/^[A-Z]{2}$/.test(address.country_code) ||
      ![address.receiver,address.region,address.address1,address.postcode].every(Boolean) ||
      (!address.city && address.country_code !== 'JP') ||
      [orderId,original,replacement,...Object.values(address)].some(value => value.length > 300)) return null;
  return {
    request_key: body.request_key, order_id: orderId, original_msku: original, items,
    delivery_operation: body.delivery_operation, delivery_service: service, address,
  };
}

async function readReshipmentLogistics(query,row) {
  const result = await query(reshipmentOrderId(row),row.shop_id);
  if (!success(result?.code) || !Array.isArray(result.data)) return null;
  const matches = result.data.filter(order=>order?.seller_fulfillment_order_id === reshipmentOrderId(row) &&
    String(order.sid) === String(row.shop_id));
  return matches.length === 1 ? matches[0] : null;
}

function createReshipmentRouter(db, lingxing, {ledger = db, simulated = false, observeShipping,recordDetails} = {}) {
  installReshipmentSchema(db);
  if(ledger!==db)installReshipmentSchema(ledger);
  const router = Router({mergeParams: true});
  const attempts=createOperationAttempts(ledger);
  const fulfillmentLock=createFulfillmentLock(ledger);
  const retryInfo=row=>{
    const safe=row.status==='rejected'&&definiteRejection({error_details:JSON.parse(row.upstream_error_details||'[]')});
    const last=attempts.latest('reship',row.conversation_id,row.request_key);
    return {can_retry:safe,retry_token:safe?(last?.attempt_key||'legacy-'+row.payload_hash):null,can_check:['unknown','submitting'].includes(row.status)};
  };
  installMcfLogisticsSchema(db);
  const find = ledger.prepare('SELECT * FROM reshipments WHERE conversation_id=? AND request_key=?');
  const save = ledger.prepare(`
    INSERT INTO reshipments(conversation_id,request_key,payload_hash,original_order_id,reshipment_order_id,shop_id,status)
    VALUES (?,?,?,?,?,?,'submitting') ON CONFLICT(conversation_id,request_key) DO NOTHING
  `);
  const update = ledger.prepare(`
    UPDATE reshipments SET status=?, upstream_request_id=?, upstream_code=?, upstream_error_details=?
    WHERE conversation_id=? AND request_key=? AND status IN ('submitting','unknown')
  `);

  const findOrderId = ledger.prepare('SELECT 1 FROM reshipments WHERE reshipment_order_id=?');

  function responseData(row) {
    const {payload_hash, upstream_error_details, ...data} = row;
    const details = JSON.parse(upstream_error_details);
    const error = row.status === 'rejected'
      ? {error:/no inventory available|库存不足|无可用库存/i.test(JSON.stringify(details)) ? 'reshipment_no_inventory' : 'reshipment_rejected'}
      : {};
    const recovery=retryInfo(row);
    const latest=attempts.latest('reship',row.conversation_id,row.request_key);
    const retryInput=recovery.can_retry&&latest?.payload_json?JSON.parse(latest.payload_json).input:null;
    return {...data,order_id:row.reshipment_order_id,...error,recovery,...(retryInput&&{retry_input:retryInput}),...(simulated ? {simulated:true} : {}),upstream_error_details:details,
      logistics:readMcfLogistics(db,row.reshipment_order_id,row.shop_id)};
  }

  function respond(res, row, fresh = false) {
    const status = row.status === 'created' ? (fresh ? 201 : 200) : row.status === 'rejected' ? 422 : 202;
    return res.status(status).json(responseData(row));
  }

  router.use((_req,res,next) => { res.set('Cache-Control','no-store'); next(); });
  const listCreated = ledger.prepare("SELECT * FROM reshipments WHERE conversation_id=? AND original_order_id=? AND status='created' ORDER BY reshipment_order_id");
  router.get('/',(req,res)=>{
    const original = clean(req.query.original_order_id);
    if (!original || original.length > 300) return res.status(400).json({error:'invalid_original_order_id'});
    const rows=req.query.include_pending==='1'?ledger.prepare('SELECT * FROM reshipments WHERE conversation_id=? AND original_order_id=? ORDER BY reshipment_order_id').all(req.params.id,original):listCreated.all(req.params.id,original);
    return res.json({records:rows.map(responseData)});
  });
  router.post('/', async (req,res,next) => {
    const body = req.body || {};
    const {notes,error}=readCaseNotes(body);
    if (error) return res.status(400).json({error});
    const input = readInput(body);
    if (!input) return res.status(400).json({error:'invalid_reshipment'});
    if (simulated || body.submission_source === 'review_form') {
      const shopId = Number(body.shop_id);
      const packingDate = clean(body.packing_date);
      const preview = {
        shopId,packingDate,
        customOrderId:clean(body.order_number), packingNumber:clean(body.packing_number),
        sameOrder:body.same_order === true, packingNote:clean(body.packing_note),
        buyerEmail:clean(body.buyer_email), unbranded:body.unbranded === true, blockAmazon:body.block_amazon === true,
      };
      const date = new Date(packingDate+'T00:00:00Z');
      const validDate = /^\d{4}-\d{2}-\d{2}$/.test(packingDate) && Number.isFinite(date.getTime()) &&
        date.toISOString().slice(0,10) === packingDate;
      if (!Number.isSafeInteger(shopId) || shopId < 1 || input.items.some(item=>!item.replacement_sku) || !validDate ||
          !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(preview.buyerEmail) ||
          Object.values(preview).some(value=>typeof value === 'string' && value.length > 300)) {
        return res.status(400).json({error:'invalid_reshipment_preview'});
      }
      input.preview = preview;
    }
    const caseId = req.params.id;
    const conversation = db.prepare('SELECT email FROM conversations WHERE conversation_id=?').get(caseId);
    if (!conversation) return res.status(404).json({error:'no_conversation'});
    const key = input.request_key;
    const issueType=notes.issue_type;
    const fingerprint = createHash('sha256').update(JSON.stringify(input)).digest('hex');
    // Existing single-product records were hashed before items was introduced.
    const single=input.items.length===1 ? input.items[0] : null;
    const legacySubmission=single && (input.preview || !single.replacement_sku) ? {
      request_key:input.request_key,order_id:input.order_id,original_msku:input.original_msku,
      replacement_msku:single.replacement_sku ? clean(body.replacement_msku)||input.original_msku : single.replacement_msku,
      quantity:single.quantity,delivery_operation:input.delivery_operation,delivery_service:input.delivery_service,address:input.address,
      ...(input.preview ? {preview:{shopId:input.preview.shopId,replacementSku:single.replacement_sku,
        packingDate:input.preview.packingDate,customOrderId:input.preview.customOrderId,packingNumber:input.preview.packingNumber,
        sameOrder:input.preview.sameOrder,packingNote:input.preview.packingNote,buyerEmail:input.preview.buyerEmail,
        unbranded:input.preview.unbranded,blockAmazon:input.preview.blockAmazon}} : {}),
    } : null;
    const legacyFingerprint=legacySubmission && createHash('sha256').update(JSON.stringify(legacySubmission)).digest('hex');
    const previous=find.get(caseId,key);
    const retryToken=clean(body.retry_token);
    const retryRow=previous&&retryToken&&retryInfo(previous).can_retry&&retryInfo(previous).retry_token===retryToken?previous:null;
    const existing = () => {
      const row = find.get(caseId,key);
      if(row.payload_hash !== fingerprint && row.payload_hash !== legacyFingerprint)return res.status(409).json({error:'idempotency_conflict'});
      if(issueType && !simulated)recordDetails?.({conversation_id:caseId,request_key:key,issue_type:issueType});
      return respond(res,row);
    };
    try {
      if (previous&&!retryRow) return existing();
      const unresolved=()=>hasUnresolvedFulfillment(ledger,input.order_id,{kind:'reship',scope:caseId,key});
      if(!simulated&&unresolved())return res.status(409).json({error:'reshipment_result_unconfirmed'});
      if (!associatedOrderIds(db,caseId).includes(input.order_id)) {
        return res.status(400).json({error:'order_not_associated'});
      }
      if(!simulated&&db.prepare("SELECT 1 FROM sqlite_master WHERE name='address_selection'").get()){
        const {resolveAddresses,selectedAddressMatches}=require('./address-resolution');
        const resolved=resolveAddresses(db,caseId,input.order_id);
        const manual=selectedAddressMatches(db,caseId,input.order_id,input.address,body.address_candidate_id);
        if((resolved.blocked||resolved.candidates.some(c=>c.source==='manual')||resolved.candidates.filter(c=>c.source!=='order').length>=2||body.address_candidate_id)&&!manual)
          return res.status(409).json({error:'address_selection_required'});
      }
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(input.preview?.buyerEmail || conversation.email)) {
        return res.status(400).json({error:'invalid_customer_email'});
      }
      let matches, sellers;
      try {
        const order = await lingxing.queryOrderWithFallback(input.order_id,caseId);
        matches = (order.data || []).filter(item => {
          const responseOrderId = item._source === 'mcf' || item._source === 'multi_platform'
            ? item._requested_order_id : item.amazon_order_id;
          return responseOrderId === input.order_id &&
            item.item_list?.some(line => line.seller_sku === input.original_msku);
        });
        if (matches.length) sellers = await lingxing.querySellerList();
      } catch {
        return res.status(502).json({error:'lingxing_order_lookup_failed'});
      }
      if (!matches.length) return res.status(400).json({error:'original_order_item_not_found'});
      const shops = new Set(matches.map(item => Number(item.sid)));
      if (shops.size !== 1) return res.status(409).json({error:'ambiguous_original_shop'});
      const [originalShopId] = shops;
      const preview = input.preview;
      const resolvedItems = input.items.map(item=>{
        const product = item.replacement_sku && lingxing.resolveReplacement?.(item.replacement_sku);
        return {replacement_sku:item.replacement_sku || null,
          replacement_msku:item.replacement_sku ? clean(product?.msku) : item.replacement_msku,
          shopName:shopNameForLingxing(product?.shopName),quantity:item.quantity};
      });
      if (resolvedItems.some(item=>!item.replacement_msku)) return res.status(422).json({error:'replacement_msku_unresolved'});
      if (new Set(resolvedItems.map(item=>item.replacement_msku)).size !== resolvedItems.length)
        return res.status(422).json({error:'duplicate_reshipment_msku'});
      const catalogItems=resolvedItems.filter(item=>item.replacement_sku);
      if (catalogItems.some(item=>!item.shopName)) return res.status(422).json({error:'lingxing_shop_not_resolved'});
      if (new Set(catalogItems.map(item=>item.shopName)).size > 1)
        return res.status(422).json({error:'reshipment_mixed_shops'});
      const shopName = catalogItems[0]?.shopName;
      const eligibleShops = sellers?.filter(seller => seller.country && (preview
        ? shopName && clean(seller.name) === shopName
        : Number(seller.sid) === originalShopId)) || [];
      const shop = eligibleShops.length === 1 ? eligibleShops[0] : null;
      const shopId = Number(shop?.sid);
      if (!Number.isSafeInteger(shopId) || shopId < 1 || !shop?.name || !shop?.country) {
        return res.status(422).json({error:'lingxing_shop_not_resolved'});
      }
      if (preview && preview.shopId !== shopId) return res.status(409).json({error:'preview_shop_product_mismatch'});
      if (catalogItems.some(item=>item.shopName !== clean(shop.name)))
        return res.status(422).json({error:'reshipment_mixed_shops'});
      if (find.get(caseId,key)&&!retryRow) return existing();
      if(retryRow&&(retryRow.original_order_id!==input.order_id||retryRow.shop_id!==shopId))return res.status(409).json({error:'idempotency_conflict'});
      const packingDate = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',dateStyle:'short'}).format();
      let orderId = retryRow?.reshipment_order_id || preview?.customOrderId;
      if(retryRow&&preview?.customOrderId&&preview.customOrderId!==retryRow.reshipment_order_id)return res.status(409).json({error:'retry_order_number_changed'});
      if (orderId && !retryRow && findOrderId.get(orderId)) return res.status(409).json({error:'reshipment_order_number_in_use'});
      if (!orderId && simulated) orderId = 'SIM-ASR-' + randomUUID().replaceAll('-','');
      if (!orderId) {
        const prefix = 'CUSTOMER-' + packingDate.replaceAll('-','');
        for (let attempt=0; attempt<4; attempt++) {
          const candidate = prefix + String(randomInt(1_000_000_000)).padStart(9,'0');
          if (!findOrderId.get(candidate)) {
            orderId = candidate;
            break;
          }
        }
        if (!orderId) return res.status(503).json({error:'reshipment_order_number_unavailable'});
      }
      const payload = {
        store_name: shop.name, country: shop.country, order_id: orderId,
        ...Object.fromEntries(Object.entries(input.address).filter(([,value]) => value)),
        buyers_mailbox: preview?.buyerEmail || conversation.email,
        order_id_for_packing: input.order_id,
        date_for_packing: packingDate,
        delivery_operation: input.delivery_operation, delivery_service: input.delivery_service,
        item_list: resolvedItems.map(item=>({msku:item.replacement_msku,quantity_shipped:item.quantity})),
        ...(preview ? {
          is_blank_box:preview.unbranded ? '是' : '否', is_block_amzl:preview.blockAmazon ? '是' : '否',
          order_id_for_packing:preview.sameOrder ? orderId : preview.packingNumber || orderId,
          date_for_packing:preview.packingDate, remark_for_packing:preview.packingNote,
        } : {}),
      };
      let attemptToken;
      const saved = ledger.transaction(() => {
        if(!simulated&&unresolved())return 0;
        let changed;
        if(retryRow){
          const latest=find.get(caseId,key);
          if(!latest||retryInfo(latest).retry_token!==retryToken)return 0;
          if(!simulated&&!fulfillmentLock.claim(input.order_id,'reship',caseId,key))return 0;
          attempts.import('reship',caseId,key,'rejected',{payload_hash:latest.payload_hash},JSON.parse(latest.upstream_error_details));
          const expected=attempts.latest('reship',caseId,key).attempt_key;
          attemptToken=attempts.begin('reship',caseId,key,{input,payload},expected);
          if(!attemptToken)return 0;
          changed=ledger.prepare("UPDATE reshipments SET payload_hash=?,status='submitting',upstream_request_id=NULL,upstream_code=NULL,upstream_error_details='[]' WHERE conversation_id=? AND request_key=? AND status='rejected'").run(fingerprint,caseId,key).changes;
          if(!changed)throw Error('reshipment_retry_claim_failed');
        }else{
          if(find.get(caseId,key))return 0;
          if(!simulated&&!fulfillmentLock.claim(input.order_id,'reship',caseId,key))return 0;
          changed=save.run(caseId,key,fingerprint,input.order_id,orderId,shopId).changes;
          if(changed){attemptToken=attempts.begin('reship',caseId,key,{input,payload});if(!attemptToken)throw Error('reshipment_attempt_claim_failed');}
        }
        if (changed && !simulated) recordDetails?.({conversation_id:caseId,request_key:key,
          ...notes,issue_type:issueType || null,follow_up_initiated_at:new Date().toISOString(),
          items:resolvedItems.map(({shopName,...item})=>item),
          ...(resolvedItems.length === 1 ? {quantity:resolvedItems[0].quantity,
            replacement_sku:resolvedItems[0].replacement_sku,replacement_msku:resolvedItems[0].replacement_msku} : {}),
          original_msku:input.original_msku,
          address:input.address,
        });
        return changed;
      })();
      if (!saved){if(unresolved())return res.status(409).json({error:'reshipment_result_unconfirmed'});return existing();}
      let result;
      try {
        result = await lingxing.createMcfOrder(payload);
      } catch (error) {
        const cause=error.cause?.code || error.code || '';
        const timeout=['TimeoutError','AbortError'].includes(error.name) || /TIMEDOUT|TIMEOUT/.test(cause);
        const unreachable=/ECONN|ENOTFOUND|EAI_AGAIN|CERT|TLS/.test(cause) || (error.name==='TypeError' && /fetch/i.test(error.message));
        const code=timeout?'lingxing_timeout':unreachable?'lingxing_unreachable':'lingxing_submission_unconfirmed';
        const message=error.httpStatus ? '领星服务返回 HTTP '+error.httpStatus+'，订单创建结果待核对。' : '';
        update.run('unknown',null,error.httpStatus == null ? null : String(error.httpStatus),JSON.stringify([{code,message}]),caseId,key);
        attempts.complete(attemptToken,'unknown',{code,message});
        return respond(res,find.get(caseId,key));
      }
      const details = Array.isArray(result?.error_details) ? result.error_details : [];
      const duplicate = /已经存在|订单号.{0,8}重复|duplicate|already exists/i.test(JSON.stringify([result?.message,details]));
      const status = success(result?.code) && !details.length ? 'created' : result?.code != null && !duplicate && definiteRejection(result) ? 'rejected' : 'unknown';
      update.run(status,result?.request_id == null ? null : String(result.request_id),
        result?.code == null ? null : String(result.code),JSON.stringify(details.length ? details : result?.message && status === 'rejected' ? [result.message] : []),caseId,key);
      attempts.complete(attemptToken,status==='created'?'succeeded':status,result);
      if(status==='created'||status==='rejected')fulfillmentLock.release(input.order_id,'reship',caseId,key);
      return respond(res,find.get(caseId,key),true);
    } catch (error) {
      next(error);
    }
  });

  router.get('/:requestKey',(req,res) => {
    const row = find.get(req.params.id,req.params.requestKey);
    if (!row) return res.status(404).json({error:'reshipment_not_found'});
    return respond(res,row);
  });

  if (simulated) return router;

  router.get('/:requestKey/logistics',async(req,res)=>{
    const row = find.get(req.params.id,req.params.requestKey);
    if (!row) return res.status(404).json({error:'reshipment_not_found'});
    if (row.status !== 'created') return res.status(409).json({error:'reshipment_not_created'});
    let order = null;
    try { order = await readReshipmentLogistics(lingxing.queryMcfLogistics,row); } catch {}
    const snapshot = saveMcfLogistics(db,{...row,order_id:row.reshipment_order_id},order);
    observeShipping?.(row,order);
    return res.json(snapshot);
  });

  router.get('/:requestKey/verify',async (req,res) => {
    const row = find.get(req.params.id,req.params.requestKey);
    if (!row) return res.status(404).json({error:'reshipment_not_found'});
    try {
      const result = await lingxing.queryMcfOrder(row.reshipment_order_id,row.shop_id);
      if (![0,'0',200,'200'].includes(result?.code) || !Array.isArray(result.data)) {
        return res.status(502).json({error:'lingxing_reshipment_lookup_failed'});
      }
      const verified = result.data.some(order=>order.seller_fulfillment_order_id === reshipmentOrderId(row) &&
        (order.sid == null || Number(order.sid) === row.shop_id));
      return res.json({reshipment_order_id:row.reshipment_order_id,order_id:row.reshipment_order_id,verified});
    } catch {
      return res.status(502).json({error:'lingxing_reshipment_lookup_failed'});
    }
  });

  const createdForOrder = ledger.prepare("SELECT * FROM reshipments WHERE conversation_id=? AND original_order_id=? AND status='created' LIMIT 2");
  router.get('/:requestKey/tracking', async (req,res) => {
    const pending = () => res.json({status:'unverified', tracking:[]});
    const originalOrder = clean(req.query.original_order_id);
    if (!originalOrder || originalOrder.length > 300 || !validKey(req.params.requestKey)) return pending();
    const rows = createdForOrder.all(req.params.id,originalOrder);
    if (rows.length !== 1 || rows[0].request_key !== req.params.requestKey) return pending();
    const row = rows[0];
    try {
      const logistics = await readReshipmentLogistics(lingxing.queryMcfLogistics,row);
      saveMcfLogistics(db,{...row,order_id:row.reshipment_order_id},logistics);
      observeShipping?.(row,logistics);
      if (!logistics) return pending();
      const tracking = new Set();
      for (const shipment of logistics.shipment_info || []) {
        if (shipment?.fulfillment_shipment_status !== 'SHIPPED' || !Array.isArray(shipment.packages)) continue;
        for (const parcel of shipment.packages) {
          const number = clean(parcel?.tracking_number);
          if (/^[A-Za-z0-9][A-Za-z0-9-]{4,59}$/.test(number)) tracking.add(number);
        }
      }
      if (!tracking.size) return pending();
      return res.json({status:'tracking_verified', tracking:[...tracking]});
    } catch {
      saveMcfLogistics(db,{...row,order_id:row.reshipment_order_id},null);
      observeShipping?.(row,null);
      return pending();
    }
  });

  router.post('/:requestKey/reconcile',async (req,res,next) => {
    const {id,requestKey} = req.params;
    const row = find.get(id,requestKey);
    if (!row) return res.status(404).json({error:'reshipment_not_found'});
    if (row.status === 'unknown' || row.status === 'submitting') {
      try {
        let result;
        try {
          result = await lingxing.queryMcfOrder(row.reshipment_order_id,row.shop_id);
        } catch {
          return res.status(502).json({error:'lingxing_reshipment_lookup_failed'});
        }
        if (![0,'0',200,'200'].includes(result.code) || !Array.isArray(result.data)) {
          return res.status(502).json({error:'lingxing_reshipment_lookup_failed'});
        }
        if (result.data.some(order => order.seller_fulfillment_order_id === reshipmentOrderId(row) &&
            (order.sid == null || Number(order.sid) === row.shop_id))) {
          update.run('created',result.request_id == null ? null : String(result.request_id),String(result.code),'[]',id,requestKey);
          fulfillmentLock.release(row.original_order_id,'reship',id,requestKey);
          attempts.evidence('reship',id,requestKey,'created','平台结果核对',row.reshipment_order_id);
        }
      } catch (error) {
        return next(error);
      }
    }
    return respond(res,find.get(id,requestKey));
  });
  return router;
}

module.exports = {schema,installReshipmentSchema,createReshipmentRouter,readReshipmentLogistics};

