const fs = require('node:fs');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const express = require('express');
const { Pool } = require('pg');
const { csvLine } = require('./csv');
const { mergeLogisticsExtra, followUpStatus } = require('./mcf-logistics');
const { issueTypes } = require('./issue-type');

const relation = 'after_sales.records';
const orderBy = 'source_sqlite_id NULLS LAST, created_at, record_id';
const orderStatuses = ['已发货', '已签收', '已退款'];
const orderColumns = [
  ['日期', 'case_date', 'date'],
  ['邮件来源', 'mail_source', 'text'],
  ['订单编号', 'order_number', 'text'],
  ['购买产品', 'product_label', 'text'],
  ['是否为重复订单', 'duplicate_order', 'boolean'],
  ['是否在保修期内', 'under_warranty', 'boolean'],
  ['问题类型', 'issue_type', 'select', issueTypes],
  ['详情', 'issue_detail', 'long'],
  ['处理措施', 'resolution', 'long'],
  ['买家信息', 'extra.buyer_info_raw', 'long'],
  ['买家姓名', 'buyer_name', 'text'],
  ['买家地址', 'buyer_address', 'long'],
  ['城市', 'buyer_city', 'text'],
  ['买家电话', 'buyer_phone', 'text'],
  ['补发产品', 'extra.replacement_kind', 'text'],
  ['一级分类', 'extra.primary_category', 'text'],
  ['二级分类', 'secondary_category', 'text'],
  ['库存分类', 'extra.inventory_category', 'text'],
  ['处理途径', 'resolution_channel', 'select', ['多渠道发货', '线下发货', '后台退款']],
  ['订单状态', 'extra.order_status', 'select', orderStatuses],
  ['退款状态', 'extra.refund_status', 'text'],
  ['MCF 运单编号', 'mcf_tracking', 'text'],
  ['当前最新轨迹', 'extra.mcf_latest_tracking', 'long'],
  ['送达日期', 'extra.mcf_delivered_on', 'date'],
  ['处理日期', 'processed_on', 'date'],
  ['回访', 'follow_up_plan', 'select', ['待回访','已回访']],
  ['回访日期', 'followed_up_on', 'date'],
  ['是否需要索评', 'review_requested_flag', 'boolean'],
  ['是否已索评', 'review_done_flag', 'boolean'],
  ['产品负责人', 'assignee_label', 'text'],
  ['店铺', 'store_label', 'text'],
  ['MCF 包裹发货时间', 'extra.mcf_shipped_at', 'long'],
  ['MCF 包裹物流单号', 'extra.mcf_package_tracking', 'long'],
  ['MCF 包裹物流状态', 'extra.mcf_package_status', 'long'],
  ['MCF 物流获取状态', 'extra.mcf_logistics_query_status', 'text'],
  ['MCF 物流查询时间', 'extra.mcf_logistics_checked_at', 'text'],
  ['4PX 运单号', 'extra.fourpx_tracking', 'text'],
  ['履约状态', 'extra.fourpx_fulfillment_status', 'text'],
].map(([label, target, type, options]) => ({ label, target, type, options,
  ...(['extra.replacement_kind','extra.primary_category','secondary_category','extra.inventory_category'].includes(target) ? {derived:true} : {}) }));

function fail(status, message) {
  throw Object.assign(new Error(message), { status });
}

function parseDate(text, label) {
  const match = /^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$/.exec(text);
  if (match) {
    const [, year, month, day] = match;
    const iso = [year, month.padStart(2, '0'), day.padStart(2, '0')].join('-');
    const date = new Date(iso + 'T00:00:00.000Z');
    if (year !== '0000' && !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === iso) return iso;
  }
  fail(400, label + '需填写有效日期，格式为 YYYY-MM-DD。');
}

