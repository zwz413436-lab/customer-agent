// Repair aliases preserve historical links and external service bindings without rewriting raw evidence.
function canonicalConversationId(db,id) {
  if(!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shopify_thread_repairs'").get())return id;
  const seen=new Set();
  while(!seen.has(id)) {
    seen.add(id);
    const alias=db.prepare('SELECT target_cid FROM shopify_thread_repairs WHERE source_cid=?').get(id);
    if(!alias)return id;
    id=alias.target_cid;
  }
  throw Error('conversation_alias_cycle');
}
module.exports={canonicalConversationId};
