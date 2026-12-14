const clean=value=>typeof value==='string'?value.trim():'';
const success=code=>[0,'0',200,'200'].includes(code);

function needsMcfNames(result){
 return (result.data||[]).some(order=>order._source!=='mcf'&&(order.item_list||[]).some(item=>{
  const name=item.local_product_name||item.local_name||(order._source==='multi_platform'?null:item.product_name);
  return !clean(name)&&!clean(item.sku);
 }));
}

function createMcfNameFallback({querySellerList,queryMcfOrder,now=Date.now,ttlMs=15*60*1000,intervalMs=1200,timeoutMs=12000}){
 const cache=new Map();let nextQueryAt=0,queue=Promise.resolve();
 async function turn(deadline){
  let release;const previous=queue;queue=new Promise(resolve=>{release=resolve;});
  await previous;
  try{
   const delay=Math.max(0,nextQueryAt-now());
   if(now()+delay>=deadline)throw Error('mcf_name_deadline');
   if(delay)await new Promise(resolve=>setTimeout(resolve,delay));
   nextQueryAt=now()+intervalMs;
  }finally{release();}
 }
 async function lookup(orderId){
  const checked_at=now(),deadline=checked_at+timeoutMs,controller=new AbortController();
  const unavailable=()=>({order_id:orderId,status:'unavailable',checked_at,candidates:[]});
  let timer;
  async function scan(){
   const sellers=await querySellerList();
   const ids=[...new Set(sellers.map(s=>Number(s.sid)))];
   if(!ids.length||ids.some(id=>!Number.isSafeInteger(id)||id<=0))throw Error('mcf_name_shops_unverified');
   const candidates=[];
   for(const sid of ids){
    let response;
    for(let attempt=0;attempt<2;attempt++){
     await turn(deadline);
     controller.signal.throwIfAborted();
     response=await queryMcfOrder(orderId,sid,{signal:controller.signal});
     if(!['3001008','3001009'].includes(String(response?.code)))break;
     nextQueryAt=Math.max(nextQueryAt,now()+2000);
    }
    if(!success(response?.code)||!Array.isArray(response.data))throw Error('mcf_name_lookup_failed');
    for(const order of response.data){
     if(order.seller_fulfillment_order_id!==orderId||Number(order.sid)!==sid||
       !Array.isArray(order.listing_detail_info)||!order.listing_detail_info.length)throw Error('mcf_name_identity_unverified');
     for(const item of order.listing_detail_info){
      const name=clean(item.local_name);if(!name)continue;
      candidates.push({shop_id:String(sid),msku:clean(item.msku)||null,sku:clean(item.local_sku)||null,name});
     }
    }
   }
   return {order_id:orderId,status:candidates.length?'ok':'empty',checked_at,candidates};
  }
  try{
   return await Promise.race([scan(),new Promise(resolve=>{
    timer=setTimeout(()=>{controller.abort();resolve(unavailable());},timeoutMs);
   })]);
  }catch{
   return unavailable();
  }finally{clearTimeout(timer);controller.abort();}
 }
 return async function enrich(result,orderId){
  if(!needsMcfNames(result))return result;
  let entry=cache.get(orderId);
  if(!entry||entry.expires_at<=now()){
   entry={expires_at:now()+ttlMs,promise:null};cache.set(orderId,entry);
   entry.promise=lookup(orderId).then(data=>{entry.expires_at=now()+(data.status==='unavailable'?30000:ttlMs);return data;});
   if(cache.size>200)cache.delete(cache.keys().next().value);
  }
  return {...result,mcf_name_fallback:await entry.promise};
 };
}

module.exports={createMcfNameFallback,needsMcfNames};
