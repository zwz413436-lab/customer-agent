const express=require('express');

function blockManualPreviewSend(req,res,next){
 const body=req.body||{};
 if(['manual_attachment_preview_id','manual_preview_id','manual_sku'].some(key=>Object.prototype.hasOwnProperty.call(body,key)))
  return res.status(403).json({error:'manual_attachment_preview_only',detail:'说明书附件目前仅供本地预览，尚未启用发送。'});
 return next();
}
function createManualAttachmentRouter(service){
 const router=express.Router();
 function fail(res,error){
  const message=String(error.message||'manual_preview_failed');
  const code=/^preview_not_found$/.test(message)?404:/changed|size_limit_unmet/.test(message)?409:400;
  return res.status(code).json({error:message});
 }
 router.post('/preview',async(req,res)=>{
  try{
   if(req.body?.send||req.body?.preview_only===false)throw Error('preview_only_endpoint');
   const data=await service.prepare(req.body);res.json({success:true,data});
  }catch(error){fail(res,error);}
 });
 for(const [route,method] of [['download','download'],['email-preview','emailPreview']]){
  router.get('/:id/'+route,async(req,res)=>{
   try{const file=await service[method](req.params.id);res.set('Cache-Control','no-store');res.type(file.mimeType);res.download(file.path,file.filename);}
   catch(error){fail(res,error);}
  });
 }
 return router;
}
module.exports={createManualAttachmentRouter,blockManualPreviewSend};
