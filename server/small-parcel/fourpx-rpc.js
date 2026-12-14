const { createHash } = require('node:crypto');

function createFourPxRpc({
  appKey, appSecret, accessToken, sandbox = false, timeoutMs = 15000, fetchImpl = globalThis.fetch,
}) {
  const key = appKey?.trim();
  const secret = appSecret?.trim();
  if (!key || !secret) throw new TypeError('递四方需要配置 App Key 和 App Secret');
  const gateway = sandbox ? 'https://open-test.4px.com' : 'https://open.4px.com';

  return async function call(method, version, request) {
    const body = JSON.stringify(request);
    const endpoint = new URL('/router/api/service', gateway);
    const params = endpoint.searchParams;
    params.set('app_key', key);
    params.set('format', 'json');
    params.set('method', method);
    params.set('timestamp', String(Date.now()));
    params.set('v', version);
    params.sort();
    // The OAuth token is added after signing the public parameters and the exact body.
    const source = [...params].map(([name, value]) => name + value).join('') + body + secret;
    params.set('sign', createHash('md5').update(source).digest('hex'));
    if (accessToken) params.set('access_token', accessToken.trim());
    let response;
    try {
      response = await fetchImpl(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body,
        redirect: 'error',
        signal: AbortSignal.timeout(timeoutMs),
      });
    } catch {
      throw Object.assign(new Error('无法连接递四方 API'), { stage: 'transport' });
    }
    const payload = await response.json().catch(() => null);
    if (!response.ok || String(payload?.result) !== '1') {
      const errors = Array.isArray(payload?.errors) ? payload.errors : [payload?.errors];
      const error = new Error(response.ok ? '递四方 API 未执行成功' : `递四方 API HTTP ${response.status}`);
      error.stage = !response.ok ? 'http' : String(payload?.result) === '0' ? 'rejected' : 'response';
      error.codes = [payload?.code, ...errors.map((item) => item?.error_code ?? item?.code)]
        .filter((code) => typeof code === 'string' && /^[A-Z0-9_]{1,32}$/.test(code));
      throw error;
    }
    const { data } = payload;
    if (typeof data === 'string' && /^(?:\[|\{|null$)/.test(data.trim())) return JSON.parse(data);
    return data;
  };
}

module.exports = { createFourPxRpc };
