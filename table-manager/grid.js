'use strict';

const $ = (selector) => document.querySelector(selector);
const table = $('table');
const viewport = $('#viewport');
const search = $('#search');
const columnDialog = $('#column-dialog');
const newDialog = $('#new-record');
const actionWidth = 104;
const optionCache = new Map();
const keyField = 'source_record_id';
// UI-only hiding: keep the stored values and backend synchronization available.
const hiddenFields = new Set([
  'duplicate_order', 'under_warranty', 'extra.buyer_info_raw', 'buyer_name', 'buyer_address', 'buyer_city', 'buyer_phone',
  'mail_source', 'extra.mcf_shipped_at', 'extra.mcf_package_tracking', 'extra.mcf_package_status',
  'extra.mcf_logistics_checked_at', 'extra.mcf_logistics_query_status', 'extra.refund_status',
]);
const packageDisplayFields = new Set([
  'extra.mcf_shipped_at', 'extra.mcf_package_tracking', 'extra.mcf_package_status', 'extra.mcf_latest_tracking',
]);

function refundTrackingValue(item) {
  const read=target=>item?.values[view.fields.find(field=>field.target===target)?.index] || '';
  const tracking=read('mcf_tracking');
  const refund=read('extra.refund_status');
  return /^(?:3\.\s*)?后台退款$/.test(read('resolution_channel')) || /退款/.test(tracking) || (!tracking.trim() && refund)
    ? refund || tracking || '待核实' : '';
}

function displayValue(field, value, item) {
  if(field.target==='mcf_tracking' && item)return refundTrackingValue(item) || value;
  if (!packageDisplayFields.has(field.target)) return value;
  let text = String(value ?? '').replace(/^包裹\d+(?:\s*\[[^\]\r\n]*\])?[：:]\s*/gm, '');
  if (field.target === 'extra.mcf_shipped_at') text = text.replace(/（北京时间）/g, '');
  if (field.target === 'extra.mcf_package_status') {
    text = text.replace(/^包裹：暂未获取；(?=货件：)/gm, '').replace(/^货件：暂未获取$/gm, '暂未获取');
  }
  return text;
}

function channelChoice(choices, value) {
  return choices?.find((choice, index) => choice === value || `${index + 1}. ${choice}` === value);
}

function channelLabel(choices, choice) {
  return `${choices.indexOf(choice) + 1}. ${choice}`;
}
const view = {
  fields: [], rows: [], page: 1, pageSize: 25, total: 0,
  sort: {sortField:'case_date',sortDir:'desc'}, filter: null, layout: null, loading: false, busy: false
};
let active;
let request;
let searchTimer;
let layoutWrites = Promise.resolve();

if (window.self !== window.top) $('main > header').hidden = true;

function element(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text, action) {
  const node = element('button', text);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}

function status(text, isError = false) {
  $('#notice').textContent = text;
  $('#notice').classList.toggle('error', isError);
}

async function api(route, options) {
  const response = await fetch('/api/table/' + route, options);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || '请求失败（' + response.status + '）');
  }
  return response;
}

async function json(route, options) {
  return (await api(route, options)).json();
}

function body(method, data) {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) };
}

function locked() {
  return !view.layout || view.loading || view.busy || Boolean(active);
}

function controls() {
  const blocked = !view.layout || view.busy || Boolean(active);
  for (const id of ['add', 'export', 'layout', 'filter-toggle', 'refresh-statuses', 'refresh-data']) $('#' + id).disabled = locked();
  search.disabled = blocked;
  $('#page-size').disabled = blocked;
  $('#prev').disabled = locked() || view.page <= 1;
  $('#next').disabled = locked() || view.page >= Math.max(1, Math.ceil(view.total / view.pageSize));
}

function query() {
  const params = new URLSearchParams({ page: view.page, pageSize: $('#page-size').value, q: search.value.trim() });
  for (const [key, value] of Object.entries({ ...view.sort, ...view.filter })) params.set(key, value);
  return params;
}

