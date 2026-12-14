const {Router} = require('express');
const {associatedOrderIds} = require('./order-item-sync');
const {schema:attemptSchema,createRefundAttemptAudit}=require('./refund-attempts');
const {readCaseNotes}=require('./after-sales-notes');
const {cents}=require('./lingxing-refunds');
const allocationStore=require('./refund-allocations');

const schema = `
  CREATE TABLE IF NOT EXISTS refund_requests (
    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    request_key TEXT NOT NULL,
    order_id TEXT NOT NULL,
    order_item_id TEXT NOT NULL,
    shop_id INTEGER NOT NULL,
    amount TEXT NOT NULL,
    currency TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending_confirmation','ready','submitting','processing','unknown','succeeded','failed')),
    confirmed_by TEXT,
    confirmed_at TEXT,
    upstream_request_id TEXT,
    result_reference TEXT,
    reconciled_by TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(conversation_id, request_key)
  );
  CREATE TABLE IF NOT EXISTS refund_receipts (
    conversation_id TEXT NOT NULL,
    request_key TEXT NOT NULL,
    reference TEXT NOT NULL,
    verified_by TEXT NOT NULL,
    PRIMARY KEY(conversation_id,request_key),
    FOREIGN KEY(conversation_id,request_key) REFERENCES refund_requests(conversation_id,request_key) ON DELETE CASCADE
  );
  ${attemptSchema}
  ${allocationStore.schema}
`;
const clean = value => typeof value === 'string' ? value.trim() : '';

