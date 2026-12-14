const {reshipmentOrderColumn,reshipmentOrderId}=require('../server/reshipment-identifiers');
const {createHash} = require('node:crypto');
const {isDeepStrictEqual} = require('node:util');
const {linkedContext,orderApplications,smallParcelOrderApplications} = require('./service-record-context');
const {createDuplicateOrderWorkbook} = require('./duplicate-order-workbook');
const {logisticsExtra,followUpStatus} = require('./mcf-logistics');
const {observeRefundSuccess}=require('./follow-up');
const {readMcfLogistics} = require('../server/mcf-logistics');
const {issueCategory,issueTypes}=require('./issue-type');
const {normalized:normalizeAddress,complete:completeAddress}=require('../server/address-resolution');

const sources = ['return_approvals','return_requests','refund_requests','reshipments'];
const labels = {
  awaiting_address:'待客户提供地址',awaiting_details:'待补全商品信息',pending_approval:'待客服审批',approved:'已审批',
  pending_confirmation:'待客服确认',ready:'已确认待提交',submitting:'提交中',unknown:'提交结果待核对',
  rejected:'提交被拒绝',created:'领星已受理',processing:'退款处理中',failed:'退款失败',
  awaiting_receipt:'待收货',received:'已收货',completed:'退货已收货完成',replacement_linked:'已收货并关联补发单',
};
const parse = value => { try {return JSON.parse(value || '{}');} catch {return {};} };
const caseKey = (conversation,key) => JSON.stringify([conversation,key]);
const text = value => typeof value === 'string' ? value.trim() : '';
const fulfillmentLabels = new Map(Object.entries({
  D:'草稿', P:'已预报', V:'已交接／已交货', H:'库内作业中／已入库',
  C:'已出库', F:'已完成', R:'已退件', X:'已关闭',
}));

function smallParcelStatus(parcel) {
  if (parcel.labelPath) return '面单已保存';
  if (parcel.status==='manual_review') return '已下单，待人工核对';
  return parcel.trackingNumber ? '已下单，待保存面单' : '已下单，待获取运单号';
}

function recordId(key) {
  const hex=createHash('sha256').update('after-sales-ledger:'+key).digest('hex').slice(0,32);
  return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
}

function prepareRequeueOrderApplications(db) {
  return db.prepare(`UPDATE service_record_queue SET revision=revision+1
    WHERE (@exceptCaseKey IS NULL OR case_key<>@exceptCaseKey)
      AND (conversation_id,request_key) IN (${orderApplications})`);
}

