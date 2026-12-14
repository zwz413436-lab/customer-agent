const express = require('express');
const {isSingleMailbox} = require('./customer-name');
const {createHash, timingSafeEqual} = require('node:crypto');
const {prepareShopifyConversation} = require('./shopify-agent');
const {directFormOrders, comparableNumber} = require('./shopify-form-orders');

class IntakeError extends Error {
  constructor(status, code) {
    super(code);
    this.status = status;
  }
}

function object(value, field) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new IntakeError(422, 'invalid_' + field);
  return value;
}

function field(value, name, max, required = false) {
  if (value == null) value = '';
  if (typeof value !== 'string' || value.length > max || /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(value) ||
      (name !== 'message' && /[\r\n\t]/.test(value))) throw new IntakeError(422, 'invalid_' + name);
  const trimmed = value.trim();
  if (required && !trimmed) throw new IntakeError(422, 'invalid_' + name);
  return name === 'message' ? value : trimmed;
}

function submittedTime(value) {
  const raw = field(value, 'submitted_at', 40, true);
  const match = /^(\d{4}-\d\d-\d\d)T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/.exec(raw);
  const date = new Date(raw);
  const day = match && new Date(match[1] + 'T00:00:00Z');
  if (!day || !Number.isFinite(+date) || !Number.isFinite(+day) || day.toISOString().slice(0,10) !== match[1]) {
    throw new IntakeError(422, 'invalid_submitted_at');
  }
  return date.toISOString();
}

