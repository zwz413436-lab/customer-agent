const {createHash}=require('node:crypto');
const {customerAddresses,currentMailBody}=require('./customer-addresses');
const {addressOrderScope}=require('./customer-address-order-scope');
const version='customer-address-v1';
const fingerprint=email=>createHash('sha256').update(String(email.body_text||'')).digest('hex');
const fold=value=>String(value||'').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu,'');
const pendingByDatabase=new WeakMap();
function install(db){db.exec(`CREATE TABLE IF NOT EXISTS customer_address_extractions(
  message_id TEXT NOT NULL,body_hash TEXT NOT NULL,prompt_version TEXT NOT NULL,
  status TEXT NOT NULL,payload TEXT NOT NULL DEFAULT '[]',model TEXT,tokens_used INTEGER,
  created_at INTEGER NOT NULL,PRIMARY KEY(message_id,body_hash,prompt_version))`);}
function validated(email,result){
  const body=currentMailBody(email.body_text),values=[];
  for(const value of Array.isArray(result?.addresses)?result.addresses.slice(0,8):[]){
    if(!value||typeof value!=='object')continue;
    const keys=['address1','address2','city','region','postcode','country_code','evidence'];
    if(keys.some(key=>value[key]!=null&&typeof value[key]!=='string'))continue;
    const data=Object.fromEntries(keys.map(key=>[key,(value[key]||'').trim()]));
    if(!data.evidence||data.evidence.length>1000||!body.includes(data.evidence))continue;
    if(!/^(?:\d{1,6}[A-Z]?\s+\p{L}|P\.?\s*O\.?\s*BOX\s+\d)/iu.test(data.address1)||data.address1.length>200)continue;
    if(['address1','address2','city','region','postcode'].some(key=>data[key]&&!fold(data.evidence).includes(fold(data[key]))))continue;
    // Reuse the rule parser's supported region, postal and country validation.
    const [geo]=customerAddresses([{direction:'收',message_id:'validation',body_text:`1 Validation St, ${data.city}, ${data.region} ${data.postcode}`}]);
    if(!geo||geo.country_code!==data.country_code.toUpperCase())continue;
    if(geo.country_code==='US'&&/\bCanada\b/i.test(data.evidence)||geo.country_code==='CA'&&/\b(?:USA?|United States)\b/i.test(data.evidence))continue;
    values.push({address1:data.address1,address2:data.address2,city:geo.city,region:geo.region,
      postcode:geo.postcode,country_code:geo.country_code,source_message_id:email.message_id,extraction_method:'model'});
  }
  return values;
}
function readCachedAddresses(db,email){
  if(!db.prepare("SELECT 1 FROM sqlite_master WHERE name='customer_address_extractions'").get())return [];
  const row=db.prepare('SELECT payload FROM customer_address_extractions WHERE message_id=? AND body_hash=? AND prompt_version=? AND status=?')
    .get(email.message_id,fingerprint(email),version,'complete');
  try{return JSON.parse(row?.payload||'[]');}catch{return [];}
}
async function ensureCustomerAddressFallback(db,cid,order,{extract,force=false}={}){
  if(!extract)return;
  install(db);
  if(!pendingByDatabase.has(db))pendingByDatabase.set(db,new Map());
  const running=pendingByDatabase.get(db);
  const emails=db.prepare('SELECT * FROM emails WHERE conversation_id=? ORDER BY email_time DESC').all(cid);
  const split=value=>String(value||'').split(/[,，\s]+/).filter(Boolean).map(v=>v.toUpperCase());
  const related=new Set(split(db.prepare('SELECT order_ids FROM conversations WHERE conversation_id=?').get(cid)?.order_ids));
  emails.forEach(email=>split(email.order_ids).forEach(id=>related.add(id)));
  let count=0;
  for(const email of emails){
    const body=currentMailBody(email.body_text);
    if(email.direction!=='收'||!email.message_id||!body||body.length>20000||
      !addressOrderScope({...email,body_text:body},order,related).included||
      customerAddresses([email],{learnedRules:require('./customer-address-learning').readActiveRules(db)}).length||!/(?:address|ship|deliver|收货|地址)/i.test(body)||!/\d/.test(body))continue;
    const hash=fingerprint(email);
    const cached=db.prepare('SELECT status,created_at FROM customer_address_extractions WHERE message_id=? AND body_hash=? AND prompt_version=?').get(email.message_id,hash,version);
    if(!force&&cached&&(cached.status!=='error'||Date.now()-cached.created_at<600000)){
      if(cached.status==='complete')await require('./customer-address-learning').learnAddressRules(db,email,readCachedAddresses(db,email));
      continue;
    }
    if(++count>3)break;
    const key=JSON.stringify([db.name,cid,email.message_id,hash]);
    if(!running.has(key))running.set(key,(async()=>{
      let result,addresses=[],status='complete';
      try{result=await extract({body_text:body});addresses=validated(email,result);}
      catch{status='error';}
      db.prepare(`INSERT INTO customer_address_extractions VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(message_id,body_hash,prompt_version) DO UPDATE SET status=excluded.status,
        payload=excluded.payload,model=excluded.model,tokens_used=excluded.tokens_used,created_at=excluded.created_at`)
        .run(email.message_id,hash,version,status,JSON.stringify(addresses),result?.model||null,result?.tokens_used||0,Date.now());
      if(addresses.length)await require('./customer-address-learning').learnAddressRules(db,email,addresses);
    })().finally(()=>running.delete(key)));
    await running.get(key);
  }
}
module.exports={ensureCustomerAddressFallback,readCachedAddresses};
