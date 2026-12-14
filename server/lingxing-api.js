/**
 * 领星 ERP API - 订单查询模块
 */
const crypto = require('crypto');
const {readFetch}=require('./lingxing-read-transport');
const {readPlatformMoney,currencyCode}=require('./lingxing-money');

function createLingxingClient(credentials = require('./lingxing-config').readCredentials()) {
const { appId: APP_ID, appSecret: APP_SECRET } = credentials;
const BASE_URL = 'https://openapi.lingxing.com';

const tokenCache = { token: null, expiresAt: 0 };
const sellerListCache = { sellers: null, expiresAt: 0 };

function aesKey() {
  const buf = Buffer.from(APP_ID, 'utf8');
  if (buf.length >= 16) return buf.subarray(0, 16);
  return Buffer.concat([buf, Buffer.alloc(16 - buf.length)]);
}

async function getAccessToken() {
  const now = Math.floor(Date.now() / 1000);
  if (tokenCache.token && now < tokenCache.expiresAt) {
    return tokenCache.token;
  }

  const formData = new URLSearchParams();
  formData.append('appId', APP_ID);
  formData.append('appSecret', APP_SECRET);

  const resp = await readFetch(`${BASE_URL}/api/auth-server/oauth/access-token`, {
    signal: AbortSignal.timeout(15000),
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: formData.toString(),
  });
  const body = await resp.json();

  if (body.code === '200') {
    tokenCache.token = body.data.access_token;
    tokenCache.expiresAt = now + body.data.expires_in - 120;
    return tokenCache.token;
  }

  throw new Error(`获取 access_token 失败: ${body.msg || JSON.stringify(body)}`);
}

function generateSign(params) {
  const sortedKeys = Object.keys(params).sort();
  const parts = [];
  for (const k of sortedKeys) {
    const v = params[k];
    if (v === '') continue;
    if (v === null || v === undefined) {
      parts.push(`${k}=null`);
    } else {
      parts.push(`${k}=${v}`);
    }
  }
  const signStr = parts.join('&');

  const md5Hex = crypto.createHash('md5').update(signStr, 'utf8').digest('hex').toUpperCase();

  const cipher = crypto.createCipheriv('aes-128-ecb', aesKey(), null);
  cipher.setAutoPadding(true);
  let encrypted = cipher.update(md5Hex, 'utf8', 'base64');
  encrypted += cipher.final('base64');

  return encodeURIComponent(encrypted);
}

async function queryOrder(orderId) {
  const token = await getAccessToken();
  const ts = String(Math.floor(Date.now() / 1000));

  const signParams = {
    order_id: orderId,
    access_token: token,
    app_key: APP_ID,
    timestamp: ts,
  };
  const sign = generateSign(signParams);

  const queryString = new URLSearchParams({
    access_token: token,
    app_key: APP_ID,
    timestamp: ts,
    sign,
  }).toString();

  const url = `${BASE_URL}/erp/sc/data/mws/orderDetail?${queryString}`;
  const resp = await readFetch(url, {
    signal: AbortSignal.timeout(15000),
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ order_id: orderId }),
  });
  return resp.json();
}

// 查询亚马逊店铺列表（带1小时缓存）
async function querySellerList() {
  const now = Math.floor(Date.now() / 1000);
  if (sellerListCache.sellers && now < sellerListCache.expiresAt) {
    return sellerListCache.sellers;
  }

  const token = await getAccessToken();
  const ts = String(now);

  const signParams = {
    access_token: token,
    app_key: APP_ID,
    timestamp: ts,
  };
  const sign = generateSign(signParams);

  const queryString = new URLSearchParams({
    access_token: token,
    app_key: APP_ID,
    timestamp: ts,
    sign,
  }).toString();

  const url = `${BASE_URL}/erp/sc/data/seller/lists?${queryString}`;
  const resp = await readFetch(url, {
    signal: AbortSignal.timeout(15000),
    method: 'GET',
    headers: { 'Content-Type': 'application/json' },
  });
  const body = await resp.json();

  if ([0, '0', 200, '200'].includes(body.code)) {
    sellerListCache.sellers = body.data || [];
    sellerListCache.expiresAt = now + 3600;
    return sellerListCache.sellers;
  }

  throw new Error(`获取店铺列表失败: ${body.msg || JSON.stringify(body)}`);
}

