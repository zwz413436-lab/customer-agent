// Use the same legacy translation provider as /api/translate, with full-body chunks
// so a long mail does not require one network request per line.
async function translateFirstMailText(text,request=fetch){
 const points=Array.from(text),parts=[],deadline=AbortSignal.timeout(120000);
 for(let offset=0;offset<points.length;offset+=2000){
  const chunk=points.slice(offset,offset+2000).join('');
  if(!chunk.trim()){parts.push(chunk);continue;}
  const url='https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=zh-CN&dt=t&q='+encodeURIComponent(chunk);
  const response=await request(url,{signal:AbortSignal.any([deadline,AbortSignal.timeout(20000)])});
  if(!response.ok)throw Error('first_mail_translation_failed');
  const [segments]=await response.json();
  const translated=segments?.map(segment=>segment[0]).join('').trim();
  if(!translated)throw Error('first_mail_translation_empty');
  parts.push(translated);
 }
 return parts.join('\n');
}
module.exports={translateFirstMailText};
