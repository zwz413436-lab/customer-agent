function createRequestKeyRouter(){
  const router=require('express').Router();
  router.post('/',(req,res)=>{
    const {prefix,value}=req.body||{};
    if(!['review-','preview-','agent-','refund-'].includes(prefix)||typeof value!=='string'||value.length>65536)
      return res.status(400).json({error:'request_key_input_invalid'});
    res.set('Cache-Control','no-store').json({key:prefix+require('node:crypto').createHash('sha256').update(value).digest('hex')});
  });
  return router;
}
module.exports={createRequestKeyRouter};
