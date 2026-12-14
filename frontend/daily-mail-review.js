const date = document.getElementById('date');
const status = document.getElementById('status');
const report = document.getElementById('report');
const endpoint = '/api/daily-mail-review';
let loadId = 0;

function append(parent, tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  parent.append(node);
  return node;
}

async function request(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || '请求失败');
  return data;
}

function badcaseControls(parent, row, badge) {
  const label = append(parent, 'label', 'Badcase 原因 ');
  const reason = append(label, 'textarea');
  reason.rows = 2;
  reason.maxLength = 2000;
  reason.value = row.badcase_reason ?? '';
  const actions = append(parent, 'div');
  actions.className = 'actions';
  const save = append(actions, 'button', '标记 badcase');
  const remove = append(actions, 'button', '取消标记');
  const message = append(parent, 'span');
  message.className = 'cell-status';
  message.setAttribute('role', 'status');

  function update() {
    const marked = row.badcase_reason !== null;
    badge.classList.toggle('marked', marked);
    badge.textContent = marked ? 'Badcase' : '有差异';
    updateProgress();
    save.textContent = marked ? '更新原因' : '标记 badcase';
    remove.hidden = !marked;
  }

  async function submit(value) {
    if (value === '') {
      message.textContent = '请填写原因';
      reason.focus();
      return;
    }
    save.disabled = remove.disabled = true;
    try {
      await request(endpoint + '/badcase', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({message_id: row.message_id, reason: value}),
      });
      row.badcase_reason = value;
      reason.value = value ?? '';
      update();
      message.textContent = value === null ? '已取消标记' : '已保存';
    } catch (error) {
      message.textContent = error.message;
    } finally {
      save.disabled = remove.disabled = false;
    }
  }

  save.onclick = () => submit(reason.value.trim());
  remove.onclick = () => submit(null);
  update();
}

const stats = document.getElementById('stats');
const filters = document.getElementById('filters');
const progress = document.getElementById('progress');
const exportButton = document.getElementById('export');
const customerSearch = document.getElementById('customerSearch');
const ownerFilter = document.getElementById('ownerFilter');
const headings = [
  '工单/基础信息', '关联产品与订单号', '产品负责人', '用户原始来信', 'AI 原稿初审', '客服改动与原因',
  '最终发送正文', '评测', '审阅意见 & 提示词', 'Badcase 归因',
];
const kinds = {
  edited: ['与 AI 原稿有差异', '有差异'],
  unchanged: ['与 AI 原稿一致', '直接采纳'],
  unlinked: ['无草稿关联', '无草稿'],
};
let rows = [];
let filter = 'all';
let firstOnly = false;
let ready = false;
for (const heading of headings) append(document.getElementById('headings'), 'th', heading).scope = 'col';

function feedbackText(row) {
  return row.feedback.map(item => [
    item.created_at, item.rating === 'adjust' ? '需调整' : '满意', item.comment,
  ].filter(Boolean).join(' · ')).join('\n\n');
}

function rowValues(row) {
  const feedback = feedbackText(row);
  return [
    [row.subject || '无主题', row.customer_name, row.customer_email, row.conversation_id,
      row.sent_at, row.first_exchange && '首封往返'].filter(Boolean).join('\n'),
    (row.associations || []).map(item => [
      [item.product_name, item.sku && '(' + item.sku + ')'].filter(Boolean).join(' '),
      item.order_id && '订单号：' + item.order_id,
    ].filter(Boolean).join('\n')).join('\n\n'),
    (row.associations || []).map(item =>
      [item.sku || item.product_name || item.order_id, item.owners?.join('、') || '未填写负责人']
        .filter(Boolean).join('：')).join('\n'),
    [row.incoming_time, row.incoming_body].filter(Boolean).join('\n'),
    row.original_body || '',
    row.kind === 'edited' ? row.feedback.map(item => item.comment).filter(Boolean).join('\n') : '',
    row.final_body || '',
    row.review_verdict === 'pass' ? '通过' : row.review_verdict === 'fail' ? '不通过' : '未评测',
    [row.review_opinion, feedback].filter(Boolean).join('\n\n'),
    row.badcase_reason || '',
  ];
}

function updateProgress() {
  const assessed = rows.filter(row => row.review_verdict).length;
  progress.textContent = '已评测进度 ' + assessed + '/' + rows.length;
}