// These triggers record only inserts occurring after installation. Updates to old
// rows never enroll them, so clearing the table is not undone by a status poll.
function installServiceLedger(db) {
  db.exec(`CREATE TABLE IF NOT EXISTS service_record_sources (
      source_table TEXT NOT NULL,conversation_id TEXT NOT NULL,request_key TEXT NOT NULL,
      PRIMARY KEY(source_table,conversation_id,request_key));
    CREATE TABLE IF NOT EXISTS service_record_queue (
      case_key TEXT PRIMARY KEY,conversation_id TEXT NOT NULL,request_key TEXT NOT NULL,
      revision INTEGER NOT NULL DEFAULT 1,synced_revision INTEGER NOT NULL DEFAULT 0,
      details TEXT NOT NULL DEFAULT '{}',created_at TEXT NOT NULL DEFAULT (datetime('now','+8 hours')),
      last_attempt TEXT,last_error TEXT);`);
  db.exec('CREATE TABLE IF NOT EXISTS service_record_migrations(name TEXT PRIMARY KEY)');
  db.exec('CREATE TABLE IF NOT EXISTS small_parcel_receipt_checks (case_key TEXT PRIMARY KEY, checked_at INTEGER NOT NULL)');
  if(db.prepare("INSERT OR IGNORE INTO service_record_migrations VALUES('stable_case_key_v1')").run().changes) {
    for(const trigger of db.prepare("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'service_record_%'").all())
      db.exec('DROP TRIGGER "'+trigger.name.replaceAll('"','""')+'"');
  }
  for (const table of sources) {
    db.exec(`CREATE TRIGGER IF NOT EXISTS service_record_${table}_insert AFTER INSERT ON ${table}
      BEGIN
        INSERT OR IGNORE INTO service_record_sources VALUES('${table}',NEW.conversation_id,NEW.request_key);
        INSERT INTO service_record_queue(case_key,conversation_id,request_key)
        VALUES(coalesce((SELECT case_key FROM service_record_queue WHERE conversation_id=NEW.conversation_id AND request_key=NEW.request_key),
          json_array(NEW.conversation_id,NEW.request_key)),NEW.conversation_id,NEW.request_key)
        ON CONFLICT(case_key) DO UPDATE SET revision=revision+1;
      END;
      CREATE TRIGGER IF NOT EXISTS service_record_${table}_update AFTER UPDATE ON ${table}
      WHEN EXISTS(SELECT 1 FROM service_record_sources WHERE source_table='${table}'
        AND conversation_id=NEW.conversation_id AND request_key=NEW.request_key)
      BEGIN UPDATE service_record_queue SET revision=revision+1
        WHERE conversation_id=NEW.conversation_id AND request_key=NEW.request_key; END;`);
  }
  db.exec(`CREATE TRIGGER IF NOT EXISTS service_record_receipt_insert AFTER INSERT ON refund_receipts
    BEGIN UPDATE service_record_queue SET revision=revision+1
      WHERE conversation_id=NEW.conversation_id AND request_key=NEW.request_key; END;`);
  if (db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reshipment_shipping_checks'").get()) {
    for (const action of ['INSERT','UPDATE']) db.exec(`
      CREATE TRIGGER IF NOT EXISTS service_record_shipping_${action.toLowerCase()} AFTER ${action} ON reshipment_shipping_checks
      BEGIN UPDATE service_record_queue SET revision=revision+1 WHERE case_key IN
        (SELECT q.case_key FROM service_record_queue q JOIN reshipments r USING(conversation_id,request_key) WHERE r.${reshipmentOrderColumn(db)}=NEW.${db.pragma('table_info(reshipment_shipping_checks)').some(c=>c.name==='reshipment_order_id')?'reshipment_order_id':'order_id'}); END;`);
  }
  if (db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mcf_logistics_snapshot'").get()) {
    for(const action of ['INSERT','UPDATE','DELETE']) {
      const row=action==='DELETE'?'OLD':'NEW';
      db.exec(`CREATE TRIGGER IF NOT EXISTS service_record_mcf_${action.toLowerCase()} AFTER ${action} ON mcf_logistics_snapshot
        BEGIN UPDATE service_record_queue SET revision=revision+1 WHERE case_key IN
          (SELECT q.case_key FROM service_record_queue q JOIN reshipments r USING(conversation_id,request_key) WHERE r.${reshipmentOrderColumn(db)}=${row}.order_id AND r.shop_id=${row}.shop_id
           UNION SELECT q.case_key FROM service_record_queue q JOIN return_requests r USING(conversation_id,request_key) WHERE r.reshipment_order_id=${row}.order_id); END;`);
    }
  }
  // Recompute enrolled rows when their underlying business facts change.
  // This does not enroll historical applications.
  for (const table of [...sources,'order_item','product','order_address_snapshot']) {
    if (!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(table)) continue;
    for (const action of ['INSERT','UPDATE','DELETE']) {
      db.exec(`CREATE TRIGGER IF NOT EXISTS service_record_context_${table}_${action.toLowerCase()}
        AFTER ${action} ON ${table} BEGIN UPDATE service_record_queue SET revision=revision+1; END;`);
    }
  }
  for(const action of ['insert','update','delete'])db.exec('DROP TRIGGER IF EXISTS service_record_context_address_selection_'+action);
  db.exec(`CREATE TABLE IF NOT EXISTS service_record_migrations(name TEXT PRIMARY KEY);`);
  db.transaction(()=>{
    const issueChanged=db.prepare("INSERT OR IGNORE INTO service_record_migrations VALUES('issue_type_categories_v2')").run().changes;
    if(issueChanged)db.exec('UPDATE service_record_queue SET revision=revision+1');
    const actualAddressChanged=db.prepare("INSERT OR IGNORE INTO service_record_migrations VALUES('actual_order_destination_v1')").run().changes;
    if(actualAddressChanged)db.exec('UPDATE service_record_queue SET revision=revision+1');
    const mcfChanged=db.prepare("INSERT OR IGNORE INTO service_record_migrations VALUES('mcf_package_fields_v1')").run().changes;
    if (mcfChanged) db.exec('UPDATE service_record_queue SET revision=revision+1');
    const changed=db.prepare("INSERT OR IGNORE INTO service_record_migrations VALUES('linked_fields_v1')").run().changes;
    if (changed) db.exec('UPDATE service_record_queue SET revision=revision+1');
    const mailChanged=db.prepare("INSERT OR IGNORE INTO service_record_migrations VALUES('unified_address_v2')").run().changes;
    if (mailChanged) db.exec('UPDATE service_record_queue SET revision=revision+1');
    const contactChanged=db.prepare("INSERT OR IGNORE INTO service_record_migrations VALUES('bulk_mail_contacts_v1')").run().changes;
    if (contactChanged) db.exec('UPDATE service_record_queue SET revision=revision+1');
    const punctuationChanged=db.prepare("INSERT OR IGNORE INTO service_record_migrations VALUES('unicode_mail_address_v1')").run().changes;
    if (punctuationChanged) db.exec('UPDATE service_record_queue SET revision=revision+1');
    const parcelShippingChanged=db.prepare("INSERT OR IGNORE INTO service_record_migrations VALUES('fourpx_outbound_order_status_v1')").run().changes;
    if (parcelShippingChanged) db.exec(`UPDATE service_record_queue
      SET details=json_set(details,'$.small_parcel.hasShipped',json('true')),revision=revision+1
      WHERE json_extract(details,'$.small_parcel.consignmentStatus')='C'
        AND json_extract(details,'$.small_parcel.carrierOrderId') IS NOT NULL`);
    const parcelDuplicatesChanged=db.prepare("INSERT OR IGNORE INTO service_record_migrations VALUES('small_parcel_duplicate_order_v1')").run().changes;
    if (parcelDuplicatesChanged) {
      const requeue=prepareRequeueOrderApplications(db);
      const orders=db.prepare(`SELECT DISTINCT order_id FROM (${smallParcelOrderApplications}) WHERE nullif(order_id,'') IS NOT NULL`).pluck().all();
      for (const order of orders) requeue.run({order,exceptCaseKey:null});
    }
    const manualResolutionChanged=db.prepare("INSERT OR IGNORE INTO service_record_migrations VALUES('manual_resolution_only_v1')").run().changes;
    if (manualResolutionChanged) db.exec('UPDATE service_record_queue SET revision=revision+1');
  })();
  if (db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='emails'").get()) {
    for (const action of ['INSERT','UPDATE','DELETE']) {
      const row=action==='DELETE' ? 'OLD' : 'NEW';
      db.exec(`CREATE TRIGGER IF NOT EXISTS service_record_mail_${action.toLowerCase()} AFTER ${action} ON emails
        BEGIN UPDATE service_record_queue SET revision=revision+1 WHERE conversation_id=${row}.conversation_id; END;`);
    }
  }
}