async function load(message, {background = false} = {}) {
  clearTimeout(searchTimer);
  searchTimer = null;
  request?.abort();
  const current = new AbortController();
  request = current;
  view.loading = true;
  controls();
  if (!background) status('正在加载…');
  try {
    const data = await json('list?' + query(), { signal: current.signal });
    if (request !== current) return;
    const changed = view.total !== data.total || view.page !== data.page ||
      JSON.stringify(view.rows) !== JSON.stringify(data.items) ||
      JSON.stringify(view.fields.map(({index,...field})=>field)) !== JSON.stringify(data.fields);
    view.fields = data.fields.map((field, index) => ({ ...field, index }));
    view.rows = data.items;
    view.page = data.page;
    view.pageSize = data.pageSize;
    view.total = data.total;
    if (!view.layout) {
      const layout = await json('view', { signal: current.signal });
      if (request !== current) return;
      view.layout = layout;
      $('#filter-field').replaceChildren(...view.fields.filter(field=>!hiddenFields.has(field.target)).map((field) => option(field.target, field.label)));
    }
    if (!background || changed) {
      const scroll = {top:viewport.scrollTop,left:viewport.scrollLeft};
      render();
      if (background) {viewport.scrollTop=scroll.top;viewport.scrollLeft=scroll.left;}
      status(message || (background ? '数据已更新' : view.filter ? '已应用筛选' : '数据已加载'));
    }
  } catch (error) {
    if (request !== current || error.name === 'AbortError') return;
    status(error.message, true);
    if (!view.layout) $('#empty').textContent = '加载失败，请刷新页面重试。';
  } finally {
    if (request === current) {
      view.loading = false;
      controls();
    }
  }
}

function option(value, label = value) {
  const node = element('option', label);
  node.value = value;
  return node;
}

function orderedFields() {
  const indexed = new Map(view.fields.map((field) => [field.target, field]));
  return view.layout.order.filter(key=>!hiddenFields.has(key)).map((key) => indexed.get(key)).filter(Boolean);
}

function width(field) {
  return view.layout.widths[field.target] ?? (field.type === 'long' ? 260 : field.type === 'multiDate' ? 145 : 130);
}

function applyWidths(fields) {
  const cols = table.querySelectorAll('col');
  let left = actionWidth;
  cols[0].style.width = actionWidth + 'px';
  fields.forEach((field, index) => {
    const size = width(field);
    cols[index + 1].style.width = size + 'px';
    table.style.setProperty('--pin-' + index, left + 'px');
    left += size;
  });
  table.style.width = left + 'px';
}

function pin(cell, index) {
  if (index >= view.layout.frozen) return;
  cell.classList.add('pinned');
  cell.style.left = index < 0 ? '0' : 'var(--pin-' + index + ')';
}

function sortBy(field) {
  if (locked()) return;
  if (view.sort?.sortField !== field.target) view.sort = { sortField: field.target, sortDir: 'asc' };
  else if (view.sort.sortDir === 'asc') view.sort.sortDir = 'desc';
  else view.sort = null;
  view.page = 1;
  load();
}

function persistLayout() {
  const layout = JSON.parse(JSON.stringify(view.layout));
  layoutWrites = layoutWrites.catch(() => {}).then(async () => {
    await json('view', body('PUT', layout));
    if (!active && !view.loading) status('列布局已保存');
  }).catch((error) => status('列布局保存失败。' + error.message, true));
}

function resizer(field, fields) {
  const handle = element('span');
  handle.className = 'resize';
  handle.title = '拖动调整列宽';
  handle.addEventListener('pointerdown', (event) => {
    if (locked() || event.button !== 0) return;
    event.preventDefault();
    handle.setPointerCapture(event.pointerId);
    const start = event.clientX;
    const original = width(field);
    const drag = (move) => {
      view.layout.widths[field.target] = Math.max(90, Math.min(640, Math.round(original + move.clientX - start)));
      applyWidths(fields);
    };
    const finish = () => {
      handle.removeEventListener('pointermove', drag);
      handle.removeEventListener('pointerup', finish);
      handle.removeEventListener('pointercancel', cancel);
      if (width(field) !== original) persistLayout();
    };
    const cancel = () => {
      view.layout.widths[field.target] = original;
      applyWidths(fields);
      finish();
    };
    handle.addEventListener('pointermove', drag);
    handle.addEventListener('pointerup', finish);
    handle.addEventListener('pointercancel', cancel);
  });
  return handle;
}

