function resolveAgentProxyPath(method, requestUrl) {
  const url = requestUrl && requestUrl.startsWith('/') ? requestUrl : `/${requestUrl || ''}`;
  const pathname = url.split('?')[0];
  if (pathname === '/run' || pathname === '/run/batch' || pathname === '/health') return url;
  if (pathname === '/config' && String(method || '').toUpperCase() === 'GET') return url;
  return `/api/agent${url}`;
}

module.exports = { resolveAgentProxyPath };
