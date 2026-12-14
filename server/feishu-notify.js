const https = require('https');
const dayjs = require('dayjs');
const utc = require('dayjs/plugin/utc');
const timezone = require('dayjs/plugin/timezone');
const fs = require('fs');
const path = require('path');

dayjs.extend(utc);
dayjs.extend(timezone);

function loadConfig() {
  const configPath = path.resolve(__dirname, '..', 'config.json');
  const raw = fs.readFileSync(configPath, 'utf-8');
  return JSON.parse(raw).feishu || {};
}

function isInQuietHours() {
  const config = loadConfig();
  if (!config.quiet_hours || !config.quiet_hours.enabled) return false;

  const now = dayjs().tz('Asia/Shanghai');
  const [startH, startM] = config.quiet_hours.start.split(':').map(Number);
  const [endH, endM] = config.quiet_hours.end.split(':').map(Number);

  const currentMinutes = now.hour() * 60 + now.minute();
  const startMinutes = startH * 60 + startM;
  const endMinutes = endH * 60 + endM;

  if (startMinutes <= endMinutes) {
    // 正常情况：如 08:00~20:00
    return currentMinutes >= startMinutes && currentMinutes < endMinutes;
  } else {
    // 跨天情况：如 20:00~08:00
    return currentMinutes >= startMinutes || currentMinutes < endMinutes;
  }
}

function postWebhook(body) {
  return new Promise((resolve, reject) => {
    const url = new URL(loadConfig().webhook_url);

    const options = {
      hostname: url.hostname,
      path: url.pathname + url.search,
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Content-Length': Buffer.byteLength(body)
      }
    };

    const req = https.request(options, (res) => {
      let data = '';
      res.on('data', chunk => data += chunk);
      res.on('end', () => {
        if (res.statusCode === 200) {
          const result = JSON.parse(data);
          if (result.code === 0) {
            resolve({ ok: true });
          } else {
            reject(new Error('飞书返回错误: ' + JSON.stringify(result)));
          }
        } else {
          reject(new Error('HTTP ' + res.statusCode + ': ' + data));
        }
      });
    });

    req.on('error', reject);
    req.setTimeout(10000, () => { req.destroy(); reject(new Error('请求超时')); });
    req.write(body);
    req.end();
  });
}

function sendCard(card) {
  const config = loadConfig();

  if (!config.enabled) {
    return Promise.resolve({ skipped: true, reason: 'disabled' });
  }
  if (!config.webhook_url) {
    return Promise.resolve({ skipped: true, reason: 'no webhook_url' });
  }
  if (isInQuietHours()) {
    console.log('[Feishu] 当前在静音时段，跳过通知');
    return Promise.resolve({ skipped: true, reason: 'quiet_hours' });
  }

  const body = JSON.stringify({ msg_type: 'interactive', card });
  return postWebhook(body);
}

// ==================== 公开方法 ====================

async function sendNewEmailNotification(emailData) {
  const fromDisplay = emailData.fromName
    ? emailData.fromAddress + ' (' + emailData.fromName + ')'
    : emailData.fromAddress;
  const time = emailData.dateBeijing || dayjs().tz('Asia/Shanghai').format('YYYY/MM/DD HH:mm');

  const card = {
    header: {
      title: { tag: 'plain_text', content: '📧 新售后邮件' },
      template: 'blue'
    },
    elements: [
      { tag: 'div', text: { tag: 'lark_md', content: '**发件人：**' + fromDisplay } },
      { tag: 'div', text: { tag: 'lark_md', content: '**主题：**' + (emailData.subject || '(无主题)') } },
      { tag: 'div', text: { tag: 'lark_md', content: '**时间：**' + time } },
      { tag: 'div', text: { tag: 'lark_md', content: '**来源：**' + (emailData.source || '') } }
    ]
  };

  return sendCard(card);
}

async function sendNewShopifyMessageNotification(msgData) {
  const customerDisplay = msgData.email
    ? (msgData.fullName || '') + ' (' + msgData.email + ')'
    : (msgData.fullName || '未知');
  const orderDisplay = msgData.orderNumber ? '#' + msgData.orderNumber : '无';
  const time = msgData.submitTime_clean || msgData.submitTime || dayjs().tz('Asia/Shanghai').format('YYYY/MM/DD HH:mm');

  const card = {
    header: {
      title: { tag: 'plain_text', content: '💬 新Shopify留言' },
      template: 'green'
    },
    elements: [
      { tag: 'div', text: { tag: 'lark_md', content: '**客户：**' + customerDisplay } },
      { tag: 'div', text: { tag: 'lark_md', content: '**订单号：**' + orderDisplay } },
      { tag: 'div', text: { tag: 'lark_md', content: '**时间：**' + time } }
    ]
  };

  return sendCard(card);
}

module.exports = { sendNewEmailNotification, sendNewShopifyMessageNotification };
