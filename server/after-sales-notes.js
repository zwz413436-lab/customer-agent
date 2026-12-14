const {issueTypes}=require('../table-manager/issue-type');

function readCaseNotes(input) {
  const notes={};
  if (Object.hasOwn(input,'issue_type')) {
    const value=input.issue_type;
    if (typeof value!=='string') return {error:'invalid_issue_type'};
    const issueType=value.trim();
    if (issueType && !issueTypes.includes(issueType)) return {error:'invalid_issue_type'};
    if (issueType) notes.issue_type=issueType;
  }
  for (const field of ['issue_detail','resolution']) {
    if (!Object.hasOwn(input,field)) continue;
    const value=input[field];
    if (typeof value!=='string' || value.trim().length>2000) return {error:'invalid_'+field};
    notes[field]=value.trim();
  }
  return {notes};
}

module.exports={readCaseNotes};
