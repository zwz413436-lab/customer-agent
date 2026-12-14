const {streetSuffix}=require('./customer-address-layout');
const supportedSuffix=new RegExp(`^(?:${streetSuffix})$`,'i');
const suffixGroups=[
 'STREET ST','ROAD RD','AVENUE AVE','DRIVE DR','BOULEVARD BLVD','LANE LN',
 'COURT CT','PLACE PL','CIRCLE CIR','TERRACE TER','PARKWAY PKWY','TRAIL TRL',
 'HIGHWAY HWY','ALLEY ALY','CROSSING XING','COVE CV','SPRING SPG','VISTA VIS'
];
const suffixNames=new Map(suffixGroups.flatMap(group=>{const words=group.split(' ');return words.map(word=>[word,words[0]]);}));
const directions=new Map([
 ['NORTH','N'],['SOUTH','S'],['EAST','E'],['WEST','W'],
 ['NORTHEAST','NE'],['NORTHWEST','NW'],['SOUTHEAST','SE'],['SOUTHWEST','SW'],
 ...'N S E W NE NW SE SW'.split(' ').map(word=>[word,word])
]);
const text=value=>String(value??'').normalize('NFC').toUpperCase().trim().replace(/\s+/gu,' ');
const words=value=>text(value).replace(/\./g,'').replace(/[,;:]/g,' ').replace(/\s+/g,' ').trim();

function canonicalStreet(value){
 const box=/^PO\s*BOX\s*(\d+[A-Z]?)$/.exec(words(value));
 if(box)return `PO BOX ${box[1]}`;
 const tokens=words(value).split(' ').filter(Boolean);
 const houseNumber=/^\d{1,6}[A-Z]?$/.test(tokens[0]||'');
 let suffixIndex=tokens.length-1;
 if(houseNumber&&tokens.length>=4&&directions.has(tokens[suffixIndex])&&supportedSuffix.test(tokens[suffixIndex-1])){
  tokens[suffixIndex]=directions.get(tokens[suffixIndex]);
  suffixIndex--;
 }
 // A direction prefix needs a distinct street-name token before the suffix.
 // Otherwise North in "123 North Road" is the entire street name.
 if(houseNumber&&suffixIndex>=3&&supportedSuffix.test(tokens[suffixIndex])&&directions.has(tokens[1]))tokens[1]=directions.get(tokens[1]);
 // Only the final road suffix is interchangeable. Interior street-name words
 // and the boundaries between house-number tokens remain significant.
 if(suffixIndex>0&&supportedSuffix.test(tokens[suffixIndex]))tokens[suffixIndex]=suffixNames.get(tokens[suffixIndex])||tokens[suffixIndex];
 return tokens.join(' ');
}

function canonicalUnit(value){
 return words(value)
  .replace(/^(?:APARTMENT|APT|UNIT)(?=\s|#|\d|$)\s*#?\s*/,'UNIT ')
  .replace(/^#\s*/,'UNIT ')
  .replace(/^(?:SUITE|STE)(?=\s|$)\s*/,'SUITE ')
  .trim();
}

/** A comparison key only; leaves source fields and candidate identifiers intact. */
function canonicalAddressKey(address){
 const value=address||{};
 const country=text(value.country_code),postcode=text(value.postcode);
 const postal=country==='US'&&/^\d{5}(?:-\d{4})?$/.test(postcode)?postcode.slice(0,5):country==='CA'?postcode.replace(/\s/g,''):postcode;
 return JSON.stringify([
  canonicalStreet(value.address1),canonicalUnit(value.address2),
  text(value.city).replace(/[\p{P}\p{S}]/gu,' ').replace(/\s+/g,' ').trim(),text(value.region),postal,country
 ]);
}

module.exports={canonicalAddressKey};
