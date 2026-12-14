const { ShipmentInputError } = require('./index');

const version = '1.1.0';
const labelCdn = 'fpx-xms-oss.oss-cn-shenzhen.aliyuncs.com';

function requiredText(value, field, maxLength) {
  const text = typeof value === 'string' ? value.trim() : '';
  if (!text) throw new ShipmentInputError(`${field}不能为空`);
  if (text.length > maxLength) throw new ShipmentInputError(`${field}不能超过 ${maxLength} 个字符`);
  return text;
}

function optionalText(value, field, maxLength) {
  return value == null || value === '' ? undefined : requiredText(value, field, maxLength);
}

function countryCode(value, field) {
  const country = requiredText(value, field, 2).toUpperCase();
  if (!/^[A-Z]{2}$/.test(country)) throw new ShipmentInputError(`${field}须为两位字母`);
  return country;
}

function configuredValue(value, allowed, field) {
  if (!allowed.includes(value)) throw new ShipmentInputError(`${field}须配置为 ${allowed.join('、')} 之一`);
  return value;
}

function positiveInteger(value, field) {
  if (!Number.isSafeInteger(value) || value <= 0) throw new ShipmentInputError(`${field}须为正整数`);
  return value;
}

function formatAddress(address, field) {
  const street = requiredText(address?.street, `${field}街道`, 64);
  const addressLine2 = optionalText(address?.addressLine2, `${field}第二行地址`, 64);
  const result = {
    first_name: requiredText(address?.name, `${field}姓名`, 32),
    phone: requiredText(address?.phone, `${field}电话`, 32),
    country: countryCode(address?.countryCode, `${field}国家代码`),
    city: requiredText(address?.city, `${field}城市`, 64),
    street: requiredText([street, addressLine2].filter(Boolean).join(', '), `${field}街道`, 64),
  };
  for (const [input, output, label, max] of [
    ['lastName', 'last_name', '姓氏', 32], ['company', 'company', '公司', 64],
    ['email', 'email', '邮箱', 32], ['district', 'district', '行政区', 64],
    ['state', 'state', '省州', 64], ['postalCode', 'post_code', '邮编', 32],
  ]) {
    const value = optionalText(address[input], `${field}${label}`, max);
    if (value !== undefined) result[output] = value;
  }
  return result;
}

function formatDeclaration(item, data, countryExport, countryImport) {
  const quantity = positiveInteger(item.declaredQuantity, '申报数量');
  const exportCents = positiveInteger(item.unitPriceUsdCents, '出口申报单价（美分）');
  const importCents = positiveInteger(item.destinationUnitPriceUsdCents, '进口申报单价（美分）');
  const result = {
    declare_product_name_en: requiredText(item.nameEn, '申报英文品名', 64),
    declare_product_name_cn: requiredText(item.nameZh, '申报中文品名', 64),
    declare_product_code_qty: quantity,
    declare_unit_price_export: exportCents / 100,
    currency_export: 'USD',
    declare_unit_price_import: importCents / 100,
    currency_import: 'USD',
    brand_export: requiredText(item.brandExport ?? data?.brandExport, `${item.code} 出口申报品牌`, 128),
    brand_import: requiredText(item.brandImport ?? data?.brandImport, `${item.code} 进口申报品牌`, 128),
    country_export: countryExport,
    country_import: countryImport,
  };
  if (data?.originCountry) result.origin_country = countryCode(data.originCountry, '商品原产国');
  for (const [input, output, field] of [
    ['hscodeExport', 'hscode_export', '出口海关编码'], ['hscodeImport', 'hscode_import', '进口海关编码'],
  ]) {
    const value = optionalText(data?.[input], field, 32);
    if (value !== undefined) {
      if (!/^\d+$/.test(value)) throw new ShipmentInputError(`${field}须为数字`);
      result[output] = value;
    }
  }
  return { line: result, valueCents: importCents * quantity };
}

