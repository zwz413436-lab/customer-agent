const {createHash}=require('node:crypto');
const {Router}=require('express');

function createReplyTranslationRouter({db,translate=text=>require('./translation-fallback').translateWithFallback(text)}) {
 db.exec(`CREATE TABLE IF NOT EXISTS reply_translations (
  message_id TEXT NOT NULL REFERENCES emails(message_id) ON DELETE CASCADE,
  mode TEXT NOT NULL,source_hash TEXT NOT NULL,source_text TEXT NOT NULL,
  translated_text TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 1,updated_at TEXT NOT NULL,
  PRIMARY KEY(message_id,mode,source_hash));`);
 const incoming=db.prepare("SELECT 1 FROM emails WHERE message_id=? AND conversation_id=? AND direction='收'");
 const read=db.prepare('SELECT * FROM reply_translations WHERE message_id=? AND mode=? AND source_hash=?');
 const insert=db.prepare(`INSERT OR IGNORE INTO reply_translations(message_id,mode,source_hash,source_text,translated_text,updated_at)
   VALUES(?,?,?,?,?,?)`);
 const update=db.prepare(`UPDATE reply_translations SET translated_text=?,revision=revision+1,updated_at=?
   WHERE message_id=? AND mode=? AND source_hash=? AND revision=?`);
 const router=Router({mergeParams:true}),pending=new Map();
 router.use((req,res,next)=>{
  res.set('Cache-Control','no-store');
  if(!incoming.get(req.params.messageId,req.params.conversationId))return res.status(404).json({error:'incoming_message_not_found'});
  const text=req.body?.text,mode=req.body?.mode??'ai';
  if(typeof text!=='string'||!text.trim()||text.length>100000||!['ai','template'].includes(mode))
   return res.status(400).json({error:'invalid_translation_input'});
  req.translation={text:text.trim(),mode,hash:createHash('sha256').update(text.trim()).digest('hex')};next();
 });
 const result=row=>({translated:row.translated_text,saved:true});
 router.post('/',async(req,res)=>{
  const {text,mode,hash}=req.translation,keys=[req.params.messageId,mode,hash];
  try {
   const previous=read.get(...keys);
   if(previous&&req.body.refresh!==true)return res.json(result(previous));
   const key=JSON.stringify(keys);
   if(!pending.has(key))pending.set(key,(async()=>{
    const translated=await translate(text);
    if(typeof translated!=='string'||!translated.trim())throw Error('empty_translation');
    const date=new Date().toISOString();
    if(previous)update.run(translated.trim(),date,...keys,previous.revision);
    else insert.run(...keys,text,translated.trim(),date);
    return read.get(...keys);
   })());
   const work=pending.get(key);
   try{res.json(result(await work));}finally{if(pending.get(key)===work)pending.delete(key);}
  } catch {res.status(502).json({error:'reply_translation_unavailable'});}
 });
 router.put('/',(req,res)=>{
  const translated=req.body.translated;
  if(typeof translated!=='string'||!translated.trim()||translated.length>100000)
   return res.status(400).json({error:'invalid_translation_input'});
  const {text,mode,hash}=req.translation,keys=[req.params.messageId,mode,hash];
  try{
   db.transaction(()=>{const previous=read.get(...keys),date=new Date().toISOString();
    if(previous)update.run(translated.trim(),date,...keys,previous.revision);
    else insert.run(...keys,text,translated.trim(),date);
   })();
   res.json(result(read.get(...keys)));
  }catch{res.status(503).json({error:'reply_translation_save_failed'});}
 });
 return router;
}
module.exports={createReplyTranslationRouter};
