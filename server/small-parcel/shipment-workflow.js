const { createHash } = require('node:crypto');
const { createNasLabelWriter } = require('./fulfillment-io');
const { ShipmentInputError } = require('./index');
const { prepareOrderInput } = require('./order-preparation');

const handling = { processingRoute: '2线下发货', resolutionChannel: '线下发货' };

function initializeShipmentRecords(db) {
  db.exec(`
    CREATE TABLE IF NOT EXISTS small_parcel_shipments (
      reference TEXT PRIMARY KEY,
      request_hash TEXT NOT NULL,
      processing_route TEXT NOT NULL DEFAULT '2线下发货',
      selected_channel_code TEXT NOT NULL,
      status TEXT NOT NULL CHECK (status IN ('pending', 'submitted', 'manual_review', 'completed')),
      reason TEXT,
      carrier_order_id TEXT,
      tracking_number TEXT,
      last_mile_tracking_number TEXT,
      label_path TEXT,
      updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) STRICT;
  `);
  const columns = `
    reference, processing_route AS processingRoute, selected_channel_code AS selectedChannelCode,
    status, reason, carrier_order_id AS carrierOrderId, tracking_number AS trackingNumber,
    last_mile_tracking_number AS lastMileTrackingNumber, label_path AS labelPath, updated_at AS updatedAt
  `;
  const find = db.prepare(`SELECT ${columns} FROM small_parcel_shipments WHERE reference = ?`);
  const getHash = db.prepare('SELECT request_hash FROM small_parcel_shipments WHERE reference = ?');
  const list = db.prepare(`SELECT ${columns} FROM small_parcel_shipments ORDER BY updated_at DESC, reference`);
  const claim = db.prepare(`
    INSERT INTO small_parcel_shipments (reference, request_hash, selected_channel_code, status)
    VALUES (?, ?, ?, 'pending') ON CONFLICT(reference) DO NOTHING
  `);
  const submit = db.prepare(`
    UPDATE small_parcel_shipments SET status = 'submitted', reason = NULL, carrier_order_id = ?,
      tracking_number = COALESCE(tracking_number, ?),
      last_mile_tracking_number = COALESCE(last_mile_tracking_number, ?), updated_at = CURRENT_TIMESTAMP
    WHERE reference = ? AND status <> 'completed' AND (carrier_order_id IS NULL OR carrier_order_id = ?)
  `);
  const manual = db.prepare(`
    UPDATE small_parcel_shipments SET status = 'manual_review', reason = ?, updated_at = CURRENT_TIMESTAMP
    WHERE reference = ? AND status <> 'completed'
  `);
  const savePath = db.prepare(`
    UPDATE small_parcel_shipments SET status = 'submitted', reason = NULL, label_path = ?, updated_at = CURRENT_TIMESTAMP
    WHERE reference = ? AND label_path IS NULL AND status <> 'completed'
  `);
  const complete = db.prepare(`
    UPDATE small_parcel_shipments SET status = 'completed', reason = NULL, updated_at = CURRENT_TIMESTAMP
    WHERE reference = ? AND label_path IS NOT NULL AND tracking_number IS NOT NULL AND status <> 'completed'
  `);
  const expose = (row) => row && { ...row, resolutionChannel: handling.resolutionChannel };

  function checkMatch(reference, hash, allowRejected=false) {
    const entry = getHash.get(reference);
    if (entry && entry.request_hash !== hash && !allowRejected) {
      throw new ShipmentInputError('此补发编号已关联另一组下单信息');
    }
  }
  return {
    checkMatch,
    claim(reference, hash, channel) {
      claim.run(reference, hash, channel);
      checkMatch(reference, hash);
    },
    reviseRejected(reference,hash,channel){
      const changed=db.prepare("UPDATE small_parcel_shipments SET request_hash=?,selected_channel_code=?,status='pending',reason=NULL,updated_at=CURRENT_TIMESTAMP WHERE reference=? AND status='manual_review' AND reason='carrier_rejected' AND carrier_order_id IS NULL").run(hash,channel,reference).changes;
      if(Number(changed)!==1)throw new ShipmentInputError('原发货记录已变化，请先核对发货结果');
    },
    find: (reference) => expose(find.get(reference)),
    list: () => list.all().map(expose),
    submitted(reference, receipt) {
      const { carrierOrderId, trackingNumber, lastMileTrackingNumber } = receipt;
      submit.run(carrierOrderId, trackingNumber ?? null, lastMileTrackingNumber ?? null, reference, carrierOrderId);
      const record = expose(find.get(reference));
      if (record?.carrierOrderId !== carrierOrderId) throw new Error('补发编号对应的递四方委托单号不一致');
      return record;
    },
    manual(reference, reason) {
      manual.run(reason, reference);
      return expose(find.get(reference));
    },
    saveLabelPath(reference, labelPath) {
      savePath.run(labelPath, reference);
      return expose(find.get(reference));
    },
    complete(reference) {
      complete.run(reference);
      return expose(find.get(reference));
    },
  };
}

