const express=require('express');
const crypto=require('crypto');
const path=require('path');
const {readCard,readEvidence,reviewCard}=require('./service-workcard');
const {recordCaseDelivery}=require('./service-step-delivery');
const {createDebugStore}=require('./service-debug');
const {initializeCases,createCase,listProducts}=require('./sandbox-cases');

function createSandboxApp({db,agentUrl='http://127.0.0.1:8301',request=fetch,privateConfig={},manualTests=null}){
 if(!db.prepare("SELECT 1 FROM sqlite_master WHERE name='sandbox_metadata'").get()||
    db.prepare("SELECT value FROM sandbox_metadata WHERE key='mode'").get()?.value!=='isolated_synthetic')throw Error('sandbox_database_required');
 const agent=new URL(agentUrl);if(!['127.0.0.1','localhost'].includes(agent.hostname))throw Error('loopback_agent_required');
 const app=express(),token=crypto.randomBytes(32).toString('hex');let busy=false;
 const debug=createDebugStore(db);
 initializeCases(db);
 app.use((req,res,next)=>{if(!['127.0.0.1','localhost'].includes(req.hostname))return res.status(403).json({error:'loopback_host_required'});next();});
 app.use(express.json({limit:'128kb'})); // 12,000 Unicode characters plus JSON escaping.
 app.use('/api',(req,res,next)=>{if(req.method!=='GET'&&req.get('X-Sandbox-Token')!==token)return res.status(403).json({error:'sandbox_token_required'});next();});
 if(manualTests){
  app.get('/api/sandbox/manuals/catalog',async(req,res)=>{try{res.json(await manualTests.catalog());}catch(_){res.status(503).json({error:'manual_catalog_unavailable'});}});
  app.post('/api/sandbox/manuals/ask',async(req,res)=>{
   try{res.json(await manualTests.ask(req.body));}catch(e){res.status(e.message==='manual_test_busy'?409:400).json({error:e.message});}
  });
  app.use('/api/manual-attachments',require('./manual-attachment-routes').createManualAttachmentRouter(manualTests.attachments));
 }
 const conv=id=>{
  const row=typeof id==='string'&&id.startsWith('sandbox-')&&db.prepare('SELECT * FROM conversations WHERE conversation_id=?').get(id);
  if(!row)throw Error('conversation_not_found');return row;
 };
 const handle=fn=>(req,res)=>{try{fn(req,res);}catch(e){const validation=['invalid_case_title','invalid_message','invalid_order_context','invalid_case_sku','sku_not_found','invalid_case_order'];const known=['conversation_not_found','not_found','reviewer_required','reason_required_or_too_long','version_conflict','draft_stale','knowledge_version_changed','invalid_citation','approval_required','invalid_draft','no_current_issue','step_not_found','issue_not_found'];res.status(validation.includes(e.message)?400:known.includes(e.message)?409:500).json({error:validation.includes(e.message)||known.includes(e.message)?e.message:'sandbox_operation_failed'});}};
 app.get('/',(req,res)=>res.sendFile(path.join(__dirname,'../frontend/service-sandbox.html')));
 for(const file of ['service-sandbox.js','service-sandbox.css','service-debug-view.js','order-items.js','reply-format.js','image-viewer.js','service-workcard.js','manual-workbench.js','manual-workbench.css','manual-attachments.js'])app.get('/assets/'+file,(req,res)=>res.sendFile(path.join(__dirname,'../frontend',file)));
 app.get('/api/sandbox/config',(req,res)=>res.set('Cache-Control','no-store').json({mode:'isolated_synthetic',csrf_token:token,
  model:db.prepare("SELECT value FROM sandbox_metadata WHERE key='model'").get()?.value||'',busy,
  policy_mode:db.prepare("SELECT value FROM sandbox_metadata WHERE key='policy_mode'").get()?.value||'sql',
  scope_version:db.prepare("SELECT value FROM sandbox_metadata WHERE key='scope_version'").get()?.value||'',
  template_priority_enabled:!!db.prepare("SELECT value FROM sandbox_metadata WHERE key='template_manifest_path'").get()?.value,
  memory:JSON.parse(db.prepare("SELECT value FROM sandbox_metadata WHERE key='memory_config'").get()?.value||'{"enabled":false}'),
  feishu_test_configured:!!privateConfig.feishu_test_webhook,feishu_messages_sent:db.prepare("SELECT 1 FROM sqlite_master WHERE name='sandbox_notification'").get()?db.prepare("SELECT count(*) n FROM sandbox_notification WHERE status='sent'").get().n:0,
  email_sending:false,real_orders:false}));
 app.get('/api/sandbox/products',(req,res)=>res.json(listProducts(db)));
 app.post('/api/sandbox/conversations',handle((req,res)=>{if(busy)return res.status(409).json({error:'agent_busy'});res.status(201).json(createCase(db,req.body));}));
 app.get('/api/sandbox/conversations',(req,res)=>res.json(db.prepare(`SELECT c.conversation_id,k.title,
  (SELECT group_concat(DISTINCT sku) FROM order_item o WHERE o.conversation_id=c.conversation_id AND active=1) AS skus
  FROM conversations c LEFT JOIN sandbox_case k ON k.conversation_id=c.conversation_id
  WHERE c.conversation_id LIKE 'sandbox-%' ORDER BY k.created_at DESC,c.conversation_id`).all()));
 app.get('/api/sandbox/conversations/:id',handle((req,res)=>{const c=conv(req.params.id);res.json({conversation_id:c.conversation_id,
  messages:db.prepare('SELECT message_id,direction,subject,body_text,email_time FROM emails WHERE conversation_id=? ORDER BY email_time,message_id').all(c.conversation_id),
  items:db.prepare('SELECT id,sku,product_name,order_id,quantity FROM order_item WHERE conversation_id=? AND active=1').all(c.conversation_id)});}));
 app.post('/api/sandbox/conversations/:id/message',handle((req,res)=>{
  const c=conv(req.params.id);if(busy)return res.status(409).json({error:'agent_busy'});
  const body=typeof req.body?.body==='string'?req.body.body.trim():'';
  if(!body||body.length>12000)throw Error('invalid_message');
  const id='sandbox-in-'+crypto.randomUUID();
  db.prepare(`INSERT INTO emails(message_id,conversation_id,direction,from_email,to_email,subject,body_text,email_time,order_ids)
   VALUES(?,?,'收','synthetic@example.invalid','support@example.invalid','Sandbox customer message',?,?,?)`).run(id,c.conversation_id,body,new Date().toISOString(),c.order_ids);
  res.json({message_id:id});
 }));
 app.get('/api/sandbox/conversations/:id/runs',handle((req,res)=>{conv(req.params.id);res.json({runs:debug.list(req.params.id)});}));
 app.post('/api/sandbox/conversations/:id/run',async(req,res)=>{
  let acquired=false,runId,start;
  try{const c=conv(req.params.id);if(busy)return res.status(409).json({error:'agent_busy'});busy=true;acquired=true;
   runId=debug.start(c.conversation_id);start=performance.now();
   const response=await request(new URL('/run',agent),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({conversation_id:c.conversation_id,regenerate_reply:req.body?.regenerate_reply===true}),signal:AbortSignal.timeout(90000)});
   const value=await response.json();
   debug.finish(runId,response.ok&&value.ok&&!value.error?'success':'error',performance.now()-start,value);
   if(!response.ok)return res.status(502).json({error:'sandbox_agent_failed',run_id:runId});
   const {debug_trace,...publicResult}=value;res.json({...publicResult,run_id:runId});
  }catch(e){if(runId)debug.finish(runId,'error',performance.now()-start,{error:'sandbox_agent_unavailable'});res.status(502).json({error:'sandbox_agent_unavailable',run_id:runId});}finally{if(acquired)busy=false;}
 });
 app.get('/api/conversations/:id/workcard',handle((req,res)=>{conv(req.params.id);res.json(readCard(db,req.params.id));}));
 app.get('/api/conversations/:id/workcard/evidence/:eid',handle((req,res)=>{conv(req.params.id);res.json(readEvidence(db,req.params.id,req.params.eid));}));
 app.post('/api/conversations/:id/workcard/review',handle((req,res)=>{conv(req.params.id);if(busy)return res.status(409).json({error:'agent_busy'});res.json(reviewCard(db,req.params.id,req.body));}));
 app.post('/api/sandbox/conversations/:id/simulate-delivery',handle((req,res)=>{
  const c=conv(req.params.id);if(busy)return res.status(409).json({error:'agent_busy'});
  const value=db.transaction(()=>{
   const card=readCard(db,c.conversation_id);
   if(card.version!==req.body?.expected_version||card.stale||card.requires_regeneration)throw Error('draft_stale');
   if(card.status!=='accepted')throw Error('approval_required');
   const id='sandbox-delivery-'+card.suggestion_id;
   if(db.prepare('SELECT 1 FROM emails WHERE message_id=?').get(id))return {simulated:true,already_recorded:true};
   db.prepare(`INSERT INTO emails(message_id,conversation_id,direction,from_email,to_email,subject,body_text,email_time,send_status,order_ids)
    VALUES(?,?,'发','support@example.invalid',?,'Simulated delivery',?,?,'已发送',?)`).run(id,c.conversation_id,c.email,card.draft,new Date().toISOString(),c.order_ids);
   recordCaseDelivery(db,c.conversation_id,id);
   return {simulated:true,email_sent:false};
  })();res.json(value);
 }));
 return app;
}
if(require.main===module){
 const D=require('better-sqlite3');const db=new D(path.resolve(process.argv[2]),{fileMustExist:true});
 const fs=require('fs');const privateConfig=process.argv[5]&&fs.existsSync(process.argv[5])?JSON.parse(fs.readFileSync(process.argv[5],'utf8')):{};
 const catalogDb=process.env.MANUAL_TEST_CATALOG_DB||path.resolve(__dirname,'../../Agent/after-service.db');
 const manualTests=require('./manual-workbench').createManualWorkbench({catalogDb,cacheRoot:path.join(path.dirname(catalogDb),'manual-attachment-previews')});
 process.once('exit',()=>manualTests.close());
 const port=Number(process.argv[3]||3301);const app=createSandboxApp({db,agentUrl:process.argv[4],privateConfig,manualTests});
 app.listen(port,'127.0.0.1',()=>console.log(JSON.stringify({sandbox_url:'http://127.0.0.1:'+port})));
}
module.exports={createSandboxApp};
