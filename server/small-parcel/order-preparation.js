const { ShipmentInputError } = require('./index');

const states = new Map([
  ['AL', 'Alabama'], ['AK', 'Alaska'], ['AZ', 'Arizona'], ['AR', 'Arkansas'],
  ['CA', 'California'], ['CO', 'Colorado'], ['CT', 'Connecticut'], ['DE', 'Delaware'],
  ['DC', 'District of Columbia'], ['FL', 'Florida'], ['GA', 'Georgia'], ['HI', 'Hawaii'],
  ['ID', 'Idaho'], ['IL', 'Illinois'], ['IN', 'Indiana'], ['IA', 'Iowa'],
  ['KS', 'Kansas'], ['KY', 'Kentucky'], ['LA', 'Louisiana'], ['ME', 'Maine'],
  ['MD', 'Maryland'], ['MA', 'Massachusetts'], ['MI', 'Michigan'], ['MN', 'Minnesota'],
  ['MS', 'Mississippi'], ['MO', 'Missouri'], ['MT', 'Montana'], ['NE', 'Nebraska'],
  ['NV', 'Nevada'], ['NH', 'New Hampshire'], ['NJ', 'New Jersey'], ['NM', 'New Mexico'],
  ['NY', 'New York'], ['NC', 'North Carolina'], ['ND', 'North Dakota'], ['OH', 'Ohio'],
  ['OK', 'Oklahoma'], ['OR', 'Oregon'], ['PA', 'Pennsylvania'], ['RI', 'Rhode Island'],
  ['SC', 'South Carolina'], ['SD', 'South Dakota'], ['TN', 'Tennessee'], ['TX', 'Texas'],
  ['UT', 'Utah'], ['VT', 'Vermont'], ['VA', 'Virginia'], ['WA', 'Washington'],
  ['WV', 'West Virginia'], ['WI', 'Wisconsin'], ['WY', 'Wyoming'],
].flatMap(([code, name]) => [[name.toLowerCase(), code], [code.toLowerCase(), code]]));
const stateNames = [...states.keys()].sort((a, b) => b.length - a.length).join('|');
const cityStateZip = new RegExp(`^(.+?)[\\s,]+(${stateNames})[\\s,]+(\\d{5}(?:-\\d{4})?)$`, 'i');
const usName = /^(?:U\.?S\.?A?\.?|United States(?: of America)?|美国)$/i;
const labels = [
  ['name', /^(?:recipient(?: name)?|full name|收件人(?:姓名)?|姓名)(?=\s|\(|[:：]|$)/i],
  ['address', /^(?:shipping address|mailing address|address|收件地址|地址)(?=\s|\(|[:：]|$)/i],
  ['phone', /^(?:phone(?: number)?|telephone|tel|联系电话|电话|手机号)(?=\s|\(|[:：]|$)/i],
  ['country', /^(?:country|国家)(?=\s|\(|[:：]|$)/i],
];

function splitLabeledAddress(lines) {
  const fields = {};
  const unlabeled = [];
  let current = unlabeled;
  for (const line of lines) {
    const label = labels.find(([, pattern]) => pattern.test(line));
    if (!label) {
      current.push(line);
      continue;
    }
    const [name, pattern] = label;
    if (Object.hasOwn(fields, name)) throw new ShipmentInputError('收件信息字段重复，请保留一组地址');
    current = [];
    fields[name] = current;
    let value = line.replace(pattern, '').trim();
    if (/^\(\s*\p{L}/u.test(value)) {
      const end = value.indexOf(')');
      value = end < 0 ? '' : value.slice(end + 1);
    }
    value = value.replace(/^\s*[:：]\s*/, '').trim();
    if (value) current.push(value);
  }
  if (Object.keys(fields).length) {
    if (unlabeled.length) throw new ShipmentInputError('请将收件信息放在对应字段下');
    return fields;
  }
  return { name: unlabeled.slice(0, 1), address: unlabeled.slice(1, -1), phone: unlabeled.slice(-1) };
}

function parseUsRecipient(text) {
  if (typeof text !== 'string' || text.trim() === '') {
    throw new ShipmentInputError('请填写收件人姓名、完整美国地址和联系电话');
  }
  const lines = text.split(/\r?\n/).map((line) => line.trim()
    .replace(/^\\?[-*•]\s+/, '').replace(/\\+$/, '').trim()).filter(Boolean);
  const { name, address, phone, country } = splitLabeledAddress(lines);
  if (name?.length !== 1 || phone?.length !== 1 || !address?.length) {
    throw new ShipmentInputError('需要一组收件人姓名、完整地址和联系电话');
  }
  const addressLines = [...address];
  if (usName.test(addressLines.at(-1))) addressLines.pop();
  if (country && (country.length !== 1 || !usName.test(country[0]))) {
    throw new ShipmentInputError('自由文本地址识别目前支持美国地址');
  }
  const locality = addressLines.pop()?.match(cityStateZip);
  if (!locality || addressLines.length === 0) {
    throw new ShipmentInputError('地址需要街道，以及包含城市、州和 ZIP 的一行');
  }
  const phoneText = phone[0];
  const digits = phoneText.replace(/\D/g, '');
  const nationalNumber = digits.length === 11 && digits.startsWith('1') ? digits.slice(1) : digits;
  if (!/^\+?[\d().\s-]+$/.test(phoneText) || nationalNumber.length !== 10) {
    throw new ShipmentInputError('请填写 10 位美国电话号码，可带 +1');
  }
  return {
    name: name[0],
    street: addressLines[0],
    addressLine2: addressLines.slice(1).join(', '),
    city: locality[1].trim(),
    state: states.get(locality[2].toLowerCase()),
    postalCode: locality[3],
    countryCode: 'US',
    phone: `+1${nationalNumber}`,
  };
}

function prepareOrderInput(input) {
  const recipient = parseUsRecipient(input?.recipientText);
  const { countryCode, postalCode } = recipient;
  if ((input.destination?.countryCode && input.destination.countryCode !== countryCode)
    || (input.destination?.postalCode && input.destination.postalCode !== postalCode)) {
    throw new ShipmentInputError('收件地址与手动填写的目的国或邮编不一致');
  }
  const request = {
    reference: input.reference,
    urgent: input.urgent,
    items: input.items,
    destination: { countryCode, postalCode },
    parcel: { ...input.parcel, weightGrams: input.parcel?.weightGrams ?? 100 },
  };
  return { recipient, request };
}

function createOrderPreparation({ service }) {
  return async function prepareOrder(input) {
    const { recipient, request } = prepareOrderInput(input);
    return { ...await service.compare(request), recipient };
  };
}

module.exports = { createOrderPreparation, parseUsRecipient, prepareOrderInput };
