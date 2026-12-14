const crypto=require('crypto');
const has=(db,name)=>!!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(name);
function initializeCases(db){db.exec(`CREATE TABLE IF NOT EXISTS sandbox_case (
 conversation_id TEXT PRIMARY KEY REFERENCES conversations(conversation_id),title TEXT NOT NULL,created_at TEXT NOT NULL)`);}
function createCase(db,input={}){
 if(!input||typeof input!=='object'||Array.isArray(input))throw Error('invalid_case_title');
 const title=typeof input.title==='string'?input.title.trim():'';
 const body=typeof input.body==='string'?input.body.trim():'';
 if(!title||title.length>100)throw Error('invalid_case_title');
 if(!body||body.length>12000)throw Error('invalid_message');
 if(input.with_order_context!==undefined&&typeof input.with_order_context!=='boolean')throw Error('invalid_order_context');
 const withOrder=input.with_order_context===true;
 let sku=typeof input.sku==='string'?input.sku.trim().toUpperCase():'';
 let order=typeof input.order_id==='string'?input.order_id.trim():'';
 if(!withOrder&&(sku||order))throw Error('invalid_order_context');
 let product=null;
 if(withOrder){
  if(!sku||sku.length>120)throw Error('invalid_case_sku');
  product=has(db,'product')?db.prepare('SELECT sku,name_en,name_zh FROM product WHERE sku=? AND active=1').get(sku):null;
  if(!product)throw Error('sku_not_found');
  if(order&&!/^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$/.test(order))throw Error('invalid_case_order');
  order=order?(order.startsWith('TEST-')?order:'TEST-'+order):'TEST-'+crypto.randomUUID();
 }
 const id='sandbox-custom-'+crypto.randomUUID(),stamp=new Date().toISOString();
 return db.transaction(()=>{
  db.prepare('INSERT INTO conversations(conversation_id,email,customer_name,order_ids) VALUES(?,?,?,?)').run(id,'synthetic@example.invalid','Synthetic customer',order);
  db.prepare('INSERT INTO sandbox_case(conversation_id,title,created_at) VALUES(?,?,?)').run(id,title,stamp);
  db.prepare(`INSERT INTO emails(message_id,conversation_id,direction,from_email,to_email,subject,body_text,email_time,order_ids)
   VALUES(?,?,'收','synthetic@example.invalid','support@example.invalid',?,?,?,?)`).run('sandbox-in-'+crypto.randomUUID(),id,title,body,stamp,order);
  if(withOrder){
   db.prepare(`INSERT INTO order_item(conversation_id,order_id,source,shop_id,source_item_id,identity_kind,sku,product_name,quantity)
    VALUES(?,?,'synthetic','TEST','0','test',?,?,1)`).run(id,order,product.sku,product.name_en||product.name_zh||product.sku);
   if(has(db,'order_item_sync'))db.prepare("INSERT INTO order_item_sync(conversation_id,order_id,status,item_count) VALUES(?,?,'ok',1)").run(id,order);
  }
  return {conversation_id:id,title,skus:product?.sku||null,order_context_simulated:withOrder};
 })();
}
function listProducts(db){return has(db,'product')?db.prepare('SELECT sku,name_en,name_zh FROM product WHERE active=1 ORDER BY sku').all():[];}
module.exports={initializeCases,createCase,listProducts};
