/**
 * 领星 ERP API - 订单查询模块
 */
const crypto = require('crypto');

const APP_ID = 'ak_ZUAAkuKiBXPaX';
const APP_SECRET = 'vpAtFxILn+kNUuSyeQlnPg==';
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

  const resp = await fetch(`${BASE_URL}/api/auth-server/oauth/access-token`, {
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
  const resp = await fetch(url, {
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
  const resp = await fetch(url, {
    method: 'GET',
    headers: { 'Content-Type': 'application/json' },
  });
  const body = await resp.json();

  if (body.code === '200' || body.code === 0 || body.code === '0') {
    sellerListCache.sellers = body.data || [];
    sellerListCache.expiresAt = now + 3600;
    return sellerListCache.sellers;
  }

  throw new Error(`获取店铺列表失败: ${body.msg || JSON.stringify(body)}`);
}

// 查询多渠道订单（MCF）
async function queryMcfOrder(orderId, sid) {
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
  const resp = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(bodyObj),
  });
  return resp.json();
}

// 多渠道响应转换为平台查询格式
function normalizeMcfResponse(mcfResult) {
  const data = (mcfResult.data || []).map(function (order) {
    const items = (order.listing_detail_info || []).map(function (item) {
      return {
        product_name: item.local_name || item.item_name || '',
        title: item.item_name || '',
        asin: item.asin || '',
        quantity: item.quantity || 0,
        seller_sku: item.msku || '',
      };
    });

    return {
      purchase_date_local: order.purchase_date_local || '',
      icon: '',
      order_total_amount: '',
      item_list: items,
      _source: 'mcf',
      _store_name: order.store_name || '',
      _amazon_order_id: order.amazon_order_id || '',
      _order_status: order.order_status || '',
    };
  });

  return { code: 0, data: data };
}

// 从平台订单响应中提取 sid 缓存（店铺列表 API 可能无权限）
var knownSids = [];

function cacheSidFromPlatformResult(result) {
  if (result.data && result.data.length > 0) {
    for (var i = 0; i < result.data.length; i++) {
      var sid = result.data[i].sid;
      if (sid && knownSids.indexOf(sid) < 0) {
        knownSids.push(sid);
      }
    }
  }
}

// 获取可用的店铺 ID 列表
async function getAvailableSids() {
  // 优先尝试店铺列表 API
  try {
    const sellers = await querySellerList();
    if (sellers && sellers.length > 0) {
      var sids = [];
      for (var i = 0; i < sellers.length; i++) {
        if (sellers[i].sid) sids.push(sellers[i].sid);
      }
      return sids;
    }
  } catch (e) {
    console.error('[Lingxing] 店铺列表获取失败，使用缓存 sid:', e.message);
  }
  return knownSids;
}

// 订单查询（先平台 → 后多渠道）
async function queryOrderWithFallback(orderId) {
  // Step 1: 平台订单查询
  try {
    const result = await queryOrder(orderId);
    if (
      (result.code === 0 || result.code === '0' || result.code === '200') &&
      result.data &&
      result.data.length > 0
    ) {
      cacheSidFromPlatformResult(result);
      return result;
    }
  } catch (e) {
    console.error('[Lingxing] 平台订单查询失败:', e.message);
  }

  // Step 2: 多渠道订单查询（遍历已知店铺）
  try {
    var sids = await getAvailableSids();
    for (var i = 0; i < sids.length; i++) {
      try {
        var mcfResult = await queryMcfOrder(orderId, sids[i]);
        if (
          (mcfResult.code === '200' || mcfResult.code === 0 || mcfResult.code === '0') &&
          mcfResult.data &&
          mcfResult.data.length > 0
        ) {
          return normalizeMcfResponse(mcfResult);
        }
      } catch (e) {
        // 尝试下一个店铺
      }
    }
  } catch (e) {
    console.error('[Lingxing] 多渠道订单查询失败:', e.message);
  }

  // 未找到
  return { code: -1, msg: '未找到', data: [] };
}

module.exports = { queryOrder, querySellerList, queryMcfOrder, queryOrderWithFallback };
