const crypto=require('crypto');
const {readCard}=require('./service-workcard');
function buildTestCard(db,conversationId){
 if(!db.prepare("SELECT 1 FROM sqlite_master WHERE name='sandbox_metadata'").get()||db.prepare("SELECT value FROM sandbox_metadata WHERE key='mode'").get()?.value!=='isolated_synthetic')throw Error('sandbox_database_required');
 if(!/^sandbox-[A-Za-z0-9-]+$/.test(conversationId))throw Error('synthetic_conversation_required');
 const card=readCard(db,conversationId);if(!card.suggestion_id)throw Error('draft_required');
 const skus=db.prepare('SELECT DISTINCT sku FROM order_item WHERE conversation_id=? AND active=1').all(conversationId).map(r=>r.sku).filter(s=>/^[A-Za-z0-9-]+$/.test(s));
 const stages={troubleshooting:'排障中',manual_review:'人工审核',knowledge_reply:'产品咨询',resolved:'故障已解决',clarifying_issue:'待补充问题',clarifying_product:'待确认商品'};
 return {msg_type:'interactive',card:{header:{template:'blue',title:{tag:'plain_text',content:'售后Agent · 合成数据测试工单'}},elements:[
  {tag:'div',fields:[{is_short:true,text:{tag:'lark_md',content:'**测试场景**\n'+conversationId}},
   {is_short:true,text:{tag:'lark_md',content:'**商品**\n'+skus.join('、')}},
   {is_short:true,text:{tag:'lark_md',content:'**处理阶段**\n'+(stages[card.stage]||'待核实')}},
   {is_short:true,text:{tag:'lark_md',content:'**知识引用**\n'+card.evidence.length+'条'}}]},
  {tag:'div',text:{tag:'plain_text',content:'仅验证测试Webhook与结构化工单展示。不包含真实客户邮件、身份或订单信息，不触发退款、补发或客户邮件发送。'}},
  {tag:'note',elements:[{tag:'plain_text',content:'工作台仅测试机可打开：http://127.0.0.1:3301；请在工作台进行审核。'}]}
 ]}};
}
async function sendTest({db,conversationId,webhook,requestId,send=false,request=fetch}){
 const body=buildTestCard(db,conversationId);
 if(!send)return {preview:true,body};
 const url=new URL(webhook);
 if(url.protocol!=='https:'||url.hostname!=='open.feishu.cn'||url.username||url.password||!/^\/open-apis\/bot\/v2\/hook\/[a-f0-9-]+$/i.test(url.pathname)||url.search)throw Error('invalid_test_webhook');
 if(!/^[a-zA-Z0-9-]{1,100}$/.test(requestId||''))throw Error('request_id_required');
 db.exec(`CREATE TABLE IF NOT EXISTS sandbox_notification(request_id TEXT PRIMARY KEY,status TEXT NOT NULL,webhook_hash TEXT NOT NULL,http_status INTEGER,remote_code INTEGER,created_at TEXT DEFAULT (datetime('now')))`);
 const inserted=db.prepare("INSERT OR IGNORE INTO sandbox_notification(request_id,status,webhook_hash) VALUES(?,'pending',?)").run(requestId,crypto.createHash('sha256').update(webhook).digest('hex'));
 if(!inserted.changes)return {already_recorded:true,status:db.prepare('SELECT status FROM sandbox_notification WHERE request_id=?').get(requestId).status};
 try{
  const response=await request(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(10000)});
  const result=await response.json();const code=Number.isInteger(result.code)?result.code:Number.isInteger(result.StatusCode)?result.StatusCode:null;
  const ok=response.ok&&code===0;
  db.prepare('UPDATE sandbox_notification SET status=?,http_status=?,remote_code=? WHERE request_id=?').run(ok?'sent':'failed',response.status,code,requestId);
  return {sent:ok,http_status:response.status,remote_code:code,request_id:requestId};
 }catch(e){db.prepare("UPDATE sandbox_notification SET status='unknown' WHERE request_id=?").run(requestId);return {sent:false,status:'unknown',error_type:e.name,request_id:requestId};}
}
module.exports={buildTestCard,sendTest};
