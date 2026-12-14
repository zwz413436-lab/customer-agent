// Current observations requiring an ordinary person; mirrors Python service_flow.
function manualReviewQuote(body){
 const lines=[];
 for(const line of String(body||'').split(/\r?\n/)){
  if(/^\s*(?:On .+ wrote:|From:|发件人[：:]|[- ]*Original Message[- ]*|[- ]*Forwarded message[- ]*)/i.test(line))break;
  if(/^\s*>/.test(line)||/^\s*[-_]{3,}\s*$/.test(line))continue;
  lines.push(line);
 }
 for(const clause of lines.join('\n').split(/(?<=[.!?。！？;；])|\n/)){
  if(/[?？]/.test(clause)||/\bif\b|如果|假如|万一/i.test(clause))continue;
  const symptoms=/\b(?:smok(?:e|ing)|burning smell|electric shock|electrical arc(?:ing|s)?|sparks?|sparking|shorted out|tripp(?:ing|ed)\b.{0,20}\b(?:GFCI|breaker))\b|冒烟|烧焦味|漏电|电击|电火花/gi;
  for(const match of clause.matchAll(symptoms)){
   let prefix=clause.slice(0,match.index).toLowerCase().trimEnd();
   prefix=prefix.replace(/\b(?:smok(?:e|ing)|burning smell|electric shock|electrical arc(?:ing|s)?|sparks?|sparking|shorted out|or|and|any|signs?|of)\b/gi,'')
    .replace(/\s+/g,' ').replace(/[ ,，]+$/,'');
   if(/\b(?:no|not|without|never|haven.t|hasn.t|didn.t)(?:\s+(?:any|a|signs?|of)){0,3}\s*$|(?:没有|未|没|并无|无)(?:出现|发生|任何)?$/i.test(prefix))continue;
   return clause.trim();
  }
 }
 return '';
}
module.exports={manualReviewQuote};
