// Only data templates are accepted. Every regex fragment is owned by this module.
const slots=['address1','address2','city','region','postcode'];
const {streetSuffix}=require('./customer-address-layout');
const learnableSuffixes=new Set([...(streetSuffix.match(/[A-Z]{2,}/g)||[]),
 'TRACE','TRCE','MEWS','GLEN','ROW','TURN','LANDING','LDG','BEND','CRESCENT','CRES']);
const escape=value=>value.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
const wordLabels=new Set('address street line city state province zip postal code region apt unit suite'.split(' '));
function validGap(gap){
 return typeof gap==='string'&&gap.length>0&&gap.length<=48&&!/[^\p{L}\s,;:|/=#.-]/u.test(gap)&&
   !/\n[ \t]*\n/.test(gap)&&[...gap.matchAll(/\p{L}+/gu)].every(([word])=>wordLabels.has(word.toLowerCase()));
}
function validRule(rule){
 return rule?.version===1&&['US','CA'].includes(rule.country)&&learnableSuffixes.has(rule.street_suffix)&&
  Array.isArray(rule.order)&&[4,5].includes(rule.order.length)&&new Set(rule.order).size===rule.order.length&&
  ['address1','city','region','postcode'].every(key=>rule.order.includes(key))&&rule.order.every(key=>slots.includes(key))&&
  Array.isArray(rule.gaps)&&rule.gaps.length===rule.order.length-1&&rule.gaps.every(validGap);
}
function inferTemplate(body,address){
 const street_suffix=address.address1?.match(/\b([\p{L}]{2,16})\.?$/u)?.[1]?.toUpperCase();
 if(!street_suffix)return null;
 const spans=[];
 for(const key of slots){
   if(key==='address2'&&!address[key])continue;
   if(!address[key])return null;
   const pattern=escape(address[key]).replace(/\s+/g,'\\s+');
   const matches=[...body.matchAll(new RegExp('(?<![\\p{L}\\p{N}])'+pattern+'(?![\\p{L}\\p{N}])','giu'))];
   if(matches.length!==1)return null;
   spans.push({key,start:matches[0].index,end:matches[0].index+matches[0][0].length});
 }
 spans.sort((a,b)=>a.start-b.start);
 if(spans.at(-1).end-spans[0].start>400||spans.some((s,i)=>i&&s.start<spans[i-1].end))return null;
 const rule={version:1,country:address.country_code,street_suffix,order:spans.map(s=>s.key),
   gaps:spans.slice(1).map((s,i)=>body.slice(spans[i].end,s.start))};
 return validRule(rule)?rule:null;
}
function gapPattern(gap){
 if(!gap.trim())return '[ \\t]+|[ \\t]*\\n[ \\t]*';
 return '[ \\t\\n]*'+escape(gap.trim()).replace(/\s+/g,'[ \\t\\n]*')+'[ \\t\\n]*';
}
function templateMatches(body,rules){
 const found=[];
 for(const rule of rules){
  if(!validRule(rule))continue;
  const patterns={
   address1:String.raw`\d{1,6}[A-Z]?[ \t\n]+[\p{L}\p{N} .'-]{1,100}?[ \t]+${escape(rule.street_suffix)}\.?`,
   address2:String.raw`(?:APT\.?|UNIT|SUITE|STE\.?|#)[ \t]*[\w-]+`,
   city:String.raw`[\p{L}][\p{L} .'-]{0,59}?`,
   region:String.raw`[\p{L}][\p{L} ]{1,31}?`,
   postcode:rule.country==='US'?String.raw`\d{5}(?:-\d{4})?`:String.raw`[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z][ \t]?\d[ABCEGHJ-NPRSTV-Z]\d`,
  };
  const fields=rule.order.map((key,i)=>(i?'(?:'+gapPattern(rule.gaps[i-1])+')':'')+`(?<${key}>${patterns[key]})`).join('');
  const expression=new RegExp(String.raw`(?:^|\n|\b(?:address|destination)\b[^\n\d]{0,60})[ \t]*[\[【(]?[ \t]*${fields}(?=$|[\s,.;\]】)])`,'gimu');
  for(const match of body.matchAll(expression))found.push({fields:match.groups,rule,after:body.slice(match.index+match[0].length)});
 }
 return found;
}
module.exports={inferTemplate,validRule,templateMatches};
