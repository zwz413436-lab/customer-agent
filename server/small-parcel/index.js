const { initializeCatalog } = require('./catalog');
const { initializeOrderStore, channelUsageCategory } = require('./order-store');

class ShipmentInputError extends Error {
  constructor(message) {
    super(message);
    this.name = 'ShipmentInputError';
  }
}

function requiredText(value, label) {
  if (typeof value !== 'string' || value.trim() === '') {
    throw new ShipmentInputError(`${label}不能为空`);
  }
  return value.trim();
}

function positiveInteger(value, label) {
  if (!Number.isSafeInteger(value) || value <= 0) {
    throw new ShipmentInputError(`${label}必须是正整数`);
  }
  return value;
}

function prepareShipment(input, catalog) {
  const reference = requiredText(input?.reference, '补发单编号');
  if (typeof input.urgent !== 'boolean') {
    throw new ShipmentInputError('urgent 必须为 true 或 false');
  }
  const countryCode = requiredText(input.destination?.countryCode, '目的国家代码').toUpperCase();
  if (!/^[A-Z]{2}$/.test(countryCode)) {
    throw new ShipmentInputError('目的国家代码须为两位字母');
  }
  const destination = { countryCode };
  if (input.destination.postalCode != null && input.destination.postalCode !== '') {
    destination.postalCode = requiredText(input.destination.postalCode, '邮编');
  }
  const parcel = { weightGrams: positiveInteger(input.parcel?.weightGrams, '包裹重量（克）') };
  const sizeFields = ['lengthCm', 'widthCm', 'heightCm'];
  if (sizeFields.some((field) => input.parcel[field] != null)) {
    for (const field of sizeFields) {
      const value = input.parcel[field];
      if (!Number.isFinite(value) || value <= 0) {
        throw new ShipmentInputError('包裹长、宽、高（厘米）须同时填写正数');
      }
      parcel[field] = value;
    }
  }
  if (!Array.isArray(input.items) || input.items.length === 0) {
    throw new ShipmentInputError('至少填写一项补发商品');
  }
  const items = input.items.map((item) => ({
    productName: requiredText(item?.productName, '补发商品名称'),
    actualQuantity: positiveInteger(item?.quantity, '实际补发数量'),
  }));
  const declarations = [];
  const unknownProducts = new Set();
  for (const item of items) {
    const entry = catalog.find(item.productName);
    if (!entry) {
      unknownProducts.add(item.productName);
      continue;
    }
    const { code, nameEn, nameZh, hasBattery, unitPriceUsdCents, declaredQuantity } = entry;
    const destinationUnitPriceUsdCents = item.actualQuantity * unitPriceUsdCents;
    if (!Number.isSafeInteger(destinationUnitPriceUsdCents)) {
      throw new ShipmentInputError('申报金额超出可处理的范围');
    }
    declarations.push({
      ...item, code, nameEn, nameZh, hasBattery, declaredQuantity, currency: 'USD',
      unitPriceUsdCents, destinationUnitPriceUsdCents,
    });
  }
  return {
    reference,
    destination,
    parcel,
    declarations,
    unknownProducts: [...unknownProducts],
    urgent: input.urgent,
    hasBattery: declarations.some((item) => item.hasBattery),
    maxAllowedDays: input.urgent ? 8 : 12,
  };
}

function isEligibleQuote(quote, shipment) {
  return typeof quote?.channelCode === 'string' && quote.channelCode.trim() !== ''
    && Number.isFinite(quote.maxDays) && quote.maxDays > 0 && quote.maxDays <= shipment.maxAllowedDays
    && Number.isSafeInteger(quote.amountMinor) && quote.amountMinor >= 0
    && typeof quote.currency === 'string' && /^[A-Z]{3}$/.test(quote.currency)
    && (!shipment.hasBattery || quote.supportsBattery === true);
}

function publicQuote(quote) {
  const { channelCode, minDays, maxDays, amountMinor, currency, supportsBattery, quoteId, carrier } = quote;
  return {
    channelCode, maxDays, amountMinor, currency,
    ...(Number.isFinite(minDays) && { minDays }),
    supportsBattery: typeof supportsBattery === 'boolean' ? supportsBattery : null,
    ...(typeof quoteId === 'string' && { quoteId }),
    ...(typeof carrier === 'string' && { carrier }),
  };
}

function manualReview(shipment, reason, details = {}) {
  return {
    status: 'manual_review', reason, reference: shipment.reference, shipment,
    selectedQuote: null, eligibleQuotes: [], ...details,
  };
}

