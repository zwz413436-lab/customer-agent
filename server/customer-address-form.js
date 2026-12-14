const {streetSuffix}=require('./customer-address-layout');

// Customers sometimes fill the three quoted questions inline, then append
// their own unquoted mobile signature. Recover only that leading structure;
// arbitrary quoted addresses and all following mail history remain quoted.
function recoverLeadingFilledForm(body){
  const filled=/^[ \t\n]*>[ \t]*-[ \t]*Recipient[ \t]+name[ \t]*[-:：][ \t]*([^\n]+)\n[ \t]*>[ \t]*(?:-[ \t]*)?Shipping[ \t]+address[ \t]*\(street,[ \t]*city,[ \t]*state,[ \t]*ZIP[ \t]+code\)[ \t]*[:：-]?[ \t]*(\d[^\n]+)\n[ \t]*>[ \t]*(?:-[ \t]*)?Phone[ \t]+number[ \t]*\(for[ \t]+carrier[ \t]+delivery[ \t]+notifications\)[ \t]*[-:：][ \t]*([+\d(][^\n]+)\n[ \t]*Sent from my iPhone[ \t]*(?=\n|$)/i.exec(body);
  if(!filled||filled[3].replace(/\D/g,'').length<10||filled[3].replace(/\D/g,'').length>15)return body;
  return filled[0].replace(/^[ \t]*>[ \t]?/gm,'')+body.slice(filled[0].length);
}

const partialLine=new RegExp(String.raw`^[ \t]*(?:-[ \t]*)?Shipping[ \t]+address[ \t]*(?:\(street,[ \t]*city,[ \t]*state,[ \t]*ZIP[ \t]+code\))?[ \t]*[:：-]?[ \t]*(\d{1,6}[A-Z]?[ \t]+[\p{L}\p{N} .'-]{1,100}?[ \t]+${streetSuffix}\.?)[ \t,]*(\d{5}(?:-\d{4})?)[ \t]*$`,'gimu');
function partialShippingAddresses(body){
  return [...body.matchAll(partialLine)].map(match=>({address1:match[1].trim(),address2:'',city:'',region:'',
    postcode:match[2],country_code:'',incomplete:true}));
}

module.exports={recoverLeadingFilledForm,partialShippingAddresses};