function parseValue(field, raw) {
  const value = raw.trim();
  if (!value) return { value: null };
  if (field.options) {
    if (!field.options.includes(value)) fail(400, field.label + '只接受 ' + field.options.join(' / ') + '。');
    return { value };
  }
  if (field.type === 'multiDate' && value.split(/\r?\n/).length === 2) {
    return { value: null, candidates: value.split(/\r?\n/).map((part) => parseDate(part.trim(), field.label)) };
  }
  if (field.type === 'date' || field.type === 'multiDate') return { value: parseDate(value, field.label) };
  if (field.type === 'boolean') {
    const options = field.label === '已索评' ? ['0', '1'] : ['否', '是'];
    if (!options.includes(value)) fail(400, field.label + '只接受 ' + options.join(' / ') + '。');
    return { value: value === options[1] };
  }
  if (field.type === 'integer') {
    if (field.label === '回访需要天数' && value === '未知') return { value: null, status: value };
    const number = Number(value);
    if (!/^[+-]?\d+$/.test(value) || number < -2147483648 || number > 2147483647) {
      fail(400, field.label + '需填写有效整数。');
    }
    return { value: number };
  }
  return { value: raw };
}

function displayExpression({ target, type, label }) {
  if (!/^(?:extra\.)?[a-z][a-z0-9_]*$/.test(target)) throw new Error('无效字段键');
  if (target === 'source_record_id') return "coalesce(source_raw->>'ID', extra->>'display_id', source_record_id)";
  if (target === 'extra.refund_status') return `coalesce(nullif(extra->>'refund_status',''),
    case extra->'service_sync'->>'refund_status'
      when 'pending_confirmation' then '待确认退款' when 'ready' then '待提交退款'
      when 'submitting' then '退款处理中' when 'processing' then '退款处理中'
      when 'unknown' then '待核实' when 'failed' then '退款失败' when 'succeeded' then '退款成功' else '' end)`;
  if (['extra.mcf_shipped_at','extra.mcf_package_tracking','extra.mcf_package_status','extra.mcf_logistics_query_status'].includes(target)) {
    return "coalesce(nullif(extra->>'"+target.slice(6)+"',''), case when nullif(btrim(mcf_tracking),'') IS NOT NULL then '暂未获取' else '' end)";
  }
  if (target.startsWith('extra.')) return "coalesce(extra->>'" + target.slice(6) + "', '')";
  const column = '"' + target + '"';
  if (type === 'multiDate') {
    return "coalesce(to_char(" + column + ", 'YYYY-MM-DD'), "
      + "(select string_agg(value, chr(10) order by position) from "
      + "jsonb_array_elements_text(extra->'delivery_date_candidates') with ordinality as dates(value, position)), '')";
  }
  if (type === 'date') return "coalesce(to_char(" + column + ", 'YYYY-MM-DD'), '')";
  if (type === 'boolean') {
    const options = label === '已索评' ? ['1', '0'] : ['是', '否'];
    return "case " + column + " when true then '" + options[0] + "' when false then '" + options[1] + "' else '' end";
  }
  if (label === '回访需要天数') return "coalesce(" + column + "::text, extra->>'follow_up_days_status', '')";
  return "coalesce(" + column + "::text, '')";
}

function changesFor(mapping, values, previous) {
  const columns = {};
  const extra = { ...previous?.extra };
  let changed = false;
  mapping.forEach((field, index) => {
    const raw = values[index];
    if (previous && raw.replace(/\r\n?/g, '\n') === previous.values[index].replace(/\r\n?/g, '\n')) return;
    const { target } = field;
    if(field.derived) {
      if(raw.trim())fail(400,field.label+'由补发商品自动关联，不可直接修改。');
      return;
    }
    if (target === 'source_record_id') {
      if (previous) fail(400, '记录 ID 创建后不可修改。');
      if (raw.trim()) extra.display_id = raw.trim();
      return;
    }
    if (target.startsWith('extra.')) {
      extra[target.slice(6)] = parseValue(field, raw).value;
    } else {
      const parsed = parseValue(field, raw);
      columns[target] = parsed.value;
      if (field.type === 'multiDate') {
        delete extra.delivery_date_candidates;
        if (parsed.candidates) extra.delivery_date_candidates = parsed.candidates;
      }
      if (field.label === '回访需要天数') {
        delete extra.follow_up_days_status;
        if (parsed.status) extra.follow_up_days_status = parsed.status;
      }
    }
    changed = true;
  });
  if(previous && Object.hasOwn(columns,'mcf_tracking')) {
    const oldId=previous.values[mapping.findIndex(field=>field.target==='mcf_tracking')];
    if(oldId!==columns.mcf_tracking) {
      const oldLogistics=Object.fromEntries(Object.entries(extra).filter(([key])=>key.startsWith('mcf_')&&key!=='mcf_logistics_history'));
      if(oldId && Object.keys(oldLogistics).length)extra.mcf_logistics_history=[...(extra.mcf_logistics_history||[]),{order_id:oldId,...oldLogistics}];
      for(const key of Object.keys(oldLogistics))delete extra[key];
      if(extra.service_sync)extra.service_sync={...extra.service_sync,
        previous_extra:Object.fromEntries(Object.entries(extra.service_sync.previous_extra||{}).filter(([key])=>!key.startsWith('mcf_'))),
        protected_extra:(extra.service_sync.protected_extra||[]).filter(key=>!key.startsWith('mcf_'))};
    }
  }
  return { columns, extra, changed };
}

