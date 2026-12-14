// Calendar dates are Beijing dates; timezone-free logistics timestamps are
// interpreted as Beijing wall time. Refund timestamps require an explicit zone.
function validDay(value) {
  if(typeof value!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(value))return '';
  const date=new Date(value+'T00:00:00Z');
  return Number.isFinite(date.getTime())&&date.toISOString().slice(0,10)===value?value:'';
}
function beijingDay(value,{wallTime=false}={}) {
  if(value instanceof Date)return Number.isFinite(value.getTime())
    ? new Date(value.getTime()+8*3600000).toISOString().slice(0,10):'';
  const text=String(value||'').trim();
  if(!validDay(text.slice(0,10)))return '';
  if(text.length===10)return wallTime?text:'';
  let iso=text.replace(' ','T');
  if(wallTime&&/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$/.test(iso))iso+='+08:00';
  if(!/^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/i.test(iso))return '';
  return beijingDay(new Date(iso));
}
function refundSucceeded(extra) {
  // An explicit newer lookup result overrides the workbench fallback.
  return extra.refund_status ? extra.refund_status==='退款成功'||extra.refund_status==='退款成功（订单已核实）'
    : extra.service_sync?.refund_status==='succeeded';
}
function observeRefundSuccess(extra,now=new Date(),{reconcileProgress=false}={}) {
  // Repair a legacy pending display from before local success. A fresh platform
  // lookup opts out, and uncertain/failed lookup results are never promoted.
  if(reconcileProgress&&extra.service_sync?.refund_status==='succeeded'&&
      ['待确认退款','待提交退款','退款处理中'].includes(extra.refund_status)) {
    extra={...extra,refund_status:'退款成功',refund_success_observed_at:now.toISOString()};
  }
  if(!refundSucceeded(extra))return extra;
  const day=beijingDay(extra.refund_verified_at_iso)||validDay(extra.refund_succeeded_on)||
    beijingDay(extra.refund_success_observed_at)||
    (extra.refund_status?beijingDay(extra.refund_checked_at):'')||beijingDay(now);
  return {...extra,refund_succeeded_on:day};
}
function followUpStatus(extra,current,now=new Date()) {
  if(current==='已回访')return current;
  const today=beijingDay(now);
  const delivery=validDay(extra.mcf_delivered_on);
  const refund=refundSucceeded(extra)?validDay(extra.refund_succeeded_on):'';
  return today&&[delivery,refund].some(day=>day&&day<today)?'待回访':current||null;
}
module.exports={validDay,beijingDay,refundSucceeded,observeRefundSuccess,followUpStatus};
