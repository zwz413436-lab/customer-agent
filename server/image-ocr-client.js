const {spawn}=require('child_process');
const readline=require('readline');
const crypto=require('crypto');

function createOcrClient({python,script,modelDir='',roots=[],timeoutMs=90000,maxBytes=12*1024*1024,maxPixels=16000000}={}){
 let child=null,closed=false;const pending=new Map();
 function stop(error){
  const old=child;child=null;
  for(const {reject,timer} of pending.values()){clearTimeout(timer);reject(new Error(error));}
  pending.clear();if(old)old.kill();
 }
 function start(){
  if(closed)throw new Error('ocr_closed');
  if(child)return child;
  if(!python||!script)throw new Error('ocr_not_configured');
  const current=spawn(python,[script],{windowsHide:true,stdio:['pipe','pipe','pipe'],env:{...process.env,
   PYTHONIOENCODING:'utf-8',IMAGE_ORDER_OCR_MODEL_DIR:modelDir,IMAGE_ORDER_OCR_ROOTS:JSON.stringify(roots),
   IMAGE_ORDER_OCR_MAX_BYTES:String(maxBytes),IMAGE_ORDER_OCR_MAX_PIXELS:String(maxPixels)}});
  child=current;
  current.on('error',()=>{if(child===current)stop('ocr_process_failed');});
  current.on('exit',()=>{if(child===current)stop('ocr_process_exited');});
  current.stdin.on('error',()=>{if(child===current)stop('ocr_process_failed');});
  current.stderr.on('data',()=>{}); // Drain diagnostics; never mix image text into app logs.
  const lines=readline.createInterface({input:current.stdout});
  let size=0;current.stdout.on('data',chunk=>{size+=chunk.length;if(size>20*1024*1024&&child===current)stop('ocr_response_too_large');});
  lines.on('line',line=>{
   size=0;let value;try{value=JSON.parse(line);}catch{return;}
   if(child!==current)return;
   const request=pending.get(value.id);if(!request)return;
   clearTimeout(request.timer);pending.delete(value.id);
   if(value.ok&&value.result&&Array.isArray(value.result.boxes))request.resolve(value.result);
   else request.reject(new Error(/^[a-z_]+$/.test(value.error||'')?value.error:'ocr_invalid_response'));
  });
  return current;
 }
 function request(file,options={}){return new Promise((resolve,reject)=>{
   let process;try{process=start();}catch(e){reject(e);return;}
   const id=crypto.randomUUID();const timer=setTimeout(()=>stop('ocr_timeout'),timeoutMs);
   pending.set(id,{resolve,reject,timer});process.stdin.write(JSON.stringify({id,path:file,...options})+'\n');
  });}
 return {
  recognize:file=>request(file),
  recheck:async(file,regions)=>{
   const result=await request(file,{mode:'order_recheck',regions});
   if(!Array.isArray(result.regions))throw Error('ocr_invalid_response');
   return result;
  },
  close(){closed=true;stop('ocr_closed');}
 };
}
module.exports={createOcrClient};
