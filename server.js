const express = require('express');
const cors = require('cors');
const path = require('path');
const fs = require('fs');
const { loadEmailTestEnv, getEmailTestConfig } = require('./server/email-test-config');
const { resolveAgentProxyPath } = require('./server/agent-proxy-path');
const { sendAgentTestDelivery } = require('./server/agent-test-delivery');
const { customerReplyBody, findReplySource, findLatestAgentReplySource, recordReplyDelivery, markReplyDelivered } = require('./server/ai-reply-delivery');
loadEmailTestEnv(path.resolve(__dirname, '.env'));
const { initDatabase, getDB, beijingTime } = require('./server/database');
const dbq = require('./server/db-queries');
const { extractOrderIds } = require('./server/mail-parser');
const { prepareShopifyConversation, recordShopifyDelivery } = require('./server/shopify-agent');
const sseServer = require('./server/sse-server');
const smtpClient = require('./server/smtp-client');
const { createManualAttachmentService } = require('./server/manual-attachments');
const { createManualAttachmentRouter, blockManualPreviewSend } = require('./server/manual-attachment-routes');
const aiService = require('./server/ai-service');
const lingxingApi = require('./server/lingxing-api');
const imapClient = require('./server/imap-client');
const gss = require('./server/google-sheets-sync');
const feishu = require('./server/feishu-notify');

// Agent module: Python uvicorn on :8000 (LangGraph)
const http = require('http');
const AGENT_URL = process.env.AGENT_URL || 'http://127.0.0.1:8000';
const AGENT_PROXY_TIMEOUT = parseInt(process.env.AGENT_PROXY_TIMEOUT || '180000', 10);

function agentProxy(req, res) {
  // Express 已在 mount 时移除 /api/agent。/run 是根路由，查询/审批
  // 路由则需要恢复 FastAPI 的 /api/agent 前缀。
  const targetPath = resolveAgentProxyPath(req.method, req.url);
  const target = new URL(AGENT_URL);
  console.log(`[agent-proxy] ${req.method} ${req.url} -> ${target.host}${targetPath}`);

  // 双向 stream pipe (Node 原生 http.request, 不手动 buffer)
  const proxyReq = http.request(
    {
      hostname: target.hostname,
      port: target.port,
      path: targetPath,
      method: req.method,
      headers: { ...req.headers, host: target.host }
    },
    proxyRes => {
      console.log(`[agent-proxy] got ${proxyRes.statusCode}`);
      res.writeHead(proxyRes.statusCode, proxyRes.headers);
      proxyRes.pipe(res);
    }
  );
  proxyReq.on('error', e => {
    console.error('[agent-proxy] error:', e.message);
    if (!res.headersSent) {
      res.status(502).json({ error: 'agent_unavailable', detail: e.message });
    }
  });
  proxyReq.setTimeout(AGENT_PROXY_TIMEOUT, () => {
    console.error('[agent-proxy] timeout', AGENT_PROXY_TIMEOUT, 'ms');
    proxyReq.destroy(new Error('agent_timeout'));
  });
  req.pipe(proxyReq);
}

const app = express();
const PORT = process.env.PORT || 3000;
const DB_PATH = path.resolve(__dirname, process.env.DB_PATH || '../Agent/after-service.db');

function blockProductionEmailInTestMode(req, res, next) {
  const cfg = getEmailTestConfig();
  if (!cfg.requested) return next();
  return res.status(403).json({
    error: '测试发信模式已启用，正式发送入口被禁用；请使用 Agent 测试发送。'
  });
}

// ==================== 全局错误捕获（防止进程崩溃） ====================
process.on('uncaughtException', (err) => {
  console.error('[FATAL] 未捕获异常:', err.message);
  console.error(err.stack);
});
process.on('unhandledRejection', (reason, promise) => {
  console.error('[FATAL] 未处理的Promise拒绝:', reason);
});

// 初始化数据库
const db = initDatabase(DB_PATH);
app.use('/api/conversations/:id', (req,res,next)=>{
  try {
    const cid=require('./server/conversation-identity').canonicalConversationId(db,req.params.id);
    if(cid!==req.params.id)return res.redirect(307,req.originalUrl.replace(/^\/api\/conversations\/[^/?]+/,
      '/api/conversations/'+encodeURIComponent(cid)));
    next();
  } catch(error){next(error);}
});
const firstMailTranslation = require('./server/first-mail-translation').createFirstMailTranslationService({
  db,broadcast:(...args)=>sseServer.broadcast(...args),startDate:'2026-11-25'
});
const firstMailSummary = require('./server/first-mail-summary').startFirstMailSummaryService({
  db,broadcast:(...args)=>sseServer.broadcast(...args),startDate:'2026-11-25'
});
const { createOrderItemSync } = require('./server/order-item-sync');
const syncOrderItems = createOrderItemSync({ db, queryOrder: lingxingApi.queryOrderForDisplay });
const { createImageOrderService } = require('./server/image-order-service');
const imageOrderService = createImageOrderService({ db, queryOrder: lingxingApi.queryOrderForDisplay });
require('./server/image-order-intake').configureImageOrderIntake(imageOrderService.intake);
imageOrderService.start();
process.once('exit', () => imageOrderService.stop());
const {readCard,readEvidence,reviewCard}=require('./server/service-workcard');

// 启动时回填跨渠道标记
(function backfillCrossChannelTags() {
  try {
    const emails = db.prepare(`SELECT DISTINCT email FROM conversations WHERE email != ''`).all();
    for (const row of emails) {
      dbq.updateCrossChannelTags(row.email);
    }
    console.log('[启动] cross_channel_tags 回填完成，处理 ' + emails.length + ' 个邮箱');
  } catch (e) {
    console.error('[启动] cross_channel_tags 回填失败:', e.message);
  }
})();

// 启动时回填 Shopify 留言清洗订单号
(function backfillCleanOrderNumber() {
  try {
    const { extractOrderIds } = require('./server/mail-parser');
    const sms = db.prepare(`SELECT id, order_number, message FROM shopify_messages
      WHERE submission_id IS NULL AND (clean_order_number IS NULL OR clean_order_number = '')`).all();
    let cnt = 0;
    const stmt = db.prepare(`UPDATE shopify_messages SET clean_order_number = ? WHERE id = ?`);
    for (const sm of sms) {
      const clean = extractOrderIds((sm.order_number || '') + ' ' + (sm.message || ''));
      if (clean) {
        stmt.run(clean, sm.id);
        cnt++;
      }
    }
    console.log('[启动] clean_order_number 回填完成: ' + cnt + ' / ' + sms.length + ' 条');
  } catch (e) {
    console.error('[启动] clean_order_number 回填失败:', e.message);
  }
})();

// 文件上传
const multer = require('multer');
const upload = multer({ storage: multer.memoryStorage(), limits: { fileSize: 25 * 1024 * 1024 } });

// 中间件
const lookupMcfLogistics=require('./server/mcf-logistics-lookup').createMcfLogisticsLookup({db,queryMcfLogistics:lingxingApi.queryMcfLogistics});
const lookupRefundStatus=require('./server/refund-status-lookup').createRefundStatusLookup({
  db,queryOrder:(...args)=>(lingxingAfterSalesApi||lingxingApi).queryOrder(...args),
  request:(...args)=>(lingxingAfterSalesApi||lingxingApi).afterSalesRequest(...args),
});
require('./table-manager/server').mountTableManager(app,undefined,{
  beforeRead:()=>serviceLedger.flush(),productDb:db,lookupMcfLogistics,lookupRefundStatus,queryOrder:lingxingApi.queryOrder,
});
app.use(cors());
// Agent proxy 必须在 express.json 之前 (否则 body 被消费, proxy 拿不到)
app.use('/api/agent', agentProxy);
app.use('/api/integrations/shopify/forms', require('./server/shopify-forms-intake').createShopifyFormsRouter({
  db, onCreated: () => sseServer.broadcast('shopify_synced', {newCount: 1})
}));
app.use(express.json({ limit: '10mb' }));
app.use('/api/after-sales/request-key',require('./server/request-key').createRequestKeyRouter());
app.use('/api/conversations/:id/addresses',require('./server/address-resolution').createAddressRouter(db,{extractAddresses:aiService.extractCustomerAddresses}));
const reshipments = require('./server/reshipments');
reshipments.installReshipmentSchema(db);
const afterSalesLabelsChanged = id => sseServer.broadcast('after_sales_status_updated',{
  conversation_id:id,labels:dbq.getConversationLabels(id),
});
const {createAfterSalesResults} = require('./server/after-sales-results');
const afterSalesResults = createAfterSalesResults(db,{
  queryLogistics:row => reshipments.readReshipmentLogistics(lingxingApi.queryMcfLogistics,row),
  onLabelsChanged:afterSalesLabelsChanged,
});

const productShop = "CASE WHEN json_valid(attributes_zh) THEN json_extract(attributes_zh, '$.店铺') END";
const replacementProduct = db.prepare(
  'SELECT seller_sku AS msku, ' + productShop + ' AS shopName FROM product WHERE sku=? AND active=1'
);
const resolveReplacement = sku => replacementProduct.get(sku);
app.use('/api/conversations/:id/reshipments',reshipments.createReshipmentRouter(db,{
  ...lingxingApi,resolveReplacement,
},{observeShipping:afterSalesResults.observeShipping,recordDetails:detail=>serviceLedger.recordDetails(detail)}));
const previewReshipmentLedger = new (require('better-sqlite3'))(':memory:');
previewReshipmentLedger.pragma('foreign_keys = OFF');
reshipments.installReshipmentSchema(previewReshipmentLedger);
app.use('/api/conversations/:id/reshipment-preview',reshipments.createReshipmentRouter(db,{
  queryOrderWithFallback:async (orderId,conversationId) => ({
    data:db.prepare('SELECT shop_id,seller_sku FROM order_item WHERE conversation_id=? AND order_id=? AND active=1')
      .all(conversationId,orderId).map(item=>({amazon_order_id:orderId,sid:item.shop_id,item_list:[item]})),
  }),
  querySellerList:lingxingApi.querySellerList,
  resolveReplacement,
  createMcfOrder:async ()=>({code:0,request_id:'simulated'}),
},{ledger:previewReshipmentLedger,simulated:true}));
const refunds = require('./server/refunds');
db.exec(refunds.schema);

