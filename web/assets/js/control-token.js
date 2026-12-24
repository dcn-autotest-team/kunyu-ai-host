/* 控制/管理面令牌自动注入。
 *
 * 服务端 server/auth_middleware.py 在配置了 KUNYU_CONTROL_TOKEN 时会要求
 * 除公开白名单外的同源请求带令牌。为避免在几十个 fetch 调用点逐个改，
 * 这里统一给受保护前缀请求补上 `X-Control-Token`（来自
 * localStorage.kunyu_control_token_v1 或 URL 的 ?token/control_token）。
 *
 * 读取 URL 令牌后会立刻用 history.replaceState 剥离明文查询参数，并允许
 * 新 URL 令牌覆盖本地旧值（轮换）；请求返回 401 时清掉本地令牌，避免被
 * 投毒/过期令牌永久锁死。
 *
 * 未配置令牌时（150 现状）localStorage 为空、URL 无 token → 不附加任何头，
 * 完全是 no-op，不会改变现有行为。
 */
(function () {
  'use strict';
  var KEY = 'kunyu_control_token_v1';
  // 与 server/auth_middleware.py 的 PROTECTED_* 对齐。
  var PREFIXES = ['/api/', '/api/host/', '/api/admin/', '/api/show/', '/api/programme',
                  '/v1/audio/', '/record/'];
  var EXACT = ['/human', '/humanaudio', '/interrupt_talk', '/set_audiotype',
               '/record', '/is_speaking', '/offer', '/whep', '/sse'];

  function storedToken() {
    try { return (localStorage.getItem(KEY) || '').trim(); } catch (e) { return ''; }
  }

  function urlToken() {
    try {
      var q = new URLSearchParams(location.search);
      return (q.get('token') || q.get('control_token') || '').trim();
    } catch (e) { return ''; }
  }

  function stripUrlToken() {
    try {
      if (typeof history === 'undefined' || typeof history.replaceState !== 'function') return;
      var u = new URL(location.href);
      var changed = false;
      var names = ['token', 'control_token'];
      for (var i = 0; i < names.length; i++) {
        if (u.searchParams.has(names[i])) {
          u.searchParams.delete(names[i]);
          changed = true;
        }
      }
      if (!changed) return;
      history.replaceState(history.state, '', u.pathname + u.search + u.hash);
    } catch (e) { /* 地址栏无法改写时不影响鉴权 */ }
  }

  function adoptUrlToken() {
    var fromUrl = urlToken();
    if (!fromUrl) return '';
    // URL 中显式携带的令牌优先于本地旧值：轮换后旧书签/旧 token 不能锁死新令牌。
    try { localStorage.setItem(KEY, fromUrl); } catch (e) { /* 隐私模式 */ }
    stripUrlToken();
    return fromUrl;
  }

  // 脚本加载即处理 URL 令牌，避免明文长期滞留在地址栏与浏览历史。
  adoptUrlToken();

  function currentToken() {
    var fromUrl = adoptUrlToken();
    return fromUrl || storedToken();
  }

  function clearStoredToken(sent) {
    try {
      // 只清掉这次请求实际用过的入毒/过期令牌；期间若已被新令牌覆盖则保留。
      if (!sent || storedToken() === sent) localStorage.removeItem(KEY);
    } catch (e) { /* ignore */ }
  }

  function isProtected(url) {
    try {
      var u = new URL(url, location.href);
      if (u.origin !== location.origin) return false;
      var p = u.pathname;
      for (var i = 0; i < PREFIXES.length; i++) {
        if (p.indexOf(PREFIXES[i]) === 0) return true;
      }
      for (var j = 0; j < EXACT.length; j++) {
        if (p === EXACT[j]) return true;
      }
      return false;
    } catch (e) { return false; }
  }

  function withToken(url, opts, requestHeaders) {
    if (!isProtected(url)) return opts;
    var token = currentToken();
    if (!token) return opts;
    var next = Object.assign({}, opts || {});
    // Request 对象自带的 headers 必须保留；init.headers 覆盖同名项，但已有
    // X-Control-Token 不被本地值覆盖。
    var headers = new Headers(requestHeaders || {});
    if (next.headers) {
      new Headers(next.headers).forEach(function (value, key) {
        headers.set(key, value);
      });
    }
    if (!headers.has('X-Control-Token')) headers.set('X-Control-Token', token);
    next.headers = headers;
    return next;
  }

  function describeInput(input) {
    if (typeof input === 'string') return { url: input, headers: null };
    try {
      if (typeof URL !== 'undefined' && input instanceof URL) {
        return { url: input.href, headers: null };
      }
    } catch (e) { /* ignore */ }
    if (input && typeof input === 'object') {
      var url = input.url || (typeof input.href === 'string' ? input.href : '');
      var headers = null;
      try {
        if (typeof Request !== 'undefined' && input instanceof Request) headers = input.headers;
        else if (input.headers) headers = input.headers;
      } catch (e) { headers = null; }
      return { url: String(url || ''), headers: headers };
    }
    return { url: '', headers: null };
  }

  var realFetch = window.fetch ? window.fetch.bind(window) : null;
  if (realFetch) {
    window.fetch = function (input, init) {
      try {
        var info = describeInput(input);
        if (info.url) {
          var next = withToken(info.url, init, info.headers);
          if (next !== init) {
            var sent = '';
            try {
              sent = (next.headers && next.headers.get('X-Control-Token')) || '';
            } catch (e) { sent = ''; }
            var pending = realFetch(input, next);
            if (sent && pending && typeof pending.then === 'function') {
              return pending.then(function (response) {
                if (response && response.status === 401) clearStoredToken(sent);
                return response;
              });
            }
            return pending;
          }
        }
      } catch (e) { /* 非字符串输入原样透传 */ }
      return realFetch(input, init);
    };
  }

  // 暴露给页面：WS/EventSource 等无法设 header 的场景可用 ?token=。
  window.KunyuControlToken = { get: currentToken, isProtected: isProtected };
})();