function readIssueType(db,conversationId,item) {
  if(!item?.id || !item.order_id || !item.sku)return null;
  const has=name=>Boolean(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(name));
  if(has('service_issue') && has('product_issue_reference')) {
    const rows=db.prepare(`SELECT DISTINCT r.issue_type FROM service_issue i
      JOIN product_issue_reference r ON r.record_id=i.record_id AND r.version=i.record_version
      WHERE i.conversation_id=? AND i.order_item_id=? AND i.is_current=1 AND r.active=1`)
      .all(conversationId,item.id);
    if(rows.length===1 && rows[0].issue_type?.trim())return issueCategory(rows[0].issue_type);
  }
  if(has('agent_intents')) {
    const rows=db.prepare('SELECT intent_detail FROM agent_intents WHERE conversation_id=? ORDER BY id DESC').all(conversationId);
    for(const row of rows) {
      const detail=parse(row.intent_detail),context=detail.service_order_context;
      const selected=context?.selected_item;
      if(context?.status==='found' && selected?.order_id===item.order_id && selected.sku===item.sku &&
          String(selected.item_id ?? selected.id)===String(item.id) && detail.problem_label_zh?.trim()) {
        return issueCategory(detail.problem_label_zh);
      }
    }
  }
  return null;
}

function projectRecord(db,queue,workbookOrders) {
  const rows={};
  for (const table of sources) rows[table]=db.prepare(`SELECT t.* FROM ${table} t JOIN service_record_sources s
    ON s.source_table=? AND s.conversation_id=t.conversation_id AND s.request_key=t.request_key
    WHERE t.conversation_id=? AND t.request_key=?`).get(table,queue.conversation_id,queue.request_key);
  const approval=rows.return_approvals;
  const plan=parse(approval?.payload);
  const returns=rows.return_requests, refund=rows.refund_requests, shipment=rows.reshipments;
  const detail=parse(queue.details);
  const smallParcel=detail.small_parcel?.carrierOrderId ? detail.small_parcel : null;
  const originalItem=smallParcel?.originalItem;
  const shipmentItems=smallParcel?.items || (Array.isArray(detail.items) ? detail.items : []);
  const replacementSummary=shipmentItems.length ? shipmentItems.map(item=>
    `${item.productName || item.replacement_sku || item.replacement_msku} × ${item.quantity}`).join('；') :
    detail.replacement_sku || detail.replacement_msku || null;
  const order=smallParcel?.originalOrderId || returns?.order_id || refund?.order_id || shipment?.original_order_id || plan.product?.order_id || null;
  const returnAddress=plan.kind==='return'&&approval?.status==='approved'&&plan.product?.order_id===order&&
    completeAddress(plan.address || {})&&['receiver','phone'].every(field=>text(plan.address?.[field])) ? plan.address : null;
  const submittedAddress=smallParcel ? smallParcel.address : shipment?.status==='created'&&shipment.original_order_id===order&&
    (!refund||refund.shop_id===shipment.shop_id) ? detail.address : null;
  const conversation=db.prepare('SELECT source FROM conversations WHERE conversation_id=?').get(queue.conversation_id);
  const context=linkedContext(db,{conversationId:queue.conversation_id,order,selection:originalItem||plan.product,originalItem,
    platformItemId:refund?.order_item_id,originalMsku:detail.original_msku,
    address:submittedAddress || returnAddress,
    addressSourceLabel:submittedAddress&&smallParcel ? text(smallParcel.addressRecovery?.source)||undefined :
      !submittedAddress&&returnAddress ? '退货审批已确认客户资料' : undefined,
    allowOriginalAddress:!smallParcel&&shipment?.status!=='created',caseDate:queue.created_at.slice(0,10),asOf:queue.created_at,workbookOrders});
  const item=originalItem || context.item || plan.product || (refund ? db.prepare(`SELECT product_name,sku FROM order_item
    WHERE conversation_id=? AND order_id=? AND platform_item_id=? AND active=1 LIMIT 1`)
    .get(queue.conversation_id,order,refund.order_item_id) : null) || (shipment && detail.original_msku ?
    db.prepare(`SELECT product_name,sku FROM order_item WHERE conversation_id=? AND order_id=?
      AND seller_sku=? AND active=1 LIMIT 1`).get(queue.conversation_id,order,detail.original_msku) : null);
  // An ambiguous original line cannot establish item/warranty facts, but its known purchase names remain useful.
  const originalNames=!item&&smallParcel&&order&&db.prepare('PRAGMA table_info(order_item)').all().some(column=>column.name==='product_name') ? [...new Set(db.prepare(`SELECT product_name FROM order_item
    WHERE conversation_id=? AND order_id=? AND active=1 ORDER BY rowid`).all(queue.conversation_id,order)
    .map(row=>text(row.product_name)).filter(Boolean))].join('；') : null;
  const receipt=refund && db.prepare('SELECT reference FROM refund_receipts WHERE conversation_id=? AND request_key=?')
    .get(queue.conversation_id,queue.request_key);
  let shipped=false;
  if (shipment && db.prepare("SELECT 1 FROM sqlite_master WHERE name='reshipment_shipping_checks'").get()) {
    shipped=db.prepare(`SELECT shipped FROM reshipment_shipping_checks WHERE ${db.pragma('table_info(reshipment_shipping_checks)').some(c=>c.name==='reshipment_order_id')?'reshipment_order_id':'order_id'}=?`).get(reshipmentOrderId(shipment))?.shipped===1;
  }
  const kind=returns?.kind || plan.kind || detail.kind || (shipment || smallParcel ? 'reship' : 'refund');
  const states=[];
  if (approval) states.push('审批：'+(labels[approval.status] || approval.status));
  if (returns) states.push('退换货：'+(labels[returns.status] || returns.status));
  if (shipment) states.push('补发：'+(shipped ? '已发货' : labels[shipment.status] || shipment.status));
  const parcelStatus=smallParcel ? smallParcelStatus(smallParcel) : null;
  if (smallParcel) states.push('4PX：'+parcelStatus);
  if (replacementSummary) states.push('补发商品：'+replacementSummary);
  if (returns?.reshipment_order_id) states.push('关联补发单：'+returns.reshipment_order_id);
  if (returns?.work_order_id) states.push('退货工单：'+returns.work_order_id);
  if (refund) states.push('退款：'+(receipt && refund.status==='succeeded' ? '已到账' :
    refund.status==='succeeded' ? '平台成功，待核实到账' : labels[refund.status] || refund.status)+
    ' · '+refund.currency+' '+refund.amount);
  else if (plan.refund?.amount) states.push('拟退款：'+plan.refund.currency+' '+plan.refund.amount);
  const quantity=returns?.quantity || plan.quantity || detail.quantity;
  const notes={...(plan.refund ? plan.case_notes : {}),...detail};
  const fields={
    ...context.fields,
    case_date:queue.created_at.slice(0,10),mail_source:conversation?.source || null,order_number:order,
    product_label:originalItem&&!text(originalItem.product_name) ? null : item ? [item.product_name,item.sku].filter(Boolean).join(' · ') : originalNames||null,
    issue_type:issueTypes.includes(notes.issue_type)?notes.issue_type:readIssueType(db,queue.conversation_id,context.item || plan.product),
    issue_detail:text(notes.issue_detail) || returns?.reason || refund?.reason || null,
    resolution_channel:smallParcel ? '线下发货' : shipment ? '多渠道发货' : refund ? '后台退款' : null,
    resolution:text(notes.resolution) || null,
    mcf_tracking:reshipmentOrderId(shipment) || returns?.reshipment_order_id || null,
    replacement_product:replacementSummary,
  };
  let snapshot=null;
  if(fields.mcf_tracking && db.prepare("SELECT 1 FROM sqlite_master WHERE name='mcf_logistics_snapshot'").get()) {
    const linked=reshipmentOrderId(shipment)===fields.mcf_tracking ? [shipment] :
      db.prepare(`SELECT DISTINCT shop_id FROM reshipments WHERE ${reshipmentOrderColumn(db)}=?`).all(fields.mcf_tracking);
    if(linked.length===1 && linked[0].shop_id!=null)snapshot=readMcfLogistics(db,fields.mcf_tracking,linked[0].shop_id);
  }
  const extraFields={...context.extraFields,...(fields.mcf_tracking?logisticsExtra(snapshot):{})};
  if(smallParcel?.address&&Array.isArray(smallParcel.addressRecovery?.missingFields)&&smallParcel.addressRecovery.missingFields.length){
    extraFields.address_status='资料不完整';
    extraFields.address_reason='原始面单未显示州/电话，仅恢复可核实字段';
  }
  if (smallParcel) Object.assign(extraFields,{
    fourpx_order_id:smallParcel.carrierOrderId,
    fourpx_tracking:smallParcel.trackingNumber,
    fourpx_last_mile_tracking:smallParcel.lastMileTrackingNumber,
    fourpx_channel_code:smallParcel.selectedChannelCode,
    fourpx_status:parcelStatus,
    fourpx_fulfillment_status:fulfillmentLabels.get(smallParcel.consignmentStatus) ?? null,
    fourpx_label_path:smallParcel.labelPath,
    ...(smallParcel.customerReference&&{fourpx_customer_reference:smallParcel.customerReference,
      fourpx_customer_reference_allocated_at:smallParcel.submittedAt}),
  });
  const parcelShipped=smallParcel?.hasShipped === true || smallParcel?.consignmentStatus === 'C';
  return {id:recordId(queue.case_key),key:queue.case_key,fields,extraFields,orderStatus:shipped || parcelShipped ? '已发货' : null,
    metadata:{conversation_id:queue.conversation_id,request_key:queue.request_key,kind,states,
      linked_evidence:context.evidence,
      return_status:returns?.status,refund_status:refund?.status,refund_receipt_confirmed:Boolean(receipt),
      approval_status:approval?.status,reshipment_status:shipment?.status,work_order_id:returns?.work_order_id,
      refund_amount:refund?.amount,refund_currency:refund?.currency,linked_reshipment:returns?.reshipment_order_id,
      quantity,items:shipmentItems,replacement_sku:detail.replacement_sku,replacement_msku:detail.replacement_msku,
      ...(smallParcel ? {small_parcel:smallParcel} : {}),
      sources:Object.keys(rows).filter(table=>rows[table])}};
}