const returnRequests = require('./server/returns');
db.exec(returnRequests.schema);
const returnApprovals = require('./server/return-approvals');
db.exec(returnApprovals.schema);
function readReturnPolicy(conversationId, evidenceId, product) {
  const card = readCard(db,conversationId);
  if (card.stale || card.requires_regeneration || !product.sku ||
      product.sku !== card.order_product?.sku || product.order_id !== card.order_product?.order_id) return null;
  const evidence = card.evidence.find(item => item.evidence_id === evidenceId);
  if (!['product_issue_reference','return_pdf_policy_rule','reviewed_business_rule'].includes(evidence?.source_type)) return null;
  return {...evidence,supported_quote:evidence.supported_quote || evidence.text};
}
const approvalGate = returnApprovals.createApprovalGate(db,{readPolicy:readReturnPolicy});
app.use('/api/conversations/:id/return-approvals',returnApprovals.createReturnApprovalRouter(db,{readPolicy:readReturnPolicy}));
app.get('/api/after-sales/products', (_req,res) => {
  const products = db.prepare(
    'SELECT sku,name_zh,name_en,active, ' + productShop + ' AS shop_name FROM product WHERE trim(sku) != ? ORDER BY sku'
  ).all('');
  res.json(products);
});
app.get('/api/after-sales/issue-types', (req,res) => {
  const {issueTypes}=require('./table-manager/issue-type');
  const {conversation_id:conversationId,order_item_id:rawItemId}=req.query;
  if(conversationId===undefined && rawItemId===undefined)return res.json({options:issueTypes,value:null});
  const itemId=Number(rawItemId);
  if(typeof conversationId!=='string' || !conversationId || conversationId.length>300 ||
      !Number.isSafeInteger(itemId) || itemId<1)return res.status(400).json({error:'invalid_issue_type_context'});
  const item=db.prepare('SELECT * FROM order_item WHERE conversation_id=? AND id=? AND active=1').get(conversationId,itemId);
  if(!item)return res.status(404).json({error:'order_item_not_found'});
  const saved=db.prepare(`SELECT q.details FROM service_record_queue q JOIN reshipments r
    ON r.conversation_id=q.conversation_id AND r.request_key=q.request_key
    WHERE q.conversation_id=? AND r.original_order_id=?
      AND json_valid(q.details) AND json_extract(q.details,'$.original_msku')=?
      AND json_extract(q.details,'$.issue_type') IS NOT NULL
    ORDER BY q.created_at DESC,q.rowid DESC LIMIT 1`).get(conversationId,item.order_id,item.seller_sku);
  let value=require('./table-manager/service-records').readIssueType(db,conversationId,item);
  const sameMsku=db.prepare('SELECT count(*) AS n FROM order_item WHERE conversation_id=? AND order_id=? AND seller_sku=? AND active=1')
    .get(conversationId,item.order_id,item.seller_sku).n;
  if(saved && sameMsku===1) {
    const selected=JSON.parse(saved.details).issue_type;
    if(issueTypes.includes(selected))value=selected;
  }
  res.json({options:issueTypes,value});
});
app.get('/api/after-sales/shops', async (_req,res) => {
  try {
    const shops = await lingxingApi.querySellerList();
    res.json(shops.filter(shop=>shop.name && shop.country).map(({sid,name,country})=>({sid,name,country})));
  } catch {
    res.status(502).json({error:'lingxing_shops_unavailable'});
  }
});
const {readRefundDraftPolicy, requestRefundReply} = require('./server/refund-reply');
const {createLingxingRefundActions} = require('./server/lingxing-refunds');
let lingxingAfterSalesApi;
try {
  lingxingAfterSalesApi = lingxingApi.createLingxingClient(
    require('./server/lingxing-config').readCredentials(undefined,undefined,'return')
  );
} catch {
  console.warn('[AfterSales] Dedicated return credentials are incomplete; execution is disabled.');
}
const lingxingRefundActions = lingxingAfterSalesApi ? createLingxingRefundActions({
  queryOrder:lingxingAfterSalesApi.queryOrder,request:lingxingAfterSalesApi.afterSalesRequest,
  // Decimal USD units confirmed by the completed live refund.
  verifiedAmountUnit:'decimal-usd',
}) : {};
app.use('/api/conversations/:id/refunds', refunds.createRefundRouter(db,{
  recordDetails:detail=>serviceLedger.recordDetails(detail),
  readDetails:row=>serviceLedger.readDetails(row.conversation_id,row.request_key),
  queryOrder:lingxingAfterSalesApi?.queryOrder || lingxingApi.queryOrder,
  ...lingxingRefundActions,
  lookupRefundStatus,
  approvalGate,
  markRefundReceived:afterSalesResults.markRefundReceived,
  onReceiptLabelsChanged:afterSalesLabelsChanged,
  readDraftPolicy:(id,refund) => readRefundDraftPolicy(db,readCard,id,refund),
  generateReply:request => requestRefundReply(AGENT_URL,request),
  isSingleRefundItem:(id,refund) => {
    const items = db.prepare('SELECT platform_item_id FROM order_item WHERE conversation_id=? AND order_id=? AND active=1')
      .all(id,refund.order_id);
    return items.length === 1 && String(items[0].platform_item_id) === refund.order_item_id;
  },
}));
const {createLingxingReturnActions} = require('./server/lingxing-returns');
const lingxingReturnActions = lingxingAfterSalesApi ? createLingxingReturnActions(lingxingAfterSalesApi.afterSalesRequest,{
  warehouseId:process.env.LINGXING_RETURN_WAREHOUSE_ID,
  warehouseType:process.env.LINGXING_RETURN_WAREHOUSE_TYPE,
  flowId:process.env.LINGXING_RETURN_FLOW_ID,
}) : {};
app.use('/api/conversations/:id/returns',returnRequests.createReturnRouter(db,{approvalGate,...lingxingReturnActions}));
const serviceLedger = require('./table-manager/service-records').startServiceLedger(db);
const feishuAfterSalesSync = require('./server/feishu-after-sales-runtime').startConfiguredFeishuSync({db});
app.get('/api/after-sales/feishu-sync',(_req,res)=>res.json(feishuAfterSalesSync.status()));
try {
  require('./server/small-parcel-integration').mountSmallParcelWorkbench(app, { db, serviceLedger });
} catch {
  console.warn('[Small Parcel] Workbench integration is unavailable.');
}
const noReviewSync=require('./server/no-review-sync').startNoReviewSync({db,broadcast:(...args)=>sseServer.broadcast(...args)});
app.get('/api/after-sales/ledger-sync',(_req,res)=>res.json(serviceLedger.status()));
const dailyMailReview = require('./server/daily-mail-review');
db.exec(dailyMailReview.schema);
app.use('/api/daily-mail-review', dailyMailReview.createDailyReviewRouter(db));
const replyDraft = require('./server/reply-draft');
db.exec(replyDraft.schema);
const followUpAutomation=require('./server/follow-up-runtime').startFollowUpAutomation({
  db,sendEmail:smtpClient.sendEmail,setAfterSales:dbq.setConversationAfterSales,broadcast:(...args)=>sseServer.broadcast(...args)
});
app.get('/api/after-sales/follow-ups',(_req,res)=>res.json(followUpAutomation.status()));
const retryAttachments = require('./server/retry-attachments');
db.exec(retryAttachments.schema);
app.use('/api/conversations/:conversationId/messages/:messageId/reply-draft', replyDraft.createReplyDraftRouter(db));
app.use('/api/conversations/:conversationId/messages/:messageId/reply-translation',
  require('./server/reply-translation').createReplyTranslationRouter({db}));
app.use(express.urlencoded({ extended: true }));
const manualAttachments=createManualAttachmentService({
  dbPath: DB_PATH,
  cacheRoot: path.join(path.dirname(DB_PATH), 'manual-attachment-previews')
});
const {createManualAttachmentDelivery}=require('./server/manual-attachment-delivery');
const manualDelivery=createManualAttachmentDelivery({db,readCard,attachments:manualAttachments,
  transport:smtpClient.sendEmail,getRecipient:()=>process.env.MANUAL_ATTACHMENT_TEST_RECIPIENT});
app.use('/api/manual-attachments', createManualAttachmentRouter(manualAttachments));
app.post('/api/manual-attachments/test-send', async (req,res)=>{
  try{res.json(await manualDelivery.send(req.body||{}));}
  catch(e){
    const forbidden=['manual_test_send_disabled','test_recipient_mismatch','test_sender_unavailable'];
    const conflict=['approval_required','manual_attachment_already_reserved','approved_attachment_changed',
      'preview_not_found','prepared_attachment_changed','product_changed','manual_mapping_changed','source_changed','invalid_preview_id','invalid_preview_manifest'];
    const status=forbidden.includes(e.message)?403:conflict.includes(e.message)?409:502;
    res.status(status).json({error:status===502?'manual_test_delivery_unconfirmed':e.message});
  }
});
app.use(express.static(path.join(__dirname)));
app.use('/frontend', express.static(path.join(__dirname, 'frontend')));

// ==================== SSE 端点 ====================
app.get('/api/sse', (req, res) => {
  sseServer.addClient(res);
});

