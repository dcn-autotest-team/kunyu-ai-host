/* 客户版单场会后纪要页（/after-meeting.html?t=<share token>）
 * 只读：从查询参数取 token → GET /api/public/minutes/<token> → 复用 minutes-doc.js 渲染。
 * 安全约定：不读浏览器存储或控制台令牌、不写 console、不拼未转义 HTML、不请求外部域。
 */
(function () {
    'use strict';

    var TOKEN = new URLSearchParams(window.location.search).get('t') || '';
    var API_PATH = '/api/public/minutes/';
    var COPY_INCOMPLETE = '这个链接不完整';
    var COPY_INCOMPLETE_TEXT = '这个链接不完整，请向会议主办方（发送链接的人）索取完整链接。';
    var COPY_EXPIRED = '这个查看链接已过期';
    var COPY_EXPIRED_TEXT = '链接有效期 30 天，请联系会议主办方重新获取。';
    var COPY_INVALID = '这个查看链接已失效';
    var COPY_INVALID_TEXT = '链接可能不完整或已被替换，请联系发送链接的会议主办方重新获取完整链接。';
    var COPY_SHARE_OFF = '这场会议暂未开放查看';
    var COPY_SHARE_OFF_TEXT = '主办方暂时关闭了这场会议的分享，请联系主办方确认后再试。';
    var COPY_NOT_FOUND = '这场会议没有可查看的纪要';
    var COPY_NETWORK = '网络异常，纪要没能加载。请检查网络后重试。';
    var COPY_UNKNOWN = '暂时无法查看这场会议的纪要，请稍后再试。';
    // 会议时间头部：错误/空态换成中性文案，避免看起来仍在加载。
    var WHEN_UNAVAILABLE = '会议时间不可用';

    // 会议资料 / 录屏（B1b 公开单场媒体路由；未落地时由测试 mock 同一契约）。
    var MEDIA_PATH = API_PATH + encodeURIComponent(TOKEN);
    var DECK_PATH = MEDIA_PATH + '/deck';
    var DECK_PAGE_PREFIX = DECK_PATH + '/';
    var REC_PATH = MEDIA_PATH + '/recording';

    var body = document.getElementById('amBody');
    var skeleton = document.getElementById('amSkeleton');
    var stateBox = document.getElementById('amState');
    var stateTitle = document.getElementById('amStateTitle');
    var stateText = document.getElementById('amStateText');
    var retryBtn = document.getElementById('amRetry');
    var tabs = document.getElementById('amTabs');
    var when = document.getElementById('amWhen');
    // 加载占位文案以页面初始文本为唯一来源，避免 JS/HTML 两处字面量漂移。
    var WHEN_PENDING = (when.textContent || '').trim() || '正在读取会议时间…';
    var hostNode = document.getElementById('amHost');
    var hostSep = document.getElementById('amHostSep');
    var titleNode = document.getElementById('amTitle');
    var printBtn = document.getElementById('amPrint');
    var downloadBtn = document.getElementById('amDownload');
    var copyBtn = document.getElementById('amCopy');
    var views = {
        summary: document.getElementById('amViewSummary'),
        transcript: document.getElementById('amViewTranscript')
    };
    var tabButtons = Array.prototype.slice.call(document.querySelectorAll('.am-tab'));
    // whenRange：applyMeeting 已算出的真实日期范围；空态时保留它，客户仍能看到会议何时开的。
    var live = { markdown: '', view: 'summary', busy: false, loaded: false, recName: '', whenRange: '' };

    var deckSection = document.getElementById('amDeckSection');
    var deckMeta = document.getElementById('amDeckMeta');
    var deckNote = document.getElementById('amDeckNote');
    var deckHint = document.getElementById('amDeckHint');
    var deckGrid = document.getElementById('amDeckGrid');
    var deckRetry = document.getElementById('amDeckRetry');
    var recSection = document.getElementById('amRecSection');
    var recNote = document.getElementById('amRecNote');
    var recHint = document.getElementById('amRecHint');
    var recPrintNote = document.getElementById('amRecPrintNote');
    var recBody = document.getElementById('amRecBody');
    var recVideo = document.getElementById('amRecVideo');
    var recDownload = document.getElementById('amRecDownload');
    var recRetry = document.getElementById('amRecRetry');
    var media = { deckBusy: false, deckDone: false, recBusy: false, recDone: false };

    // 复制链接只在正文就绪时可点：错误/空态下复制出的是一条打不开的坏链接。
    function setCopyEnabled(enabled) {
        copyBtn.disabled = !enabled;
    }

    function showState(kind, title, text, retry) {
        body.dataset.state = kind;               // error | empty
        body.setAttribute('aria-busy', 'false');
        // 主内容已确定错误/空态，头部不能再停在占位文案上。
        // 空纪要分支已用真实 meeting 时间写过头（live.whenRange）时保留，不覆盖成“不可用”。
        when.textContent = live.whenRange || WHEN_UNAVAILABLE;
        stateTitle.textContent = title;
        stateText.textContent = text;
        retryBtn.hidden = !retry;
        stateBox.hidden = false;
        setCopyEnabled(false);
    }

    function showLoading() {
        body.dataset.state = 'loading';
        body.setAttribute('aria-busy', 'true');
        // 每一轮加载都从占位开始，避免上一轮/上一次重试的真实范围串到新的错误态。
        live.whenRange = '';
        when.textContent = WHEN_PENDING;
        stateBox.hidden = true;
        retryBtn.hidden = true;
        tabs.hidden = true;
        views.summary.hidden = true;
        views.transcript.hidden = true;
        printBtn.disabled = true;
        downloadBtn.disabled = true;
        setCopyEnabled(false);
    }

    function showReady() {
        body.dataset.state = 'ready';
        body.setAttribute('aria-busy', 'false');
        stateBox.hidden = true;
        retryBtn.hidden = true;
        tabs.hidden = false;
        printBtn.disabled = false;
        downloadBtn.disabled = false;
        setCopyEnabled(true);
        activate(live.view);
        startMedia();
    }

    // ── 会议资料（PPT）──────────────────────────────────────
    // 契约：GET /api/public/minutes/<token>/deck →
    // 200 {"ok":true,"code":0,"data":{"deck":{"title","pages","page_urls"?},"pages":[url...]}}
    // 404 deck_not_found；页图只接受本 token 前缀的同源相对地址。
    var FETCH_OPTIONS = {
        headers: { 'Accept': 'application/json' },
        credentials: 'omit',
        referrerPolicy: 'no-referrer',
        cache: 'no-store'
    };

    function startMedia() {
        deckSection.hidden = false;
        recSection.hidden = false;
        if (!media.deckDone) loadDeck();
        if (!media.recDone) loadRecording();
    }

    function acceptedPayload(payload) {
        return !!payload && (payload.ok === true || payload.code === 0);
    }

    function isDeckPageUrl(url) {
        return typeof url === 'string' && url.indexOf(DECK_PAGE_PREFIX) === 0;
    }

    function setDeckState(state, note, hint, retry) {
        deckSection.dataset.state = state;
        deckNote.textContent = note || '';
        deckNote.hidden = state === 'ready';
        deckHint.textContent = hint || '';
        deckHint.hidden = !hint;
        deckGrid.hidden = state !== 'ready';
        deckMeta.hidden = state !== 'ready';
        deckRetry.hidden = !retry;
    }

    // 只清理页图节点；用 DOM 方法逐个移除，不拼 HTML。
    function clearDeckGrid() {
        while (deckGrid.firstChild) deckGrid.removeChild(deckGrid.firstChild);
    }

    function setDeckEmpty() {
        clearDeckGrid();
        setDeckState('empty', '本场未提供 PPT', '主办方没有为这场会议上传演示资料。', false);
    }

    function renderDeck(data) {
        var deck = data && data.deck ? data.deck : {};
        var pages = data && Array.isArray(data.pages) ? data.pages : [];
        var safePages = pages.filter(isDeckPageUrl);
        var name = typeof deck.title === 'string' && deck.title.trim() ? deck.title.trim() : '';
        // 页数以实际可展示的同源页图为准，避免“声明 10 页只有 3 张”的误导。
        var count = safePages.length;

        clearDeckGrid();
        if (!safePages.length) {
            setDeckEmpty();
            return;
        }

        safePages.forEach(function (url, index) {
            var item = document.createElement('a');
            item.className = 'am-deck-item';
            item.href = url;
            item.target = '_blank';
            item.rel = 'noopener noreferrer';
            item.setAttribute('aria-label', '打开第 ' + (index + 1) + ' 页（新标签）');

            var img = document.createElement('img');
            img.loading = 'lazy';
            img.decoding = 'async';
            img.alt = '会议资料第 ' + (index + 1) + ' 页';
            img.src = url;

            item.appendChild(img);
            deckGrid.appendChild(item);
        });

        deckMeta.textContent = (name ? name + ' · ' : '') + '共 ' + count + ' 页';
        setDeckState('ready', '', '', false);
    }

    async function loadDeck() {
        if (!TOKEN || media.deckBusy || media.deckDone) return;
        media.deckBusy = true;
        setDeckState('loading', '正在加载会议资料…', '', false);
        try {
            var resp = await fetch(DECK_PATH, Object.assign({ method: 'GET' }, FETCH_OPTIONS));
            var status = resp.status;
            var payload = null;
            try { payload = await resp.json(); } catch (err) { payload = null; }
            if (resp.ok && acceptedPayload(payload)) {
                renderDeck(payload.data || {});
                media.deckDone = true;
                return;
            }
            if (status === 404) {
                setDeckEmpty();
                media.deckDone = true;
                return;
            }
            setDeckState('error', '会议资料暂时没能加载', '请检查网络后重试。', true);
        } catch (err) {
            setDeckState('error', '会议资料暂时没能加载', '请检查网络后重试。', true);
        } finally {
            media.deckBusy = false;
        }
    }

    // ── 会议录屏 ───────────────────────────────────────────
    // 契约：GET /api/public/minutes/<token>/recording（Range）→ 200/206 视频；无文件 404。
    // 先 HEAD 探测；服务端只允许 GET（405/501）时退回 Range: bytes=0-0 的 GET 探测。
    function setRecState(state, note, hint, retry) {
        recSection.dataset.state = state;
        recNote.textContent = note || '';
        recNote.hidden = state === 'ready';
        recHint.textContent = hint || '';
        recHint.hidden = !hint;
        recPrintNote.hidden = state !== 'ready';
        recBody.hidden = state !== 'ready';
        recRetry.hidden = !retry;
    }

    async function probeRecording() {
        var resp = await fetch(REC_PATH, Object.assign({ method: 'HEAD' }, FETCH_OPTIONS));
        var status = resp.status;
        if (status === 405 || status === 501) {
            resp = await fetch(REC_PATH, Object.assign({ method: 'GET', headers: { 'Range': 'bytes=0-0' } }, FETCH_OPTIONS));
            status = resp.status;
            try { if (resp.body && resp.body.cancel) resp.body.cancel(); } catch (err) { /* ignore */ }
        }
        return status;
    }

    function showRecording() {
        recVideo.src = REC_PATH;
        recDownload.href = REC_PATH;
        recDownload.download = live.recName || '会议录屏.mp4';
        setRecState('ready', '', '', false);
    }

    async function loadRecording() {
        if (!TOKEN || media.recBusy || media.recDone) return;
        media.recBusy = true;
        setRecState('loading', '正在确认本场录屏…', '', false);
        try {
            var status = await probeRecording();
            if (status === 200 || status === 206) {
                showRecording();
                media.recDone = true;
                return;
            }
            if (status === 404 || status === 410) {
                setRecState('empty', '录屏待生成/待接入', '本场录屏文件尚未生成或尚未接入，请稍后向主办方确认。', false);
                media.recDone = true;
                return;
            }
            setRecState('error', '录屏信息暂时没能加载', '请检查网络后重试。', true);
        } catch (err) {
            setRecState('error', '录屏信息暂时没能加载', '请检查网络后重试。', true);
        } finally {
            media.recBusy = false;
        }
    }

    function activate(name) {
        if (!views[name]) name = 'summary';
        live.view = name;
        tabButtons.forEach(function (btn) {
            var on = btn.dataset.view === name;
            btn.classList.toggle('is-active', on);
            btn.setAttribute('aria-selected', on ? 'true' : 'false');
            btn.tabIndex = on ? 0 : -1;
        });
        Object.keys(views).forEach(function (key) {
            views[key].hidden = key !== name;
        });
    }

    function pad2(n) { return (n < 10 ? '0' : '') + n; }

    function parseDate(value) {
        if (!value) return null;
        var d = new Date(value);
        return isNaN(d.getTime()) ? null : d;
    }

    function dayText(d) {
        return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
    }

    function timeText(d) {
        return pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    }

    function rangeText(started, ended) {
        var s = parseDate(started);
        if (!s) return '';
        var e = parseDate(ended);
        if (!e || e.getTime() < s.getTime()) return dayText(s) + ' ' + timeText(s);
        var minutes = Math.round((e.getTime() - s.getTime()) / 60000);
        var tail = minutes > 0 ? '（' + minutes + ' 分钟）' : '';
        if (dayText(s) === dayText(e)) {
            return dayText(s) + ' ' + timeText(s) + '–' + timeText(e) + tail;
        }
        return dayText(s) + ' ' + timeText(s) + ' – ' + dayText(e) + ' ' + timeText(e) + tail;
    }

    function meetingTitle(meeting, markdown) {
        var given = meeting && typeof meeting.title === 'string' ? meeting.title.trim() : '';
        if (given) return given;
        if (typeof window.parseMinutesMarkdown === 'function') {
            try {
                var model = window.parseMinutesMarkdown(markdown);
                if (model && model.title) return String(model.title).trim();
            } catch (err) { /* fall through to the default title */ }
        }
        return '会议纪要';
    }

    function renderViews(markdown) {
        Object.keys(views).forEach(function (view) {
            var panel = views[view];
            Array.prototype.slice.call(panel.children).forEach(function (child) {
                if (child.classList.contains('am-print-label')) return;
                panel.removeChild(child);
            });
            var node = null;
            if (typeof window.renderMinutesMarkdown === 'function') {
                try {
                    node = window.renderMinutesMarkdown(markdown, { view: view });
                } catch (err) {
                    node = null;
                }
            }
            if (!node) {
                // 渲染器缺失/升级失败时保底：纯文本，绝不拼 HTML。
                node = document.createElement('pre');
                node.className = 'am-raw-fallback';
                node.textContent = markdown;
            }
            panel.appendChild(node);
        });
    }

    function safeFileName(title, started) {
        var d = parseDate(started);
        var date = d ? dayText(d) : '会议';
        var clean = (title || '会议纪要').replace(/[\\/:*?"<>|\n\r\t]/g, '').replace(/\s+/g, ' ').trim();
        if (clean.length > 48) clean = clean.slice(0, 48);
        return clean + '-' + date + '.md';
    }

    function applyMeeting(meeting, markdown) {
        var title = meetingTitle(meeting, markdown);
        var started = meeting && (meeting.started_at || meeting.startedAt);
        var ended = meeting && (meeting.ended_at || meeting.endedAt);
        titleNode.textContent = title;
        // 标题本身已是通用“会议纪要 …”时只拼一次，避免“会议纪要 · 会议纪要 · 鲲语”。
        document.title = title.indexOf('会议纪要') === 0
            ? title + ' · 鲲语'
            : title + ' · 会议纪要 · 鲲语';
        var range = rangeText(started, ended);
        live.whenRange = range;
        when.textContent = range || '会议时间未记录';
        var host = meeting && typeof meeting.host === 'string' ? meeting.host.trim() : '';
        if (hostNode) {
            hostNode.textContent = host ? '主持人 · ' + host : '';
            hostNode.hidden = !host;
        }
        if (hostSep) hostSep.hidden = !host;
        live.fileName = safeFileName(title, started);
        live.recName = safeFileName(title, started).replace(/\.md$/, '-录屏.mp4');
    }

    function codeOf(payload) {
        if (!payload) return '';
        if (typeof payload.code === 'string') return payload.code;  // B1：错误码在顶层
        return payload.error && typeof payload.error.code === 'string' ? payload.error.code : '';
    }

    function fail(payload, status) {
        var code = codeOf(payload);
        if (code === 'minutes_not_found') {
            // 服务端若在错误体里带上 meeting（同一有效 token 内），先用它写标题/时间再进空态；
            // 今天 host_routes 的 404 不带 meeting，这条只是向前兼容，不改变现有空态语义。
            var known = payload && (payload.meeting || (payload.data && payload.data.meeting));
            if (known) applyMeeting(known, '');
            showState('empty', COPY_NOT_FOUND, '这场会议结束时没有生成可查看的纪要内容。', false);
            return;
        }
        if (code === 'expired_token' || status === 410) {
            showState('error', COPY_EXPIRED, COPY_EXPIRED_TEXT, false);
            return;
        }
        // 只认服务端的 share_unavailable：503 也可能是「纪要暂时不可用」，
        // 不能把一次读库故障说成「主办方关闭了分享」。
        if (code === 'share_unavailable') {
            showState('error', COPY_SHARE_OFF, COPY_SHARE_OFF_TEXT, false);
            return;
        }
        if (code === 'not_found' || code === 'invalid_token'
            || status === 401 || status === 403) {
            showState('error', COPY_INVALID, COPY_INVALID_TEXT, false);
            return;
        }
        if (code === 'unconfigured' || code === 'unavailable') {
            showState('error', COPY_UNKNOWN, '纪要服务暂时不可用，请稍后重试。', true);
            return;
        }
        if (!payload && status === 404) {
            showState('empty', COPY_NOT_FOUND, '这场会议没有可查看的纪要。', false);
            return;
        }
        showState('error', COPY_UNKNOWN, '链接可访问，但服务暂时没有返回纪要内容。可以稍后重试。', true);
    }

    async function load() {
        if (live.busy) return;
        if (!TOKEN) {
            showState('error', COPY_INCOMPLETE, COPY_INCOMPLETE_TEXT, false);
            // 缺参数是页面自己的已知状态，头部给出具体原因，不套用通用“不可用”。
            when.textContent = '未提供会议链接';
            return;
        }
        live.busy = true;
        showLoading();
        var payload = null;
        var status = 0;
        try {
            var resp = await fetch(API_PATH + encodeURIComponent(TOKEN), {
                method: 'GET',
                headers: { 'Accept': 'application/json' },
                credentials: 'omit',
                referrerPolicy: 'no-referrer',
                cache: 'no-store'
            });
            status = resp.status;
            try { payload = await resp.json(); } catch (err) { payload = null; }
            // 兼容两种成功包络：页面契约 {ok:true,...} 与后端真实 {code:0,data:{...}}。
            var accepted = !!payload && (payload.ok === true || payload.code === 0);
            if (!resp.ok || !accepted) {
                fail(payload, status);
                return;
            }
            var data = payload.data || {};
            var markdown = typeof data.markdown === 'string' ? data.markdown : '';
            if (!markdown.trim()) {
                if (data.meeting) applyMeeting(data.meeting, '');
                showState('empty', COPY_NOT_FOUND, '这场会议没有可查看的纪要内容，请联系会议主办方。', false);
                return;
            }
            live.markdown = markdown;
            applyMeeting(data.meeting || null, markdown);
            renderViews(markdown);
            live.loaded = true;
            showReady();
        } catch (err) {
            showState('error', '纪要没能加载', COPY_NETWORK, true);
        } finally {
            live.busy = false;
        }
    }

    function flash(btn, text) {
        if (!btn.dataset.label) btn.dataset.label = btn.textContent;
        btn.textContent = text;
        btn.classList.add('is-flash');
        window.clearTimeout(btn._flashTimer);
        btn._flashTimer = window.setTimeout(function () {
            btn.textContent = btn.dataset.label;
            btn.classList.remove('is-flash');
        }, 1800);
    }

    function downloadMarkdown() {
        if (!live.markdown) return;
        var blob = new Blob([live.markdown], { type: 'text/markdown;charset=utf-8' });
        var url = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = url;
        a.download = live.fileName || '会议纪要.md';
        a.rel = 'noopener';
        document.body.appendChild(a);
        a.click();
        a.remove();
        window.setTimeout(function () { URL.revokeObjectURL(url); }, 5000);
        downloadBtn.disabled = false;
    }

    function legacyCopy(text) {
        var area = document.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', '');
        area.style.position = 'fixed';
        area.style.top = '-1000px';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        var ok = false;
        try { ok = document.execCommand('copy'); } catch (err) { ok = false; }
        area.remove();
        return ok;
    }

    async function copyLink() {
        // 默认拒绝：HTML 里按钮初始可点，但只有正文就绪才允许复制。
        if (copyBtn.disabled || !live.loaded) return;
        var text = window.location.href;
        try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(text);
                flash(copyBtn, '已复制链接');
                return;
            }
            throw new Error('clipboard unavailable');
        } catch (err) {
            flash(copyBtn, legacyCopy(text) ? '已复制链接' : '请手动复制地址栏');
        }
    }

    tabButtons.forEach(function (btn) {
        btn.addEventListener('click', function () { activate(btn.dataset.view); });
        btn.addEventListener('keydown', function (event) {
            if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
            event.preventDefault();
            var index = tabButtons.indexOf(btn);
            var next = tabButtons[(index + (event.key === 'ArrowRight' ? 1 : tabButtons.length - 1)) % tabButtons.length];
            activate(next.dataset.view);
            next.focus();
        });
    });

    printBtn.addEventListener('click', function () { window.print(); });
    downloadBtn.addEventListener('click', downloadMarkdown);
    copyBtn.addEventListener('click', copyLink);
    retryBtn.addEventListener('click', function () { load(); });
    deckRetry.addEventListener('click', function () { loadDeck(); });
    recRetry.addEventListener('click', function () { loadRecording(); });

    setCopyEnabled(false);
    load();
})();
