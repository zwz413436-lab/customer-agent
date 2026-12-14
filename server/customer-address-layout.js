// Only a complete US address makes it safe to separate a phone from a house
// number with no delimiter. Never guess a split in a generic run of digits.
const usRegions = new Set('AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR'.split(' '));
const suffix = String.raw`(?:STREET|AVENUE|BOULEVARD|PARKWAY|HIGHWAY|TERRACE|CIRCLE|DRIVE|TRAIL|PLACE|COURT|ROAD|LANE|TURNPIKE|CROSSING|POINTE|POINT|RIDGE|ALLEY|VISTA|SPRING|LOOP|PIKE|WALK|COVE|PATH|PASS|BLVD|PKWY|HWY|AVE|TRL|TER|CIR|WAY|RUN|ALY|XING|VIS|SPG|ST|RD|DR|LN|CT|PL|CV)`;
const direction = String.raw`(?:NORTHEAST|NORTHWEST|SOUTHEAST|SOUTHWEST|NORTH|SOUTH|EAST|WEST|NE|NW|SE|SW|N|S|E|W)(?![\p{L}])`;
const complete = new RegExp(String.raw`^[ \t]*([\p{L}][\p{L}\p{M}'’.-]*(?:[ \t]+[\p{L}][\p{L}\p{M}'’.-]*){1,5})[ \t]*(\(\d{3}\)[ \t]*\d{3}-\d{4})[ \t]*(\d{1,6}[A-Z]?[ \t]+[^\n,]{1,80}?[ \t]+${suffix}\.?(?:[ \t]+${direction})?)[ \t]*,?[ \t]*([\p{L}][\p{L} .'-]{0,59}?)[, \t]+([A-Z]{2})[ \t]*(\d{5}(?:-\d{4})?)[ \t]*$`, 'iu');
const cityContainsStreetSuffix = new RegExp(String.raw`(?:^|[ \t])${suffix}\.?(?=[ \t]|$)`,'i');
const fullDirectionEnd= /[ \t](?:NORTH|SOUTH|EAST|WEST|NORTHEAST|NORTHWEST|SOUTHEAST|SOUTHWEST)$/i;
const trailingPhone = new RegExp(String.raw`^[ \t]*([\p{L}][\p{L}\p{M}'’.-]*(?:[ \t]+[\p{L}][\p{L}\p{M}'’.-]*){1,5})[ \t]+(\d{1,6}[A-Z]?[ \t]+[^\n,]{1,80}?[ \t]+${suffix}\.?(?:[ \t]+${direction})?)[ \t]*,?[ \t]+([\p{L}][\p{L} .'-]{0,59}?)[, \t]+([A-Z]{2})[ \t]+(\d{5}(?:-\d{4})?)[ \t]+(\+?1?[ \t.-]*(?:\(\d{3}\)|\d{3})[ \t.-]*\d{3}[ \t.-]*\d{4})(?:[ \t]+Sent from my iPhone)?[ \t]*$`,'iu');

const phoneThenAddress = new RegExp(String.raw`^(.*?)(?<!\S)(\+?1?[ \t.-]*(?:\(\d{3}\)|\d{3})[ \t.-]+\d{3}[ \t.-]+\d{4})[ \t]+([\p{L}][\p{L}\p{M}'’.-]*(?:[ \t]+[\p{L}][\p{L}\p{M}'’.-]*){1,5})[ \t]+(\d{1,6}[A-Z]?[ \t]+[^\n,]{1,80}?[ \t]+${suffix}\.?(?:[ \t]+${direction})?)[ \t]*,?[ \t]+([\p{L}][\p{L} .'-]{0,59}?)[, \t]+([A-Z]{2})[ \t]+(\d{5}(?:-\d{4})?)[ \t]*$`,'iu');

function compactAddressLine(line) {
  let match = complete.exec(line);
  if(!match){
    const trailing=trailingPhone.exec(line);
    if(trailing){const [,receiver,address1,city,region,postcode,phone]=trailing;match=[trailing[0],receiver,phone,address1,city,region,postcode];}
  }
  if(!match){
    const leading=phoneThenAddress.exec(line);
    if(leading&&!/\b(?:order|tracking|fax)(?:[ \t]+(?:number|id))?[ \t:#-]*$/i.test(leading[1])){
      const [,prefix,phone,receiver,address1,city,region,postcode]=leading;
      match=[leading[0],receiver,phone.trim(),address1,city,region,postcode];
    }
  }
  if (!match || !usRegions.has(match[5].toUpperCase())) return null;
  const [, receiver, phone, address1, city, region, postcode] = match;
  const boundary=line.slice(line.indexOf(address1)+address1.length,line.lastIndexOf(city));
  if(!boundary.includes(',')&&cityContainsStreetSuffix.test(city))return null;
  if(/^[ \t]*$/.test(boundary)&&fullDirectionEnd.test(address1))return null;
  return { receiver, phone, address1, city: city.trim(), region: region.toUpperCase(), postcode };
}

function normalizeCompactAddressLines(body) {
  return body.split(/\r?\n/).map(line => {
    const value = compactAddressLine(line);
    // Only reconstruct geography here. customerContact evaluates the original
    // line and its context before accepting any receiver or phone evidence.
    return value ? `${value.address1}\n${value.city}, ${value.region} ${value.postcode}` : line;
  }).join('\n');
}

module.exports = { compactAddressLine, normalizeCompactAddressLines, streetSuffix: suffix, streetDirection: direction };

