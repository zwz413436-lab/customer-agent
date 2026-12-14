function createQuoteClient({ url, token, timeoutMs = 10000, fetchImpl = globalThis.fetch }) {
  const endpoint = new URL(url);
  if (!['http:', 'https:'].includes(endpoint.protocol) || endpoint.username || endpoint.password) {
    throw new TypeError('报价地址须为 HTTP 或 HTTPS URL，账号信息单独配置');
  }
  const headers = { 'Content-Type': 'application/json', Accept: 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;

  return async function fetchQuotes(shipment) {
    const response = await fetchImpl(endpoint, {
      method: 'POST',
      headers,
      body: JSON.stringify(shipment),
      redirect: 'error',
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!response.ok) throw new Error(`报价 API HTTP ${response.status}`);
    const data = await response.json();
    if (!Array.isArray(data?.quotes)) throw new TypeError('报价格式需包含 quotes 数组');
    return data.quotes;
  };
}

module.exports = { createQuoteClient };
