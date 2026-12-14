const Database = require('better-sqlite3');
const {createHash} = require('node:crypto');
const {resolveInboundThread} = require('./shopify-agent');
const {conversationEmails} = require('./latest-inbound');
const {auditCustomerMail} = require('./customer-mail-audit');
const quote = value => '"'+value.replaceAll('"','""')+'"';
const normalize = value => String(value||'').trim().toLowerCase();
const has = (db, table) => !!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(table);
const archived = new Set(['ai_drafts','first_mail_summaries','first_mail_translations','customer_mail_facts']);
const caches = new Set(['order_address_snapshot','order_item_sync']);
const movable = new Set(['emails','agent_intents','agent_suggestions','agent_handoffs','agent_mail_runs','conversation_labels',
  'review_feedback','orders','order_item','address_selection','manual_shipping_address','manual_attachment_send',
  'image_order_batch','image_order_resume','memory_outbox','follow_ups','follow_up_jobs','follow_up_manual_holds',
  'refunds','returns','review_requests','refund_receipts','refund_requests','refund_submission_attempts',
  'reshipments','return_approvals','return_requests','service_issue','service_issue_request','service_review',
  'service_record_queue','service_record_sources',...caches]);
const historicalText = new Set(['agent_intents.raw_request','agent_intents.raw_response','agent_intents.intent_detail',
  'agent_suggestions.payload','agent_handoffs.deep_link','memory_outbox.content','memory_outbox.metadata','memory_outbox.namespace']);
const structuredText = new Set(['follow_up_jobs.context','service_record_queue.details']);

function stateFor(db, ids) {
  const schemas=db.prepare("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' AND name NOT LIKE 'shopify_thread_repair%' ORDER BY type,name").all();
  const records={};
  const keys=JSON.stringify(ids);
  for(const table of schemas.filter(s=>s.type==='table')) {
    const columns=db.pragma('table_info('+quote(table.name)+')');
    const text=columns.filter(c=>/TEXT|CHAR|CLOB/i.test(c.type));
    if(!text.length)continue;
    const conditions=text.map(c=>`instr(${quote(c.name)}, ids.value)>0`).join(' OR ');
    const rows=db.prepare(`SELECT * FROM ${quote(table.name)} WHERE EXISTS(SELECT 1 FROM json_each(?) ids WHERE ${conditions})`).all(keys);
    if(rows.length)records[table.name]=rows;
  }
  // Drafts are keyed by message, not conversation. Preserve them in the audit before invalidation.
  const messages=(records.emails||[]).map(e=>e.message_id);
  for(const table of ['reply_drafts','reply_draft_attachments','failed_reply_draft_versions','attachments']) {
    if(!has(db,table))continue;
    const col=table==='attachments'?'email_id':table==='failed_reply_draft_versions'?'incoming_message_id':'message_id';
    records[table]=db.prepare(`SELECT * FROM ${quote(table)} WHERE ${quote(col)} IN (SELECT value FROM json_each(?))`).all(JSON.stringify(messages));
  }
  if(has(db,'image_order_task'))records.image_order_task=db.prepare('SELECT * FROM image_order_task WHERE message_id IN (SELECT value FROM json_each(?))').all(JSON.stringify(messages));
  if(has(db,'manual_attachment_approval'))records.manual_attachment_approval=db.prepare('SELECT * FROM manual_attachment_approval WHERE suggestion_id IN (SELECT value FROM json_each(?))')
    .all(JSON.stringify((records.agent_suggestions||[]).map(s=>s.id)));
  return {schemas,records};
}
const fingerprint = state => createHash('sha256').update(JSON.stringify(state)).digest('hex');