function formatParcel(shipment, declarations, countryExport, countryImport) {
  const { parcel } = shipment;
  const weight = positiveInteger(parcel?.weightGrams, '包裹重量（克）');
  if (!Array.isArray(shipment.declarations) || shipment.declarations.length === 0) {
    throw new ShipmentInputError('至少需要一项申报商品');
  }

  let parcelValueCents = 0;
  let includesBattery = false;
  const batteryTypes = new Set();
  const declareProductInfo = shipment.declarations.map((item) => {
    const data = declarations && Object.hasOwn(declarations, item.code) ? declarations[item.code] : undefined;
    const { line, valueCents } = formatDeclaration(item, data, countryExport, countryImport);
    parcelValueCents += valueCents;
    if (item.hasBattery) {
      includesBattery = true;
      const batteryType = optionalText(data?.batteryType, '电池类型', 32);
      if (batteryType) batteryTypes.add(batteryType);
    }
    return line;
  });
  if (!Number.isSafeInteger(parcelValueCents)) throw new ShipmentInputError('包裹申报金额超出可处理范围');
  if (batteryTypes.size > 1) throw new ShipmentInputError('同一包裹只能提交一种 4PX 电池类型');

  const result = {
    weight,
    parcel_value: parcelValueCents / 100,
    currency: 'USD',
    include_battery: includesBattery ? 'Y' : 'N',
    declare_product_info: declareProductInfo,
  };
  if (batteryTypes.size) [result.battery_type] = batteryTypes;
  const dimensions = [parcel.lengthCm, parcel.widthCm, parcel.heightCm];
  if (dimensions.some((value) => value != null)) {
    if (!dimensions.every((value) => Number.isFinite(value) && value > 0)) {
      throw new ShipmentInputError('包裹长、宽、高（厘米）须同时填写正数');
    }
    [result.length, result.width, result.height] = dimensions;
  }
  return result;
}

function buildFourPxOrderRequest({ shipment, quote, recipient, idempotencyKey }, { sender, settings = {} } = {}) {
  const reference = requiredText(idempotencyKey, '补发单编号', 30);
  if (!shipment || shipment.reference !== reference) throw new ShipmentInputError('补发单编号与报价不一致');
  const recipientInfo = formatAddress(recipient, '收件人');
  if (recipientInfo.country !== shipment.destination?.countryCode) throw new ShipmentInputError('收件国家与报价不一致');
  if (shipment.destination.postalCode && recipientInfo.post_code !== shipment.destination.postalCode) {
    throw new ShipmentInputError('收件邮编与报价不一致');
  }
  if (quote?.carrier && quote.carrier !== '4PX') throw new ShipmentInputError('请选择递四方报价');

  const senderInfo = formatAddress(sender, '发件人');
  const deliverType = configuredValue(settings.warehouseDeliveryType, ['1', '2', '3', '5'], '4PX 到仓方式');
  const warehouseCode = optionalText(settings.warehouseCode, '4PX 仓库编号', 32);
  return {
    ref_no: reference,
    business_type: 'BDS',
    duty_type: configuredValue(settings.dutyType, ['U', 'P', 'F'], '4PX 税费承担方式'),
    logistics_service_info: { logistics_product_code: requiredText(quote?.channelCode, '4PX 报价渠道', 64) },
    return_info: {
      is_return_on_domestic: configuredValue(settings.domesticReturn, ['Y', 'N', 'U'], '4PX 境内退件策略'),
      is_return_on_oversea: configuredValue(settings.overseasReturn, ['Y', 'N', 'U'], '4PX 境外退件策略'),
    },
    is_insure: 'N',
    sender: senderInfo,
    recipient_info: recipientInfo,
    deliver_type_info: { deliver_type: deliverType, ...(warehouseCode && { warehouse_code: warehouseCode }) },
    deliver_to_recipient_info: { deliver_type: 'HOME_DELIVERY' },
    parcel_list: [formatParcel(shipment, settings.declarations, senderInfo.country, recipientInfo.country)],
  };
}

function sameCustomerReference(value, reference) {
  return typeof value === 'string' && value.toUpperCase() === reference.toUpperCase();
}

function carrierIdentifiers(result) {
  const identifier = (value) => typeof value === 'string' && value.trim() ? value.trim() : null;
  const carrierOrderId = identifier(result?.ds_consignment_no);
  if (!carrierOrderId) throw new Error('4PX 未返回委托单号');
  const consignmentStatus = identifier(result.consignment_status);
  return {
    carrierOrderId,
    ...(consignmentStatus && { consignmentStatus }),
    trackingNumber: identifier(result['4px_tracking_no']),
    lastMileTrackingNumber: identifier(result.logistics_channel_no),
  };
}

