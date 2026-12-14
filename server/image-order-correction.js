const {extractCandidates}=require('./image-order-candidates');
function bounds(boxes){
 const points=boxes.flatMap(b=>b.box||[]);
 if(!points.length||points.some(p=>!Array.isArray(p)||p.length!==2||p.some(n=>!Number.isFinite(n))))return null;
 const xs=points.map(p=>p[0]),ys=points.map(p=>p[1]);
 return {left:Math.min(...xs),right:Math.max(...xs),top:Math.min(...ys),bottom:Math.max(...ys)};
}
function orderRegion(candidate,boxes,id){
 const b=bounds((candidate.boxes||[]).map(i=>boxes[i]).filter(Boolean));
 if(!b||b.right<=b.left||b.bottom<=b.top)return null;
 return {id,box:[[b.left,b.top],[b.right,b.top],[b.right,b.bottom],[b.left,b.bottom]]};
}
function selectCorrection(region,result,{minScore=.98}={}){
 if(!region||!result||result.id!==region.id||!Array.isArray(result.passes)||result.passes.length!==2
  ||new Set(result.passes.map(p=>p.variant)).size!==2
  ||result.passes.some(p=>!['upscale','contrast'].includes(p.variant)))return {outcome:'unconfirmed'};
 const source=bounds([region]),evidence=[];
 if(!source)return {outcome:'unconfirmed'};
 for(const pass of result.passes){
  const candidates=extractCandidates(pass.boxes,{minScore}).filter(c=>{
   if(c.needs_review)return false;
   const b=bounds(c.boxes.map(i=>pass.boxes[i]));if(!b)return false;
   const h=Math.max(1,source.bottom-source.top),bh=Math.max(1,b.bottom-b.top);
   const overlap=Math.min(b.right,source.right)-Math.max(b.left,source.left);
   const vertical=Math.min(b.bottom,source.bottom)-Math.max(b.top,source.top);
   return Math.abs((b.top+b.bottom-source.top-source.bottom)/2)<=Math.max(4,h*.6)
    &&vertical>=Math.min(h,bh)*.6&&Math.min(h,bh)/Math.max(h,bh)>=.4
    &&overlap>=Math.min(source.right-source.left,b.right-b.left)*.5;
  });
  if(candidates.length!==1)return {outcome:'unconfirmed'};
  evidence.push({variant:pass.variant,candidate:candidates[0],boxes:pass.boxes});
 }
 if(evidence[0].candidate.order_id!==evidence[1].candidate.order_id)return {outcome:'disagreement'};
 return {outcome:'agreed',candidate:{...evidence[0].candidate,score:Math.min(...evidence.map(p=>p.candidate.score))},evidence};
}
module.exports={orderRegion,selectCorrection};
