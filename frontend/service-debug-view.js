(function(global){
 'use strict';
 function traceNodes(run){return Array.isArray(run?.nodes)?run.nodes:[];}
 function logEntries(run){
  if(!run)return [];
  const rows=traceNodes(run).map((e,i)=>({id:run.run_id+':'+i,run_id:run.run_id,node:e.node,index:i,level:e.status==='error'?'ERROR':e.status==='warning'?'WARN':'INFO',time:e.started_at||run.started_at,message:e.status+' · '+(e.duration_ms??'—')+' ms'+(e.error?' · '+e.error:'')}));
  rows.push({id:run.run_id+':run',run_id:run.run_id,node:'',index:-1,level:['error','interrupted'].includes(run.status)?'ERROR':'INFO',time:run.finished_at||run.started_at,message:'Run '+run.status+(run.duration_ms!=null?' · '+Number(run.duration_ms).toFixed(0)+' ms':'')});return rows;
 }
 function filterLogs(rows,{level='',node='',search=''}={}){const term=search.toLowerCase();return rows.filter(e=>(!level||e.level===level)&&(!node||e.node===node)&&(!term||[e.node,e.message,e.run_id,e.level].join(' ').toLowerCase().includes(term)));}
 function overview(card={}){return {intent:card.intent||'未分类',subIntent:card.sub_intent||card.classification?.request_purpose||'未分类',parent:card.taxonomy?.parent?.label||card.taxonomy?.parent?.code||'未匹配',child:card.taxonomy?.child?.label||card.taxonomy?.child?.code||'未匹配',product:card.product?.sku||card.identity?.sku?.value||'待确认',order:card.identity?.order?.values?.join(', ')||'未提供',stage:card.stage||'待运行',reason:card.route_reason||'未记录',review:card.review?.action||card.status||'待运行'};}
 const api={traceNodes,logEntries,filterLogs,overview};if(typeof module!=='undefined'&&module.exports)module.exports=api;else global.ServiceDebugView=api;
})(typeof window!=='undefined'?window:globalThis);
