const { ImapFlow } = require('imapflow');
const fs = require('fs');
const path = require('path');
const dayjs = require('dayjs');
const utc = require('dayjs/plugin/utc');
const timezone = require('dayjs/plugin/timezone');
const { parseEmail } = require('./mail-parser');
const { recordShopifyDelivery, resolveShopifySentThread, resolveInboundThread } = require('./shopify-agent');
const { getMailboxes, getEmailByMessageId, insertEmail, insertAttachment, upsertConversationFromEmail } = require('./db-queries');
const sseServer = require('./sse-server');
const feishu = require('./feishu-notify');
const { enqueueMailRun } = require('./agent-mail-run');
const { isAgentAutoTriggerEnabled } = require('./agent-auto-trigger');
const { enqueueMailImages } = require('./image-order-intake');
const crypto = require('crypto');

dayjs.extend(utc);
dayjs.extend(timezone);

const ATTACH_BASE = path.resolve(__dirname, '..', 'data', 'local-storage', 'attachments');
const LOCAL_ATTACH_BASE = path.resolve(__dirname, '..', 'data', 'attachments');
const NAS_CHECK_FILE = path.join(ATTACH_BASE, '.nas_check');

function isNasAvailable() {
  try {
    if (!fs.existsSync(ATTACH_BASE)) return false;
    fs.writeFileSync(NAS_CHECK_FILE, String(Date.now()));
    return true;
  } catch (e) {
    return false;
  }
}

function getActiveAttachBase() {
  if (isNasAvailable()) return ATTACH_BASE;
  console.warn('[Attach] NAS 不可用，附件暂存本地: ' + LOCAL_ATTACH_BASE);
  return LOCAL_ATTACH_BASE;
}
const IDLE_RECONNECT_DELAY = 10000;   // IDLE断线后10秒重连

// 存储每个邮箱的 IDLE 控制对象，用于管理监听生命周期
const idleControllers = {};

function ensureDir(dir) {
  if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
}

function getAttachDir() {
  const month = dayjs().tz('Asia/Shanghai').format('YYYY-MM');
  const base = getActiveAttachBase();
  const dir = path.join(base, month);
  ensureDir(dir);
  return dir;
}

