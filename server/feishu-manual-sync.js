const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {createHash} = require('node:crypto');

const hash = bytes => createHash('sha256').update(bytes).digest('hex');

function parseSource(value) {
  const raw = typeof value === 'string' ? value : JSON.stringify(value ?? '');
  const matches = [...new Set(raw.match(/https:\/\/[a-z0-9-]+\.feishu\.cn\/(?:file|drive\/folder)\/[a-z0-9]+/gi) || [])];
  if (matches.length > 1) throw Error('multiple_manual_links');
  if (!matches.length) return null;
  const url = new URL(matches[0]);
  const parts = url.pathname.split('/');
  return {url: url.href, token: parts.at(-1), folder: parts[1] === 'drive'};
}

function safePart(value) {
  const name = String(value).replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').replace(/[. ]+$/, '').slice(0, 160).replace(/[. ]+$/, '') || '_';
  return /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)/i.test(name) ? '_'+name : name;
}

function createManualSync({db, root, appToken, tableId, manualFieldId, readRecord, download, validatePdf}) {
  root = fs.realpathSync(root);
  const sourceFor = db.prepare('SELECT source_url FROM product_manual_source WHERE product_sku=?').pluck();
  const productFor = db.prepare('SELECT sku FROM product WHERE sku=?').pluck();
  const mappingsFor = db.prepare('SELECT * FROM product_manual_file WHERE product_sku=? ORDER BY file_order,file_path');
  const removeMappings = db.prepare('DELETE FROM product_manual_file WHERE product_sku=?');
  const insert = db.prepare(`INSERT INTO product_manual_file
    (product_sku,file_path,file_name,file_sha256,file_size,page_count,file_order,source_workbook,source_sha256,source_sheet,source_row)
    VALUES (@sku,@filePath,@name,@sha256,@size,@pages,@order,@workbook,@sourceHash,@sheet,@row)`);
  const setSource = db.prepare(`INSERT INTO product_manual_source (product_sku,source_url,updated_at)
    VALUES (?, ?, datetime('now')) ON CONFLICT(product_sku) DO UPDATE SET
    source_url=excluded.source_url,updated_at=excluded.updated_at`);
  const tasks = new Map();

  function contained(filePath) {
    const relative = path.relative(root, fs.realpathSync(filePath));
    return relative !== '..' && !relative.startsWith('..'+path.sep) && !path.isAbsolute(relative);
  }

  const publish = db.transaction((sku, source, previous, files, created) => {
    if (sourceFor.get(sku) !== previous) return false;
    const old = mappingsFor.all(sku);
    const selected = files.map((file,index) => {
      const existing = old.find(row => row.file_sha256 === file.sha256 &&
        fs.existsSync(row.file_path) && contained(row.file_path) &&
        hash(fs.readFileSync(row.file_path)) === file.sha256);
      let filePath = existing?.file_path;
      if (!filePath) {
        const directory = path.join(root, '飞书同步', safePart(sku)+'-'+hash(sku).slice(0,12),
          file.sha256, ...file.parts.slice(0,-1));
        fs.mkdirSync(directory,{recursive:true});
        if (!contained(directory)) throw Error('manual_path_outside_root');
        filePath = path.join(directory, file.parts.at(-1));
        try {
          fs.copyFileSync(file.tempPath,filePath,fs.constants.COPYFILE_EXCL);
          created.push(filePath);
        } catch (error) {
          if (error.code !== 'EEXIST' || !contained(filePath) ||
              hash(fs.readFileSync(filePath)) !== file.sha256) throw error;
        }
      }
      const provenance = existing || old[0];
      return {sku,filePath,name:path.basename(filePath),sha256:file.sha256,size:file.size,
        pages:file.pages,order:index+1,workbook:provenance?.source_workbook||source.url,
        sourceHash:provenance?.source_sha256||hash(source.url),
        sheet:provenance?.source_sheet||'飞书说明书',row:provenance?.source_row||0};
    });
    removeMappings.run(sku);
    for (const file of selected) insert.run(file);
    setSource.run(sku,source.url);
    return true;
  });

  async function syncRecord(recordId) {
    const record = await readRecord(recordId);
    const sku = record?.sku;
    const source = parseSource(record?.url);
    if (!sku || !source || !productFor.get(sku)) return 'skipped';
    const previous = sourceFor.get(sku);
    if (parseSource(previous)?.token === source.token &&
        parseSource(previous)?.folder === source.folder) return 'unchanged';
    const stage = fs.mkdtempSync(path.join(os.tmpdir(),'feishu-manual-stage-'));
    const created = [];
    try {
      const incoming = await download(source,stage);
      if (!incoming.length) throw Error('no_pdfs');
      const files = [];
      const hashes = new Set();
      for (const [index,item] of incoming.entries()) {
        const tempPath = item.tempPath || path.join(stage,String(index)+'.pdf');
        if (item.bytes) fs.writeFileSync(tempPath,item.bytes,{flag:'wx'});
        const pages = await validatePdf(tempPath);
        if (!Number.isInteger(pages) || pages < 1) throw Error('invalid_pdf_pages');
        const sha256 = hash(fs.readFileSync(tempPath));
        if (hashes.has(sha256)) continue;
        hashes.add(sha256);
        const parts = item.parts.map(safePart);
        if (!parts.length || !/\.pdf$/i.test(parts.at(-1))) throw Error('invalid_pdf_name');
        files.push({parts,tempPath,pages,sha256,size:fs.statSync(tempPath).size});
      }
      const latest = await readRecord(recordId);
      if (latest?.sku !== sku || parseSource(latest?.url)?.url !== source.url) return 'superseded';
      return publish.immediate(sku,source,previous,files,created) ? 'updated' : 'superseded';
    } catch (error) {
      for (const filePath of created) fs.rmSync(filePath,{force:true});
      throw error;
    } finally {
      fs.rmSync(stage,{recursive:true,force:true});
    }
  }

  async function handleEvent(event) {
    if (event.file_token !== appToken || event.table_id !== tableId) return [];
    const recordIds = new Set();
    for (const action of event.action_list || []) {
      if (!action.record_id || !['record_edited','record_added'].includes(action.action)) continue;
      const fields = [...(action.before_value || []), ...(action.after_value || [])];
      if (action.action === 'record_edited' && manualFieldId && fields.length &&
          !fields.some(field => field.field_id === manualFieldId)) continue;
      recordIds.add(action.record_id);
    }
    return Promise.all([...recordIds].map(id => {
      const previous = tasks.get(id) || Promise.resolve();
      const next = previous.catch(()=>{}).then(()=>syncRecord(id));
      tasks.set(id,next);
      return next.finally(()=>{if (tasks.get(id)===next) tasks.delete(id);});
    }));
  }
  return {handleEvent};
}
module.exports = {createManualSync, parseSource};