function createShipmentWorkflow({
  db, service, carrier, labelDirectory = './data/shipment-labels',
  saveLabel = createNasLabelWriter({ directory: labelDirectory }),
  readOrderDate = () => undefined, onCarrierReceipt,
}) {
  const records = initializeShipmentRecords(db);
  const expose=record=>record&&({...record,recovery:record.carrierOrderId?{can_retry:false,retry_token:null}:service.recovery?.(record.reference)||{can_retry:false,retry_token:null}});

  async function lookup(reference) {
    try { return await carrier.lookupOrder(reference); } catch { return null; }
  }

  async function fulfill(input) {
    const { recipient, request } = prepareOrderInput(input);
    const reference = typeof request.reference === 'string' ? request.reference.trim() : '';
    const channel = typeof input.selectedChannelCode === 'string' ? input.selectedChannelCode.trim() : '';
    if (!reference || reference.length > 30) throw new ShipmentInputError('补发编号应为 1–30 个字符');
    if (!channel) throw new ShipmentInputError('请选择比价中已确认的渠道');
    const { weightGrams, lengthCm, widthCm, heightCm } = request.parcel;
    const items = Array.isArray(request.items)
      ? request.items.map((item) => [
        typeof item?.productName === 'string' ? item.productName.trim() : null, item?.quantity,
      ]) : null;
    const hash = createHash('sha256').update(JSON.stringify([
      recipient, request.urgent, weightGrams, lengthCm, widthCm, heightCm, items, channel,
    ])).digest('hex');
    let record = records.find(reference);
    const recovery=expose(record)?.recovery;
    const retryToken=record?.reason==='carrier_rejected'&&recovery?.can_retry&&input.retryToken===recovery.retry_token?input.retryToken:null;
    records.checkMatch(reference, hash,Boolean(retryToken));
    if (record?.status === 'completed') return record;

    if(retryToken){
      let receipt;
      try{receipt=await carrier.lookupOrder(reference);}catch{throw new ShipmentInputError('暂时无法核对原小件订单，请先查询结果，未再次下单');}
      if(receipt?.carrierOrderId){record=records.submitted(reference,receipt);service.recordCarrierReceipt?.(reference,receipt.carrierOrderId);return expose(await finishShipment(record));}
    }

    if (!record?.carrierOrderId) {
      let receipt;
      let decision;
      let rejected = record?.reason === 'carrier_rejected';
      const nasUnavailable = new Error('label_directory_unavailable');
      try {
        decision = await service.processOrder(request, {
          selectedChannelCode: channel,
          confirmedQuote: input.confirmedQuote,
          retryToken,
          attemptPayload:{request,recipient},
          validateOrder: async (order) => {
            await carrier.validateOrder({ ...order, recipient });
            try { await saveLabel.checkDirectory?.(); } catch { throw nasUnavailable; }
            if(!retryToken)records.claim(reference, hash, channel);
          },
          submitOrder: async (order) => {
            try {
              if(retryToken)records.reviseRejected(reference,hash,channel);
              receipt = await carrier.submitOrder({ ...order, recipient });
              return receipt;
            } catch (error) {
              rejected = error?.stage === 'rejected';
              throw error;
            }
          },
        });
      } catch (error) {
        if (error !== nasUnavailable) throw error;
        return { reference, ...handling, status: 'manual_review', reason: nasUnavailable.message };
      }
      const saved = records.find(reference);
      if (decision.status === 'submitted') {
        if (!saved) {
          return { reference, ...handling, status: 'manual_review', reason: 'existing_order_unlinked' };
        }
        record = records.submitted(reference, receipt ?? decision);
      } else if (saved && ['submission_unconfirmed', 'order_in_progress'].includes(decision.reason)) {
        receipt = await lookup(reference);
        if (!receipt?.carrierOrderId) {
          if (decision.reason === 'submission_unconfirmed') {
            return expose(records.manual(reference, rejected && service.recovery?.(reference)?.can_retry ? 'carrier_rejected' : decision.reason));
          }
          return {...decision,...handling,recovery:service.recovery?.(reference)||{can_retry:false,retry_token:null}};
        }
        record = records.submitted(reference, receipt);
        service.recordCarrierReceipt?.(reference, record.carrierOrderId);
      } else {
        return {...decision,...handling,recovery:service.recovery?.(reference)||{can_retry:false,retry_token:null}};
      }
    }

    return expose(await finishShipment(record));
  }

  async function finishShipment(record) {
    onCarrierReceipt?.(record);
    if (record.status === 'completed') return record;
    const { reference } = record;
    if (!record.labelPath) {
      try {
        const pdf = await carrier.getLabel({ reference });
        const labelPath = await saveLabel({
          reference, carrierOrderId: record.carrierOrderId, pdf, date: readOrderDate(reference),
        });
        record = records.saveLabelPath(reference, labelPath);
      } catch {
        return records.manual(reference, 'label_pending');
      }
    }
    if (!record.trackingNumber) {
      const receipt = await lookup(reference);
      if (receipt?.carrierOrderId !== record.carrierOrderId || !receipt.trackingNumber) {
        return records.manual(reference, 'tracking_pending');
      }
      record = records.submitted(reference, receipt);
    }
    return records.complete(reference);
  }

  async function reconcile(reference) {
    let record = records.find(reference);
    if (!record) return null;
    if (!record.carrierOrderId) {
      const receipt = await carrier.lookupOrder(reference);
      if (!receipt?.carrierOrderId) return record;
      record = records.submitted(reference, receipt);
    }
    service.recordCarrierReceipt?.(reference, record.carrierOrderId);
    return expose(await finishShipment(record));
  }

  return { fulfill, reconcile, find:reference=>expose(records.find(reference)), list:()=>records.list().map(expose) };
}

module.exports = { createShipmentWorkflow, initializeShipmentRecords };
