const { TextDecoder } = require('node:util');

function parseCsv(buffer) {
  let text;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(buffer);
  } catch {
    throw new Error('CSV 必须使用 UTF-8 编码。');
  }
  if (text.includes('\0')) throw new Error('CSV 含有空字符。');

  const records = [];
  let row = [];
  let field = '';
  let state = 'start';
  function finishField() {
    row.push(field);
    field = '';
    state = 'start';
  }
  function finishRow() {
    if (row.length || field || state !== 'start') {
      finishField();
      records.push(row);
    }
    row = [];
  }
  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    if (state === 'quoted') {
      if (char === '"' && text[i + 1] === '"') {
        field += '"';
        i++;
      } else if (char === '"') state = 'closed';
      else field += char;
    } else if (char === ',') {
      finishField();
    } else if (char === '\r' || char === '\n') {
      finishRow();
      if (char === '\r' && text[i + 1] === '\n') i++;
    } else if (state === 'closed' || (char === '"' && state !== 'start')) {
      throw new Error('CSV 第 ' + (records.length + 1) + ' 条记录的引号格式无效。');
    } else if (char === '"') {
      state = 'quoted';
    } else {
      state = 'plain';
      field += char;
    }
  }
  if (state === 'quoted') throw new Error('CSV 存在未闭合的引号。');
  finishRow();
  if (!records.length) throw new Error('CSV 文件为空。');
  const [columns, ...rows] = records;
  if (columns.length > 256 || columns.some((column) => !column.trim() || column.length > 256)) {
    throw new Error('表头需有 1–256 列，列名不能为空且最长 256 字符。');
  }
  if (new Set(columns.map((column) => column.toLowerCase())).size !== columns.length) {
    throw new Error('CSV 表头存在重复列名。');
  }
  const invalid = rows.findIndex((row) => row.length !== columns.length);
  if (invalid !== -1) throw new Error('CSV 第 ' + (invalid + 2) + ' 条记录的列数与表头不同。');
  return { columns, rows };
}

function csvLine(values) {
  return values.map((value) => value === '' || /[",\r\n]/.test(value)
    ? '"' + value.replaceAll('"', '""') + '"'
    : value).join(',') + '\r\n';
}

module.exports = { parseCsv, csvLine };
