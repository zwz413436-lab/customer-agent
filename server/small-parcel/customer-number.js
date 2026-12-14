const {readFeishuValue}=require('../feishu-after-sales-client');
const {ShipmentInputError}=require('./index');

function createCustomerNumberAllocator({db,listRemote,now=()=>new Date()}){
 db.exec(`CREATE TABLE IF NOT EXISTS small_parcel_customer_numbers(
  business_key TEXT PRIMARY KEY,customer_number TEXT NOT NULL UNIQUE,allocated_at TEXT NOT NULL);`);
 const get=db.prepare('SELECT customer_number,allocated_at FROM small_parcel_customer_numbers WHERE business_key=?');
 const expose=row=>row&&({customerNumber:row.customer_number,allocatedAt:row.allocated_at});
 const find=key=>expose(get.get(key));
 const findByNumber=number=>db.prepare('SELECT business_key FROM small_parcel_customer_numbers WHERE customer_number=?').get(number)?.business_key;
 async function reserve(key){
  const existing=find(key);if(existing)return existing;
  const allocatedAt=now().toISOString();
  const prefix=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date(allocatedAt)).replaceAll('-','');
  let remote;
  try{remote=await listRemote(prefix);}catch{throw new ShipmentInputError('客户单号暂时无法分配，请稍后重新提交。');}
  if(!Array.isArray(remote))throw new ShipmentInputError('客户单号占号资料不完整，请稍后重新提交。');
  const occupied=[];
  for(const record of remote){
   const value=readFeishuValue(record.fields?.['下单单号']);
   if(value===null||!new RegExp('^'+prefix+'[0-9]{2,}$').test(value))throw new ShipmentInputError('客户单号占号资料无法识别，请先核对。');
   occupied.push(value);
  }
  const allocate=()=>{
   const duplicate=find(key);if(duplicate)return duplicate;
   const numbers=[...occupied,...db.prepare('SELECT customer_number FROM small_parcel_customer_numbers WHERE customer_number LIKE ?').all(prefix+'%').map(row=>row.customer_number)];
   if(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='feishu_after_sales_sync_rows'").get()){
    numbers.push(...db.prepare('SELECT child_number FROM feishu_after_sales_sync_rows WHERE child_number LIKE ?').all(prefix+'%').map(row=>row.child_number));
   }
   let serial=0;
   for(const value of numbers){if(value.startsWith(prefix)&&/^\d+$/.test(value.slice(8)))serial=Math.max(serial,Number(value.slice(8)));}
   if(!Number.isSafeInteger(serial)||serial>=999999)throw new ShipmentInputError('当天客户单号已超出范围，请先核对。');
   const number=prefix+String(serial+1).padStart(2,'0');
   db.prepare('INSERT INTO small_parcel_customer_numbers VALUES(?,?,?)').run(key,number,allocatedAt);
   return {customerNumber:number,allocatedAt};
  };
  // Both supported SQLite drivers expose synchronous transactions differently.
  if(typeof db.transaction==='function')return db.transaction(allocate).immediate();
  db.exec('BEGIN IMMEDIATE');try{const value=allocate();db.exec('COMMIT');return value;}catch(error){db.exec('ROLLBACK');throw error;}
 }
 return {find,findByNumber,reserve};
}

function wrapCustomerReferenceCarrier(carrier,numberFor){
 const external=reference=>numberFor(reference)||reference;
 const translated=order=>({...order,idempotencyKey:external(order.idempotencyKey),shipment:{...order.shipment,reference:external(order.shipment.reference)}});
 return {...carrier,
  validateOrder:order=>carrier.validateOrder(translated(order)),
  submitOrder:order=>carrier.submitOrder(translated(order)),
  lookupOrder:reference=>carrier.lookupOrder(external(reference)),
  getLabel:input=>carrier.getLabel({...input,reference:external(input.reference)}),
 };
}

function createCustomerReferencePreparation({allocator,findShipment,listParcels=()=>[]}){
 return async(reference,{conversationId,orderId})=>{
  const existing=allocator.find('parcel:'+reference);if(existing)return existing;
  // Existing or uncertain carrier claims retain their original reference forever.
  if(findShipment(reference)||listParcels(conversationId,orderId).some(row=>row.reference===reference))return null;
  return allocator.reserve('parcel:'+reference);
 };
}

module.exports={createCustomerNumberAllocator,wrapCustomerReferenceCarrier,createCustomerReferencePreparation};
