const { normalizeCompactAddressLines, streetSuffix, streetDirection } = require('./customer-address-layout');
const { canonicalAddressKey } = require('./address-equivalence');
const street = String.raw`(?:\d{1,6}[A-Z]?(?:[ \t]+|[ \t]*\n[ \t]*)[^\n,;]{1,80}?[ \t]+${streetSuffix}\.?(?:[ \t]+${streetDirection})?|P\.?[ \t]*O\.?[ \t]*BOX[ \t]+\d+)`;
const cityContainsStreetSuffix = new RegExp(String.raw`(?:^|[ \t])${streetSuffix}\.?(?=[ \t]|$)`,'i');
const singleSuffixCity = new RegExp(String.raw`^${streetSuffix}$`,'i');
const separator = String.raw`(?:[ \t]*[,;][ \t]*(?:\n[ \t]*)*|[ \t]*\n[ \t]*(?:\n[ \t]*)*|[ \t]+)`;
const unit = String.raw`(?:APT\.?|UNIT|SUITE|STE\.?|#)[ \t]*[\w-]+`;
const postalCode = String.raw`(?:\d{5}(?:-\d{4})?|[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z][ \t]?\d[ABCEGHJ-NPRSTV-Z]\d)`;
const regionNames=Object.fromEntries((
  'Alabama:AL;Alaska:AK;Arizona:AZ;Arkansas:AR;California:CA;Colorado:CO;Connecticut:CT;Delaware:DE;District of Columbia:DC;Florida:FL;Georgia:GA;Hawaii:HI;Idaho:ID;Illinois:IL;Indiana:IN;Iowa:IA;Kansas:KS;Kentucky:KY;Louisiana:LA;Maine:ME;Maryland:MD;Massachusetts:MA;Michigan:MI;Minnesota:MN;Mississippi:MS;Missouri:MO;Montana:MT;Nebraska:NE;Nevada:NV;New Hampshire:NH;New Jersey:NJ;New Mexico:NM;New York:NY;North Carolina:NC;North Dakota:ND;Ohio:OH;Oklahoma:OK;Oregon:OR;Pennsylvania:PA;Rhode Island:RI;South Carolina:SC;South Dakota:SD;Tennessee:TN;Texas:TX;Utah:UT;Vermont:VT;Virginia:VA;Washington:WA;West Virginia:WV;Wisconsin:WI;Wyoming:WY;Puerto Rico:PR;Alberta:AB;British Columbia:BC;Manitoba:MB;New Brunswick:NB;Newfoundland and Labrador:NL;Northwest Territories:NT;Nova Scotia:NS;Nunavut:NU;Ontario:ON;Prince Edward Island:PE;Quebec:QC;Québec:QC;Saskatchewan:SK;Yukon:YT'
).split(';').map(pair=>{const [name,code]=pair.split(':');return [name.toUpperCase(),code];}));
const regionPattern='(?:[A-Z]{2}|'+Object.keys(regionNames).sort((a,b)=>b.length-a.length).map(name=>name.replaceAll(' ',String.raw`[ \t]+`)).join('|')+')';
const addressStart = String.raw`(?:^|(?<=${postalCode}[ \t]*;)|^[ \t]*(?:[\p{L}][\p{L}'’.-]*[ \t]+){1,5}(?=\d{1,6}[A-Z]?[ \t])|\baddress[ \t]*(?:for[ \t]+(?:the[ \t]+)?(?:replacement|reshipment|delivery|shipment)[ \t]+)?(?:is\b[ \t]*[:：]?|[:：]))[ \t]*[\[【(]?[ \t]*`;
const address = new RegExp(String.raw`${addressStart}(${street})(?:[ \t]+(${unit}))?${separator}(?:(${unit})${separator})?([\p{L}][\p{L} .'-]{0,59}?)${separator}(${regionPattern})\.?(?:${separator})?(${postalCode})[ \t]*(?=$|[,.;\]】)]|(?:USA?|United States|Canada)\b)`, 'gimu');
const usRegions = new Set('AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR'.split(' '));
const caRegions = new Set('AB BC MB NB NL NS NT NU ON PE QC SK YT'.split(' '));