function mergeManagedFields(current,previous,next,protectedFields=[]) {
  const protectedSet=new Set(protectedFields);
  const fields={};
  for (const [key,value] of Object.entries(next)) {
    if (Object.hasOwn(previous,key) && !isDeepStrictEqual(current[key],previous[key])) protectedSet.add(key);
    if (!Object.hasOwn(previous,key) && current[key]!=null && current[key]!=='') protectedSet.add(key);
    if (!protectedSet.has(key)) fields[key]=value;
    else fields[key]=current[key];
  }
  return {fields,protected:[...protectedSet]};
}

function createPostgresWriter(pool) {
  return async record => {
    const client=await pool.connect();
    try {
      await client.query('BEGIN');
      await client.query('SELECT pg_advisory_xact_lock(hashtextextended($1,0))',[record.key]);
      const {rows:[current]}=await client.query(`SELECT *,case_date::text AS case_date,purchase_date::text AS purchase_date FROM after_sales.records
        WHERE source_system='service_workbench' AND source_table='after_sales_case' AND source_record_id=$1 FOR UPDATE`,[record.key]);
      // A manually deleted row is a tombstone. Do not restore it during retries.
      if (current?.deleted_at) {await client.query('COMMIT');return;}
      const oldSync=current?.extra?.service_sync || {};
      const previous={...oldSync.previous};
      const previousExtra={...oldSync.previous_extra};
      const protectedFields=oldSync.protected||[];
      const protectedExtra=oldSync.protected_extra||[];
      const merged=current ? mergeManagedFields(current,previous,record.fields,protectedFields) :
        {fields:record.fields,protected:[]};
      const shipping=mergeManagedFields({order_status:current?.extra?.order_status ?? null},
        oldSync.previous_order_status || {order_status:null},{order_status:record.orderStatus},oldSync.protected_order_status || []);
      if (record.metadata.small_parcel && record.orderStatus==='已发货'
        && !['已签收','已退款'].includes(current?.extra?.order_status)) {
        shipping.fields.order_status='已发货';
      }
      const projectedExtra={...record.extraFields};
      if(current && merged.fields.mcf_tracking!==record.fields.mcf_tracking) {
        for(const key of Object.keys(projectedExtra))if(key.startsWith('mcf_'))delete projectedExtra[key];
      }

      if (merged.protected.some(key=>['buyer_address','buyer_city','buyer_state','buyer_postal_code'].includes(key) && current[key]!==record.fields[key])) {
        projectedExtra.address_status='待确认';
        projectedExtra.address_reason='地址字段已有人工修改，请核对';
        projectedExtra.address_source_message_id=null;
      }
      const linkedExtra=mergeManagedFields(current?.extra || {},previousExtra,projectedExtra,protectedExtra);
      const previousFields={...record.fields};
      if (!Object.hasOwn(previousFields,'duplicate_order')&&Object.hasOwn(previous,'duplicate_order')) {
        previousFields.duplicate_order=previous.duplicate_order;
      }
      let extra=JSON.parse(JSON.stringify({...(current?.extra || {}),
        ...linkedExtra.fields,
        order_status:shipping.fields.order_status,
        service_sync:{...record.metadata,previous:previousFields,protected:merged.protected,
          previous_extra:projectedExtra,protected_extra:linkedExtra.protected,
          previous_order_status:{order_status:record.orderStatus},protected_order_status:shipping.protected}}));
      if(record.metadata.refund_status==='succeeded'&&oldSync.refund_status!=='succeeded') {
        // A later local transition supersedes a previous pending lookup. Its
        // old query timestamp is not evidence of when success was observed.
        extra.refund_status='退款成功';
        extra.refund_success_observed_at=new Date().toISOString();
      }
      extra=observeRefundSuccess(extra,new Date(),{reconcileProgress:true});
      merged.fields.follow_up_plan=followUpStatus(extra,current?.follow_up_plan);
      const entries=Object.entries(merged.fields);
      if (!current) {
        const data={record_id:record.id,source_system:'service_workbench',source_table:'after_sales_case',
          source_record_id:record.key,source_raw:{},extra,...merged.fields};
        const pairs=Object.entries(data);
        await client.query('INSERT INTO after_sales.records ('+pairs.map(([key])=>key).join(',')+') VALUES ('+
          pairs.map((_,i)=>'$'+(i+1)).join(',')+')',pairs.map(([,value])=>value));
      } else if (!isDeepStrictEqual(current.extra,extra) || entries.some(([key,value])=>current[key]!==value)) {
        await client.query('UPDATE after_sales.records SET '+entries.map(([key],i)=>key+'=$'+(i+2)).join(',')+
          ',extra=$'+(entries.length+2)+',version=version+1,updated_at=now() WHERE record_id=$1',
          [current.record_id,...entries.map(([,value])=>value),extra]);
      }
      await client.query('COMMIT');
    } catch (error) {await client.query('ROLLBACK');throw error;}
    finally {client.release();}
  };
}

