const ORIGIN = 'https://clearcut-cjt5.onrender.com';
const STATS_ORIGIN = 'https://stats.clifan.com';
const CACHE_VERSION = 'v8';
const PROXY_TIMEOUT_MS = 3500;
const OP_TIMEOUT_MS = 2500;

const CACHEABLE_HOSTS = new Set([
  'clearcut.clifan.com',
  'freshpowder.clifan.com',
  'bigring.clifan.com',
  'benchdrop.clifan.com',
  'tideline.clifan.com',
  'highline.clifan.com',
]);

function isExcludedPath(pathname) {
  return (
    pathname === '/healthz' ||
    pathname === '/go' ||
    pathname.startsWith('/_t/') ||
    pathname.startsWith('/admin') ||
    pathname.startsWith('/invite') ||
    pathname.startsWith('/api/') ||
    pathname.startsWith('/alerts/remove') ||
    pathname.startsWith('/alerts/unsubscribe')
  );
}

function hasSessionCookie(request) {
  const cookie = request.headers.get('cookie') || '';
  return cookie.includes('snow_deals_session=') || cookie.includes('admin_session=');
}

function makeCacheKey(url, request) {
  const keyUrl = new URL(url.toString());
  keyUrl.searchParams.set('__cc_edge_v', CACHE_VERSION);
  if (request.headers.get('hx-request') === 'true') {
    keyUrl.searchParams.set('__cc_hx', '1');
  }
  return new Request(keyUrl.toString(), { method: 'GET' });
}

export async function proxyTelemetry(request, url, env = {}) {
  const origin = (env?.METRICS_COLLECTOR_URL || STATS_ORIGIN).replace(/\/+$/, '');
  const isScript = url.pathname === '/_t/script.js';
  const isEvent = url.pathname === '/_t/event';
  if (!isScript && !isEvent) return null;

  if (isEvent && request.method === 'OPTIONS') {
    return new Response(null, { status: 204 });
  }
  if (isScript && request.method !== 'GET' && request.method !== 'HEAD') {
    return new Response('Method Not Allowed', { status: 405 });
  }
  if (isEvent && request.method !== 'POST') {
    return new Response('Method Not Allowed', { status: 405 });
  }

  const targetUrl = isScript ? `${origin}/script.js` : `${origin}/api/event`;
  const headers = new Headers();
  const ua = request.headers.get('user-agent');
  if (ua) headers.set('User-Agent', ua);
  const ip = request.headers.get('cf-connecting-ip') || request.headers.get('x-forwarded-for');
  if (ip) headers.set('X-Forwarded-For', ip);
  headers.set('Origin', request.headers.get('origin') || `https://${url.hostname}`);
  if (isEvent) headers.set('Content-Type', 'application/json');

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), PROXY_TIMEOUT_MS);
  try {
    const upstream = await fetch(targetUrl, {
      method: request.method,
      headers,
      body: isEvent ? await request.text() : undefined,
      signal: controller.signal,
    });
    if (!upstream.ok) {
      return isScript
        ? new Response('/* telemetry paused */\n', {
            status: 200,
            headers: {
              'Content-Type': 'application/javascript; charset=utf-8',
              'Cache-Control': 'public, max-age=300',
              'X-Telemetry-Status': 'degraded',
            },
          })
        : new Response(null, { status: 204, headers: { 'X-Telemetry-Status': 'degraded' } });
    }
    const respHeaders = new Headers();
    if (isScript) {
      respHeaders.set('Content-Type', 'application/javascript; charset=utf-8');
      respHeaders.set('Cache-Control', 'public, max-age=1800, s-maxage=3600');
    } else {
      respHeaders.set('Content-Type', 'application/json; charset=utf-8');
      respHeaders.set('Cache-Control', 'no-store');
    }
    return new Response(request.method === 'HEAD' ? null : upstream.body, {
      status: upstream.status,
      headers: respHeaders,
    });
  } catch {
    return isScript
      ? new Response('/* telemetry unavailable */\n', {
          status: 200,
          headers: {
            'Content-Type': 'application/javascript; charset=utf-8',
            'Cache-Control': 'public, max-age=300',
            'X-Telemetry-Status': 'degraded',
          },
        })
      : new Response(null, { status: 204, headers: { 'X-Telemetry-Status': 'degraded' } });
  } finally {
    clearTimeout(timer);
  }
}

