/* Pre-meeting brief card for host.html (#333).
 *
 * Pure helpers are exported for node tests; the controller only touches the
 * DOM/network when `init()` is called by the host page. No timer is created:
 * host.html's existing status poll calls `tick()` and the controller refreshes
 * its own data at a low, fixed interval.
 */
(function (root, factory) {
    const api = factory();
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.KunyuHostBrief = api;
})(typeof window !== 'undefined' ? window : globalThis, function () {
    'use strict';

    const REFRESH_MS = 30 * 60 * 1000;
    const FETCH_TIMEOUT_MS = 8000;
    const MAX_CONCLUSIONS = 3;
    const MAX_ACTIONS = 3;
    const MAX_AGENDA = 6;
    const MAX_BRIEF_ITEMS = 5;

    const NUMBER_RE = /(?:\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2})?|\d+(?:\.\d+)?\s*(?:%|％|万元|万|亿元|亿|元|分钟|小时|天|周|个?月|年|日|点|时|GB|MB|人|台|套|次|倍)|V\d+(?:\.\d+)*)/i;
    const NAME_RE = /(负责人|主持人|主讲人|主讲|客户|联系人|总经理|副总经理|经理|总监|老师|先生|女士|嘉宾|演讲人|参会人|参会|CEO|CTO|COO|院长|主任|部长|团队|公司)/i;
    const GAP_SECTION_RE = /(未覆盖|没有覆盖|缺口|待补|资料没有|待确认问题)/;
    const SKIP_VALUE_RE = /^(待确认|未确认|待定|TBD|暂无|未知)$/i;
    const FACT_SECTION_RE = /(关键数字|关键信息|要点|摘要|数字|日期|负责人|结论)/;

    function cleanText(value, max) {
        let text = String(value == null ? '' : value).replace(/\s+/g, ' ').trim();
        text = text.replace(/[。；;，,、]+$/, '');
        if (max && text.length > max) text = text.slice(0, max - 1).replace(/\s+$/, '') + '…';
        return text;
    }

    function briefItemText(raw) {
        const text = String(raw || '')
            .replace(/^[-*·]\s+/, '')
            .replace(/^\d+[.)、]\s+/, '')
            .replace(/^[「『"']|[」』"']$/g, '')
            .trim();
        if (text.length < 5 || text.length > 180) return '';
        if (/^未识别|^无$|^暂无$/.test(text)) return '';
        if (SKIP_VALUE_RE.test(text.replace(/^[^：:]{1,12}[：:]/, '').trim())) return '';
        if (text.startsWith('|') || text.includes('|')) return '';
        return text;
    }

    /* Return 3-5 sourced facts from the generated brief Markdown. */
    function parseBriefMarkdown(markdown, options) {
        const limit = Math.max(1, Number((options || {}).limit) || MAX_BRIEF_ITEMS);
        const lines = String(markdown || '').replace(/\r\n/g, '\n').split('\n');
        let section = '';
        const candidates = [];
        lines.forEach((line, order) => {
            const raw = line.trim();
            if (!raw) return;
            if (/^#\s+/.test(raw)) return;
            if (/^##\s+/.test(raw)) {
                section = raw.replace(/^##\s+/, '').trim();
                return;
            }
            if (/^(```|~~~|>)/.test(raw)) return;
            if (GAP_SECTION_RE.test(section)) return;
            const text = briefItemText(raw);
            if (!text) return;
            let score = 0;
            if (NUMBER_RE.test(text)) score += 3;
            if (NAME_RE.test(text)) score += 2;
            if (FACT_SECTION_RE.test(section)) score += 1;
            if (score < 2) return;
            candidates.push({
                text,
                source: cleanText(section, 40) || '会议资料简报',
                score,
                order,
            });
        });
        const seen = new Set();
        const items = [];
        candidates.sort((a, b) => b.score - a.score || a.order - b.order);
        for (const item of candidates) {
            if (seen.has(item.text)) continue;
            seen.add(item.text);
            items.push({ text: item.text, source: item.source });
            if (items.length >= limit) break;
        }
        items.sort((a, b) => {
            const ai = candidates.find(x => x.text === a.text);
            const bi = candidates.find(x => x.text === b.text);
            return (ai ? ai.order : 0) - (bi ? bi.order : 0);
        });
        return { items, total: candidates.length, empty: items.length === 0 };
    }

    /* Most recent finished meeting, never the one currently open in this tab. */
    function pickPriorMeeting(items, currentIds) {
        const blocked = new Set((Array.isArray(currentIds) ? currentIds : [currentIds])
            .map(x => String(x == null ? '' : x).trim()).filter(Boolean));
        const rows = (Array.isArray(items) ? items : [])
            .filter(item => item && item.file && !blocked.has(String(item.meeting_id || '').trim()))
            .slice();
        rows.sort((a, b) => (Number(b.mtime) || 0) - (Number(a.mtime) || 0));
        return rows[0] || null;
    }

    /* One-line opening, assembled only from real prior/action/agenda text. */
    function buildOpeningLine(context) {
        const ctx = context || {};
        const conclusion = cleanText(ctx.conclusion, 52);
        const action = cleanText(ctx.action, 36);
        const agendaTitle = cleanText(ctx.agendaTitle, 30);
        const date = cleanText(ctx.date, 12);
        const stamp = date ? `（${date}）` : '';
        const actionAsk = action
            ? (/^(确认|核对|对齐|跟进|推进|评审|验收|排期)/.test(action) ? `本场先${action}` : `本场先确认「${action}」`)
            : '';
        if (conclusion && actionAsk) {
            return `上次${stamp}定了「${conclusion}」；${actionAsk}。`;
        }
        if (conclusion) {
            return agendaTitle
                ? `上次${stamp}定了「${conclusion}」；本场先确认「${agendaTitle}」的目标。`
                : `上次${stamp}定了「${conclusion}」；本场先对齐议程目标。`;
        }
        if (action) {
            return `上场还有待办：${action}；本场先确认进度和责任人。`;
        }
        if (agendaTitle) {
            return `本场从「${agendaTitle}」开始，先确认目标和到会人。`;
        }
        return '先确认本场目标和到会人，再进入议程。';
    }

    function agendaPoints(item) {
        if (!item || typeof item !== 'object') return '';
        const goal = cleanText(item.goal, 90);
        if (goal) return goal;
        const notes = cleanText(item.notes, 90);
        if (notes) return notes;
        const done = item.done_when;
        if (Array.isArray(done) && done.length) {
            return cleanText(done.map(x => cleanText(x, 40)).filter(Boolean).join('；'), 90);
        }
        return cleanText(item.cue, 90);
    }

    function normalizeAgenda(items) {
        return (Array.isArray(items) ? items : []).map((item, index) => {
            if (typeof item === 'string') {
                return { index, title: cleanText(item, 60), minutes: 5, points: '', status: '' };
            }
            return {
                index,
                title: cleanText(item && item.title, 60) || '未命名议程',
                minutes: Math.max(1, Number(item && item.minutes) || 1),
                points: agendaPoints(item),
                status: String((item && item.status) || ''),
                speaker: cleanText(item && item.speaker, 20),
            };
        });
    }

    function openActionCount(rows) {
        return (Array.isArray(rows) ? rows : [])
            .filter(row => row && String(row.status || 'open') !== 'done')
            .length;
    }

    function openActions(rows) {
        return (Array.isArray(rows) ? rows : [])
            .filter(row => row && String(row.status || 'open') !== 'done')
            .slice(0, MAX_ACTIONS);
    }

    function statusLabel(status) {
        return { blocked: '阻塞', disputed: '有冲突', open: '待办' }[status] || '';
    }

    function hostBriefApi() {
        const state = {
            mounted: false,
            seq: 0,
            expanded: true,
            userOverride: false,
            autoCollapsed: false,
            wasRunning: null,
            lastLoad: 0,
            contextKey: '',
            loaded: false,
            running: false,
            prior: null,
            conclusions: [],
            actions: [],
            openActionCount: 0,
            agenda: [],
            agendaSource: '',
            agendaExpanded: false,
            briefItems: [],
            briefReady: false,
            errors: 0,
            loading: false,
        };
        let opts = {};
        let root = null;
        let els = {};

        function pick(id) {
            return document.getElementById(id);
        }

        function el(tag, cls, text) {
            const node = document.createElement(tag);
            if (cls) node.className = cls;
            if (text !== undefined && text !== null) node.textContent = String(text);
            return node;
        }

        function authHeaders(headers) {
            const next = Object.assign({}, headers || {});
            next['X-Kunyu-Brief'] = '1';
            try {
                const token = window.KunyuControlToken && window.KunyuControlToken.get();
                if (token) next['X-Control-Token'] = token;
            } catch (e) { /* tokenless deployment */ }
            return next;
        }

        async function fetchJson(url) {
            const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
            const timer = controller ? setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS) : null;
            try {
                const response = await fetch(url, {
                    cache: 'no-store',
                    headers: authHeaders(),
                    signal: controller ? controller.signal : undefined,
                });
                const data = await response.json().catch(() => ({}));
                if (!response.ok || (data && data.code !== 0 && data.code !== undefined)) {
                    const error = new Error((data && data.message) || ('HTTP ' + response.status));
                    error.status = response.status;
                    throw error;
                }
                return data.data === undefined ? data : data.data;
            } finally {
                clearTimeout(timer);
            }
        }

        async function fetchText(url) {
            const response = await fetch(url, { cache: 'no-store', headers: authHeaders() });
            if (!response.ok) throw new Error('HTTP ' + response.status);
            return response.text();
        }

        function setStatus(text, tone) {
            if (!els.status) return;
            els.status.textContent = text;
            els.status.dataset.tone = tone || '';
        }

        function setSkeleton(block, on) {
            if (block) block.classList.toggle('is-skeleton', !!on);
        }

        function clear(node) {
            if (node) node.replaceChildren();
        }

        function sourceButton(text, onClick, title) {
            const button = el('button', 'kt-brief-source', text);
            button.type = 'button';
            if (title) button.title = title;
            if (onClick) button.addEventListener('click', onClick);
            else button.disabled = true;
            return button;
        }

        function emptyLine(parent, text, action) {
            const box = el('div', 'kt-brief-empty');
            box.append(el('span', '', text));
            if (action) {
                const button = el('button', 'kt-link kt-link-btn', action.label);
                button.type = 'button';
                button.addEventListener('click', action.onClick);
                box.append(button);
            }
            parent.append(box);
        }

        function itemRow(text, meta, extra) {
            const row = el('li', 'kt-brief-item');
            const body = el('div', 'kt-brief-item-main');
            body.append(el('div', 'kt-brief-text', text));
            if (meta) body.append(el('div', 'kt-brief-meta', meta));
            row.append(body);
            if (extra) row.append(extra);
            return row;
        }

        function renderPrior() {
            if (!els.priorConclusions || !els.priorActions) return;
            setSkeleton(els.prior, false);
            clear(els.priorConclusions);
            clear(els.priorActions);
            if (state.priorError && !state.prior) {
                emptyLine(els.priorConclusions, '上场纪要暂时读不到。', {
                    label: '重试',
                    onClick: () => loadAll(true),
                });
                if (els.priorSource) els.priorSource.hidden = true;
                return;
            }
            if (!state.prior) {
                emptyLine(els.priorConclusions, '这是第一场会；结束后会自动沉淀结论和待办。');
                if (els.priorSource) els.priorSource.hidden = true;
                return;
            }
            const prior = state.prior;
            if (els.priorSource) {
                els.priorSource.hidden = false;
                els.priorSource.replaceChildren(sourceButton(
                    (prior.date || '上一场') + ' · 纪要',
                    () => opts.openMinutes && opts.openMinutes(prior.file),
                    (prior.title || '上一场会议') + ' · 打开纪要（不离开本页）'));
            }
            if (state.conclusions.length) {
                state.conclusions.forEach(text => {
                    els.priorConclusions.append(itemRow(text, '', null));
                });
            } else if (state.conclusionsError) {
                emptyLine(els.priorConclusions, '上一场纪要正文暂时读不到。', {
                    label: '重试',
                    onClick: () => loadAll(true),
                });
            } else {
                emptyLine(els.priorConclusions, '上一场没有识别到明确结论。');
            }
            if (state.actions.length) {
                state.actions.forEach(row => {
                    const meta = [statusLabel(row.status), row.owner ? '负责人：' + row.owner : '',
                        row.due ? '截止：' + row.due : ''].filter(Boolean).join(' · ');
                    els.priorActions.append(itemRow(cleanText(row.text, 80), meta, null));
                });
            } else if (state.actionsError) {
                emptyLine(els.priorActions, '待办接口暂时不可用。', {
                    label: '重试',
                    onClick: () => loadAll(true),
                });
            } else {
                emptyLine(els.priorActions, '上一场没有未完成待办。');
            }
            updateReopenLabel();
        }

        function renderAgenda() {
            if (!els.agendaList) return;
            setSkeleton(els.agenda, false);
            clear(els.agendaList);
            const items = state.agenda;
            if (els.agendaSource) {
                els.agendaSource.hidden = !items.length;
                els.agendaSource.replaceChildren(el('span', 'kt-brief-source is-static',
                    state.agendaSource || '本场议程'));
            }
            if (!items.length) {
                emptyLine(els.agendaList, '本场还没有议程。', {
                    label: '去添加议程项',
                    onClick: () => opts.focusAgenda && opts.focusAgenda(),
                });
                if (els.agendaMore) els.agendaMore.hidden = true;
                return;
            }
            const visible = state.agendaExpanded ? items : items.slice(0, MAX_AGENDA);
            visible.forEach(item => {
                const row = el('li', 'kt-brief-agenda-row' + (item.status ? ' is-' + item.status : ''));
                row.append(el('span', 'kt-brief-agenda-no', String(item.index + 1).padStart(2, '0')));
                const main = el('div', 'kt-brief-agenda-main');
                const titleLine = el('div', 'kt-brief-agenda-title-row');
                titleLine.append(el('span', 'kt-brief-agenda-title', item.title));
                titleLine.append(el('span', 'kt-brief-agenda-time', item.minutes + ' 分钟'));
                main.append(titleLine);
                if (item.points) main.append(el('div', 'kt-brief-agenda-points', item.points));
                if (item.speaker) main.append(el('div', 'kt-brief-meta', item.speaker));
                row.append(main);
                if (item.status === 'done' || item.status === 'skipped') {
                    row.append(el('span', 'kt-brief-agenda-state',
                        item.status === 'done' ? '已完成' : '已跳过'));
                }
                els.agendaList.append(row);
            });
            if (els.agendaMore) {
                els.agendaMore.hidden = items.length <= MAX_AGENDA;
                els.agendaMore.textContent = state.agendaExpanded
                    ? '收起，只看前 ' + MAX_AGENDA + ' 项'
                    : '展开全部 ' + items.length + ' 项';
                els.agendaMore.setAttribute('aria-expanded', String(state.agendaExpanded));
            }
        }

        function renderBrief() {
            if (!els.briefList) return;
            setSkeleton(els.brief, false);
            clear(els.briefList);
            const items = state.briefItems;
            if (els.briefSource) {
                els.briefSource.hidden = !items.length;
                els.briefSource.replaceChildren(el('span', 'kt-brief-source is-static',
                    items.length ? '会议资料简报 · ' + items.length + ' 条' : '会议资料'));
            }
            if (state.briefError) {
                emptyLine(els.briefList, '资料简报暂时读不到。', {
                    label: '重试',
                    onClick: () => loadAll(true),
                });
                return;
            }
            if (!state.briefReady) {
                emptyLine(els.briefList, '还没有资料简报。导入 PDF/Word/PPT 或写一张资料卡后自动生成。', {
                    label: '打开会议资料',
                    onClick: () => opts.openMaterials && opts.openMaterials(),
                });
                return;
            }
            if (!items.length) {
                emptyLine(els.briefList, '资料简报里没有可抽取的数字、日期或人名。', {
                    label: '查看资料',
                    onClick: () => opts.openMaterials && opts.openMaterials(),
                });
                return;
            }
            items.forEach(item => {
                const source = el('span', 'kt-brief-source is-static', item.source);
                source.title = '出处：会议资料简报 · ' + item.source;
                els.briefList.append(itemRow(item.text, null, source));
            });
        }

        function renderOpening() {
            if (!els.openingText) return;
            const first = state.conclusions[0] || '';
            const action = state.actions[0] ? state.actions[0].text : '';
            const agendaTitle = state.agenda[0] ? state.agenda[0].title : '';
            const date = state.prior ? (state.prior.date || '') : '';
            const line = buildOpeningLine({ conclusion: first, action, agendaTitle, date });
            els.openingText.textContent = line;
            if (els.copyOpening) els.copyOpening.disabled = !line;
            if (els.openingSource) {
                els.openingSource.textContent = state.prior
                    ? '模板生成 · 上场纪要 + 本场议程'
                    : '模板生成 · 本场议程';
            }
        }

        function renderAll() {
            renderPrior();
            renderAgenda();
            renderBrief();
            renderOpening();
            updateReopenLabel();
        }

        function updateReopenLabel() {
            if (!els.reopenText) return;
            const count = state.openActionCount;
            els.reopenText.textContent = count
                ? '会前 Brief（' + count + ' 条待办）'
                : '会前 Brief';
        }

        function setExpanded(expanded, reason) {
            state.expanded = !!expanded;
            if (root) root.hidden = !state.expanded;
            if (els.collapse) els.collapse.setAttribute('aria-expanded', String(state.expanded));
            if (els.reopen) els.reopen.hidden = state.expanded;
            if (reason === 'meeting') state.autoCollapsed = true;
            if (reason === 'user') state.userOverride = true;
            if (state.expanded && els.title) {
                try { els.title.focus({ preventScroll: true }); } catch (e) { /* noop */ }
            }
        }

        function collapseOnEsc() {
            if (!state.mounted || !state.expanded) return false;
            setExpanded(false, 'user');
            return true;
        }

        function applyContext(ctx) {
            if (!ctx) return;
            const running = !!ctx.running;
            if (running && state.wasRunning !== true) {
                setExpanded(false, 'meeting');
            } else if (!running && state.wasRunning === true && state.autoCollapsed && !state.userOverride) {
                setExpanded(true, 'auto');
                state.autoCollapsed = false;
            }
            state.wasRunning = running;
            state.running = running;
            const agenda = normalizeAgenda(ctx.agenda);
            const fingerprint = JSON.stringify([agenda, ctx.agendaSource]);
            if (fingerprint !== state.agendaFingerprint) {
                state.agendaFingerprint = fingerprint;
                state.agenda = agenda;
                state.agendaSource = ctx.agendaSource || '';
                renderAgenda();
                if (state.loaded) renderOpening();
            }
            const ids = (ctx.currentIds || []).map(String).filter(Boolean).join(',');
            const key = String(ctx.meetingId || '') + '|' + ids;
            if (state.loaded && key !== state.contextKey) {
                state.contextKey = key;
                loadAll(true);
            }
        }

        function tick(ctx) {
            if (!state.mounted) return;
            applyContext(ctx);
            if (!state.loaded && !state.loading) {
                loadAll(true);
            } else if (Date.now() - state.lastLoad >= REFRESH_MS) {
                loadAll(true);
            }
        }

        async function loadBrief(seq) {
            setSkeleton(els.brief, true);
            try {
                const data = await fetchJson('/api/kb/brief?meeting_id=' +
                    encodeURIComponent(String(opts.getContext().meetingId || '')));
                if (seq !== state.seq) return;
                const text = String((data && data.brief_md) || '');
                state.briefReady = !!(data && data.brief_ready) && !!text.trim();
                state.briefItems = state.briefReady ? parseBriefMarkdown(text).items : [];
                state.briefError = '';
            } catch (error) {
                if (seq !== state.seq) return;
                state.briefReady = false;
                state.briefItems = [];
                state.briefError = error;
                state.errors += 1;
            }
            if (seq === state.seq) renderBrief();
        }

        async function loadPrior(seq, context) {
            setSkeleton(els.prior, true);
            let items = [];
            try {
                const data = await fetchJson('/api/host/minutes/list');
                items = (data && data.items) || [];
            } catch (error) {
                if (seq !== state.seq) return;
                state.prior = null;
                state.priorError = error;
                state.conclusions = [];
                state.actions = [];
                state.openActionCount = 0;
                state.conclusionsError = null;
                state.actionsError = null;
                state.errors += 1;
                setStatus('纪要目录暂时不可用', 'warn');
                renderPrior();
                return;
            }
            const prior = pickPriorMeeting(items, context.currentIds || []);
            if (seq !== state.seq) return;
            state.prior = prior;
            state.priorError = null;
            state.conclusions = [];
            state.actions = [];
            state.openActionCount = 0;
            state.conclusionsError = null;
            state.actionsError = null;
            if (!prior) {
                renderPrior();
                return;
            }
            let markdown = '';
            let markdownError = null;
            try {
                markdown = await fetchText('/api/host/minutes?file=' + encodeURIComponent(prior.file));
            } catch (error) {
                markdownError = error;
            }
            let actions = [];
            let actionsError = null;
            try {
                const data = await fetchJson('/api/host/minutes/actions?meeting_id=' +
                    encodeURIComponent(String(prior.meeting_id || '')));
                actions = (data && data.actions) || [];
            } catch (error) {
                actionsError = error;
            }
            if (seq !== state.seq) return;
            const model = markdown && window.parseMinutesMarkdown
                ? window.parseMinutesMarkdown(markdown) : null;
            if (model) {
                state.conclusions = (model.conclusions || []).slice(0, MAX_CONCLUSIONS)
                    .map(text => cleanText(text, 90));
                if (actionsError || !Array.isArray(actions)) {
                    actions = (model.structuredTodos || []).filter(x => x && x.status !== 'done');
                }
            }
            state.conclusionsError = markdownError;
            state.actionsError = actionsError;
            if (actionsError) state.errors += 1;
            state.openActionCount = openActionCount(actions);
            state.actions = openActions(actions).map(row => ({
                text: cleanText(row.text, 90),
                status: String(row.status || 'open'),
                owner: cleanText(row.owner, 20),
                due: cleanText(row.due, 20),
            })).filter(row => row.text);
            renderPrior();
        }

        async function loadAll(force) {
            if (!state.mounted) return;
            if (state.loading) { state.queued = true; return; }
            const context = opts.getContext();
            state.contextKey = String(context.meetingId || '') + '|' +
                (context.currentIds || []).map(String).filter(Boolean).join(',');
            state.loading = true;
            state.lastLoad = Date.now();
            const seq = ++state.seq;
            state.errors = 0;
            setStatus('更新中…', 'loading');
            applyContext(context);
            try {
                await Promise.all([loadPrior(seq, context), loadBrief(seq)]);
            } finally {
                state.loading = false;
            }
            if (seq !== state.seq) return;
            state.loaded = true;
            renderAll();
            const stamp = new Date();
            setStatus('更新于 ' + String(stamp.getHours()).padStart(2, '0') + ':' +
                String(stamp.getMinutes()).padStart(2, '0'),
                state.errors ? 'warn' : '');
            if (state.errors) {
                setStatus(state.errors + ' 处数据暂时不可用', 'warn');
            }
            if (state.queued) {
                state.queued = false;
                loadAll(true);
            }
        }

        function copyText(text) {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                return navigator.clipboard.writeText(text);
            }
            return new Promise((resolve, reject) => {
                try {
                    const area = document.createElement('textarea');
                    area.value = text;
                    area.setAttribute('readonly', '');
                    area.style.position = 'fixed';
                    area.style.opacity = '0';
                    document.body.append(area);
                    area.select();
                    const ok = document.execCommand('copy');
                    area.remove();
                    if (ok) resolve(); else reject(new Error('copy failed'));
                } catch (error) {
                    reject(error);
                }
            });
        }

        function copyOpening() {
            const text = els.openingText ? els.openingText.textContent : '';
            if (!text) return;
            if (els.copyNote) els.copyNote.textContent = '正在复制…';
            Promise.resolve(copyText(text)).then(() => {
                if (els.copyNote) els.copyNote.textContent = '已复制，可直接粘贴给主持';
            }).catch(() => {
                if (els.copyNote) els.copyNote.textContent = '复制失败，请手动选择文字';
            });
        }

        function mount(options) {
            opts = options || {};
            root = pick('hostBrief');
            if (!root) return false;
            els = {
                root,
                title: pick('briefTitle'),
                status: pick('briefStatus'),
                collapse: pick('briefCollapse'),
                reopen: pick('briefReopen'),
                reopenText: pick('briefReopenText'),
                prior: pick('briefPrior'),
                priorConclusions: pick('briefConclusions'),
                priorActions: pick('briefActions'),
                priorSource: pick('briefPriorSource'),
                agenda: pick('briefAgenda'),
                agendaList: pick('briefAgendaList'),
                agendaMore: pick('briefAgendaMore'),
                agendaSource: pick('briefAgendaSource'),
                brief: pick('briefFacts'),
                briefList: pick('briefFactsList'),
                briefSource: pick('briefFactsSource'),
                openingText: pick('briefOpeningText'),
                openingSource: pick('briefOpeningSource'),
                copyOpening: pick('briefCopyOpening'),
                copyNote: pick('briefCopyNote'),
            };
            state.mounted = true;
            if (els.collapse) els.collapse.addEventListener('click', () => setExpanded(false, 'user'));
            if (els.reopen) els.reopen.addEventListener('click', () => {
                setExpanded(true, 'user');
                state.autoCollapsed = false;
            });
            if (els.copyOpening) els.copyOpening.addEventListener('click', copyOpening);
            if (els.agendaMore) els.agendaMore.addEventListener('click', () => {
                state.agendaExpanded = !state.agendaExpanded;
                renderAgenda();
            });
            loadAll(true);
            return true;
        }

        return {
            init: mount,
            tick,
            refresh: () => loadAll(true),
            refreshAgenda: () => {
                if (state.mounted) applyContext(opts.getContext ? opts.getContext() : null);
            },
            collapseOnEsc,
            expand: () => setExpanded(true, 'user'),
            collapse: () => setExpanded(false, 'user'),
            isExpanded: () => state.expanded,
            debug: () => ({ ...state }),
        };
    }

    let defaultBrief = null;
    return {
        parseBriefMarkdown,
        pickPriorMeeting,
        buildOpeningLine,
        cleanText,
        normalizeAgenda,
        openActions,
        openActionCount,
        statusLabel,
        create: hostBriefApi,
        init(options) {
            defaultBrief = hostBriefApi();
            return defaultBrief.init(options);
        },
        tick(context) { if (defaultBrief) defaultBrief.tick(context); },
        refresh() { if (defaultBrief) defaultBrief.refresh(); },
        refreshAgenda() { if (defaultBrief) defaultBrief.refreshAgenda(); },
        collapseOnEsc() { return defaultBrief ? defaultBrief.collapseOnEsc() : false; },
        expand() { if (defaultBrief) defaultBrief.expand(); },
        collapse() { if (defaultBrief) defaultBrief.collapse(); },
        isExpanded() { return defaultBrief ? defaultBrief.isExpanded() : false; },
        debug() { return defaultBrief ? defaultBrief.debug() : null; },
    };
});
