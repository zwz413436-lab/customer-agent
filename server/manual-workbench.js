const path=require('path'),fs=require('fs'),readline=require('readline');
const {spawn}=require('child_process');
const {createManualAttachmentService}=require('./manual-attachments');

function createManualWorkbench({catalogDb,cacheRoot,python=process.env.MANUAL_TEST_PYTHON||process.env.MANUAL_ATTACHMENTS_PYTHON||'python',
 spawnWorker=spawn,requestTimeoutMs=150000}={}){
 const root=path.resolve(__dirname,'..');let child=null,sequence=0,busy=false;const pending=new Map();
 function invalidate(worker,error){
  if(child!==worker)return;
  child=null;
  for(const [id,job] of pending){if(job.worker!==worker)continue;clearTimeout(job.timer);pending.delete(id);job.reject(error);}
  worker.kill();
 }
 function start(){
  if(child)return;
  const runtime=path.join(root,'tmp','runtime-smoke-torch26');
  const worker=spawnWorker(python,['-u',path.join(root,'tools','manual_test_worker.py')],{cwd:root,windowsHide:true,
   env:{...process.env,MANUAL_TEST_CATALOG_DB:catalogDb,PYTHONIOENCODING:'utf-8',OMP_NUM_THREADS:'4',MKL_NUM_THREADS:'4',
    PYTHONPATH:[fs.existsSync(runtime)?runtime:'',process.env.PYTHONPATH||''].filter(Boolean).join(path.delimiter)},stdio:['pipe','pipe','pipe']});
  child=worker;
  readline.createInterface({input:worker.stdout}).on('line',line=>{
   try{const message=JSON.parse(line),job=pending.get(message.id);if(!job)return;pending.delete(message.id);clearTimeout(job.timer);
    message.error?job.reject(Error(message.error)):job.resolve(message.value);
   }catch(_){}
  });
  worker.stderr.on('data',data=>process.stderr.write('[manual-test] '+data));
  const fail=()=>invalidate(worker,Error('manual_worker_unavailable'));
  worker.on('error',fail);worker.on('exit',fail);worker.stdin.on('error',fail);
 }
 function call(operation,body){
  start();return new Promise((resolve,reject)=>{
   const worker=child,id=++sequence,timer=setTimeout(()=>invalidate(worker,Error('manual_test_timeout')),requestTimeoutMs);
   pending.set(id,{resolve,reject,timer,worker});worker.stdin.write(JSON.stringify({id,operation,body})+'\n');
  });
 }
 return {attachments:createManualAttachmentService({dbPath:catalogDb,cacheRoot,python}),
  catalog:()=>call('catalog'),
  async ask(body){if(busy)throw Error('manual_test_busy');busy=true;try{return await call('ask',body);}finally{busy=false;}},
  close(){if(child)invalidate(child,Error('manual_worker_closed'));}
 };
}
module.exports={createManualWorkbench};
