(function () {
    'use strict';
    const details = document.getElementById('meetingAgenda');
    if (!details) return;
    const frame = details.querySelector('iframe');
    if (new URLSearchParams(location.search).get('agenda') === 'handoff' && frame) {
        const notice = details.querySelector('.agenda-entry-body p');
        try {
            const plan = sessionStorage.getItem('kunyu.console.agenda');
            if (!plan) throw Error('本标签页没有待交接的节目单。');
            // Keep the offline child sandboxed. A fragment never travels in an HTTP request.
            frame.src = './meeting-agenda.html?embedded=1#plan=' + encodeURIComponent(plan);
            notice.textContent = '交接的运行单 · 仅供核对和彩排，不会自动开播。';
        } catch (err) { notice.textContent = '未载入交接节目单：' + err.message; }
        details.open = true;
    }
    function send(data) {
        // The frame has an opaque origin; the target window is the fixed sandboxed child.
        frame?.contentWindow?.postMessage(data, '*');
    }
    function syncTheme() {
        send({ type: 'kunyu-agenda-theme', theme: document.documentElement.dataset.theme });
    }
    function applyHeight(px) {
        if (!frame || typeof px !== 'number' || !isFinite(px)) return;
        frame.style.height = Math.max(320, Math.min(1200, Math.round(px))) + 'px';
    }
    window.addEventListener('message', event => {
        if (!frame || event.source !== frame.contentWindow || !event.data) return;
        if (event.data.type === 'kunyu-agenda-height') applyHeight(event.data.height);
    });
    details.addEventListener('toggle', () => {
        if (details.open) syncTheme();
        else send({ type: 'kunyu-agenda-pause' });
    });
    frame?.addEventListener('load', syncTheme);
    new MutationObserver(syncTheme).observe(document.documentElement, {
        attributes: true, attributeFilter: ['data-theme']
    });
}());
