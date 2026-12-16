/* #523：演示页 12px 字号下限。
 * 只把实际渲染小于 12px 的文本宿主抬到 12px，不动更大字号、不做全站放大。
 * 监听新增/变化的文本，覆盖事件日志等运行期内容。 */
(() => {
    'use strict';
    const MIN = 12;
    const SKIP = /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|META|LINK|IFRAME)$/;
    const seen = new WeakSet();

    function floorText(root) {
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        let node;
        while ((node = walker.nextNode())) {
            if (!node.nodeValue || !node.nodeValue.trim()) continue;
            const el = node.parentElement;
            if (!el || seen.has(el) || SKIP.test(el.tagName)) continue;
            const size = parseFloat(getComputedStyle(el).fontSize);
            if (!Number.isFinite(size) || size >= MIN) continue;
            seen.add(el);
            el.style.setProperty('font-size', MIN + 'px', 'important');
        }
        seen.clear();
    }

    function scan() {
        floorText(document.body || document.documentElement);
    }

    function boot() {
        scan();
        new MutationObserver(() => queueMicrotask(scan)).observe(document.body, {
            childList: true,
            characterData: true,
            subtree: true,
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot, { once: true });
    } else {
        boot();
    }
    window.__demoFontFloorScan = scan;
})();
