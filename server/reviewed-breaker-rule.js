const fs=require('fs'),path=require('path'),crypto=require('crypto');
const rulePath=path.join(__dirname,'../agent/knowledge/builtin-breaker-reviewed.json');
function loadRule(){
 const bytes=fs.readFileSync(rulePath),rule=JSON.parse(bytes);
 return {...rule,version:crypto.createHash('sha256').update(bytes).digest('hex'),measures:rule.steps.map(s=>s.source_quote).join('；')};
}
function boundRule(issue,binding,step){
 const rule=loadRule();
 if(!rule.enabled||issue.record_id!==rule.issue_record_id||!rule.sku_ids.includes(issue.sku)
  ||binding.reviewed_rule_id!==rule.id||binding.reviewed_rule_hash!==rule.version
  ||binding.source_template_id!==rule.source_template_id||!binding.source_template_hash||binding.scope!=='general')return null;
 const expected=rule.steps[step.ordinal-1];
 return expected&&expected.source_quote===binding.source_quote&&expected.text===step.instruction?rule:null;
}
function unsafeBody(body){return /\b(?:house|home|mains|distribution panel|consumer unit|RCD|GFCI|main breaker|smoke|smoking|burning smell|smells? (?:of|like) burning|electric shock|sparks?|water ingress|water inside|severe water|flooded|submerged)\b|配电箱|总闸|漏保|漏电保护|冒烟|烧焦|电击|严重进水|浸水/i.test(body||'');}
module.exports={loadRule,boundRule,unsafeBody};
