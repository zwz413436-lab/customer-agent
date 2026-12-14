const {mergeLogisticsExtra,followUpStatus}=require('./mcf-logistics');

/**
 * Refresh every active record with an MCF identifier, including delivered orders.
 * External lookups run serially without a database transaction or held row lock.
 * Counters describe rows, except unique_mcf and version_conflicts (CAS attempts).
 * Failed lookups also count as unavailable; successful CAS retries still count
 * their conflicts. Progress intentionally contains only a case index and counts.
 */
async function refreshMcfLogisticsTable({pool,lookupMcfLogistics,onProgress=()=>{},now=()=>new Date()}) {
  const report={scanned:0,unique_mcf:0,updated:0,available:0,unavailable:0,version_conflicts:0,skipped:0,failed:0};
  const {rows}=await pool.query("SELECT record_id, mcf_tracking FROM after_sales.records WHERE deleted_at IS NULL AND nullif(btrim(mcf_tracking),'') IS NOT NULL ORDER BY record_id");
  const cache=new Map();
  for(const original of rows) {
    const mcf=original.mcf_tracking?.trim();
    if(!mcf)continue;
    report.scanned++;
    if(!cache.has(mcf)) {
      let snapshot,failed=false;
      try {snapshot=await lookupMcfLogistics(mcf);} catch {failed=true;}
      if(snapshot?.lookup_failed===true)failed=true;
      // A response for a different order must never contribute package details.
      if(snapshot?.order_id!==mcf)snapshot=null;
      if(!snapshot)snapshot={order_id:mcf,query_status:'unavailable',checked_at:new Date().toISOString(),packages:[]};
      cache.set(mcf,{snapshot,failed});
      report.unique_mcf++;
    }
    const {snapshot,failed}=cache.get(mcf);
    report[snapshot.query_status==='available'?'available':'unavailable']++;
    if(failed)report.failed++;
    try {
      for(let attempt=0;attempt<2;attempt++) {
        // Re-read after the external lookup and after every CAS conflict so
        // background snapshots and human edits are merged from their latest state.
        const {rows:[current]}=await pool.query('SELECT record_id, version, mcf_tracking, extra, follow_up_plan, deleted_at FROM after_sales.records WHERE record_id = $1',[original.record_id]);
        if(!current||current.deleted_at||current.mcf_tracking?.trim()!==mcf) {
          report.skipped++;
          break;
        }
        const extra=mergeLogisticsExtra(current.extra||{},snapshot);
        extra.mcf_logistics_order_id=mcf;
        const result=await pool.query('UPDATE after_sales.records SET extra = $2, follow_up_plan = $5, version = version + 1, updated_at = now()'+
          ' WHERE record_id = $1 AND version = $3 AND mcf_tracking = $4 AND deleted_at IS NULL RETURNING version',
          [current.record_id,extra,current.version,current.mcf_tracking,followUpStatus(extra,current.follow_up_plan,now())]);
        if(result.rows.length) {
          report.updated++;
          break;
        }
        report.version_conflicts++;
        if(attempt===1)report.skipped++;
      }
    } catch {
      if(!failed)report.failed++;
    }
    await onProgress({case_index:report.scanned,...report});
  }
  return report;
}
module.exports={refreshMcfLogisticsTable};
