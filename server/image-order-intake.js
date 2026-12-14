const crypto=require('crypto');
const {currentMailBody}=require('./customer-addresses');
function createImageOrderIntake({store,enabled}){
 return (mail,saved)=>{
  if(mail.direction!=='收'||!enabled())return false;
  const body=currentMailBody(mail.body_text);
  const suppliedOrderDocument=/^\s*(?:please\s+)?(?:see|find)\s+(?:the\s+)?(?:attached\s+)?(?:invoice|order confirmation|order receipt)\b/i.test(body) &&
    /\b(?:attached|below|order (?:number|id))\b/i.test(body);
  const singlePdf=saved.filter(attachment=>attachment.mime_type==='application/pdf').length===1;
  const images = saved.filter((attachment) => {
    const name = attachment.filename || '';
    const mime = attachment.mime_type || '';
    return /^image\//i.test(mime) || /\.(png|jpe?g|webp|tiff?)$/i.test(name) ||
      (mime === 'application/pdf' && (/(?:order[ _-]*(?:details|confirmation|receipt)|invoice|订单).*\.pdf$/i.test(name) ||
        (singlePdf && suppliedOrderDocument && /\.pdf$/i.test(name))));
  });
  if(!images.length)return false;
  const attachments=images.filter(a=>a.storage_path).map(a=>({id:a.id,storage_path:a.storage_path,
   content_hash:crypto.createHash('sha256').update(a.content).digest('hex'),content_id:a.content_id||'',is_inline:!!a.is_inline}));
  const failure=images.some(a=>!a.storage_path)?'attachment_save_failed':null;
  const created=store.enqueue({messageId:mail.message_id,attachments,failure});
  return created&&!mail.order_ids;
 };
}
let intake=()=>false;
function configureImageOrderIntake(options){intake=typeof options==='function'?options:createImageOrderIntake(options);}
function enqueueMailImages(mail,saved){return intake(mail,saved);}
module.exports={createImageOrderIntake,configureImageOrderIntake,enqueueMailImages};
