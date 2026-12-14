const apiRoot = 'https://open.feishu.cn/open-apis';
const defaultBase = process.env.FEISHU_AFTER_SALES_APP_TOKEN || '';
const defaultMain = process.env.FEISHU_AFTER_SALES_MAIN_TABLE || '';
const defaultChild = process.env.FEISHU_AFTER_SALES_CHILD_TABLE || '';
const mainFields = [
  'ID', '订单编号', '日期', '邮件来源', '购买产品', '购买日期', '问题类型', '详情',
  '处理措施', '处理途径', 'MCF运单编号', '退款日期', '买家信息', '买家姓名',
  '买家地址', '城市', '买家电话', '线下运单编号', '运单单号/退款', '是否为重复订单',
];
const childFields = ['ID号', '转单号', '下单时间', '下单单号'];

class FeishuAfterSalesError extends Error {
  constructor(code, { apiCode = null, httpStatus = null, retryable = false, outcomeUnknown = false } = {}) {
    super(code);
    this.name = 'FeishuAfterSalesError';
    this.code = code;
    this.apiCode = apiCode;
    this.httpStatus = httpStatus;
    this.retryable = retryable;
    this.outcomeUnknown = outcomeUnknown;
  }
}

function readFeishuValue(value) {
  if (value == null) return '';
  if (['string', 'number', 'boolean'].includes(typeof value)) return String(value).trim();
  if (Array.isArray(value)) {
    const values = value.map(readFeishuValue);
    if (values.includes(null)) return null;
    const textParts = value.every(part => part && typeof part === 'object' && typeof part.text === 'string');
    return values.join(textParts ? '' : ' | ');
  }
  if (typeof value === 'object') {
    if (typeof value.text === 'string') return value.text.trim();
    if (typeof value.name === 'string') return value.name.trim();
    if (Object.hasOwn(value, 'value')) return readFeishuValue(value.value);
  }
  return null;
}

