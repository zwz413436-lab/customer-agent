(function(root){
 function removeAutomaticText(notes,text){
  if(!text?.trim())return notes;
  const needle=text.replace(/\s+/g,''),positions=[],chars=[];
  for(let i=0;i<notes.length;i++)if(!/\s/.test(notes[i])){positions.push(i);chars.push(notes[i]);}
  const compact=chars.join('');let start=compact.indexOf(needle);
  while(start>=0){
   const begin=positions[start],end=positions[start+needle.length-1]+1;
   const before=notes.slice(0,begin),after=notes.slice(end);
   if((!before.trim()||/\n\s*\n\s*$/.test(before))&&(!after.trim()||/^\s*\n\s*\n/.test(after)))
    return [before.trim(),after.trim()].filter(Boolean).join('\n\n');
   start=compact.indexOf(needle,start+1);
  }
  return notes;
 }
 function summaryNotes(notes,summary,automaticTexts=[]){
  let manual=String(notes||'');
  for(const text of [...automaticTexts,summary])manual=removeAutomaticText(manual,text);
  return [summary.trim(),manual.trim()].filter(Boolean).join('\n\n');
 }
 const api={summaryNotes,removeAutomaticText};
 if(typeof module==='object'&&module.exports)module.exports=api;else root.FirstMailNotes=api;
})(typeof window==='undefined'?globalThis:window);