function createRefundRouter(db, {queryOrder, submitRefund, prepareRefund, lookupRefundStatus, approvalGate, readDraftPolicy, generateReply, isSingleRefundItem, markRefundReceived, onReceiptLabelsChanged,recordDetails,readDetails}) {
  const router = Router({mergeParams:true});
  db.exec(allocationStore.schema);
  const allocations=row=>db.prepare('SELECT order_item_id,amount FROM refund_allocations WHERE conversation_id=? AND request_key=? ORDER BY order_item_id').all(row.conversation_id,row.request_key);
  const saveAllocations=(row,entries)=>{
    db.prepare('DELETE FROM refund_allocations WHERE conversation_id=? AND request_key=?').run(row.conversation_id,row.request_key);
    const insert=db.prepare('INSERT INTO refund_allocations VALUES(?,?,?,?)');
    for(const entry of entries)insert.run(row.conversation_id,row.request_key,entry.order_item_id,entry.amount);
  };
  const audit=createRefundAttemptAudit(db);
  const lookup = db.prepare('SELECT * FROM refund_requests WHERE conversation_id=? AND request_key=?');
  // Read-only compatibility for archived records created before this cleanup.
  const archived=db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='refund_replacements'").get()
    ? db.prepare('SELECT new_request_key FROM refund_replacements WHERE conversation_id=? AND old_request_key=?') : null;
  const archiveFor=row=>archived?.get(row.conversation_id,row.request_key);
  function currentRecord(row){
    const seen=new Set();
    while(row&&!seen.has(row.request_key)){
      seen.add(row.request_key);const next=archiveFor(row);if(!next)return row;
      row=lookup.get(row.conversation_id,next.new_request_key);
    }
    throw Error('refund_history_unavailable');
  }
  const archiveGuard=archived?`AND NOT EXISTS(SELECT 1 FROM refund_replacements x WHERE x.conversation_id=refund_requests.conversation_id AND x.old_request_key=refund_requests.request_key)`:'';
  const insert = db.prepare(`
    INSERT INTO refund_requests(conversation_id,request_key,order_id,order_item_id,shop_id,amount,currency,reason,status)
    VALUES(?,?,?,?,?,?,?,?,'pending_confirmation') ON CONFLICT(conversation_id,request_key) DO NOTHING
  `);
  const confirm = db.prepare(`
    UPDATE refund_requests SET status='ready', confirmed_by=?, confirmed_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND status='pending_confirmation'
  `);
  const claim = db.prepare(`
    UPDATE refund_requests SET status='submitting', updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND status='ready' ${archiveGuard}
  `);
  const claimPlatformRefund = db.prepare(`
    UPDATE refund_requests SET status='submitting',updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND status='ready' ${archiveGuard}
      AND NOT EXISTS(
        SELECT 1 FROM refund_requests AS other WHERE other.shop_id=refund_requests.shop_id
          AND other.order_id=refund_requests.order_id AND other.status IN ('submitting','processing','unknown')
      )
  `);
  const recordSubmission = db.prepare(`
    UPDATE refund_requests SET status=?, upstream_request_id=?, updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND status='submitting'
  `);
  const reconcile = db.prepare(`
    UPDATE refund_requests SET status=?, result_reference=?, reconciled_by=?, updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND status IN ('submitting','processing','unknown')
  `);
  const recordManualResult = db.prepare(`
    UPDATE refund_requests SET status=?,result_reference=?,reconciled_by=?,updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND status='ready'
      AND NOT EXISTS(
        SELECT 1 FROM refund_requests AS other WHERE other.shop_id=refund_requests.shop_id
          AND other.result_reference=? AND other.status='succeeded'
      )
  `);
  const lastAttempt=db.prepare(`SELECT result FROM refund_submission_attempts
    WHERE conversation_id=? AND request_key=? ORDER BY rowid DESC LIMIT 1`);
  const response = (res,row,code=200) => {
    const result=JSON.parse(lastAttempt.get(row.conversation_id,row.request_key)?.result || 'null');
    const details=readDetails?.(row);
    return res.status(code).json({...row,allocations:allocations(row),issue_type:details?.issue_type||null,issue_detail:details?.issue_detail||null,
      resolution:details?.resolution||null,execution_available:Boolean(submitRefund),
      submission:result ? {status:result.status,code:result.upstream_code ?? null,message:result.upstream_message || '',error_details:result.error_details || []} : null});
  };
  const conflict = res => res.status(409).json({error:'invalid_refund_transition'});
  const succeededAmounts=db.prepare(`SELECT * FROM refund_requests WHERE shop_id=? AND order_id=? AND status='succeeded' ${archiveGuard}`);
  const knownRefunded=row=>{
    const totals={};
    for(const saved of succeededAmounts.all(row.shop_id,row.order_id)){
      const entries=allocations(saved);
      for(const entry of entries.length?entries:[{order_item_id:saved.order_item_id,amount:saved.amount}])totals[entry.order_item_id]=(totals[entry.order_item_id]||0)+cents(entry.amount);
    }
    return Object.fromEntries(Object.entries(totals).sort(([a],[b])=>a.localeCompare(b)).map(([id,amount])=>[id,(amount/100).toFixed(2)]));
  };

  router.use((_req,res,next) => { res.set('Cache-Control','no-store'); next(); });
  router.use((req,res,next)=>{
    const {notes,error}=readCaseNotes(req.body || {});
    if (error) return res.status(400).json({error});
    req.caseNotes=notes;
    next();
  });
  const saveCaseNotes=(row,notes)=>{
    if (Object.keys(notes).length) recordDetails?.({conversation_id:row.conversation_id,request_key:row.request_key,...notes});
  };
  const saveLegacyIssueType=(row,{issue_type})=>{if (issue_type) saveCaseNotes(row,{issue_type});};
  router.post('/', async (req,res,next) => {
    const body = req.body || {};
    const requestKey = body.request_key;
    const orderId = clean(body.order_id);
    const orderItemId = clean(body.order_item_id);
    const amount = clean(body.amount);
    const currency = clean(body.currency).toUpperCase();
    const reason = clean(body.reason) || 'GeneralAdjustment';
    if (typeof requestKey !== 'string' || !/^[A-Za-z0-9_-]{1,100}$/.test(requestKey) ||
        !orderId || orderId.length > 100 || !orderItemId || orderItemId.length > 100 ||
        !/^(?:0|[1-9]\d{0,8})(?:\.\d{1,3})?$/.test(amount) || !/[1-9]/.test(amount) ||
        !/^[A-Z]{3}$/.test(currency) || !reason || reason.length > 1000) {
      return res.status(400).json({error:'invalid_refund'});
    }
    const {id} = req.params;
    const repeat = row => {
      if(archiveFor(row))return res.status(409).json({error:'refund_request_archived'});
      if(row.order_id !== orderId || row.order_item_id !== orderItemId ||
          row.amount !== amount || row.currency !== currency || row.reason !== reason) {
        return res.status(409).json({error:'idempotency_conflict'});
      }
      if(body.allocations!==undefined){
        const saved=allocations(row),normalized=allocationStore.normalizeAllocations(body.allocations,amount,saved,row.order_item_id);
        if(!normalized||JSON.stringify(normalized)!==JSON.stringify(saved))return res.status(409).json({error:'idempotency_conflict'});
      }
      if (['pending_confirmation','ready'].includes(row.status)) saveCaseNotes(row,req.caseNotes);
      else saveLegacyIssueType(row,req.caseNotes);
      return response(res,row);
    };
    try {
      const existing = lookup.get(id,requestKey);
      if (existing) return repeat(existing);
      if (!db.prepare('SELECT 1 FROM conversations WHERE conversation_id=?').get(id)) {
        return res.status(404).json({error:'no_conversation'});
      }
      if (!associatedOrderIds(db,id).includes(orderId)) return res.status(400).json({error:'order_not_associated'});
      let result;
      try {
        result = await queryOrder(orderId);
      } catch {
        return res.status(502).json({error:'lingxing_order_lookup_failed'});
      }
      if (![0,'0',200,'200'].includes(result?.code) || !Array.isArray(result.data)) {
        return res.status(502).json({error:'lingxing_order_lookup_failed'});
      }
      const matches = result.data.filter(order => order.amazon_order_id === orderId &&
        order.item_list?.some(item => String(item.order_item_id) === orderItemId));
      if (matches.length !== 1 || !Number.isSafeInteger(Number(matches[0].sid)) || Number(matches[0].sid) < 1) {
        return res.status(400).json({error:'amazon_order_item_not_resolved'});
      }
      if (matches[0].currency !== currency) return res.status(400).json({error:'refund_currency_mismatch'});
      const distribution=body.allocations===undefined?null:allocationStore.normalizeAllocations(body.allocations,amount,matches[0].item_list,orderItemId);
      if(body.allocations!==undefined&&!distribution)return res.status(400).json({error:'invalid_refund_allocation'});
      const saved=db.transaction(()=>{
        const result=insert.run(id,requestKey,orderId,orderItemId,Number(matches[0].sid),amount,currency,reason);
        const row=lookup.get(id,requestKey);
        if(result.changes){saveCaseNotes(row,req.caseNotes);if(distribution)saveAllocations(row,distribution);}
        return {row,created:Boolean(result.changes)};
      })();
      return saved.created ? response(res,saved.row,201) : repeat(saved.row);
    } catch (error) {
      next(error);
    }
  });

  router.get('/',(req,res)=>{
    const orderId=clean(req.query.order_id),itemId=clean(req.query.order_item_id);
    if(!orderId||!itemId||orderId.length>100||itemId.length>100)return res.status(400).json({error:'invalid_refund'});
    const rows=db.prepare(`SELECT * FROM refund_requests WHERE conversation_id=? AND order_id=? AND order_item_id=? ${archiveGuard} ORDER BY rowid DESC`).all(req.params.id,orderId,itemId);
    return res.json({records:rows.map(row=>({...row,allocations:allocations(row),execution_available:Boolean(submitRefund)}))});
  });

  router.param('requestKey',(req,res,next,key) => {
    req.refund = lookup.get(req.params.id,key);
    if (!req.refund) return res.status(404).json({error:'refund_not_found'});
    if(archiveFor(req.refund)&&!(req.method==='GET'&&req.route.path==='/:requestKey'))return res.status(409).json({error:'refund_request_archived'});
    next();
  });

  const receipt = db.prepare('SELECT reference FROM refund_receipts WHERE conversation_id=? AND request_key=?');
  const verifiedReceipt = row => row.status === 'succeeded' && Boolean(
    clean(row.result_reference) && receipt.get(row.conversation_id,row.request_key)
  );
  router.get('/:requestKey',async(req,res,next) => {
    try{
      let row=currentRecord(req.refund);
      if(lookupRefundStatus&&['processing','unknown','submitting'].includes(row.status)){
        let result;
        try{result=await lookupRefundStatus({order_number:row.order_id,extra:{service_sync:{conversation_id:row.conversation_id,request_key:row.request_key}}});}catch{}
        if(result?.scope==='request'&&result.status==='退款成功'&&clean(result.reference)&&
            cents(result.amount)===cents(row.amount)&&result.currency===row.currency){
          db.prepare(`UPDATE refund_requests SET status='succeeded',result_reference=?,reconciled_by='platform_lookup',updated_at=CURRENT_TIMESTAMP
            WHERE conversation_id=? AND request_key=? AND status IN ('processing','unknown','submitting') AND NOT EXISTS(
              SELECT 1 FROM refund_requests other WHERE other.shop_id=refund_requests.shop_id AND other.result_reference=? AND other.status='succeeded'
            )`).run(result.reference,row.conversation_id,row.request_key,result.reference);
          row=lookup.get(row.conversation_id,row.request_key);
        }
      }
      return response(res,{...row,receipt_confirmed:verifiedReceipt(row)});
    }catch(error){next(error);}
  });
  const confirmReceipt = db.prepare(`
    INSERT INTO refund_receipts(conversation_id,request_key,reference,verified_by)
    VALUES(?,?,?,?) ON CONFLICT(conversation_id,request_key) DO NOTHING
  `);
  const recordReceipt = db.transaction((id,requestKey,reference,operator) => {
    const inserted = confirmReceipt.run(id,requestKey,reference,operator).changes;
    if (receipt.get(id,requestKey)?.reference !== reference) return null;
    return Boolean(inserted && markRefundReceived?.(id));
  });
  router.post('/:requestKey/receipt',(req,res) => {
    const reference = clean(req.body?.reference);
    const operator = clean(req.body?.operator);
    if (!reference || reference.length > 300 || !operator || operator.length > 100) {
      return res.status(400).json({error:'refund_receipt_evidence_required'});
    }
    const {id,requestKey} = req.params;
    if (req.refund.status !== 'succeeded' || !clean(req.refund.result_reference)) return conflict(res);
    const changed = recordReceipt(id,requestKey,reference,operator);
    if (changed === null) return conflict(res);
    if (changed) onReceiptLabelsChanged?.(id);
    return res.json({receipt_confirmed:true});
  });

  router.get('/:requestKey/reply-draft',async (req,res,next) => {
    const {id,requestKey} = req.params;
    const refund = req.refund;
    try {
      const policy = readDraftPolicy?.(id,refund);
      if (!policy) return res.status(409).json({error:'refund_reply_policy_required'});
      if (!generateReply) return res.status(503).json({error:'refund_reply_agent_unavailable'});
      const receiptConfirmed = verifiedReceipt(refund);
      let draft;
      try {
        draft = await generateReply({
          status:refund.status, receipt_confirmed:receiptConfirmed,
          amount:refund.amount, currency:refund.currency, policy,
        });
        if (!clean(draft?.subject) || !clean(draft?.body)) throw new Error('invalid_refund_reply');
      } catch {
        return res.status(502).json({error:'refund_reply_agent_unavailable'});
      }
      const latest = lookup.get(id,requestKey);
      const latestPolicy = latest && readDraftPolicy(id,latest);
      const latestReceipt = latest && verifiedReceipt(latest);
      if (!latest || latest.status !== refund.status || latestReceipt !== receiptConfirmed ||
          JSON.stringify(latestPolicy) !== JSON.stringify(policy)) {
        return res.status(409).json({error:'refund_reply_context_changed'});
      }
      return res.json({subject:draft.subject,body:draft.body,status:refund.status,receipt_confirmed:receiptConfirmed});
    } catch (error) {
      next(error);
    }
  });

  router.post('/:requestKey/confirm',async(req,res,next) => {
    const operator = clean(req.body?.operator);
    if (!operator || operator.length > 100) return res.status(400).json({error:'refund_operator_required'});
    const {id,requestKey} = req.params;
    const amount=req.body?.amount;
    if(amount!==undefined&&(typeof amount!=='string'||!/^\d{1,9}(?:\.\d{1,2})?$/.test(amount)||!(Number(amount)>0)))return res.status(400).json({error:'invalid_refund'});
    let distribution=allocations(req.refund);
    if(req.body?.allocations!==undefined||distribution.length){
      let result;try{result=await queryOrder(req.refund.order_id);}catch{return res.status(502).json({error:'lingxing_order_lookup_failed'});}
      const orders=[0,'0',200,'200'].includes(result?.code)?result.data?.filter(o=>o.amazon_order_id===req.refund.order_id&&Number(o.sid)===req.refund.shop_id):[];
      if(orders?.length!==1)return res.status(502).json({error:'lingxing_order_lookup_failed'});
      distribution=allocationStore.normalizeAllocations(req.body.allocations??distribution,amount??req.refund.amount,orders[0].item_list,req.refund.order_item_id);
      if(!distribution)return res.status(400).json({error:'invalid_refund_allocation'});
    }
    try{
    const changed=db.transaction(()=>{
      if(amount!==undefined)db.prepare("UPDATE refund_requests SET amount=? WHERE conversation_id=? AND request_key=? AND status='pending_confirmation'").run(amount,id,requestKey);
      const changed=confirm.run(operator,id,requestKey).changes;
      if(changed){saveCaseNotes(req.refund,req.caseNotes);if(distribution.length)saveAllocations(req.refund,distribution);}
      return changed;
    })();
    if (!changed) return conflict(res);
    return response(res,lookup.get(id,requestKey));
    }catch(error){next(error);}
  });

  router.post('/:requestKey/simulate-submit',(req,res) => {
    const refund = req.refund;
    if (refund.status !== 'ready') return conflict(res);
    const checked = approvalGate?.('refund',refund);
    if (checked?.error) return res.status(409).json({error:checked.error});
    if (!isSingleRefundItem?.(req.params.id,refund)) {
      return res.status(409).json({error:'refund_single_item_required'});
    }
    return res.status(202).json({
      request_key:refund.request_key,status:'processing',simulated:true,
    });
  });

  router.post('/:requestKey/submit',async (req,res,next) => {
    const {id,requestKey} = req.params;
    if (req.refund.status === 'pending_confirmation') return conflict(res);
    if (req.refund.status !== 'ready') {
      try { saveLegacyIssueType(req.refund,req.caseNotes); }
      catch(error) { return next(error); }
      return response(res,req.refund);
    }
    const checked = approvalGate?.('refund',req.refund);
    if (checked?.error) return res.status(409).json({error:checked.error});
    if (!submitRefund) return res.status(503).json({error:'refund_execution_unavailable'});
    let preparedPayload,knownRefundedAmount;
    if (prepareRefund) {
      let prepared;
      try {
        const known=knownRefunded(req.refund);knownRefundedAmount=JSON.stringify(known);
        prepared = await prepareRefund({...req.refund,allocations:allocations(req.refund),known_refunded_amounts:known,known_refunded_amount:known[req.refund.order_item_id]||'0.00'},checked?.approval);
      } catch {
        return res.status(502).json({error:'refund_preparation_failed'});
      }
      if (prepared.error) return res.status(409).json({error:prepared.error});
      const refreshed = approvalGate?.('refund',req.refund);
      if (refreshed?.error || JSON.stringify(refreshed?.approval)!==JSON.stringify(checked?.approval)) {
        return res.status(409).json({error:refreshed?.error || 'refund_approval_changed'});
      }
      preparedPayload = prepared.payload;
    }
    const attemptKey=require('node:crypto').randomUUID();
    const claimed=db.transaction(()=>{
      if(prepareRefund&&knownRefundedAmount!==JSON.stringify(knownRefunded(req.refund)))return 0;
      const changed=(prepareRefund ? claimPlatformRefund : claim).run(id,requestKey).changes;
      if(changed) {
        saveCaseNotes(req.refund,req.caseNotes);
        audit.begin(req.refund,attemptKey,req.refund.confirmed_by);
      }
      return changed;
    })();
    if (!claimed) {
      const row = lookup.get(id,requestKey);
      if (row.status==='ready') return res.status(409).json({error:'refund_already_in_progress'});
      return response(res,row);
    }
    try {
      let result;
      try {
        result = await submitRefund({...req.refund,approval:checked?.approval,preparedPayload});
      } catch (error) {
        result = {status:'unknown',error:error.code || error.name || 'submission_error'};
      }
      const status = result?.status === 'accepted' ? 'processing' : result?.status === 'rejected' ? 'failed' : 'unknown';
      db.transaction(()=>{
        recordSubmission.run(status,result?.request_id ?? null,id,requestKey);
        audit.complete(req.refund,attemptKey,result);
      })();
      return response(res,lookup.get(id,requestKey),status === 'failed' ? 422 : 202);
    } catch (error) {
      next(error);
    }
  });

  router.post('/:requestKey/reconcile',(req,res) => {
    const {result} = req.body || {};
    const operator = clean(req.body?.operator);
    const reference = clean(req.body?.reference);
    if (!['succeeded','failed'].includes(result) || !operator || operator.length > 100 || !reference || reference.length > 300) {
      return res.status(400).json({error:'refund_result_evidence_required'});
    }
    const {id,requestKey} = req.params;
    if (req.refund.status === 'ready' && req.body?.source === 'manual_platform_refund') {
      const checked = approvalGate?.('refund',req.refund);
      if (checked?.error) return res.status(409).json({error:checked.error});
      if (!recordManualResult.run(result,reference,operator,id,requestKey,reference).changes) return conflict(res);
      return response(res,lookup.get(id,requestKey));
    }
    if (!reconcile.run(result,reference,operator,id,requestKey).changes) return conflict(res);
    return response(res,lookup.get(id,requestKey));
  });
  return router;
}

module.exports = {schema,createRefundRouter};
