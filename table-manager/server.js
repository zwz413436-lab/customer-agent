const path = require('node:path');
const fs = require('node:fs');
const express = require('express');
const multer = require('multer');
const Database = require('better-sqlite3');
const { parseCsv, csvLine } = require('./csv');

const quote = (name) => '"' + name.replaceAll('"', '""') + '"';
const fields = (columns) => columns.map(quote).join(', ');

function createApp(databasePath) {
  const db = new Database(databasePath);
  db.pragma('journal_mode = WAL');
  const app = express();
  const upload = multer({ storage: multer.memoryStorage(), limits: { fileSize: 10 * 1024 * 1024, files: 1, fields: 0 } });
  app.use(express.json({ limit: '10mb' }));
  app.get('/', (_req, res) => res.redirect('/table-manage.html'));
  app.get('/table-manage.html', (_req, res) => res.sendFile(path.join(__dirname, 'table-manage.html')));
  app.get('/table-manager-tailwind.css', (_req, res) => res.sendFile(path.join(__dirname, '..', 'frontend', 'tailwind.min.css')));

  function schema() {
    // The first column is the service key. Remaining names come from SQLite itself.
    const [key, ...columns] = db.pragma('table_info(records)').map((column) => column.name);
    return { key, columns };
  }
  function fail(status, message) {
    throw Object.assign(new Error(message), { status });
  }
  function requiredSchema() {
    const current = schema();
    if (!current.key) fail(409, '请先上传 CSV 初始化表格。');
    return current;
  }
  function integer(value, fallback, max = Number.MAX_SAFE_INTEGER) {
    if (value === undefined && fallback !== undefined) return fallback;
    if (typeof value !== 'string' || !/^[1-9]\d*$/.test(value) || Number(value) > max) {
      fail(400, '页码、每页条数或记录 ID 无效。');
    }
    return Number(value);
  }
  function valuesFor(req, columns) {
    const values = req.body?.values;
    if (!Array.isArray(values) || values.length !== columns.length || values.some((value) => typeof value !== 'string')) {
      fail(400, '请按表头顺序提交每个字段的文本值。');
    }
    return values;
  }

  const initialize = db.transaction(({ columns, rows }) => {
    if (schema().key) fail(409, '表格已经初始化。');
    const taken = new Set(columns.map((column) => column.toLowerCase()));
    let key = '_table_id';
    while (taken.has(key)) key += '_';
    // Identifiers are escaped separately from values, which use bound parameters.
    db.exec('CREATE TABLE records (' + quote(key) + ' INTEGER PRIMARY KEY AUTOINCREMENT, '
      + columns.map((column) => quote(column) + ' TEXT NOT NULL').join(', ') + ')');
    const insert = db.prepare('INSERT INTO records (' + fields(columns) + ') VALUES (' + columns.map(() => '?').join(', ') + ')');
    for (const row of rows) insert.run(row);
  });
  app.post('/api/table/upload-csv', upload.single('file'), (req, res) => {
    if (!req.file) fail(400, '请选择 CSV 文件。');
    if (schema().key) fail(409, '表格已经初始化。');
    let csv;
    try {
      csv = parseCsv(req.file.buffer);
    } catch (error) {
      fail(400, error.message);
    }
    initialize.immediate(csv);
    res.status(201).json({ columns: csv.columns, imported: csv.rows.length });
  });

  app.get('/api/table/list', (req, res) => {
    const { key, columns } = schema();
    const page = integer(req.query.page, 1, 1_000_000_000);
    const pageSize = integer(req.query.pageSize, 25, 100);
    const q = req.query.q ?? '';
    if (typeof q !== 'string' || q.length > 500) fail(400, '搜索词最长 500 字符。');
    if (!key) return res.json({ initialized: false, columns, items: [], total: 0, page, pageSize });

    // instr treats percent and underscore as literal characters in keyword searches.
    const where = q ? ' WHERE ' + columns.map((column) => 'instr(lower(' + quote(column) + '), lower(?)) > 0').join(' OR ') : '';
    const args = q ? columns.map(() => q) : [];
    const { total } = db.prepare('SELECT count(*) AS total FROM records' + where).get(args);
    const currentPage = Math.min(page, Math.max(1, Math.ceil(total / pageSize)));
    const items = db.prepare('SELECT ' + quote(key) + ', ' + fields(columns) + ' FROM records' + where
      + ' ORDER BY ' + quote(key) + ' LIMIT ? OFFSET ?').raw().all([...args, pageSize, (currentPage - 1) * pageSize])
      .map(([id, ...values]) => ({ id, values }));
    res.json({ initialized: true, columns, items, total, page: currentPage, pageSize });
  });

  app.post('/api/table/item', (req, res) => {
    const { columns } = requiredSchema();
    const values = valuesFor(req, columns);
    const result = db.prepare('INSERT INTO records (' + fields(columns) + ') VALUES ('
      + columns.map(() => '?').join(', ') + ')').run(values);
    res.status(201).json({ id: result.lastInsertRowid });
  });
  app.put('/api/table/item/:id', (req, res) => {
    const { key, columns } = requiredSchema();
    const id = integer(req.params.id);
    const values = valuesFor(req, columns);
    const result = db.prepare('UPDATE records SET ' + columns.map((column) => quote(column) + ' = ?').join(', ')
      + ' WHERE ' + quote(key) + ' = ?').run([...values, id]);
    if (!result.changes) fail(404, '记录不存在。');
    res.json({ id });
  });
  app.delete('/api/table/item/:id', (req, res) => {
    const { key } = requiredSchema();
    const id = integer(req.params.id);
    const result = db.prepare('DELETE FROM records WHERE ' + quote(key) + ' = ?').run(id);
    if (!result.changes) fail(404, '记录不存在。');
    res.json({ id });
  });
  app.get('/api/table/export-csv', (_req, res) => {
    const { key, columns } = requiredSchema();
    const rows = db.prepare('SELECT ' + fields(columns) + ' FROM records ORDER BY ' + quote(key)).raw().all();
    res.attachment('table-export.csv').type('text/csv').send('\uFEFF' + csvLine(columns) + rows.map(csvLine).join(''));
  });
  app.use('/api/table', (_req, res) => res.status(404).json({ error: '接口不存在。' }));
  app.use((error, _req, res, _next) => {
    if (error instanceof multer.MulterError) {
      return res.status(error.code === 'LIMIT_FILE_SIZE' ? 413 : 400).json({
        error: error.code === 'LIMIT_FILE_SIZE' ? 'CSV 文件不能超过 10 MB。' : '请上传一个 CSV 文件。'
      });
    }
    if (error.type === 'entity.parse.failed') return res.status(400).json({ error: '请求 JSON 格式无效。' });
    if (error.type === 'entity.too.large') return res.status(413).json({ error: '请求内容过大。' });
    if (error.status && error.status < 500) return res.status(error.status).json({ error: error.message });
    console.error(error);
    res.status(500).json({ error: '处理请求失败，请查看服务日志。' });
  });
  return { app, db };
}

