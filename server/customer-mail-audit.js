const { extractOrderIds } = require('./order-id');
const { currentMailBody, customerAddresses } = require('./customer-addresses');
const { customerContact } = require('./customer-contact');
const { canonicalAddressKey } = require('./address-equivalence');
const split = value => [...new Set(String(value || '').split(/[,，\s]+/).filter(Boolean).map(id=>id.toUpperCase()))];
const append = (old, additions) => {
  const existing = split(old), missing = additions.filter(id => !existing.includes(id));
  return missing.length ? [String(old||'').trim(), ...new Set(missing)].filter(Boolean).join(',') : String(old || '');
};
const hasCache = db => Boolean(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='customer_mail_facts'").get());
const keyName = value => value.toLowerCase().replace(/\s+/g,' ');
const keyPhone = value => {
  const [base,extension=''] = value.split(/\s*(?:extension|ext\.?|x|#)\s*/i);
  const digits = base.replace(/\D/g,'');
  return `${digits.length===11&&digits[0]==='1'?digits.slice(1):digits}|${extension}`;
};

function installCustomerMailFactsSchema(db) {
  db.exec(`CREATE TABLE IF NOT EXISTS customer_mail_facts (
    conversation_id TEXT PRIMARY KEY,payload TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now','+8 hours')))`);
}

function readCustomerMailFacts(db, conversationId) {
  if (!hasCache(db)) return null;
  const row = db.prepare('SELECT payload FROM customer_mail_facts WHERE conversation_id=?').get(conversationId);
  if (!row) return null;
  try { return JSON.parse(row.payload); } catch { return null; }
}

function aggregateContact(sources) {
  const strong = sources.filter(item => item.names.length && ['label','address_block'].includes(item.evidence.name));
  const introductions = sources.filter(item => item.names.length && item.evidence.name==='self_introduction');
  const ambiguous = sources.filter(item => item.conflicts.includes('name'));
  const nameSources = strong.length || ambiguous.length ? [...strong,...ambiguous] : introductions.length ? introductions : sources;
  const names = new Map(), phones = new Map();
  for (const source of nameSources) for (const name of source.names) if (!names.has(keyName(name))) names.set(keyName(name),name);
  for (const source of sources) for (const phone of source.phones) if (!phones.has(keyPhone(phone))) phones.set(keyPhone(phone),phone);
  const conflicts = [];
  if (names.size>1) conflicts.push('name');
  if (phones.size>1) conflicts.push('phone');
  return {receiver:names.size===1?[...names.values()][0]:null,phone:phones.size===1?[...phones.values()][0]:null,
    names:[...names.values()],phones:[...phones.values()],conflicts,sources};
}

function getOrderContact(facts,order) {
  return facts?.contact_by_order?.[String(order||'').toUpperCase()]||null;
}

function buildConversationFacts(conversation, emails) {
  const orders = new Map(split(conversation.order_ids).map(order_id => [order_id, {order_id,source_message_ids:[]}]));
  for (const email of emails) for (const id of split(email.order_ids)) {
    if (!orders.has(id)) orders.set(id,{order_id:id,source_message_ids:[]});
    orders.get(id).source_message_ids.push(email.message_id);
  }
  const sources = [], address_candidates = [];
  for (const email of emails) {
    if (email.direction !== '收') continue;
    const parsed = customerAddresses([email]);
    const contact = customerContact(email,{address:parsed.length===1?parsed[0]:undefined,knownName:conversation.customer_name});
    if (contact.names.length || contact.phones.length) sources.push({message_id:email.message_id,order_ids:split(email.order_ids),...contact});
    for (const address of parsed) {
      const own = split(email.order_ids);
      const assignment = own.length===1 ? 'explicit' : own.length===0 && orders.size===1 ? 'single_conversation' : 'ambiguous';
      const order_ids = assignment==='explicit' ? own : assignment==='single_conversation' ? [...orders.keys()] : [];
      address_candidates.push({...address,order_ids,order_assignment:assignment,
        possible_order_ids:own.length?own:[...orders.keys()],
        contact:customerContact(email,{address,knownName:conversation.customer_name})});
    }
  }
  const contact=aggregateContact(sources), conflicts=[...contact.conflicts];
  const contact_by_order=Object.fromEntries([...orders.keys()].map(order=>[order,aggregateContact(sources.filter(source=>
    source.order_ids.length===1?source.order_ids[0]===order:!source.order_ids.length&&orders.size===1))]));
  if (address_candidates.some(candidate=>candidate.order_assignment==='ambiguous')) conflicts.push('address_order');
  return {version:1,conversation_id:conversation.conversation_id,
    orders:[...orders.values()],
    contact,contact_by_order,address_candidates,conflicts};
}

function missingCustomerName(emails) {
  const names = new Map();
  for (const email of emails) {
    if (email.direction!=='收') continue;
    const metadata = customerContact({...email,body_text:''});
    const body = customerContact({...email,customer_name:''});
    const name = metadata.receiver || (body.evidence.name==='self_introduction'?body.receiver:null);
    if (name) names.set(keyName(name),name);
  }
  return names.size===1?[...names.values()][0]:null;
}

/** Dryrun by default; apply appends orders, fills absent names and refreshes facts atomically. */
function auditCustomerMail(db,{apply=false,conversationId=null}={}) {
  const run = () => {
    const conversations = conversationId ? db.prepare('SELECT * FROM conversations WHERE conversation_id=?').all(conversationId) : db.prepare('SELECT * FROM conversations ORDER BY conversation_id').all();
    const emailColumns=new Set(db.prepare('PRAGMA table_info(emails)').all().map(column=>column.name));
    const directFirstMessages = new Set();
    const formDisplays = new Map();
    if (db.pragma('table_info(shopify_messages)').some(column => column.name === 'submission_id')) {
      const query = 'SELECT id,conversation_id,display_number FROM shopify_messages WHERE submission_id IS NOT NULL';
      const forms = conversationId ? db.prepare(query+' AND conversation_id=?').all(conversationId) : db.prepare(query).all();
      for (const form of forms) {
        directFirstMessages.add('<shopify-' + form.id + 'contact-05@example.invalid>');
        formDisplays.set(form.conversation_id,form.display_number);
      }
    }
    const conversationColumns=new Set(db.prepare('PRAGMA table_info(conversations)').all().map(column=>column.name));
    const emails = !emailColumns.size?[]:conversationId ? db.prepare('SELECT * FROM emails WHERE conversation_id=?').all(conversationId) : db.prepare('SELECT * FROM emails').all();
    emails.sort((a,b)=>String(a.email_time||'').localeCompare(String(b.email_time||''))||String(a.message_id).localeCompare(String(b.message_id)));
    const grouped = new Map();
    for (const email of emails) {
      if (!grouped.has(email.conversation_id)) grouped.set(email.conversation_id,[]);
      grouped.get(email.conversation_id).push(email);
    }
    const report = {applied:apply,emails_scanned:emails.length,inbound_scanned:emails.filter(email=>email.direction==='收').length,conversations_scanned:conversations.length,
      email_order_updates:0,conversation_order_updates:0,customer_name_updates:0,fact_updates:0,
      conversations_with_name:0,conversations_with_phone:0,address_candidates:0,unique_physical_addresses:0,
      conversations_with_single_physical_address:0,conversations_with_multiple_physical_addresses:0,
      name_conflicts:0,phone_conflicts:0,address_order_conflicts:0,changes:0};
    const cached = hasCache(db);
    if (apply) installCustomerMailFactsSchema(db);
    const getCache = cached?db.prepare('SELECT payload FROM customer_mail_facts WHERE conversation_id=?'):null;
    for (const original of conversations) {
      const conversation = {...original};
      const rows = (grouped.get(conversation.conversation_id)||[]).map(email=>({...email}));
      for (const email of rows) {
        if(email.direction!=='收' || directFirstMessages.has(email.message_id))continue;
        const text = currentMailBody(email.body_text);
        const found = formDisplays.has(conversation.conversation_id)
          ? split(require('./shopify-form-orders').directFormOrders(formDisplays.get(conversation.conversation_id), email.subject, text))
          : extractOrderIds(`${email.subject||''}\n${text}`);
        const orders = append(email.order_ids,found);
        if (orders!==String(email.order_ids||'')) {
          report.email_order_updates++;
          if (apply&&emailColumns.has('order_ids')) db.prepare('UPDATE emails SET order_ids=? WHERE message_id=?').run(orders,email.message_id);
          email.order_ids=orders;
        }
      }
      const orders = append(conversation.order_ids,rows.flatMap(email=>split(email.order_ids)));
      if (orders!==String(conversation.order_ids||'')) {
        report.conversation_order_updates++;
        if (apply&&conversationColumns.has('order_ids')) db.prepare('UPDATE conversations SET order_ids=? WHERE conversation_id=?').run(orders,conversation.conversation_id);
        conversation.order_ids=orders;
      }
      if (conversationColumns.has('customer_name')&&!String(conversation.customer_name||'').trim()) {
        const name = missingCustomerName(rows);
        if (name) {
          report.customer_name_updates++;
          if (apply) db.prepare('UPDATE conversations SET customer_name=? WHERE conversation_id=?').run(name,conversation.conversation_id);
          conversation.customer_name=name;
        }
      }
      const facts = buildConversationFacts(conversation,rows), payload=JSON.stringify(facts);
      if (getCache?.get(conversation.conversation_id)?.payload!==payload) {
        report.fact_updates++;
        if (apply) db.prepare(`INSERT INTO customer_mail_facts(conversation_id,payload) VALUES(?,?)
          ON CONFLICT(conversation_id) DO UPDATE SET payload=excluded.payload,updated_at=datetime('now','+8 hours')`).run(conversation.conversation_id,payload);
      }
      if (facts.contact.receiver) report.conversations_with_name++;
      if (facts.contact.phone) report.conversations_with_phone++;
      report.address_candidates+=facts.address_candidates.length;
      const physical=new Map();
      for(const address of facts.address_candidates) {
        const key=canonicalAddressKey(address);
        for(const order of address.order_ids) {
          if(!physical.has(order))physical.set(order,new Set());
          physical.get(order).add(key);
        }
      }
      const sizes=[...physical.values()].map(set=>set.size);
      report.unique_physical_addresses+=sizes.reduce((sum,size)=>sum+size,0);
      if(sizes.some(size=>size>1))report.conversations_with_multiple_physical_addresses++;
      else if(sizes.some(size=>size===1))report.conversations_with_single_physical_address++;
      for (const [conflict,field] of [['name','name_conflicts'],['phone','phone_conflicts'],['address_order','address_order_conflicts']]) if (facts.conflicts.includes(conflict)) report[field]++;
    }
    report.changes=report.email_order_updates+report.conversation_order_updates+report.customer_name_updates+report.fact_updates;
    return report;
  };
  return apply ? db.transaction(run)() : run();
}

module.exports={installCustomerMailFactsSchema,readCustomerMailFacts,buildConversationFacts,auditCustomerMail,getOrderContact};