function saveAttachmentFile(attachment) {
  try {
    const dir = getAttachDir();
    const safeName = attachment.filename.replace(/[\\/:*?"<>|]/g, '_');
    let finalPath = path.join(dir, safeName);
    if (fs.existsSync(finalPath)) {
      const ext = path.extname(safeName);
      const base = path.basename(safeName, ext);
      finalPath = path.join(dir, base + '_' + crypto.randomUUID() + ext);
    }
    fs.writeFileSync(finalPath, attachment.content);
    return finalPath;
  } catch (e) {
    console.error('[Attach] 保存附件失败:', e.message);
    return null;
  }
}

async function detectSentFolder(client) {
  const commonNames = ['Sent', 'Sent Messages', 'Sent Items', '[Gmail]/Sent Mail', '已发送', '已发送邮件'];
  const list = await client.list();
  for (const name of commonNames) {
    const found = list.find(f => f.path === name || f.name === name);
    if (found) return found.path;
  }
  return null;
}

// 处理单封邮件的入库逻辑
function processEmailMessage(parsed, direction, mailboxConfig, db) {
  if (!parsed.messageId) return null;
  if (getEmailByMessageId(parsed.messageId)) return null;
  // 已发送邮件去重：SMTP 服务器可能改写 Message-ID，导致 IMAP 同步时精确匹配失败。
  // 如果同一对话+同一主题+同一收件人 5 秒内已有 send_status='已发送' 的记录，则跳过。
  if (direction === '发') {
    if (db.prepare('SELECT 1 FROM shopify_outbound_messages WHERE message_id=?').get(parsed.messageId)) return null;
    const toAddress = parsed.toAddress;
    if (toAddress) {
      const recent = db.prepare("SELECT message_id FROM emails WHERE conversation_id = ? AND direction = '发' AND send_status = '已发送' AND subject = ? AND to_email = ? AND ABS(strftime('%s', email_time) - strftime('%s', ?)) < 5").get(toAddress, parsed.subject || '', parsed.toAddress, parsed.dateBeijing);
      if (recent) {
        console.log('[IMAP] 跳过重复已发送邮件: ' + parsed.messageId + ' (已有: ' + recent.message_id + ')');
        return null;
      }
    }
  }

  const customerEmail = direction === '收' ? parsed.fromAddress : parsed.toAddress;
  if (!customerEmail) return null;

  // 收件时通过 In-Reply-To / References 关联已有 conversation（如 Shopify 留言回复）
  const fromMailbox = mailboxConfig.email && parsed.fromAddress?.trim().toLowerCase() === mailboxConfig.email.trim().toLowerCase();
  const shopifyThread = direction === '发' && fromMailbox ? resolveShopifySentThread(db, parsed) : null;
  const inbound = direction === '收' ? resolveInboundThread(db, parsed) : null;
  const conversationId = shopifyThread?.cid || inbound?.cid || (inbound?.review
    ? 'shopify_review_' + crypto.createHash('sha256').update(parsed.messageId).digest('hex')
    : customerEmail);

  const directForm = db.prepare('SELECT display_number FROM shopify_messages WHERE submission_id IS NOT NULL AND conversation_id=?').get(conversationId);
  const emailData = {
    message_id: parsed.messageId,
    conversation_id: conversationId,
    customer_email: customerEmail,
    thread_review_required: !!inbound?.review,
    thread_review_reason: inbound?.reason || '',
    in_reply_to: parsed.inReplyTo,
    references: parsed.references,
    direction,
    to_email: parsed.toAddress,
    from_email: parsed.fromAddress,
    customer_name: parsed.fromName || '',
    email_time: parsed.dateBeijing,
    subject: parsed.subject,
    body_text: parsed.bodyText,
    order_ids: directForm ? require('./shopify-form-orders').directFormOrders(directForm.display_number, parsed.orderIds, '') : parsed.orderIds,
    source: mailboxConfig.name,
    has_attachments: parsed.hasAttachments ? 1 : 0,
    send_status: null
  };

  db.transaction(() => {
    if (shopifyThread) {
      const timeKey = value => String(value || '').match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})[T ]+(\d{1,2}):(\d{2}):(\d{2})/)?.slice(1).map(part => part.padStart(2, '0')).join('');
      const sent = timeKey(parsed.dateBeijing);
      const inbound = db.prepare("SELECT email_time FROM emails WHERE conversation_id=? AND direction='收'").all(conversationId);
      if (sent && inbound.every(mail => timeKey(mail.email_time) && timeKey(mail.email_time) < sent)) {
        upsertConversationFromEmail(emailData);
        db.prepare("UPDATE shopify_messages SET status='已处理', updated_at=datetime('now','localtime') WHERE id=?").run(shopifyThread.id);
      } else {
        db.prepare('UPDATE conversations SET outgoing_count=outgoing_count+1 WHERE conversation_id=?').run(conversationId);
      }
    } else {
      upsertConversationFromEmail(emailData);
    }
    insertEmail(emailData);
    if (shopifyThread) recordShopifyDelivery(db, conversationId, parsed.messageId);
    const savedAttachments = [];
    if (parsed.attachments.length > 0) {
      for (const att of parsed.attachments) {
        const storagePath = saveAttachmentFile(att);
        const inserted = storagePath ? insertAttachment({
          email_id: parsed.messageId,
          filename: att.filename,
          mime_type: att.mime_type,
          size: att.size,
          storage_path: storagePath
        }) : null;
        savedAttachments.push({ ...att, id: inserted?.lastInsertRowid, storage_path: storagePath });
      }
    }
    emailData.image_order_pending = !emailData.thread_review_required && enqueueMailImages(emailData, savedAttachments);
  })();

  return emailData;
}

