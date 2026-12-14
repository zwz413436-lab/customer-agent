const { execFile } = require('node:child_process');

// This fallback is deliberately unavailable to order creation, refunds or other writes.
const READ_PATHS = new Map([
  ['/api/auth-server/oauth/access-token', 'POST'],
  ['/erp/sc/data/mws/orderDetail', 'POST'],
  ['/order/amzod/api/orderDetails/productInformation', 'POST'],
  ['/order/amzod/api/orderDetails/logisticsInformation', 'POST'],
  ['/erp/sc/data/seller/lists', 'GET'],
  ['/cepfPlatformOrder/open-api/newPlatformOrder/list', 'POST'],
]);
const CONNECTION_ERRORS = new Set([
  'UND_ERR_CONNECT_TIMEOUT', 'UND_ERR_SOCKET', 'ECONNRESET', 'ECONNREFUSED',
  'ENOTFOUND', 'EAI_AGAIN', 'ETIMEDOUT', 'ENETUNREACH', 'EHOSTUNREACH',
]);

// URLs, credentials and request bodies travel only through stdin. Never forward
// redirected authentication requests to another host or print Python exceptions.
const PYTHON_READ = String.raw`
import base64,json,sys,urllib.request,urllib.error
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        return None
try:
    data=json.load(sys.stdin)
    method=data['method']
    request=urllib.request.Request(data['url'],data=None if method=='GET' else data['body'].encode('utf-8'),headers=data['headers'],method=method)
    opener=urllib.request.build_opener(NoRedirect)
    try:
        response=opener.open(request,timeout=15)
    except urllib.error.HTTPError as error:
        response=error
    with response:
        body=response.read(16*1024*1024+1)
        if len(body)>16*1024*1024:
            raise ValueError('response too large')
        print(json.dumps({'status':response.code,'headers':dict(response.headers.items()),'body':base64.b64encode(body).decode('ascii')}))
except Exception:
    print(json.dumps({'error':'lingxing_read_transport_failed'}))
`;

function fallbackAllowed(url, options, error) {
  let endpoint;
  try { endpoint = new URL(url); } catch { return false; }
  return endpoint.origin === 'https://openapi.lingxing.com'
    && !endpoint.username && !endpoint.password
    && READ_PATHS.get(endpoint.pathname) === String(options.method || 'GET').toUpperCase()
    && !options.signal?.aborted
    && error?.name !== 'AbortError'
    && (CONNECTION_ERRORS.has(error?.cause?.code) || CONNECTION_ERRORS.has(error?.code));
}

function createReadFetch({ fetchImpl = (...args) => global.fetch(...args), execFileImpl = execFile } = {}) {
  return async function readFetch(url, options = {}) {
    try {
      return await fetchImpl(url, options);
    } catch (error) {
      if (!fallbackAllowed(url, options, error)) throw error;
      if (options.body != null && typeof options.body !== 'string' && !(options.body instanceof URLSearchParams)) throw error;
      const request = JSON.stringify({
        url: String(url),
        method: String(options.method || 'GET').toUpperCase(),
        headers: Object.fromEntries(new Headers(options.headers).entries()),
        body: String(options.body ?? ''),
      });
      return new Promise((resolve, reject) => {
        const fail = error => {
          const timedOut = options.signal?.aborted || ['AbortError', 'TimeoutError'].includes(error?.name) ||
            ['ABORT_ERR', 'ETIMEDOUT'].includes(error?.code) || (error?.killed && error?.signal === 'SIGTERM');
          reject(Object.assign(new Error('lingxing_read_transport_failed'), timedOut ? {code: 'ETIMEDOUT'} : {}));
        };
        let child;
        try {
          child = execFileImpl('python', ['-c', PYTHON_READ], {
            encoding: 'utf8', windowsHide: true, shell: false,
            timeout: 20000, maxBuffer: 24 * 1024 * 1024, signal: options.signal,
          }, (executionError, stdout) => {
            if (executionError) return fail(executionError);
            try {
              const result = JSON.parse(stdout);
              if (result.error || !Number.isInteger(result.status) || result.status < 200 || result.status > 599 || typeof result.body !== 'string') return fail();
              const emptyBody = [204, 205, 304].includes(result.status);
              resolve(new Response(emptyBody ? null : Buffer.from(result.body, 'base64'), { status: result.status, headers: result.headers }));
            } catch { fail(); }
          });
          child.stdin.on('error', fail);
          child.stdin.end(request);
        } catch (error) { fail(error); }
      });
    }
  };
}

module.exports = { readFetch: createReadFetch(), createReadFetch };
