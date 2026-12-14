const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {execFile}=require('node:child_process');
const {createHash}=require('node:crypto');
const {inferTemplate,validRule}=require('./customer-address-rule-template');
const {customerAddresses,currentMailBody}=require('./customer-addresses');
const {canonicalAddressKey}=require('./address-equivalence');
const suite=['server/customer-addresses.test.js','server/customer-address-reported-form.test.js','server/address-order-assignment.test.js','server/customer-contact.test.js','server/address-resolution.test.js',
 'server/address-equivalence.test.js','server/address-format-matrix.test.js','server/address-flow-gates.test.js',
 'server/order-addresses.test.js','table-manager/mail-address.test.js','server/customer-address-rule-invariants.cjs'];
const root=path.resolve(__dirname,'..');
const queues=new WeakMap();
function install(db){db.exec(`CREATE TABLE IF NOT EXISTS customer_address_rules(
 rule_id TEXT PRIMARY KEY,definition TEXT NOT NULL,status TEXT NOT NULL,
 source_message_id TEXT,report TEXT,created_at INTEGER NOT NULL,validated_at INTEGER)`);}
function readActiveRules(db){
 if(!db.prepare("SELECT 1 FROM sqlite_master WHERE name='customer_address_rules'").get())return [];
 return db.prepare("SELECT rule_id,definition FROM customer_address_rules WHERE status='active' ORDER BY created_at LIMIT 100").all()
   .flatMap(row=>{try{const rule=JSON.parse(row.definition);return validRule(rule)?[{...rule,id:row.rule_id}]:[];}catch{return [];}});
}
async function runRegression(rules){
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'address-rule-regression-'));
 const manifest=path.join(dir,'rules.json');fs.writeFileSync(manifest,JSON.stringify(rules));
 const env={...process.env,CUSTOMER_ADDRESS_RULE_MANIFEST:manifest};
 // A regression started by a unit test must create its own test runner.
 delete env.NODE_TEST_CONTEXT;
 try{
  const corpus_hash=createHash('sha256').update(suite.map(file=>fs.readFileSync(path.join(root,file))).join('')).digest('hex');
  const engine_hash=createHash('sha256').update(['server/customer-addresses.js','server/customer-address-form.js','server/customer-address-order-scope.js','server/customer-address-rule-template.js',
    'server/customer-address-rule-preload.cjs','server/address-resolution.js','table-manager/mail-address.js']
    .map(file=>fs.readFileSync(path.join(root,file))).join('')).digest('hex');
  return await new Promise(resolve=>execFile(process.execPath,['--require',path.join(__dirname,'customer-address-rule-preload.cjs'),
    '--test','--test-concurrency=1',...suite],{cwd:root,env,
      windowsHide:true,timeout:20000,maxBuffer:1024*1024},(error,stdout)=>{
    const count=key=>Number(new RegExp('^# '+key+' (\\d+)$','m').exec(stdout||'')?.[1]||0);
    const report={ok:!error&&count('tests')>0&&count('tests')===count('pass')&&!count('fail')&&!count('skipped')&&!count('cancelled'),
      total:count('tests'),passed:count('pass'),failed:count('fail'),skipped:count('skipped'),cancelled:count('cancelled'),
      reason:error?'regression_failed':null,
      corpus_hash,engine_hash};
    if(!report.ok&&!report.reason)report.reason='incomplete_regression';
    resolve(report);
  }));
 }finally{fs.rmSync(dir,{recursive:true,force:true});}
}
function replay(rule,email,addresses){
 const actual=customerAddresses([email],{learnedRules:[rule]});
 if(!addresses.every(a=>actual.some(b=>canonicalAddressKey(a)===canonicalAddressKey(b))))return false;
 // Vary all address data so passing cannot merely memorize this customer's mail.
 const sample={address1:`804 Another ${rule.street_suffix}`,address2:'Unit 7',city:'Boston',region:'MA',postcode:'02110'};
 if(rule.country==='CA')Object.assign(sample,{city:'Toronto',region:'ON',postcode:'M5V 2T6'});
 const body=rule.order.map((key,i)=>(i?rule.gaps[i-1]:'')+sample[key]).join('');
 const [value]=customerAddresses([{direction:'收',message_id:'generated',body_text:'My shipping address is '+body}],{learnedRules:[rule]});
 return Boolean(value&&value.address1.toUpperCase()===sample.address1.toUpperCase()&&value.city===sample.city&&value.postcode===sample.postcode);
}
async function learn(db,email,addresses,{regress=runRegression}={}){
 install(db);
 for(const address of addresses.slice(0,3)){
  const source_body_hash=createHash('sha256').update(email.body_text).digest('hex');
  const rule=inferTemplate(currentMailBody(email.body_text),address);
  if(!rule){
    const id=createHash('sha256').update(JSON.stringify(['unsupported',source_body_hash,canonicalAddressKey(address)])).digest('hex');
    db.prepare("INSERT OR IGNORE INTO customer_address_rules VALUES(?,?,'rejected',?,?,?,?)")
      .run(id,JSON.stringify({version:1,unsupported:true}),email.message_id,
        JSON.stringify({ok:false,reason:'template_not_representable',source_body_hash}),Date.now(),Date.now());
    continue;
  }
  const definition=JSON.stringify(rule),id=createHash('sha256').update(definition).digest('hex');
  const existing=db.prepare('SELECT status FROM customer_address_rules WHERE rule_id=?').get(id);
  if(existing&&existing.status!=='pending')continue;
  db.prepare("INSERT OR IGNORE INTO customer_address_rules VALUES(?,?,'pending',?,NULL,?,NULL)").run(id,definition,email.message_id,Date.now());
  let report={ok:false,reason:'source_or_variant_replay_failed'};
  const active=readActiveRules(db);
  if(active.length>=100)report={ok:false,reason:'active_rule_limit'};
  else if(replay(rule,email,[address])){
   try{report=await regress([...active,rule]);}catch{report={ok:false,reason:'regression_unavailable'};}
  }
  const accepted=report.ok===true&&report.passed>0&&!report.failed;
  report.source_body_hash=source_body_hash;
  db.prepare('UPDATE customer_address_rules SET status=?,report=?,validated_at=? WHERE rule_id=? AND status=?')
    .run(accepted?'active':'rejected',JSON.stringify(report),Date.now(),id,'pending');
 }
}
async function learnAddressRules(db,email,addresses,options){
 const previous=queues.get(db)||Promise.resolve();
 const next=previous.catch(()=>{}).then(()=>learn(db,email,addresses,options));queues.set(db,next);
 try{await next;}finally{if(queues.get(db)===next)queues.delete(db);}
}
module.exports={learnAddressRules,readActiveRules,runRegression};
