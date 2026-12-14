(function(global){
 'use strict';
 function splitReply(value){
  let text=typeof value==='string'?value:'',analysis={},actions=[];
  for(let depth=0;depth<4;depth++)try{
   const parsed=JSON.parse(text);
   if(parsed&&typeof parsed==='object'&&!Array.isArray(parsed)&&['draft','reply_text','internal_analysis','suggested_actions_zh'].some(k=>k in parsed)){
    const body=parsed.draft??parsed.reply_text;
    text=typeof body==='string'?body:'';
    if(parsed.internal_analysis&&typeof parsed.internal_analysis==='object'&&!Array.isArray(parsed.internal_analysis))analysis=parsed.internal_analysis;
    if(Array.isArray(parsed.suggested_actions_zh))actions=parsed.suggested_actions_zh.filter(v=>typeof v==='string').slice(0,10);
   }else break;
   if(depth===3&&/^\s*\{/.test(text))text='';
  }catch(_){if(/^\s*[\[{]/.test(text)&&/"(?:internal_analysis|suggested_actions_zh|reply_text|draft)"\s*:/.test(text))text='';break;}
  const labels=[],pattern=/\[\s*Problem\s*:[^\]\r\n]*\]/gi;
  for(const match of text.matchAll(pattern)){
   const label={};for(const part of match[0].slice(1,-1).split('|')){const p=part.indexOf(':');if(p<0)continue;const key=part.slice(0,p).trim().toLowerCase();if(['problem','action','sku'].includes(key))label[key]=part.slice(p+1).trim().slice(0,200);}
   labels.push(label);
  }
  text=text.replace(pattern,'').replace(/\r\n/g,'\n')
   .replace(/Best regards,\s*\n(?:Bob\s*\nSUNVIE Support Team|Sunvie Lighting After-Sales Team)\s*$/i,'Best regards,\nLinda\nSUNVIE Support Team')
   .replace(/[ \t]+\n/g,'\n').replace(/\n{3,}/g,'\n\n').trim();
  return {text,labels,analysis,actions};
 }
 function labelsZh(labels){
  const problems={needs_order_id:'缺少订单号',usage:'使用咨询',general:'一般咨询',order_status:'订单状态',fault:'产品故障',product_fault:'产品故障'};
  const actions={ask_for_order_id:'索要订单号',reply:'回复客户',manual_review:'人工复核',handoff:'转人工',troubleshoot:'按流程排障',refund:'退款建议',resend:'补发建议',replace:'换货建议'};
  const translate=(v,map)=>map[String(v||'').toLowerCase()]||(/[\u3400-\u9fff]/.test(v||'')?v:'待确认');
  return [...new Set((labels||[]).filter(label=>label&&typeof label==='object').map(label=>[
   label.problem?'问题：'+translate(label.problem,problems):'',
   label.sku&&!['N/A','UNKNOWN'].includes(label.sku.toUpperCase())?'SKU：'+label.sku:'',
   label.action&&String(label.action).toLowerCase()!=='reply'?'建议动作：'+translate(label.action,actions):''
  ].filter(Boolean).join('；')).filter(Boolean))].join('\n');
 }
 const api={splitReply,labelsZh};if(typeof module!=='undefined'&&module.exports)module.exports=api;else global.ReplyFormat=api;
})(typeof window!=='undefined'?window:globalThis);
