// Canonical local reshipment identity; original_order_id is intentionally unchanged.
const schema = `
  CREATE TABLE IF NOT EXISTS reshipments (
    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    request_key TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    original_order_id TEXT NOT NULL,
    reshipment_order_id TEXT NOT NULL UNIQUE,
    shop_id INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('submitting','unknown','rejected','created')),
    upstream_request_id TEXT,
    upstream_code TEXT,
    upstream_error_details TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY(conversation_id, request_key)
  );
`;

function reshipmentOrderColumn(db) {
 const names=db.pragma('table_info(reshipments)').map(row=>row.name);
 return names.includes('reshipment_order_id')?'reshipment_order_id':'order_id';
}
const reshipmentOrderId=row=>row?.reshipment_order_id ?? row?.order_id;
function installReshipmentSchema(db) {
 db.transaction(()=>{
  const columns=db.pragma('table_info(reshipments)').map(row=>row.name);
  if(columns.includes('order_id')&&columns.includes('reshipment_order_id'))throw Error('ambiguous_reshipment_id_schema');
  if(db.pragma('table_info(reshipments)').some(row=>row.name==='order_id') &&
     !db.pragma('table_info(reshipments)').some(row=>row.name==='reshipment_order_id'))
   db.exec('ALTER TABLE reshipments RENAME COLUMN order_id TO reshipment_order_id');
  if(db.pragma('table_info(reshipment_shipping_checks)').some(row=>row.name==='order_id'))
   db.exec('ALTER TABLE reshipment_shipping_checks RENAME COLUMN order_id TO reshipment_order_id');
  db.exec(schema);
 })();
}
module.exports={schema,installReshipmentSchema,reshipmentOrderColumn,reshipmentOrderId};
