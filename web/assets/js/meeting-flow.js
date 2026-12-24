/* 会议主线 · 五步流程条
 * 只读展示：读取 /api/show/state 与 /api/host/status，不接管、不上屏、不改会议。
 * 挂载方式：页面里放 <nav data-meeting-flow="kickoff|agenda|minutes">（console-next、host、大屏 index 不挂）。
 * 导航：下一步优先走页面注册的 KunyuMeetingFlow.onNext（带交接），没有注册时按步骤链接打开；
 * 上一步与“已走步骤”可回退，回退只换页面不写交接单，并带上 ?from=<当前步骤> 让上一页恢复运行单。
 * 播控/大屏同时只能有一页：index 页不挂流程条，但仍在 <head> 占 kunyu-flow-stage 窗口名，回退时按名字聚焦已开标签页。
 */
(function () {
    'use strict';

    const STEPS = [
        {key: 'kickoff', n: 1, label: '编排节目单', short: '编排', href: './kickoff.html'},
        {key: 'agenda', n: 2, label: '编辑议程', short: '议程', href: './meeting-agenda.html'},
        {key: 'console', n: 3, label: '接管播控', short: '播控', href: './console.html', newTab: true},
        {key: 'stage', n: 4, label: '开会 · 大屏', short: '开会', href: './index.html', newTab: true},
        {key: 'minutes', n: 5, label: '纪要', short: '纪要', href: './minutes.html', newTab: true}
    ];
    const NEXT_LABEL = {
        kickoff: '去编辑议程 →',
        agenda: '交给正式编导台 →',
        console: '去大屏开会 →',
        stage: '查看纪要 →'
    };
    const PLAN_KEY = 'kunyu.meeting-flow.plan.v1';
    const HANDOFF_KEY = 'kunyu.meeting-flow.handoff.v1';
    let handoffMemory = null;
    const WIN_PREFIX = 'kunyu-flow-';
    const POLL_MS = 10000;

    const api = {
        onNext: null,
        refresh: null,
        refreshPlan: null,
        markPlan: null,
        markHandoff: null,
        clearHandoff: null,
        planText: null,
        steps: STEPS
    };

    function make(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text != null) node.textContent = text;
        return node;
    }

    function readPlan() {
        try {
            const raw = localStorage.getItem(PLAN_KEY);
            if (raw) {
                const parsed = JSON.parse(raw);
                if (parsed && typeof parsed === 'object') return parsed;
            }
        } catch (_) { /* 存储不可用或内容损坏时按未编排处理 */ }
        try {
            if (sessionStorage.getItem('kunyu.console.agenda') ||
                sessionStorage.getItem('kunyu.meeting-agenda.last-handoff') ||
                localStorage.getItem('kunyu.meeting-agenda.saved-plan.v1')) {
                return {source: 'unknown'};
            }
        } catch (_) { /* ignore */ }
        return null;
    }

    function readHandoff() {
        for (const store of ['localStorage', 'sessionStorage']) {
            try {
                const raw = window[store].getItem(HANDOFF_KEY);
                if (!raw) continue;
                const parsed = JSON.parse(raw);
                if (parsed && typeof parsed === 'object' && typeof parsed.plan === 'string' && parsed.plan) return parsed;
            } catch (_) { /* 存储不可用或内容损坏时继续尝试下一种 */ }
        }
        return handoffMemory;
    }

    function clearHandoff() {
        handoffMemory = null;
        try { localStorage.removeItem(HANDOFF_KEY); } catch (_) { /* ignore */ }
        try { sessionStorage.removeItem(HANDOFF_KEY); } catch (_) { /* ignore */ }
    }

    function readPlanText() {
        try { return typeof api.planText === 'function' ? String(api.planText() || '') : ''; }
        catch (_) { return ''; }
    }

    function timeText(at) {
        const date = new Date(Number(at));
        if (isNaN(date.getTime())) return '';
        const pad = value => String(value).padStart(2, '0');
        return (date.getMonth() + 1) + '-' + date.getDate() + ' ' + pad(date.getHours()) + ':' + pad(date.getMinutes());
    }

    function storeMarker(key, value) {
        try {
            localStorage.setItem(key, value);
        } catch (_) { /* 浏览器禁用存储时只影响状态提示，不影响交接 */ }
    }

    function boot() {
        const nav = document.querySelector('nav[data-meeting-flow]');
        if (!nav) return;

        // 嵌在编导台/议程 iframe 里时不重复显示，父页已经有这条线。
        let params;
        try {
            params = new URLSearchParams(location.search);
        } catch (_) {
            params = new URLSearchParams('');
        }
        if (params.get('embedded') === '1' || params.get('desk') === '1') {
            nav.remove();
            return;
        }

        const stepKey = nav.dataset.meetingFlow;
        const current = STEPS.findIndex(step => step.key === stepKey);
        // 混合版本部署时，旧大屏 HTML 也可能留下挂载点。公众屏永远不渲染操作员导航。
        if (!['kickoff', 'agenda', 'minutes'].includes(stepKey) || current < 0) {
            nav.remove();
            return;
        }

        // 给本页占一个窗口名：回退到播控/大屏时按这个名字找回已经开着的标签页。
        try { window.name = WIN_PREFIX + stepKey; } catch (_) { /* 浏览器禁止改名时只能新开 */ }

        // 导航只描述所处页面；五项业务状态按需查看，不把当前位置误当成完成进度。
        const detailToggle = make('button', 'kt-flow-details', '进度详情');
        detailToggle.type = 'button';
        detailToggle.setAttribute('aria-expanded', 'false');
        const now = make('span', 'kt-flow-now');
        const info = make('div', 'kt-flow-info');
        const stale = make('span', 'kt-flow-stale', '状态未更新');
        const note = make('span', 'kt-flow-note', nav.dataset.note || '');
        info.append(now, stale, note);
        const actions = make('div', 'kt-flow-actions');

        const next = STEPS[current + 1] || null;
        const prev = STEPS[current - 1] || null;

        // 回退时把“从哪一步回来”带给上一页：①② 页据此恢复上次交接的运行单，不退回默认模板。
        function stepHref(step, fromKey) {
            if (!fromKey) return step.href;
            if (step.key === 'kickoff' || step.key === 'agenda') return step.href + '?from=' + fromKey;
            return step.href;
        }

        function stepTarget(step, href) {
            return new URL(href || step.href, location.href).href;
        }

        // reuse=true 用于播控/大屏：同一步骤只保留一个标签页，避免第二页接管后把正在播的一页顶掉。
        function openStep(step, href, reuse) {
            const target = stepTarget(step, href);
            const targetPath = new URL(target).pathname;
            if (reuse) {
                let win = null;
                try { win = window.open('', WIN_PREFIX + step.key); } catch (_) { win = null; }
                if (win && !win.closed) {
                    let navigate = true;
                    try { navigate = win.location.pathname !== targetPath; } catch (_) { /* 跨域窗口只能聚焦 */ }
                    if (navigate) {
                        try { win.location.replace(target); } catch (_) { /* ignore */ }
                    }
                    try { win.focus(); } catch (_) { /* ignore */ }
                    return;
                }
            }
            window.open(target, '_blank', 'noopener');
        }

        function goNext(event) {
            if (!next) return;
            if (event) event.preventDefault();
            if (typeof api.onNext === 'function') {
                // 页面自己负责交接与跳转（例如写入 sessionStorage 后同标签打开下一步）。
                try {
                    api.onNext(next);
                } catch (err) {
                    if (window.console) console.error('[meeting-flow] next action failed', err);
                }
                return;
            }
            openStep(next, next.href, !!next.newTab);
        }

        function goBack(event) {
            if (!prev) return;
            if (event) event.preventDefault();
            const href = stepHref(prev, STEPS[current].key);
            if (prev.key === 'console' || prev.key === 'stage') {
                openStep(prev, href, true);
                return;
            }
            location.assign(href);
        }

        if (prev) {
            const back = make('a', 'kt-flow-prev');
            back.href = stepHref(prev, STEPS[current].key);
            back.dataset.prevKey = prev.key;
            back.title = '回到第 ' + prev.n + ' 步 · ' + prev.label;
            back.setAttribute('aria-label', '上一步：' + prev.label);
            back.append(
                make('span', 'kt-flow-prev-mark', '←'),
                make('span', 'kt-flow-prev-name', '上一步：' + prev.label),
                make('span', 'kt-flow-prev-short', '上一步'));
            back.addEventListener('click', goBack);
            actions.append(back);
        }

        if (next) {
            const cta = make('a', 'kt-flow-next', NEXT_LABEL[STEPS[current].key] || ('下一步：' + next.label));
            cta.href = next.href;
            cta.dataset.nextKey = next.key;
            cta.addEventListener('click', goNext);
            actions.append(cta);
        }

        const list = make('ol', 'kt-flow-steps');
        list.id = 'kt-flow-steps';
        info.id = 'kt-flow-info';
        detailToggle.setAttribute('aria-controls', list.id + ' ' + info.id);
        detailToggle.addEventListener('click', () => {
            const expanded = nav.classList.toggle('is-expanded');
            detailToggle.setAttribute('aria-expanded', String(expanded));
        });
        const chips = new Map();
        STEPS.forEach((step, index) => {
            const item = make('li', 'kt-flow-step');
            item.dataset.stepKey = step.key;
            if (index === current) {
                item.classList.add('is-current');
                item.setAttribute('aria-current', 'step');
            } else {
                item.classList.add(index < current ? 'is-past' : 'is-future');
            }
            if (index === current + 1) item.classList.add('is-next');
            const num = make('span', 'kt-flow-num', String(step.n));
            num.setAttribute('aria-hidden', 'true');
            const label = make('span', 'kt-flow-label', step.label);
            const short = make('span', 'kt-flow-short', step.short);
            const chip = make('span', 'kt-flow-chip');
            chip.hidden = true;

            // 已走过的步骤可以回看，下一步可点（和右侧按钮同一套交接）；更后面的步骤只显示状态，避免误跳丢运行单。
            let body;
            if (index < current) {
                body = make('a', 'kt-flow-step-body');
                body.href = stepHref(step, STEPS[current].key);
                body.title = '回到第 ' + step.n + ' 步 · ' + step.label;
                body.addEventListener('click', event => {
                    event.preventDefault();
                    const href = stepHref(step, STEPS[current].key);
                    if (step.key === 'console' || step.key === 'stage') openStep(step, href, true);
                    else location.assign(href);
                });
                item.classList.add('is-link');
            } else if (index === current + 1) {
                body = make('a', 'kt-flow-step-body');
                body.href = stepHref(step);
                body.title = '下一步：' + step.label;
                body.addEventListener('click', goNext);
                item.classList.add('is-link');
            } else {
                body = make('span', 'kt-flow-step-body');
                if (index > current + 1) {
                    body.setAttribute('aria-disabled', 'true');
                    item.title = '尚未进行到这一步';
                }
            }

            body.append(num, label, short);
            item.append(body, chip);
            chips.set(step.key, chip);
            list.append(item);
        });

        nav.classList.add('kt-flow');
        nav.replaceChildren(list, detailToggle, actions, info);
        nav.removeAttribute('hidden');

        function setChip(key, text, tone, titleText) {
            const chip = chips.get(key);
            if (!chip) return;
            if (!text) {
                chip.hidden = true;
                return;
            }
            chip.hidden = false;
            chip.textContent = text;
            if (tone) chip.dataset.tone = tone;
            else delete chip.dataset.tone;
            if (titleText) chip.title = titleText;
            else chip.removeAttribute('title');
        }

        function paintPlanChips() {
            const plan = readPlan();
            setChip('kickoff', plan ? '已编排' : '', 'ok', plan && plan.at ? ('记录于 ' + timeText(plan.at)) : '');
            const currentPlan = readPlanText();
            let handoff = readHandoff();
            // 议程页改过节目单后，上一次交接单不再可信：回到“待交接”。
            if (handoff && currentPlan && handoff.plan !== currentPlan) {
                clearHandoff();
                handoff = null;
            }
            if (!plan) setChip('agenda', '', '');
            else if (handoff) setChip('agenda', '已交接', 'ok', handoff.at ? ('交接于 ' + timeText(handoff.at)) : '');
            else setChip('agenda', '待交接', 'wait');
        }

        function setNow(text) {
            if (now.textContent !== text) now.textContent = text;
            now.title = text; // 单行省略时仍可悬停看全文。
        }

        function paintNow(show, host) {
            if (stepKey === 'console' && window.KunyuDirectorPhase) {
                setNow(''); // 已由专门的会议进度行展示，不重复或混用 ASR 在听状态。
                return;
            }
            if (host && host.running) {
                const agenda = host.brain && Array.isArray(host.brain.agenda) ? host.brain.agenda : [];
                const index = Number(host.brain && host.brain.current);
                const item = Number.isInteger(index) && index >= 0 ? agenda[index] : null;
                if (item && typeof item.title === 'string' && item.title.trim()) {
                    setNow('进行中 ' + (index + 1) + '/' + agenda.length + ' · ' + item.title);
                } else {
                    setNow('进行中');
                }
                return;
            }
            const meeting = show && show.meeting ? show.meeting : null;
            if (meeting && meeting.running) {
                const title = typeof meeting.item_title === 'string' ? meeting.item_title.trim() : '';
                setNow('进行中' + (title ? ' · ' + title : ''));
                return;
            }
            setNow('');
        }

        async function getData(path) {
            const controller = new AbortController();
            const timer = setTimeout(() => controller.abort(), 5000);
            try {
                const response = await fetch(path, {cache: 'no-store', signal: controller.signal});
                if (!response.ok) return null;
                const payload = await response.json();
                return payload && (payload.code == null || payload.code === 0) && payload.data ? payload.data : null;
            } catch (_) {
                return null;
            } finally {
                clearTimeout(timer);
            }
        }

        let polling = false;
        async function poll() {
            if (document.hidden || polling) return;
            polling = true;
            try {
                const [show, host] = await Promise.all([
                    getData('/api/show/state'),
                    getData(stepKey === 'console' && window.KunyuDirectorPhase ? 'api/host/status' : '/api/host/status').then(host => {
                        // 编导台复用这次只读响应；不要等待另一路舞台请求才对时。
                        if (stepKey === 'console') window.KunyuDirectorPhase?.observe(host);
                        return host;
                    })
                ]);
                if (!show && !host) {
                    nav.classList.add('is-offline');
                    return;
                }
                nav.classList.remove('is-offline');

                if (show) {
                    const lease = show.lease;
                    const leaseOn = lease && Number(lease.expires_at || 0) > Date.now();
                    if (leaseOn) setChip('console', '接管中', 'live');
                    else if (show.stage && show.stage.online) {
                        setChip('console', show.stage.stale ? '画面暂停' : '在线', show.stage.stale ? 'wait' : 'ok');
                    } else setChip('console', '未连接', 'wait');
                }

                const meetingRunning = stepKey === 'console' && window.KunyuDirectorPhase
                    ? ['discussing','closing'].includes(host?.brain?.state)
                    : !!((host && host.running) ||
                    (show && show.meeting && show.meeting.running));
                const meetingPhase = show && show.meeting
                    ? String(show.meeting.phase || show.meeting.state || '').toLowerCase() : '';
                if (meetingRunning) setChip('stage', '进行中', 'live');
                else if (meetingPhase === 'starting') setChip('stage', '即将开始', 'wait');
                else if (host && host.last_minutes_path) setChip('stage', '上场已结束', 'ok');
                else if (host) setChip('stage', '未开会', 'wait');
                if (host) {
                    if (host.last_minutes_path) setChip('minutes', '有纪要', 'ok');
                    else setChip('minutes', '待生成', 'wait');
                }
                paintNow(show, host);
            } finally {
                polling = false;
            }
        }

        function markPlan(source, planText) {
            storeMarker(PLAN_KEY, JSON.stringify({source: String(source || 'unknown'), at: Date.now()}));
            if (typeof planText === 'string' && planText) {
                const handoff = readHandoff();
                if (handoff && handoff.plan !== planText) clearHandoff();
            }
            paintPlanChips();
        }

        function markHandoff(plan) {
            if (typeof plan !== 'string' || !plan || plan.length > 1500000) return false;
            const entry = {source: 'agenda', at: Date.now(), plan};
            handoffMemory = entry;
            storeMarker(HANDOFF_KEY, JSON.stringify(entry));
            try { sessionStorage.setItem(HANDOFF_KEY, JSON.stringify(entry)); } catch (_) { /* 仅影响跨页提示 */ }
            paintPlanChips();
            return true;
        }

        api.refresh = poll;
        api.refreshPlan = paintPlanChips;
        api.markPlan = markPlan;
        api.markHandoff = markHandoff;
        api.clearHandoff = clearHandoff;
        window.KunyuMeetingFlow = api;

        paintPlanChips();
        poll();
        const timer = setInterval(poll, POLL_MS);
        document.addEventListener('visibilitychange', () => {
            if (!document.hidden) poll();
        });
        window.addEventListener('pagehide', event => {
            // 返回缓存页后仍须刷新正式议程，不能只剩一个已过期的倒计时。
            if (!event.persisted) clearInterval(timer);
        });
    }

    window.KunyuMeetingFlow = api;
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot, {once: true});
    } else {
        boot();
    }
})();