function dependencyProblems(db, state, sources, staleResumes=[]) {
  const issues=[];
  for(const [table,rows] of Object.entries(state.records)) {
    for(const row of rows) {
      const owned=sources.includes(row.conversation_id);
      if(owned && !['conversations',...archived,...movable].includes(table))issues.push('unhandled_table:'+table);
      if(table==='follow_up_jobs' && !['completed','cancelled','canceled','paused'].includes(row.state))issues.push('active_follow_up:'+table);
      if(table==='agent_mail_runs' && ['running','queued','processing','waiting'].includes(row.status))issues.push('active_agent_run:'+table);
      if(table==='memory_outbox' && row.status!=='processed')issues.push('unprocessed_memory:'+table);
      if(['reshipments','refund_requests','return_requests','refund_submission_attempts'].includes(table)&&['submitting','processing','unknown','started'].includes(row.status))issues.push('active_business:'+table);
      if(['image_order_batch','image_order_task','image_order_resume'].includes(table)&&['pending','running','processing','working','retry','retry_wait','queued'].includes(row.status)
        && !(table==='image_order_resume'&&staleResumes.includes(row.id)))issues.push('active_image_work:'+table);
      if(['manual_attachment_send','manual_attachment_approval'].includes(table)&&['reserved','sending'].includes(row.state))issues.push('active_attachment_send:'+table);
      if(['first_mail_summaries','first_mail_translations'].includes(table)&&(row.state==='working'||row.lease_until>Date.now()))issues.push('active_first_mail_job:'+table);
      for(const [column,value] of Object.entries(row)) {
        if(column==='conversation_id'||typeof value!=='string'||!sources.some(id=>value.includes(id)))continue;
        const key=table+'.'+column;
        if(table==='conversations'||archived.has(table)||historicalText.has(key)||structuredText.has(key)||key==='service_record_queue.case_key')continue;
        issues.push('unhandled_reference:'+key);
      }
    }
  }
  return [...new Set(issues)];
}