// ==================== 常规同步（最近100封，定时/手动触发） ====================

async function syncFolder(client, folderPath, direction, mailboxConfig, db) {
  let lock;
  try {
    lock = await client.getMailboxLock(folderPath);
  } catch (e) {
    console.log('[IMAP] 无法打开文件夹: ' + folderPath + ' (' + mailboxConfig.name + '): ' + e.message);
    return { count: 0, errors: [e.message] };
  }

  let count = 0;
  const errors = [];

  try {
    const mailbox = client.mailbox;
    const total = mailbox.exists;
    const start = Math.max(1, total - 99);
    console.log('[IMAP] 同步 ' + mailboxConfig.name + '/' + folderPath + ' : ' + start + ':* (共' + total + '封)');

    const messages = client.fetch(start + ':*', { source: true, uid: true, flags: true });

    for await (const msg of messages) {
      try {
        const parsed = await parseEmail(msg.source);
        const result = processEmailMessage(parsed, direction, mailboxConfig, db);
        if (result) {
          count++;
          sseServer.broadcast('new_email', {
            message_id: result.message_id,
            conversation_id: result.conversation_id,
            direction,
            source: mailboxConfig.name,
            customer_name: result.customer_name,
            subject: result.subject
          });
          // Agent 触发 (Python LangGraph on :8000)
          if (direction === '收' && !result.thread_review_required && isAgentAutoTriggerEnabled() && !result.image_order_pending) {
            enqueueMailRun(db, result).catch(e => console.error('[Agent] imap sync trigger failed:', e.message));
          }
          feishu.sendNewEmailNotification({
            fromAddress: result.from_email,
            fromName: result.customer_name,
            subject: result.subject,
            dateBeijing: result.email_time,
            source: mailboxConfig.name
          }).catch(err => console.error('[Feishu] 邮件通知失败:', err.message));
        }
      } catch (err) {
        errors.push(err.message);
        console.error('[IMAP] 处理出错:', err.message);
      }
    }
  } finally {
    lock.release();
  }

  return { count, errors };
}

async function syncMailbox(mailboxConfig, db) {
  if (!mailboxConfig.enabled) {
    console.log('[IMAP] 邮箱已禁用，跳过: ' + mailboxConfig.name);
    return { source: mailboxConfig.name, inbox: { count: 0 }, sent: { count: 0 }, errors: [] };
  }

  const client = new ImapFlow({
    host: mailboxConfig.imap_host,
    port: mailboxConfig.imap_port,
    secure: true,
    auth: { user: mailboxConfig.email, pass: mailboxConfig.auth_code },
    logger: false
  });

  const result = { source: mailboxConfig.name, inbox: { count: 0 }, sent: { count: 0 }, errors: [] };

  try {
    await client.connect();

    sseServer.broadcast('sync_started', { source: mailboxConfig.name, folder: 'INBOX' });
    result.inbox = await syncFolder(client, 'INBOX', '收', mailboxConfig, db);

    const sentFolder = mailboxConfig.sent_folder || await detectSentFolder(client);
    if (sentFolder) {
      sseServer.broadcast('sync_started', { source: mailboxConfig.name, folder: sentFolder });
      result.sent = await syncFolder(client, sentFolder, '发', mailboxConfig, db);
      result.errors.push(...result.sent.errors);
    } else {
      console.log('[IMAP] 未找到已发送文件夹: ' + mailboxConfig.name);
    }
    result.errors.push(...result.inbox.errors);
  } catch (err) {
    result.errors.push(err.message);
    console.error('[IMAP] 同步错误 ' + mailboxConfig.name + ':', err.message);
  } finally {
    try { await client.logout(); } catch (e) { /* ignore */ }
  }

  const totalNew = result.inbox.count + result.sent.count;
  sseServer.broadcast('sync_complete', {
    source: mailboxConfig.name,
    new_emails: totalNew,
    inbox_count: result.inbox.count,
    sent_count: result.sent.count,
    errors: result.errors
  });

  console.log('[IMAP] ' + mailboxConfig.name + ' 同步完成: 收件箱 ' + result.inbox.count + ', 已发送 ' + result.sent.count);
  return result;
}

