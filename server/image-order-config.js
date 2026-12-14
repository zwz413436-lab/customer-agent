const fs=require('fs');
const keys=new Set(['IMAGE_ORDER_OCR_ENABLED','IMAGE_ORDER_OCR_CALIBRATED','IMAGE_ORDER_OCR_PYTHON',
 'IMAGE_ORDER_OCR_MODEL_DIR','IMAGE_ORDER_OCR_MIN_SCORE','IMAGE_ORDER_OCR_ROOTS','IMAGE_ORDER_OCR_MAX_BYTES',
 'IMAGE_ORDER_OCR_MAX_PIXELS','IMAGE_ORDER_OCR_TIMEOUT_MS','IMAGE_ORDER_OCR_MAX_ATTEMPTS']);
function loadImageOrderEnv(file,env=process.env){
 if(!fs.existsSync(file))return env;
 for(const raw of fs.readFileSync(file,'utf8').split(/\r?\n/)){
  const line=raw.trim();if(!line||line.startsWith('#'))continue;
  const at=line.indexOf('=');if(at<1)continue;
  const key=line.slice(0,at).trim();if(!keys.has(key)||env[key]!==undefined)continue;
  let value=line.slice(at+1).trim();
  if(value.length>1&&((value.startsWith('"')&&value.endsWith('"'))||(value.startsWith("'")&&value.endsWith("'"))))value=value.slice(1,-1);
  env[key]=value;
 }
 return env;
}
module.exports={loadImageOrderEnv};