function currentMailBody(body) {
  return require('./customer-address-form').recoverLeadingFilledForm(normalizeAddressSurface(String(body || ''))).split(/(?:^|\n)[ \t]*(?:On .+ wrote[:：]|From[：:]|发件人[：:]|[- ]*(?:Original|Forwarded) Message\b)/i)[0]
    .split(/\n/).filter(line => !/^\s*(?:>|&gt;|&#0*62;|&#x0*3e;)/i.test(line)).join('\n');
}

// Surface-only changes retain line boundaries and never decode quoted markup.
// Contact acceptance still evaluates the original message and its context.
function normalizeAddressSurface(body) {
  return String(body).replace(/&nbsp;|&#0*160;|&#x0*a0;/gi,' ')
    .replace(/[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]/g,' ')
    .replace(/\r\n?/g,'\n').replace(/[，；]/g,c=>c==='，'?',':';');
}

function customerAddresses(emails,{learnedRules=[]}={}) {
  const candidates = new Map();
  for (const email of emails) {
    if (email.direction !== '收' || !email.message_id || typeof email.body_text !== 'string') continue;
    // Customer forms can use fullwidth punctuation even in an English address.
    const body = normalizeCompactAddressLines(currentMailBody(email.body_text)
      // Form fields provide an explicit geographic boundary. Keep these
      // changes private so contact/order-label guards see original context.
      .replace(/(^|[\n;])[ \t]*(?:-[ \t]*)?shipping[ \t]+address[ \t]*\(street,[ \t]*city,[ \t]*state,[ \t]*ZIP[ \t]+code\)[ \t]*[:：-]?[ \t]*/gi,'$1')
      .replace(/(^|[\n;])[ \t]*address[ \t]+(?:line[ \t]+)?2[ \t]*[:：][ \t]*(?=$|[\n;])/gi,'')
      .replace(/(^|[\n;])[ \t]*(?:street(?:[ \t]+address)?|address[ \t]+(?:line[ \t]+)?1)[ \t]*[:：][ \t]*/gi,'\n')
      .replace(/(^|[\n;])[ \t]*address[ \t]+(?:line[ \t]+)?2[ \t]*[:：][ \t]*/gi,'$1')
      .replace(/(^|[\n,;])[ \t]*(?:city|state(?:[ /]+province)?|province|zip(?:[ /-]+code)?|postal[ \t]+code)[ \t]*[:：][ \t]*/gi,'$1'));
    for (const match of body.matchAll(address)) {
      const [, address1, inlineUnit, separateUnit, city, regionCode, zip] = match;
      const boundary=match[0].slice(match[0].indexOf(address1)+address1.length,match[0].lastIndexOf(city));
      // Without a comma/newline, another standalone road suffix in the city
      // allows multiple plausible splits. Keep it unresolved rather than ship
      // to a street truncated at the first suffix.
      if(/^[ \t]+$/.test(boundary)&&cityContainsStreetSuffix.test(city)&&
        !(/\.$/.test(address1)&&singleSuffixCity.test(city)))continue;
      // A full direction can also be the city's first word (North Bend).
      // Only an explicit street/city boundary settles that ownership.
      if(/^[ \t]+$/.test(boundary)&&/[ \t](?:NORTH|SOUTH|EAST|WEST|NORTHEAST|NORTHWEST|SOUTHEAST|SOUTHWEST)$/i.test(address1))continue;
      const rawRegion = regionCode.toUpperCase().replace(/[ \t]+/g,' ');
      const region = regionNames[rawRegion] || rawRegion;
      const country = /^\d/.test(zip) ? 'US' : 'CA';
      if (!(country === 'US' ? usRegions : caRegions).has(region)) continue;
      const explicitCountry=/^[\s,;]*(?:country[ \t]*[:：][ \t]*)?(Canada|USA?|United States)\b/i.exec(body.slice(match.index+match[0].length));
      if(explicitCountry&&(explicitCountry[1].toUpperCase()==='CANADA'?'CA':'US')!==country)continue;
      const postcode = country === 'US' ? zip : zip.replace(/\s/g,'').toUpperCase().replace(/^(.{3})/, '$1 ');
      const fields = {address1:address1.replace(/[ \t]*\n[ \t]*/g,' '), address2:inlineUnit || separateUnit || '', city, region, postcode, country_code:country};
      const prefix=match[0].slice(0,match[0].indexOf(address1)).trim();
      if (/^(?:[A-Z][\p{L}'’.-]*)(?:[ \t]+[A-Z][\p{L}'’.-]*){1,4}$/u.test(prefix)&&
          !/\b(?:address|shipping|delivery|please|send|ship|return|warehouse)\b/i.test(prefix)) {
        fields.receiver=prefix;
        const next=body.slice(match.index+match[0].length).split(/\r?\n/).find(line=>line.trim());
        const phone=next?.trim();
        if(phone&&/^\+?[\d ()-]+$/.test(phone)&&phone.replace(/\D/g,'').length>=10&&phone.replace(/\D/g,'').length<=15)fields.phone=phone;
      }
      const key = canonicalAddressKey(fields);
      candidates.set(key,{source_message_id:email.message_id,...fields});
    }
    if(learnedRules.length) {
      for(const {fields,rule,after} of require('./customer-address-rule-template').templateMatches(body,learnedRules)) {
        const [geo]=customerAddresses([{direction:'收',message_id:'geography',
          body_text:`1 Validation St, ${fields.city}, ${fields.region} ${fields.postcode}`}]);
        if(!geo||geo.country_code!==rule.country)continue;
        const explicitCountry=/^[\s,;]*(Canada|USA?|United States)\b/i.exec(after);
        if(explicitCountry&&(explicitCountry[1].toUpperCase()==='CANADA'?'CA':'US')!==rule.country)continue;
        const value={address1:fields.address1.replace(/\s+/g,' ').trim(),address2:fields.address2||'',city:geo.city,
          region:geo.region,postcode:geo.postcode,country_code:geo.country_code,source_message_id:email.message_id,
          extraction_method:'learned_rule',rule_id:rule.id};
        const key=canonicalAddressKey(value);
        if(!candidates.has(key))candidates.set(key,value);
      }
    }
  }
  return [...candidates.values()];
}

module.exports = { customerAddresses, currentMailBody, normalizeAddressSurface };
