const fs=require('node:fs');
const path=require('node:path');
const {parseEnv}=require('node:util');
const {createFeishuAfterSalesClient}=require('./feishu-after-sales-client');
const {startFeishuAfterSalesSync}=require('./feishu-after-sales-sync');

const keys=['FEISHU_AFTER_SALES_SYNC_ENABLED','FEISHU_AFTER_SALES_SYNC_INTERVAL_MS',
  'FEISHU_SMALL_PARCEL_APP_ID','FEISHU_SMALL_PARCEL_APP_SECRET'];

function readSyncConfig({env=process.env,file=path.resolve(__dirname,'../.env')}={}){
  let local={};
  try{local=parseEnv(fs.readFileSync(file,'utf8'));}catch(error){if(error.code!=='ENOENT')throw error;}
  const values=Object.fromEntries(keys.map(key=>[key,Object.hasOwn(env,key)?env[key]:local[key]]));
  const interval=Number(values.FEISHU_AFTER_SALES_SYNC_INTERVAL_MS||3000);
  if(!Number.isSafeInteger(interval)||interval<1000||interval>60000)throw Error('invalid_feishu_sync_interval');
  return {enabled:values.FEISHU_AFTER_SALES_SYNC_ENABLED==='true',intervalMs:interval,
    appId:values.FEISHU_SMALL_PARCEL_APP_ID,appSecret:values.FEISHU_SMALL_PARCEL_APP_SECRET};
}

function startConfiguredFeishuSync({db,config=readSyncConfig(),poolFactory,clientFactory=createFeishuAfterSalesClient}={}){
  const disabled={status:()=>({enabled:false}),flush:async()=>({enabled:false}),close:async()=>{}};
  if(!config.enabled)return disabled;
  if(!config.appId||!config.appSecret)return {...disabled,status:()=>({enabled:true,error:'feishu_credentials_missing'})};
  const pool=poolFactory?poolFactory():(()=>{
    const {Pool}=require('../table-manager/node_modules/pg');
    const {readPostgresConfig}=require('../table-manager/postgres');
    return new Pool({...readPostgresConfig(),max:1,connectionTimeoutMillis:5000,statement_timeout:15000});
  })();
  pool.on?.('error',()=>{});
  const client=clientFactory({appId:config.appId,appSecret:config.appSecret});
  const worker=startFeishuAfterSalesSync({db,pool,client,enabled:true,intervalMs:config.intervalMs});
  let closed=false;
  const close=async()=>{
    if(closed)return;
    closed=true;
    process.off('beforeExit',close);
    await worker.close();await pool.end?.();
  };
  process.once('beforeExit',close);
  return {...worker,close};
}

module.exports={readSyncConfig,startConfiguredFeishuSync};