function findField(mapping, key) {
  const field = mapping.find((candidate) => candidate.target === key);
  if (!field) fail(400, '表格字段无效。');
  return field;
}

function buildListQuery({ mapping, values }, query) {
  const params = [];
  const conditions = ['deleted_at IS NULL'];
  const q = query.q ?? '';
  if (typeof q !== 'string' || q.length > 500 || q.includes('\0')) fail(400, '搜索词无效或超过 500 字符。');
  if (q) {
    params.push(q);
    conditions.push('EXISTS (SELECT 1 FROM unnest(' + values + ') AS field(value) WHERE strpos(lower(field.value), lower($1)) > 0)');
  }
  if (query.filterField) {
    const expression = '(' + displayExpression(findField(mapping, query.filterField)) + ')';
    const mode = query.filterMode || 'contains';
    if (mode === 'empty' || mode === 'notEmpty') {
      conditions.push(expression + (mode === 'empty' ? " = ''" : " <> ''"));
    } else {
      const text = query.filterValue ?? '';
      if (!['contains', 'equals'].includes(mode) || typeof text !== 'string' || text.length > 500 || text.includes('\0')) {
        fail(400, '筛选条件无效。');
      }
      params.push(text);
      const param = '$' + params.length;
      conditions.push(mode === 'equals' ? expression + ' = ' + param : 'strpos(lower(' + expression + '), lower(' + param + ')) > 0');
    }
  }
  let order = orderBy;
  if (query.sortField) {
    const field = findField(mapping, query.sortField);
    if (query.sortDir !== 'asc' && query.sortDir !== 'desc') fail(400, '排序方向无效。');
    const expression = field.target.startsWith('extra.')
      ? "nullif(" + displayExpression(field) + ", '')" + (field.type === 'date' ? '::date' : '')
      : ['date', 'multiDate', 'boolean', 'integer'].includes(field.type)
      ? '"' + field.target + '"'
      : "nullif(" + displayExpression(field) + ", '')";
    const tieOrder = field.target === 'case_date' && query.sortDir === 'desc'
      ? 'created_at DESC NULLS LAST, record_id ASC' : orderBy;
    order = expression + ' ' + query.sortDir.toUpperCase() + ' NULLS LAST, ' + tieOrder;
  }
  return { where: conditions.join(' AND '), order, params };
}

function validateLayout(mapping, input = {}) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) fail(400, '布局格式无效。');
  const keys = mapping.map((field) => field.target);
  const order = input.order ?? [];
  const widths = input.widths ?? {};
  const frozen = input.frozen ?? 0;
  if (!Array.isArray(order) || new Set(order).size !== order.length || order.some((key) => !keys.includes(key))) {
    fail(400, '列顺序无效。');
  }
  if (!widths || typeof widths !== 'object' || Array.isArray(widths) || Object.entries(widths).some(
    ([key, width]) => !keys.includes(key) || !Number.isInteger(width) || width < 90 || width > 640
  )) fail(400, '列宽须在 90 至 640 像素之间。');
  if (!Number.isInteger(frozen) || frozen < 0 || frozen > Math.min(3, keys.length)) fail(400, '最多可冻结前三列。');
  return { order: [...order, ...keys.filter((key) => !order.includes(key))], widths, frozen };
}

