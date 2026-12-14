const fs = require('node:fs');
const path = require('node:path');
const {pipeline} = require('node:stream/promises');
const {execFile} = require('node:child_process');
const {promisify} = require('node:util');
const Database = require('better-sqlite3');
const lark = require('@larksuiteoapi/node-sdk');
const {createManualSync} = require('../server/feishu-manual-sync');
const {createProductSync} = require('../server/feishu-product-sync');

const execute = promisify(execFile);
const eventType = 'drive.file.bitable_record_changed_v1';
const api = 'https://open.feishu.cn/open-apis';
const repo = path.resolve(__dirname,'..');
const {FEISHU_APP_ID:appId, FEISHU_APP_SECRET:appSecret, FEISHU_BITABLE_APP_TOKEN:appToken,
  FEISHU_BITABLE_TABLE_ID:tableId, FEISHU_MANUAL_ROOT:root} = process.env;

function cellText(value) {
  if (Array.isArray(value)) return value.map(cellText).join('').trim();
  if (value && typeof value === 'object') return cellText(value.text ?? value.value);
  return String(value ?? '').trim();
}

function filename(response) {
  const disposition = response.headers.get('content-disposition') || '';
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  let name = disposition.match(/filename="([^"]+)"/i)?.[1];
  if (encoded) {
    try { name = decodeURIComponent(encoded); } catch { /* fall back to filename */ }
  }
  return name && /\.pdf$/i.test(name) ? name : '说明书.pdf';
}

