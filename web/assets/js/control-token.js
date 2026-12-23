/* 控制/管理面令牌自动注入。
 *
 * 服务端 server/auth_middleware.py 在配置了 KUNYU_CONTROL_TOKEN 时会要求
 * `/api/host/*` 与 `/api/admin/*` 带令牌。为避免在几十个 fetch 调用点逐个改，
 * 这里统一给同源的这些前缀请求补上 `X-Control-Token`（来自
 * localStorage.kunyu_control_token_v1 或 URL 的 ?token/control_token）。
 *
 * 未配置令牌时（150 现状）localStorage 为空、URL 无 token → 不附加任何头，
 * 完全是 no-op，不会改变现有行为。
 */
(function () {
  'use strict';
  var KEY = 'kunyu_control_token_v1';
  var PREFIXES = ['/api/host/', '/api/admin/'];

  function storedToken() {
    try { return (localStorage.getItem(KEY) || '').trim(); } catch (e) { return ''; }
  }

  function urlToken() {
    try {
      var q = new URLSearchParams(location.search);
      return (q.get('token') || q.get('control_token') || '').trim();
    } catch (e) { return ''; }
  }

  function currentToken() {
    var stored = storedToken();
    var fromUrl = urlToken();
    if (fromUrl) {
      if (!stored) {
        // 首次通过 ?token= 打开且本地无令牌时才记住；已有令牌不被旧书签覆盖。
        try { localStorage.setItem(KEY, fromUrl); } catch (e) { /* 隐私模式 */ }
        return fromUrl;
      }
      return stored;
    }
    return stored;
  }

  function isProtected(url) {
    try {
      var u = new URL(url, location.href);
      if (u.origin !== location.origin) return false;
      var p = u.pathname;
      for (var i = 0; i < PREFIXES.length; i++) {
        if (p.indexOf(PREFIXES[i]) === 0) return true;
      }
      return false;
    } catch (e) { return false; }
  }

  function withToken(url, opts) {
    if (!isProtected(url)) return opts;
    var token = currentToken();
    if (!token) return opts;
    var next = Object.assign({}, opts || {});
    var headers = new Headers(next.headers || {});
    if (!headers.has('X-Control-Token')) headers.set('X-Control-Token', token);
    next.headers = headers;
    return next;
  }

  var realFetch = window.fetch ? window.fetch.bind(window) : null;
  if (realFetch) {
    window.fetch = function (input, init) {
      try {
        var url = (typeof input === 'string') ? input : (input && input.url);
        if (url) return realFetch(input, withToken(url, init));
      } catch (e) { /* 非字符串输入原样透传 */ }
      return realFetch(input, init);
    };
  }

  // 暴露给页面：WS/EventSource 等无法设 header 的场景可用 ?token=。
  window.KunyuControlToken = { get: currentToken, isProtected: isProtected };
})();
