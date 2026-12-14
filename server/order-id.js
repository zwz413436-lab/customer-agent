function normalizeOrderText(value) {
 return String(value || '').normalize('NFKC').replace(/[\u2010-\u2015\u2212]/g,'-');
}
function extractOrderIds(value) {
 const text=normalizeOrderText(value);
 const pattern=/(?<![A-Za-z0-9])(?:\d{3}[\s.\-]+\d{7}[\s.\-]+\d{7}|SV\d{4,})(?![A-Za-z0-9])|(?<![A-Za-z0-9_]|\d-)[0-9]{15}(?![A-Za-z0-9_]|-\d)/gi;
 return [...new Set([...text.matchAll(pattern)].map(m=>m[0].toUpperCase().replace(/[\s.\-]+/g,'-')))];
}
module.exports={extractOrderIds,normalizeOrderText};
