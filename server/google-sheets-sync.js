const { google } = require('googleapis');
const fs = require('fs');
const path = require('path');

let config = null;
let lastSyncTime = null;

function loadConfig() {
  const configPath = path.resolve(__dirname, '..', 'config.json');
  const fullConfig = JSON.parse(fs.readFileSync(configPath, 'utf-8'));
  config = fullConfig.google_sheets;
  if (!config) throw new Error('config.json 中缺少 google_sheets 配置');
}

function getSheetsClient() {
  const keyPath = path.resolve(__dirname, '..', config.service_account_key_path);
  if (!fs.existsSync(keyPath)) {
    throw new Error('Service Account 密钥文件不存在: ' + keyPath);
  }
  const auth = new google.auth.GoogleAuth({
    keyFile: keyPath,
    scopes: ['https://www.googleapis.com/auth/spreadsheets.readonly'],
  });
  return google.sheets({ version: 'v4', auth });
}

function formatTime(raw) {
  if (!raw || !raw.trim()) return '';
  try {
    var d = new Date(raw.trim());
    if (isNaN(d.getTime())) return raw.trim();
    return d.getFullYear() + '/' + (d.getMonth() + 1) + '/' + d.getDate() + '  ' + d.getHours() + ':' + String(d.getMinutes()).padStart(2, '0') + ':' + String(d.getSeconds()).padStart(2, '0');
  } catch (e) { return raw.trim(); }
}

async function syncShopifyMessages(dbQueries) {
  if (!config) loadConfig();

  try {
    const sheets = getSheetsClient();
    const range = config.sheet_name + '!A:H';

    const res = await sheets.spreadsheets.values.get({
      spreadsheetId: config.spreadsheet_id,
      range: range,
    });

    const rows = res.data.values || [];
    if (rows.length <= 1) {
      console.log('[Sheets] 没有新数据（只有表头或无数据）');
      return { newCount: 0, totalRows: 0 };
    }

    // 跳过表头（第1行），从第2行开始
    let newCount = 0;
    const newMessages = [];
    for (let i = 1; i < rows.length; i++) {
      const row = rows[i];
      const googleRowId = String(i + 1); // Sheet 行号从1开始

      const data = {
        google_row_id: googleRowId,
        submit_time: (row[0] || '').trim(),
        full_name: (row[1] || '').trim(),
        email: (row[2] || '').trim(),
        order_number: (row[3] || '').trim(),
        message: (row[4] || '').trim(),
        file_upload: (row[5] || '').trim(),
        // 从原始提交时间格式化为 2026/7/15 17:19:49
        submit_time_clean: formatTime(row[0] || ''),
      };

      // 跳过空行：邮箱和留言内容都为空的不入库
      if (!data.email && !data.message) continue;
      const result = dbQueries.insertShopifyMessage(data);
      if (result.changes > 0) {
        newCount++;
        newMessages.push(data);
        if (data.email) dbQueries.updateCrossChannelTags(data.email);
      }
    }

    lastSyncTime = new Date().toISOString();
    console.log('[Sheets] 同步完成: 总行 ' + (rows.length - 1) + ', 新增 ' + newCount);
    return { newCount, newMessages, totalRows: rows.length - 1 };
  } catch (err) {
    console.error('[Sheets] 同步失败:', err.message);
    throw err;
  }
}

function getLastSyncTime() {
  return lastSyncTime;
}

module.exports = { syncShopifyMessages, getLastSyncTime };
