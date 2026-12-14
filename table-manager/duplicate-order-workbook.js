const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const XLSX = require('xlsx');

const orderNumber = value => typeof value === 'string' || Number.isFinite(value) ? String(value).trim().toUpperCase() : '';

function readOrderCounts(file) {
  const book = XLSX.readFile(file,{sheets:['售后']});
  const sheet = book.Sheets['售后'];
  if (!sheet?.['!ref']) return null;
  const {s: start,e: end} = XLSX.utils.decode_range(sheet['!ref']);
  const columns = XLSX.utils.sheet_to_json(sheet,{header:1,range:{s:start,e:{r:start.r,c:end.c}}})[0] || [];
  const index = columns.findIndex(value=>String(value ?? '').trim()==='订单编号');
  if (index===-1) return null;
  const column = start.c+index;
  const counts = new Map();
  for (let row=start.r+1;row<=end.r;row++) {
    const value = orderNumber(sheet[XLSX.utils.encode_cell({r:row,c:column})]?.v);
    if (value) counts.set(value,(counts.get(value) || 0)+1);
  }
  return counts;
}

function createDuplicateOrderWorkbook(file=process.env.AFTER_SALES_DUPLICATE_WORKBOOK || path.join(os.homedir(),'Desktop','2026售后邮件回复_售后.xlsx')) {
  if (!file) return () => null;
  const signature = () => {
    const stat = fs.statSync(file);
    if (!stat.isFile()) return null;
    return `${stat.mtimeMs}:${stat.ctimeMs}:${stat.size}`;
  };
  let cachedSignature;
  let cachedCounts;
  return () => {
    try {
      const before = signature();
      if (!before) return null;
      if (before===cachedSignature) return cachedCounts;
      const counts = readOrderCounts(file);
      if (before!==signature()) return null;
      cachedSignature = before;
      cachedCounts = counts;
      return counts;
    } catch {
      return null;
    }
  };
}

module.exports={createDuplicateOrderWorkbook,orderNumber};
