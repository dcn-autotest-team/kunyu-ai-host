/* 新手引导：编导台（console-next）简洁编导台内的 3 步就地提示（#235）。
 * 入口由 theme.js 在 onboarding.js 成功加载后挂到首页与编导台；本文件失败时页面无入口。
 * 首页点击入口只做一次性跳转：记录 sessionStorage 标记后进入 console-next 并自动开始 3 步引导；
 * 首页首访轻提示保留原有安全门禁。引导只在 console-next 页内高亮真实控件，不写业务状态、不阻塞播控。
 */
(function () {
    'use strict';
    var KEY = 'kunyu_onboarding_v2';
    var LEGACY_KEY = 'kunyu_onboarding_v1';
    var HANDOFF_KEY = 'kunyu_onboarding_start';
    var STEPS = [
        {sel: '#guideNext', title: '只需要按这个按钮',
         body: '开始会议和「下一步」都在这里，按它的提示点就行。'},
        {sel: '#guideDetails > summary', title: '更多操作',
         body: '需要改节目单或打开完整编导台时，才展开这里。'},
        {sel: '#guideStageLink', title: '直播大屏',
         body: '开会前点这里打开直播大屏；大屏就绪后再点「开始会议」。'}
    ];
    var index = 0, target = null, layer = null, hole = null, card = null;
    var launcher = null, prompt = null;
    var isOpen = false, checking = false;
    var STAGE_LAYERS = '#bigscreen, #guestStandby, #showBlackout, #showQaCard, #meetingPhaseOverlay, #stageDeckPage, #showLowerThird';
    var booted = false, generation = 0, promptTimer = 0, checkTimer = 0;

    function pageName() {
        var parts = location.pathname.split('/');
        return parts[parts.length - 1] || 'index.html';
    }
    function isConsole() {
        return pageName() === 'console-next.html';
    }
    function isHome() {
        return pageName() === 'index.html';
    }
    function isStageView() {
        try {
            if (document.body && document.body.classList.contains('stage-page')) return true;
            var params = new URLSearchParams(location.search);
            return ['show_control', 'rundown_id', 'viewer', 'role', 'director_screen', 'session']
                .some(function (key) { return params.has(key); });
        } catch (e) { return true; }
    }
    function openFromHome() {
        // 首页入口不查会议/大屏状态：只带一次性标记进入默认简洁编导台，由编导台消费后开始引导。
        try { sessionStorage.setItem(HANDOFF_KEY, '1'); } catch (e) {}
        try {
            var url = new URL('console-next.html', location.href);
            url.search = '?rehearsal=1&remote=1';
            url.hash = '';
            location.assign(url.href);
        } catch (e) {}
    }
    function takeStartRequest() {
        try {
            if (sessionStorage.getItem(HANDOFF_KEY) !== '1') return false;
            sessionStorage.removeItem(HANDOFF_KEY);
            return true;
        } catch (e) { return false; }
    }
    function stored(key) {
        try {
            var raw = localStorage.getItem(key);
            if (raw === null) return null;
            var state = JSON.parse(raw);
            if (state && typeof state === 'object' && !Array.isArray(state)) return state;
        } catch (e) {}
        return null;
    }
    function readState() {
        // v2 为准；v1 已完成/已提示的老用户不重复提示。手动入口不受影响。
        return stored(KEY) || stored(LEGACY_KEY) || {};
    }
    function writeState(patch) {
        try { localStorage.setItem(KEY, JSON.stringify(Object.assign(readState(), patch))); } catch (e) {}
    }
    function node(tag, cls, text) {
        var el = document.createElement(tag);
        if (cls) el.className = cls;
        if (text != null) el.textContent = text;
        return el;
    }
    function build() {
        if (layer) return;
        layer = node('div', 'kon-layer');
        layer.setAttribute('role', 'dialog');
        layer.setAttribute('aria-modal', 'true');
        layer.setAttribute('aria-label', '新手引导');
        hole = node('div', 'kon-hole');
        card = node('div', 'kon-card');
        layer.append(hole, card);
        document.body.append(layer);
    }
    function elementShown(el) {
        if (!el) return false;
        try {
            var style = window.getComputedStyle(el);
            if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
            var r = el.getBoundingClientRect();
            return r.width > 2 && r.height > 2;
        } catch (e) { return false; }
    }
    function anchorVisible(el) {
        if (!elementShown(el)) return false;
        try {
            var r = el.getBoundingClientRect();
            return r.bottom > 0 && r.right > 0 && r.top < window.innerHeight && r.left < window.innerWidth;
        } catch (e) { return false; }
    }
    function place() {
        if (!isOpen || !card) return;
        var r = anchorVisible(target) ? target.getBoundingClientRect() : null;
        if (card.classList) card.classList.toggle('kon-anchored', !!r);
        if (r) {
            hole.hidden = false;
            hole.style.left = Math.max(6, r.left - 6) + 'px';
            hole.style.top = Math.max(6, r.top - 6) + 'px';
            hole.style.width = Math.min(window.innerWidth - 12, r.width + 12) + 'px';
            hole.style.height = Math.min(window.innerHeight - 12, r.height + 12) + 'px';
            var cardW = card.offsetWidth || 320;
            var cardH = card.offsetHeight || 170;
            var gap = 14;
            var below = r.bottom + gap;
            var above = r.top - cardH - gap;
            var top = below + cardH <= window.innerHeight - 12 ? below
                : (above >= 12 ? above : Math.max(12, Math.min(window.innerHeight - cardH - 12, below)));
            var left = Math.max(12, Math.min(window.innerWidth - cardW - 12, r.left));
            card.style.left = left + 'px';
            card.style.top = top + 'px';
            card.style.transform = '';
        } else {
            // 锚点缺失或不可见（例如完整编导台、隐藏控件）：退到居中卡片，不挖孔。
            hole.hidden = true;
            card.style.left = '50%';
            card.style.top = '50%';
            card.style.transform = 'translate(-50%, -50%)';
        }
    }
    function render() {
        var step = STEPS[index];
        card.replaceChildren();
        card.append(node('h2', 'kon-title', step.title), node('p', 'kon-body', step.body));
        var last = index === STEPS.length - 1;
        var foot = node('div', 'kon-foot');
        foot.append(node('span', 'kon-progress', (index + 1) + ' / ' + STEPS.length));
        var skip = node('button', 'kon-btn kon-skip', '跳过');
        skip.type = 'button';
        skip.addEventListener('click', finish);
        foot.append(skip);
        var next = node('button', 'kon-btn kon-btn-primary kon-next', last ? '完成' : '下一步');
        next.type = 'button';
        next.addEventListener('click', goNext);
        foot.append(next);
        card.append(foot);
        isOpen = true;
        layer.hidden = false;
        hideEntry();
        target = document.querySelector(step.sel);
        if (target && elementShown(target)) {
            try { target.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'}); } catch (e) {}
        }
        place();
        next.focus({preventScroll: true});
    }
    function goNext() {
        if (index >= STEPS.length - 1) { finish(); return; }
        showStep(index + 1);
    }
    function finish() {
        writeState({done: true, step: index, prompted: true});
        close();
        if (launcher && !launcher.hidden) launcher.focus({preventScroll: true});
    }
    function close() {
        generation++;
        checking = false;
        clearTimeout(promptTimer);
        promptTimer = 0;
        clearTimeout(checkTimer);
        dismissPrompt();
        isOpen = false;
        if (layer) layer.hidden = true;
        showEntry();
    }
    function hideEntry() {
        if (launcher) launcher.hidden = true;
    }
    function showEntry() {
        if (launcher) {
            var compact = isConsole();
            launcher.hidden = false;
            launcher.textContent = compact ? '?' : '新手引导';
            launcher.title = compact ? '新手引导' : '';
            launcher.setAttribute('aria-label', '新手引导');
            if (launcher.classList) launcher.classList.toggle('kon-launcher-console', compact);
        }
    }
    function showStep(i) {
        dismissPrompt();
        build();
        index = i;
        render();
    }
    function start() {
        // 手动打开：直接开始，不查会议/大屏状态，不出现内部原因文案。
        showStep(0);
    }
    function placeLauncher() {
        if (!launcher) return;
        try {
            var desk = document.getElementById('directorGuide');
            if (desk && !desk.classList.contains('dg-full')) {
                var tools = desk.querySelector('.dg-head-tools');
                if (tools) {
                    if (launcher.parentNode !== tools) tools.appendChild(launcher);
                    return;
                }
            }
            var toggle = document.getElementById('kunyuThemeToggle');
            if (toggle && toggle.parentNode) {
                if (launcher.parentNode !== toggle.parentNode || launcher.previousSibling !== toggle) {
                    toggle.parentNode.insertBefore(launcher, toggle.nextSibling);
                }
                return;
            }
            var header = document.querySelector('header');
            var host = header || document.body;
            if (launcher.parentNode !== host) host.appendChild(launcher);
        } catch (e) {}
    }
    function mountLauncher() {
        try {
            if (launcher) return;
            if (isHome() && isStageView()) return;
            if (!(isConsole() || isHome()) || window.self !== window.top) return;
            if (document.querySelector('meta[http-equiv="refresh"]')) return;
            launcher = node('button', 'kon-launcher', '新手引导');
            launcher.type = 'button';
            launcher.setAttribute('aria-label', '新手引导');
            launcher.addEventListener('click', function () {
                if (isConsole()) start();
                else openFromHome();
            });
            placeLauncher();
            showEntry();
        } catch (e) {}
    }
    function fetchJson(url) {
        var controller = new AbortController();
        var timer = setTimeout(function () { controller.abort(); }, 1500);
        return fetch(url, {cache: 'no-store', signal: controller.signal})
            .then(function (resp) {
                if (!resp.ok) throw new Error('HTTP ' + resp.status);
                return resp.json();
            })
            .then(function (body) {
                if (!body || typeof body !== 'object' || ('code' in body && body.code !== 0)) throw Error('status');
                return 'data' in body ? body.data : body;
            })
            .finally(function () { clearTimeout(timer); });
    }
    function autoSafe() {
        var params = new URLSearchParams(location.search);
        var isDisplay;
        try { isDisplay = window.ShowAgent?.isDisplay?.(); }
        catch (e) { return false; }
        if (document.hidden || window.self !== window.top || params.has('director_screen') ||
            ['display', 'viewer'].includes(params.get('role')) || params.get('viewer') === '1' ||
            params.get('baseline') === '1' || params.has('rehearsal')) return false;
        if (params.get('program_output') === '1' || document.fullscreenElement || document.webkitFullscreenElement ||
            isDisplay || document.querySelector('body.bigscreen-on, body.directed-projection, body.guest-standby-on') ||
            Array.from(document.querySelectorAll(STAGE_LAYERS)).some(function (el) { return !el.hidden; }))
            return false;
        if (document.querySelector('body.meeting-phase-starting, body.meeting-phase-open, body.meeting-phase-closed'))
            return false;
        return true;
    }
    function canAutoStart() {
        if (!autoSafe()) return Promise.resolve(false);
        if (!window.AbortController || !window.fetch) return Promise.resolve(false);
        return Promise.all([fetchJson('/api/host/status'), fetchJson('/api/show/state')])
            .then(function (pair) {
                var host = pair[0], show = pair[1], meeting = show && show.meeting;
                // running 只是收音状态，收音已停时主持人也可能仍在讨论或收尾。
                if (!host || !meeting || host.running !== false || meeting.running !== false ||
                    !(host.brain === null || (host.brain && ['idle', 'closed'].includes(host.brain.state))) ||
                    [meeting.state, meeting.phase].some(function (v) {
                        return v !== null && !['idle', 'closed', 'ended'].includes(v);
                    })) return false;
                // 快照会显式返回空闲字段；残缺响应不能当作未播出。
                if (!show.program?.scene || show.graphic?.program === undefined ||
                    typeof show.avatar?.speaking !== 'boolean' || typeof show.avatar?.recording !== 'boolean')
                    return false;
                if (show.program.scene !== 'avatar_live' || show.graphic.program !== null ||
                    show.avatar.speaking || show.avatar.recording) return false;
                var stage = show.stage, vp = stage && stage.viewport;
                // 首页自身就是舞台页时，viewport.visible 只说明本窗口没最小化，不等于别处投屏。
                var selfStage = pageName() === 'index.html' && !!stage &&
                    ['index.html', 'index'].includes(stage.page);
                var projecting = show.display?.bigscreen === true || (vp?.visible === true && !selfStage);
                var viewportKnown = !!(vp && typeof vp.visible === 'boolean' && stage.stale === false &&
                    stage.online === true && stage.connected === true && show.display?.bigscreen === false &&
                    ['index.html', 'index'].includes(stage.page) && Number.isFinite(stage.last_seen_age_sec) &&
                    stage.last_seen_age_sec >= 0);
                if (!viewportKnown || projecting) {
                    // 从未登记大屏：只允许主动操作，不主动提示。
                    if (stage && stage.online === false && stage.connected === false && stage.stale === false &&
                        stage.page === null && stage.last_seen_age_sec === null && vp === null && show.display?.bigscreen === false &&
                        show.avatar.conn === 'idle') return 'manual';
                    return false;
                }
                return true;
            })
            .catch(function () { return false; });
    }
    function guarded(action) {
        var id = ++generation;
        checking = true;
        clearTimeout(promptTimer);
        promptTimer = 0;
        clearTimeout(checkTimer);
        canAutoStart().then(function (ok) {
            if (id !== generation) return;
            checking = false;
            if (ok !== true || !autoSafe()) { close(); return; }
            action();
            if (prompt) checkTimer = setTimeout(function () { if (prompt) guarded(showPrompt); }, 3000);
        }).catch(function () { if (id === generation) { checking = false; close(); } });
    }
    function showPrompt() {
        try {
            if (prompt || isOpen || readState().done || readState().prompted) return;
            prompt = node('div', 'kon-prompt');
            prompt.setAttribute('role', 'status');
            var copy = node('div', 'kon-prompt-copy');
            copy.append(node('strong', '', '想在开会前先熟悉编导台？'),
                node('span', '', '进入编导台后，点右上角「新手引导」看三步。'));
            var ok = node('button', 'kon-btn kon-btn-primary kon-ack', '知道了');
            ok.type = 'button';
            ok.addEventListener('click', function () {
                writeState({prompted: true});
                close();
            });
            prompt.append(copy, ok);
            document.body.append(prompt);
            writeState({prompted: true});
        } catch (e) {}
    }
    function dismissPrompt() {
        if (prompt && prompt.parentNode) prompt.parentNode.removeChild(prompt);
        prompt = null;
    }
    window.addEventListener('pagehide', close);
    window.addEventListener('kunyu-stage-media-standby', close);
    window.addEventListener('kunyu-stage-media-granted', close);
    window.addEventListener('pageshow', function (event) { if (event.persisted) close(); });
    document.addEventListener('visibilitychange', function () { if (document.hidden) close(); });
    document.addEventListener('fullscreenchange', close);
    document.addEventListener('webkitfullscreenchange', close);
    window.addEventListener('kunyu-show-meeting-state', function (event) {
        if (!isConsole()) {
            var meeting = event.detail;
            if (!meeting || meeting.running !== false ||
                (meeting.state && !['idle', 'closed', 'ended'].includes(meeting.state))) close();
        }
    });
    window.addEventListener('keydown', function (event) {
        if (!isOpen) return;
        event.stopPropagation(); // 引导卡片不能把快捷键传给背后的上屏/回切操作。
        if (event.key === 'Escape') { event.preventDefault(); event.stopImmediatePropagation(); finish(); }
        if (event.key === 'Tab') {
            var focusables = card.querySelectorAll('button');
            if (!focusables.length) return;
            var first = focusables[0], last = focusables[focusables.length - 1];
            if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
            else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
    }, true);
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);

    window.KunyuOnboarding = {
        mountLauncher: mountLauncher,
        open: function () { start(); },
        version: '20261222-home-entry'
    };

    function boot() {
        if (booted) return;
        booted = true;
        try {
            mountLauncher();
            if (isConsole()) {
                var desk = document.getElementById('directorGuide');
                if (desk && window.MutationObserver) {
                    new MutationObserver(placeLauncher).observe(desk, {attributes: true, attributeFilter: ['class']});
                }
                if (takeStartRequest()) start();
                return; // 编导台只提供手动入口与首页一次性跳转后的自动开始；不自动弹、不拒开、不跳页。
            }
            if (pageName() !== 'index.html') return;
            if (isStageView()) return;
            // 黑场、应急台词、现场问答等只切 hidden；不能让提示等到下次轮询才让位。
            var observer = new MutationObserver(function () {
                if ((checking || promptTimer || prompt) && !autoSafe()) close();
            });
            observer.observe(document.body, {attributes: true, attributeFilter: ['class']});
            document.querySelectorAll(STAGE_LAYERS).forEach(function (el) {
                observer.observe(el, {attributes: true, attributeFilter: ['hidden']});
            });
            var nav = performance.getEntriesByType('navigation')[0];
            if (nav && nav.type !== 'navigate') return;
            var state = readState();
            if (!state.done && !state.prompted && autoSafe()) {
                promptTimer = setTimeout(function () { guarded(showPrompt); }, 700);
            }
        } catch (e) { /* 失败安全：没有入口/不弹也不影响页面 */ }
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
    else boot();
})();
