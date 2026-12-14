const {refreshMcfLogisticsTable}=require('./daily-logistics');
const {observeRefundSuccess,followUpStatus}=require('./follow-up');
const {isOfflineShipment}=require('./order-status-sync');

function createStatusRefresh({pool,lookupMcfLogistics,lookupRefundStatus,queryOrder,now=()=>new Date()}) {
  let state={status:'idle'};
  async function run() {
    let guard,locked=false;
    try {
      guard=await pool.connect();
      locked=(await guard.query("SELECT pg_try_advisory_lock(hashtextextended($1,0)) AS locked",
        ['after_service_daily_mcf_logistics_refresh'])).rows[0].locked;
      if(!locked){state={...state,status:'busy',phase:'其他物流任务正在执行'};return;}
      state.phase='物流';
      const logistics=await refreshMcfLogisticsTable({pool,
        lookupMcfLogistics:id=>lookupMcfLogistics({mcf_tracking:id}),
        onProgress:progress=>{state={...state,logistics:progress};}});
      state={...state,logistics,phase:'退款'};
      const refunds={scanned:0,updated:0,failed:0,skipped:0};
      const {rows}=await pool.query("SELECT record_id,version,order_number,mcf_tracking,resolution_channel,extra,follow_up_plan FROM after_sales.records WHERE deleted_at IS NULL AND nullif(btrim(order_number),'') IS NOT NULL ORDER BY record_id");
      const cache=new Map();
      for(const row of rows) {
        if(!row.mcf_tracking?.trim() && queryOrder && !isOfflineShipment(row.resolution_channel)) {
          try {
            const key='original:'+row.order_number;
            if(!cache.has(key))cache.set(key,Promise.resolve().then(()=>queryOrder(row.order_number)));
            const order=await cache.get(key);
            const exact=[0,'0',200,'200'].includes(order?.code) && Array.isArray(order.data)
              ? order.data.filter(item=>item.amazon_order_id===row.order_number) : [];
            if(exact.length===1 && exact[0].order_status==='Shipped') {
              const result=await pool.query("UPDATE after_sales.records SET extra=coalesce(extra,'{}'::jsonb)||$3::jsonb,version=version+1,updated_at=now() WHERE record_id=$1 AND version=$2 AND deleted_at IS NULL RETURNING version",
                [row.record_id,row.version,JSON.stringify({order_status:['已签收','已退款'].includes(row.extra?.order_status)?row.extra.order_status:'已发货'})]);
              if(result.rowCount)row.version=result.rows[0].version;
            }
          }catch{logistics.failed++;}
        }
        try {
          const key=JSON.stringify([row.order_number,row.extra?.service_sync?.conversation_id,row.extra?.service_sync?.request_key]);
          if(!cache.has(key))cache.set(key,Promise.resolve().then(()=>lookupRefundStatus(row)));
          const result=await cache.get(key);
          if(!result?.status){refunds.skipped++;continue;}
          refunds.scanned++;
          const patch={refund_status:result.status,refund_checked_at:new Date().toISOString(),refund_result_scope:result.scope||null,
            refund_result_reference:result.reference||null,refund_verified_amount:result.amount||null,
            refund_verified_currency:result.currency||null,refund_verified_at:result.refunded_at||null,
            refund_verified_at_iso:result.refunded_at_iso||null};
          if(row.extra?.refund_result_reference && !result.reference) {
            for(const key of ['refund_status','refund_result_reference','refund_verified_amount','refund_verified_currency','refund_verified_at','refund_verified_at_iso'])delete patch[key];
          }
          const instant=now();
          const observed=observeRefundSuccess({...observeRefundSuccess(row.extra||{},instant),...patch},instant);
          if(observed.refund_succeeded_on)patch.refund_succeeded_on=observed.refund_succeeded_on;
          const response=await pool.query(
            "UPDATE after_sales.records SET extra=coalesce(extra,'{}'::jsonb)||$3::jsonb,follow_up_plan=$4,version=version+1,updated_at=now() WHERE record_id=$1 AND version=$2 AND deleted_at IS NULL RETURNING version",
            [row.record_id,row.version,JSON.stringify(patch),followUpStatus(observed,row.follow_up_plan,instant)]);
          if(response.rowCount)refunds.updated++;else refunds.skipped++;
        }catch{refunds.failed++;}
        state={...state,refunds:{...refunds}};
      }
      state={...state,status:logistics.failed||refunds.failed?'completed_with_errors':'completed',
        phase:'完成',refunds,finished_at:new Date().toISOString()};
    }catch{state={...state,status:'failed',phase:'刷新失败',finished_at:new Date().toISOString()};}
    finally{
      if(locked)await guard.query('SELECT pg_advisory_unlock(hashtextextended($1,0))',['after_service_daily_mcf_logistics_refresh']).catch(()=>{});
      guard?.release();
    }
  }
  return {
    status:()=>structuredClone(state),
    start:()=>{
      if(state.status==='running')return structuredClone(state);
      state={status:'running',phase:'准备',started_at:new Date().toISOString()};
      void run();
      return structuredClone(state);
    },
  };
}
module.exports={createStatusRefresh};