function createFeishuAfterSalesClient({
  appId, appSecret, request = globalThis.fetch, now = Date.now,
  appToken = defaultBase, mainTableId = defaultMain, childTableId = defaultChild,
}) {
  if (!appId || !appSecret) throw new FeishuAfterSalesError('feishu_credentials_missing');
  const tablesRoot = apiRoot + '/bitable/v1/apps/' + encodeURIComponent(appToken) + '/tables/';
  let accessToken;
  let expiresAt = 0;
  let tokenRequest;

  async function call(url, options, stage, mutation = false) {
    let response;
    let body;
    try {
      response = await request(url, { ...options, signal: AbortSignal.timeout(20000) });
      body = await response.json();
    } catch {
      throw new FeishuAfterSalesError('feishu_' + stage + '_transport', { retryable: true, outcomeUnknown: mutation });
    }
    if (!response.ok || body?.code !== 0) {
      const apiCode = Number.isInteger(body?.code) ? body.code : null;
      const serverFailure = response.status >= 500 || [1254002, 1255040].includes(apiCode);
      const retryable = serverFailure || response.status === 429 || [99991400, 1254036, 1254607].includes(apiCode);
      throw new FeishuAfterSalesError('feishu_' + stage + '_rejected', {
        apiCode, httpStatus: response.status, retryable, outcomeUnknown: mutation && serverFailure,
      });
    }
    return body;
  }

  async function getToken() {
    if (accessToken && now() < expiresAt) return accessToken;
    if (!tokenRequest) {
      tokenRequest = (async () => {
        const response = await call(apiRoot + '/auth/v3/tenant_access_token/internal', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ app_id: appId, app_secret: appSecret }),
        }, 'auth');
        if (typeof response.tenant_access_token !== 'string' || !response.tenant_access_token ||
            !Number.isFinite(response.expire) || response.expire <= 0) {
          throw new FeishuAfterSalesError('feishu_auth_invalid');
        }
        accessToken = response.tenant_access_token;
        expiresAt = now() + Math.max(1, response.expire - 60) * 1000;
        return accessToken;
      })().finally(() => { tokenRequest = null; });
    }
    return tokenRequest;
  }

  async function authorized(url, method, body, stage, mutation = false) {
    const token = await getToken();
    return call(url, {
      method, headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
      ...(body !== undefined && { body: JSON.stringify(body) }),
    }, stage, mutation);
  }

  const recordsUrl = table => tablesRoot + encodeURIComponent(table) + '/records';

  async function search(table, fieldNames, fieldName, operator, value) {
    const records = [];
    const seenRecords = new Set();
    const seenTokens = new Set();
    let pageToken;
    let expectedTotal;
    for (;;) {
      const params = new URLSearchParams({ page_size: '500' });
      if (pageToken) params.set('page_token', pageToken);
      const reply = await authorized(recordsUrl(table) + '/search?' + params, 'POST', {
        field_names: fieldNames,
        filter: { conjunction: 'and', conditions: [{ field_name: fieldName, operator, value: [value] }] },
      }, 'search');
      const data = reply.data;
      if (!Array.isArray(data?.items) || !Number.isSafeInteger(data.total) || data.total < 0 ||
          typeof data.has_more !== 'boolean') throw new FeishuAfterSalesError('feishu_pagination_invalid');
      if (expectedTotal === undefined) expectedTotal = data.total;
      if (expectedTotal !== data.total) throw new FeishuAfterSalesError('feishu_pagination_changed', { retryable: true });
      for (const record of data.items) {
        if (!record?.record_id || !record.fields || seenRecords.has(record.record_id)) {
          throw new FeishuAfterSalesError('feishu_pagination_record_invalid');
        }
        seenRecords.add(record.record_id);
        records.push(record);
      }
      if (!data.has_more) break;
      pageToken = data.page_token;
      if (!pageToken || seenTokens.has(pageToken) || data.items.length === 0) {
        throw new FeishuAfterSalesError('feishu_pagination_invalid');
      }
      seenTokens.add(pageToken);
    }
    if (records.length !== expectedTotal) throw new FeishuAfterSalesError('feishu_pagination_incomplete', { retryable: true });
    return records;
  }

  async function recordRequest(table, id, method, fields, clientToken) {
    if (clientToken !== undefined && !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(clientToken)) {
      throw new FeishuAfterSalesError('feishu_client_token_invalid');
    }
    const suffix = id ? '/' + encodeURIComponent(id) : '';
    const params = clientToken ? '?' + new URLSearchParams({ client_token: clientToken }) : '';
    const mutation = method !== 'GET';
    const response = await authorized(recordsUrl(table) + suffix + params, method,
      mutation ? { fields } : undefined, method.toLowerCase(), mutation);
    const record = response.data?.record;
    if (!record?.record_id || !record.fields || (id && record.record_id !== id)) {
      throw new FeishuAfterSalesError('feishu_record_response_invalid', { retryable: true, outcomeUnknown: mutation });
    }
    return record;
  }

  return {
    searchMainOrder: order => search(mainTableId, mainFields, '订单编号', 'is', order),
    async getMain(id) {
      const records = await search(mainTableId, mainFields, 'ID', 'is', id);
      if (records.length === 0) return null;
      if (records.length !== 1 || records[0].record_id !== id) {
        throw new FeishuAfterSalesError('feishu_main_identity_invalid');
      }
      return records[0];
    },
    createMain: (fields, token) => recordRequest(mainTableId, null, 'POST', fields, token),
    updateMain: (id, fields) => recordRequest(mainTableId, id, 'PUT', fields),
    searchChildrenById: id => search(childTableId, childFields, 'ID号', 'is', id),
    searchChildrenByTracking: tracking => search(childTableId, childFields, '转单号', 'is', tracking),
    createChild: (fields, token) => recordRequest(childTableId, null, 'POST', fields, token),
    updateChild: (id, fields) => recordRequest(childTableId, id, 'PUT', fields),
    async listChildOrderNumbersByPrefix(prefix) {
      const records = await search(childTableId, childFields, '下单单号', 'contains', prefix);
      return records.filter(record => readFeishuValue(record.fields['下单单号'])?.startsWith(prefix));
    },
  };
}

module.exports = { createFeishuAfterSalesClient, readFeishuValue, FeishuAfterSalesError };
