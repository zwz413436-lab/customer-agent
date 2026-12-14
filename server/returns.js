const {reshipmentOrderColumn}=require('./reshipment-identifiers');
const {Router} = require('express');
const {associatedOrderIds} = require('./order-item-sync');

const schema = `
  CREATE TABLE IF NOT EXISTS return_requests (
    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    request_key TEXT NOT NULL,
    order_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('return','exchange')),
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN (
      'pending_confirmation','ready','submitting','unknown','rejected',
      'awaiting_receipt','received','completed','replacement_linked'
    )),
    confirmed_by TEXT,
    confirmed_at TEXT,
    work_order_id TEXT UNIQUE,
    upstream_request_id TEXT,
    reconciled_by TEXT,
    receipt_reference TEXT,
    received_by TEXT,
    received_at TEXT,
    reshipment_order_id TEXT UNIQUE REFERENCES reshipments(reshipment_order_id),
    linked_by TEXT,
    linked_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(conversation_id, request_key)
  );
`;
const clean = value => typeof value === 'string' ? value.trim() : '';
const validText = (value,max) => value.length > 0 && value.length <= max;

function createReturnRouter(db, {createWorkOrder, prepareWorkOrder, approvalGate} = {}) {
  const router = Router({mergeParams:true});
  const find = db.prepare('SELECT * FROM return_requests WHERE conversation_id=? AND request_key=?');
  const insert = db.prepare(`
    INSERT INTO return_requests(conversation_id,request_key,order_id,kind,quantity,reason,status)
    VALUES(?,?,?,?,?,?,'pending_confirmation') ON CONFLICT(conversation_id,request_key) DO NOTHING
  `);
  const confirm = db.prepare(`
    UPDATE return_requests SET status='ready',confirmed_by=?,confirmed_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND status='pending_confirmation'
  `);
  const claim = db.prepare(`
    UPDATE return_requests SET status='submitting',updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND status='ready'
  `);
  const recordResult = db.prepare(`
    UPDATE return_requests SET status=?,upstream_request_id=?,updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND status='submitting'
  `);
  const setWorkOrder = db.prepare(`
    UPDATE return_requests SET status='awaiting_receipt',work_order_id=?,upstream_request_id=COALESCE(?,upstream_request_id),
      reconciled_by=?,updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND status IN ('submitting','unknown')
      AND NOT EXISTS(SELECT 1 FROM return_requests WHERE work_order_id=?)
  `);
  const receive = db.prepare(`
    UPDATE return_requests SET status=CASE kind WHEN 'return' THEN 'completed' ELSE 'received' END,
      receipt_reference=?, received_by=?, received_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND status='awaiting_receipt'
  `);
  const link = db.prepare(`
    UPDATE return_requests SET status='replacement_linked',reshipment_order_id=?,linked_by=?,
      linked_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND kind='exchange' AND status='received'
      AND EXISTS (SELECT 1 FROM reshipments WHERE ${reshipmentOrderColumn(db)}=? AND status='created'
        AND conversation_id=return_requests.conversation_id AND original_order_id=return_requests.order_id)
      AND NOT EXISTS (SELECT 1 FROM return_requests WHERE reshipment_order_id=?)
  `);
  const reply = (res,row,code=200) => res.status(code).json(row);
  const conflict = (res,error='invalid_return_transition') => res.status(409).json({error});

  router.use((_req,res,next) => { res.set('Cache-Control','no-store'); next(); });
  router.post('/',(req,res) => {
    const {request_key:key,kind,quantity} = req.body || {};
    const orderId = clean(req.body?.order_id);
    const reason = clean(req.body?.reason);
    if (typeof key !== 'string' || !/^[A-Za-z0-9_-]{1,100}$/.test(key) ||
      !['return','exchange'].includes(kind) || !Number.isSafeInteger(quantity) || quantity < 1 ||
      !validText(orderId,100) || !validText(reason,1000)) {
      return res.status(400).json({error:'invalid_return_request'});
    }
    const {id} = req.params;
    const existing = find.get(id,key);
    if (existing) {
      const same = existing.order_id === orderId && existing.kind === kind &&
        existing.quantity === quantity && existing.reason === reason;
      return same ? reply(res,existing) : conflict(res,'idempotency_conflict');
    }
    if (!db.prepare('SELECT 1 FROM conversations WHERE conversation_id=?').get(id)) {
      return res.status(404).json({error:'no_conversation'});
    }
    if (!associatedOrderIds(db,id).includes(orderId)) return res.status(400).json({error:'order_not_associated'});
    insert.run(id,key,orderId,kind,quantity,reason);
    return reply(res,find.get(id,key),201);
  });

  router.param('requestKey',(req,res,next,key) => {
    req.returnRequest = find.get(req.params.id,key);
    if (!req.returnRequest) return res.status(404).json({error:'return_not_found'});
    next();
  });
  router.get('/:requestKey',(req,res) => reply(res,req.returnRequest));

  router.post('/:requestKey/confirm',(req,res) => {
    const operator = clean(req.body?.operator);
    if (!validText(operator,100)) return res.status(400).json({error:'return_operator_required'});
    const {id,requestKey} = req.params;
    const checked = approvalGate?.('return',req.returnRequest);
    if (checked?.error) return conflict(res,checked.error);
    if (!confirm.run(operator,id,requestKey).changes) return conflict(res);
    return reply(res,find.get(id,requestKey));
  });

  router.post('/:requestKey/submit',async (req,res,next) => {
    const {id,requestKey} = req.params;
    if (req.returnRequest.status === 'pending_confirmation') return conflict(res);
    if (req.returnRequest.status !== 'ready') return reply(res,req.returnRequest);
    const checked = approvalGate?.('return',req.returnRequest);
    if (checked?.error) return conflict(res,checked.error);
    if (!createWorkOrder) return res.status(503).json({error:'return_execution_unavailable'});
    let preparedPayload;
    if (prepareWorkOrder) {
      let preparation;
      try {
        preparation = await prepareWorkOrder(req.returnRequest,checked?.approval,req.body);
      } catch {
        return res.status(502).json({error:'lingxing_return_preparation_failed'});
      }
      if (preparation.error) return conflict(res,preparation.error);
      preparedPayload = preparation.payload;
      const refreshed = approvalGate?.('return',req.returnRequest);
      if (refreshed?.error || JSON.stringify(refreshed?.approval) !== JSON.stringify(checked?.approval)) {
        return conflict(res,refreshed?.error || 'return_approval_evidence_changed');
      }
    }
    if (!claim.run(id,requestKey).changes) return reply(res,find.get(id,requestKey));
    try {
      let result;
      try {
        result = await createWorkOrder({...req.returnRequest,work_order_type:2,approval:checked?.approval,preparedPayload});
      } catch {
        result = null;
      }
      const workOrderId = clean(result?.work_order_id);
      const upstreamId = clean(result?.request_id) || null;
      if (result?.status === 'accepted' && validText(workOrderId,150) &&
        setWorkOrder.run(workOrderId,upstreamId,null,id,requestKey,workOrderId).changes) {
        return reply(res,find.get(id,requestKey));
      }
      const status = result?.status === 'rejected' ? 'rejected' : 'unknown';
      recordResult.run(status,upstreamId,id,requestKey);
      return reply(res,find.get(id,requestKey),status === 'rejected' ? 422 : 202);
    } catch (error) {
      next(error);
    }
  });

  router.post('/:requestKey/reconcile',(req,res) => {
    const workOrderId = clean(req.body?.work_order_id);
    const operator = clean(req.body?.operator);
    if (!validText(workOrderId,150) || !validText(operator,100)) {
      return res.status(400).json({error:'return_work_order_evidence_required'});
    }
    const {id,requestKey} = req.params;
    if (!setWorkOrder.run(workOrderId,null,operator,id,requestKey,workOrderId).changes) return conflict(res);
    return reply(res,find.get(id,requestKey));
  });

  router.post('/:requestKey/receive',(req,res) => {
    const reference = clean(req.body?.reference);
    const operator = clean(req.body?.operator);
    if (!validText(reference,300) || !validText(operator,100)) {
      return res.status(400).json({error:'return_receipt_evidence_required'});
    }
    const {id,requestKey} = req.params;
    if (!receive.run(reference,operator,id,requestKey).changes) return conflict(res);
    return reply(res,find.get(id,requestKey));
  });

  router.post('/:requestKey/link-reshipment',(req,res) => {
    const orderId = clean(req.body?.reshipment_order_id ?? req.body?.order_id);
    const operator = clean(req.body?.operator);
    if (!validText(orderId,100) || !validText(operator,100)) {
      return res.status(400).json({error:'reshipment_link_details_required'});
    }
    const {id,requestKey} = req.params;
    if (req.returnRequest.status === 'replacement_linked' && req.returnRequest.reshipment_order_id === orderId) {
      return reply(res,req.returnRequest);
    }
    if (!link.run(orderId,operator,id,requestKey,orderId,orderId).changes) {
      return conflict(res,'reshipment_not_linkable');
    }
    return reply(res,find.get(id,requestKey));
  });
  return router;
}

module.exports = {schema,createReturnRouter};