function readPostgresConfig() {
  const connectionString = process.env.TABLE_MANAGER_DATABASE_URL;
  const configPath = process.env.TABLE_MANAGER_PG_CONFIG
    || path.resolve(__dirname, '..', '..', 'Agent', 'after-sales-postgres.local.json');
  return connectionString
    ? { connectionString }
    : JSON.parse(fs.readFileSync(configPath, 'utf8'));
}

function createPostgresApp({pool:providedPool,productDb,lookupMcfLogistics,lookupRefundStatus,queryOrder,autoFollowUp=!providedPool} = {}) {
  const pool = providedPool || new Pool({ ...readPostgresConfig(), max: 5, connectionTimeoutMillis: 5000, statement_timeout: 15000 });
  pool.on('error', () => console.error('[Table manager] PostgreSQL idle connection failed.'));
  const followUps=autoFollowUp?require('./follow-up-scheduler').startFollowUpScheduler({pool}):null;
  const app = express();
  app.use(express.json({ limit: '10mb' }));
  let replacementRefresh;
  if(!providedPool || productDb) app.use((req,res,next)=>{
    if(req.method!=='GET'||!/^\/api\/table\/(list|export-csv)\/?$/.test(req.path))return next();
    replacementRefresh ??= require('./replacement-products').refreshReplacementFields(pool,productDb)
      .finally(()=>{replacementRefresh=null;});
    replacementRefresh.then(()=>next(),next);
  });
  const statusRefresh=require('./refresh-statuses').createStatusRefresh({pool,lookupMcfLogistics,lookupRefundStatus,queryOrder});
  app.post('/api/table/refresh-statuses',(_req,res)=>{
    if(!lookupMcfLogistics||!lookupRefundStatus)return res.status(503).json({error:'状态查询服务尚未配置。'});
    res.status(202).json(statusRefresh.start());
  });
  app.get('/api/table/refresh-statuses',(_req,res)=>res.json(statusRefresh.status()));
  app.get('/', (_req, res) => res.redirect('/table-manage.html'));
  app.get('/table-manage.html', (_req, res) => res.sendFile(path.join(__dirname, 'table-manage.html')));
  app.get('/table-manager-tailwind.css', (_req, res) => res.sendFile(path.join(__dirname, '..', 'frontend', 'tailwind.min.css')));
  app.get('/table-manager-grid.js', (_req, res) => res.sendFile(path.join(__dirname, 'grid.js')));
  async function getSchema() {
    const mapping = orderColumns;
    const values = 'ARRAY[' + mapping.map(displayExpression).join(', ') + ']';
    return { mapping, values, columns: mapping.map((field) => field.label) };
  }

  async function transaction(action, readOnly = false) {
    const client = await pool.connect();
    try {
      await client.query(readOnly ? 'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY' : 'BEGIN');
      const result = await action(client);
      await client.query('COMMIT');
      return result;
    } catch (error) {
      await client.query('ROLLBACK');
      throw error;
    } finally {
      client.release();
    }
  }

  const route = (handler) => (req, res, next) => Promise.resolve(handler(req, res)).catch(next);
  const valuesFor = (req, columns) => {
    const values = req.body?.values;
    if (!Array.isArray(values) || values.length !== columns.length || values.some((value) => typeof value !== 'string' || value.includes('\0'))) {
      fail(400, '请按表头顺序提交每个字段的文本值。');
    }
    return values;
  };
  function integer(value, fallback, max = 2147483647) {
    if (value === undefined && fallback !== undefined) return fallback;
    if (!['string', 'number'].includes(typeof value) || !/^[1-9]\d*$/.test(String(value)) || Number(value) > max) {
      fail(400, '页码、每页条数或记录版本无效。');
    }
    return Number(value);
  }
  function uuid(id) {
    if (!/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(id)) fail(400, '记录 ID 无效。');
    return id;
  }

  app.get('/api/table/list', route(async (req, res) => {
    const schema = await getSchema();
    const { values, columns, mapping } = schema;
    const page = integer(req.query.page, 1, 1000000000);
    const pageSize = integer(req.query.pageSize, 25, 100);
    const { where, order, params } = buildListQuery(schema, req.query);
    const result = await transaction(async (client) => {
      const count = await client.query('SELECT count(*) AS total FROM ' + relation + ' WHERE ' + where, params);
      const total = Number(count.rows[0].total);
      const currentPage = Math.min(page, Math.max(1, Math.ceil(total / pageSize)));
      const { rows: items } = await client.query(
        'SELECT record_id AS id, version, ' + values + ' AS values FROM ' + relation + ' WHERE ' + where
        + ' ORDER BY ' + order + ' LIMIT $' + (params.length + 1) + ' OFFSET $' + (params.length + 2),
        [...params, pageSize, (currentPage - 1) * pageSize]
      );
      return { initialized: true, columns, fields: mapping, items, total, page: currentPage, pageSize,
        readOnlyColumns: mapping.filter((field) => field.derived || field.target === 'source_record_id').map((field) => field.label) };
    }, true);
    res.json(result);
  }));

  app.get('/api/table/options', route(async (req, res) => {
    const { mapping } = await getSchema();
    const field = findField(mapping, req.query.field);
    if (field.type !== 'select') fail(400, '此字段不提供选项。');
    if (field.options) return res.json({ options: field.options });
    const expression = displayExpression(field);
    const { rows } = await pool.query('SELECT DISTINCT ' + expression + ' AS value FROM ' + relation
      + " WHERE deleted_at IS NULL AND (" + expression + ") <> '' ORDER BY value LIMIT 100");
    res.json({ options: rows.map((row) => row.value) });
  }));

  app.get('/api/table/view', route(async (_req, res) => {
    const { mapping } = await getSchema();
    const { rows } = await pool.query("SELECT layout FROM after_sales.table_views WHERE view_key = 'default'");
    const saved = rows[0]?.layout;
    const widths = Object.fromEntries(mapping.filter(({target}) => Number.isInteger(saved?.widths?.[target]))
      .map(({target}) => [target, saved.widths[target]]));
    res.json(validateLayout(mapping, { widths, frozen: saved?.frozen ?? 0 }));
  }));

  app.put('/api/table/view', route(async (req, res) => {
    const { mapping } = await getSchema();
    const layout = validateLayout(mapping, { ...req.body, order: [] });
    await pool.query("INSERT INTO after_sales.table_views (view_key, layout) VALUES ('default', $1)"
      + ' ON CONFLICT (view_key) DO UPDATE SET layout = EXCLUDED.layout, updated_at = now()', [layout]);
    res.json(layout);
  }));

  app.post('/api/table/item', route(async (req, res) => {
    const { mapping, columns } = await getSchema();
    const change = changesFor(mapping, valuesFor(req, columns));
    const id = randomUUID();
    const data = {
      record_id: id, source_system: 'local', source_table: '售后', source_record_id: id,
      source_raw: {}, extra: change.extra, ...change.columns
    };
    const entries = Object.entries(data);
    await pool.query('INSERT INTO ' + relation + ' (' + entries.map(([key]) => '"' + key + '"').join(', ')
      + ') VALUES (' + entries.map((_, i) => '$' + (i + 1)).join(', ') + ')', entries.map(([, value]) => value));
    res.status(201).json({ id, version: 1 });
  }));

  function updateRecord({ mapping, values }, id, version, submit) {
    return transaction(async (client) => {
      const { rows: [current] } = await client.query('SELECT version, extra, ' + values + ' AS values FROM ' + relation
        + ' WHERE record_id = $1 AND deleted_at IS NULL FOR UPDATE', [id]);
      if (!current) fail(404, '记录不存在。');
      if (current.version !== version) fail(409, '记录已被修改，请刷新页面后重新编辑。');
      const change = changesFor(mapping, submit(current), current);
      if (!change.changed) return { id, version, values: current.values };
      const entries = Object.entries({ ...change.columns, extra: change.extra });
      const assignments = entries.map(([key], i) => '"' + key + '" = $' + (i + 2)).join(', ');
      const result = await client.query('UPDATE ' + relation + ' SET ' + assignments
        + ', version = version + 1, updated_at = now() WHERE record_id = $1 RETURNING version, ' + values + ' AS values',
        [id, ...entries.map(([, value]) => value)]);
      return { id, ...result.rows[0] };
    });
  }

  app.put('/api/table/item/:id', route(async (req, res) => {
    const schema = await getSchema();
    const submitted = valuesFor(req, schema.columns);
    res.json(await updateRecord(schema, uuid(req.params.id), integer(req.body?.version), () => submitted));
  }));

  app.patch('/api/table/item/:id', route(async (req, res) => {
    const schema = await getSchema();
    const field = findField(schema.mapping, req.body?.field);
    if (field.target === 'source_record_id') fail(400, '记录 ID 创建后不可修改。');
    const value = req.body?.value;
    if (typeof value !== 'string' || value.includes('\0')) fail(400, '字段值必须是有效文本。');
    const index = schema.mapping.indexOf(field);
    res.json(await updateRecord(schema, uuid(req.params.id), integer(req.body?.version), (current) =>
      current.values.map((old, i) => i === index ? value : old)));
  }));

  app.post('/api/table/item/:id/mcf-logistics', route(async (req, res) => {
    const id=uuid(req.params.id), version=integer(req.body?.version);
    const {rows:[current]}=await pool.query('SELECT record_id, version, mcf_tracking, extra, follow_up_plan, source_system, source_table, source_record_id, order_number FROM '+relation+
      ' WHERE record_id = $1 AND deleted_at IS NULL',[id]);
    if(!current)fail(404,'记录不存在。');
    if(current.version!==version)fail(409,'记录已被修改，请刷新页面。');
    if(!current.mcf_tracking?.trim())fail(400,'请先填写 MCF 运单编号。');
    let snapshot=null;
    try {snapshot=await lookupMcfLogistics?.(current);} catch { /* A read failure is an explicit missing result. */ }
    if(snapshot?.order_id!==current.mcf_tracking)snapshot=null;
    const extra=mergeLogisticsExtra(current.extra,{...(snapshot||{}),checked_at:snapshot?.checked_at||new Date().toISOString()});
    extra.mcf_logistics_order_id=current.mcf_tracking;
    const result=await pool.query('UPDATE '+relation+' SET extra = $2, follow_up_plan = $5, version = version + 1, updated_at = now()'+
      ' WHERE record_id = $1 AND version = $3 AND mcf_tracking = $4 AND deleted_at IS NULL RETURNING version',
      [id,extra,version,current.mcf_tracking,followUpStatus(extra,current.follow_up_plan)]);
    if(!result.rowCount)fail(409,'记录已变更或删除，请刷新页面。');
    res.json({ok:true,id,version:result.rows[0].version});
  }));

  app.delete('/api/table/item/:id', route(async (req, res) => {
    const id = uuid(req.params.id);
    const version = integer(req.query.version);
    const result = await pool.query('UPDATE ' + relation
      + ' SET deleted_at = now(), updated_at = now(), version = version + 1'
      + ' WHERE record_id = $1 AND version = $2 AND deleted_at IS NULL', [id, version]);
    if (!result.rowCount) fail(409, '记录已变更或删除，请刷新页面。');
    res.json({ id });
  }));

  app.get('/api/table/export-csv', route(async (_req, res) => {
    const { columns, values } = await getSchema();
    const { rows } = await pool.query('SELECT ' + values + ' AS values FROM ' + relation
      + ' WHERE deleted_at IS NULL ORDER BY ' + orderBy);
    res.attachment('table-export.csv').type('text/csv').send('\uFEFF' + csvLine(columns) + rows.map((row) => csvLine(row.values)).join(''));
  }));
  app.post('/api/table/upload-csv', (_req, res) => res.status(409).json({ error: '售后表格已迁入 PostgreSQL，初始化上传已关闭。' }));
  app.use('/api/table', (_req, res) => res.status(404).json({ error: '接口不存在。' }));
  app.use((error, _req, res, _next) => {
    const status = typeof error.status === 'number' && error.status < 500 ? error.status : 503;
    if (status === 503) console.error('[Table manager] PostgreSQL request failed:', error.code || error.name);
    res.status(status).json({ error: status === 503 ? '售后数据服务暂时不可用。' : error.message });
  });
  return { app, db: { close: async () => {await followUps?.close();await pool.end();} } };
}

module.exports = { createPostgresApp, readPostgresConfig, parseValue, displayExpression, buildListQuery, validateLayout, orderColumns };
