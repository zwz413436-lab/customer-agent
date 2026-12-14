// Preview preparation only: no SMTP client, transport or email-row writes.
const fs=require('fs');const path=require('path');const crypto=require('crypto');
const {execFile}=require('child_process');const {promisify}=require('util');
const {pipeline}=require('stream/promises');const Database=require('better-sqlite3');
const MailComposer=require('nodemailer/lib/mail-composer');
const execute=promisify(execFile),MAX_BYTES=30*1024*1024;
async function hashFile(file){const hash=crypto.createHash('sha256');for await(const chunk of fs.createReadStream(file))hash.update(chunk);return hash.digest('hex');}

function createManualAttachmentService({dbPath,cacheRoot,python,runBuilder,root=path.resolve(__dirname,'..')}={}){
 if(!dbPath||!cacheRoot)throw Error('manual_attachment_configuration_missing');
 dbPath=path.resolve(dbPath);cacheRoot=path.resolve(cacheRoot);
 let pythonPromise;
 async function pythonCommand(){
  if(python||process.env.MANUAL_ATTACHMENTS_PYTHON)return python||process.env.MANUAL_ATTACHMENTS_PYTHON;
  // Reuse the documented Conda `rag` environment when the shell's Python is
  // the Conda base interpreter. Explicit configuration always takes priority.
  if(!pythonPromise)pythonPromise=execute('python',['-c','import sys;print(sys.executable)'],{windowsHide:true,timeout:10000})
   .then(({stdout})=>{const executable=stdout.trim();const candidate=path.join(path.dirname(executable),'envs','rag',process.platform==='win32'?'python.exe':'bin/python');return fs.existsSync(candidate)?candidate:executable;});
  return pythonPromise;
 }
 async function build({sku,identityKind,outputDir}){
  const {stdout}=await execute(await pythonCommand(),[path.join(root,'tools','prepare_manual_attachments.py'),
   '--db',dbPath,'--sku',sku,'--identity-kind',identityKind,'--output',outputDir],
   {cwd:root,windowsHide:true,timeout:240000,maxBuffer:1024*1024,env:{...process.env,PYTHONIOENCODING:'utf-8'}})
   .catch(error=>{try{const value=JSON.parse(String(error.stdout||'').trim().split(/\r?\n/).pop());throw Error(value.error||'manual_preparation_failed');}catch(parsed){if(parsed instanceof SyntaxError)throw Error('manual_preparation_failed');throw parsed;}});
  return JSON.parse(stdout.trim().split(/\r?\n/).pop());
 }
 function directory(id){if(!/^[a-f0-9]{32}$/.test(id||''))throw Error('invalid_preview_id');return path.join(cacheRoot,id);}
 function present(id,m){return {id,preview_only:true,sku:m.sku,product_name:m.product_name,filename:m.filename,
  mime_type:m.mime_type,size_bytes:m.size_bytes,original_size_bytes:m.original_size_bytes,
  source_count:m.source_count,compression:m.compression,
  download_url:`/api/manual-attachments/${id}/download`,email_preview_url:`/api/manual-attachments/${id}/email-preview`};}
 async function validated(id){
  const dir=directory(id);let m;
  try{m=JSON.parse(await fs.promises.readFile(path.join(dir,'manifest.json'),'utf8'));}catch(_){throw Error('preview_not_found');}
  if(m.preview_only!==true||!m.filename||path.basename(m.filename)!==m.filename||/[^\x20-\x7e]|[\\/\r\n]/.test(m.filename))throw Error('invalid_preview_manifest');
  const file=path.join(dir,m.filename);
  if((await fs.promises.stat(file)).size!==m.size_bytes||m.size_bytes>MAX_BYTES||await hashFile(file)!==m.sha256)throw Error('prepared_attachment_changed');
  const db=new Database(dbPath,{readonly:true,fileMustExist:true});let product,mappings;
  try{product=db.prepare('SELECT name_en FROM product WHERE sku=? AND active=1').get(m.sku);
   mappings=db.prepare('SELECT file_path,file_sha256 FROM product_manual_file WHERE product_sku=?').all(m.sku);
  }finally{db.close();}
  if(!product||product.name_en!==m.product_name)throw Error('product_changed');
  const expected=new Set(m.sources.map(s=>s.sha256)),current=new Set(mappings.map(s=>s.file_sha256));
  if(expected.size!==current.size||[...expected].some(s=>!current.has(s)))throw Error('manual_mapping_changed');
  for(const source of mappings)if(!fs.existsSync(source.file_path)||await hashFile(source.file_path)!==source.file_sha256)throw Error('source_changed');
  return {manifest:m,path:file};
 }
 return {
  async prepare(input={}){
   const sku=String(input.sku||'').trim(),identityKind=input.identity_kind||'internal_sku';
   if(!sku||sku.length>160||/[\x00-\x1f]/.test(sku))throw Error('invalid_sku');
   if(!['internal_sku','seller_sku'].includes(identityKind))throw Error('invalid_sku_kind');
   const id=crypto.randomBytes(16).toString('hex'),outputDir=directory(id);
   await fs.promises.mkdir(outputDir,{recursive:true});
   const m=await (runBuilder||build)({sku,identityKind,outputDir});
   const verified=await validated(id);
   return present(id,verified.manifest);
  },
  async download(id){const a=await validated(id);return {path:a.path,filename:a.manifest.filename,mimeType:a.manifest.mime_type};},
  async asMailAttachment(id){
   const a=await validated(id),buffer=await fs.promises.readFile(a.path);
   if(crypto.createHash('sha256').update(buffer).digest('hex')!==a.manifest.sha256)throw Error('prepared_attachment_changed');
   return {originalname:a.manifest.filename,buffer,mimetype:a.manifest.mime_type,sku:a.manifest.sku,sha256:a.manifest.sha256};
  },
  async emailPreview(id){
   const a=await this.asMailAttachment(id);
   const filename=a.originalname.replace(/\.(pdf|zip)$/i,'.eml'),dir=directory(id);
   const target=path.join(dir,filename),temp=path.join(dir,crypto.randomBytes(8).toString('hex')+'.tmp');
   const message=new MailComposer({from:'contact-06@example.invalid',to:'contact-06@example.invalid',
    subject:'[PREVIEW ONLY] '+a.originalname,text:'Local attachment preview. No email was sent.',
    attachments:[{filename:a.originalname,content:a.buffer,contentType:a.mimetype}]}).compile();
   try{await pipeline(message.createReadStream(),fs.createWriteStream(temp,{flags:'wx'}));await fs.promises.rename(temp,target);}
   finally{await fs.promises.unlink(temp).catch(()=>{});}
   return {path:target,filename,mimeType:'message/rfc822'};
  }
 };
}
module.exports={createManualAttachmentService};