// 查询多渠道订单（MCF）
async function queryMcfOrder(orderId, sid, {signal} = {}) {
  const token = await getAccessToken();
  const ts = String(Math.floor(Date.now() / 1000));

  const bodyObj = {
    order_info: [{ sid: sid, seller_fulfillment_order_id: orderId }],
  };

  const signParams = {
    order_info: JSON.stringify(bodyObj.order_info),
    access_token: token,
    app_key: APP_ID,
    timestamp: ts,
  };
  const sign = generateSign(signParams);

  const queryString = new URLSearchParams({
    access_token: token,
    app_key: APP_ID,
    timestamp: ts,
    sign,
  }).toString();

  const url = `${BASE_URL}/order/amzod/api/orderDetails/productInformation?${queryString}`;
  const resp = await readFetch(url, {
    signal: signal ? AbortSignal.any([signal,AbortSignal.timeout(15000)]) : AbortSignal.timeout(15000),
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(bodyObj),
  });
  return resp.json();
}

// 多渠道响应转换为平台查询格式
function normalizeMcfResponse(mcfResult, requestedOrderId, sid) {
  const data = (mcfResult.data || []).map(function (order) {
    const items = (order.listing_detail_info || []).map(function (item) {
      return {
        product_name: item.local_name || item.item_name || '',
        product_title: item.item_name || null,
        local_product_name: item.local_name || null,
        title: item.item_name || '',
        asin: item.asin || '',
        quantity: item.quantity || 0,
        seller_sku: item.msku || '',
        sku: item.local_sku || null,
        quantity_ordered: item.quantity ?? null,
      };
    });

    return {
      purchase_date_local: order.purchase_date_local || '',
      sid: order.sid || sid,
      _requested_order_id: order.seller_fulfillment_order_id || requestedOrderId,
      icon: '',
      order_total_amount: '',
      item_list: items,
      _source: 'mcf',
      _store_name: order.store_name || '',
      _amazon_order_id: order.amazon_order_id || '',
      _order_status: order.order_status || '',
      // Optional explicit upstream shipping object, never inferred from store
      // location or logistics events. Current documented endpoints may omit it.
      _shipping_address: order.shipping_address || order.shippingAddress || null,
    };
  });

  return { code: 0, data: data };
}