// ==================== 对话 ====================
app.get('/api/conversations', (req, res) => {
  try {
    const { status, source, search, label, afterSales, scope, page = 1, pageSize = 100 } = req.query;
    const result = dbq.getConversations({
      status, source, search, label, afterSales, scope,
      page: parseInt(page),
      pageSize: Math.min(parseInt(pageSize), 200)
    });
    const stats = dbq.getStats();
    res.json({ ...result, pending_count: result.pending_count ?? stats.pending });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

const { customerAddresses } = require('./server/customer-addresses');
const { ensureShopifyFirstTranslation } = require('./server/shopify-first-translation');
app.get('/api/conversations/:id', (req, res) => {
  try {
    const conv = dbq.getConversationById(req.params.id);
    if (!conv) return res.status(404).json({ error: '对话不存在' });
    conv.address_candidates = customerAddresses(conv.emails || [],{learnedRules:require('./server/customer-address-learning').readActiveRules(db)});
    res.json(conv);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.post('/api/conversations/:id/first-translation', async (req,res,next)=>{
  try {
    if (!db.prepare('SELECT 1 FROM conversations WHERE conversation_id=?').get(req.params.id)) return res.status(404).json({error:'no_conversation'});
    if (!await firstMailTranslation.ensure(req.params.id,{force:true})) return res.status(503).json({error:'first_translation_pending'});
    const job=db.prepare('SELECT translated_text FROM first_mail_translations WHERE conversation_id=?').get(req.params.id);
    const conv=db.prepare('SELECT notes FROM conversations WHERE conversation_id=?').get(req.params.id);
    res.json({first_message_translation:job.translated_text,notes:conv.notes,conversation_notes:conv.notes});
  } catch(error) {next(error);}
});
app.get('/api/first-mail-translations/status',(_req,res)=>res.json(firstMailTranslation.status()));
app.get('/api/first-mail-summaries/status',(_req,res)=>res.json(firstMailSummary.status()));
app.post('/api/conversations/:id/first-summary',async(req,res,next)=>{
  try{
    if(!db.prepare('SELECT 1 FROM conversations WHERE conversation_id=?').get(req.params.id))return res.status(404).json({error:'no_conversation'});
    const summary=db.prepare('SELECT state FROM first_mail_summaries WHERE conversation_id=?').get(req.params.id);
    // The single background worker owns model execution; opening tabs never adds parallel model calls.
    if(summary?.state!=='done')return res.status(202).json({pending:true});
    const conv=dbq.getConversationById(req.params.id);
    const form=conv.shopify_message_id?dbq.getShopifyMessageById(conv.shopify_message_id):null;
    res.json({notes:conv.notes,conversation_notes:conv.notes,shopify_notes:form?.notes,
      first_message_summary:conv.first_message_summary,first_message_translation:conv.first_message_translation});
  }catch(error){next(error);}
});

// 批量修改状态
app.patch('/api/conversations/batch/status', (req, res) => {
  try {
    const { conversation_ids, status } = req.body;
    if (!Array.isArray(conversation_ids) || conversation_ids.length === 0) {
      return res.status(400).json({ error: '请提供对话ID列表' });
    }
    if (!status) return res.status(400).json({ error: '请提供状态' });
    let count = 0;
    for (const cid of conversation_ids) {
      dbq.updateConversation(cid, { status });
      sseServer.broadcast('conversation_updated', { conversation_id: cid, status });
      count++;
    }
    res.json({ count, status });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.patch('/api/conversations/:id', (req, res) => {
  try {
    const { status, notes, notes_base } = req.body;
    dbq.updateConversation(req.params.id, { status, notes, notes_base });
    const conv = dbq.getConversationById(req.params.id);
    sseServer.broadcast('conversation_updated', {
      conversation_id: req.params.id,
      status: conv?.status,
      notes: conv?.notes
    });
    res.json(conv);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.delete('/api/conversations/:id', (req, res) => {
  try {
    dbq.deleteConversation(req.params.id);
    sseServer.broadcast('conversation_deleted', { conversation_id: req.params.id });
    res.json({ success: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// ==================== 邮件 ====================
app.post('/api/emails/send', blockProductionEmailInTestMode, upload.any(), async (req, res) => {
  let manualFollowUpHold;
  try {
    let { conversation_id, to_email, subject, body_text, in_reply_to, references, mailbox_email } = req.body;
    var attachments = req.files || [];
    var templateAttachments = req.body.template_attachments;
    if (templateAttachments) {
      if (typeof templateAttachments === 'string') {
        templateAttachments = templateAttachments.split(',');
      }
      var templateDir = path.join(__dirname, 'data', 'template-attachments');
      if (fs.existsSync(templateDir)) {
        var dirFiles = fs.readdirSync(templateDir);
        for (var ti = 0; ti < templateAttachments.length; ti++) {
          var ta = templateAttachments[ti].trim();
          if (!ta) continue;
          var match = dirFiles.find(function(f) { return f === ta; });
          if (match) {
            attachments.push({
              originalname: ta.replace(/^\d+_/, ''),
              buffer: fs.readFileSync(path.join(templateDir, match)),
              mimetype: 'application/octet-stream'
            });
          }
        }
      }
    }

    console.log('[DEBUG] total attachments count:', attachments.length);

    if (!conversation_id || !to_email || !mailbox_email) {
      return res.status(400).json({ error: '缺少必填字段' });
    }
    const directForm = dbq.getDirectFormForConversation(conversation_id);
    if (directForm) {
      if (!require('./server/shopify-retry').isFormRecipient(directForm, to_email)) {
        return res.status(409).json({error:'收件人必须是此 Shopify 表单的提交邮箱'});
      }
      to_email = directForm.email;
    }
    const source = findReplySource(db, conversation_id, req.body);
    // A template-tab send of the exact owned follow-up must share its delivery
    // claim even when the browser omits the automation identifier.
    let inferredFollowUp;
    if(!req.body.follow_up_record_id&&req.body.reply_draft_version&&typeof body_text==='string'&&
      db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='follow_up_jobs'").get()) {
      inferredFollowUp=db.prepare("SELECT j.record_id FROM follow_up_jobs j WHERE j.conversation_id=? AND j.incoming_id=? AND trim(j.body)=? AND ((j.draft_version=? AND j.draft_updated_at=?) OR EXISTS(SELECT 1 FROM reply_drafts d WHERE d.message_id=j.incoming_id AND d.version=? AND d.updated_at=?)) ORDER BY (j.sent_message_id IS NOT NULL) DESC,j.created_at DESC LIMIT 1")
        .get(conversation_id,in_reply_to,body_text.trim(),Number(req.body.reply_draft_version),req.body.reply_draft_updated_at,Number(req.body.reply_draft_version),req.body.reply_draft_updated_at);
    }
    const followUpRecordId=req.body.follow_up_record_id||inferredFollowUp?.record_id;
    if(followUpRecordId) {
      if('manual_attachment_preview_id' in req.body)return res.status(409).json({error:'回访草稿不支持附加说明书审批，请使用普通回复。'});
      try{return res.json(await followUpAutomation.send(followUpRecordId,req.body,{attachments}));}
      catch(error){
        const messages={new_customer_mail:'客户在售后发起后有新来信，自动回访已暂停，请先处理新邮件。',
          delivery_unconfirmed:'发送结果无法确认，请先核对发件记录，回访状态未更改。',
          follow_up_sending:'这份回访草稿正在发送，请勿重复操作。',
          draft_version_conflict:'草稿版本已变化，请重新打开来信。'};
        return res.status(409).json({send_status:'发送失败',error:messages[error.message]||'回访发送未完成，状态保持不变，请人工核对后重发；系统不会自动重发邮件。'});
      }
    }
    if (!source && (req.body.agent_suggestion_id || req.body.ai_draft_id)) {
      return res.status(400).json({ error: '当前 AI 草稿来源无效，请重新加载草稿' });
    }
    if ('manual_preview_id' in req.body || 'manual_sku' in req.body) {
      return res.status(400).json({ error: '请重新生成说明书附件预览' });
    }
    try{manualFollowUpHold=followUpAutomation.holdForManualReply(conversation_id);}
    catch(error){return res.status(409).json({error:error.message==='delivery_unconfirmed'?'回访发送结果待核对，请先确认发件记录，避免重复发送。':'邮件正在发送，请稍后刷新邮件记录。'});}

    // 自动派生邮件线程头: 客户端没传 in_reply_to 但有 conversation_id, 从最新一封收件派生
    let effectiveInReplyTo = in_reply_to;
    // 截取 AI 输出的 Final Customer Reply Draft 段 (去掉 Internal Case Analysis + Suggested Actions)
    // 这些是给 CS 看的内部思考, 不应发给客户
    if (body_text) body_text = customerReplyBody(body_text);
    const sentReplyBody = body_text || '';
    const reviewSource = findLatestAgentReplySource(db, conversation_id) || source;
    let effectiveReferences = references;
    let latestReceived = null;
    if (conversation_id) {
      latestReceived = dbq.getLatestReceivedEmail(conversation_id);
    }
    if (latestReceived) {
      if (!effectiveInReplyTo) {
        effectiveInReplyTo = latestReceived.message_id;
        const baseRefs = (latestReceived.references_text || '').trim();
        effectiveReferences = baseRefs ? baseRefs + ' ' + latestReceived.message_id : latestReceived.message_id;
        console.log('[Send] 自动派生 threading: in_reply_to=' + effectiveInReplyTo);
      } else {
        console.log('[Send] 客户端已传 in_reply_to, 跳过派生: in_reply_to=' + effectiveInReplyTo);
      }

      // 自动加 > 引用块: 客户最新邮件原文拼到 body 末尾 (top-posting 风格)
      // 条件: body_text 还没有 > 引用, 且能找到 latestReceived
      if (body_text && !/^>/m.test(body_text) && latestReceived.body_text) {
        const quoted = latestReceived.body_text
          .split('\n')
          .map(function(line) { return '> ' + line; })
          .join('\n');
        const fromLine = latestReceived.from_email || 'customer';
        const dateLine = (latestReceived.email_time || '').slice(0, 16);
        body_text = body_text + '\n\n---\nOn ' + dateLine + ', ' + fromLine + ' wrote:\n' + quoted;
        console.log('[Send] 自动加引用块, 引用自 ' + latestReceived.message_id);
      }
    }

    let result;
    // 发件前最后一次提订单号 (主题 + 最终 body_text, 已含自动引用块)
    // 合并去重由 upsertConversationFromEmail 内置 (server/db-queries.js:178-181), 空串不会清空已有订单号
    const finalOrderIds = directForm
      ? require('./server/shopify-form-orders').directFormOrders(directForm.display_number, subject, body_text)
      : extractOrderIds((subject || '') + ' ' + (body_text || ''));
    let approvedManual;
    if (source?.suggestionId || 'manual_attachment_preview_id' in req.body) {
      const preview = req.body.manual_attachment_preview_id;
      const card = source?.suggestionId ? readCard(db, conversation_id) : null;
      if (preview || (card?.suggestion_id === source?.suggestionId && card?.manual_reply?.attachment_sku) ||
          'manual_attachment_preview_id' in req.body) {
        try {
          if (!sentReplyBody.trim()) return res.status(400).json({ error: '请输入回复正文' });
          approvedManual = await manualDelivery.reserveProduction({
            conversation_id, manual_attachment_preview_id: preview, to_email, mailbox_email,
            other_attachment_bytes: attachments.reduce((sum, file) => sum + (file.buffer?.length ?? file.size ?? 0), 0)
          });
          attachments.push(...approvedManual.attachments);
        } catch (err) {
          const messages = {
            manual_total_size_exceeded: '附件合计不能超过 30 MiB',
            manual_preview_required: '请先选中说明书并生成附件预览',
            manual_attachment_already_reserved: '该说明书已发送或正在发送，请先检查发件记录',
            manual_recipient_mismatch: '收件人与当前会话不一致，请刷新后核对',
            manual_sender_unavailable: '当前发件邮箱不可用'
          };
          return res.status(409).json({ error: messages[err.message] || '说明书附件已失效，请重新生成预览' });
        }
      }
    }
    try {
      result = await smtpClient.sendEmail({
        mailboxEmail: mailbox_email,
        to: to_email,
        subject: subject || '',
        text: body_text || '',
        inReplyTo: effectiveInReplyTo,
        references: effectiveReferences,
        attachments
      });
      if (approvedManual && (!result.success || result.testMode ||
          String(result.deliveredTo || '').toLowerCase() !== to_email.trim().toLowerCase() ||
          !(result.rawMessageId || result.messageId))) throw Error('manual_delivery_unconfirmed');
    } catch (sendErr) {
      if (approvedManual) {
        return res.status(502).json({ error: '说明书发送结果未确认，请先核对发件记录' });
      }
      // 发送失败：写库记录
      const failMessageId = '<' + Date.now() + '-fail-' + Math.random().toString(36).slice(2, 10) + '@' + (mailbox_email.split('@')[1] || 'local') + '>';

      const now = beijingTime();
      const mailbox = dbq.getMailboxByEmail(mailbox_email);
      const emailData = {
        message_id: failMessageId,
        conversation_id,
        in_reply_to: effectiveInReplyTo || '',
        references: effectiveReferences || '',
        direction: '发',
        to_email,
        from_email: mailbox_email,
        customer_name: '',
        email_time: now,
        subject: subject || '',
        body_text: body_text || '',
        order_ids: finalOrderIds,
        source: mailbox?.name || '',
        has_attachments: attachments.length > 0 ? 1 : 0,
        send_status: '发送失败'
      };

      const transaction = db.transaction(() => {
        dbq.insertEmail(emailData);
        retryAttachments.storeRetryAttachments(db, failMessageId, attachments);
        recordReplyDelivery(db, emailData.message_id, reviewSource, sentReplyBody, null);
        if (in_reply_to && in_reply_to === effectiveInReplyTo) {
          replyDraft.rememberFailedReplyDraft(db, failMessageId, conversation_id, in_reply_to,
            Number(req.body.reply_draft_version), req.body.reply_draft_updated_at);
        }
        dbq.upsertConversationFromEmail(emailData);
        if (attachments.length > 0) {
          for (const att of attachments) {
            dbq.insertAttachment({
              email_id: failMessageId,
              filename: att.originalname,
              mime_type: att.mimetype,
              size: att.buffer.length,
              storage_path: ''
            });
          }
        }
      });
      transaction();

      sseServer.broadcast('email_send_failed', { message_id: failMessageId, conversation_id, error: sendErr.message });
      return res.json({ message_id: failMessageId, send_status: '发送失败', error: sendErr.message });
    }

    // 发送成功：写库
    const now = beijingTime();
    const mailbox = dbq.getMailboxByEmail(mailbox_email);
    const emailData = {
      message_id: result.rawMessageId || result.messageId,
      conversation_id,
      in_reply_to: effectiveInReplyTo || '',
      references: effectiveReferences || '',
      direction: '发',
      to_email,
      from_email: mailbox_email,
      customer_name: '',
      email_time: now,
      subject: subject || '',
      body_text: body_text || '',
      order_ids: finalOrderIds,
      source: mailbox?.name || '',
      has_attachments: attachments.length > 0 ? 1 : 0,
      send_status: '已发送'
    };

    const transaction = db.transaction(() => {
      dbq.insertEmail(emailData);
      approvedManual?.markSent(emailData.message_id);
      recordReplyDelivery(db, emailData.message_id, reviewSource, sentReplyBody, now, result.deliveredText);
      if (!result.testMode) recordShopifyDelivery(db, conversation_id, emailData.message_id, result.messageId);
      dbq.upsertConversationFromEmail(emailData);
      db.prepare("UPDATE shopify_messages SET status='已处理', updated_at=datetime('now','localtime') WHERE conversation_id=?")
        .run(conversation_id);
      if (attachments.length > 0) {
        for (const att of attachments) {
          dbq.insertAttachment({
            email_id: result.rawMessageId || result.messageId,
            filename: att.originalname,
            mime_type: att.mimetype,
            size: att.size,
            storage_path: ''
          });
        }
      }
    });
    transaction();

    let draftCleared = false;
    if (result.success && !result.testMode && in_reply_to && in_reply_to === effectiveInReplyTo && req.body.reply_draft_version) {
      try {
        draftCleared = replyDraft.clearSentReplyDraft(db, conversation_id, in_reply_to,
          Number(req.body.reply_draft_version), req.body.reply_draft_updated_at,{preserveFollowUp:true});
      } catch (error) {
        console.error('[reply-draft] Cleanup after send failed:', error.code || error.name);
      }
    }
    sseServer.broadcast('email_sent', { message_id: result.rawMessageId || result.messageId, conversation_id });
    res.json({ message_id: result.rawMessageId || result.messageId, send_status: '已发送', draft_cleared: draftCleared });
  } catch (err) {
    res.status(500).json({ error: err.message });
  } finally {
    if(manualFollowUpHold)followUpAutomation.releaseManualReply(req.body.conversation_id,manualFollowUpHold);
  }
});

const activeEmailRetries = new Set();
app.post('/api/emails/retry', blockProductionEmailInTestMode, async (req, res) => {
  try {
    const { message_id } = req.body;
    const email = dbq.getEmailByMessageId(message_id);
    if (!email) return res.status(404).json({ error: '邮件不存在' });
    if (email.send_status !== '发送失败') return res.status(400).json({ error: '该邮件不是发送失败状态' });
    const directForm = dbq.getDirectFormForConversation(email.conversation_id);
    if (directForm) {
      if (!require('./server/shopify-retry').isFormRecipient(directForm, email.to_email)) {
        return res.status(409).json({error:'收件人必须是此 Shopify 表单的提交邮箱'});
      }
      email.to_email = directForm.email;
    }

    // 确定发件邮箱
    const mailbox = dbq.getMailboxByEmail(email.from_email);
    if (!mailbox) return res.status(404).json({ error: '发件邮箱未找到' });

    if (activeEmailRetries.has(message_id)) return res.status(409).json({error: '这封邮件正在重试'});
    activeEmailRetries.add(message_id);
    try {
      const reviewSource = findLatestAgentReplySource(db, email.conversation_id);
      const result = await retryAttachments.sendRetry(db, email, mailbox.email, smtpClient.sendEmail);

      const handledForm = db.transaction(() => {
        const sentAt = beijingTime();
        dbq.updateEmailSendStatus(message_id, '已发送');
        markReplyDelivered(db, message_id, sentAt, result.deliveredText, reviewSource);
        retryAttachments.clearRetryAttachments(db, message_id);
        return require('./server/shopify-retry').completeShopifyRetry(db, email, result, sentAt);
      })();
      if (handledForm) sseServer.broadcast('shopify_message_updated', {id: handledForm});
      if (result.success && !result.testMode) {
        try {
          replyDraft.clearRetriedReplyDraft(db, message_id, email.conversation_id);
        } catch (error) {
          console.error('[reply-draft] Cleanup after retry failed:', error.code || error.name);
        }
      }
      sseServer.broadcast('email_sent', { message_id, conversation_id: email.conversation_id });
      res.json({ message_id, send_status: '已发送' });
    } catch (sendErr) {
      const error = sendErr.message === 'retry_attachments_unavailable'
        ? '首次发送的附件未留存，请附上原附件后重新发送'
        : sendErr.message === 'retry_delivery_unconfirmed' ? '发送结果未确认，请核对发件记录' : sendErr.message;
      sseServer.broadcast('email_send_failed', { message_id, conversation_id: email.conversation_id, error });
      res.json({ message_id, send_status: '发送失败', error });
    } finally {
      activeEmailRetries.delete(message_id);
    }
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// ==================== Agent 测试发信（不写客户邮件、不改变会话状态） ====================
app.get('/api/test-email/config', (req, res) => {
  const cfg = getEmailTestConfig();
  res.json({
    enabled: cfg.enabled,
    requested: cfg.requested,
    recipient_masked: cfg.recipientMasked,
    manual_attachment_test_enabled: !!process.env.MANUAL_ATTACHMENT_TEST_RECIPIENT,
    subject_prefix: cfg.subjectPrefix,
    error: cfg.error
  });
});

app.post('/api/test-email/agent-send', blockManualPreviewSend, async (req, res) => {
  try {
    const result = await sendAgentTestDelivery({
      db,
      smtpClient,
      input: req.body || {},
      env: process.env
    });
    sseServer.broadcast('agent_test_email_sent', {
      conversation_id: req.body.conversation_id,
      suggestion_id: result.suggestion_id,
      delivered_to: result.delivered_to,
      message_id: result.message_id
    });
    res.json(result);
  } catch (err) {
    res.status(err.statusCode || 500).json({ error: err.message });
  }
});

// ==================== 邮箱管理 ====================
app.get('/api/mailboxes', (req, res) => {
  try {
    res.json(dbq.getMailboxes());
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// 邮箱连通性测试
app.post('/api/mailboxes/test', async (req, res) => {
  try {
    const config = req.body;
    if (!config.email || !config.auth_code || !config.imap_host) {
      return res.status(400).json({ ok: false, error: '缺少必填字段（邮箱地址、授权码、IMAP服务器）' });
    }
    const result = await imapClient.testMailboxConnection(config);
    res.json({ ok: result.imap.ok && result.smtp.ok, ...result });
  } catch (err) {
    res.status(500).json({ ok: false, error: err.message });
  }
});

// 新增邮箱（先测试连通性，再保存，再拉取最近邮件）
app.post('/api/mailboxes', async (req, res) => {
  try {
    const config = req.body;

    // 1. 连通性测试
    const testResult = await imapClient.testMailboxConnection(config);
    if (!testResult.imap.ok) {
      return res.status(400).json({ ok: false, error: `IMAP 连接失败: ${testResult.imap.error}` });
    }
    if (!testResult.smtp.ok) {
      return res.status(400).json({ ok: false, error: `SMTP 连接失败: ${testResult.smtp.error}` });
    }

    // 2. 保存邮箱（自动探测到的已发送文件夹也保存）
    if (!config.sent_folder && testResult.sentFolder) {
      config.sent_folder = testResult.sentFolder;
    }

    const id = dbq.createMailbox(config);
    const mailbox = dbq.getMailboxById(id);
    sseServer.broadcast('mailbox_created', mailbox);

    // 3. 拉取最近 100 封收件箱 + 100 封已发送
    setImmediate(async () => {
      try {
        sseServer.broadcast('sync_started', { source: mailbox.name, folder: 'INBOX' });
        const result = await imapClient.fetchRecentEmails(mailbox, db, 100);
        sseServer.broadcast('sync_complete', {
          source: mailbox.name,
          new_emails: result.inbox.count + result.sent.count,
          inbox_count: result.inbox.count,
          sent_count: result.sent.count,
          errors: result.errors
        });
        // 4. 启动 IDLE 实时监听
        imapClient.startIdleMonitor(mailbox, db);
      } catch (syncErr) {
        console.error(`[Mailbox] 初始拉取失败:`, syncErr.message);
      }
    });

    res.status(201).json({
      ok: true,
      mailbox,
      imap_ok: testResult.imap.ok,
      smtp_ok: testResult.smtp.ok,
      sent_folder: testResult.sentFolder
    });
  } catch (err) {
    res.status(500).json({ ok: false, error: err.message });
  }
});

app.put('/api/mailboxes/:id', (req, res) => {
  try {
    dbq.updateMailbox(parseInt(req.params.id), req.body);
    const mailbox = dbq.getMailboxById(parseInt(req.params.id));
    sseServer.broadcast('mailbox_updated', mailbox);
    res.json(mailbox);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.delete('/api/mailboxes/:id', (req, res) => {
  try {
    dbq.deleteMailbox(parseInt(req.params.id));
    sseServer.broadcast('mailbox_deleted', { id: parseInt(req.params.id) });
    res.json({ success: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// ==================== 模板管理 ====================
app.get('/api/templates', (req, res) => {
  try {
    res.json(dbq.getTemplates(req.query.mailbox_email));
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.post('/api/templates', (req, res) => {
  try {
    const id = dbq.createTemplate(req.body);
    sseServer.broadcast('template_created', { id });
    res.status(201).json({ id });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.put('/api/templates/:id', (req, res) => {
  try {
    dbq.updateTemplate(parseInt(req.params.id), req.body);
    sseServer.broadcast('template_updated', { id: parseInt(req.params.id) });
    res.json({ success: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.delete('/api/templates/:id', (req, res) => {
  try {
    dbq.deleteTemplate(parseInt(req.params.id));
    sseServer.broadcast('template_deleted', { id: parseInt(req.params.id) });
    res.json({ success: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// 批量导入模板
app.post('/api/templates/batch', (req, res) => {
  try {
    const { items } = req.body;
    if (!items || !Array.isArray(items) || items.length === 0) {
      return res.status(400).json({ error: '缺少模板数据' });
    }
    let count = 0;
    for (const item of items) {
      if (item.title && item.body) {
        dbq.createTemplate({
          title: item.title,
          subject: item.subject || '',
          body: item.body,
          mailbox_email: item.mailbox_email || null
        });
        count++;
      }
    }
    sseServer.broadcast('templates_batch_imported', { count });
    res.json({ ok: true, count });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// 模板附件上传
app.post('/api/templates/upload', upload.array('files', 10), (req, res) => {
  try {
    var files = req.files || [];
    if (files.length === 0) return res.status(400).json({ error: '未选择文件' });
    var uploadDir = path.join(__dirname, 'data', 'template-attachments');
    if (!fs.existsSync(uploadDir)) fs.mkdirSync(uploadDir, { recursive: true });
    var results = [];
    var timestamp = Date.now();
    for (var i = 0; i < files.length; i++) {
      var safeName = files[i].originalname.replace(/[^a-zA-Z0-9._\-一-鿿]/g, '_');
      var fileName = timestamp + '_' + safeName;
      fs.writeFileSync(path.join(uploadDir, fileName), files[i].buffer);
      results.push({ filename: files[i].originalname, stored: fileName });
    }
    res.json({ files: results });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// 模板附件预览/下载
app.get('/api/templates/attachments/:name', (req, res) => {
  try {
    const filePath = path.join(__dirname, 'data', 'template-attachments', req.params.name);
    if (!fs.existsSync(filePath)) return res.status(404).json({ error: '文件不存在' });
    const displayName = req.params.name.replace(/^\d+_/, '');
    const inline = req.query.inline === '1';
    res.setHeader('Content-Disposition', inline ? 'inline; filename= + encodeURIComponent(displayName) + ' : 'attachment; filename= + encodeURIComponent(displayName) + ');
    res.sendFile(filePath);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// ==================== AI ====================
app.get('/api/ai/config', (req, res) => {
  try {
    const cfg = dbq.getAIConfig();
    if (cfg && cfg.api_key) {
      cfg.api_key_masked = cfg.api_key.slice(0, 8) + '****' + cfg.api_key.slice(-4);
    }
    res.json(cfg || {});
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.put('/api/ai/config', (req, res) => {
  try {
    const allowed = ['provider', 'label', 'api_key', 'base_url', 'model', 'temperature', 'max_tokens', 'system_prompt', 'auto_generate', 'mode', 'assistant_id', 'file_ids'];
    const data = {};
    for (const key of allowed) {
      if (req.body[key] !== undefined) data[key] = req.body[key];
    }
    dbq.updateAIConfig(data);
    sseServer.broadcast('ai_config_updated', {});
    res.json({ success: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.post('/api/ai/config/test', async (req, res) => {
  try {
    const result = await aiService.testConnection(req.body);
    res.json(result);
  } catch (err) {
    res.status(400).json({ error: err.message });
  }
});

app.post('/api/ai/generate', async (req, res) => {
  try {
    const { conversation_id, instruction } = req.body;
    const result = await aiService.generateDraft(conversation_id, { instruction: instruction || '' });
    sseServer.broadcast('ai_draft_created', { conversation_id, draft: result });
    res.status(201).json(result);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.get('/api/ai/drafts/:conversation_id', (req, res) => {
  try {
    const draft = dbq.getLatestDraft(req.params.conversation_id);
    res.json(draft || null);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.post('/api/ai/files/upload', upload.single('file'), async (req, res) => {
  try {
    if (!req.file) return res.status(400).json({ error: '请选择文件' });
    const cfg = dbq.getAIConfig();
    if (!cfg || !cfg.api_key) return res.status(400).json({ error: '请先配置 AI API Key' });
    const result = await aiService.uploadFileToOpenAI(req.file.buffer, req.file.originalname, cfg.api_key, cfg.base_url);
    res.json(result);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.post('/api/ai/assistant', async (req, res) => {
  try {
    const cfg = dbq.getAIConfig();
    if (!cfg || !cfg.api_key) return res.status(400).json({ error: '请先配置 AI API Key' });
    const data = { ...cfg, ...req.body };
    const result = await aiService.createOrUpdateAssistant(data);
    if (result.assistant_id) {
      dbq.updateAIConfig({ assistant_id: result.assistant_id });
    }
    res.json(result);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.delete('/api/ai/files/:fileId', async (req, res) => {
  try {
    const cfg = dbq.getAIConfig();
    if (!cfg || !cfg.api_key) return res.status(400).json({ error: '请先配置 AI API Key' });
    const baseUrl = (cfg.base_url || 'https://api.openai.com/v1').replace(/\/+$/, '');
    const delRes = await fetch(`${baseUrl}/files/${req.params.fileId}`, {
      method: 'DELETE',
      headers: { 'Authorization': `Bearer ${cfg.api_key}` },
      signal: AbortSignal.timeout(10000)
    });
    if (!delRes.ok) {
      const errText = await delRes.text();
      throw new Error(`删除文件失败 (${delRes.status}): ${errText.slice(0, 200)}`);
    }
    res.json({ success: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.get('/api/ai/files', async (req, res) => {
  try {
    const cfg = dbq.getAIConfig();
    if (!cfg || !cfg.api_key) return res.status(400).json({ error: '请先配置 AI API Key' });
    const baseUrl = (cfg.base_url || 'https://api.openai.com/v1').replace(/\/+$/, '');
    const listRes = await fetch(`${baseUrl}/files?purpose=assistants`, {
      headers: { 'Authorization': `Bearer ${cfg.api_key}` },
      signal: AbortSignal.timeout(10000)
    });
    if (!listRes.ok) {
      const errText = await listRes.text();
      throw new Error(`获取文件列表失败 (${listRes.status}): ${errText.slice(0, 200)}`);
    }
    const listData = await listRes.json();
    res.json(listData.data || []);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// ==================== 标签 ====================
app.get('/api/labels', (req, res) => {
  try {
    res.json(dbq.getAllLabels());
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.post('/api/labels', (req, res) => {
  try {
    const { name, color } = req.body;
    if (!name) return res.status(400).json({ error: '标签名不能为空' });
    const id = dbq.createLabel(name, color);
    sseServer.broadcast('labels_updated', {});
    res.status(201).json({ id, name, color: color || '#3b82f6' });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.put('/api/labels/:id', (req, res) => {
  try {
    dbq.updateLabel(parseInt(req.params.id), req.body);
    sseServer.broadcast('labels_updated', {});
    res.json({ success: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.delete('/api/labels/:id', (req, res) => {
  try {
    dbq.deleteLabel(parseInt(req.params.id));
    sseServer.broadcast('labels_updated', {});
    res.json({ success: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// 对话标签关联
app.patch('/api/conversations/:id/after-sales-status', async(req,res,next) => {
  const {afterSalesLabels} = require('./server/after-sales-labels');
  const status = req.body?.status;
  if (status !== '' && !afterSalesLabels.includes(status)) return res.status(400).json({error:'invalid_after_sales_status'});
  try {
    const labels = dbq.setConversationAfterSales(req.params.id,status);
    if (!labels) return res.status(404).json({error:'no_conversation'});
    let review_sync;
    if(status==='无需索评')try{review_sync={status:'synced',...await noReviewSync.sync(req.params.id)};}catch{review_sync={status:'pending'};}
    afterSalesLabelsChanged(req.params.id);
    return res.json({labels,review_sync});
  } catch (error) {
    return next(error);
  }
});

app.put('/api/conversations/:id/labels', (req, res) => {
  try {
    const { label_ids } = req.body;
    dbq.setConversationLabels(req.params.id, label_ids || []);
    const conv = dbq.getConversationById(req.params.id);
    sseServer.broadcast('conversation_updated', { conversation_id: req.params.id });
    res.json(conv);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// ==================== 客户管理 ====================
app.get('/api/customers', (req, res) => {
  try {
    const { search, page = 1, pageSize = 100 } = req.query;
    const result = dbq.getCustomers({ search, page: parseInt(page), pageSize: Math.min(parseInt(pageSize), 200) });
    res.json(result);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.put('/api/customers/:email/notes', (req, res) => {
  try {
    dbq.updateCustomerNotes(req.params.email, req.body.notes || '');
    res.json({ success: true });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// ==================== 统计 ====================
app.get('/api/stats', (req, res) => {
  try {
    res.json(dbq.getStats());
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// ==================== IMAP 手动同步 ====================
app.post('/api/imap/sync', async (req, res) => {
  try {
    res.json({ status: 'started' });
    await imapClient.syncAllMailboxes(db);
  } catch (err) {
    console.error('[IMAP] 手动同步失败:', err.message);
  }
});

// ==================== Shopify 留言 ====================

// 列表
app.get('/api/shopify-messages', (req, res) => {
  try {
    const { status, date_from, date_to, search, after_id, page = 1, pageSize = 100 } = req.query;
    const result = dbq.getShopifyMessages({
      status: status || 'all',
      dateFrom: date_from,
      dateTo: date_to,
      search,
      page: parseInt(page),
      pageSize: Math.max(1, Math.min(parseInt(pageSize) || 100, 200)), afterId: Number(after_id)
    });
    if (after_id) return res.json(result);
    const stats = dbq.getShopifyMessageStats();
    res.json({ ...result, stats });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// 详情
app.get('/api/shopify-messages/:id', (req, res) => {
  try {
    const msg = dbq.getShopifyMessageById(parseInt(req.params.id));
    if (!msg) return res.status(404).json({ error: '留言不存在' });
    res.json(msg);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// 首封留言翻译单独加载，避免翻译超时阻塞详情。
app.post('/api/shopify-messages/:id/first-translation', async (req, res) => {
  try {
    const id = Number(req.params.id);
    if (!dbq.getShopifyMessageById(id)) return res.status(404).json({error:'留言不存在'});
    if (!await ensureShopifyFirstTranslation(db, id)) return res.status(502).json({error:'首封留言翻译暂不可用'});
    const message = dbq.getShopifyMessageById(id);
    const conversation = message.conversation_id
      ? db.prepare('SELECT notes FROM conversations WHERE conversation_id=?').get(message.conversation_id) : null;
    res.json({first_message_translation:message.first_message_translation,notes:message.notes,conversation_notes:conversation?.notes});
  } catch (err) {
    res.status(500).json({error:err.message});
  }
});

// 更新单条
app.patch('/api/shopify-messages/:id', (req, res) => {
  try {
    const { status, notes, notes_base } = req.body;
    dbq.updateShopifyMessage(parseInt(req.params.id), { status, notes, notes_base });
    const msg = dbq.getShopifyMessageById(parseInt(req.params.id));
    sseServer.broadcast('shopify_message_updated', msg);
    res.json(msg);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// 批量更新状态
app.patch('/api/shopify-messages/batch/status', (req, res) => {
  try {
    const { ids, status } = req.body;
    if (!Array.isArray(ids) || ids.length === 0) {
      return res.status(400).json({ error: '请提供留言ID列表' });
    }
    if (!status) return res.status(400).json({ error: '请提供状态' });
    const count = dbq.batchUpdateShopifyMessageStatus(ids, status);
    sseServer.broadcast('shopify_messages_batch_updated', { ids, status });
    res.json({ count, status });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// 处理留言：发送邮件 + 创建对话
app.post('/api/shopify-messages/:id/send', blockProductionEmailInTestMode, upload.any(), blockManualPreviewSend, async (req, res) => {
  try {
    const msgId = parseInt(req.params.id);
    const msg = dbq.getShopifyMessageById(msgId);
    if (!msg) return res.status(404).json({ error: '留言不存在' });
    if (msg.status === '已处理') return res.status(400).json({ error: '该留言已处理' });

    const { subject, body_text, mailbox_email } = req.body;
    if (!body_text || !mailbox_email) {
      return res.status(400).json({ error: '缺少必填字段（邮件正文、发件邮箱）' });
    }

    // 处理附件：直接上传 + 模板附件
    var attachments = req.files || [];
    var templateAttachments = req.body.template_attachments;
    if (templateAttachments) {
      if (typeof templateAttachments === 'string') {
        templateAttachments = templateAttachments.split(',');
      }
      var templateDir = path.join(__dirname, 'data', 'template-attachments');
      if (fs.existsSync(templateDir)) {
        var dirFiles = fs.readdirSync(templateDir);
        for (var ti = 0; ti < templateAttachments.length; ti++) {
          var ta = templateAttachments[ti].trim();
          if (!ta) continue;
          var match = dirFiles.find(function(f) { return f === ta; });
          if (match) {
            attachments.push({
              originalname: ta.replace(/^\d+_/, ''),
              buffer: fs.readFileSync(path.join(templateDir, match)),
              mimetype: 'application/octet-stream'
            });
          }
        }
      }
    }

    const toEmail = msg.email;
    const now = beijingTime();
    const conversationId = prepareShopifyConversation(db, msgId, now, mailbox_email);
    const orderNum = msg.submission_id ? msg.clean_order_number : extractOrderIds([msg.clean_order_number, msg.order_number].join(' '));
    const reviewSource = findLatestAgentReplySource(db, conversationId);
    const parent = dbq.getLatestReceivedEmail(conversationId);
    const inReplyTo = parent?.message_id || '';
    const references = [parent?.references_text, inReplyTo].filter(Boolean).join(' ');
    const outgoingSubject = subject || 'Re: 您的留言';

    // 3. 发送邮件
    let sendResult;
    try {
      sendResult = await smtpClient.sendEmail({
        mailboxEmail: mailbox_email,
        to: toEmail,
        subject: outgoingSubject,
        text: body_text,
        inReplyTo,
        references,
        attachments: attachments.length > 0 ? attachments : undefined
      });
    } catch (sendErr) {
      const failMsgId = '<shopify-' + msg.id + '-fail-' + Date.now() + '@sunvie.com>';
      db.transaction(() => {
        dbq.insertEmail({
          message_id: failMsgId,
          conversation_id: conversationId,
          in_reply_to: inReplyTo,
          references,
          direction: '发',
          to_email: toEmail,
          from_email: mailbox_email,
          email_time: now,
          subject: outgoingSubject,
          body_text: body_text,
          order_ids: orderNum,
          source: 'Shopify留言',
          has_attachments: attachments.length > 0 ? 1 : 0,
          send_status: '发送失败'
        });
        recordReplyDelivery(db, failMsgId, reviewSource, body_text, null);
        retryAttachments.storeRetryAttachments(db, failMsgId, attachments);
        for (const att of attachments) {
          dbq.insertAttachment({
            email_id: failMsgId,
            filename: att.originalname,
            mime_type: att.mimetype || '',
            size: att.size || 0,
            storage_path: ''
          });
        }
      })();
      sseServer.broadcast('shopify_message_send_failed', { id: msgId, error: sendErr.message });
      return res.json({ success: false, error: sendErr.message });
    }

    // 4. 插入"发"方向邮件
    const outMsgId = sendResult.rawMessageId || sendResult.messageId;
    db.transaction(() => {
      dbq.insertEmail({
        message_id: outMsgId,
        conversation_id: conversationId,
        in_reply_to: inReplyTo,
        references,
        direction: '发',
        to_email: toEmail,
        from_email: mailbox_email,
        email_time: now,
        subject: outgoingSubject,
        body_text: body_text,
        order_ids: orderNum,
        source: 'Shopify留言',
        has_attachments: attachments.length > 0 ? 1 : 0,
        send_status: '已发送'
      });
      recordReplyDelivery(db, outMsgId, reviewSource, body_text, beijingTime(), sendResult.deliveredText);
      if (!sendResult.testMode) recordShopifyDelivery(db, conversationId, outMsgId, sendResult.messageId);
      dbq.upsertConversationFromEmail({ conversation_id: conversationId, direction: '发', email_time: now, subject: outgoingSubject, body_text });
      dbq.updateShopifyMessage(msgId, { status: '已处理', conversation_id: conversationId });
    })();
    if (attachments.length > 0) {
      for (const att of attachments) {
        dbq.insertAttachment({
          email_id: outMsgId,
          filename: att.originalname,
          mime_type: att.mimetype || '',
          size: att.size || 0,
          storage_path: ''
        });
      }
    }

    // 6. 更新跨渠道标记
    dbq.updateCrossChannelTags(toEmail);

    sseServer.broadcast('shopify_message_sent', {
      id: msgId,
      conversation_id: conversationId,
      message_id: sendResult.rawMessageId || sendResult.messageId
    });

    res.json({
      success: true,
      conversation_id: conversationId,
      message_id: sendResult.rawMessageId || sendResult.messageId
    });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});


// ==================== 翻译 ====================
const { translateWithFallback, translationLanguages } = require('./server/translation-fallback');
app.post('/api/translate', async (req, res) => {
  const text = req.body?.text;
  if (typeof text !== 'string' || !text.trim()) {
    return res.status(400).json({ error: '缺少文本' });
  }
  const languages=translationLanguages(req.body);
  if(!languages)return res.status(400).json({error:'不支持的翻译方向'});
  try {
    const translated = await translateWithFallback(text,fetch,languages);
    return res.json({ translated, original: text });
  } catch {
    return res.status(502).json({ error: '翻译服务不可用' });
  }
});

// ==================== 附件 ====================

var NAS_ATTACH_BASE = path.join(__dirname, 'data', 'local-storage', 'attachments') + '/';
var LOCAL_ATTACH_BASE = path.join(__dirname, 'data', 'attachments') + '/';

// NAS 可达性缓存 —— 用 Promise.race 超时机制避免阻塞事件循环
var nasReachable = false;
var nasLastCheck = 0;
var nasCheckPromise = null;

function checkNasAsync() {
  return new Promise(function(resolve) {
    var settled = false;
    var timer = setTimeout(function() {
      if (!settled) { settled = true; resolve(false); }
    }, 4000);
    fs.promises.access(NAS_ATTACH_BASE).then(function() {
      if (!settled) { settled = true; clearTimeout(timer); resolve(true); }
    }).catch(function() {
      if (!settled) { settled = true; clearTimeout(timer); resolve(false); }
    });
  });
}

// 获取 NAS 状态（缓存 30 秒）
async function getNasReachableAsync() {
  if (nasCheckPromise) {
    return nasCheckPromise;
  }
  var now = Date.now();
  if (now - nasLastCheck < 30000) {
    return nasReachable;
  }
  nasCheckPromise = checkNasAsync().then(function(ok) {
    nasReachable = ok;
    nasLastCheck = Date.now();
    nasCheckPromise = null;
    if (!ok) console.warn('[Attach] NAS 不可达，使用本地回退');
    return ok;
  });
  return nasCheckPromise;
}

// 读取文件（异步，避免阻塞事件循环）
function serveFileAsync(res, filePath, att, isInline) {
  fs.promises.readFile(filePath).then(function(buf) {
    res.setHeader('Content-Type', att.mime_type || 'application/octet-stream');
    res.setHeader('Content-Disposition', isInline ? 'inline' : 'attachment; filename="' + encodeURIComponent(att.filename) + '"');
    res.setHeader('Content-Length', buf.length);
    res.end(buf);
  }).catch(function(e) {
    if (!res.headersSent) res.status(500).json({ error: '读取文件失败: ' + e.message });
  });
}

app.get('/api/attachments/:id', async function(req, res) {
  try {
    var att = getDB().prepare('SELECT * FROM attachments WHERE id = ?').get(parseInt(req.params.id));
    if (!att) return res.status(404).json({ error: '附件不存在' });

    var filePath = att.storage_path;
    var preview = req.query.preview === '1';
    var inlineTypes = ['image/jpeg', 'image/png', 'image/gif', 'image/webp', 'image/svg+xml', 'application/pdf'];
    var isInline = preview && inlineTypes.includes(att.mime_type);

    // 先检查本地路径（始终安全，sync 也不会阻塞）
    var localPath = filePath.replace(NAS_ATTACH_BASE, LOCAL_ATTACH_BASE);
    var fileExists = false;
    try { fileExists = fs.existsSync(localPath); } catch (e) { fileExists = false; }

    if (fileExists) {
      filePath = localPath;
    } else if (filePath.indexOf(NAS_ATTACH_BASE) === 0) {
      // 本地没有，检查 NAS 是否可达
      var nasOk = await getNasReachableAsync();
      if (nasOk) {
        try { fileExists = fs.existsSync(filePath); } catch (e) { fileExists = false; }
        if (!fileExists) return res.status(404).json({ error: '文件未找到' });
      } else {
        return res.status(404).json({ error: '文件未找到（NAS 不可用）' });
      }
    }

    if (!fileExists) return res.status(404).json({ error: '文件未找到' });

    if (preview && (/^image\/tiff?$/i.test(att.mime_type || '') || /\.tiff?$/i.test(att.filename || ''))) {
      const python = process.env.IMAGE_ORDER_OCR_PYTHON || path.join(__dirname,
        process.platform === 'win32' ? 'tmp/ocr-runtime/env/Scripts/python.exe' : 'tmp/ocr-runtime/env/bin/python');
      const png = await new Promise((resolve, reject) => {
        require('node:child_process').execFile(python,
          [path.join(__dirname, 'tools/mail_image_ocr_worker.py'), '--preview-tiff', filePath],
          { encoding: 'buffer', timeout: 20000, maxBuffer: 20 * 1024 * 1024, windowsHide: true },
          (error, stdout) => error ? reject(new Error('TIFF 预览失败，请下载原始附件查看')) : resolve(stdout));
      });
      res.set('Cache-Control', 'private, no-store');
      return res.type('png').send(png);
    }
    serveFileAsync(res, filePath, att, isInline);
  } catch (err) {
    if (!res.headersSent) res.status(500).json({ error: err.message });
  }
});

// ==================== 健康检查 ====================
app.get('/api/health', (req, res) => {
  res.json({ status: 'ok', time: beijingTime(), image_order_ocr: imageOrderService.runtimeStatus() });
});

// ==================== 前端页面 ====================
app.get('/', (req, res) => {
  res.sendFile(path.join(__dirname, 'frontend', 'index.html'));
});

// ==================== 启动 ====================

// 日志轮转：保留最近 100 个日志文件
const LOG_DIR = path.resolve(__dirname, 'logs');
const LOG_FILE = path.join(LOG_DIR, 'server.log');
const MAX_LOGS = 100;

(function rotateLogs() {
  if (!fs.existsSync(LOG_DIR)) fs.mkdirSync(LOG_DIR, { recursive: true });
  const files = fs.readdirSync(LOG_DIR).filter(f => /^server\.log(\.\d+)?$/.test(f)).sort();
  while (files.length >= MAX_LOGS) {
    fs.unlinkSync(path.join(LOG_DIR, files.shift()));
  }
  if (fs.existsSync(LOG_FILE)) {
    const seq = files.filter(f => f !== 'server.log').length + 1;
    fs.renameSync(LOG_FILE, path.join(LOG_DIR, 'server.log.' + seq));
  }
})();

// 数据库备份（每 30 天）
const BACKUP_DIR = path.join(__dirname, 'data', 'local-storage', 'backups');
const NAS_BACKUP_CHECK = path.join(__dirname, 'data', 'local-storage', '.nas_check');

function isNasWritable() {
  try {
    if (!fs.existsSync(path.dirname(NAS_BACKUP_CHECK))) return false;
    fs.writeFileSync(NAS_BACKUP_CHECK, String(Date.now()));
    return true;
  } catch (e) {
    return false;
  }
}
const BACKUP_MARKER = path.join(LOG_DIR, '.last_backup');

function tryBackup() {
  try {
    if (!isNasWritable()) { console.log('[Backup] NAS 不可用，跳过备份'); return; }

    const now = Date.now();
    let lastBackup = 0;
    if (fs.existsSync(BACKUP_MARKER)) {
      lastBackup = parseInt(fs.readFileSync(BACKUP_MARKER, 'utf8')) || 0;
    }
    if (now - lastBackup < 30 * 24 * 3600 * 1000) return;

    if (!fs.existsSync(BACKUP_DIR)) fs.mkdirSync(BACKUP_DIR, { recursive: true });
    const ts = new Date().toISOString().replace(/[:.]/g, '-').substring(0, 19);
    const dest = path.join(BACKUP_DIR, 'after-service-' + ts + '.db');
    fs.copyFileSync(DB_PATH, dest);
    fs.writeFileSync(BACKUP_MARKER, String(now));
    const backups = fs.readdirSync(BACKUP_DIR).filter(f => f.endsWith('.db')).sort();
    while (backups.length > 12) { fs.unlinkSync(path.join(BACKUP_DIR, backups.shift())); }
    console.log('[Backup] 数据库已备份: ' + dest);
  } catch (e) { console.error('[Backup] 失败:', e.message); }
}
setInterval(tryBackup, 24 * 3600 * 1000); // 每天检查一次


app.post('/api/shopify-messages/:id/agent-conversation', async (req, res) => {
  let cid;
  try {
    cid = prepareShopifyConversation(db, req.params.id, beijingTime());
  } catch (error) {
    if (error.message === 'shopify_message_not_found') return res.status(404).json({ error: '留言不存在' });
    if (error.message === 'shopify_message_empty') return res.status(400).json({ error: '缺少留言内容' });
    return res.status(500).json({ error: '无法创建售后会话' });
  }
  try {
    if (dbq.getLatestReceivedEmail(cid)?.order_ids) await syncOrderItems(cid);
  } catch (error) {
    console.warn('[Shopify Agent] order sync unavailable:', error.message);
  }
  res.json({ conversation_id: cid });
});

// ==================== 领星订单查询 ====================
app.get('/api/conversations/:id/image-orders',(req,res)=>{
 try{res.json(require('./server/image-order-view').readImageOrders(db,req.params.id));}
 catch{res.status(500).json({error:'image_order_status_failed'});}
});
app.post('/api/conversations/:id/image-orders/resolve',async(req,res)=>{
 try{res.json(await imageOrderService.resolve(req.params.id,req.body||{}));}
 catch(e){
  const allowed=['not_found','version_changed','review_context_changed','actor_required','invalid_action','candidate_not_found','order_not_verified','invalid_order_candidate','newer_message_requires_review','order_query_timeout'];
  const status=e.message==='not_found'?404:e.message==='order_query_timeout'?504:['version_changed','review_context_changed'].includes(e.message)?409:allowed.includes(e.message)?400:502;
  res.status(status).json({error:allowed.includes(e.message)?e.message:'image_order_verification_failed'});
 }
});
app.post('/api/conversations/:id/review-feedback', (req, res) => {
  const {rating, comment, suggestion_id = null} = req.body || {};
  const text = typeof comment === 'string' ? comment.trim() : '';
  if (!['satisfied', 'adjust'].includes(rating) || text.length > 2000 ||
      (rating === 'adjust' && !text) ||
      (suggestion_id !== null && (!Number.isSafeInteger(suggestion_id) || suggestion_id < 1))) {
    return res.status(400).json({error: '请检查反馈内容后再提交'});
  }
  try {
    const id = dbq.saveReviewFeedback(db, req.params.id, {rating, comment: text, suggestion_id});
    if (id === null) return res.status(404).json({error: '会话或草稿已不存在，请刷新页面'});
    res.status(201).json({id});
  } catch (error) {
    console.error('[review-feedback]', error.code || error.name);
    res.status(500).json({error: '反馈暂时无法保存'});
  }
});

app.get('/api/conversations/:id/workcard',(req,res)=>{
 try{res.json(readCard(db,req.params.id));}catch(e){res.status(e.message==='not_found'?404:500).json({error:'workcard_unavailable'});}
});
app.get('/api/conversations/:id/workcard/evidence/:evidenceId',(req,res)=>{
 try{res.json(readEvidence(db,req.params.id,req.params.evidenceId));}catch(_){res.status(404).json({error:'evidence_not_found'});}
});
app.post('/api/conversations/:id/workcard/review',async(req,res)=>{
 try{
  const input=req.body||{};
  let attachment=null;
  if(input.action==='approve'&&input.manual_attachment_preview_id){
   const id=input.manual_attachment_preview_id;
   const prepared=await manualAttachments.asMailAttachment(id);
   attachment={id,sku:prepared.sku,sha256:prepared.sha256};
  }
  res.json(reviewCard(db,req.params.id,input,attachment));
 }catch(e){
  const attachmentErrors=['manual_attachment_sku_mismatch','manual_attachment_already_reserved',
   'preview_not_found','prepared_attachment_changed','product_changed','manual_mapping_changed','source_changed','invalid_preview_id','invalid_preview_manifest'];
  if(attachmentErrors.includes(e.message))return res.status(409).json({error:e.message});
  const allowed=['version_conflict','draft_stale','knowledge_version_changed','idempotency_conflict','reviewer_required','reason_required_or_too_long','invalid_action','invalid_draft','invalid_citation','no_current_issue','step_not_found','issue_not_found','invalid_request_key','not_found'];
  res.status(['version_conflict','draft_stale','knowledge_version_changed','idempotency_conflict'].includes(e.message)?409:allowed.includes(e.message)?400:500).json({error:allowed.includes(e.message)?e.message:'review_failed'});
 }
});
app.post('/api/conversations/:id/order-items/sync', async (req, res) => {
  try {
    const results = await syncOrderItems(req.params.id, req.body?.order_ids, req.body?.force === true);
    res.json({ success: results.every(item => item.status === 'ok'), data: results });
  } catch (e) {
    const status = e.message === 'no_conversation' ? 404 : e.message === 'order_not_associated_or_invalid' ? 400 : 502;
    res.status(status).json({ error: status === 502 ? 'order_item_sync_failed' : e.message });
  }
});

app.post('/api/conversations/:id/order-items/associate',async (req,res) => {
  const orderId = typeof req.body?.order_id === 'string' ? req.body.order_id.trim() : '';
  try {
    const orderIds = await syncOrderItems.associate(req.params.id,orderId);
    const canonicalOrderId = require('./server/order-item-sync').normalizeOrderId(orderId);
    const data = require('./server/order-items-view').readOrderItems(db,req.params.id)
      .filter(item=>item.order_id === canonicalOrderId);
    res.json({order_id:canonicalOrderId,order_ids:orderIds,data});
  } catch (error) {
    const status = {invalid_order_id:400,no_conversation:404,order_not_found:404}[error.message] || 502;
    res.status(status).json({error:status === 502 ? 'order_item_sync_failed' : error.message});
  }
});

app.get('/api/conversations/:id/order-items', (req, res) => {
  const conversation = db.prepare('SELECT conversation_id FROM conversations WHERE conversation_id=?').get(req.params.id);
  if (!conversation) return res.status(404).json({ error: 'no_conversation' });
  res.json({ data: require('./server/order-items-view').readOrderItems(db,req.params.id),
    sync: db.prepare('SELECT * FROM order_item_sync WHERE conversation_id=?').all(req.params.id) });
});

app.get('/api/conversations/:id/service-issues', (req, res) => {
  const id=req.params.id;
  if (!db.prepare('SELECT 1 FROM conversations WHERE conversation_id=?').get(id)) return res.status(404).json({error:'no_conversation'});
  const issues=db.prepare(`SELECT i.*,o.sku,o.order_id FROM service_issue i JOIN order_item o ON o.id=i.order_item_id
    WHERE i.conversation_id=? ORDER BY i.is_current DESC,i.id`).all(id);
  const steps=db.prepare(`SELECT s.* FROM service_step s JOIN service_issue i ON i.id=s.issue_id WHERE i.conversation_id=? ORDER BY s.issue_id,s.ordinal`).all(id);
  const requests=db.prepare('SELECT * FROM service_issue_request WHERE conversation_id=? ORDER BY id').all(id);
  res.json({issues,steps,requests});
});

app.post('/api/conversations/:id/service-issues/:issueId/select', (req, res) => {
  const id=Number(req.params.issueId);
  if (!Number.isSafeInteger(id) || id<=0) return res.status(400).json({error:'invalid_issue_id'});
  const issue=db.prepare(`SELECT i.id FROM service_issue i JOIN order_item o ON o.id=i.order_item_id
    WHERE i.id=? AND i.conversation_id=? AND o.active=1 AND i.status NOT IN ('resolved','closed')`).get(id,req.params.id);
  if (!issue) return res.status(404).json({error:'open_issue_not_found'});
  db.transaction(()=>{
    db.prepare('UPDATE service_issue SET is_current=0 WHERE conversation_id=?').run(req.params.id);
    db.prepare('UPDATE service_issue SET is_current=1 WHERE id=?').run(id);
  })();
  res.json({success:true,current_issue_id:id});
});

app.use('/api', require('./server/order-lookup-routes').createOrderLookupRouter({
  queryOrder: orderId => lingxingApi.queryOrderForDisplay(orderId),
}));

app.put('/api/conversations/:id/orders', (req, res) => {
  try {
    var id = req.params.id;
    var orders = req.body.orders || [];

    var del = db.prepare('DELETE FROM orders WHERE conversation_id = ?');
    del.run(id);

    var ins = db.prepare('INSERT OR REPLACE INTO orders (conversation_id, order_id, product_name, purchase_date, order_amount) VALUES (?, ?, ?, ?, ?)');
    for (var i = 0; i < orders.length; i++) {
      var o = orders[i];
      ins.run(id, o.order_id, o.product_name || '', o.purchase_date || '', o.order_amount || '');
    }

    db.prepare("UPDATE conversations SET updated_at=datetime('now','localtime') WHERE conversation_id=?").run(id);
    res.json({ success: true });
  } catch (e) {
    console.error('[Orders] 保存失败:', e.message);
    res.status(500).json({ error: e.message });
  }
});

app.get('/api/conversations/:id/orders', (req, res) => {
  try {
    var rows = db.prepare('SELECT order_id, product_name, purchase_date, order_amount FROM orders WHERE conversation_id = ? ORDER BY id').all(req.params.id);
    res.json({ data: rows });
  } catch (e) {
    res.status(500).json({ error: e.message });
  }
});

function startShopifySheetsSync() {
  try {
    const cfg = JSON.parse(require('fs').readFileSync(require('path').resolve(__dirname, 'config.json'), 'utf-8'));
    const syncInterval = (cfg.google_sheets?.sync_interval_minutes || 5) * 60 * 1000;

    setTimeout(() => {
      gss.syncShopifyMessages(dbq).then(result => {
        console.log('[Sheets] 首次同步完成: 新增 ' + (result?.newCount || 0) + ' 条');
        if (result?.newCount > 0) {
          sseServer.broadcast('shopify_synced', { newCount: result.newCount });
          if (result.newMessages) {
            for (const msg of result.newMessages) {
              feishu.sendNewShopifyMessageNotification(msg).catch(err => console.error('[Feishu] 留言通知失败:', err.message));
            }
          }
        }
      }).catch(err => {
        console.error('[Sheets] 首次同步失败:', err.message);
      });
    }, 5000);

    setInterval(() => {
      gss.syncShopifyMessages(dbq).then(result => {
        if (result?.newCount > 0) {
          console.log('[Sheets] 定时同步: 新增 ' + result.newCount + ' 条');
          sseServer.broadcast('shopify_synced', { newCount: result.newCount });
          if (result.newMessages) {
            for (const msg of result.newMessages) {
              feishu.sendNewShopifyMessageNotification(msg).catch(err => console.error('[Feishu] 留言通知失败:', err.message));
            }
          }
        }
      }).catch(err => {
        console.error('[Sheets] 定时同步失败:', err.message);
      });
    }, syncInterval);
  } catch (e) {
    console.error('[Sheets] 同步启动失败:', e.message);
  }
}

app.listen(PORT, '0.0.0.0', () => {
  setInterval(()=>void afterSalesResults.checkNext().catch(error=>{
    console.warn('[AfterSales] Logistics check failed:', error.message);
  }),60_000).unref();
  const translationKey = process.env.GOOGLE_TRANSLATE_API_KEY?.trim();
  if (translationKey) {
    try {
      const { startTranslationService } = require('./tools/translation-v2-sandbox');
      const translation = startTranslationService(translationKey);
      translation.on('listening', () => console.log('[translate] v2 listening on 127.0.0.1:3106'));
      translation.on('error', error => console.warn('[translate] v2 listener unavailable:', error.code));
    } catch {
      console.warn('[translate] v2 startup failed. Legacy fallback remains available.');
    }
  }
  console.log('[Server] 售后邮件回复系统已启动: http://0.0.0.0:' + PORT);


  // Default on during the Forms cutover. This switch only controls the old Sheets intake.
  if (process.env.SHOPIFY_SHEETS_SYNC_ENABLED !== 'false') startShopifySheetsSync();

  // 启动 IDLE 实时监听（所有启用的邮箱）
  imapClient.startAllIdleMonitors(db);

  // 定时同步作为兜底：每 5 分钟拉最近 100 封
  const SYNC_INTERVAL = 5 * 60 * 1000;
  setTimeout(() => {
    imapClient.syncAllMailboxes(db).catch(err => {
      console.error('[IMAP] 初始同步失败:', err.message);
    });
  }, 30000); // 首次延迟 30 秒，让 IDLE 先建立

  setInterval(() => {
    imapClient.syncAllMailboxes(db).catch(err => {
      console.error('[IMAP] 定时同步失败:', err.message);
    });
  }, SYNC_INTERVAL);
});
