const { currentMailBody } = require('./customer-addresses');
const { compactAddressLine } = require('./customer-address-layout');

const nameLabel = /^(?:-\s*)?(?:(?:shipping|delivery|recipient|receiver|full|customer)\s+name|name|recipient|receiver|ship\s+to|deliver\s+to)(?:\s*[:：-]\s*(.*)|\s*)$/i;
const phoneLabel = /\b(?:phone|telephone|tel|mobile|cell|contact)(?:\s*(?:phone|number|no\.?))?\s*(?:\(for carrier delivery notifications\)\s*)?(?:[:：=-]|\bis\b)?\s*/ig;
const phonePattern = /(?:\+\d{1,3}[ .-]*)?(?:\(\d{2,5}\)|\d)[\d ().-]*\d(?:[ \t]*(?:ext\.?|extension|x|#)[ \t]*\d{1,8})?/ig;
const corporate = /\b(?:customer\s+(?:service|support)|technical\s+support|support\s+team|service\s+team|(?:co|company)\s*\.?\s*(?:ltd|limited)|inc|incorporated|corp|corporation|llc|warehouse|(?:sales|support)\s+department)\b/i;
const nameNoise = /\b(?:thank|thanks|hello|dear|regards|sincerely|please|address|details|information|shipping|delivery|order|phone|mobile|cell|recipient|receiver|name|here|this|that|my|your|our|is|are|customer|service|support|team|company|ltd|inc|llc|sent|from|mailto|street|road|avenue)\b/i;
const thirdParty = /\b(?:seller|vendor|manufacturer|support|staff|warehouse|friend)\b/i;
const rejectedContact = /\b(?:old|previous|former|incorrect|wrong)\s+(?:(?:contact|mobile|cell|phone|telephone)\s+)*(?:phone|telephone|tel|mobile|cell|number|name)\b|\b(?:not|isn['’]t)\s+(?:(?:my|our|the)\s+)?(?:phone|telephone|mobile|cell|number|name)\b|\b(?:phone|telephone|mobile|cell|number|name)\s+(?:is\s+)?not\b|\b(?:do\s+not|don['’]t)\s+(?:call|use|contact)\b/i;
const excludedContactLine = value => thirdParty.test(value) || rejectedContact.test(value);
const clean = value => String(value || '').trim().replace(/^[,;:：\s]+|[,;:：\s]+$/g, '');

function person(value) {
  const name = clean(value).replace(/^(?:Mr|Mrs|Ms|Dr)\.?\s+/i, '').replace(/\.$/, '');
  if (!name || nameNoise.test(name) || corporate.test(name) || thirdParty.test(name) || name.length > 80) return null;
  return /^(?:[\p{L}][\p{L}\p{M}'’.-]*)(?:[ \t]+[\p{L}][\p{L}\p{M}'’.-]*){1,5}$/u.test(name) ? name : null;
}

function phoneKey(value) {
  const [base, extension = ''] = value.split(/\s*(?:extension|ext\.?|x|#)\s*/i);
  const digits = base.replace(/\D/g, '');
  if (digits.length < 10 || digits.length > 15 || /^(\d)\1+$/.test(digits)) return null;
  return `${digits.length === 11 && digits[0] === '1' ? digits.slice(1) : digits}|${extension}`;
}

/** Extract current inbound customer contact evidence; ambiguity remains explicit. */
function customerContact(email, { address, knownName } = {}) {
  const result = { receiver: null, phone: null, names: [], phones: [], conflicts: [], evidence: { name: null, phone: null } };
  if (email?.direction !== '收') return result;
  const rawLines = currentMailBody(email.body_text).split(/\r?\n/).map(line => line.trim());
  // Contact details below a support/company signature belong to the business.
  const signature = rawLines.findIndex(line => corporate.test(line));
  const lines = signature < 0 ? rawLines : rawLines.slice(0, signature);
  const previousIndex = index => {
    for(let n=index-1;n>=0;n--)if(lines[n])return n;
    return -1;
  };
  const blocked = index => {
    if(index<0)return false;
    const previous=previousIndex(index);
    return excludedContactLine(lines[index]) || (previous>=0&&excludedContactLine(lines[previous])&&!/\d/.test(lines[previous]));
  };
  const candidates = [];
  const phones = new Map();
  const addName = (value, source, rank) => {
    const name = person(value);
    if (name) candidates.push({ name, source, rank });
  };
  const addPhones = (value, source) => {
    for (const match of value.matchAll(phonePattern)) {
      const phone = match[0].trim().replace(/[ .-]+$/, '');
      const key = phoneKey(phone);
      if (key && !phones.has(key)) phones.set(key, { phone, source });
    }
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if(blocked(i))continue;
    // Parse on the original line, after its exclusion checks: expanding the
    // layout first could detach a phone from an old/third-party contact label.
    const compact = compactAddressLine(line);
    if (compact) {
      addName(compact.receiver, 'address_block', 3);
      addPhones(compact.phone, 'standalone');
      continue;
    }
    const next = lines.slice(i + 1).find(Boolean) || '';
    for(const field of line.split(/[;；]/)){
      const label = nameLabel.exec(field.trim());
      if (label) addName(label[1] || next, 'label', 3);
    }
    const intro = /\bmy\s+name\s+is\s+([^,;!\n]+)/i.exec(line);
    if (intro) addName(intro[1].split(/\.(?:\s|$)/)[0], 'self_introduction', 2);
    const street = clean(address?.address1);
    if (street && line.toLowerCase().includes(street.toLowerCase())) {
      const index = line.toLowerCase().indexOf(street.toLowerCase());
      if (index > 0 && !/^(?:(?:shipping|delivery|street)\s+)?address(?:\s*(?:line\s*)?1)?\s*[:：]\s*$|^street\s*[:：]\s*$/i.test(line.slice(0,index))) addName(line.slice(0, index), 'address_block', 3);
      else if(!blocked(previousIndex(i)))addName(lines[previousIndex(i)], 'address_block', 3);
    }
    // A fax-only line or its following bare value must never become a phone.
    if (/^fax\b/i.test(line) || (/^(?:fax|(?:order|tracking|postal|zip)(?:\s+(?:number|id|code))?)\s*[:：]?$/i.test(lines.slice(0, i).reverse().find(Boolean) || '') && /^[+\d(]/.test(line))) continue;
    const labels = [...line.matchAll(phoneLabel)];
    for (let n = 0; n < labels.length; n++) {
      const start = labels[n].index + labels[n][0].length;
      const end = labels[n + 1]?.index ?? line.length;
      const value = line.slice(start, end).split(/\bfax\b|\border\b|\bzip\b|\bpostal\b/i)[0];
      addPhones(value || next, 'label');
    }
    if (!labels.length && /^\+?[\d(][\d ().-]*(?:[ \t]*(?:ext\.?|extension|x|#)[ \t]*\d+)?$/i.test(line)) addPhones(line, 'standalone');
  }
  if (!candidates.length) {
    addName(email.customer_name, 'customer_name', 1);
    if (!candidates.length) addName(knownName, 'known_name', 1);
  }
  const rank = Math.max(0, ...candidates.map(candidate => candidate.rank));
  const names = new Map();
  for (const candidate of candidates.filter(candidate => candidate.rank === rank)) {
    const key = candidate.name.toLocaleLowerCase().replace(/\s+/g, ' ');
    if (!names.has(key)) names.set(key, candidate);
  }
  result.names = [...names.values()].map(value => value.name);
  result.phones = [...phones.values()].map(value => value.phone);
  if (names.size === 1) {
    const value = [...names.values()][0];
    result.receiver = value.name;
    result.evidence.name = value.source;
  } else if (names.size > 1) result.conflicts.push('name');
  if (phones.size === 1) {
    const value = [...phones.values()][0];
    result.phone = value.phone;
    result.evidence.phone = value.source;
  } else if (phones.size > 1) result.conflicts.push('phone');
  return result;
}

module.exports = { customerContact, phoneKey };
