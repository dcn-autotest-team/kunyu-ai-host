/* ============================================================
 * 鲲语 · 统一主题切换
 * - 默认深色（与主页演播室一致），可一键切到浅色
 * - 选择写入 localStorage(kunyu_theme)，所有页面共用，刷新/跳页保持
 * - 顶栏自动注入切换按钮；找不到顶栏时浮动在右上角
 * - 只改配色，不改业务状态、接口与按钮行为
 * ============================================================ */
(function () {
    'use strict';

    var KEY = 'kunyu_theme';
    var DEFAULT_THEME = 'dark';
    var VALID = { dark: true, light: true };
    var root = document.documentElement;

    function coerce(theme) {
        if (theme === 'minimal') return 'light'; /* 兼容旧 manage 三主题链接/存储 */
        return VALID[theme] ? theme : null;
    }

    function normalize(theme) {
        return coerce(theme) || DEFAULT_THEME;
    }

    function readUrlTheme() {
        try {
            var value = new URLSearchParams(window.location.search).get('theme');
            return coerce(value);
        } catch (e) {
            return null;
        }
    }

    function readStoredTheme() {
        try {
            var value = localStorage.getItem(KEY);
            return coerce(value);
        } catch (e) {
            return null;
        }
    }

    function currentTheme() {
        return normalize(root.getAttribute('data-theme'));
    }

    function writeStoredTheme(theme) {
        try { localStorage.setItem(KEY, theme); } catch (e) { /* 隐私模式忽略 */ }
    }

    function swapLogos(theme) {
        var areas = 'header, footer, .navbar';
        var selector = areas.split(',').map(function (area) {
            return area.trim() + ' img[src*="kutai-logo"]';
        }).join(',');
        var images = document.querySelectorAll(selector);
        for (var i = 0; i < images.length; i++) {
            var img = images[i];
            /* 页面显式指定“固定 Logo + 自行处理深色”时不再自动换图（如舞台页） */
            if (img.hasAttribute('data-logo-fixed')) continue;
            var target = theme === 'dark' ? '/assets/kutai-logo-white.png' : '/assets/kutai-logo.png';
            if (img.getAttribute('src') !== target) img.setAttribute('src', target);
        }
    }

    function updateMeta(theme) {
        var color = theme === 'dark' ? '#08090C' : '#FAFAFA';
        var meta = document.querySelector('meta[name="theme-color"]');
        if (!meta) {
            meta = document.createElement('meta');
            meta.setAttribute('name', 'theme-color');
            document.head.appendChild(meta);
        }
        meta.setAttribute('content', color);
    }

    function apply(theme, options) {
        theme = normalize(theme);
        root.setAttribute('data-theme', theme);
        root.style.colorScheme = theme;
        swapLogos(theme);
        updateMeta(theme);
        updateButton(theme);
        if (!(options && options.silent)) {
            try {
                document.dispatchEvent(new CustomEvent('kunyu:themechange', { detail: { theme: theme } }));
            } catch (e) {
                var evt = document.createEvent('CustomEvent');
                evt.initCustomEvent('kunyu:themechange', false, false, { theme: theme });
                document.dispatchEvent(evt);
            }
            if (typeof window.onKunyuThemeChange === 'function') {
                try { window.onKunyuThemeChange(theme); } catch (e) { /* 页面回调失败不影响主题 */ }
            }
        }
    }

    function set(theme, options) {
        theme = normalize(theme);
        writeStoredTheme(theme);
        apply(theme, options);
    }

    function toggle() {
        set(currentTheme() === 'dark' ? 'light' : 'dark');
    }

    function buttonMarkup(theme) {
        var glyph = theme === 'dark'
            ? '<circle cx="12" cy="12" r="4" fill="currentColor" fill-opacity=".16"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>'
            : '<path d="M14 3.5a8.5 8.5 0 1 0 6.5 12A7.5 7.5 0 0 1 14 3.5Z" fill="currentColor" fill-opacity=".12"/><path d="m18.5 3 .8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8Z" fill="currentColor" stroke="none"/>';
        return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + glyph + '</svg>';
    }

    function updateButton(theme) {
        var btn = document.getElementById('kunyuThemeToggle');
        if (!btn) return;
        btn.innerHTML = buttonMarkup(theme);
        btn.setAttribute('aria-label', theme === 'dark' ? '切换到浅色模式' : '切换到深色模式');
        btn.setAttribute('title', theme === 'dark' ? '切换到浅色模式' : '切换到深色模式');
        btn.setAttribute('data-current-theme', theme);
    }

    function makeButton(theme) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.id = 'kunyuThemeToggle';
        btn.className = 'kunyu-theme-toggle';
        btn.innerHTML = buttonMarkup(theme);
        btn.setAttribute('aria-label', theme === 'dark' ? '切换到浅色模式' : '切换到深色模式');
        btn.setAttribute('title', theme === 'dark' ? '切换到浅色模式' : '切换到深色模式');
        btn.setAttribute('data-current-theme', theme);
        btn.addEventListener('click', toggle);
        return btn;
    }

    function injectButton() {
        if (document.getElementById('kunyuThemeToggle')) return;
        /* 跳转占位页不注入按钮，避免闪烁 */
        var refresh = document.querySelector('meta[http-equiv="refresh"]');
        if (refresh) return;

        var theme = currentTheme();
        var btn = makeButton(theme);
        var placed = false;

        function place(selector, beforeSelector) {
            var host = document.querySelector(selector);
            if (!host || placed) return;
            var before = beforeSelector ? host.querySelector(beforeSelector) : null;
            if (before) host.insertBefore(btn, before);
            else host.appendChild(btn);
            placed = true;
        }

        /* 按页面顶栏结构依次尝试 */
        place('.header-inner');
        place('.kt-header-actions');
        place('.kt-page-header-inner');
        place('.page-header-inner');
        place('.docs-header-inner');
        place('.navbar .container-fluid');
        place('.navbar .container');
        place('header .container-fluid');
        place('header .container');

        if (!placed) {
            var header = document.querySelector('header');
            if (header) { header.appendChild(btn); placed = true; }
        }
        if (!placed) {
            btn.classList.add('is-floating');
            document.body.appendChild(btn);
        }
    }

    function init() {
        /* 防止页面自带脚本或 ?theme= 覆盖：DOM 就绪后再次对齐 */
        var urlTheme = readUrlTheme();
        if (urlTheme) apply(urlTheme);
        else apply(currentTheme());

        if (document.body) injectButton();
        else document.addEventListener('DOMContentLoaded', injectButton);

        /* #235 新手引导：纯增量、失败安全。仅步骤页加载；脚本成功后才挂入口。 */
        loadOnboarding();
        loadCommandPalette();

        /* 跨标签页 / 跨页面实时同步 */
        window.addEventListener('storage', function (event) {
            if (event.key === KEY && VALID[event.newValue]) apply(event.newValue);
        });
        window.addEventListener('pageshow', function () {
            var stored = readStoredTheme();
            if (stored && stored !== currentTheme() && !readUrlTheme()) apply(stored);
        });

        /* 页面某些脚本会用旧 key 初始化，延迟再对齐一次 */
        window.setTimeout(function () {
            var urlTheme = readUrlTheme();
            if (urlTheme) return;
            var stored = readStoredTheme();
            if (stored && stored !== currentTheme()) apply(stored);
            else if (!root.getAttribute('data-theme')) apply(DEFAULT_THEME);
        }, 0);
    }

    var KON_PAGES = ['index.html', 'kickoff.html', 'meeting-agenda.html',
        'console-next.html', 'host.html', 'minutes.html'];

    function loadOnboarding() {
        try {
            var page = location.pathname.split('/').pop() || 'index.html';
            var params = new URLSearchParams(location.search);
            if (KON_PAGES.indexOf(page) < 0 || window.self !== window.top ||
                params.has('director_screen') || params.get('program_output') === '1') return;
            if (document.querySelector('meta[http-equiv="refresh"]')) return;
            if (!document.querySelector('link[data-kon-css]')) {
                var css = document.createElement('link');
                css.rel = 'stylesheet';
                css.href = '/assets/onboarding.css?v=20261217-guide-trial';
                css.setAttribute('data-kon-css', '1');
                css.onload = loadOnboarding;
                (document.head || document.documentElement).appendChild(css);
                return; // 样式失败时不能挂载未定位的遮罩或入口
            }
            if (document.querySelector('script[data-kon-js]')) return;
            var script = document.createElement('script');
            script.src = '/assets/js/onboarding.js?v=20261217-guide-trial';
            script.defer = true;
            script.setAttribute('data-kon-js', '1');
            script.onload = function () {
                try {
                    if (window.KunyuOnboarding && window.KunyuOnboarding.mountLauncher) {
                        window.KunyuOnboarding.mountLauncher();
                    }
                } catch (e) { /* 没有入口 */ }
            };
            script.onerror = function () { /* 404/加载失败：页面行为不变 */ };
            (document.head || document.documentElement).appendChild(script);
        } catch (e) { /* 失败安全 */ }
    }

    /* #322 全站命令面板：只在共享壳页加载；样式/脚本失败时页面行为不变。 */
    function loadCommandPalette() {
        try {
            if (window.KunyuCommandPalette || window.self !== window.top) return;
            var params = new URLSearchParams(location.search);
            if (params.get('director_screen') === '1' || params.get('program_output') === '1') return;
            if (document.querySelector('meta[http-equiv="refresh"]')) return;
            if (!document.querySelector('link[data-kcmd-css]')) {
                var css = document.createElement('link');
                css.rel = 'stylesheet';
                css.href = '/assets/command-palette.css?v=20261215';
                css.setAttribute('data-kcmd-css', '1');
                css.onload = loadCommandPalette;
                (document.head || document.documentElement).appendChild(css);
                return; // 样式失败时不再加载脚本，页面保持原样
            }
            if (document.querySelector('script[data-kcmd-js]')) return;
            var script = document.createElement('script');
            script.src = '/assets/js/command-palette.js?v=20261215';
            script.defer = true;
            script.setAttribute('data-kcmd-js', '1');
            script.onerror = function () { /* 404/加载失败：页面行为不变 */ };
            (document.head || document.documentElement).appendChild(script);
        } catch (e) { /* 失败安全 */ }
    }

    /* ---- 立即执行：在首屏绘制前确定主题 ---- */
    var initial = readUrlTheme() || readStoredTheme() || DEFAULT_THEME;
    root.setAttribute('data-theme', normalize(initial));
    root.style.colorScheme = normalize(initial);

    window.KunyuTheme = {
        KEY: KEY,
        get: currentTheme,
        set: set,
        toggle: toggle,
        apply: apply
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