async function syncAllMailboxes(db) {
  const mailboxes = getMailboxes();
  console.log('[IMAP] 定时同步开始: ' + mailboxes.length + ' 个邮箱');
  for (const mailbox of mailboxes) {
    try {
      await syncMailbox(mailbox, db);
    } catch (err) {
      console.error('[IMAP] 邮箱 ' + mailbox.name + ' 定时同步失败:', err.message);
    }
  }
  console.log('[IMAP] 定时同步全部完成');
}

// ==================== IMAP IDLE 实时监听 ====================

async function startIdleMonitor(mailboxConfig, db) {
  const key = mailboxConfig.email;

  // 避免重复启动
  if (idleControllers[key] && !idleControllers[key].stopped) {
    console.log('[IDLE] ' + mailboxConfig.name + ' 已在监听中，跳过');
    return;
  }

  const ctrl = { stopped: false };
  idleControllers[key] = ctrl;

  console.log('[IDLE] 启动实时监听: ' + mailboxConfig.name + ' (' + mailboxConfig.email + ')');

  async function idleLoop() {
    let client = new ImapFlow({
      host: mailboxConfig.imap_host,
      port: mailboxConfig.imap_port,
      secure: true,
      auth: { user: mailboxConfig.email, pass: mailboxConfig.auth_code },
      logger: false,
      emitLogs: false
    });

    async function reconnect() {
      try { await client.logout(); } catch (e) { /* ignore */ }
      client = new ImapFlow({
        host: mailboxConfig.imap_host,
        port: mailboxConfig.imap_port,
        secure: true,
        auth: { user: mailboxConfig.email, pass: mailboxConfig.auth_code },
        logger: false,
        emitLogs: false
      });
      await client.connect();
      ctrl._firstIdleLogged = false;
      ctrl._reconnectDelay = IDLE_RECONNECT_DELAY;
    }

    try {
      await client.connect();
      console.log('[IDLE] 已连接: ' + mailboxConfig.name);

      while (!ctrl.stopped) {
        try {
          const lock = await client.getMailboxLock('INBOX');
          const initialExists = client.mailbox.exists;
          if (!ctrl._firstIdleLogged) {
            console.log('[IDLE] ' + mailboxConfig.name + ' 进入IDLE模式 (当前' + initialExists + '封)');
            ctrl._firstIdleLogged = true;
          }

          if (ctrl.stopped) { lock.release(); break; }

          let newMailEvent = false;
          const onExists = () => { newMailEvent = true; };
          client.on('exists', onExists);

          // 等待事件或 5 分钟超时
          await new Promise((resolve) => {
            const t = setTimeout(() => resolve('timeout'), 5 * 60 * 1000);
            const c = setInterval(() => {
              if (newMailEvent || ctrl.stopped) { clearTimeout(t); clearInterval(c); resolve('event'); }
            }, 500);
          });

          client.removeListener('exists', onExists);

          if (ctrl.stopped) { lock.release(); break; }

          if (newMailEvent) {
            const currentExists = client.mailbox.exists;
            const newCount = currentExists - initialExists;
            if (newCount > 0) {
              console.log('[IDLE] ' + mailboxConfig.name + ' 检测到新邮件 (新增' + newCount + '封)');
              const start = Math.max(1, currentExists - Math.max(newCount, 5) + 1);
              const messages = client.fetch(start + ':*', { source: true, uid: true });
              let added = 0;
              for await (const msg of messages) {
                try {
                  const parsed = await parseEmail(msg.source);
                  const result = processEmailMessage(parsed, '收', mailboxConfig, db);
                  if (result) {
                    added++;
                    sseServer.broadcast('new_email', {
                      message_id: result.message_id,
                      conversation_id: result.conversation_id,
                      direction: '收',
                      source: mailboxConfig.name,
                      customer_name: result.customer_name,
                      subject: result.subject
                    });
                    // Agent 触发 (IDLE 实时收件)
                    if (!result.thread_review_required && isAgentAutoTriggerEnabled() && !result.image_order_pending) {
                      enqueueMailRun(db, result).catch(e => console.error('[Agent] imap idle trigger failed:', e.message));
                    }
                    feishu.sendNewEmailNotification({
                      fromAddress: result.from_email,
                      fromName: result.customer_name,
                      subject: result.subject,
                      dateBeijing: result.email_time,
                      source: mailboxConfig.name
                    }).catch(err => console.error('[Feishu] 邮件通知失败:', err.message));
                  }
                } catch (err) {
                  console.error('[IDLE] 处理新邮件出错:', err.message);
                }
              }
              console.log('[IDLE] ' + mailboxConfig.name + ' 实时新增 ' + added + ' 封');
            }
          }
          lock.release();
          ctrl._reconnectDelay = IDLE_RECONNECT_DELAY; // 重置退避
        } catch (err) {
          if (ctrl.stopped) break;
          if (!ctrl._lastIdleError || Date.now() - ctrl._lastIdleError > 30000) {
            console.error('[IDLE] ' + mailboxConfig.name + ' 错误:', err.message);
            ctrl._lastIdleError = Date.now();
          }
          await sleep(ctrl._reconnectDelay || IDLE_RECONNECT_DELAY);
          ctrl._reconnectDelay = Math.min((ctrl._reconnectDelay || IDLE_RECONNECT_DELAY) * 2, 120000);
          if (!ctrl.stopped) {
            await reconnect();
          }
        }
      }
    } catch (err) {
      if (!ctrl.stopped) {
        console.error('[IDLE] ' + mailboxConfig.name + ' 连接失败:', err.message);
        // 认证失败则不重试
        if (err.authenticationFailed) {
          console.error('[IDLE] ' + mailboxConfig.name + ' 认证失败，停止监听');
          ctrl.stopped = true;
          delete idleControllers[key];
          return;
        }
      }
    } finally {
      try { await client.logout(); } catch (e) { /* ignore */ }
      if (!ctrl.stopped) {
        console.log('[IDLE] ' + mailboxConfig.name + ' 将在' + (IDLE_RECONNECT_DELAY / 1000) + '秒后重连');
        await sleep(IDLE_RECONNECT_DELAY);
        if (!ctrl.stopped) idleLoop().catch(err => {
          console.error('[IDLE] ' + mailboxConfig.name + ' 重连崩溃: ' + err.message);
          ctrl.stopped = true;
          delete idleControllers[key];
        });
      }
    }
  }

  // 异步启动 IDLE 循环
  idleLoop().catch(err => {
    console.error('[IDLE] ' + mailboxConfig.name + ' 致命错误: ' + err.message);
    ctrl.stopped = true;
    delete idleControllers[key];
  });
}