function render() {
  const fields = orderedFields();
  const head = element('tr');
  const action = element('th', '操作');
  action.scope = 'col';
  action.style.textAlign = 'center';
  pin(action, -1);
  head.append(action);
  for (const [index, field] of fields.entries()) {
    const th = element('th');
    th.scope = 'col';
    pin(th, index);
    const direction = view.sort?.sortField === field.target ? view.sort.sortDir : null;
    if (direction) th.setAttribute('aria-sort', direction === 'asc' ? 'ascending' : 'descending');
    const title = button(field.label + (direction === 'asc' ? ' ↑' : direction === 'desc' ? ' ↓' : ''), () => sortBy(field));
    title.className = 'heading' + (direction ? ' sorted' : '');
    title.title = field.label + ' · 点击排序';
    th.append(title, resizer(field, fields));
    head.append(th);
  }
  const rows = document.createDocumentFragment();
  for (const item of view.rows) {
    const tr = element('tr');
    const actions = element('td');
    actions.className = 'actions';
    pin(actions, -1);
    actions.append(button('删除', () => removeRecord(item)));
    tr.append(actions);
    for (const [index, field] of fields.entries()) {
      const td = element('td');
      const value = displayValue(field, item.values[field.index],item);
      const channel = field.target === 'resolution_channel' ? channelChoice(field.options, value) : null;
      const label = field.target === 'resolution'
        ? value.replace(/^补发\s*(?:×\s*\d+\s*)?[；;]\s*补发[：:]\s*/, '')
        : channel ? channelLabel(field.options, channel) : value;
      const display = element('div');
      display.className = 'value';
      display.title = label;
      if (channel) {
        const badge = element('span', label);
        badge.className = 'channel-tag';
        badge.dataset.channel = channel;
        display.append(badge);
      } else display.textContent = label;
      td.append(display);
      pin(td, index);
      if (!field.derived && field.target !== keyField && !(field.target==='mcf_tracking' && refundTrackingValue(item))) {
        td.tabIndex = 0;
        td.classList.add('editable');
        td.setAttribute('aria-label', field.label + ' ' + label);
        td.addEventListener('dblclick', () => openCell(td, item, field));
        td.addEventListener('keydown', (event) => {
          if (event.target === td && ['Enter', 'F2'].includes(event.key)) {
            event.preventDefault();
            openCell(td, item, field);
          }
        });
      }
      tr.append(td);
    }
    rows.append(tr);
  }
  table.querySelector('colgroup').replaceChildren(...fields.concat({}).map(() => element('col')));
  table.tHead.replaceChildren(head);
  table.tBodies[0].replaceChildren(rows);
  applyWidths(fields);
  table.hidden = !view.rows.length;
  $('#empty').hidden = Boolean(view.rows.length);
  $('#empty').textContent = '没有符合条件的记录。';
  $('#summary').textContent = '共 ' + view.total + ' 条记录';
  $('#page-label').textContent = view.page + ' / ' + Math.max(1, Math.ceil(view.total / view.pageSize));
  controls();
}

async function editorFor(field, value) {
  let input;
  if (field.type === 'select' || field.type === 'boolean') {
    let choices;
    if (field.type === 'boolean') choices = field.label === '已索评' ? ['1', '0'] : ['是', '否'];
    else {
      if (!optionCache.has(field.target)) {
        const pending = json('options?' + new URLSearchParams({ field: field.target }))
          .then((data) => data.options)
          .catch((error) => { optionCache.delete(field.target); throw error; });
        optionCache.set(field.target, pending);
      }
      choices = await optionCache.get(field.target);
    }
    input = element('select');
    if (field.target === 'resolution_channel') {
      const current = channelChoice(choices, value);
      input.append(option('', '空白'), ...choices.map(choice =>
        option(choice === current ? value : choice, channelLabel(choices, choice))));
      if (value && !current) input.append(option(value));
    } else {
      input.append(option('', '空白'), ...[...new Set([value, ...choices])].filter(Boolean).map((choice) => option(choice)));
    }
  } else if (field.type === 'long' || value.includes('\n')) {
    input = element('textarea');
    input.rows = 3;
  } else {
    input = element('input');
    input.type = ['date', 'multiDate'].includes(field.type) ? 'date' : 'text';
    if (field.type === 'integer' && field.label !== '回访需要天数') input.inputMode = 'numeric';
  }
  input.value = value;
  input.setAttribute('aria-label', field.label);
  return input;
}

