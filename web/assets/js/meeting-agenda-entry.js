(function () {
    'use strict';
    const details = document.getElementById('meetingAgenda');
    if (!details) return;
    const frame = details.querySelector('iframe');
    function send(data) {
        // The frame has an opaque origin; the target window is the fixed sandboxed child.
        frame?.contentWindow?.postMessage(data, '*');
    }
    function syncTheme() {
        send({ type: 'kunyu-agenda-theme', theme: document.documentElement.dataset.theme });
    }
    details.addEventListener('toggle', () => {
        if (details.open) syncTheme();
        else send({ type: 'kunyu-agenda-pause' });
    });
    frame?.addEventListener('load', syncTheme);
    new MutationObserver(syncTheme).observe(document.documentElement, {
        attributes: true, attributeFilter: ['data-theme']
    });
}());