function stopIdleMonitor(mailboxEmail) {
  const ctrl = idleControllers[mailboxEmail];
  if (ctrl) {
    ctrl.stopped = true;
    delete idleControllers[mailboxEmail];
    console.log('[IDLE] 已停止监听: ' + mailboxEmail);
  }
}

function stopAllIdleMonitors() {
  for (const key of Object.keys(idleControllers)) {
    idleControllers[key].stopped = true;
    delete idleControllers[key];
  }
  console.log('[IDLE] 已停止全部监听');
}

function startAllIdleMonitors(db) {
  const mailboxes = getMailboxes();
  for (const mailbox of mailboxes) {
    if (mailbox.enabled) {
      startIdleMonitor(mailbox, db);
    }
  }
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

// ==================== 连通性测试 ====================

async function testMailboxConnection(config) {
  const results = { imap: { ok: false, error: '' }, smtp: { ok: false, error: '' }, sentFolder: '' };

  const imapClient = new ImapFlow({
    host: config.imap_host,
    port: config.imap_port || 993,
    secure: true,
    auth: { user: config.email, pass: config.auth_code },
    logger: false
  });

  try {
    await imapClient.connect();
    const lock = await imapClient.getMailboxLock('INBOX');
    lock.release();
    const sentFolder = config.sent_folder || await detectSentFolder(imapClient);
    results.sentFolder = sentFolder || '';
    results.imap.ok = true;
  } catch (err) {
    results.imap.error = err.message;
  } finally {
    try { await imapClient.logout(); } catch (e) { /* ignore */ }
  }

  if (results.imap.ok) {
    const nodemailer = require('nodemailer');
    const transporter = nodemailer.createTransport({
      host: config.smtp_host,
      port: config.smtp_port || 465,
      secure: (config.smtp_port || 465) === 465,
      auth: { user: config.email, pass: config.auth_code },
      connectionTimeout: 10000
    });
    try {
      await transporter.verify();
      results.smtp.ok = true;
    } catch (err) {
      results.smtp.error = err.message;
    } finally {
      transporter.close();
    }
  }

  return results;
}

// ==================== 初始拉取（最近100封，新增邮箱时触发） ====================

async function fetchRecentEmails(mailboxConfig, db, limit) {
  limit = limit || 100;
  const result = { inbox: { count: 0 }, sent: { count: 0 }, errors: [] };

  const client = new ImapFlow({
    host: mailboxConfig.imap_host,
    port: mailboxConfig.imap_port,
    secure: true,
    auth: { user: mailboxConfig.email, pass: mailboxConfig.auth_code },
    logger: false
  });

  try {
    await client.connect();
    console.log('[IMAP] 初始拉取: ' + mailboxConfig.name + ' (最近 ' + limit + ' 封)');
    result.inbox = await fetchFolderLastN(client, 'INBOX', '收', mailboxConfig, db, limit);

    const sentFolder = mailboxConfig.sent_folder || await detectSentFolder(client);
    if (sentFolder) {
      result.sent = await fetchFolderLastN(client, sentFolder, '发', mailboxConfig, db, limit);
      result.errors.push(...result.sent.errors);
    }
    result.errors.push(...result.inbox.errors);
  } catch (err) {
    result.errors.push(err.message);
    console.error('[IMAP] 初始拉取失败 ' + mailboxConfig.name + ':', err.message);
  } finally {
    try { await client.logout(); } catch (e) { /* ignore */ }
  }

  console.log('[IMAP] ' + mailboxConfig.name + ' 初始拉取完成: 收件箱 ' + result.inbox.count + ', 已发送 ' + result.sent.count);
  return result;
}

async function fetchFolderLastN(client, folderPath, direction, mailboxConfig, db, limit) {
  let lock;
  try {
    lock = await client.getMailboxLock(folderPath);
  } catch (e) {
    return { count: 0, errors: [e.message] };
  }

  let count = 0;
  const errors = [];

  try {
    const mailbox = client.mailbox;
    const total = mailbox.exists;
    const start = Math.max(1, total - (limit - 1));
    const range = start + ':*';

    console.log('[IMAP] 拉取 ' + mailboxConfig.name + '/' + folderPath + ': ' + range + ' (共 ' + total + ' 封)');

    const messages = client.fetch(range, { source: true, uid: true, flags: true });

    for await (const msg of messages) {
      try {
        const parsed = await parseEmail(msg.source);
        processEmailMessage(parsed, direction, mailboxConfig, db);
        count++;
      } catch (err) {
        errors.push(err.message);
      }
    }
  } finally {
    lock.release();
  }

  return { count, errors };
}

module.exports = {
  syncAllMailboxes, syncMailbox,
  startIdleMonitor, stopIdleMonitor, stopAllIdleMonitors, startAllIdleMonitors,
  testMailboxConnection, fetchRecentEmails, processEmailMessage
};