function savedOrderResult(reference, entry) {
  if (entry.status === 'submitted') {
    return {
      status: 'submitted', reference, carrierOrderId: entry.carrierOrderId,
      selectedQuote: entry.quote,
    };
  }
  return {
    status: 'manual_review', reference, selectedQuote: null, attemptedQuote: entry.quote,
    reason: entry.status === 'pending' ? 'order_in_progress' : 'submission_unconfirmed',
  };
}

function createSmallParcelService({ catalog, fetchQuotes, orderStore }) {
  if (typeof fetchQuotes !== 'function') {
    throw new TypeError('fetchQuotes 必须为服务端报价适配器');
  }

  async function compare(input) {
    const shipment = prepareShipment(input, catalog);
    if (shipment.unknownProducts.length) {
      return manualReview(shipment, 'unknown_product');
    }

    let quotes;
    try {
      quotes = await fetchQuotes(shipment);
      if (!Array.isArray(quotes)) throw new TypeError('报价必须是数组');
    } catch {
      return manualReview(shipment, 'quote_api_unavailable');
    }
    const eligible = quotes.filter((quote) => isEligibleQuote(quote, shipment));
    if (eligible.length === 0) {
      return manualReview(shipment, 'no_eligible_channel');
    }
    if (new Set(eligible.map((quote) => quote.currency)).size > 1) {
      return manualReview(shipment, 'quote_currencies_differ');
    }
    eligible.sort((a, b) => a.amountMinor - b.amountMinor
      || a.maxDays - b.maxDays || a.channelCode.localeCompare(b.channelCode));
    const eligibleQuotes = eligible.map(publicQuote);
    return {
      status: 'ready_to_submit', reference: shipment.reference, shipment,
      selectedQuote: eligibleQuotes[0], eligibleQuotes,
    };
  }

  async function processOrder(input, { submitOrder, validateOrder, selectedChannelCode, confirmedQuote, retryToken,attemptPayload } = {}) {
    if (!orderStore) throw new TypeError('下单流程需要使用 Sqlite 下单记录');
    const reference = requiredText(input?.reference, '补发单编号');
    const previous = orderStore.find(reference);
    if (previous && !(retryToken && previous.recovery?.can_retry && previous.recovery.retry_token===retryToken)) return savedOrderResult(reference, previous);
    const result = await compare(input);
    if (result.status === 'manual_review') return result;
    if (typeof submitOrder !== 'function') throw new TypeError('需要配置承运商下单适配器');
    const quote = selectedChannelCode
      ? result.eligibleQuotes.find((entry) => entry.channelCode === selectedChannelCode)
      : result.selectedQuote;
    if (!quote) return manualReview(result.shipment, 'selected_channel_unavailable');
    if (confirmedQuote && (quote.currency !== confirmedQuote.currency || quote.amountMinor > confirmedQuote.amountMinor)) {
      return manualReview(result.shipment, 'selected_quote_changed');
    }
    const order = { shipment: result.shipment, quote, idempotencyKey: reference };
    if (validateOrder) await validateOrder(order);
    if (!orderStore.claim(reference, quote, channelUsageCategory(result.shipment),retryToken,attemptPayload||order)) {
      return savedOrderResult(reference, orderStore.find(reference));
    }

    let carrierOrderId = null;
    let outcome;
    try {
      const receipt = await submitOrder(order);
      carrierOrderId = requiredText(receipt?.carrierOrderId, '承运商订单号');
    } catch(error) {
      // The carrier may have created the order before the response was lost.
      const ambiguous=/duplicate|already.exist|timeout|system/i.test(JSON.stringify(error?.codes||[])+' '+String(error?.message||''));
      outcome={rejected:error?.stage==='rejected'&&!ambiguous,stage:error?.stage||'unknown',codes:error?.codes||[]};
    }
    orderStore.complete(reference, carrierOrderId,outcome);
    return savedOrderResult(reference, {
      status: carrierOrderId ? 'submitted' : 'unconfirmed', carrierOrderId, quote,
    });
  }

  function recordCarrierReceipt(reference, carrierOrderId) {
    orderStore?.complete(reference, requiredText(carrierOrderId, '承运商订单号'));
  }

  return { compare, processOrder, recordCarrierReceipt,recovery:reference=>orderStore?.find(reference)?.recovery };
}

module.exports = { ShipmentInputError, createSmallParcelService, initializeCatalog, initializeOrderStore };