function saveAssessment(row, field, value) {
  return request(endpoint + '/assessment', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({message_id: row.message_id, field, value}),
  });
}

function renderVerdict(cell, row) {
  const actions = append(cell, 'div');
  actions.className = 'verdict';
  const message = append(cell, 'span');
  message.setAttribute('role', 'status');
  const buttons = [];
  for (const [value, symbol, label] of [['pass', '✓', '通过'], ['fail', '✗', '不通过']]) {
    const button = append(actions, 'button', symbol);
    buttons.push(button);
    button.dataset.value = value;
    button.title = label;
    button.setAttribute('aria-label', label);
    button.setAttribute('aria-pressed', String(row.review_verdict === value));
    button.onclick = async () => {
      buttons.forEach(item => { item.disabled = true; });
      try {
        await saveAssessment(row, 'verdict', value);
        row.review_verdict = value;
        buttons.forEach(item => item.setAttribute('aria-pressed', String(item === button)));
        updateProgress();
        message.textContent = '已保存';
      } catch (error) {
        message.textContent = error.message;
      } finally {
        buttons.forEach(item => { item.disabled = false; });
      }
    };
  }
}

function renderOpinion(cell, row) {
  const label = append(cell, 'label', '审阅意见');
  const input = append(label, 'textarea');
  input.maxLength = 2000;
  input.value = row.review_opinion || '';
  const save = append(cell, 'button', '保存意见');
  const message = append(cell, 'span');
  message.className = 'cell-status';
  message.setAttribute('role', 'status');
  save.onclick = async () => {
    const value = input.value.trim();
    save.disabled = input.disabled = true;
    try {
      await saveAssessment(row, 'opinion', value);
      row.review_opinion = input.value = value;
      message.textContent = '已保存';
    } catch (error) {
      message.textContent = error.message;
    } finally {
      save.disabled = input.disabled = false;
    }
  };
  const feedback = feedbackText(row);
  if (feedback) append(cell, 'div', feedback).className = 'copy muted';
}

function renderCopy(cell, value) {
  const copy = append(cell, 'div', value || '—');
  copy.className = 'copy';
  if (copy.scrollHeight <= copy.clientHeight) return;
  const toggle = append(cell, 'button', '展开全文');
  toggle.className = 'expand-copy';
  toggle.setAttribute('aria-expanded', 'false');
  toggle.onclick = () => {
    const expanded = copy.classList.toggle('expanded');
    toggle.textContent = expanded ? '收起全文' : '展开全文';
    toggle.setAttribute('aria-expanded', String(expanded));
  };
}

function renderControls() {
  stats.replaceChildren();
  filters.replaceChildren();
  const labels = [['all', '北京时间 · 统计周期', '封已发送']];
  for (const [kind, [label, caption]] of Object.entries(kinds)) labels.push([kind, label, caption]);
  for (const [kind, label, caption] of labels) {
    const count = kind === 'all' ? rows.length : rows.filter(row => row.kind === kind).length;
    const card = append(stats, 'div');
    card.className = 'card ' + kind;
    append(card, 'div', label);
    append(card, 'strong', ready ? String(count) : '—');
    const percent = rows.length ? (100 * count / rows.length).toFixed(1) : '0.0';
    append(card, 'span', caption + (kind !== 'all' && ready ? ' (' + percent + '%)' : ''));
    const button = append(filters, 'button', (kind === 'all' ? '全部' : label) + ' (' + count + ')');
    button.type = 'button';
    button.disabled = !ready;
    button.setAttribute('aria-pressed', String(kind === filter));
    button.onclick = () => {
      filter = kind;
      for (const item of filters.querySelectorAll('button')) item.setAttribute('aria-pressed', String(item === button));
      renderTable();
    };
  }
  const firstLabel = append(filters, 'label');
  const first = append(firstLabel, 'input');
  first.type = 'checkbox';
  first.checked = firstOnly;
  first.disabled = !ready;
  append(firstLabel, 'span', '仅首封往返 (' + rows.filter(row => row.first_exchange).length + ')');
  first.onchange = () => {
    firstOnly = first.checked;
    renderTable();
  };
  if (ready) {
    const selectedOwner = ownerFilter.value;
    ownerFilter.replaceChildren();
    append(ownerFilter, 'option', '全部负责人').value = '';
    append(ownerFilter, 'option', '未关联 / 未填写负责人').value = '__unassigned__';
    const owners = [...new Set(rows.flatMap(row => (row.associations || []).flatMap(item => item.owners || [])))];
    for (const owner of owners.sort((a, b) => a.localeCompare(b, 'zh-CN'))) {
      append(ownerFilter, 'option', owner).value = owner;
    }
    ownerFilter.value = selectedOwner === '__unassigned__' || owners.includes(selectedOwner) ? selectedOwner : '';
  }
  ownerFilter.disabled = !ready;
  updateProgress();
}

