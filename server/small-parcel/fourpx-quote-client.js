const { createFourPxRpc } = require('./fourpx-rpc');

const defaultBatteryChannels = { US: { remote_control: ['OH', 'PY'] } };

function approvedBatteryChannels(shipment, batteryChannelsByCountry) {
  const { destination, declarations } = shipment;
  const countryRules = Object.hasOwn(batteryChannelsByCountry, destination.countryCode)
    ? batteryChannelsByCountry[destination.countryCode] : {};
  const [first = [], ...remaining] = declarations
    .filter((item) => item.hasBattery)
    .map(({ code }) => Object.hasOwn(countryRules, code) ? countryRules[code] : []);
  return first.filter((code) => remaining.every((channels) => channels.includes(code)));
}

function channelAcceptsParcel(rule, destination, weightGrams) {
  if (!rule) return true;
  const { available = true, minWeightGrams = 1, maxWeightGrams = Number.MAX_SAFE_INTEGER, postalCodePrefixes } = rule;
  if (available !== true || !Number.isSafeInteger(minWeightGrams) || !Number.isSafeInteger(maxWeightGrams)
    || minWeightGrams <= 0 || weightGrams < minWeightGrams || weightGrams > maxWeightGrams) return false;
  if (postalCodePrefixes === undefined) return true;
  const postal = destination.postalCode?.toUpperCase().replaceAll(' ', '') ?? '';
  return Array.isArray(postalCodePrefixes) && postalCodePrefixes.some(prefix =>
    typeof prefix === 'string' && prefix.trim() !== '' && postal.startsWith(prefix.trim().toUpperCase().replaceAll(' ', '')));
}

function estimatedDays(value) {
  const range = /^(?:(\d+(?:\.\d+)?)\s*[-–—~～至]\s*)?(\d+(?:\.\d+)?)\s*(?:个?工作日|天|日)?$/u
    .exec(String(value ?? '').trim());
  if (!range) return { maxDays: null };
  const maxDays = Number(range[2]);
  const minDays = Number(range[1] ?? range[2]);
  return Number.isFinite(maxDays) && minDays <= maxDays
    ? { maxDays, ...(range[1] && { minDays }) }
    : { maxDays: null };
}

function amountInFen(value) {
  const parts = /^(\d+)(?:\.(\d{1,2})0*)?$/.exec(String(value ?? '').trim());
  if (!parts) return null;
  const amount = Number(parts[1]) * 100 + Number((parts[2] ?? '').padEnd(2, '0'));
  return Number.isSafeInteger(amount) ? amount : null;
}

function createFourPxQuoteClient({
  batteryChannelsByCountry = defaultBatteryChannels, channelRules = {}, channelAllowlistCountries = [], ...connection
}) {
  const call = createFourPxRpc(connection);
  const allowlistCountries = new Set(channelAllowlistCountries);

  return async function fetchFourPxQuotes(shipment) {
    const batteryChannels = shipment.hasBattery
      ? new Set(approvedBatteryChannels(shipment, batteryChannelsByCountry)) : null;
    const { destination, parcel } = shipment;
    const countryRules = Object.hasOwn(channelRules, destination.countryCode) ? channelRules[destination.countryCode] : {};
    const requiresListedChannel = allowlistCountries.has(destination.countryCode);
    const acceptsChannel = (code) => Object.hasOwn(countryRules, code)
      ? channelAcceptsParcel(countryRules[code], destination, parcel.weightGrams)
      : !requiresListedChannel;
    if (batteryChannels?.size === 0) return [];
    const request = {
      country_code: destination.countryCode,
      weight: String(parcel.weightGrams),
      cargocode: 'P',
    };
    if (destination.postalCode) request.recipient_post_code = destination.postalCode;
    if (parcel.lengthCm !== undefined) {
      request.length = String(parcel.lengthCm);
      request.width = String(parcel.widthCm);
      request.height = String(parcel.heightCm);
    }
    if (batteryChannels) {
      request.logistics_product_code = [...batteryChannels].filter(acceptsChannel);
      if (request.logistics_product_code.length === 0) return [];
    }

    const rows = await call('ds.xms.estimated_cost.get', '1.0.0', request);
    if (rows == null) return [];
    if (!Array.isArray(rows)) throw new TypeError('递四方报价结果应为数组');
    return rows.flatMap((row) => {
      const channelCode = row?.logistics_product_code;
      if (typeof channelCode !== 'string' || channelCode.trim() === '') return [];
      const code = channelCode.trim();
      if (!acceptsChannel(code)) return [];
      const deniesBattery = String(row.with_battery ?? '').trim().toUpperCase() === 'N';
      if (batteryChannels && (!batteryChannels.has(code) || deniesBattery)) return [];
      return [{
        carrier: '4PX',
        channelCode: code,
        ...estimatedDays(row.estimated_time),
        amountMinor: amountInFen(row.lump_sum_fee),
        currency: 'CNY',
        supportsBattery: batteryChannels ? true : null,
      }];
    });
  };
}

module.exports = { createFourPxQuoteClient };