async function openCell(cell, item, field) {
  if (locked()) return;
  clearTimeout(searchTimer);
  searchTimer = null;
  const edit = { item, field, saving: false };
  active = edit;
  controls();
  cell.classList.add('editing');
  cell.replaceChildren(element('div', '正在准备编辑…'));
  try {
    const input = await editorFor(field, displayValue(field, item.values[field.index]));
    if (active !== edit) return;
    edit.input = input;
    const box = element('div');
    box.className = 'inline';
    box.append(input);
    cell.replaceChildren(box);
    box.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        cancelCell(edit);
      } else if (event.target === input && event.key === 'Enter' && (input.tagName !== 'TEXTAREA' || event.ctrlKey)) {
        event.preventDefault();
        saveCell(edit);
      }
    });
    box.addEventListener('focusout', (event) => {
      if (!box.contains(event.relatedTarget) && !edit.failed) saveCell(edit);
    });
    input.addEventListener('input', () => { edit.failed = false; clearTimeout(edit.saveTimer); });
    if (input.tagName === 'SELECT') input.addEventListener('change', () => saveCell(edit));
    if (input.type === 'date') input.addEventListener('change', () => {
      // Native date inputs emit change for each year digit; wait for typing to finish.
      clearTimeout(edit.saveTimer);
      edit.saveTimer = setTimeout(() => saveCell(edit), 500);
    });
    input.focus({ preventScroll: true });
  } catch (error) {
    active = null;
    render();
    status(error.message, true);
  }
}

function cancelCell(edit) {
  if (active !== edit || edit.saving) return;
  clearTimeout(edit.saveTimer);
  active = null;
  if (edit.failed) load('已取消本次编辑');
  else { render(); status('已取消本次编辑'); }
}

async function saveCell(edit) {
  if (active !== edit || edit.saving || !edit.input) return;
  clearTimeout(edit.saveTimer);
  const { item, field, input } = edit;
  if (input.value === displayValue(field, item.values[field.index])) {
    active = null;
    render();
    return;
  }
  edit.saving = true;
  input.disabled = true;
  status('正在保存…');
  try {
    const result = await json('item/' + item.id, body('PATCH', { field: field.target, value: input.value, version: item.version }));
    item.version = result.version;
    item.values = result.values;
    active = null;
    if (view.sort || view.filter || search.value.trim()) await load('已保存');
    else { render(); status('已保存'); }
  } catch (error) {
    edit.failed = true;
    edit.saving = false;
    input.disabled = false;
    status('保存失败，输入已保留。' + error.message, true);
    input.focus({ preventScroll: true });
  }
}

async function refreshAllStatuses() {
  if(locked())return;
  view.busy=true;
  controls();
  status('正在刷新全表物流与退款状态…');
  try {
    let job=await json('refresh-statuses',body('POST',{}));
    while(job.status==='running') {
      status('正在查询'+job.phase+' · 物流已处理 '+(job.logistics?.scanned||0)+' 条 · 退款已处理 '+(job.refunds?.scanned||0)+' 条');
      await new Promise(resolve=>setTimeout(resolve,1500));
      job=await json('refresh-statuses');
    }
    const message=job.status==='completed'?'全表物流与退款状态已刷新':
      job.status==='completed_with_errors'?'刷新完成，部分查询失败，保留上次结果':
      job.status==='busy'?'已有物流任务正在执行，请稍后重试':'刷新失败，请稍后重试';
    await load(message);
  } catch(error) {
    status(error.message,true);
  } finally {
    view.busy=false;
    controls();
  }
}
$('#refresh-statuses').addEventListener('click',refreshAllStatuses);

async function removeRecord(item) {
  if (locked() || !window.confirm('确定删除这条售后记录？')) return;
  view.busy = true;
  controls();
  try {
    await json('item/' + item.id + '?version=' + item.version, { method: 'DELETE' });
    await load('已删除记录');
  } catch (error) {
    status(error.message, true);
  } finally {
    view.busy = false;
    controls();
  }
}