function visibleRows() {
  const query = customerSearch.value.trim().toLowerCase();
  const owner = ownerFilter.value;
  return rows.filter(row =>
    (filter === 'all' || row.kind === filter) && (!firstOnly || row.first_exchange) &&
    (!owner || (owner === '__unassigned__'
      ? !(row.associations || []).length || row.associations.some(item => !item.owners?.length)
      : (row.associations || []).some(item => item.owners?.includes(owner)))) &&
    (!query || [row.customer_email, row.customer_name].some(value => value?.toLowerCase().includes(query))));
}

function renderTable() {
  report.replaceChildren();
  const visible = ready ? visibleRows() : [];
  exportButton.disabled = !visible.length;
  if (!ready) return;
  if (!visible.length) {
    const cell = append(append(report, 'tr'), 'td', '暂无审阅记录');
    cell.colSpan = headings.length;
    cell.className = 'empty';
    return;
  }
  for (const row of visible) {
    const tr = append(report, 'tr');
    const values = rowValues(row);
    const ticket = append(tr, 'td');
    append(ticket, 'div', row.subject || '无主题').className = 'ticket';
    if (row.customer_name) append(ticket, 'div', row.customer_name);
    if (row.customer_email) append(ticket, 'div', row.customer_email).className = 'muted';
    append(ticket, 'div', row.conversation_id || '—').className = 'muted';
    append(ticket, 'div', row.sent_at).className = 'muted';
    if (row.first_exchange) append(ticket, 'span', '首封往返').className = 'badge first-exchange';

    for (const value of values.slice(1, 7)) {
      renderCopy(append(tr, 'td'), value);
    }
    const verdict = append(tr, 'td');
    const badge = append(verdict, 'span', kinds[row.kind][1]);
    badge.className = 'badge ' + row.kind;
    renderVerdict(verdict, row);
    renderOpinion(append(tr, 'td'), row);
    const attribution = append(tr, 'td');
    if (row.kind === 'edited') badcaseControls(attribution, row, badge);
    else attribution.textContent = '—';
  }
}

exportButton.onclick = () => {
  try {
    const visible = visibleRows();
    if (!visible.length) return;
    const workbook = XLSX.utils.book_new();
    const sheet = XLSX.utils.aoa_to_sheet([headings, ...visible.map(rowValues)]);
    sheet['!cols'] = headings.map((_, i) => ({wch: i === 7 ? 12 : 35}));
    XLSX.utils.book_append_sheet(workbook, sheet, '每日审阅');
    const suffix = firstOnly ? '_首封往返' : '';
    XLSX.writeFile(workbook, '每日审阅_' + date.value + suffix + '.xlsx');
    status.textContent = '已导出 ' + visible.length + ' 封邮件';
  } catch (error) {
    status.textContent = '导出失败。' + error.message;
  }
};

async function load() {
  const id = ++loadId;
  ready = false;
  rows = [];
  exportButton.disabled = true;
  status.textContent = '加载中…';
  renderControls();
  renderTable();
  try {
    const query = date.value ? '?' + new URLSearchParams({date: date.value}) : '';
    const data = await request(endpoint + query);
    if (id !== loadId) return;
    date.value = data.date;
    rows = data.rows;
    ready = true;
    status.textContent = '';
    renderControls();
    renderTable();
  } catch (error) {
    if (id === loadId) status.textContent = '加载失败。' + error.message;
  }
}

customerSearch.addEventListener('input', renderTable);
ownerFilter.addEventListener('change', renderTable);
date.onchange = load;
document.getElementById('refresh').onclick = load;
load();
