/* #334 会议主页：三块数据都走现有接口，不造静态数据。
 * - 排期：/api/meeting/list（starts_at/state）
 * - 待办：/api/host/minutes/list 逐场 /api/host/minutes/actions（status != done）
 *        勾完成 → PATCH，并回读 /api/host/minutes 确认纪要正文同步
 * - 最近三场：/api/meeting/list + /api/host/minutes/list，结论取纪要
 *   Markdown 的「## 结论（decision）」段首句
 */
(function () {
    'use strict';

    var API = {
        meetings: '/api/meeting/list',
        minutesList: '/api/host/minutes/list',
        minutesDoc: '/api/host/minutes',
        actions: '/api/host/minutes/actions'
    };
    var MAX_SCHEDULE = 6;
    var RECENT_LIMIT = 3;
    var CONCLUSION_LIMIT = 3;
    var ACTION_CONCURRENCY = 4;
    var ACTION_WINDOW = 30;

    var ui = {
        scheduleBody: document.getElementById('scheduleBody'),
        scheduleCount: document.getElementById('scheduleCount'),
        scheduleSub: document.getElementById('scheduleSub'),
        actionsBody: document.getElementById('actionsBody'),
        actionsCount: document.getElementById('actionsCount'),
        actionsSub: document.getElementById('actionsSub'),
        recentBody: document.getElementById('recentBody'),
        recentCount: document.getElementById('recentCount'),
        toast: document.getElementById('homeToast')
    };

    /* ── 通用小工具 ─────────────────────────────────────── */
    function el(tag, cls, text) {
        var node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function setState(body, state) {
        body.setAttribute('data-state', state);
    }

    function clear(body) {
        while (body.firstChild) body.removeChild(body.firstChild);
    }

    function setCount(node, n, unit) {
        node.textContent = String(n) + ' ' + (unit || '项');
        node.setAttribute('aria-label', '共 ' + n + ' ' + (unit || '项'));
        node.classList.toggle('is-zero', n === 0);
    }

    function tokenHeaders() {
        var token = window.KunyuControlToken && window.KunyuControlToken.get
            ? window.KunyuControlToken.get() : '';
        return token ? { 'X-Control-Token': token } : {};
    }

    async function requestJson(url, init) {
        var options = Object.assign({ cache: 'no-store' }, init || {});
        options.headers = Object.assign({}, tokenHeaders(), options.headers || {});
        try {
            var response = await fetch(url, options);
            var payload = null;
            try { payload = await response.json(); } catch (e) { payload = null; }
            return { ok: response.ok, status: response.status, json: payload };
        } catch (e) {
            return { ok: false, status: 0, json: null, network: true };
        }
    }

    async function requestText(url) {
        try {
            var response = await fetch(url, { cache: 'no-store', headers: tokenHeaders() });
            var text = response.ok ? await response.text() : '';
            return { ok: response.ok, status: response.status, text: text };
        } catch (e) {
            return { ok: false, status: 0, text: '' };
        }
    }

    function dataOf(result) {
        return (result && result.json && result.json.data) || null;
    }

    function errorLabel(result, action) {
        if (!result) return action + '失败';
        if (result.network || result.status === 0) return action + '失败：网络不可达';
        return action + '失败（HTTP ' + result.status + '）';
    }

    function toast(message, bad) {
        var node = ui.toast;
        node.textContent = message;
        node.classList.toggle('is-bad', !!bad);
        node.classList.add('is-visible');
        clearTimeout(toast.timer);
        toast.timer = setTimeout(function () {
            node.classList.remove('is-visible');
        }, 2600);
    }

    /* ── 时间 ───────────────────────────────────────────── */
    function startOfDay(date) {
        return new Date(date.getFullYear(), date.getMonth(), date.getDate());
    }

    function addDays(date, days) {
        return new Date(date.getFullYear(), date.getMonth(), date.getDate() + days);
    }

    function pad(n) { return (n < 10 ? '0' : '') + n; }

    function clockOf(date) { return pad(date.getHours()) + ':' + pad(date.getMinutes()); }

    function weekdayOf(date) {
        return ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][date.getDay()];
    }

    function dayLabel(date, today) {
        var diff = Math.round((startOfDay(date) - today) / 86400000);
        if (diff === 0) return '今天';
        if (diff === 1) return '明天';
        if (diff === -1) return '昨天';
        return (date.getMonth() + 1) + '月' + date.getDate() + '日';
    }

    function formatWhen(ms, now) {
        var then = new Date(Number(ms));
        if (!isFinite(then.getTime())) return '';
        var today = startOfDay(now || new Date());
        var diff = Math.round((startOfDay(then) - today) / 86400000);
        var label = dayLabel(then, today);
        var when = label + ' ' + clockOf(then);
        if (diff !== 0) when += ' · ' + weekdayOf(then);
        return when;
    }

    /** 本周窗口：今天 00:00（含当天已开的会）到本周日 24:00 前。 */
    function scheduleWindow(now) {
        var today = startOfDay(now || new Date());
        var dow = today.getDay() || 7;            // 周一=1 … 周日=7
        var end = addDays(today, 8 - dow);         // 下周一 00:00（不含）
        return { start: today, end: end };
    }

    function meetingTime(record) {
        var starts = Number(record && record.starts_at);
        if (isFinite(starts) && starts > 0) return starts;
        if (!record || record.state === 'starting' || record.state === 'cancelled') return null;
        var started = Number(record.started_at);
        return isFinite(started) && started > 0 ? started : null;
    }

    function stateOf(record) {
        var state = String((record && record.state) || '');
        if (state === 'starting') return { label: '未开始', cls: 'is-pending' };
        if (state === 'live' || state === 'closing') return { label: '进行中', cls: 'is-live' };
        if (state === 'cancelled') return { label: '已取消', cls: 'is-muted' };
        return { label: '已结束', cls: 'is-closed' };
    }

    function looksLikeRawId(value) {
        var s = String(value || '').trim();
        return /^[0-9a-f]{16,}$/i.test(s) || /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(s);
    }

    function meetingTitle(record, fallback) {
        var title = String((record && record.title) || '').trim();
        if (title && !looksLikeRawId(title)) return title;
        var eventId = String((record && record.event_id) || '').trim();
        if (eventId && !looksLikeRawId(eventId)) return eventId;
        var fb = String(fallback || '').trim();
        if (fb && !looksLikeRawId(fb)) return fb;
        var raw = title || eventId || fb;
        return raw ? ('未命名会议 · #' + raw.slice(0, 6)) : '未命名会议';
    }

    /* ── 结论解析：纪要 Markdown 的「## 结论（decision）」段 ─── */
    function firstSentence(text) {
        var body = String(text || '').trim();
        var stop = body.search(/[。！？!?]/);
        if (stop >= 0) body = body.slice(0, stop);
        return body.trim();
    }

    function parseConclusions(markdown, limit) {
        var cap = limit || CONCLUSION_LIMIT;
        var lines = String(markdown || '').split(/\r?\n/);
        var inSection = false;
        var out = [];
        for (var i = 0; i < lines.length; i += 1) {
            var line = lines[i].trim();
            if (line.indexOf('## ') === 0) {
                inSection = line.indexOf('结论') !== -1;
                continue;
            }
            if (!inSection) continue;
            if (line.indexOf('- ') !== 0 && line.indexOf('* ') !== 0) continue;
            var body = line.slice(2);
            var cut = body.indexOf('｜');
            var first = firstSentence(cut >= 0 ? body.slice(0, cut) : body);
            if (!first || first === '未识别到') continue;
            out.push(first);
            if (out.length >= cap) break;
        }
        return out;
    }

    /** PATCH 后回读纪要：该条待办所在行必须带「状态：已完成」。 */
    function minutesHasDone(markdown, text) {
        var needle = String(text || '').trim();
        if (!needle) return false;
        var lines = String(markdown || '').split(/\r?\n/);
        for (var i = 0; i < lines.length; i += 1) {
            var line = lines[i];
            if (line.indexOf(needle) !== -1 && /状态[：:]\s*已完成/.test(line)) return true;
        }
        return false;
    }

    /* ── 骨架 / 空态 / 错误态 ───────────────────────────── */
    function showSkeleton(body, kind) {
        clear(body);
        setState(body, 'loading');
        var box = el('div', 'skeleton');
        box.setAttribute('aria-hidden', 'true');
        if (kind === 'recent') {
            box.appendChild(el('span', 'skel skel-title'));
            for (var r = 0; r < 3; r += 1) {
                var row = el('div', 'skel-row');
                row.appendChild(el('span', 'skel skel-line' + (r === 1 ? ' short' : '')));
                box.appendChild(row);
            }
        } else {
            for (var i = 0; i < 3; i += 1) {
                var line = el('div', 'skel-row');
                line.appendChild(el('span', 'skel ' + (kind === 'actions' ? 'skel-dot' : 'skel-time')));
                line.appendChild(el('span', 'skel skel-line' + (i === 2 ? ' short' : '')));
                box.appendChild(line);
            }
        }
        body.appendChild(box);
        body.appendChild(hiddenNote('正在加载…'));
    }

    function hiddenNote(text) {
        var note = el('p', 'sr-only', text);
        return note;
    }

    function showEmpty(body, opts) {
        clear(body);
        setState(body, 'empty');
        var box = el('div', 'empty');
        box.appendChild(el('div', 'empty-title', opts.title));
        if (opts.sub) box.appendChild(el('div', 'empty-sub', opts.sub));
        if (opts.action) {
            var link = el('a', 'btn btn-primary', opts.actionLabel || '去看看');
            link.href = opts.action;
            if (opts.target) {
                link.target = '_blank';
                link.rel = 'noopener';
            }
            box.appendChild(link);
        }
        body.appendChild(box);
    }

    function showError(body, message, retry) {
        clear(body);
        setState(body, 'error');
        var box = el('div', 'error');
        box.appendChild(el('div', 'error-title', '读取失败'));
        box.appendChild(el('div', 'error-sub', message));
        var button = el('button', 'btn btn-ghost', '重试');
        button.type = 'button';
        button.addEventListener('click', retry);
        box.appendChild(button);
        body.appendChild(box);
    }

    /* ── 排期 ───────────────────────────────────────────── */
    function minutesIndex(items) {
        var map = {};
        (items || []).forEach(function (item) {
            var id = String(item.meeting_id || '');
            if (!id) return;
            if (!map[id] || Number(item.mtime || 0) > Number(map[id].mtime || 0)) map[id] = item;
        });
        return map;
    }

    function scheduleCandidates(meetings, now) {
        var win = scheduleWindow(now);
        var out = [];
        (meetings || []).forEach(function (record) {
            var state = String(record && record.state || '');
            if (state === 'cancelled') return;
            var ts = meetingTime(record);
            var live = state === 'live' || state === 'closing';
            if (ts === null && !live) return;
            if (!live && (ts < win.start.getTime() || ts >= win.end.getTime())) return;
            out.push({ record: record, ts: ts === null ? now.getTime() : ts, live: live });
        });
        out.sort(function (a, b) { return a.ts - b.ts; });
        return out;
    }

    function renderSchedule(meetings, minutesItems, failure) {
        if (failure || !meetings) {
            setCount(ui.scheduleCount, 0, '场');
            ui.scheduleSub.textContent = '按预约时间排序，最多 6 场';
            showError(ui.scheduleBody, errorLabel(failure, '读取排期'), loadSchedule);
            return;
        }
        var index = minutesIndex(minutesItems);
        var candidates = scheduleCandidates(meetings, new Date());
        var truncated = Math.max(0, candidates.length - MAX_SCHEDULE);
        var shown = candidates.slice(0, MAX_SCHEDULE);
        clear(ui.scheduleBody);
        setState(ui.scheduleBody, 'ready');
        setCount(ui.scheduleCount, shown.length, '场');
        ui.scheduleSub.textContent = shown.length
            ? '今天起至本周日 · 最多 6 场'
            : '今天起至本周日';

        if (!shown.length) {
            showEmpty(ui.scheduleBody, {
                title: '今天和本周还没有排期',
                sub: '在主持页预约或直接开一场会，时间会出现在这里。',
                action: './host.html',
                actionLabel: '打开会议主持',
                target: true
            });
            return;
        }

        shown.forEach(function (entry) {
            var record = entry.record;
            var row = el('div', 'sched-row');
            var when = el('div', 'sched-when');
            when.appendChild(el('strong', '', entry.live && !record.starts_at ? '进行中' : dayLabel(new Date(entry.ts), startOfDay(new Date()))));
            when.appendChild(el('span', '', clockOf(new Date(entry.ts))));
            row.appendChild(when);

            var mine = index[String(record.instance_id || '')];
            var main = el('div', 'sched-title');
            main.appendChild(el('div', 'sched-name', meetingTitle(record, (mine && mine.title) || record.instance_id)));
            var chips = el('div', 'sched-chips');
            var state = stateOf(record);
            chips.appendChild(el('span', 'chip ' + state.cls, state.label));
            if (mine) chips.appendChild(el('span', 'chip is-minutes', '有纪要'));
            main.appendChild(chips);
            row.appendChild(main);

            var links = el('div', 'sched-links');
            if (mine && mine.file) {
                var minutesLink = el('a', 'btn', '查看纪要');
                minutesLink.href = './minutes.html?file=' + encodeURIComponent(mine.file);
                minutesLink.target = '_blank';
                minutesLink.rel = 'noopener';
                links.appendChild(minutesLink);
            }
            var hostLink = el('a', 'btn btn-ghost', record.state === 'live' || record.state === 'closing' ? '进入主持页' : '主持页');
            hostLink.href = record.instance_id
                ? './host.html?session=' + encodeURIComponent(record.instance_id)
                : './host.html';
            hostLink.target = '_blank';
            hostLink.rel = 'noopener';
            links.appendChild(hostLink);
            row.appendChild(links);
            ui.scheduleBody.appendChild(row);
        });

        if (truncated) {
            var note = el('div', 'note');
            note.appendChild(document.createTextNode('还有 ' + truncated + ' 场在本周，完整记录见'));
            var historyLink = el('a', 'note-link', '会议历史');
            historyLink.href = './history.html';
            note.appendChild(historyLink);
            note.appendChild(document.createTextNode('。'));
            ui.scheduleBody.appendChild(note);
        }
    }

    /* ── 待办 ───────────────────────────────────────────── */
    async function collectActions(items) {
        var queue = (items || []).filter(function (item) {
            return String(item.meeting_key || item.meeting_id || '').trim();
        }).slice(0, ACTION_WINDOW);
        var rows = [];
        var failures = [];
        var cursor = 0;

        async function worker() {
            while (cursor < queue.length) {
                var item = queue[cursor];
                cursor += 1;
                var meetingKey = String(item.meeting_key || '').trim();
                var query = meetingKey
                    ? '?meeting_key=' + encodeURIComponent(meetingKey)
                    : '?meeting_id=' + encodeURIComponent(item.meeting_id);
                var result = await requestJson(API.actions + query);
                if (result.status === 404) continue;    // 该场没有可读纪要，不算失败
                if (!result.ok) { failures.push({ item: item, result: result }); continue; }
                var data = dataOf(result);
                var meetingKeyValue = String(data && data.meeting_key || meetingKey || '').trim();
                (data && data.actions || []).forEach(function (action) {
                    if (!action || String(action.status) === 'done') return;
                    rows.push({
                        meetingId: String(item.meeting_id),
                        meetingKey: meetingKeyValue,
                        file: String(item.file || ''),
                        meetingTitle: String(item.title || '').trim() || '未命名会议',
                        meetingTime: Number(item.mtime || 0),
                        itemId: String(action.item_id || ''),
                        index: Number(action.index || 0),
                        text: String(action.text || ''),
                        owner: String(action.owner || ''),
                        due: String(action.due || action.due_iso || ''),
                        status: String(action.status || 'open')
                    });
                });
            }
        }
        var workers = [];
        for (var i = 0; i < Math.min(ACTION_CONCURRENCY, queue.length); i += 1) workers.push(worker());
        await Promise.all(workers);
        return { rows: dedupeActions(rows), failures: failures, scope: queue.length };
    }

    function dedupeActions(rows) {
        var kept = {};
        rows.forEach(function (row) {
            var key = (row.meetingKey || row.meetingId) + '|' + (row.itemId || row.index);
            var prev = kept[key];
            // 同一场会有多份纪要时，保留 mtime 最新的那份作为「回纪要」入口。
            if (!prev || row.meetingTime >= prev.meetingTime) kept[key] = row;
        });
        return Object.keys(kept).map(function (key) { return kept[key]; })
            .sort(function (a, b) {
                if (b.meetingTime !== a.meetingTime) return b.meetingTime - a.meetingTime;
                return a.index - b.index;
            });
    }

    function actionMeta(row) {
        var meta = el('div', 'act-meta');
        meta.appendChild(el('span', '', '来源'));
        var source = el('a', '', row.meetingTitle);
        source.href = row.file
            ? './minutes.html?file=' + encodeURIComponent(row.file)
            : './minutes.html';
        source.target = '_blank';
        source.rel = 'noopener';
        meta.appendChild(source);
        meta.appendChild(el('span', 'sep', '·'));
        meta.appendChild(el('span', '', '负责人 ' + (row.owner || '待确认')));
        meta.appendChild(el('span', 'sep', '·'));
        meta.appendChild(el('span', '', '截止 ' + (row.due || '未定')));
        if (row.status === 'blocked') {
            meta.appendChild(el('span', 'chip is-live', '阻塞'));
        } else if (row.status === 'disputed') {
            meta.appendChild(el('span', 'chip', '有冲突'));
        }
        return meta;
    }

    function buildActionRow(row) {
        var node = el('div', 'act-row');
        node.setAttribute('data-meeting', row.meetingId);
        node.setAttribute('data-meeting-key', row.meetingKey || '');
        node.setAttribute('data-item', row.itemId);

        var check = el('label', 'act-check');
        var input = document.createElement('input');
        input.type = 'checkbox';
        input.setAttribute('aria-label', '标记完成：' + row.text);
        if (row.status === 'disputed') {
            input.disabled = true;
            check.classList.add('is-conflict');
            input.title = '该项有冲突，请回原纪要人工核对';
        } else {
            input.addEventListener('change', function () {
                if (input.checked) markDone(row, node, input, check);
            });
        }
        check.appendChild(input);
        node.appendChild(check);

        var main = el('div', 'act-main');
        var text = el('div', 'act-text', row.text);
        main.appendChild(text);
        main.appendChild(actionMeta(row));
        node.appendChild(main);

        var links = el('div', 'act-links');
        var back = el('a', 'btn btn-ghost btn-sm', '回纪要');
        back.href = row.file ? './minutes.html?file=' + encodeURIComponent(row.file) : './minutes.html';
        back.target = '_blank';
        back.rel = 'noopener';
        links.appendChild(back);
        node.appendChild(links);
        return node;
    }

    async function markDone(row, node, input, check) {
        input.disabled = true;
        check.classList.add('is-busy');
        var result = await requestJson(API.actions, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ meeting_id: row.meetingId, meeting_key: row.meetingKey,
                item_id: row.itemId, status: 'done' })
        });
        check.classList.remove('is-busy');
        var data = dataOf(result);
        var item = data && data.item;
        var wrongMeeting = data && data.meeting_key && row.meetingKey
            && String(data.meeting_key) !== row.meetingKey;
        if (!result.ok || !item || String(item.status) !== 'done' || wrongMeeting) {
            input.checked = false;
            input.disabled = row.status === 'disputed';
            var message = wrongMeeting ? '待办已更新到别的场次，请刷新后重试'
                : ((result.json && result.json.message) || errorLabel(result, '更新待办'));
            toast(message, true);
            return;
        }

        node.classList.add('is-done');
        node.querySelector('.act-text').classList.add('is-done');
        input.checked = true;
        input.disabled = true;
        var remaining = countOpenRows();
        setCount(ui.actionsCount, remaining, '条');
        toast('已完成 · 已写回原纪要');

        var verified = await verifyMinutesDone(row);
        if (verified === false) {
            toast('待办已更新，但纪要正文未同步；请打开原纪要核对', true);
        }
        setTimeout(function () {
            if (node.parentNode) node.parentNode.removeChild(node);
            if (!ui.actionsBody.querySelector('.act-row')) renderActionsEmpty();
        }, 420);

        var next = ui.actionsBody.querySelector('.act-check input:not(:disabled)');
        if (next) setTimeout(function () { next.focus(); }, 60);
    }

    async function verifyMinutesDone(row) {
        var query = row.file
            ? '?file=' + encodeURIComponent(row.file)
            : '?meeting_id=' + encodeURIComponent(row.meetingId);
        var result = await requestText(API.minutesDoc + query);
        if (!result.ok) return null;               // 读不到正文就不下结论
        return minutesHasDone(result.text, row.text);
    }

    function countOpenRows() {
        return ui.actionsBody.querySelectorAll('.act-row:not(.is-done)').length;
    }

    function renderActionsEmpty() {
        setCount(ui.actionsCount, 0, '条');
        showEmpty(ui.actionsBody, {
            title: '没有未完成的待办',
            sub: '纪要里的待办勾完成后会从这里消失；新的待办会在纪要生成后出现。',
            action: './minutes.html',
            actionLabel: '打开最近纪要',
            target: true
        });
    }

    function renderActions(items, failure) {
        if (failure || !items) {
            setCount(ui.actionsCount, 0, '条');
            showError(ui.actionsBody, errorLabel(failure, '读取纪要列表'), loadActions);
            return;
        }
        return collectActions(items).then(function (result) {
            var rows = result.rows;
            clear(ui.actionsBody);
            setState(ui.actionsBody, 'ready');
            setCount(ui.actionsCount, rows.length, '条');
            ui.actionsSub.textContent = items.length
                ? '跨最近 ' + result.scope + ' 场有纪要会议 · 勾完成会写回原纪要'
                : '跨会议聚合 · 勾完成会写回原纪要';
            if (!rows.length) {
                renderActionsEmpty();
                if (result.failures.length) {
                    toast('有 ' + result.failures.length + ' 场待办读取失败，可稍后刷新', true);
                }
                return;
            }
            rows.forEach(function (row) { ui.actionsBody.appendChild(buildActionRow(row)); });
            if (result.failures.length) {
                var failedStatus = result.failures[0].result
                    ? (result.failures[0].result.status || 0) : 0;
                var note = el('div', 'note', '有 ' + result.failures.length +
                    ' 场待办读取失败（HTTP ' + failedStatus + '），其余已显示。');
                ui.actionsBody.appendChild(note);
            }
        });
    }

    /* ── 最近三场 ───────────────────────────────────────── */
    function recentCandidates(meetings, minutesItems) {
        var out = [];
        var seen = {};
        (meetings || []).forEach(function (record) {
            var state = String(record && record.state || '');
            if (state === 'starting' || state === 'cancelled') return;
            var id = String(record.instance_id || '');
            if (!id || seen[id]) return;
            var ts = Number(record.ended_at || record.started_at || record.starts_at || 0);
            seen[id] = true;
            out.push({ id: id, record: record, ts: ts, minutes: null });
        });
        (minutesItems || []).forEach(function (item) {
            var id = String(item.meeting_id || '');
            if (!id) return;
            if (seen[id]) {
                out.forEach(function (entry) { if (entry.id === id) entry.minutes = item; });
                return;
            }
            seen[id] = true;
            out.push({
                id: id, record: null, ts: Number(item.mtime || 0), minutes: item
            });
        });
        out.sort(function (a, b) { return b.ts - a.ts; });
        return out.slice(0, RECENT_LIMIT);
    }

    function recentItem(entry) {
        var record = entry.record || {};
        var minutes = entry.minutes;
        var node = el('div', 'recent-item');

        var top = el('div', 'recent-top');
        var left = el('div', 'recent-main');
        var title = meetingTitle(record, minutes && minutes.title ? minutes.title : '未命名会议');
        left.appendChild(el('div', 'recent-name', title));
        var when = formatWhen(entry.ts, new Date());
        left.appendChild(el('div', 'recent-when', when ? when + ' · ' + stateOf(record).label : stateOf(record).label));
        top.appendChild(left);

        var chips = el('div', 'recent-chips');
        chips.appendChild(el('span', 'chip ' + (minutes ? 'is-minutes' : ''), minutes ? '有纪要' : '无纪要'));
        top.appendChild(chips);
        node.appendChild(top);

        if (!minutes) {
            node.appendChild(el('div', 'recent-none', '本场尚未生成纪要，结束后可自动生成。'));
            return node;
        }

        var list = el('ul', 'recent-list');
        node.appendChild(list);
        var meta = el('div', 'recent-none', '正在读取结论…');
        node.appendChild(meta);
        var foot = el('div', 'recent-foot');
        var link = el('a', 'btn btn-ghost btn-sm', '查看全文');
        link.href = './minutes.html?file=' + encodeURIComponent(minutes.file);
        link.target = '_blank';
        link.rel = 'noopener';
        foot.appendChild(link);
        node.appendChild(foot);

        requestText(API.minutesDoc + '?file=' + encodeURIComponent(minutes.file)).then(function (result) {
            if (!node.parentNode) return;
            if (!result.ok) {
                meta.textContent = '结论读取失败（HTTP ' + result.status + '），可查看全文';
                return;
            }
            var points = parseConclusions(result.text, CONCLUSION_LIMIT);
            if (!points.length) {
                meta.textContent = '本场没有识别到结论，可查看全文';
                return;
            }
            meta.parentNode.removeChild(meta);
            points.forEach(function (point) {
                var li = document.createElement('li');
                li.appendChild(el('span', '', point));
                list.appendChild(li);
            });
            if (points.length < CONCLUSION_LIMIT) {
                var note = el('div', 'recent-none', '本场只有 ' + points.length + ' 条结论');
                node.insertBefore(note, foot);
            }
        });
        return node;
    }

    function renderRecent(meetings, minutesItems, meetingFailure, minutesFailure) {
        if ((meetingFailure || !meetings) && (minutesFailure || !minutesItems)) {
            setCount(ui.recentCount, 0, '场');
            showError(ui.recentBody,
                errorLabel(meetingFailure || minutesFailure, '读取最近会议'), loadRecent);
            return;
        }
        var entries = recentCandidates(meetings, minutesItems);
        clear(ui.recentBody);
        setState(ui.recentBody, 'ready');
        setCount(ui.recentCount, entries.length, '场');
        if (!entries.length) {
            showEmpty(ui.recentBody, {
                title: '还没有可回顾的会议',
                sub: '结束一场会并生成纪要后，最近三场会出现在这里。',
                action: './host.html',
                actionLabel: '打开会议主持',
                target: true
            });
            return;
        }
        entries.forEach(function (entry) { ui.recentBody.appendChild(recentItem(entry)); });
    }

    /* ── 启动 / 重试 ───────────────────────────────────── */
    async function loadSchedule() {
        showSkeleton(ui.scheduleBody, 'schedule');
        var [meetings, minutes] = await Promise.all([requestJson(API.meetings), requestJson(API.minutesList)]);
        renderSchedule(
            meetings.ok ? (dataOf(meetings) || {}).meetings || [] : null,
            minutes.ok ? (dataOf(minutes) || {}).items || [] : null,
            meetings.ok ? null : meetings);
    }

    async function loadActions() {
        showSkeleton(ui.actionsBody, 'actions');
        var result = await requestJson(API.minutesList);
        return renderActions(
            result.ok ? (dataOf(result) || {}).items || [] : null,
            result.ok ? null : result);
    }

    async function loadRecent() {
        showSkeleton(ui.recentBody, 'recent');
        var [meetings, minutes] = await Promise.all([requestJson(API.meetings), requestJson(API.minutesList)]);
        renderRecent(
            meetings.ok ? (dataOf(meetings) || {}).meetings || [] : null,
            minutes.ok ? (dataOf(minutes) || {}).items || [] : null,
            meetings.ok ? null : meetings,
            minutes.ok ? null : minutes);
    }

    window.MeetingsHome = {
        parseConclusions: parseConclusions,
        firstSentence: firstSentence,
        minutesHasDone: minutesHasDone,
        formatWhen: formatWhen,
        scheduleWindow: scheduleWindow,
        scheduleCandidates: scheduleCandidates,
        recentCandidates: recentCandidates
    };

    loadSchedule();
    loadActions();
    loadRecent();
})();