function planShopifyThreadRepairs(db, {conversationIds}={}) {
  const candidates=db.prepare("SELECT * FROM conversations WHERE conversation_id GLOB 'shopify_review_*' ORDER BY conversation_id").all()
    .filter(c=>!conversationIds||conversationIds.includes(c.conversation_id));
  // serialize includes committed WAL pages, but an in-memory deserialize has no WAL file.
  // Set only the snapshot header's read/write journal versions to rollback mode.
  const image=db.serialize();
  image[18]=1;image[19]=1;
  const shadow=new Database(image);
  const moves=[],blocked=[],waiting=new Map(candidates.map(c=>[c.conversation_id,c]));
  try {
    let progress;
    do {
      progress=false;
      for(const [source,c] of waiting) {
        const mails=conversationEmails(shadow,source), incoming=mails.filter(e=>e.direction==='收');
        if(!incoming.length)continue;
        const first=resolveInboundThread(shadow,{fromAddress:incoming[0].from_email,inReplyTo:incoming[0].in_reply_to,references:incoming[0].references_text});
        if(first.review||!first.cid||first.cid===source||!shadow.prepare('SELECT 1 FROM shopify_messages WHERE conversation_id=?').get(first.cid))continue;
        const target=shadow.prepare('SELECT * FROM conversations WHERE conversation_id=?').get(first.cid);
        if(normalize(c.email)!==normalize(target.email)||mails.some(e=>normalize(e.direction==='收'?e.from_email:e.to_email)!==normalize(c.email)))continue;
        shadow.exec('SAVEPOINT candidate');
        shadow.prepare('UPDATE emails SET conversation_id=? WHERE conversation_id=?').run(first.cid,source);
        const valid=incoming.every(e=>{
          const result=resolveInboundThread(shadow,{fromAddress:e.from_email,inReplyTo:e.in_reply_to,references:e.references_text});
          return !result.review&&result.cid===first.cid;
        });
        if(!valid){shadow.exec('ROLLBACK TO candidate');shadow.exec('RELEASE candidate');continue;}
        shadow.exec('RELEASE candidate');
        moves.push({source,target:first.cid,messageIds:mails.map(e=>e.message_id)});
        waiting.delete(source);progress=true;
      }
    }while(progress);
  } finally {shadow.close();}
  for(const source of waiting.keys())blocked.push({source,reason:'thread_evidence_not_unique_or_verified'});
  const unsafe=new Set();
  for(const target of new Set(moves.map(m=>m.target))) {
    const group=moves.filter(m=>m.target===target),sources=group.map(m=>m.source);
    const groupState=stateFor(db,[target,...sources]);
    const instant=require('./follow-up-context').instant;
    const incoming=(groupState.records.emails||[]).filter(e=>e.direction==='收').sort((a,b)=>instant(a.email_time)-instant(b.email_time));
    const latest=incoming.at(-1);
    const staleResumes=(groupState.records.image_order_resume||[]).filter(r=>{
      const old=incoming.find(e=>e.message_id===(r.target_message_id||r.message_id));
      const batch=(groupState.records.image_order_batch||[]).find(b=>b.message_id===r.message_id);
      return r.status==='pending'&&r.attempts===0&&old&&latest&&instant(old.email_time)<instant(latest.email_time)
        && batch&&batch.status!=='pending'&&!(groupState.records.image_order_task||[]).some(t=>t.message_id===r.message_id&&['pending','processing','retry_wait'].includes(t.status));
    }).map(r=>r.id);
    const problems=dependencyProblems(db,groupState,sources,staleResumes);
    for(const item of (groupState.records.order_item||[]).filter(i=>sources.includes(i.conversation_id)&&i.active)) {
      const twin=(groupState.records.order_item||[]).find(i=>i.conversation_id===target&&i.source===item.source&&i.shop_id===item.shop_id&&i.order_id===item.order_id&&i.source_item_id===item.source_item_id);
      if(twin&&!twin.active)problems.push('inactive_order_snapshot');
      if(twin&&(groupState.records.service_issue||[]).some(i=>i.order_item_id===item.id&&i.is_current))problems.push('duplicate_order_with_live_issue');
    }
    if(problems.length)for(const move of group){unsafe.add(move.source);blocked.push({source:move.source,reason:[...new Set(problems)].join(',')});}
    else if(staleResumes.length)group[0].cancelResumeIds=staleResumes;
  }
  const safeMoves=moves.filter(m=>!unsafe.has(m.source));
  const state=stateFor(db,[...new Set(safeMoves.flatMap(m=>[m.source,m.target]))]);
  const dependencies=Object.entries(state.records).map(([table,rows])=>({table,rows:rows.length}));
  return {version:1,moves:safeMoves,blocked,dependencies,fingerprint:fingerprint(state)};
}

function rewriteContext(value, source, target) {
  if(Array.isArray(value))return value.map(v=>rewriteContext(v,source,target));
  if(value&&typeof value==='object')return Object.fromEntries(Object.entries(value).map(([k,v])=>
    [k,['conversation_id','conversationId'].includes(k)&&v===source?target:rewriteContext(v,source,target)]));
  return value;
}

