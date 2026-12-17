/* 首页「立即体验」菜单：路径前缀解析 + 内部入口策略（#353）。
 *
 * 页面里的菜单 href 一律写相对路径（./host.html）。这样根部署和任何反代
 * 前缀下都能落到同一站；公网 /kunyu/ 反代还会注入
 * `<meta name="kunyu-base-path" content="/kunyu">`，有它时再改写成站点根
 * 路径（和反代改写后的结果一致），没有它（根部署/未配置前缀）就保留相对
 * 路径。反代白名单漏掉某个页面时，相对路径也不依赖它。
 *
 * 内部入口（会前预检/运行单/会后复盘/运维速查）默认隐藏，只在显式内部
 * 信号下出现：`?internal=1`（本标签页内记住）或控制令牌。公网访客只有
 * Basic Auth，没有控制令牌，所以看不到内部工具。
 */
(function (root, build) {
  'use strict';
  var api = build();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.KunyuHomeNav = api;
}(globalThis, function () {
  'use strict';

  var STORAGE_KEY = 'kunyu.internal.tools.v1';
  var INTERNAL_ON = ['1', 'true', 'yes', 'on'];
  var INTERNAL_OFF = ['0', 'false', 'no', 'off'];
  var BASE_RE = /^\/(?:[A-Za-z0-9._~-]+(?:\/[A-Za-z0-9._~-]+)*)?\/?$/;

  // 反代注入的前缀（/kunyu、/a/b）；空串表示根部署或未配置前缀。
  function basePath(content) {
    var value = String(content == null ? '' : content).trim();
    if (!value || value.charAt(0) !== '/' || !BASE_RE.test(value)) return '';
    var segments = value.split('/').filter(Boolean);
    for (var i = 0; i < segments.length; i++) {
      if (segments[i] === '.' || segments[i] === '..') return '';
    }
    return value.replace(/\/+$/, '');
  }

  // 只把 "./xxx" 改写成 "<base>/xxx"；根绝对路径与原样 href 不动。
  function resolveHref(href, base) {
    if (!href || !base || !href.startsWith('./')) return href;
    return base + href.slice(1);
  }

  // 显式内部信号：?internal=0/1 优先，其次本标签页记住的标记，最后是控制令牌。
  function internalEnabled(opts) {
    opts = opts || {};
    var params = opts.params || new URLSearchParams(opts.search || '');
    var flag = String(params.get(opts.flagName || 'internal') || '').trim().toLowerCase();
    if (INTERNAL_ON.indexOf(flag) >= 0) return true;
    if (INTERNAL_OFF.indexOf(flag) >= 0) return false;
    if (opts.stored) return true;
    var tokens = opts.tokens || [];
    for (var i = 0; i < tokens.length; i++) {
      if (String(tokens[i] == null ? '' : tokens[i]).trim()) return true;
    }
    return false;
  }

  return Object.freeze({STORAGE_KEY, basePath, resolveHref, internalEnabled});
}));