// Platform orders already include their items. MCF fulfillment may span shops.
async function queryMultiPlatformOrder(orderId, shopify) {
  const platform = shopify ? 'Shopify' : 'Walmart';
  const searchValues = shopify ? ['#' + shopify[1].toUpperCase(), shopify[1].toUpperCase()] : [orderId];
  const today = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  }).format(new Date());
  const pageSize = 100;
  const data = [];
  const seen = new Set();
  // Walmart customer order numbers and reference numbers are different IDs.
  for (const searchType of shopify ? [5] : [6, 5]) {
    for (let pageNum = 1; ; pageNum++) {
      const payload = {
        dateType: 2,
        // Exact order identifiers must also find purchases from earlier years.
        startDate: '2000-01-01 00:00:00',
        endDate: today + ' 23:59:59',
        searchType,
        searchMultiValue: searchValues,
        pageNum,
        pageSize,
      };
      const path = '/cepfPlatformOrder/open-api/newPlatformOrder/list';
      let result;
      try {
        result = await afterSalesRequest(path, payload);
      } catch (error) {
        if (error?.name !== 'TimeoutError') throw error;
        console.warn('[Lingxing] Multi-platform order lookup timed out, retrying once');
        result = await afterSalesRequest(path, payload);
      }
      const list = result.data?.list;
      const total = Number(result.data?.total);
      if (![0, '0'].includes(result.code) || !Array.isArray(list) ||
          !Number.isSafeInteger(total) || total < 0 || (!list.length && total >= (pageNum - 1) * pageSize + 1)) {
        throw new Error('lingxing_multi_platform_query_failed');
      }
      for (const { order, itemList, transaction } of list) {
        if (order?.platformName !== platform ||
            !searchValues.includes(String(searchType === 5 ? order.platformOrderNo : order.referenceNo))) continue;
        if (!Array.isArray(itemList)) throw new Error('lingxing_multi_platform_query_failed');
        const orderMoney=readPlatformMoney(transaction?.realPayAmount);
        const orderCurrency=orderMoney?.currency||currencyCode(itemList[0]?.currency);
        const normalized = {
          _source: 'multi_platform',
          _requested_order_id: orderId,
          _platform_order_id: order.platformOrderNo,
          sid: order.storeId,
          purchase_date_local: order.purchaseTime || order.purchaseTimeBj || '',
          order_status: order.orderStatusName || '',
          order_total_amount: orderMoney?.amount ?? '',
          currency: orderCurrency,
          icon: orderCurrency,
          item_list: itemList.map(item => {
            const paid=readPlatformMoney(item.transaction?.realPayAmount,item.currency);
            const currency=paid?.currency||currencyCode(item.currency)||orderCurrency;
            return {
              order_item_id: item.orderItemNo,
              product_name: item.pname || item.title || '',
              product_title: item.title || null,
              local_product_name: item.pname || null,
              title: item.title || '',
              sku: item.localSku || null,
              seller_sku: item.msku || '',
              quantity_ordered: item.quantity ?? null,
              currency,
              item_price_amount:paid?.amount??null,
              promotion_discount_amount:readPlatformMoney(item.transaction?.productDiscount,currency)?.amount??null,
              item_tax_amount:readPlatformMoney(item.transaction?.productTax,currency)?.amount??null,
            };
          }),
        };
        const key = JSON.stringify([order.storeId, order.platformOrderNo, order.referenceNo, normalized]);
        if (!seen.has(key)) {
          seen.add(key);
          data.push(normalized);
        }
      }
      if (pageNum * pageSize >= total) break;
    }
  }
  return data.length ? { code: 0, data } : { code: -1, msg: '未找到', data };
}

async function queryOrderWithFallback(orderId) {
  const shopify = /^#?(SV\d+)$/i.exec(orderId);
  let platformFailed = false;
  let timedOut = false;
  const noteFailure = error => {
    if (['TimeoutError', 'AbortError'].includes(error?.name) ||
        ['ETIMEDOUT', 'UND_ERR_CONNECT_TIMEOUT'].includes(error?.code || error?.cause?.code)) timedOut = true;
  };
  const lookupError = () => Object.assign(new Error('lingxing_query_failed'), timedOut ? {code: 'ETIMEDOUT'} : {});
  if (shopify || /^\d{15}$/.test(orderId)) {
    try {
      const result = await queryMultiPlatformOrder(orderId, shopify);
      if (result.data.length) {
        if (result.data.every(order => String(order.sid ?? '').trim() &&
            Array.isArray(order.item_list) && order.item_list.length)) return result;
        platformFailed = true;
      }
    } catch (error) {
      noteFailure(error);
      platformFailed = true;
    }
  }

  const success = code => [0, '0', 200, '200'].includes(code);
  try {
    const result = await queryOrder(orderId);
    if (success(result.code) && Array.isArray(result.data)) {
      if (result.data.length) {
        if (result.data.every(order => order.amazon_order_id === orderId &&
            String(order.sid ?? '').trim() && Array.isArray(order.item_list) && order.item_list.length)) return result;
        platformFailed = true;
      }
    } else {
      platformFailed = true;
    }
  } catch (error) {
    noteFailure(error);
    platformFailed = true;
  }

  // Only the seller list covers the whole account. A shop seen on a previous
  // platform order cannot establish that a multi-shop snapshot is complete.
  const sellers = await querySellerList();
  const shopIds = [...new Set(sellers.map(seller => Number(seller.sid)))];
  if (!shopIds.length || shopIds.some(id => !Number.isSafeInteger(id) || id <= 0)) {
    throw lookupError();
  }

  const matches = [];
  let shopFailed = false;
  for (const sid of shopIds) {
    try {
      const result = await queryMcfOrder(orderId, sid);
      if (!success(result.code) || !Array.isArray(result.data) || result.data.some(order =>
        order.seller_fulfillment_order_id !== orderId || Number(order.sid) !== sid ||
        !Array.isArray(order.listing_detail_info) || !order.listing_detail_info.length)) {
        shopFailed = true;
        continue;
      }
      matches.push(...normalizeMcfResponse(result, orderId, sid).data);
    } catch (error) {
      noteFailure(error);
      shopFailed = true;
    }
  }

  if (shopFailed || (!matches.length && platformFailed)) throw lookupError();
  return matches.length ? {code: 0, data: matches} : {code: -1, msg: '未找到', data: []};
}