function trustedLabelUrl(value) {
  const url = typeof value === 'string' ? URL.parse(value) : null;
  const cainiaoWaybill = url?.protocol === 'https:' && url.hostname === 'waybill-template-cdn.cainiao.com';
  const trusted = url && (cainiaoWaybill || url.hostname === labelCdn || /(^|\.)(?:4px|i4px)\.com$/.test(url.hostname));
  if (!trusted || !['http:', 'https:'].includes(url.protocol) || url.port || url.username || url.password) {
    throw new Error('4PX 未返回可信的面单链接');
  }
  // 4PX can return HTTP links. Download from the same official host over HTTPS.
  url.protocol = 'https:';
  return url;
}

function createFourPxOrderClient({ call, sender, settings, reportSubmissionError = () => {}, fetchImpl = globalThis.fetch, timeoutMs = 15000 }) {
  function validateOrder(order) {
    return buildFourPxOrderRequest(order, { sender, settings });
  }

  return {
    validateOrder,
    async submitOrder(order) {
      const body = validateOrder(order);
      try {
        const data = await call('ds.xms.order.create', version, body);
        if (data?.ref_no && !sameCustomerReference(data.ref_no, body.ref_no)) throw new Error('4PX 返回的客户单号与提交单号不一致');
        return carrierIdentifiers(data);
      } catch (error) {
        const codes = Array.isArray(error?.codes)
          ? error.codes.filter(code => typeof code === 'string' && /^[A-Z0-9_]{1,32}$/.test(code)) : [];
        const stage = ['transport','http','rejected','response'].includes(error?.stage) ? error.stage : 'receipt';
        reportSubmissionError({ reference:body.ref_no, channel:body.logistics_service_info.logistics_product_code, stage, codes });
        throw error;
      }
    },
    async lookupOrder(reference) {
      const requestNo = requiredText(reference, '补发单编号', 30);
      let data;
      try {
        data = await call('ds.xms.order.get', version, { request_no: requestNo });
      } catch (error) {
        if (error?.code === 'DS000017' || error?.codes?.includes('DS000017')) return null;
        throw error;
      }
      if (data == null) return null;
      if (!Array.isArray(data)) throw new Error('4PX 查询返回的委托单格式无效');
      const entry = data.find((row) => sameCustomerReference(row?.consignment_info?.ref_no, requestNo));
      return entry ? carrierIdentifiers(entry.consignment_info) : null;
    },
    async getTracking(number) {
      const deliveryOrderNo = requiredText(number, '递四方运单号', 64);
      const data = await call('tr.order.tracking.get', '1.0.0', { deliveryOrderNo });
      return (Array.isArray(data?.trackingList) ? data.trackingList : []).flatMap(item => {
        const event = typeof item?.trackingContent === 'string' ? item.trackingContent.trim() : '';
        let eventDate = typeof item?.occurDatetime === 'string' ? item.occurDatetime.trim() : '';
        const offset = /^(?:GMT|UTC)?([+-])(\d{1,2})(?::?(\d{2}))?$/i.exec(String(item?.timeZone ?? '').trim());
        if (offset && eventDate && !/(?:Z|[+-]\d{2}:?\d{2})$/i.test(eventDate)) {
          eventDate += offset[1] + offset[2].padStart(2, '0') + ':' + (offset[3] ?? '00');
        }
        return event && eventDate ? [{ event, eventDate }] : [];
      });
    },
    async getLabel({ reference }) {
      const data = await call('ds.xms.label.get', version, {
        request_no: requiredText(reference, '补发单编号', 30), response_label_format: 'PDF',
      });
      const url = trustedLabelUrl(data?.label_url_info?.logistics_label);
      const response = await fetchImpl(url, {
        method: 'GET', headers: { Accept: 'application/pdf' }, credentials: 'omit',
        redirect: 'error', signal: AbortSignal.timeout(timeoutMs),
      });
      if (!response.ok) throw new Error(`4PX 面单下载失败（HTTP ${response.status}）`);
      const pdf = Buffer.from(await response.arrayBuffer());
      if (!/^%PDF-\d\.\d[\r\n]/.test(pdf.subarray(0, 10).toString('latin1'))
        || !/%%EOF[\x00\t\n\f\r ]*$/.test(pdf.subarray(-1024).toString('latin1'))) {
        throw new Error('4PX 面单须为完整的 PDF 文件');
      }
      return pdf;
    },
  };
}

module.exports = { buildFourPxOrderRequest, createFourPxOrderClient };
