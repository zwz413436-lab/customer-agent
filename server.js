const express = require('express');
const cors = require('cors');
const path = require('path');
const fs = require('fs');
const { initDatabase, getDB, beijingTime } = require('./server/database');
const dbq = require('./server/db-queries');
const sseServer = require('./server/sse-server');
const smtpClient = require('./server/smtp-client');
const aiService = require('./server/ai-service');
const lingxingApi = require('./server/lingxing-api');
const imapClient = require('./server/imap-client');
const gss = require('./server/google-sheets-sync');
const feishu = require('./server/feishu-notify');

const app = express();
const PORT = process.env.PORT || 3000;
const DB_PATH = path.resolve(__dirname, 'data', 'after-service.db');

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
    const sms = db.prepare(`SELECT id, order_number, message FROM shopify_messages WHERE clean_order_number IS NULL OR clean_order_number = ''`).all();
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
app.use(cors());
app.use(express.json({ limit: '10mb' }));
app.use(express.urlencoded({ extended: true }));
app.use(express.static(path.join(__dirname)));
app.use('/frontend', express.static(path.join(__dirname, 'frontend')));

// ==================== SSE 端点 ====================
app.get('/api/sse', (req, res) => {
  sseServer.addClient(res);
});

// ==================== 对话 ====================
app.get('/api/conversations', (req, res) => {
  try {
    const { status, source, search, label, page = 1, pageSize = 100 } = req.query;
    const result = dbq.getConversations({
      status, source, search, label,
      page: parseInt(page),
      pageSize: Math.min(parseInt(pageSize), 200)
    });
    const stats = dbq.getStats();
    res.json({ ...result, pending_count: stats.pending });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.get('/api/conversations/:id', (req, res) => {
  try {
    const conv = dbq.getConversationById(req.params.id);
    if (!conv) return res.status(404).json({ error: '对话不存在' });
    res.json(conv);
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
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
    const { status, notes } = req.body;
    dbq.updateConversation(req.params.id, { status, notes });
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
app.post('/api/emails/send', upload.any(), async (req, res) => {
  try {
    const { conversation_id, to_email, subject, body_text, in_reply_to, references, mailbox_email } = req.body;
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

    let result;
    try {
      result = await smtpClient.sendEmail({
        mailboxEmail: mailbox_email,
        to: to_email,
        subject: subject || '',
        text: body_text || '',
        inReplyTo: in_reply_to,
        references,
        attachments
      });
    } catch (sendErr) {
      // 发送失败：写库记录
      const failMessageId = '<' + Date.now() + '-fail-' + Math.random().toString(36).slice(2, 10) + '@' + (mailbox_email.split('@')[1] || 'local') + '>';

      const now = beijingTime();
      const mailbox = dbq.getMailboxByEmail(mailbox_email);
      const emailData = {
        message_id: failMessageId,
        conversation_id,
        in_reply_to: in_reply_to || '',
        references: references || '',
        direction: '发',
        to_email,
        from_email: mailbox_email,
        customer_name: '',
        email_time: now,
        subject: subject || '',
        body_text: body_text || '',
        order_ids: '',
        source: mailbox?.name || '',
        has_attachments: attachments.length > 0 ? 1 : 0,
        send_status: '发送失败'
      };

      const transaction = db.transaction(() => {
        dbq.insertEmail(emailData);
        dbq.upsertConversationFromEmail(emailData);
        if (attachments.length > 0) {
          for (const att of attachments) {
            dbq.insertAttachment({
              email_id: failMessageId,
              filename: att.originalname,
              mime_type: att.mimetype,
              size: att.size,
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
      in_reply_to: in_reply_to || '',
      references: references || '',
      direction: '发',
      to_email,
      from_email: mailbox_email,
      customer_name: '',
      email_time: now,
      subject: subject || '',
      body_text: body_text || '',
      order_ids: '',
      source: mailbox?.name || '',
      has_attachments: attachments.length > 0 ? 1 : 0,
      send_status: '已发送'
    };

    const transaction = db.transaction(() => {
      dbq.insertEmail(emailData);
      dbq.upsertConversationFromEmail(emailData);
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

    sseServer.broadcast('email_sent', { message_id: result.rawMessageId || result.messageId, conversation_id });
    res.json({ message_id: result.rawMessageId || result.messageId, send_status: '已发送' });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.post('/api/emails/retry', async (req, res) => {
  try {
    const { message_id } = req.body;
    const email = dbq.getEmailByMessageId(message_id);
    if (!email) return res.status(404).json({ error: '邮件不存在' });
    if (email.send_status !== '发送失败') return res.status(400).json({ error: '该邮件不是发送失败状态' });

    // 确定发件邮箱
    const mailbox = dbq.getMailboxByEmail(email.from_email);
    if (!mailbox) return res.status(404).json({ error: '发件邮箱未找到' });

    try {
      await smtpClient.sendEmail({
        mailboxEmail: mailbox.email,
        to: email.to_email,
        subject: email.subject,
        text: email.body_text,
        inReplyTo: email.in_reply_to,
        references: email.references_text
      });

      dbq.updateEmailSendStatus(message_id, '已发送');
      sseServer.broadcast('email_sent', { message_id, conversation_id: email.conversation_id });
      res.json({ message_id, send_status: '已发送' });
    } catch (sendErr) {
      sseServer.broadcast('email_send_failed', { message_id, conversation_id: email.conversation_id, error: sendErr.message });
      res.json({ message_id, send_status: '发送失败', error: sendErr.message });
    }
  } catch (err) {
    res.status(500).json({ error: err.message });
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
    const { status, date_from, date_to, search, page = 1, pageSize = 100 } = req.query;
    const result = dbq.getShopifyMessages({
      status: status || 'all',
      dateFrom: date_from,
      dateTo: date_to,
      search,
      page: parseInt(page),
      pageSize: Math.min(parseInt(pageSize), 200)
    });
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

// 更新单条
app.patch('/api/shopify-messages/:id', (req, res) => {
  try {
    const { status, notes } = req.body;
    dbq.updateShopifyMessage(parseInt(req.params.id), { status, notes });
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
app.post('/api/shopify-messages/:id/send', upload.any(), async (req, res) => {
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
    const conversationId = 'shopify_' + msg.id;
    const now = beijingTime();
    const orderNum = msg.clean_order_number || msg.order_number;

    // 1. 创建 conversation
    db.prepare(`INSERT OR IGNORE INTO conversations (conversation_id, email, customer_name, status, last_update_time, source, last_subject, body_text, order_ids, incoming_count, outgoing_count)
      VALUES (?, ?, ?, '已回复', ?, 'Shopify留言', ?, ?, ?, 1, 1)`).run(
      conversationId, toEmail, msg.full_name, now,
      subject || '', msg.message, orderNum
    );

    // 2. 插入"收"方向虚拟邮件（原始留言）
    const inMsgId = '<shopify-' + msg.id + '-in-' + Date.now() + '@sunvie.com>';
    dbq.insertEmail({
      message_id: inMsgId,
      conversation_id: conversationId,
      direction: '收',
      to_email: mailbox_email,
      from_email: toEmail,
      customer_name: msg.full_name,
      email_time: msg.submit_time_clean || now,
      subject: subject || 'Shopify留言: ' + (orderNum || ''),
      body_text: msg.message,
      order_ids: orderNum,
      source: 'Shopify留言',
      has_attachments: 0
    });

    // 3. 发送邮件
    let sendResult;
    try {
      sendResult = await smtpClient.sendEmail({
        mailboxEmail: mailbox_email,
        to: toEmail,
        subject: subject || 'Re: 您的留言',
        text: body_text,
        attachments: attachments.length > 0 ? attachments : undefined
      });
    } catch (sendErr) {
      const failMsgId = '<shopify-' + msg.id + '-fail-' + Date.now() + '@sunvie.com>';
      dbq.insertEmail({
        message_id: failMsgId,
        conversation_id: conversationId,
        direction: '发',
        to_email: toEmail,
        from_email: mailbox_email,
        email_time: now,
        subject: subject || '',
        body_text: body_text,
        order_ids: orderNum,
        source: 'Shopify留言',
        has_attachments: attachments.length > 0 ? 1 : 0,
        send_status: '发送失败'
      });
      if (attachments.length > 0) {
        for (const att of attachments) {
          dbq.insertAttachment({
            email_id: failMsgId,
            filename: att.originalname,
            mime_type: att.mimetype || '',
            size: att.size || 0,
            storage_path: ''
          });
        }
      }
      sseServer.broadcast('shopify_message_send_failed', { id: msgId, error: sendErr.message });
      return res.json({ success: false, error: sendErr.message });
    }

    // 4. 插入"发"方向邮件
    const outMsgId = sendResult.rawMessageId || sendResult.messageId;
    dbq.insertEmail({
      message_id: outMsgId,
      conversation_id: conversationId,
      direction: '发',
      to_email: toEmail,
      from_email: mailbox_email,
      email_time: now,
      subject: subject || '',
      body_text: body_text,
      order_ids: orderNum,
      source: 'Shopify留言',
      has_attachments: attachments.length > 0 ? 1 : 0,
      send_status: '已发送'
    });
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

    // 5. 更新留言状态
    dbq.updateShopifyMessage(msgId, { status: '已处理', conversation_id: conversationId });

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
app.post('/api/translate', async (req, res) => {
  try {
    const { text } = req.body;
    if (!text) return res.status(400).json({ error: '缺少文本' });

    const url = 'https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=zh-CN&dt=t&q=' + encodeURIComponent(text);
    const resp = await fetch(url, { signal: AbortSignal.timeout(10000) });

    if (!resp.ok) return res.status(502).json({ error: '翻译服务不可用' });

    const data = await resp.json();
    // Google 返回格式: [[["译文","原文",...]], null, "en"]
    const translated = (data[0] || []).map(part => part[0]).join('');

    res.json({ translated, original: text });
  } catch (err) {
    res.status(500).json({ error: err.message });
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

    serveFileAsync(res, filePath, att, isInline);
  } catch (err) {
    if (!res.headersSent) res.status(500).json({ error: err.message });
  }
});

// ==================== 健康检查 ====================
app.get('/api/health', (req, res) => {
  res.json({ status: 'ok', time: beijingTime() });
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


// AI 生成（Shopify 留言专用）
app.post('/api/ai/generate-for-shopify', async (req, res) => {
  try {
    const { message_id, customer_name, order_number, message, instruction } = req.body;
    if (!message) return res.status(400).json({ error: '缺少留言内容' });

    const aiConfig = dbq.getAIConfig();
    if (!aiConfig || !aiConfig.api_key) return res.status(400).json({ error: 'AI API Key 未配置' });

    const messages = [
      { role: 'system', content: aiConfig.system_prompt || '你是售后客服助手。请根据客户留言内容，生成专业友好的回复邮件。' },
      { role: 'user', content: '客户留言: 客户名称: ' + (customer_name || '未知') + ' 订单号: ' + (order_number || '无') + ' 内容: ' + message }
    ];

    var genPrompt = '请根据以上客户留言生成一封专业的回复邮件。';
    if (instruction) genPrompt += ' 补充要求: ' + instruction;
    messages.push({ role: 'user', content: genPrompt });

    const baseUrl = (aiConfig.base_url || 'https://api.openai.com/v1').replace(/\/+$/, '');
    const url = baseUrl + '/chat/completions';

    const body = {
      model: aiConfig.model || 'gpt-4.1-mini',
      messages,
      temperature: aiConfig.temperature ?? 0.7,
      max_completion_tokens: aiConfig.max_tokens || 2000
    };

    const aiRes = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + aiConfig.api_key },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(60000)
    });

    if (!aiRes.ok) {
      const errText = await aiRes.text();
      throw new Error('AI API 错误 (' + aiRes.status + '): ' + errText.slice(0, 200));
    }

    const data = await aiRes.json();
    const draftText = data.choices?.[0]?.message?.content || '';
    const tokensUsed = data.usage?.total_tokens || 0;

    res.json({ draft_text: draftText, model: aiConfig.model, tokens_used: tokensUsed });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});


// ==================== 领星订单查询 ====================
app.post('/api/orders/query', async (req, res) => {
  try {
    const { order_id } = req.body || {};
    if (!order_id) return res.status(400).json({ error: '缺少 order_id' });

    // 支持逗号、换行、空格分隔的多个订单号
    const orderIds = order_id.split(/[,，\s]+/).map(function(s) { return s.trim(); }).filter(Boolean);
    const results = [];

    for (var i = 0; i < orderIds.length; i++) {
      var oid = orderIds[i];
      try {
        var result = await lingxingApi.queryOrderWithFallback(oid);
        if ((result.code === 0 || result.code === '0' || result.code === '200') && result.data && result.data.length > 0) {
          var order = result.data[0];
          var purchaseDate = (order.purchase_date_local || '').substring(0, 10);
          var orderAmount = (order.icon || '') + ' ' + (order.order_total_amount || '0.00');
          var items = order.item_list || [];
          if (items.length === 0) {
            results.push({ order_id: oid, product_name: '', purchase_date: purchaseDate, order_amount: orderAmount });
          } else {
            for (var j = 0; j < items.length; j++) {
              results.push({
                order_id: oid,
                product_name: items[j].product_name || items[j].title || '',
                purchase_date: purchaseDate,
                order_amount: orderAmount,
              });
            }
          }
        } else {
          results.push({ order_id: oid, product_name: '', purchase_date: '', order_amount: '', error: result.msg || '未找到' });
        }
      } catch (e2) {
        results.push({ order_id: oid, product_name: '', purchase_date: '', order_amount: '', error: e2.message });
      }
    }

    res.json({ success: true, data: results });
  } catch (e) {
    console.error('[OrderQuery] 查询失败:', e.message);
    res.status(502).json({ error: e.message });
  }
});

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

app.listen(PORT, '0.0.0.0', () => {
  console.log('[Server] 售后邮件回复系统已启动: http://0.0.0.0:' + PORT);


  // 启动 Google Sheets 同步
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
