const {createHash}=require('node:crypto');
const {conversationEmails}=require('./latest-inbound');
const {translateFirstMailText}=require('./first-mail-text');
const {appendTranslationToNotes}=require('./shopify-first-translation');

function installFirstMailTranslationSchema(db){
 db.exec(`CREATE TABLE IF NOT EXISTS first_mail_translations(
  conversation_id TEXT PRIMARY KEY REFERENCES conversations(conversation_id) ON DELETE CASCADE,
  source_message_id TEXT NOT NULL,source_hash TEXT NOT NULL,translated_text TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'pending',attempts INTEGER NOT NULL DEFAULT 0,
  next_retry INTEGER NOT NULL DEFAULT 0,lease_until INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',updated_at TEXT NOT NULL DEFAULT (datetime('now')));
  CREATE INDEX IF NOT EXISTS idx_first_mail_translation_hash ON first_mail_translations(source_hash,state);`);
}

function createFirstMailTranslationService({db,translate=translateFirstMailText,broadcast=()=>{},now=()=>Date.now(),startDate='2026-11-25'}){
 installFirstMailTranslationSchema(db);
 const active=new Map();
 function source(cid){
  const form=db.prepare("SELECT id,message,submit_time_clean,submit_time,first_message_translation FROM shopify_messages WHERE conversation_id=? AND trim(message)<>'' ORDER BY id LIMIT 1").get(cid);
  const first=form?{message_id:'<shopify-'+form.id+'contact-05@example.invalid>',body_text:form.message,email_time:form.submit_time_clean||form.submit_time}
   :conversationEmails(db,cid).find(mail=>mail.direction==='收'&&mail.body_text?.trim());
  if(!first)return null;
  // Both legacy slash dates and zone-free timestamps represent Beijing local time.
  let stamp=String(first.email_time||'').trim();
  const legacy=/^(\d{4})\/(\d{1,2})\/(\d{1,2})\s+(\d{1,2}):([\d:]+)$/.exec(stamp);
  if(legacy)stamp=`${legacy[1]}-${legacy[2].padStart(2,'0')}-${legacy[3].padStart(2,'0')}T${legacy[4].padStart(2,'0')}:${legacy[5]}+08:00`;
  else if(/^\d{4}-\d\d-\d\d$/.test(stamp))stamp+='T00:00:00+08:00';
  else if(!/(?:Z|[+-]\d\d:\d\d)$/i.test(stamp))stamp=stamp.replace(' ','T')+'+08:00';
  const timestamp=Date.parse(stamp);
  const day=Number.isFinite(timestamp)?new Date(timestamp+8*3600000).toISOString().slice(0,10):'';
  return {id:first.message_id,text:first.body_text,hash:createHash('sha256').update(first.body_text).digest('hex'),form,day};
 }
 const get=cid=>db.prepare('SELECT * FROM first_mail_translations WHERE conversation_id=?').get(cid);
 function enqueue(cid,input){
  db.prepare(`INSERT INTO first_mail_translations(conversation_id,source_message_id,source_hash) VALUES(?,?,?)
   ON CONFLICT(conversation_id) DO UPDATE SET source_message_id=excluded.source_message_id,source_hash=excluded.source_hash,
    translated_text='',state='pending',attempts=0,next_retry=0,lease_until=0,last_error=''
   WHERE first_mail_translations.source_message_id<>excluded.source_message_id OR first_mail_translations.source_hash<>excluded.source_hash`)
   .run(cid,input.id,input.hash);
 }
 function discover({throughDate}={}){
  const rows=db.prepare(`SELECT conversation_id FROM conversations c WHERE EXISTS
   (SELECT 1 FROM emails e WHERE e.conversation_id=c.conversation_id AND e.direction='收' AND trim(coalesce(e.body_text,''))<>'')
   OR EXISTS(SELECT 1 FROM shopify_messages s WHERE s.conversation_id=c.conversation_id AND trim(coalesce(s.message,''))<>'')`).all();
  db.transaction(()=>{for(const {conversation_id:cid} of rows){const input=source(cid);if(input&&input.day>=startDate&&(!throughDate||input.day<=throughDate))enqueue(cid,input);}})();
  return rows.length;
 }
 async function ensure(cid,{force=false}={}){
  if(active.has(cid))return active.get(cid);
  const input=source(cid);if(!input||input.day<startDate)return false;
  enqueue(cid,input);
  const job=get(cid);
  if(job.state==='done')return true;
  if(job.lease_until>now()||(!force&&job.next_retry>now()))return false;
  const claimed=db.prepare(`UPDATE first_mail_translations SET state='working',lease_until=?,attempts=attempts+1
   WHERE conversation_id=? AND source_hash=? AND lease_until<=? AND state<>'done'`).run(now()+180000,cid,input.hash,now()).changes;
  if(!claimed)return false;
  const work=Promise.resolve().then(async()=>{
   try{
    const cached=input.form?.first_message_translation?.trim() || db.prepare("SELECT translated_text FROM first_mail_translations WHERE source_hash=? AND state='done' LIMIT 1").get(input.hash)?.translated_text;
    const raw=cached || await translate(input.text);
    const translated=typeof raw==='string'?raw.replace(/\r\n?/g,'\n'):raw;
    if(typeof translated!=='string'||!translated.trim())throw Error('empty_translation');
    const current=source(cid);
    if(!current||current.id!==input.id||current.hash!==input.hash)throw Error('source_changed');
    db.transaction(()=>{
     if(input.form){
      db.prepare("UPDATE shopify_messages SET first_message_translation=? WHERE id=? AND coalesce(first_message_translation,'')=''").run(translated.trim(),input.form.id);
      appendTranslationToNotes(db,input.form.id);
     }
     {
      const conv=db.prepare('SELECT notes FROM conversations WHERE conversation_id=?').get(cid);
      const notes=conv.notes||'';
      const merged=notes.replace(/\s+/g,'').includes(translated.replace(/\s+/g,''))?notes:notes.trim()?notes+'\n\n'+translated.trim():translated.trim();
      db.prepare('UPDATE conversations SET notes=?,notes_source_message_id=NULL WHERE conversation_id=?').run(merged,cid);
     }
     db.prepare(`UPDATE first_mail_translations SET translated_text=?,state='done',lease_until=0,next_retry=0,last_error='',updated_at=datetime('now')
      WHERE conversation_id=? AND source_hash=?`).run(translated.trim(),cid,input.hash);
    }).immediate();
    broadcast('first_mail_translated',{conversation_id:cid});
    return true;
   }catch{
    db.prepare(`UPDATE first_mail_translations SET state='failed',lease_until=0,next_retry=?,last_error='translation_failed',updated_at=datetime('now')
     WHERE conversation_id=? AND source_hash=?`).run(now()+Math.min(3600000,60000*Math.max(1,get(cid)?.attempts||1)),cid,input.hash);
    return false;
   }finally{active.delete(cid);}
  });
  active.set(cid,work);return work;
 }
 function status(){
  const rows=db.prepare('SELECT state,count(*) AS count FROM first_mail_translations GROUP BY state').all();
  const counts=Object.fromEntries(rows.map(row=>[row.state,row.count]));
  return {total:rows.reduce((n,row)=>n+row.count,0),done:counts.done||0,remaining:(counts.pending||0)+(counts.failed||0)+(counts.working||0),failed:counts.failed||0,working:counts.working||0};
 }
 async function scan({limit=100,concurrency=4,force=false,throughDate}={}){
  discover({throughDate});
  const jobs=db.prepare(`SELECT t.conversation_id FROM first_mail_translations t JOIN conversations c USING(conversation_id)
   WHERE state<>'done' AND lease_until<=? AND (? OR next_retry<=?) ORDER BY c.last_update_time DESC LIMIT ?`)
   .all(now(),force?1:0,now(),limit);
  let cursor=0,done=0,failed=0;
  await Promise.all(Array.from({length:Math.min(concurrency,jobs.length)},async()=>{
   while(cursor<jobs.length){const row=jobs[cursor++];if(await ensure(row.conversation_id,{force}))done++;else failed++;}
  }));
  return {selected:jobs.length,done,failed,...{status:status()}};
 }
 return {ensure,discover,scan,status,source};
}

function startFirstMailTranslationService(options){
 const service=createFirstMailTranslationService(options);let running,closed=false;
 const run=()=>{if(!closed&&!running)running=service.scan().catch(()=>{}).finally(()=>{running=null;});return running;};
 const startup=setImmediate(run),timer=setInterval(run,15000);timer.unref();
 return {...service,async close(){closed=true;clearImmediate(startup);clearInterval(timer);await running;}};
}
module.exports={installFirstMailTranslationSchema,createFirstMailTranslationService,startFirstMailTranslationService};