function moveRows(db,table,source,target) {
  if(archived.has(table)) {
    db.prepare(`DELETE FROM ${quote(table)} WHERE conversation_id=?`).run(source);return;
  }
  if(table==='conversation_labels') {
    db.prepare('INSERT OR IGNORE INTO conversation_labels SELECT ?,label_id FROM conversation_labels WHERE conversation_id=?').run(target,source);
    db.prepare('DELETE FROM conversation_labels WHERE conversation_id=?').run(source);return;
  }
  if(caches.has(table)) {
    const cols=db.pragma('table_info('+quote(table)+')');
    const names=cols.map(c=>quote(c.name)).join(',');
    const values=cols.map(c=>c.name==='conversation_id'?'?':quote(c.name)).join(',');
    db.prepare(`INSERT OR IGNORE INTO ${quote(table)} (${names}) SELECT ${values} FROM ${quote(table)} WHERE conversation_id=?`).run(target,source);
    db.prepare(`DELETE FROM ${quote(table)} WHERE conversation_id=?`).run(source);return;
  }
  if(table==='order_item') {
    for(const item of db.prepare('SELECT * FROM order_item WHERE conversation_id=?').all(source)) {
      const twin=db.prepare('SELECT id FROM order_item WHERE conversation_id=? AND source=? AND shop_id=? AND order_id=? AND source_item_id=?')
        .get(target,item.source,item.shop_id,item.order_id,item.source_item_id);
      if(twin) {
        if(has(db,'service_issue')&&db.prepare('SELECT 1 FROM service_issue WHERE order_item_id=? AND is_current=1').get(item.id))throw Error('duplicate_order_with_live_issue');
        // Keep immutable item IDs for historical snapshots; only the canonical copy remains active.
        db.prepare("UPDATE order_item SET active=0,source_item_id=source_item_id || ':thread-repair:' || id WHERE id=?").run(item.id);
      }
    }
  }
  if(table==='agent_suggestions')db.prepare("UPDATE agent_suggestions SET status='rejected',reject_reason='thread_repaired' WHERE conversation_id=? AND status='pending'").run(source);
  for(const column of ['context','details'])if(structuredText.has(table+'.'+column)) {
    for(const row of db.prepare(`SELECT rowid AS repair_rowid,${quote(column)} AS value FROM ${quote(table)} WHERE conversation_id=?`).all(source)) {
      const rewritten=JSON.stringify(rewriteContext(JSON.parse(row.value||'{}'),source,target));
      db.prepare(`UPDATE ${quote(table)} SET ${quote(column)}=? WHERE rowid=?`).run(rewritten,row.repair_rowid);
    }
  }
  db.prepare(`UPDATE ${quote(table)} SET conversation_id=? WHERE conversation_id=?`).run(target,source);
}

function recomputeConversation(db, target, sources) {
  const original=db.prepare('SELECT * FROM conversations WHERE conversation_id=?').get(target);
  const previous=sources.map(id=>db.prepare('SELECT * FROM conversations WHERE conversation_id=?').get(id));
  const mails=conversationEmails(db,target),last=mails.at(-1),incoming=mails.filter(e=>e.direction==='收');
  const latestIn=incoming.at(-1);
  const sourcesText=[...new Set([original.source,...previous.map(c=>c.source),...incoming.map(e=>e.source)].flatMap(s=>String(s||'').split(',')).filter(Boolean))].join(',');
  const orders=[...new Set([original.order_ids,...previous.map(c=>c.order_ids),...mails.map(e=>e.order_ids)].flatMap(s=>String(s||'').split(',')).filter(Boolean))].join(',');
  const notes=[...new Set([original.notes,...previous.map(c=>c.notes)].filter(Boolean))].join('\n\n');
  const effective=mails.filter(e=>e.direction==='收'||['已发送','sent','',null].includes(e.send_status)).at(-1);
  const status=effective?.direction==='收'?'待回复':effective?'已回复':original.status;
  db.prepare(`UPDATE conversations SET incoming_count=?,outgoing_count=?,status=?,last_update_time=?,last_subject=?,body_text=?,
    source=?,order_ids=?,notes=?,updated_at=datetime('now','+8 hours') WHERE conversation_id=?`)
    .run(incoming.length,mails.length-incoming.length,status,last?.email_time||original.last_update_time,last?.subject||'',
      latestIn?.body_text||original.body_text,sourcesText,orders,notes,target);
  if(db.pragma('table_info(conversations)').some(c=>c.name==='thread_review_reason'))db.prepare("UPDATE conversations SET thread_review_reason='' WHERE conversation_id=?").run(target);
  auditCustomerMail(db,{apply:true,conversationId:target});
}

