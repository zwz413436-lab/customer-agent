const {createHash,randomUUID}=require('node:crypto');
const {isDeepStrictEqual}=require('node:util');
const {createCustomerNumberAllocator}=require('./small-parcel/customer-number');
const clean=value=>typeof value==='string'?value.trim():'';
const parse=value=>{try{return JSON.parse(value||'{}');}catch{return {};}};
const hash=value=>createHash('sha256').update(JSON.stringify(value)).digest('hex');
const channels={'多渠道发货':'1. 多渠道发货','线下发货':'2. 线下发货','后台退款':'3. 后台退款'};

function readValue(value){
  if(value==null)return '';
  if(typeof value==='string'||typeof value==='number')return String(value).trim();
  if(Array.isArray(value)){
    const parts=value.map(readValue);
    if(parts.some(part=>part===null))return null;
    return value.every(part=>part&&typeof part==='object'&&typeof part.text==='string')?parts.join(''):parts.join(' | ');
  }
  if(typeof value==='object'&&'value' in value)return readValue(value.value);
  if(typeof value==='object'&&typeof value.text==='string')return value.text.trim();
  return null;
}

function day(value){
  if(value instanceof Date)return new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(value);
  const text=clean(value);
  if(/(?:Z|[+-]\d{2}:\d{2})$/i.test(text)){
    const instant=new Date(text);
    return Number.isFinite(instant.getTime())?day(instant):'';
  }
  const found=/^(\d{4}-\d{2}-\d{2})(?:$|[ T])/.exec(text);
  if(!found||new Date(found[1]+'T00:00:00Z').toISOString().slice(0,10)!==found[1])return '';
  return found[1];
}
const midnight=value=>Date.parse(value+'T00:00:00+08:00');

function mainFieldsFor(row){
  const fields={'订单编号':clean(row.order_number),'处理途径':channels[clean(row.resolution_channel)]};
  if(!fields['订单编号']||!fields['处理途径'])throw Object.assign(Error('invalid_source'),{code:'invalid_source'});
  const extra=row.extra||{};
  const dates=[['日期',row.case_date],['购买日期',row.purchase_date]];
  for(const [label,value] of dates){const date=day(value);if(date)fields[label]=midnight(date);}
  const mail=clean(row.mail_source).split(/[,，]/).map(clean).filter(Boolean);
  if(mail.length)fields['邮件来源']=[...new Set(mail)];
  const product=clean(row.product_label).split(' · ')[0].trim();
  if(product)fields['购买产品']=product;
  for(const [label,key] of [['问题类型','issue_type'],['详情','issue_detail'],['处理措施','resolution'],
    ['买家姓名','buyer_name'],['买家地址','buyer_address'],['城市','buyer_city'],['买家电话','buyer_phone']]){
    if(clean(row[key]))fields[label]=clean(row[key]);
  }
  const buyer=clean(extra.buyer_info_raw)||[row.buyer_name,row.buyer_address,row.buyer_city,row.buyer_phone].map(clean).filter(Boolean).join('\n');
  if(buyer)fields['买家信息']=buyer;
  if(row.resolution_channel==='多渠道发货'&&clean(row.mcf_tracking))fields['MCF运单编号']=clean(row.mcf_tracking);
  if(row.resolution_channel==='后台退款'){
    const success=/^(?:退款成功|已退款)/.test(clean(extra.refund_status))||extra.service_sync?.refund_status==='succeeded';
    const date=success&&day(extra.refund_verified_at_iso||extra.refund_verified_at||row.refund_on);
    if(date)fields['退款日期']=midnight(date);
  }
  return fields;
}

function payloadFor(row){
  return {fields:mainFieldsFor(row),channel:row.resolution_channel,
    accepted:row.resolution_channel!=='多渠道发货'||row.extra?.service_sync?.reshipment_status==='created',
    carrierId:clean(row.extra?.fourpx_order_id),tracking:clean(row.extra?.fourpx_tracking),
    ...(clean(row.extra?.fourpx_customer_reference)&&{customerReference:clean(row.extra.fourpx_customer_reference),sourceReference:clean(row.extra?.service_sync?.request_key)})};
}