function createLedgerSync(db,{write,duplicateWorkbookPath}) {
  let running=null;
  const readWorkbookOrders=createDuplicateOrderWorkbook(duplicateWorkbookPath);
  const requeueWorkbookFlags=db.prepare('UPDATE service_record_queue SET revision=revision+1');
  let lastWorkbookOrders;
  const status=()=>db.prepare(`SELECT count(*) AS total,coalesce(sum(revision>synced_revision),0) AS pending,
    coalesce(sum(last_error IS NOT NULL),0) AS failed FROM service_record_queue`).get();
  const requeueOrderApplications=prepareRequeueOrderApplications(db);
  const recordSmallParcelTransaction=db.transaction((detail,carrierOrderId)=>{
    const IDs=[detail.conversation_id,detail.request_key,detail.original_order_id].map(text);
    const [conversationId,requestKey,originalOrderId]=IDs;
    if (IDs.some(id=>!id)) throw Object.assign(new Error('线下发货需要会话编号、申请编号和原订单编号'),{status:400});
    if (!Array.isArray(detail.items) || !detail.items.length || detail.items.some(item=>
      !text(item?.productName) || !Number.isSafeInteger(item.quantity) || item.quantity<=0)) {
      throw Object.assign(new Error('线下发货需要补发商品名称和正整数数量'),{status:400});
    }
    const queued=db.prepare('SELECT case_key,details FROM service_record_queue WHERE conversation_id=? AND request_key=?')
      .get(conversationId,requestKey);
    const stored=parse(queued?.details) || {};
    const previous=stored.small_parcel || {};
    if (previous.carrierOrderId && (previous.carrierOrderId!==carrierOrderId || previous.originalOrderId!==originalOrderId)) {
      throw Object.assign(new Error('此申请已关联其他 4PX 委托单号或原订单编号'),{status:409});
    }
    if(detail.original_item&&(!Number.isSafeInteger(detail.original_item.id)||detail.original_item.id<=0||detail.original_item.order_id!==originalOrderId)){
      throw Object.assign(new Error('原订单商品快照无效'),{status:400});
    }
    if(detail.original_item&&previous.carrierOrderId&&!isDeepStrictEqual(previous.originalItem,detail.original_item)){
      throw Object.assign(new Error('本票已受理，不能更换原订单商品'),{status:409});
    }
    if(detail.customer_reference&&(!/^\d{10,}$/.test(detail.customer_reference)||!Number.isFinite(Date.parse(detail.submitted_at)))){
      throw Object.assign(new Error('客户单号或首次分配时间无效'),{status:400});
    }
    if(detail.customer_reference&&previous.carrierOrderId&&previous.customerReference!==detail.customer_reference){
      throw Object.assign(new Error('本票已受理，不能更换客户单号'),{status:409});
    }
    const incoming=detail.small_parcel;
    const messageId=detail.message_id ?? previous.messageId ?? null;
    const next={carrierOrderId,originalOrderId,messageId,
      items:detail.items.map(item=>({productName:text(item.productName),quantity:item.quantity})),
      status:previous.status==='completed' ? 'completed' : text(incoming.status) || previous.status || 'submitted'};
    if(previous.originalItem)next.originalItem=previous.originalItem;
    else if(!previous.carrierOrderId&&detail.original_item)next.originalItem=detail.original_item;
    if(previous.customerReference){next.customerReference=previous.customerReference;next.submittedAt=previous.submittedAt;}
    else if(!previous.carrierOrderId&&detail.customer_reference){next.customerReference=detail.customer_reference;next.submittedAt=detail.submitted_at;}
    if (previous.address) next.address=previous.address;
    else if (!previous.carrierOrderId && detail.address) next.address=normalizeAddress(detail.address);
    if(previous.addressRecovery)next.addressRecovery=previous.addressRecovery;
    if (previous.consignmentStatus) next.consignmentStatus=previous.consignmentStatus;
    if (previous.hasShipped === true) next.hasShipped=true;
    for (const key of ['trackingNumber','lastMileTrackingNumber','selectedChannelCode','labelPath']) {
      next[key]=text(incoming[key]) || previous[key] || null;
    }
    if (isDeepStrictEqual(next,previous)) return false;
    const data={...stored,small_parcel:next};
    if (!previous.carrierOrderId) {
      for (const field of ['issue_type','issue_detail','resolution']) {
        const value=text(detail[field]);
        if (value) data[field]=value;
      }
    }
    const details=JSON.stringify(data);
    const key=queued?.case_key ?? caseKey(conversationId,requestKey);
    if (queued) db.prepare('UPDATE service_record_queue SET details=?,revision=revision+1 WHERE case_key=?').run(details,key);
    else db.prepare('INSERT INTO service_record_queue(case_key,conversation_id,request_key,details) VALUES(?,?,?,?)')
      .run(key,conversationId,requestKey,details);
    if (!previous.carrierOrderId) requeueOrderApplications.run({order:originalOrderId,exceptCaseKey:key});
    return true;
  });
  const dueReceipts=db.prepare(`
    SELECT q.case_key, q.request_key, json_extract(q.details,'$.small_parcel.carrierOrderId') AS carrierOrderId
    FROM service_record_queue q LEFT JOIN small_parcel_receipt_checks c USING(case_key)
    WHERE json_extract(q.details,'$.small_parcel.carrierOrderId') IS NOT NULL
      AND coalesce(c.checked_at,0)<=?
      AND (coalesce(json_extract(q.details,'$.small_parcel.consignmentStatus'),'') NOT IN ('F','R','X')
        OR json_extract(q.details,'$.small_parcel.lastMileTrackingNumber') IS NULL)
    ORDER BY coalesce(c.checked_at,0), q.created_at DESC LIMIT 8`);
  const markChecked=db.prepare(`INSERT INTO small_parcel_receipt_checks VALUES (?,?)
    ON CONFLICT(case_key) DO UPDATE SET checked_at=excluded.checked_at`);
  const mergeReceipt=db.prepare(`UPDATE service_record_queue
    SET details=json_patch(details,?),revision=revision+1
    WHERE case_key=? AND json_extract(details,'$.small_parcel.carrierOrderId')=?
      AND details<>json_patch(details,?)`);
  let refreshing;
  function refreshSmallParcelReceipts(lookup) {
    refreshing ??= (async () => {
      for (const row of dueReceipts.all(Date.now()-5*60*1000)) {
        let receipt;
        try { receipt=await lookup(row.request_key); }
        catch { markChecked.run(row.case_key,Date.now()-4*60*1000); continue; }
        if (receipt?.carrierOrderId===row.carrierOrderId) {
          const patch={};
          const status=text(receipt.consignmentStatus).toUpperCase();
          if (fulfillmentLabels.has(status)) patch.consignmentStatus=status;
          if (status==='C') patch.hasShipped=true;
          const serviceNumber=text(receipt.lastMileTrackingNumber);
          if (serviceNumber) patch.lastMileTrackingNumber=serviceNumber;
          if (Object.keys(patch).length) {
            const payload=JSON.stringify({small_parcel:patch});
            mergeReceipt.run(payload,row.case_key,row.carrierOrderId,payload);
          }
        }
        markChecked.run(row.case_key,Date.now());
      }
    })().finally(()=>{refreshing=null;});
    return refreshing;
  }
  async function deliver() {
    const workbookOrders=readWorkbookOrders();
    if (workbookOrders&&workbookOrders!==lastWorkbookOrders) requeueWorkbookFlags.run();
    lastWorkbookOrders=workbookOrders;
    const pending=db.prepare(`SELECT * FROM service_record_queue WHERE revision>synced_revision
      ORDER BY last_attempt,case_key LIMIT 25`).all();
    for (const queue of pending) {
      db.prepare('UPDATE service_record_queue SET last_attempt=CURRENT_TIMESTAMP WHERE case_key=?').run(queue.case_key);
      try {
        await write(projectRecord(db,queue,workbookOrders));
        db.prepare('UPDATE service_record_queue SET synced_revision=?,last_error=NULL WHERE case_key=?')
          .run(queue.revision,queue.case_key);
      } catch(error) {
        db.prepare('UPDATE service_record_queue SET last_error=? WHERE case_key=?')
          .run(error.code || error.name || 'sync_failed',queue.case_key);
      }
    }
  }
  return {status,refreshSmallParcelReceipts,flush(){if(!running)running=deliver().finally(()=>{running=null;});return running;},
    recordSmallParcel(detail){
      const carrierOrderId=text(detail?.small_parcel?.carrierOrderId);
      return carrierOrderId ? recordSmallParcelTransaction.immediate(detail,carrierOrderId) : false;
    },
    listSmallParcels(conversationId, originalOrderId) {
      return db.prepare("SELECT request_key, details FROM service_record_queue " +
        "WHERE conversation_id=? AND json_valid(details) AND json_extract(details,'$.small_parcel.originalOrderId')=? " +
        "ORDER BY created_at DESC, request_key").all(conversationId,originalOrderId)
        .map(row=>{
          const {address,...parcel}=parse(row.details).small_parcel;
          return {...parcel,reference:row.request_key};
        })
        .filter(parcel=>parcel.carrierOrderId);
    },
    readDetails(conversationId,requestKey){return parse(db.prepare('SELECT details FROM service_record_queue WHERE conversation_id=? AND request_key=?')
      .pluck().get(conversationId,requestKey));},
    recordDetails(detail){db.prepare('UPDATE service_record_queue SET details=json_patch(details,?),revision=revision+1 WHERE conversation_id=? AND request_key=?')
      .run(JSON.stringify(detail),detail.conversation_id,detail.request_key);}};
}

function startServiceLedger(db) {
  installServiceLedger(db);
  // Resolve PG only on delivery, so a missing config or outage cannot block orders.
  let pool;
  const sync=createLedgerSync(db,{write:async record=>{
    if(!pool) {
      const {Pool}=require('pg');
      const {readPostgresConfig}=require('./postgres');
      pool=new Pool({...readPostgresConfig(),max:1,connectionTimeoutMillis:3000,statement_timeout:5000});
      pool.on('error',()=>{});
    }
    return createPostgresWriter(pool)(record);
  }});
  const timer=setInterval(()=>{void sync.flush().catch(()=>console.error('[Service ledger] sync failed'));},3000);
  timer.unref();
  return {...sync,async close(){clearInterval(timer);await sync.flush();await pool?.end();}};
}

module.exports={installServiceLedger,createLedgerSync,mergeManagedFields,createPostgresWriter,startServiceLedger,readIssueType};