function applyShopifyThreadRepairs(db, plan) {
  if(plan.version!==1)throw Error('invalid_repair_plan');
  if(!plan.moves.length)return {applied:0};
  return db.transaction(()=>{
    const remaining=plan.moves.filter(m=>db.prepare('SELECT 1 FROM conversations WHERE conversation_id=?').get(m.source));
    if(!remaining.length) {
      if(!has(db,'shopify_thread_repairs')||!plan.moves.every(m=>db.prepare('SELECT 1 FROM shopify_thread_repairs WHERE source_cid=? AND target_cid=?').get(m.source,m.target)))throw Error('stale_repair_plan');
      return {applied:0};
    }
    const ids=[...new Set(plan.moves.flatMap(m=>[m.source,m.target]))];
    const state=stateFor(db,ids);
    if(fingerprint(state)!==plan.fingerprint)throw Error('stale_repair_plan');
    const fresh=planShopifyThreadRepairs(db,{conversationIds:plan.moves.map(m=>m.source)});
    if(JSON.stringify(fresh.moves)!==JSON.stringify(plan.moves)||fresh.blocked.length)throw Error('stale_repair_plan');
    const priorForeignKeys=new Set(db.pragma('foreign_key_check').map(row=>JSON.stringify(row)));
    db.pragma('defer_foreign_keys=ON');
    db.exec(`CREATE TABLE IF NOT EXISTS shopify_thread_repairs(source_cid TEXT PRIMARY KEY,target_cid TEXT NOT NULL,
      snapshot TEXT NOT NULL,plan_fingerprint TEXT NOT NULL,applied_at TEXT NOT NULL DEFAULT(datetime('now','+8 hours')))`);
    // Avoid queuing external ledger writes as a side effect of local repair. Restore exact trigger definitions.
    const triggers=db.prepare("SELECT name,sql FROM sqlite_master WHERE type='trigger' AND name LIKE 'service_record_%'").all();
    for(const trigger of triggers)db.exec('DROP TRIGGER '+quote(trigger.name));
    const groups=new Map();
    for(const move of plan.moves) {
      db.prepare('INSERT INTO shopify_thread_repairs(source_cid,target_cid,snapshot,plan_fingerprint) VALUES(?,?,?,?)')
        .run(move.source,move.target,JSON.stringify(state.records),plan.fingerprint);
      if(move.cancelResumeIds?.length)db.prepare("UPDATE image_order_resume SET status='failed',error_code='thread_repaired_stale_resume' WHERE id IN (SELECT value FROM json_each(?)) AND status='pending' AND attempts=0")
        .run(JSON.stringify(move.cancelResumeIds));
      for(const [table,rows] of Object.entries(state.records)) {
        if(table==='conversations'||!rows.some(r=>r.conversation_id===move.source))continue;
        moveRows(db,table,move.source,move.target);
      }
      if(has(db,'reply_drafts')) {
        db.prepare("UPDATE reply_drafts SET body_zh='',body_en='',suggestion_id=NULL,version=version+1 WHERE message_id IN (SELECT value FROM json_each(?))")
          .run(JSON.stringify(move.messageIds));
        if(has(db,'reply_draft_attachments'))db.prepare('UPDATE reply_draft_attachments SET position=NULL WHERE message_id IN (SELECT value FROM json_each(?))').run(JSON.stringify(move.messageIds));
      }
      if(!groups.has(move.target))groups.set(move.target,[]);
      groups.get(move.target).push(move.source);
    }
    for(const [target,sources] of groups)recomputeConversation(db,target,sources);
    for(const move of plan.moves) {
      for(const table of db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='conversations'").all()) {
        if(db.pragma('table_info('+quote(table.name)+')').some(c=>c.name==='conversation_id')&&
          db.prepare(`SELECT 1 FROM ${quote(table.name)} WHERE conversation_id=? LIMIT 1`).get(move.source))throw Error('remaining_dependency:'+table.name);
      }
      db.prepare('DELETE FROM conversations WHERE conversation_id=?').run(move.source);
    }
    for(const trigger of triggers)db.exec(trigger.sql);
    if(db.pragma('foreign_key_check').some(row=>!priorForeignKeys.has(JSON.stringify(row))))throw Error('repair_foreign_key_violation');
    return {applied:plan.moves.length};
  }).immediate();
}

module.exports={planShopifyThreadRepairs,applyShopifyThreadRepairs};