async function main({records} = {}) {
  if (![appId,appSecret,appToken,tableId,root].every(Boolean)) throw Error('missing_feishu_manual_sync_configuration');
  const dbPath = path.resolve(repo,process.env.DB_PATH || '../Agent/after-service.db');
  const db = new Database(dbPath,{fileMustExist:true});
  db.pragma('foreign_keys = ON');
  let accessToken, expiresAt = 0, refreshing;
  async function token() {
    if (accessToken && Date.now() < expiresAt) return accessToken;
    if (!refreshing) refreshing = (async () => {
      const response = await fetch(api+'/auth/v3/tenant_access_token/internal',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({app_id:appId,app_secret:appSecret}),signal:AbortSignal.timeout(20000)
      });
      const data = await response.json();
      if (!response.ok || data.code !== 0 || !data.tenant_access_token) throw Error('feishu_auth_'+data.code);
      accessToken = data.tenant_access_token;
      expiresAt = Date.now()+Math.max(0,(data.expire-60)*1000);
      return accessToken;
    })().finally(()=>{refreshing=undefined;});
    return refreshing;
  }
  async function request(endpoint,method='GET') {
    return fetch(api+endpoint,{method,headers:{Authorization:'Bearer '+await token()},signal:AbortSignal.timeout(90000)});
  }
  async function json(endpoint,method) {
    const response = await request(endpoint,method);
    const data = await response.json();
    if (!response.ok || data.code !== 0) throw Error('feishu_api_'+(data.code??response.status));
    return data.data;
  }
  async function paginate(endpoint, query, items, visit) {
    const cursors = new Set();
    while (true) {
      const data = await json(endpoint+'?'+query);
      for (const item of data[items] || []) await visit(item);
      if (!data.has_more) return;
      const cursor = data.page_token || data.next_page_token;
      if (!cursor || cursors.has(cursor)) throw Error('invalid_feishu_cursor');
      cursors.add(cursor);
      query.set('page_token',cursor);
    }
  }

  const bitable = '/bitable/v1/apps/'+encodeURIComponent(appToken)+'/tables/'+encodeURIComponent(tableId);
  let manualFieldId = process.env.FEISHU_MANUAL_FIELD_ID;
  if (!records && !manualFieldId) {
    try {
      await paginate(bitable+'/fields',new URLSearchParams({page_size:'100'}),'items',field=>{
        if (field.field_name==='说明书') manualFieldId=field.field_id;
      });
    } catch (error) {
      console.warn('Feishu field lookup unavailable; will compare latest record link:',error.message);
    }
  }
  async function readRecord(recordId) {
    const data = await json(bitable+'/records/'+encodeURIComponent(recordId));
    const fields = data.record?.fields || {};
    return {fields,sku:cellText(fields['内部SKU']),url:fields['说明书']};
  }
  async function download(source,stage) {
    const files = [];
    async function save(fileToken,parts) {
      const response = await request('/drive/v1/files/'+encodeURIComponent(fileToken)+'/download');
      if (!response.ok || response.headers.get('content-type')?.includes('application/json')) {
        const data = await response.json().catch(()=>null);
        throw Error('feishu_download_'+(data?.code??response.status));
      }
      const tempPath = path.join(stage,files.length+'.pdf');
      await pipeline(response.body,fs.createWriteStream(tempPath,{flags:'wx'}));
      files.push({tempPath,parts:parts || [filename(response)]});
    }
    async function walk(folderToken,parts,ancestors) {
      if (ancestors.has(folderToken)) throw Error('feishu_folder_cycle');
      const next = new Set([...ancestors,folderToken]);
      await paginate('/drive/v1/files',new URLSearchParams({folder_token:folderToken,page_size:'100'}),'files',async file=>{
        if (file.type==='folder') await walk(file.token,[...parts,file.name],next);
        else if (file.type==='file' && /\.pdf$/i.test(file.name)) await save(file.token,[...parts,file.name]);
      });
    }
    if (source.folder) await walk(source.token,[],new Set());
    else await save(source.token);
    return files;
  }
  async function validatePdf(file) {
    const handle = await fs.promises.open(file,'r');
    const header = Buffer.alloc(1024);
    try { await handle.read(header); } finally { await handle.close(); }
    if (!header.includes(Buffer.from('%PDF-'))) throw Error('invalid_pdf_header');
    const {stdout,stderr} = await execute(process.env.FEISHU_PDFINFO || 'pdfinfo',[file],{windowsHide:true,timeout:30000});
    if (stderr.trim() || /^Encrypted:\s+yes/m.test(stdout)) throw Error('invalid_or_encrypted_pdf');
    return Number(stdout.match(/^Pages:\s+(\d+)/m)?.[1]);
  }

  if (records) {
    try {
      const {syncSnapshot} = require('../server/feishu-daily-sync');
      const summary = await syncSnapshot({db,root,appToken,tableId,records,readRecord,download,validatePdf});
      console.log(JSON.stringify(summary));
      if (summary.failed.length) process.exitCode = 1;
    } finally {
      db.close();
    }
    return;
  }
  const sync = createManualSync({db,root,appToken,tableId,manualFieldId,readRecord,download,validatePdf});
  const products = createProductSync({db,tableId,readRecord});
  let pendingProductEvents = Promise.resolve();
  const subscriptionPath = '/drive/v1/files/'+encodeURIComponent(appToken);
  const subscriptionQuery = new URLSearchParams({file_type:'bitable'});
  async function subscribe() {
    const data = await json(subscriptionPath+'/get_subscribe?'+subscriptionQuery);
    if (!data.is_subscribe) {
      await json(subscriptionPath+'/subscribe?'+subscriptionQuery,'POST');
      const confirmed = await json(subscriptionPath+'/get_subscribe?'+subscriptionQuery);
      if (!confirmed.is_subscribe) throw Error('resource_subscription_not_confirmed');
    }
    console.log('Feishu Bitable resource subscription verified');
  }
  const dispatcher = new lark.EventDispatcher({loggerLevel:lark.LoggerLevel.error}).register({
    [eventType]: event => {
      const matchesTable = event.file_token===appToken && event.table_id===tableId;
      console.log(JSON.stringify({event_id:event.event_id ?? null, matches_table:matchesTable}));
      if (!matchesTable) return;
      const productEvent = pendingProductEvents.then(()=>products.handleEvent(event));
      pendingProductEvents = productEvent.then(results=>{
        console.log('Feishu product record event:',results.join(',')||'ignored');
      }).catch(error=>console.error('Feishu product sync failed:',error.message));
      productEvent.then(()=>sync.handleEvent(event)).then(results=>{
        console.log('Feishu manual record event:',results.length?results.join(','):'ignored');
      }).catch(error=>console.error('Feishu record processing failed:',error.message));
    }
  });
  const dispatchEvent = dispatcher.invoke.bind(dispatcher);
  dispatcher.invoke = (envelope, options) => {
    console.log(JSON.stringify({
      stage:'ws_before_dispatch',
      event_id:envelope?.header?.event_id ?? envelope?.uuid ?? null,
      event_type:envelope?.header?.event_type ?? envelope?.event?.type ?? null
    }));
    return dispatchEvent(envelope,options);
  };
  const client = new lark.WSClient({appId,appSecret,loggerLevel:lark.LoggerLevel.error,
    onReady:()=>{
      console.log('Feishu manual WebSocket connected');
      subscribe().catch(error=>console.error('Feishu resource subscription could not be verified:',error.message));
    },
    onReconnected:()=>console.log('Feishu manual WebSocket reconnected'),
    onError:()=>console.error('Feishu manual WebSocket error')
  });
  await client.start({eventDispatcher:dispatcher});
}
if (require.main === module) {
  main().catch(error=>{console.error('Feishu manual listener startup failed:',error.message);process.exitCode=1;});
}
module.exports = {main};
