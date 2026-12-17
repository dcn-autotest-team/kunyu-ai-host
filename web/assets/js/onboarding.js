/* 新手引导：7 步跨页导览（#235）。
 * 入口由 theme.js 在 onboarding.js 成功加载后挂到主题条；本文件失败时页面无入口。
 * 自动行为只有 index 首访的一条轻提示，且必须通过会议/舞台/参数/全屏门禁。
 * 跨页只在用户明确选择导览、返回首页或进入彩排时发生；刷新和恢复不主动跳转。
 */
(function () {
    'use strict';
    var KEY = 'kunyu_onboarding_v1';
    var ACTIVE = 'kunyu_onboarding_active';
    var STEPS = [
        {page: 'index.html', sel: '.site-header', title: '先在本机试一段', trial: true,
         body: '进入彩排后，点试听就能听到台词。只看介绍不会播放。'},
        {page: 'kickoff.html', sel: '#plan-to-agenda', title: '先把要讲的写成节目单',
         body: '每个环节写清标题、时长、文稿和素材；导入的 PPT/文档会带进议程。'},
        {page: 'meeting-agenda.html', sel: '#agendaProgramme', title: '核对画面和声音', trial: true,
         body: '这里是流程介绍。进入本机彩排后再试听，不影响大屏。'},
        {page: 'console-next.html', sel: '#studioHead .rehearsal-bar', title: '先确认编导台模式',
         body: '演示模式不会上屏。正式播控时，先确认大屏在线，再接管播控。'},
        {page: 'console-next.html', sel: 'button[data-tab="materials"]', title: '资料上屏，讲的人也还在',
         body: '屏幕资料自动分页；数字人不在画面时，播报走独立音轨。'},
        {page: 'host.html', sel: '#btnConnect', title: '让它听会并回应',
         body: '先点「连接画面」，再点「开始听会」；转写在下方，回应由它来。'},
        {page: 'minutes.html', sel: '.brand-title', title: '会后查看纪要', trial: true,
         body: '介绍到这里结束。还没开会，想试播可以先去本机彩排。'}
    ];
    var index = 0, target = null, layer = null, hole = null, card = null;
    var launcher = null, prompt = null;
    var isOpen = false, checking = false, fromHome = false;
    var STAGE_LAYERS = '#bigscreen, #guestStandby, #showBlackout, #showQaCard, #meetingPhaseOverlay, #stageDeckPage, #showLowerThird';
    var booted = false, generation = 0, promptTimer = 0, checkTimer = 0, labelTimer = 0;
    var reason = '';
    var HANDOFF_MS = 30000;

    function pageName() {
        var parts = location.pathname.split('/');
        return parts[parts.length - 1] || 'index.html';
    }
    function readState() {
        try {
            var state = JSON.parse(localStorage.getItem(KEY) || '{}');
            if (state && typeof state === 'object' && !Array.isArray(state)) return state;
        } catch (e) {}
        return {prompted: true}; // 存储不可用时只允许手动打开
    }
    function writeState(patch) {
        try { localStorage.setItem(KEY, JSON.stringify(Object.assign(readState(), patch))); } catch (e) {}
    }
    function takeHandoff() {
        // 仅消费同标签、此挂载路径的一次明确跳转。旧版 '1'、刷新、回退、过期均不自动恢复。
        try {
            var raw = sessionStorage.getItem(ACTIVE);
            if (raw === null) return null;
            sessionStorage.removeItem(ACTIVE);
            var item = JSON.parse(raw);
            var age = Date.now() - item.at;
            if (Number.isFinite(item.at) && Number.isInteger(item.step) && STEPS[item.step] && STEPS[item.step].page === pageName()
                && item.path === location.pathname && !location.search && !location.hash
                && age >= 0 && age <= HANDOFF_MS && !readState().done) {
                fromHome = item.fromHome === true;
                return item.step;
            }
        } catch (e) {}
        return -1;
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
    // 只导航到现有编导入口。是否有权限、加载哪份节目单由编导台判断；
    // 不复制令牌、不自动接管，不在导览里触发试听或开会。
    function leaveFor(page) {
        guarded(function () {
            finish();
            location.assign(new URL(page, location.href).href);
        }, true);
    }
    function trialButton() {
        var trial = node('button', 'kon-btn kon-btn-primary kon-rehearse', '去本机彩排');
        trial.type = 'button';
        trial.addEventListener('click', function () { leaveFor('console-next.html?rehearsal=1&remote=1'); });
        return trial;
    }
    function render() {
        var step = STEPS[index];
        card.replaceChildren();
        card.append(node('h2', 'kon-title', step.title), node('p', 'kon-body', step.body));
        var trial = step.trial ? trialButton() : null;
        if (trial) card.append(trial);
        var last = index === STEPS.length - 1;
        var foot = node('div', 'kon-foot');
        foot.append(node('span', 'kon-progress', (index + 1) + ' / ' + STEPS.length));
        var skip = node('button', 'kon-btn kon-skip', '关闭');
        skip.type = 'button';
        skip.addEventListener('click', finish);
        if (!last || fromHome) foot.append(skip);
        if (index > 0) {
            var prev = node('button', 'kon-btn kon-prev', '上一页');
            prev.type = 'button';
            prev.addEventListener('click', goPrev);
            foot.append(prev);
        }
        var next = node('button', trial ? 'kon-btn kon-next' : 'kon-btn kon-btn-primary kon-next',
            last ? (fromHome ? '回首页' : '关闭介绍') : '继续看介绍');
        next.type = 'button';
        next.addEventListener('click', goNext);
        foot.append(next);
        card.append(foot);
        isOpen = true;
        layer.hidden = false;
        hideEntry();
        target = document.querySelector(step.sel);
        if (target) target.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
        place();
        (trial || next).focus({preventScroll: true});
    }
    function go(i) {
        guarded(function () {
            if (STEPS[i].page !== pageName()) {
                // 与当前页面同目录，保留外网反代前缀；不继承查询串或凭据。
                var dest = new URL(STEPS[i].page, location.href);
                try {
                    sessionStorage.setItem(ACTIVE, JSON.stringify({path: dest.pathname, step: i, at: Date.now(), fromHome: fromHome}));
                } catch (e) {
                    close();
                    feedback('无法记住进度');
                    return;
                }
                location.assign(dest.href);
                return;
            }
            showStep(i);
        }, true);
    }
    function goNext() {
        if (index >= STEPS.length - 1) {
            if (fromHome) leaveFor('index.html');
            else finish();
            return;
        }
        go(index + 1);
    }
    function goPrev() {
        if (index <= 0) return;
        go(index - 1);
    }
    function finish() {
        writeState({done: true, step: index});
        close();
        if (launcher) launcher.focus({preventScroll: true});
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
            launcher.hidden = false;
            launcher.textContent = '新手引导';
        }
    }
    function showStep(i) {
        dismissPrompt();
        build();
        index = i;
        writeState({step: i, done: false, prompted: true});
        render();
    }
    function start(byUser) {
        if (!byUser) return;
        fromHome = pageName() === 'index.html';
        guarded(function () { showStep(stepForPage()); }, true);
    }
    function feedback(message) {
        if (!launcher) return;
        clearTimeout(labelTimer);
        launcher.textContent = message;
        labelTimer = setTimeout(function () { launcher.textContent = '新手引导'; }, 3000);
    }
    function mountLauncher() {
        try {
            if (launcher) return;
            var toggle = document.getElementById('kunyuThemeToggle');
            if (!toggle || !toggle.parentNode) return;
            launcher = node('button', 'kon-launcher', '新手引导');
            launcher.type = 'button';
            launcher.setAttribute('aria-live', 'polite');
            launcher.addEventListener('click', function () { start(true); });
            var anchor = toggle.closest('.kt-header-actions') || toggle;
            anchor.parentNode.insertBefore(launcher, anchor.nextSibling);
            showEntry();
        } catch (e) {}
    }
    function disableAuto(message) {
        reason = message;
        return false;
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
    function localSafe() {
        var params = new URLSearchParams(location.search);
        var isDisplay;
        try { isDisplay = window.ShowAgent?.isDisplay?.(); }
        catch (e) { return disableAuto('大屏未确认'); }
        if (document.hidden || window.self !== window.top || params.has('director_screen') ||
            ['display', 'viewer'].includes(params.get('role')) || params.get('viewer') === '1' ||
            params.get('baseline') === '1' || params.has('rehearsal')) return disableAuto('当前页不适用');
        if (params.get('program_output') === '1' || document.fullscreenElement || document.webkitFullscreenElement ||
            isDisplay || document.querySelector('body.bigscreen-on, body.directed-projection, body.guest-standby-on') ||
            Array.from(document.querySelectorAll(STAGE_LAYERS)).some(function (el) { return !el.hidden; }))
            return disableAuto('正在投屏');
        if (document.querySelector('body.meeting-phase-starting, body.meeting-phase-open, body.meeting-phase-closed'))
            return disableAuto('会议进行中');
        return true;
    }
    function canAutoStart() {
        if (!localSafe()) return Promise.resolve(false);
        if (!window.AbortController || !window.fetch) return Promise.resolve(disableAuto('状态未确认'));
        return Promise.all([fetchJson('/api/host/status'), fetchJson('/api/show/state')])
            .then(function (pair) {
                var host = pair[0], show = pair[1], meeting = show && show.meeting;
                // running 只是收音状态，收音已停时主持人也可能仍在讨论或收尾。
                if (!host || !meeting || host.running !== false || meeting.running !== false ||
                    !(host.brain === null || (host.brain && ['idle', 'closed'].includes(host.brain.state))) ||
                    [meeting.state, meeting.phase].some(function (v) {
                        return v !== null && !['idle', 'closed', 'ended'].includes(v);
                    })) return disableAuto('会议未确认空闲');
                // 快照会显式返回空闲字段；残缺响应不能当作未播出。
                if (!show.program?.scene || show.graphic?.program === undefined ||
                    typeof show.avatar?.speaking !== 'boolean' || typeof show.avatar?.recording !== 'boolean')
                    return disableAuto('播出状态未确认');
                if (show.program.scene !== 'avatar_live' || show.graphic.program !== null ||
                    show.avatar.speaking || show.avatar.recording) return disableAuto('正在播出');
                var stage = show.stage, vp = stage && stage.viewport;
                // 本页自己就是舞台页（stage.page 为 index.html）时，viewport.visible 只说明
                // 这个首页窗口没被最小化，不代表“在别处投屏”。本页真正的大屏/全屏由
                // localSafe() 的 #bigscreen、body.bigscreen-on、fullscreenElement 拦住；
                // 编导台的期望值由 display.bigscreen 拦住；舞台位被别的页面占着仍按投屏处理。
                var selfStage = pageName() === 'index.html' && !!stage &&
                    ['index.html', 'index'].includes(stage.page);
                var projecting = show.display?.bigscreen === true || (vp?.visible === true && !selfStage);
                var viewportKnown = !!(vp && typeof vp.visible === 'boolean' && stage.stale === false &&
                    stage.online === true && stage.connected === true && show.display?.bigscreen === false &&
                    ['index.html', 'index'].includes(stage.page) && Number.isFinite(stage.last_seen_age_sec) &&
                    stage.last_seen_age_sec >= 0);
                if (!viewportKnown || projecting) {
                    // 首次打开、从未登记大屏：只允许主动导览，不主动提示。
                    // 控制面掉线后仍可能在播，不能仅凭 online=false 放行。
                    if (stage && stage.online === false && stage.connected === false && stage.stale === false &&
                        stage.page === null && stage.last_seen_age_sec === null && vp === null && show.display?.bigscreen === false &&
                        show.avatar.conn === 'idle') return 'manual';
                    return disableAuto(projecting ? '大屏已开启' : '大屏未确认');
                }
                return true;
            })
            .catch(function () { return disableAuto('状态未确认'); });
    }
    function guarded(action, byUser) {
        var id = ++generation;
        checking = true;
        clearTimeout(promptTimer);
        promptTimer = 0;
        clearTimeout(checkTimer);
        if (byUser && !isOpen) feedback('正在检查');
        canAutoStart().then(function (ok) {
            if (id !== generation) return;
            checking = false;
            if (!ok || (ok === 'manual' && !byUser && !isOpen) || !localSafe()) {
                close();
                if (byUser) feedback(reason);
                return;
            }
            action();
            if (isOpen || prompt) checkTimer = setTimeout(function () { guarded(function () {}); }, 3000);
        }).catch(function () { if (id === generation) close(); });
    }
    function showPrompt() {
        try {
            if (prompt || isOpen || readState().done || readState().prompted) return;
            prompt = node('div', 'kon-prompt');
            prompt.setAttribute('role', 'status');
            var copy = node('div', 'kon-prompt-copy');
            copy.append(node('strong', '', '先试一段主持？'), node('span', '', '本机彩排不影响大屏。'));
            var goBtn = node('button', 'kon-btn kon-tour', '看介绍');
            goBtn.type = 'button';
            goBtn.addEventListener('click', function () { start(true); });
            var later = node('button', 'kon-btn kon-skip', '以后再说');
            later.type = 'button';
            later.addEventListener('click', function () {
                writeState({prompted: true});
                close();
            });
            prompt.append(copy, trialButton(), goBtn, later);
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
        var meeting = event.detail;
        if (!meeting || meeting.running !== false ||
            (meeting.state && !['idle', 'closed', 'ended'].includes(meeting.state))) close();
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
        open: function () { start(true); },
        version: '20261217-guide-trial'
    };

    function boot() {
        if (booted) return;
        booted = true;
        try {
            mountLauncher();
            if (!launcher) return;
            // 黑场、应急台词、现场问答等只切 hidden；不能让引导等到下次轮询才让位。
            var observer = new MutationObserver(function () {
                if ((checking || promptTimer || isOpen || prompt) && !localSafe()) close();
            });
            observer.observe(document.body, {attributes: true, attributeFilter: ['class']});
            document.querySelectorAll(STAGE_LAYERS).forEach(function (el) {
                observer.observe(el, {attributes: true, attributeFilter: ['hidden']});
            });
            var step = takeHandoff();
            var nav = performance.getEntriesByType('navigation')[0];
            if (nav && nav.type !== 'navigate') return;
            if (step !== null) {
                if (step >= 0) guarded(function () { showStep(step); }, true);
                return;
            }
            var state = readState();
            if (pageName() === 'index.html' && !state.done && !state.prompted && localSafe()) {
                promptTimer = setTimeout(function () { guarded(showPrompt); }, 700);
            }
        } catch (e) { /* 失败安全：没有入口/不弹也不影响页面 */ }
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
    else boot();
})();
