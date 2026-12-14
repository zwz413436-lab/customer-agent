const templateTitles={refund:'自动回访-退款',reship:'1回访'};
function installFollowUpTemplates(db) {
 // Preserve the original refund default; the replacement template is maintained
 // by the user in the template table and must not be recreated or overwritten.
 if(!db.prepare('SELECT 1 FROM templates WHERE title=?').get(templateTitles.refund)) {
  db.prepare('INSERT INTO templates(title,subject,body,mailbox_email) VALUES(?,?,?,NULL)').run(templateTitles.refund,'',
   'Dear Customer,\nDid you receive a refund?\nKindly let me know if you have any concern.\nThanks a lot!\nBest wishes,\nLinda');
 }
}
function renderFollowUp(db,context) {
 const templateTitle=templateTitles[context.kind];
 if(!templateTitle)throw Error('follow_up_template_missing');
 const rows=db.prepare('SELECT * FROM templates WHERE trim(title)=? AND (mailbox_email IS NULL OR mailbox_email=\'\' OR lower(mailbox_email)=lower(?)) ORDER BY CASE WHEN lower(mailbox_email)=lower(?) THEN 0 ELSE 1 END,id')
  .all(templateTitle,context.mailbox,context.mailbox);
 if(!rows.length)throw Error('follow_up_template_missing');
 const scoped=rows.filter(row=>(row.mailbox_email||'')===(rows[0].mailbox_email||''));
 if(scoped.length!==1)throw Error('follow_up_template_ambiguous');
 const template=rows[0];
 if(template.body.includes('{{product_name}}')&&!context.productName)throw Error('replacement_product_unavailable');
 const body=template.body.replaceAll('{{product_name}}',context.productName||'');
 if(!body.trim()||/\{\{[^}]+\}\}/.test(body))throw Error('follow_up_template_unresolved');
 return {templateId:template.id,body,subject:template.subject||'Re: '+context.subject.replace(/^(?:Re:\s*)+/i,'')};
}
module.exports={renderFollowUp,templateTitles,installFollowUpTemplates};