export function emitEdgeOp(record, env, ctx) {
  const token = env?.METRICS_INGEST_TOKEN;
  if (!token) return;
  const origin = (env?.METRICS_COLLECTOR_URL || STATS_ORIGIN).replace(/\/+$/, '');
  const task = (async () => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), OP_TIMEOUT_MS);
    try {
      await fetch(`${origin}/api/op`, {
        method: 'POST',
        headers: new Headers({
          Authorization: `Bearer ${token}`,
          'Content-Type': 'application/json',
        }),
        body: JSON.stringify(record),
        signal: controller.signal,
      });
    } catch {
      // Never block deal pages or redirects on telemetry errors.
    } finally {
      clearTimeout(timer);
    }
  })();
  if (ctx && typeof ctx.waitUntil === 'function') {
    ctx.waitUntil(task);
  }
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const host = url.hostname.toLowerCase();
    if (!CACHEABLE_HOSTS.has(host)) {
      return new Response('Not Found', { status: 404 });
    }

    if (url.pathname === '/_t/script.js' || url.pathname === '/_t/event') {
      return proxyTelemetry(request, url, env);
    }

    const isCacheableMethod = request.method === 'GET' || request.method === 'HEAD';
    const isExcluded = isExcludedPath(url.pathname) || hasSessionCookie(request);
    const cache = caches.default;
    const cacheKey = makeCacheKey(url, request);

    if (isCacheableMethod && !isExcluded) {
      const cached = await cache.match(cacheKey);
      if (cached) {
        const hit = new Response(request.method === 'HEAD' ? null : cached.body, cached);
        hit.headers.set('X-Clearcut-Edge-Cache', 'HIT');
        return hit;
      }
    }

    const t0 = Date.now();
    const upstreamUrl = `${ORIGIN}${url.pathname}${url.search}`;
    const upstreamHeaders = new Headers(request.headers);
    upstreamHeaders.set('X-Forwarded-Host', host);
    upstreamHeaders.set('X-Forwarded-Proto', 'https');
    upstreamHeaders.delete('host');

    const upstream = await fetch(upstreamUrl, {
      method: request.method,
      headers: upstreamHeaders,
      body: isCacheableMethod ? undefined : request.body,
      redirect: 'manual',
    });
    const durationMs = Date.now() - t0;

    if (url.pathname === '/go') {
      emitEdgeOp(
        {
          project: 'clearcut',
          surface: 'edge',
          action: 'deal_outbound',
          clientName: host,
          ok: upstream.status >= 200 && upstream.status < 400,
          statusCode: upstream.status,
          errorCode: upstream.status >= 400 ? `http_${upstream.status}` : null,
          durationMs,
          meta: { host },
        },
        env,
        ctx,
      );
    } else if (url.pathname === '/healthz' || upstream.status >= 500) {
      emitEdgeOp(
        {
          project: 'clearcut',
          surface: 'edge',
          action: url.pathname === '/healthz' ? 'healthz' : 'origin_request',
          clientName: host,
          ok: upstream.status < 500,
          statusCode: upstream.status,
          errorCode: upstream.status >= 500 ? `http_${upstream.status}` : null,
          durationMs,
          meta: { host, path: url.pathname.slice(0, 64) },
        },
        env,
        ctx,
      );
    }

    const respHeaders = new Headers(upstream.headers);
    const cdnCC = respHeaders.get('cdn-cache-control') || '';
    const cc = (respHeaders.get('cache-control') || '').toLowerCase();
    const shouldCache =
      request.method === 'GET' &&
      !isExcluded &&
      upstream.status === 200 &&
      !respHeaders.has('set-cookie') &&
      !cc.includes('no-store') &&
      !cc.includes('private') &&
      (cdnCC.includes('s-maxage') ||
        url.pathname.startsWith('/static/') ||
        url.pathname.startsWith('/portal-static/') ||
        url.pathname.startsWith('/brand/') ||
        url.pathname.startsWith('/feeds/'));

    if (shouldCache && !respHeaders.has('cache-control')) {
      respHeaders.set('Cache-Control', 'public, max-age=300, s-maxage=86400, stale-while-revalidate=3600');
    }
    respHeaders.set('X-Clearcut-Edge-Cache', shouldCache ? 'MISS' : 'BYPASS');

    const response = new Response(request.method === 'HEAD' ? null : upstream.body, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: respHeaders,
    });

    if (shouldCache) {
      ctx.waitUntil(cache.put(cacheKey, response.clone()));
    }

    return response;
  },
};
