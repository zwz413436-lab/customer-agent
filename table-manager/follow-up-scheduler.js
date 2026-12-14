const {isDeepStrictEqual}=require('node:util');
const {observeRefundSuccess,followUpStatus}=require('./follow-up');

// Only stored facts are read: no platform calls, no MCF requirement for refunds.
async function refreshDueFollowUps({pool,now=new Date()}) {
  const report={scanned:0,updated:0,conflicts:0,failed:0};
  const {rows}=await pool.query("SELECT record_id,version,extra,follow_up_plan FROM after_sales.records WHERE deleted_at IS NULL AND follow_up_plan IS DISTINCT FROM '已回访'");
  for(const row of rows) {
    report.scanned++;
    if(row.follow_up_plan==='已回访')continue;
    const extra=observeRefundSuccess(row.extra||{},now,{reconcileProgress:true});
    const status=followUpStatus(extra,row.follow_up_plan,now);
    if(isDeepStrictEqual(extra,row.extra||{})&&status===(row.follow_up_plan||null))continue;
    try {
      const result=await pool.query('UPDATE after_sales.records SET extra = $2, follow_up_plan = $4, version = version + 1, updated_at = now()'+
        " WHERE record_id = $1 AND version = $3 AND deleted_at IS NULL AND follow_up_plan IS DISTINCT FROM '已回访'",
        [row.record_id,extra,row.version,status]);
      if(result.rowCount)report.updated++;else report.conflicts++;
    }catch {report.failed++;}
  }
  return report;
}
function startFollowUpScheduler({pool,now=()=>new Date(),setInterval:schedule=setInterval,
  clearInterval:cancel=clearInterval,onError=()=>console.error('[Table manager] follow-up sweep failed; will retry.')}={}) {
  let running,closed=false;
  function run() {
    if(closed)return Promise.resolve();
    if(!running)running=refreshDueFollowUps({pool,now:now()}).then(report=>{
      if(report.failed)onError();
      console.info('[Table manager] follow-up sweep completed '+JSON.stringify({finished_at:new Date().toISOString(),...report}));
      return report;
    }).catch(onError).finally(()=>{running=null;});
    return running;
  }
  const timer=schedule(run,60000);timer.unref?.();
  void run();
  return {run,async close(){closed=true;cancel(timer);await running;}};
}
module.exports={refreshDueFollowUps,startFollowUpScheduler};