async function openNew() {
  if (locked()) return;
  $('#new-error').textContent = '';
  $('#new-fields').textContent = '正在准备表单…';
  $('#new-save').disabled = true;
  newDialog.showModal();
  try {
    const controls = await Promise.all(view.fields.map(async (field) => {
      const label = element('label', field.label);
      label.hidden = hiddenFields.has(field.target);
      const input=await editorFor(field, '');
      input.disabled=Boolean(field.derived);
      label.append(input);
      return label;
    }));
    if (!newDialog.open) return;
    $('#new-fields').replaceChildren(...controls);
    $('#new-save').disabled = false;
  } catch (error) {
    $('#new-error').textContent = error.message;
  }
}

function renderLayout() {
  $('#freeze').value = String(view.layout.frozen);
  $('#column-list').replaceChildren(...orderedFields().map((field) => element('li', field.label)));
}

$('#add').onclick = openNew;
$('#new-cancel').onclick = () => newDialog.close();
newDialog.addEventListener('cancel', (event) => { if (view.busy) event.preventDefault(); });
$('#new-form').onsubmit = async (event) => {
  event.preventDefault();
  if (view.busy || $('#new-save').disabled) return;
  view.busy = true;
  $('#new-save').disabled = $('#new-cancel').disabled = true;
  try {
    const values = [...$('#new-fields').querySelectorAll('input,select,textarea')].map((input) => input.value);
    await json('item', body('POST', { values }));
    newDialog.close();
    await load('已新增记录');
  } catch (error) {
    $('#new-error').textContent = error.message;
  } finally {
    view.busy = false;
    $('#new-save').disabled = $('#new-cancel').disabled = false;
    controls();
  }
};
$('#layout').onclick = () => { renderLayout(); columnDialog.showModal(); };
$('#layout-close').onclick = () => columnDialog.close();
$('#freeze').onchange = (event) => {
  view.layout.frozen = Number(event.target.value);
  render();
  persistLayout();
};
$('#layout-reset').onclick = () => {
  view.layout = { order: view.fields.map((field) => field.target), widths: {}, frozen: 0 };
  render();
  renderLayout();
  persistLayout();
};
$('#filter-toggle').onclick = (event) => {
  $('#filters').hidden = !$('#filters').hidden;
  event.currentTarget.setAttribute('aria-expanded', String(!$('#filters').hidden));
};
$('#filter-mode').onchange = (event) => { $('#filter-value').hidden = ['empty', 'notEmpty'].includes(event.target.value); };
$('#filters').onsubmit = (event) => {
  event.preventDefault();
  if (locked()) return;
  view.filter = { filterField: $('#filter-field').value, filterMode: $('#filter-mode').value, filterValue: $('#filter-value').value };
  view.page = 1;
  load();
};
$('#filter-clear').onclick = () => {
  if (locked()) return;
  view.filter = null;
  $('#filter-value').value = '';
  view.page = 1;
  load();
};
$('#export').onclick = async () => {
  if (locked()) return;
  view.busy = true;
  controls();
  try {
    const url = URL.createObjectURL(await (await api('export-csv')).blob());
    const link = element('a');
    link.href = url;
    link.download = 'table-export.csv';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    status('已导出全量 CSV');
  } catch (error) {
    status(error.message, true);
  } finally {
    view.busy = false;
    controls();
  }
};
search.oninput = () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { view.page = 1; load(); }, 250);
};
$('#page-size').onchange = () => { view.page = 1; load(); };
$('#prev').onclick = () => { view.page--; load(); };
$('#next').onclick = () => { view.page++; load(); };
function refreshData(message, background = true) {
  if (locked() || searchTimer || newDialog.open || columnDialog.open || document.hidden ||
      (window.frameElement && !window.frameElement.getClientRects().length)) return;
  void load(message, {background});
}
$('#refresh-data').onclick = () => refreshData('数据已刷新', false);
setInterval(() => refreshData(), 5000);
document.addEventListener('visibilitychange', () => refreshData());
window.addEventListener('beforeunload', (event) => {
  if (active?.input && active.input.value !== active.item.values[active.field.index]) event.preventDefault();
});
window.addEventListener('message',event=>{
  if (event.origin !== location.origin || event.source !== window.parent ||
      event.data?.type !== 'after-sales-table-refresh' || locked() || newDialog.open || columnDialog.open) return;
  void load();
});
load();
