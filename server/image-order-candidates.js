const {extractOrderIds}=require('./order-id');

function extractCandidates(boxes,{minScore=.98}={}) {
 if(!Array.isArray(boxes))return [];
 const valid=boxes.map((b,index)=>{
  if(!b||typeof b.text!=='string'||!Number.isFinite(b.score)||b.score<0||b.score>1||
    !Array.isArray(b.box)||b.box.length!==4||b.box.some(p=>!Array.isArray(p)||p.length!==2||p.some(n=>!Number.isFinite(n))))return null;
  const xs=b.box.map(p=>p[0]),ys=b.box.map(p=>p[1]);
  return {...b,index,left:Math.min(...xs),right:Math.max(...xs),top:Math.min(...ys),bottom:Math.max(...ys)};
 }).filter(Boolean).sort((a,b)=>a.top-b.top||a.left-b.left);
 const found=new Map();
 function add(parts){
  const raw_text=parts.map(p=>p.text).join('');
  const score=Math.min(...parts.map(p=>p.score));
  for(const order_id of extractOrderIds(raw_text)){
   const candidate={order_id,score,raw_text,boxes:parts.map(p=>p.index),needs_review:score<minScore};
   const previous=found.get(order_id);
   if(!previous||score>previous.score)found.set(order_id,candidate);
  }
 }
 for(const b of valid){
  add([b]);
  let line=[b],last=b;
  for(let count=0;count<2;count++){
   const height=Math.max(1,last.bottom-last.top);
   const next=valid.filter(p=>p!==last&&!line.includes(p)&&p.left>=last.right-2&&p.left-last.right<=height*2&&
    Math.abs((p.top+p.bottom-last.top-last.bottom)/2)<=height*.5).sort((a,c)=>a.left-c.left)[0];
   if(!next)break;
   line=[...line,next];add(line);last=next;
  }
 }
 return [...found.values()];
}
module.exports={extractCandidates};