const addMcfNameFallback=require('./mcf-name-fallback').createMcfNameFallback({querySellerList,queryMcfOrder});
async function queryOrderForDisplay(orderId){
  return addMcfNameFallback(await queryOrderWithFallback(orderId),orderId);
}

// Check create outcomes separately from read-only order queries. A failed HTTP
// request can still have created an order, so the caller must reconcile it.
async function createMcfOrder(payload) {
  const token = await getAccessToken();
  const timestamp = String(Math.floor(Date.now() / 1000));
  const bodyParams = {...payload, item_list: JSON.stringify(payload.item_list)};
  const sign = generateSign({...bodyParams, access_token: token, app_key: APP_ID, timestamp});
  const query = new URLSearchParams({app_key: APP_ID, timestamp, sign: decodeURIComponent(sign)});
  const response = await fetch(BASE_URL + '/order/amzod/api/createOrder?' + query, {
    method: 'POST',
    signal: AbortSignal.timeout(15000),
    headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + token},
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw Object.assign(new Error('lingxing_create_order_http_error'),{httpStatus:response.status});
  return response.json();
}

async function queryMcfLogistics(orderId, sid) {
  const token = await getAccessToken();
  const timestamp = String(Math.floor(Date.now() / 1000));
  const order_info = [{sid, seller_fulfillment_order_id: orderId}];
  const sign = generateSign({order_info: JSON.stringify(order_info), access_token: token, app_key: APP_ID, timestamp});
  const query = new URLSearchParams({app_key: APP_ID, timestamp, sign: decodeURIComponent(sign)});
  const response = await readFetch(BASE_URL + '/order/amzod/api/orderDetails/logisticsInformation?' + query, {
    method: 'POST',
    signal: AbortSignal.timeout(15000),
    headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + token},
    body: JSON.stringify({order_info}),
  });
  if (!response.ok) throw new Error('lingxing_logistics_http_error');
  return response.json();
}

async function afterSalesRequest(path,payload) {
  const token = await getAccessToken();
  const timestamp = String(Math.floor(Date.now() / 1000));
  const signed = Object.fromEntries(Object.entries(payload).map(([key,value]) => [
    key, JSON.isRawJSON(value) ? value.rawJSON : typeof value === 'object' ? JSON.stringify(value) : value,
  ]));
  const sign = generateSign({...signed, access_token:token, app_key:APP_ID, timestamp});
  const query = new URLSearchParams({app_key:APP_ID,timestamp,sign:decodeURIComponent(sign)});
  const requestFetch = path === '/cepfPlatformOrder/open-api/newPlatformOrder/list' ? readFetch : fetch;
  const response = await requestFetch(BASE_URL+path+'?'+query,{
    method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},
    body:JSON.stringify(payload),signal:AbortSignal.timeout(15000),
  });
  if (!response.ok) throw new Error('lingxing_after_sales_http_error');
  return JSON.parse(await response.text(),(_key,value,context) => {
    if (typeof value === 'number' && Number.isInteger(value) && !Number.isSafeInteger(value)) return context.source;
    return value;
  });
}

return { afterSalesRequest, queryOrder, querySellerList, queryMcfOrder, queryMcfLogistics, queryOrderWithFallback, queryOrderForDisplay, normalizeMcfResponse, createMcfOrder };
}

module.exports = {...createLingxingClient(),createLingxingClient};
