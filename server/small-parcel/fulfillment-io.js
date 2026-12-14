const { createHash, randomUUID } = require('node:crypto');
const fs = require('node:fs/promises');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const beijingDate = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' });

function isNonemptyString(value) {
  return typeof value === 'string' && value.trim().length > 0;
}

async function hasMatchingLabel(file, pdf) {
  let existing;
  try {
    const stats = await fs.lstat(file);
    if (stats.isFile() && stats.size === pdf.length) {
      existing = await fs.readFile(file);
    }
  } catch (error) {
    if (error.code === 'ENOENT') return false;
    throw new Error('无法读取 NAS 面单');
  }
  if (!existing?.equals(pdf)) throw new Error('NAS 已有面单的内容不同');
  return true;
}

async function publishLabel(directory, file, pdf) {
  const temporary = path.join(directory, `.label-${randomUUID()}.tmp`);
  let handle;
  try {
    handle = await fs.open(temporary, 'wx');
    try {
      await handle.writeFile(pdf);
      await handle.sync();
    } finally {
      await handle.close();
    }
    await fs.rename(temporary, file);
  } catch {
    throw new Error('无法写入 NAS 面单');
  } finally {
    if (handle) await fs.rm(temporary, { force: true }).catch(() => {});
  }
}

function createNasLabelWriter({ directory, lockTimeoutMs = 10000 }) {
  if (!isNonemptyString(directory)) throw new TypeError('请配置 NAS 面单目录');
  if (!Number.isSafeInteger(lockTimeoutMs) || lockTimeoutMs <= 0) {
    throw new TypeError('NAS 写入等待时间须为正整数');
  }
  const targetDirectory = path.resolve(directory);

  async function checkDirectory() {
    const stats = await fs.stat(targetDirectory).catch(() => null);
    if (!stats?.isDirectory()) throw new Error('NAS 面单目录不存在或无法访问');
    await fs.access(targetDirectory, fs.constants.W_OK);
  }

  async function saveLabel({ reference, carrierOrderId, pdf, date = beijingDate.format(new Date()) }) {
    if (!isNonemptyString(reference) || !isNonemptyString(carrierOrderId)) {
      throw new TypeError('保存面单需要订单参考号和承运商订单号');
    }
    if (!(pdf instanceof Uint8Array)) throw new TypeError('承运商面单须为 PDF 文件');
    const bytes = Buffer.from(pdf);
    if (!/^%PDF-\d\.\d[\r\n]/.test(bytes.subarray(0, 10).toString('latin1')) ||
        !/%%EOF[\x00\t\n\f\r ]*$/.test(bytes.subarray(-1024).toString('latin1'))) {
      throw new TypeError('承运商面单须为完整的 PDF 文件');
    }
    if (typeof date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(date)) {
      throw new TypeError('面单存放日期须为 YYYY-MM-DD');
    }
    await checkDirectory();
    const datedDirectory = path.join(targetDirectory, date);
    await fs.mkdir(datedDirectory, { recursive: true });

    const stem = reference.replace(/[^A-Za-z0-9_-]+/g, '-').slice(0, 48);
    const digest = createHash('sha256').update(JSON.stringify([reference, carrierOrderId])).digest('hex');
    const file = path.join(datedDirectory, `label-${stem}-${digest}.pdf`);
    const lock = `${file}.lock`;
    const deadline = Date.now() + lockTimeoutMs;

    // A same-directory lock serializes writers across processes without needing NAS hard links.
    while (!(await hasMatchingLabel(file, bytes))) {
      try {
        await fs.mkdir(lock);
      } catch (error) {
        if (error.code !== 'EEXIST') throw new Error('无法锁定 NAS 面单');
        if (Date.now() >= deadline) throw new Error('等待 NAS 面单写入超时');
        await delay(50);
        continue;
      }
      try {
        if (!(await hasMatchingLabel(file, bytes))) {
          await publishLabel(datedDirectory, file, bytes);
        }
      } finally {
        await fs.rmdir(lock).catch(() => {});
      }
      break;
    }
    return file;
  }
  saveLabel.checkDirectory = checkDirectory;
  return saveLabel;
}

module.exports = { createNasLabelWriter };
