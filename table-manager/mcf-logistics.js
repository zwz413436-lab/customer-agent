const {isDeepStrictEqual}=require('node:util');
const {beijingDay,followUpStatus}=require('./follow-up');
const missing='暂未获取';
function latestEvent(parcel) {
  const instant=text=>Date.parse(text.replace(' ','T')+(/(?:Z|[+-]\d{2}:\d{2})$/i.test(text)?'':'+08:00'));
  return (Array.isArray(parcel.tracking_events)?parcel.tracking_events:[])
    .filter(event=>typeof event?.eventDate==='string' && event.eventDate.length>10 && beijingDay(event.eventDate,{wallTime:true}))
    .sort((a,b)=>instant(b.eventDate)-instant(a.eventDate))[0];
}
function deliveryDate(event) {
  if(!event || ![event.event,event.eventDescription].some(text=>
    /^(?:配送成功|Package delivered)[.。!！]?\s*$/i.test(String(text||'').trim())))return '';
  return beijingDay(event.eventDate,{wallTime:true});
}
function logisticsExtra(snapshot) {
  const packages=Array.isArray(snapshot?.packages)?snapshot.packages:[];
  const lines=read=>packages.length?packages.map((p,i)=>{
    const id=[p.shipment_id,p.package_number].filter(v=>v!==null&&v!==undefined&&v!=='').join('/');
    return '包裹'+(i+1)+(id?' ['+id+']':'')+'：'+read(p);
  }).join('\n'):missing;
  const dates=packages.map(p=>deliveryDate(latestEvent(p)));
  return {
    mcf_latest_tracking:packages.some(p=>latestEvent(p)) ? lines(p=>{
      const event=latestEvent(p);
      return [...new Set([event?.event,event?.eventDescription].map(text=>String(text||'').trim()).filter(Boolean))].join('，');
    }) : '',
    mcf_delivered_on:dates.length && dates.every(Boolean) ? dates.sort().at(-1) : '',
    mcf_shipped_at:lines(p=>p.shipped_at_display||missing),
    mcf_package_tracking:lines(p=>p.tracking_number||missing),
    mcf_package_status:lines(p=>'包裹：'+(p.status||missing)+'；货件：'+(p.shipment_status||missing)),
    mcf_logistics_query_status:snapshot?.query_status==='available'?'已获取':packages.length?'暂未获取（保留历史，当前待核实）':missing,
    mcf_logistics_checked_at:snapshot?.checked_at||null,
    mcf_packages:packages,
  };
}
function mergeLogisticsExtra(current={},snapshot) {
  const unavailable=snapshot?.query_status!=='available';
  const next=logisticsExtra(unavailable && !snapshot?.packages?.length && current.mcf_packages?.length
    ? {...snapshot,packages:current.mcf_packages} : snapshot);
  if(unavailable) {
    let history=Boolean(next.mcf_packages.length);
    for(const key of ['mcf_shipped_at','mcf_package_tracking','mcf_package_status','mcf_latest_tracking','mcf_delivered_on']) {
      if(current[key] && current[key]!==missing) {next[key]=current[key];history=true;}
    }
    if(history)next.mcf_logistics_query_status='暂未获取（保留历史，当前待核实）';
  }
  const old=current.mcf_logistics_sync||{};
  const previous={...old.previous,...current.service_sync?.previous_extra};
  const protectedFields=new Set([...(old.protected||[]),...(current.service_sync?.protected_extra||[])]);
  const fields={...next};
  for(const key of ['mcf_shipped_at','mcf_package_tracking','mcf_package_status']) {
    if(Object.hasOwn(previous,key)?!isDeepStrictEqual(current[key],previous[key]):current[key]!=null&&current[key]!=='')protectedFields.add(key);
    if(protectedFields.has(key))fields[key]=current[key];
  }
  const result={...current,...fields,mcf_logistics_sync:{previous:next,protected:[...protectedFields]}};
  if(current.service_sync)result.service_sync={...current.service_sync,
    previous_extra:{...current.service_sync.previous_extra,...next},
    protected_extra:[...new Set([...(current.service_sync.protected_extra||[]),...protectedFields])]};
  return result;
}
module.exports={logisticsExtra,mergeLogisticsExtra,followUpStatus};
