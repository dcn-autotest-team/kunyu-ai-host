/* 新手引导：7 步跨页导览（#235）。
 * 入口由 theme.js 在 onboarding.js 成功加载后挂到主题条；本文件失败时页面无入口。
 * 自动行为只有 index 首访的一条轻提示，且必须通过会议/舞台/参数/全屏门禁。
 * 跨页跳转只发生在用户主动点「下一步」或入口时；resume 不跳页。
 */
(function () {
    'use strict';
    var KEY = 'kunyu_onboarding_v1';
    var ACTIVE = 'kunyu_onboarding_active';
    var STEPS = [
        {page: 'index.html', sel: '.site-header', title: '它替你把会讲完',
         body: '数字人主持一场会：先编排，再彩排；开会时它讲，你在编导台接管。'},
        {page: 'kickoff.html', sel: '#plan-to-agenda', title: '先把要讲的写成节目单',
         body: '每个环节写清标题、时长、文稿和素材；导入的 PPT/文档会带进议程。'},
        {page: 'meeting-agenda.html', sel: '#meetingAgendaDesk', title: '彩排一遍，不对外',
         body: '上屏、翻页、口播都能预演；这一步没人看，出问题也只影响你。'},
        {page: 'console-next.html', sel: 'nav.rail', title: '开会时在这里接管',
         body: '形象、音色、上屏/回切、静音、打断都在这；接管后舞台自动连画面。'},
        {page: 'console-next.html', sel: 'button[data-tab="materials"]', title: '资料上屏，讲的人也还在',
         body: '屏幕资料自动分页；数字人不在画面时，播报走独立音轨。'},
        {page: 'host.html', sel: '#btnConnect', title: '让它听会并回应',
         body: '先点「连接画面」，再点「开始听会」；转写在下方，回应由它来。'},
        {page: 'minutes.html', sel: '.brand-title', title: '会后拿纪要',
         body: '结束就出纪要；纪要在这一页，编导台里那张卡只是入口。'}
    ];
    var index = 0, target = null, layer = null, hole = null, card = null;
    var launcher = null, prompt = null;
    var isOpen = false;
    var booted = false;

    function pageName() {
        var parts = location.pathname.split('/');
        return parts[parts.length - 1] || 'index.html';
    }
    function readState() {
        try { return JSON.parse(localStorage.getItem(KEY) || '{}') || {}; }
        catch (e) { return {}; }
    }
    function writeState(patch) {
        var next = Object.assign(readState(), patch || {});
        try { localStorage.setItem(KEY, JSON.stringify(next)); } catch (e) {}
    }
    function active() {
        try { return sessionStorage.getItem(ACTIVE) === '1'; } catch (e) { return false; }
    }
    function setActive(value) {
        try { value ? sessionStorage.setItem(ACTIVE, '1') : sessionStorage.removeItem(ACTIVE); } catch (e) {}
    }
    function node(tag, cls, text) {
        var el = document.createElement(tag);
        if (cls) el.className = cls;
        if (text != null) el.textContent = text;
        return el;
    }
    function stepForPage() {
        var found = -1;
        for (var i = 0; i < STEPS.length; i += 1) {
            if (STEPS[i].page === pageName()) { found = i; break; }
        }
        return found;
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
    function place() {
        if (!isOpen || !card) return;
        var r = target ? target.getBoundingClientRect() : null;
        var hasAnchor = !!(r && r.width > 2 && r.height > 2);
        if (hasAnchor) {
            target.scrollIntoView({block: 'center', inline: 'center', behavior: 'smooth'});
            r = target.getBoundingClientRect();
            hole.hidden = false;
            hole.style.left = Math.max(6, r.left - 6) + 'px';
            hole.style.top = Math.max(6, r.top - 6) + 'px';
            hole.style.width = Math.min(window.innerWidth - 12, r.width + 12) + 'px';
            hole.style.height = Math.min(window.innerHeight - 12, r.height + 12) + 'px';
            var cardH = card.offsetHeight || 190;
            var below = r.bottom + 14;
            var top = (below + cardH > window.innerHeight - 12) ? Math.max(12, r.top - cardH - 14) : below;
            card.style.left = Math.max(12, Math.min(window.innerWidth - card.offsetWidth - 12, r.left)) + 'px';
            card.style.top = top + 'px';
            card.style.transform = '';
        } else {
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
        var foot = node('div', 'kon-foot');
        foot.append(node('span', 'kon-progress', (index + 1) + ' / ' + STEPS.length));
        var skip = node('button', 'kon-btn kon-skip', '跳过');
        skip.type = 'button';
        skip.addEventListener('click', finish);
        foot.append(skip);
        if (index > 0) {
            var prev = node('button', 'kon-btn', '上一步');
            prev.type = 'button';
            prev.addEventListener('click', goPrev);
            foot.append(prev);
        }
        var next = node('button', 'kon-btn kon-btn-primary',
            index === STEPS.length - 1 ? '完成' : (STEPS[index + 1].page !== pageName() ? '去下一步' : '下一步'));
        next.type = 'button';
        next.addEventListener('click', goNext);
        foot.append(next);
        card.append(foot);
        isOpen = true;
        layer.hidden = false;
        hideEntry();
        target = document.querySelector(step.sel);
        place();
        setTimeout(place, 260);
        next.focus({preventScroll: true});
    }
    function go(i, allowNavigate) {
        index = Math.max(0, Math.min(STEPS.length - 1, i));
        writeState({step: index, done: false});
        setActive(true);
        if (allowNavigate && STEPS[index].page !== pageName()) {
            location.href = '/' + STEPS[index].page;
            return;
        }
        if (STEPS[index].page === pageName()) render();
    }
    function goNext() {
        if (index >= STEPS.length - 1) { finish(); return; }
        go(index + 1, true);
    }
    function goPrev() {
        if (index <= 0) return;
        go(index - 1, true);
    }
    function finish() {
        writeState({done: true, step: index});
        setActive(false);
        close();
    }
    function close() {
        isOpen = false;
        if (layer) layer.hidden = true;
        showEntry();
    }
    function hideEntry() {
        if (launcher) launcher.hidden = true;
    }
    function showEntry() {
        if (launcher) launcher.hidden = false;
    }
    function start(byUser) {
        // 只有用户主动点入口才允许跳页；自动/续步只渲染当前页步骤。
        if (!byUser) return;
        openFromLauncher();
    }
    function openFromLauncher() {
        try {
            build();
            var found = stepForPage();
            index = found >= 0 ? found : 0;
            isOpen = true;
            render();
        } catch (e) {}
    }
    function resume() {
        try {
            var saved = Number(readState().step || 0);
            var found = stepForPage();
            build();
            index = found >= 0 ? found : (Number.isInteger(saved) ? saved : 0);
            if (STEPS[index].page !== pageName()) index = 0;
            if (STEPS[index].page === pageName()) {
                isOpen = true;
                render();
            }
        } catch (e) {}
    }
    function mountLauncher() {
        try {
            if (launcher) { showEntry(); return; }
            var toggle = document.getElementById('kunyuThemeToggle');
            if (!toggle || !toggle.parentNode) return;
            launcher = node('button', 'kon-launcher', '新手引导');
            launcher.type = 'button';
            launcher.setAttribute('aria-label', '打开新手引导');
            launcher.addEventListener('click', function () { start(true); });
            toggle.parentNode.insertBefore(launcher, toggle.nextSibling);
            showEntry();
        } catch (e) {}
    }
    function disableAuto(reason) {
        try { if (window.__konAutoReason === undefined) window.__konAutoReason = reason; } catch (e) {}
    }
    function fetchJson(url) {
        var controller = new AbortController();
        var timer = setTimeout(function () { controller.abort(); }, 1500);
        return fetch(url, {cache: 'no-store', signal: controller.signal})
            .then(function (resp) {
                if (!resp.ok) throw new Error('HTTP ' + resp.status);
                return resp.json();
            })
            .finally(function () { clearTimeout(timer); });
    }
    function canAutoStart() {
        var params = new URLSearchParams(location.search);
        if (params.get('baseline') === '1' || params.has('rehearsal')) {
            return Promise.resolve(disableAuto('baseline') || false);
        }
        if (document.fullscreenElement) return Promise.resolve(disableAuto('fullscreen') || false);
        return Promise.all([fetchJson('/api/host/status'), fetchJson('/api/show/state')])
            .then(function (pair) {
                var host = pair[0] && (pair[0].data || pair[0]);
                var show = pair[1] && (pair[1].data || pair[1]);
                if (!host || !show) return disableAuto('no-data') || false;
                var hostRunning = host.running === true
                    || !!(host.brain && (host.brain.state === 'discussing' || host.brain.state === 'closing'));
                var showRunning = !!(show.meeting && show.meeting.running === true);
                var vp = show.stage && show.stage.viewport;
                var stageVisible = !!(vp && vp.visible === true);
                var viewportKnown = !!(vp && typeof vp.visible === 'boolean');
                if (hostRunning || showRunning) return disableAuto('meeting') || false;
                if (!viewportKnown || stageVisible) return disableAuto('stage') || false;
                return true;
            })
            .catch(function () { return disableAuto('unavailable') || false; });
    }
    function promptAllowed() {
        if (pageName() !== 'index.html') return Promise.resolve(false);
        var state = readState();
        if (state.done || state.prompted) return Promise.resolve(false);
        return canAutoStart();
    }
    function showPrompt() {
        try {
            if (prompt) return;
            prompt = node('div', 'kon-prompt');
            prompt.setAttribute('role', 'status');
            var copy = node('div', 'kon-prompt-copy');
            copy.append(node('strong', '', '第一次来？'), node('span', '', '用 7 步看完一场会怎么走。'));
            var goBtn = node('button', 'kon-btn kon-btn-primary', '开始导览');
            goBtn.type = 'button';
            goBtn.addEventListener('click', function () {
                writeState({prompted: true});
                dismissPrompt();
                build();
                index = 0;
                writeState({step: 0, done: false});
                setActive(true);
                render();
            });
            var later = node('button', 'kon-btn kon-skip', '以后再说');
            later.type = 'button';
            later.addEventListener('click', function () {
                writeState({prompted: true});
                dismissPrompt();
            });
            prompt.append(copy, goBtn, later);
            document.body.append(prompt);
            writeState({prompted: true});
        } catch (e) {}
    }
    function dismissPrompt() {
        if (prompt && prompt.parentNode) prompt.parentNode.removeChild(prompt);
        prompt = null;
    }
    function maybePrompt() {
        canAutoStart().then(function (ok) {
            try { if (ok) showPrompt(); } catch (e) {}
        });
    }
    document.addEventListener('keydown', function (event) {
        if (!isOpen) return;
        if (event.key === 'Escape') { event.preventDefault(); finish(); }
        if (event.key === 'Tab') {
            var focusables = card.querySelectorAll('button');
            if (!focusables.length) return;
            var first = focusables[0], last = focusables[focusables.length - 1];
            if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
            else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
    });
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);

    window.KunyuOnboarding = {
        mountLauncher: mountLauncher,
        open: function () { start(true); },
        version: '20261214c'
    };

    function boot() {
        if (booted) return;
        booted = true;
        try {
            mountLauncher();
            if (active()) resume();
            else if (pageName() === 'index.html' && !readState().done) {
                canAutoStart().then(function (ok) {
                    if (ok) setTimeout(showPrompt, 700);
                });
            }
        } catch (e) { /* 失败安全：没有入口/不弹也不影响页面 */ }
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
    else boot();
})();
