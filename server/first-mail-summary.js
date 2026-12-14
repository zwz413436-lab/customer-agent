const {createFirstMailTranslationService}=require('./first-mail-translation');
const {summarizeFirstMail,MODEL,PROMPT_VERSION}=require('./local-first-mail-summary');
const {summaryNotes}=require('../frontend/first-mail-notes');

function installFirstMailSummarySchema(db){
 db.exec(`CREATE TABLE IF NOT EXISTS first_mail_summaries(
  conversation_id TEXT PRIMARY KEY REFERENCES conversations(conversation_id) ON DELETE CASCADE,
  source_message_id TEXT NOT NULL,source_hash TEXT NOT NULL,summary_text TEXT NOT NULL DEFAULT '',
  previous_summary TEXT NOT NULL DEFAULT '',evidence_quotes TEXT NOT NULL DEFAULT '[]',model TEXT NOT NULL,prompt_version TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending',attempts INTEGER NOT NULL DEFAULT 0,next_retry INTEGER NOT NULL DEFAULT 0,
  lease_until INTEGER NOT NULL DEFAULT 0,last_error TEXT NOT NULL DEFAULT '',notes_before TEXT,
  updated_at TEXT NOT NULL DEFAULT(datetime('now')));`);
}
function createFirstMailSummaryService({db,summarize=summarizeFirstMail,broadcast=()=>{},now=()=>Date.now(),startDate='2026-11-25',model=process.env.FIRST_MAIL_SUMMARY_MODEL||process.env.INTENT_LOCAL_COMPACT_MODEL||MODEL}={}){
 installFirstMailSummarySchema(db);
 const {source}=createFirstMailTranslationService({db,startDate});
 const active=new Map(),get=cid=>db.prepare('SELECT * FROM first_mail_summaries WHERE conversation_id=?').get(cid);
 function enqueue(cid,input){
  db.prepare(`INSERT INTO first_mail_summaries(conversation_id,source_message_id,source_hash,model,prompt_version) VALUES(?,?,?,?,?)
   ON CONFLICT(conversation_id) DO UPDATE SET source_message_id=excluded.source_message_id,source_hash=excluded.source_hash,
    previous_summary=CASE WHEN summary_text<>'' THEN summary_text ELSE previous_summary END,summary_text='',state='pending',attempts=0,next_retry=0,lease_until=0,
    model=excluded.model,prompt_version=excluded.prompt_version
   WHERE first_mail_summaries.source_hash<>excluded.source_hash OR first_mail_summaries.source_message_id<>excluded.source_message_id
    OR first_mail_summaries.model<>excluded.model OR first_mail_summaries.prompt_version<>excluded.prompt_version`)
   .run(cid,input.id,input.hash,model,PROMPT_VERSION);
 }
 function discover({throughDate}={}){
  const rows=db.prepare(`SELECT conversation_id FROM conversations c WHERE EXISTS(SELECT 1 FROM emails e WHERE e.conversation_id=c.conversation_id AND e.direction='收')
    OR EXISTS(SELECT 1 FROM shopify_messages s WHERE s.conversation_id=c.conversation_id)`).all();
  db.transaction(()=>{for(const row of rows){const input=source(row.conversation_id);if(input&&input.day>=startDate&&(!throughDate||input.day<=throughDate))enqueue(row.conversation_id,input);}})();
 }
 async function ensure(cid,{force=false}={}){
  if(active.has(cid))return active.get(cid);
  const input=source(cid);if(!input||input.day<startDate)return false;
  enqueue(cid,input);const job=get(cid);if(job.state==='done')return true;
  if(job.lease_until>now()||(!force&&job.next_retry>now()))return false;
  if(!db.prepare("UPDATE first_mail_summaries SET state='working',lease_until=?,attempts=attempts+1 WHERE conversation_id=? AND lease_until<=? AND state<>'done'").run(now()+240000,cid,now()).changes)return false;
  const work=Promise.resolve().then(async()=>{
   try{
    const result=await summarize(input.text,{model});
    const compact=value=>String(value).replace(/\s+/g,' ').trim();
    if(typeof result.summary!=='string'||!/[\u3400-\u9fff]/.test(result.summary)||result.summary.length>280||
      !Array.isArray(result.evidence_quotes)||!result.evidence_quotes.length||result.evidence_quotes.some(q=>typeof q!=='string'||!q.trim()||!compact(input.text).includes(compact(q))))throw Error('invalid_summary_evidence');
    const fresh=source(cid);if(!fresh||fresh.id!==input.id||fresh.hash!==input.hash)throw Error('source_changed');
    db.transaction(()=>{
     const conv=db.prepare('SELECT notes FROM conversations WHERE conversation_id=?').get(cid);
     const full=db.prepare('SELECT translated_text FROM first_mail_translations WHERE conversation_id=?').get(cid)?.translated_text;
     const form=input.form?db.prepare('SELECT notes,first_message_translation FROM shopify_messages WHERE id=?').get(input.form.id):null;
     const generated=[full,form?.first_message_translation,job.previous_summary].filter(Boolean);
     const notes=summaryNotes(conv.notes,result.summary,generated);
     db.prepare('UPDATE conversations SET notes=?,notes_source_message_id=NULL WHERE conversation_id=?').run(notes,cid);
     if(form)db.prepare('UPDATE shopify_messages SET notes=?,first_translation_noted=1 WHERE id=?').run(summaryNotes(form.notes,result.summary,generated),input.form.id);
     db.prepare(`UPDATE first_mail_summaries SET summary_text=?,evidence_quotes=?,state='done',next_retry=0,lease_until=0,last_error='',
      notes_before=coalesce(notes_before,?),updated_at=datetime('now') WHERE conversation_id=? AND source_hash=?`)
      .run(result.summary.trim(),JSON.stringify(result.evidence_quotes),conv.notes,cid,input.hash);
    }).immediate();
    broadcast('first_mail_summarized',{conversation_id:cid});return true;
   }catch(error){
    const code=['invalid_summary_evidence','source_changed','local_summary_invalid','local_model_endpoint_required','summary_input_invalid'].includes(error.message)?error.message:'local_summary_unavailable';
    db.prepare("UPDATE first_mail_summaries SET state='failed',lease_until=0,next_retry=?,last_error=? WHERE conversation_id=? AND source_hash=?")
     .run(now()+Math.min(3600000,60000*Math.max(1,get(cid)?.attempts||1)),code,cid,input.hash);return false;
   }finally{active.delete(cid);}
  });active.set(cid,work);return work;
 }
 function status(){const rows=db.prepare('SELECT state,count(*) AS count FROM first_mail_summaries GROUP BY state').all();const counts=Object.fromEntries(rows.map(r=>[r.state,r.count]));return {total:rows.reduce((n,r)=>n+r.count,0),done:counts.done||0,remaining:(counts.pending||0)+(counts.failed||0)+(counts.working||0),failed:counts.failed||0};}
 async function scan({limit=30,force=false,throughDate}={}){
  discover({throughDate});
  const rows=db.prepare("SELECT conversation_id FROM first_mail_summaries WHERE state<>'done' AND lease_until<=? AND (? OR next_retry<=?) ORDER BY updated_at DESC LIMIT ?").all(now(),force?1:0,now(),limit);
  let done=0,failed=0;for(const row of rows){if(await ensure(row.conversation_id,{force}))done++;else failed++;}
  return {selected:rows.length,done,failed,status:status()};
 }
 return {ensure,discover,scan,status};
}
function startFirstMailSummaryService(options){
 const service=createFirstMailSummaryService(options);let running,closed=false;
 const run=()=>{if(!closed&&!running)running=service.scan().catch(()=>{}).finally(()=>{running=null;});return running;};
 const startup=setImmediate(run),timer=setInterval(run,15000);timer.unref();
 return {...service,async close(){closed=true;clearImmediate(startup);clearInterval(timer);await running;}};
}
module.exports={installFirstMailSummarySchema,createFirstMailSummaryService,startFirstMailSummaryService};
