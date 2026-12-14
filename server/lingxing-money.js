function currencyCode(value){
  const code=typeof value==='string'?value.trim().toUpperCase():'';
  return /^[A-Z]{3}$/.test(code)?code:'';
}

// Preserve reported decimal values. Do not calculate a unit price, distribute
// an order total, or turn hidden/missing values into a zero payment.
function readPlatformMoney(value,fallbackCurrency){
  const expected=currencyCode(fallbackCurrency);
  let raw=value,currency=expected;
  if(value&&typeof value==='object'){
    if(Array.isArray(value)||value.permit===false)return null;
    raw=value.value;
    const explicit=currencyCode(value.currency);
    if(value.currency!=null&&String(value.currency).trim()&&!explicit)return null;
    if(explicit&&expected&&explicit!==expected)return null;
    currency=explicit||expected;
  }
  if(typeof raw!=='string'&&typeof raw!=='number')return null;
  const amount=String(raw).trim();
  if(!/^\d+(?:\.\d+)?$/.test(amount))return null;
  return {amount,currency:currency||null};
}

module.exports={readPlatformMoney,currencyCode};
