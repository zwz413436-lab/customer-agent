// Read-only projection of retired feedback JSON; persisted evidence is unchanged.
const reasons=new Set(['safety_risk','current_message_safety_risk','product_safety_review_required']);
function hasLegacyReview(value){
 if(Array.isArray(value))return value.some(hasLegacyReview);
 if(!value||typeof value!=='object')return false;
 return Object.entries(value).some(([key,item])=>
  (['reason','service_review_reason','source_review_reason','customer_feedback','model_customer_feedback'].includes(key)&&reasons.has(item))||
  (key==='kind'&&item==='safety_hold')||hasLegacyReview(item));
}
function readReviewSnapshot(value){
 if(Array.isArray(value))return value.map(readReviewSnapshot);
 if(!value||typeof value!=='object')return value;
 const result={};
 for(let [key,item]of Object.entries(value)){
  if(['safety_rule_override','safety_template'].includes(key))continue;
  if(key==='safety_quote'){if(!Object.hasOwn(result,'feedback_quote'))result.feedback_quote=item;continue;}
  if(['customer_feedback','model_customer_feedback'].includes(key)&&reasons.has(item))item='none';
  else if(['reason','service_review_reason','source_review_reason','suggested_action'].includes(key)&&reasons.has(item))item='review_required';
  else if(key==='kind'&&item==='safety_hold')item='internal_review';
  Object.defineProperty(result,key,{value:readReviewSnapshot(item),enumerable:true,writable:true,configurable:true});
 }
 if(hasLegacyReview(value)&&(value.service_stage||value.service_classification||value.service_snapshot)){
  result.service_stage='manual_review';result.service_review_reason='review_required';
  result.service_followup={kind:'internal_review',requires_human_review:true,customer_reply_required:false};
  result.reply_draft='';if(Object.hasOwn(result,'draft'))result.draft='';
 }
 return result;
}
module.exports={hasLegacyReview,readReviewSnapshot};