function createFeishuAfterSalesSync({db,pool,client,now=()=>new Date(),retryDelayMs=10000,batchSize=8,childSettleDelayMs=250}){
  db.exec(`CREATE TABLE IF NOT EXISTS feishu_after_sales_sync_meta (
      id INTEGER PRIMARY KEY CHECK(id=1),initialized INTEGER NOT NULL DEFAULT 0,
      owner TEXT,lease_until INTEGER NOT NULL DEFAULT 0);
    INSERT OR IGNORE INTO feishu_after_sales_sync_meta(id) VALUES(1);
    CREATE TABLE IF NOT EXISTS feishu_after_sales_sync_rows (
      local_id TEXT PRIMARY KEY,source_hash TEXT NOT NULL DEFAULT '',delivered_hash TEXT NOT NULL DEFAULT '',
      payload TEXT NOT NULL DEFAULT '{}',main_id TEXT,child_id TEXT,
      main_token TEXT NOT NULL,child_token TEXT NOT NULL,previous_fields TEXT NOT NULL DEFAULT '{}',
      child_number TEXT,child_time INTEGER,state TEXT NOT NULL DEFAULT 'baseline',
      attempts INTEGER NOT NULL DEFAULT 0,next_attempt INTEGER NOT NULL DEFAULT 0,last_error TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS feishu_sync_main_owner ON feishu_after_sales_sync_rows(main_id) WHERE main_id IS NOT NULL;
    CREATE UNIQUE INDEX IF NOT EXISTS feishu_sync_child_owner ON feishu_after_sales_sync_rows(child_id) WHERE child_id IS NOT NULL;`);
  if(!db.prepare('PRAGMA table_info(feishu_after_sales_sync_rows)').all().some(column=>column.name==='main_created_at')){
    db.exec('ALTER TABLE feishu_after_sales_sync_rows ADD COLUMN main_created_at INTEGER');
  }
  const owner=randomUUID();
  const customerNumbers=createCustomerNumberAllocator({db,now,listRemote:prefix=>call('listChildOrderNumbersByPrefix',prefix)});
  const instant=()=>now().getTime();
  const leaseMs=120000;
  const claim=db.prepare('UPDATE feishu_after_sales_sync_meta SET owner=?,lease_until=? WHERE id=1 AND (lease_until<? OR owner=?)');
  const get=db.prepare('SELECT * FROM feishu_after_sales_sync_rows WHERE local_id=?');
  let running=null,closed=false;
  const saveBinding=db.prepare('UPDATE feishu_after_sales_sync_rows SET main_id=coalesce(?,main_id),child_id=coalesce(?,child_id) WHERE local_id=?');
  const add=db.prepare(`INSERT INTO feishu_after_sales_sync_rows
    (local_id,source_hash,delivered_hash,payload,main_token,child_token,state)
    VALUES(?,?,?,?,?,?,?)`);

  function seedBinding(localId,{mainRecordId,childRecordId,mainId,childId}={}){
    const bindingMain=mainRecordId||mainId,bindingChild=childRecordId||childId||null;
    if(typeof localId!=='string'||!bindingMain)throw Error('invalid_binding');
    const existing=get.get(localId);
    if(existing?.main_id&&existing.main_id!==bindingMain)throw Error('binding_conflict');
    if(!existing)add.run(localId,'','','{}',randomUUID(),randomUUID(),'baseline');
    saveBinding.run(bindingMain,bindingChild,localId);
  }

  function status(){
    const counts=db.prepare(`SELECT count(*) AS tracked,
      coalesce(sum(state='pending'),0) AS pending,coalesce(sum(state='failed'),0) AS failed,
      coalesce(sum(state='synced'),0) AS synced FROM feishu_after_sales_sync_rows`).get();
    return {initialized:Boolean(db.prepare('SELECT initialized FROM feishu_after_sales_sync_meta WHERE id=1').get().initialized),...counts};
  }

  async function scan(){
    const {rows}=await pool.query(`SELECT *,case_date::text AS case_date,purchase_date::text AS purchase_date,
      refund_on::text AS refund_on FROM after_sales.records WHERE deleted_at IS NULL ORDER BY record_id`);
    if(!Array.isArray(rows))throw Error('invalid_source_snapshot');
    const initialized=db.prepare('SELECT initialized FROM feishu_after_sales_sync_meta WHERE id=1').get().initialized;
    db.transaction(()=>{
      const seen=new Set();
      for(const row of rows){
        if(!row.record_id||seen.has(row.record_id))throw Error('invalid_source_identity');
        seen.add(row.record_id);
        let payload;
        try{payload=payloadFor(row);}catch{payload={invalid:true};}
        const json=JSON.stringify(payload),fingerprint=hash(payload),existing=get.get(row.record_id);
        if(!existing){
          add.run(row.record_id,fingerprint,initialized?'':fingerprint,json,randomUUID(),randomUUID(),initialized?'pending':'baseline');
        }else if(!existing.source_hash||existing.source_hash!==fingerprint||existing.state==='deleted'){
          db.prepare(`UPDATE feishu_after_sales_sync_rows SET source_hash=?,payload=?,
            delivered_hash=CASE WHEN ?=0 THEN ? ELSE delivered_hash END,
            previous_fields=CASE WHEN ?=0 AND main_id IS NOT NULL THEN ? ELSE previous_fields END,
            state=?,attempts=0,next_attempt=0,last_error=NULL WHERE local_id=?`)
            .run(fingerprint,json,initialized,fingerprint,initialized,JSON.stringify(payload.fields||{}),initialized?'pending':'baseline',row.record_id);
        }
      }
      for(const row of db.prepare("SELECT local_id FROM feishu_after_sales_sync_rows WHERE state!='deleted'").all()){
        if(!seen.has(row.local_id))db.prepare("UPDATE feishu_after_sales_sync_rows SET state='deleted',last_error=NULL WHERE local_id=?").run(row.local_id);
      }
      if(!initialized)db.prepare('UPDATE feishu_after_sales_sync_meta SET initialized=1 WHERE id=1').run();
    })();
  }

  function renew(){
    const changed=db.prepare('UPDATE feishu_after_sales_sync_meta SET lease_until=? WHERE id=1 AND owner=?').run(instant()+leaseMs,owner);
    if(!changed.changes)throw Error('sync_lease_lost');
  }
  async function call(method,...args){renew();return client[method](...args);}
  const fail=code=>{throw Object.assign(Error(code),{code});};

  async function mainRecord(row,payload){
    if(row.main_id){
      const record=await call('getMain',row.main_id);
      if(!record||record.record_id!==row.main_id)fail('bound_main_missing');
      return record;
    }
    const record=await call('createMain',payload.fields,row.main_token);
    if(!record?.record_id)fail('main_creation_unconfirmed');
    saveBinding.run(record.record_id,null,row.local_id);
    row.main_id=record.record_id;
    row.mainJustCreated=true;
    row.main_created_at=instant();
    db.prepare('UPDATE feishu_after_sales_sync_rows SET main_created_at=? WHERE local_id=?').run(row.main_created_at,row.local_id);
    return record;
  }

  async function reserveChildNumber(row,payload){
    const desired=payload.customerReference;
    if(desired){
      if(!/^\d{8}\d{2,}$/.test(desired))fail('invalid_customer_number');
      if(customerNumbers.findByNumber(desired)!=='parcel:'+payload.sourceReference)fail('customer_number_mapping_missing');
      if(row.child_number&&row.child_number!==desired)fail('child_order_number_conflict');
      if(db.prepare('SELECT 1 FROM feishu_after_sales_sync_rows WHERE child_number=? AND local_id!=?').get(desired,row.local_id))fail('child_order_number_owned_elsewhere');
    }
    if(row.child_number)return;
    const number=desired|| (await customerNumbers.reserve('feishu:'+row.local_id)).customerNumber;
    renew();
    row.child_number=number;row.child_time=instant();
    db.prepare('UPDATE feishu_after_sales_sync_rows SET child_number=?,child_time=? WHERE local_id=?')
      .run(row.child_number,row.child_time,row.local_id);
  }

  function canonicalChild(children,row,tracking){
    if(!Array.isArray(children))fail('invalid_child_search');
    const meaningful=children.filter(child=>{
      let populated=false;
      for(const [key,value] of Object.entries(child.fields||{})){
        const text=readValue(value);
        if(text===null)fail('unrecognized_child_fields');
        if(key!=='ID号'&&text!=='')populated=true;
      }
      return populated;
    });
    if(meaningful.length>1)fail('ambiguous_child_binding');
    let child;
    if(row.child_id){
      child=children.find(candidate=>candidate.record_id===row.child_id);
      if(!child)fail('bound_child_missing');
      if(meaningful.some(candidate=>candidate.record_id!==row.child_id))fail('ambiguous_child_binding');
    }else{
      if(!meaningful.length&&children.length>1)fail('ambiguous_child_binding');
      child=meaningful[0]||children[0];
      if(child&&meaningful.includes(child)&&readValue(child.fields?.['转单号'])!==tracking)fail('unbound_child_tracking_conflict');
    }
    if(child){
      const owned=db.prepare('SELECT local_id FROM feishu_after_sales_sync_rows WHERE child_id=? AND local_id!=?').get(child.record_id,row.local_id);
      if(owned)fail('child_owned_elsewhere');
    }
    return child;
  }

  async function childRecord(row,payload){
    let main=await call('getMain',row.main_id);
    const link=readValue(main?.fields?.ID);
    if(!link)fail('main_link_id_pending');
    if(payload.customerReference){
      if(!/^\d{10,}$/.test(payload.customerReference)||customerNumbers.findByNumber(payload.customerReference)!=='parcel:'+payload.sourceReference)fail('customer_number_mapping_missing');
      const occupied=await call('listChildOrderNumbersByPrefix',payload.customerReference.slice(0,8));
      for(const candidate of occupied){
        const number=readValue(candidate.fields?.['下单单号']);
        if(number===null)fail('unrecognized_child_order_number');
        if(number===payload.customerReference&&readValue(candidate.fields?.['ID号'])!==link)fail('customer_number_remote_conflict');
      }
    }
    let children=await call('searchChildrenById',link);
    if((row.mainJustCreated||(row.main_created_at!=null&&instant()-row.main_created_at<1500))&&!row.child_id){
      for(let attempt=0;Array.isArray(children)&&!children.length&&attempt<2;attempt++){
        await new Promise(resolve=>setTimeout(resolve,childSettleDelayMs));
        children=await call('searchChildrenById',link);
      }
    }
    let child=canonicalChild(children,row,payload.tracking);
    if(!child){
      await reserveChildNumber(row,payload);
      child=await call('createChild',{'ID号':link,'转单号':payload.tracking,'下单时间':row.child_time,'下单单号':row.child_number},row.child_token);
      if(!child?.record_id)fail('child_creation_unconfirmed');
      saveBinding.run(null,child.record_id,row.local_id);row.child_id=child.record_id;
    }else{
      const old=readValue(child.fields?.['转单号']);
      if(old===null)fail('unrecognized_child_tracking');
      const patch={};
      if(old!==payload.tracking)patch['转单号']=payload.tracking;
      const number=readValue(child.fields?.['下单单号']);
      if(number===null)fail('unrecognized_child_order_number');
      if(payload.customerReference&&number&&number!==payload.customerReference)fail('child_order_number_conflict');
      if(number&&!row.child_number){
        if(db.prepare('SELECT 1 FROM feishu_after_sales_sync_rows WHERE child_number=? AND local_id!=?').get(number,row.local_id))fail('child_order_number_owned_elsewhere');
        row.child_number=number;row.child_time=typeof child.fields?.['下单时间']==='number'?child.fields['下单时间']:instant();
        db.prepare('UPDATE feishu_after_sales_sync_rows SET child_number=?,child_time=? WHERE local_id=?').run(row.child_number,row.child_time,row.local_id);
      }
      if(!number){await reserveChildNumber(row,payload);patch['下单单号']=row.child_number;}
      if(!child.fields?.['下单时间']){if(!row.child_time)await reserveChildNumber(row,payload);patch['下单时间']=row.child_time;}
      if(Object.keys(patch).length)await call('updateChild',child.record_id,patch);
      saveBinding.run(null,child.record_id,row.local_id);row.child_id=child.record_id;
    }
    const checked=await call('searchChildrenById',link);
    const canonical=canonicalChild(checked,row,payload.tracking);
    if(canonical?.record_id!==row.child_id||readValue(canonical.fields?.['转单号'])!==payload.tracking)fail('child_readback_pending');
  }

  async function deliver(row){
    const payload=parse(row.payload);
    if(payload.invalid)fail('source_fields_missing');
    if(!payload.accepted)fail('mcf_acceptance_unconfirmed');
    if(payload.channel==='线下发货'&&(!payload.carrierId||!payload.tracking))fail('parcel_acceptance_unconfirmed');
    const previous=parse(row.previous_fields),fields=payload.fields,patch={...fields};
    // Persist authored keys before a mutation: its response may be lost after the server applies it.
    db.prepare('UPDATE feishu_after_sales_sync_rows SET previous_fields=? WHERE local_id=?')
      .run(JSON.stringify({...fields,...previous}),row.local_id);
    const record=await mainRecord(row,payload);
    for(const key of Object.keys(previous))if(!Object.hasOwn(fields,key))patch[key]=null;
    // Creation already supplied these fields. Subsequent changes use the same binding.
    const needsUpdate=Object.entries(patch).some(([key,value])=>{
      const actual=record.fields?.[key];
      return Array.isArray(value)?!Array.isArray(actual)||!isDeepStrictEqual([...actual].sort(),[...value].sort()):
        typeof value==='number'?actual!==value:readValue(actual)!==(value??'');
    });
    if(needsUpdate)await call('updateMain',row.main_id,patch);
    if(payload.channel==='线下发货')await childRecord(row,payload);
    const current=await call('getMain',row.main_id);
    if(!current||readValue(current.fields?.['订单编号'])!==fields['订单编号'])fail('main_readback_missing');
    for(const [key,value] of Object.entries(patch)){
      const actual=current.fields?.[key];
      const matches=Array.isArray(value)?Array.isArray(actual)&&isDeepStrictEqual([...actual].sort(),[...value].sort()):
        typeof value==='number'?actual===value:readValue(actual)===(value??'');
      if(!matches)fail('main_readback_pending');
    }
    db.prepare(`UPDATE feishu_after_sales_sync_rows SET delivered_hash=?,previous_fields=?,
      state='synced',attempts=0,next_attempt=0,last_error=NULL WHERE local_id=? AND source_hash=?`)
      .run(row.source_hash,JSON.stringify(fields),row.local_id,row.source_hash);
  }

  async function run(){
    if(closed)return status();
    if(!claim.run(owner,instant()+leaseMs,instant(),owner).changes)return {...status(),busy:true};
    try{
      await scan();
      const pending=db.prepare("SELECT * FROM feishu_after_sales_sync_rows WHERE state IN ('pending','failed') AND next_attempt<=? ORDER BY local_id LIMIT ?").all(instant(),batchSize);
      for(const row of pending){
        try{await deliver(row);}catch(error){
          const code=/^[a-zA-Z0-9_-]{1,100}$/.test(error.code||'')?error.code:'sync_operation_failed';
          const delay=Math.min(retryDelayMs*2**Math.min(row.attempts,6),300000);
          db.prepare("UPDATE feishu_after_sales_sync_rows SET state='failed',attempts=attempts+1,next_attempt=?,last_error=? WHERE local_id=? AND source_hash=?")
            .run(instant()+delay,code,row.local_id,row.source_hash);
        }
      }
      return status();
    }finally{db.prepare('UPDATE feishu_after_sales_sync_meta SET owner=NULL,lease_until=0 WHERE id=1 AND owner=?').run(owner);}
  }

  return {status,seedBinding,flush(){if(!running)running=run().finally(()=>{running=null;});return running;},
    async close(){closed=true;await running;}};
}

function startFeishuAfterSalesSync(options){
  if(!options.enabled)return {status:()=>({enabled:false}),flush:async()=>({enabled:false}),close:async()=>{}};
  const worker=createFeishuAfterSalesSync(options);
  let lastScanError=null;
  const flush=async()=>{
    try{const result=await worker.flush();lastScanError=null;return result;}
    catch(error){lastScanError=/^[a-zA-Z0-9_-]{1,100}$/.test(error.code||'')?error.code:'source_scan_failed';return {...worker.status(),error:lastScanError};}
  };
  const timer=setInterval(()=>{void flush();},options.intervalMs??3000);timer.unref();
  void flush();
  return {...worker,flush,status:()=>({enabled:true,...worker.status(),error:lastScanError}),async close(){clearInterval(timer);await worker.close();}};
}

module.exports={mainFieldsFor,createFeishuAfterSalesSync,startFeishuAfterSalesSync};