function attachment(value) {
  object(value, 'attachment');
  const file_id = field(value.file_id, 'file_id', 255);
  const url = field(value.url, 'url', 4096);
  if (!file_id && !url) throw new IntakeError(422, 'missing_attachment_reference');
  if (url) {
    const parsed = URL.canParse(url) && new URL(url);
    if (!parsed || parsed.protocol !== 'https:' || parsed.hostname !== 'cdn.shopify.com' ||
        parsed.port || parsed.username || parsed.password || /[\s\\<>"']/.test(url)) throw new IntakeError(422, 'invalid_url');
  }
  return {file_id, url, filename:field(value.filename, 'filename', 255), mime_type:field(value.mime_type, 'mime_type', 128)};
}

function parseSubmission(body, env) {
  object(body, 'submission');
  const shop = field(body.shop, 'shop', 255, true).toLowerCase();
  const form_id = field(body.form_id, 'form_id', 255, true);
  if (shop !== env.SHOPIFY_FORMS_SHOP.trim().toLowerCase() || form_id !== env.SHOPIFY_FORMS_FORM_ID.trim()) {
    throw new IntakeError(403, 'source_denied');
  }
  const customer = object(body.customer, 'customer');
  const email = field(customer.email, 'email', 254, true);
  if (!isSingleMailbox(email)) throw new IntakeError(422, 'invalid_email');
  const files = body.attachments === undefined ? [] : body.attachments;
  if (!Array.isArray(files) || files.length > 16) throw new IntakeError(422, 'invalid_attachments');
  return {
    shop, form_id, submission_id:field(body.submission_id, 'submission_id', 255, true),
    submitted_at:submittedTime(body.submitted_at), name:field(customer.name, 'name', 255), email,
    display_number:field(body.display_number, 'display_number', 128),
    order_number:field(body.order_number, 'order_number', 255), message:field(body.message, 'message', 16000, true),
    attachments:files.map(attachment)
  };
}

function digest(value) {
  return createHash('sha256').update(value).digest();
}

function fingerprint(data) {
  const attachments = data.attachments.map(file => ({
    ...file, url:file.file_id ? '' : new URL(file.url).pathname
  }));
  return digest(JSON.stringify({...data, attachments})).toString('hex');
}

function refreshAttachmentUrls(db, id, attachments) {
  const update = db.prepare('UPDATE shopify_form_attachments SET url=? WHERE shopify_message_id=? AND ordinal=? AND COALESCE(url, ?)<>?');
  let changed = false;
  attachments.forEach((file,index) => {
    if (file.url && update.run(file.url,id,index,'',file.url).changes) changed = true;
  });
  if (changed) {
    const first = db.prepare("SELECT url FROM shopify_form_attachments WHERE shopify_message_id=? AND url<>'' ORDER BY ordinal LIMIT 1").get(id);
    db.prepare('UPDATE shopify_messages SET file_upload=? WHERE id=?').run(first.url, id);
  }
}

function receive(db, data) {
  const hash = fingerprint(data);
  const existing = db.prepare('SELECT id, payload_hash, conversation_id FROM shopify_messages WHERE shop_id=? AND submission_id=?')
    .get(data.shop, data.submission_id);
  let id, cid;
  if (existing) {
    if (existing.payload_hash !== hash) throw new IntakeError(409, 'submission_conflict');
    id = existing.id;
    cid = existing.conversation_id;
    refreshAttachmentUrls(db, id, data.attachments);
  } else {
    const localTime = new Date(Date.parse(data.submitted_at) + 8 * 3600000).toISOString().slice(0,19).replace('T', ' ');
    const orderNumber = comparableNumber(data.order_number) === comparableNumber(data.display_number) ? '' : data.order_number;
    const orders = directFormOrders(data.display_number,orderNumber,data.message);
    const result = db.prepare(
      'INSERT INTO shopify_messages (shop_id,form_id,submission_id,payload_hash,submit_time,submit_time_clean,' +
      'full_name,email,display_number,order_number,clean_order_number,message,file_upload) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)'
    ).run(data.shop,data.form_id,data.submission_id,hash,data.submitted_at,localTime,data.name,data.email,
      data.display_number,orderNumber,orders,data.message,data.attachments.find(file => file.url)?.url || '');
    id = result.lastInsertRowid;
    if (db.prepare('SELECT 1 FROM conversations WHERE conversation_id=?').get('shopify_' + id)) {
      throw new Error('conversation_id_in_use');
    }
    const insertFile = db.prepare('INSERT INTO shopify_form_attachments (shopify_message_id,ordinal,file_id,url,filename,mime_type) VALUES (?,?,?,?,?,?)');
    data.attachments.forEach((file,index) => insertFile.run(id,index,file.file_id,file.url,file.filename,file.mime_type));
    cid = prepareShopifyConversation(db,id,localTime);
  }
  const inbound = db.prepare("SELECT message_id FROM emails WHERE conversation_id=? AND message_id=? AND direction='收'")
    .get(cid,'<shopify-' + id + 'contact-05@example.invalid>');
  if (!inbound) throw new Error('missing_inbound');
  return {submission_id:data.submission_id, shopify_message_id:id, conversation_id:cid, message_id:inbound.message_id, duplicate:!!existing};
}

function createShopifyFormsRouter({db, env = process.env, onCreated}) {
  const router = express.Router();
  const commit = db.transaction(data => receive(db, data));
  router.post('/', (req,res,next) => {
    if (![env.SHOPIFY_FORMS_TOKEN,env.SHOPIFY_FORMS_SHOP,env.SHOPIFY_FORMS_FORM_ID].every(v => v?.trim())) {
      return res.status(503).json({error:'integration_unconfigured'});
    }
    const token = /^Bearer ([^\s]+)$/i.exec(req.get('Authorization') || '')?.[1];
    if (!token || !timingSafeEqual(digest(token), digest(env.SHOPIFY_FORMS_TOKEN))) return res.status(401).json({error:'unauthorized'});
    if (!req.is('application/json')) return res.status(415).json({error:'json_required'});
    next();
  }, express.json({limit:'64kb', inflate:false}), (req,res) => {
    const result = commit.immediate(parseSubmission(req.body, env));
    if (!result.duplicate && onCreated) {
      res.once('finish', () => {
        Promise.resolve().then(() => onCreated(result)).catch(() => {
          console.warn('[Shopify Forms] Workbench notification failed for receipt', result.shopify_message_id);
        });
      });
    }
    res.status(result.duplicate ? 200 : 201).json(result);
  });
  router.use((err,req,res,next) => {
    if (err instanceof IntakeError) return res.status(err.status).json({error:err.message});
    if (err.type === 'entity.too.large') return res.status(413).json({error:'payload_too_large'});
    if (err.type === 'encoding.unsupported' || err.type === 'charset.unsupported') return res.status(415).json({error:'unsupported_encoding'});
    if (err.type === 'entity.parse.failed' || err.type === 'request.size.invalid') return res.status(400).json({error:'invalid_json'});
    if (/^SQLITE_(?:BUSY|LOCKED)(?:_|$)/.test(err.code || '')) {
      return res.status(503).json({error:'storage_unavailable'});
    }
    return res.status(500).json({error:'internal_error'});
  });
  return router;
}

module.exports = {createShopifyFormsRouter};
