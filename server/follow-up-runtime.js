const {createFollowUpService,installFollowUpSchema}=require('./follow-up-automation');
const {getEmailTestConfig}=require('./email-test-config');
function startFollowUpAutomation({db,sendEmail,setAfterSales,broadcast,env=process.env}) {
 installFollowUpSchema(db);
 let actualPool;
 const pool={query(...args){
  if(!actualPool){
   const {Pool}=require('../table-manager/node_modules/pg');
   actualPool=new Pool({...require('../table-manager/postgres').readPostgresConfig(),max:2,connectionTimeoutMillis:5000,statement_timeout:15000});
   actualPool.on('error',()=>{});
  }
  return actualPool.query(...args);
 }};
 const enabled=()=>!['false','0','off','no'].includes(String(env.FOLLOW_UP_AUTOMATION_ENABLED??'true').trim().toLowerCase());
 const automaticEnabled=()=>enabled()&&!getEmailTestConfig().requested;
 const service=createFollowUpService({db,pool,sendEmail,setAfterSales,broadcast,autoSend:automaticEnabled});
 let state={status:'starting'},closed=false;
 async function run(){
  if(closed)return;
  if(!enabled()){state={status:'paused'};return;}
  state={status:'running',started_at:new Date().toISOString()};
  try{await service.tick();state={...state,status:'idle',finished_at:new Date().toISOString()};}
  catch(error){state={...state,status:'failed',finished_at:new Date().toISOString(),error:error.code||error.name};}
 }
 const startup=setImmediate(run),timer=setInterval(run,60000);timer.unref();
 return {...service,status:()=>({...state,automatic_sending_enabled:automaticEnabled(),counts:db.prepare('SELECT state,count(*) AS count FROM follow_up_jobs GROUP BY state').all()}),
  async close(){closed=true;clearImmediate(startup);clearInterval(timer);await actualPool?.end();}};
}
module.exports={startFollowUpAutomation};