function openTableManager(databasePath,options={}) {
  if (databasePath === undefined) return require('./postgres').createPostgresApp(options);
  if (databasePath === ':memory:') return createApp(databasePath);
  databasePath = path.resolve(databasePath);
  fs.mkdirSync(path.dirname(databasePath), { recursive: true });
  return createApp(databasePath);
}

function mountTableManager(host, databasePath, {beforeRead,productDb,lookupMcfLogistics,lookupRefundStatus,queryOrder} = {}) {
  let service;
  // Initialize the PostgreSQL service even when nobody opens the table page.
  // Retry missing configuration without preventing the mail server from starting.
  const initialize=()=>{
    try {service ??= openTableManager(databasePath,{productDb,lookupMcfLogistics,lookupRefundStatus,queryOrder});}
    catch {console.error('[Table manager] background initialization failed; will retry.');}
  };
  const startup=databasePath===undefined?setImmediate(initialize):null;
  const retry=databasePath===undefined?setInterval(()=>{if(!service)initialize();},60000):null;
  retry?.unref();
  host.use((req, res, next) => {
    // The mail server serves files from the repository root. Protect the entire
    // module directory, including SQLite and its journal, before static routing.
    let pathname;
    try {
      pathname = path.posix.normalize(decodeURIComponent(req.path).replaceAll('\\', '/'));
    } catch {
      return next();
    }
    const firstSegment = pathname.split('/')[1]?.replace(/[ .]+$/, '').toLowerCase();
    if (firstSegment === 'table-manager') return res.sendStatus(404);
    if (!/^\/(?:api\/table(?:\/|$)|table-manage\.html\/?$|table-manager-(?:tailwind\.css|grid\.js)\/?$)/i.test(req.path)) {
      return next();
    }
    try {
      service ??= openTableManager(databasePath,{productDb,lookupMcfLogistics,lookupRefundStatus,queryOrder});
    } catch (error) {
      console.error(error);
      return res.status(500).json({ error: '无法打开表格数据库，请查看服务日志。' });
    }
    if (beforeRead && req.method === 'GET' && /^\/api\/table\/(?:list|export-csv)\/?$/i.test(req.path)) {
      Promise.resolve().then(beforeRead).then(()=>service.app(req,res,next)).catch(next);
    } else service.app(req, res, next);
  });
  return () => {if(startup)clearImmediate(startup);if(retry)clearInterval(retry);return service?.db.close();};
}

if (require.main === module) {
  const { app } = openTableManager();
  const port = Number(process.env.TABLE_MANAGER_PORT || 3100);
  app.listen(port, '127.0.0.1', () => console.log('表格管理 http://127.0.0.1:' + port + '/table-manage.html'));
}

module.exports = { createApp, mountTableManager };
