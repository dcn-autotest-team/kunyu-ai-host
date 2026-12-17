/* 客户版单场会后纪要页（/after-meeting.html?t=<share token>）
 * 只读：从查询参数取 token → GET /api/public/minutes/<token> → 复用 minutes-doc.js 渲染。
 * 安全约定：不读浏览器存储或控制台令牌、不写 console、不拼未转义 HTML、不请求外部域。
 */
(function () {
    'use strict';

    var TOKEN = new URLSearchParams(window.location.search).get('t') || '';
    var API_PATH = '/api/public/minutes/';
    // #328 后端契约：GET /api/public/minutes/{token}?lang=en|ja|ko|zh 返回公开信封
    // {data:{md,markdown,lang,translation_unavailable,translated,total,...}}。
    // 默认中文仍是不带 lang 的公开 token 请求；切译文优先走本次公开路由，只有公开路由
    // 没处理 lang（老部署忽略该参数）或网络/路由缺失时，才兜底到控制面
    // /api/host/minutes（该端点没配令牌会 401，页面按“译文暂不可用”回退）。
    var HOST_MINUTES_PATH = '/api/host/minutes';
    var TRANSLATE_LANGS = { en: true, ja: true, ko: true };
    var LANG_ZH = 'zh';
    var LANG_UNSUPPORTED = '暂不支持简繁转换';
    var COPY_TRANSLATING = '正在翻译…';
    var COPY_PARTIAL = '部分段落未译';
    var COPY_TRANSLATE_UNAVAILABLE = '译文暂不可用';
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
    var COPY_RATE_LIMIT = '请求过于频繁，请稍后再试';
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
    var langBar = document.getElementById('amLangBar');
    var langSelect = document.getElementById('amLang');
    var langStatus = document.getElementById('amLangStatus');
    var views = {
        summary: document.getElementById('amViewSummary'),
        transcript: document.getElementById('amViewTranscript')
    };
    var tabButtons = Array.prototype.slice.call(document.querySelectorAll('.am-tab'));
    // whenRange：applyMeeting 已算出的真实日期范围；空态时保留它，客户仍能看到会议何时开的。
    // markdown = 当前视图正文；original = 公开 token 拿到的中文原文（切回中文不再请求）。
    var live = {
        markdown: '', original: '', view: 'summary', busy: false, loaded: false,
        recName: '', whenRange: '', meetingId: '', lang: LANG_ZH, layout: null
    };
    // 只认最后一次语言请求：seq 变化或 abort 后的响应一律丢弃，避免快速切换串台。
    var langReq = { seq: 0, controller: null };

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

    // ── 纪要语言切换（#328 后半）──────────────────────────────
    function setLangStatus(text, tone) {
        langStatus.textContent = text || '';
        langStatus.hidden = !text;
        langStatus.dataset.tone = tone || '';
    }

    function setLangSelect(value) {
        langSelect.value = value;
        if (langSelect.value !== value) langSelect.value = LANG_ZH;
    }

    function setLangBusy(busy) {
        langBar.classList.toggle('is-busy', busy);
        langSelect.setAttribute('aria-busy', busy ? 'true' : 'false');
    }

    function abortLangRequest() {
        if (langReq.controller) {
            try { langReq.controller.abort(); } catch (err) { /* ignore */ }
            langReq.controller = null;
        }
        langReq.seq += 1;
    }

    function resetLanguage() {
        abortLangRequest();
        live.lang = LANG_ZH;
        live.markdown = live.original || live.markdown;
        setLangBusy(false);
        setLangSelect(LANG_ZH);
        setLangStatus('');
        if (langBar) langBar.hidden = true;
    }

    function partialNotice(data) {
        var translated = data && typeof data.translated === 'number' ? data.translated : null;
        var total = data && typeof data.total === 'number' ? data.total : null;
        if (translated !== null && total !== null && total > 0) {
            return COPY_PARTIAL + '（' + translated + '/' + total + ' 段）';
        }
        return COPY_PARTIAL;
    }

    function applyLanguage(markdown, lang) {
        live.lang = lang;
        live.markdown = markdown;
        renderViews(markdown);
        setLangSelect(lang);
    }

    // 公开路由与 host 路由都是 {data:{md,markdown,...}}；data.md 优先，兼容旧字段。
    function langBody(data) {
        if (data && typeof data.md === 'string' && data.md.trim()) return data.md;
        if (data && typeof data.markdown === 'string') return data.markdown;
        return '';
    }

    function retrySeconds(payload) {
        var raw = payload ? payload.retry_after_seconds : undefined;
        if (raw === undefined && payload && payload.error) {
            raw = payload.error.retry_after_seconds;
        }
        var seconds = parseInt(raw, 10);
        return seconds > 0 ? seconds : 0;
    }

    function rateNotice(retry) {
        return retry > 0 ? COPY_RATE_LIMIT + '（' + retry + ' 秒）' : COPY_RATE_LIMIT;
    }

    // 统一取一次 GET JSON；网络/abort 不抛出，交给调用方按 seq 丢弃或兜底。
    async function fetchLang(url, signal) {
        try {
            var resp = await fetch(url, {
                method: 'GET',
                headers: { 'Accept': 'application/json' },
                credentials: 'omit',
                referrerPolicy: 'no-referrer',
                cache: 'no-store',
                signal: signal
            });
            var payload = null;
            try { payload = await resp.json(); } catch (err) { payload = null; }
            return { status: resp.status, ok: resp.ok, payload: payload };
        } catch (err) {
            return { status: 0, ok: false, payload: null };
        }
    }

    // 公开 token 路由的结果分类：
    // ok = 拿到本次语言正文；unavailable = 语言对不上/正文为空；
    // error = token 404/410/503 等既有公开错误，必须原样展示、不兜底；
    // fallback = 本次部署没处理 lang（200 仍返回中文 / 404 无错误体 / 网络失败）；
    // unsupported/rate 分别对应 400 unsupported_lang 与 429。
    function publicLangOutcome(res, lang) {
        var payload = res.payload;
        var accepted = !!payload && (payload.ok === true || payload.code === 0);
        var data = accepted && payload.data ? payload.data : null;
        var code = codeOf(payload);
        if (res.ok && accepted && data) {
            if (typeof data.lang === 'string') {
                return data.lang === lang && langBody(data).trim()
                    ? { kind: 'ok', data: data }
                    : { kind: 'unavailable' };
            }
            return { kind: 'fallback' };
        }
        if (res.status === 400 && code === 'unsupported_lang') {
            return { kind: 'unsupported' };
        }
        if (res.status === 429 || code === 'rate_limited') {
            return { kind: 'rate', retry: retrySeconds(payload) };
        }
        if (res.status === 404 && !code) return { kind: 'fallback' };
        if (res.status >= 400) return { kind: 'error', payload: payload, status: res.status };
        return res.ok ? { kind: 'unavailable' } : { kind: 'fallback' };
    }

    // 控制面兜底：只在公开路由明确没处理 lang 时使用；该端点错误（含 401 未配令牌）
    // 一律按“译文暂不可用”回退，不套用公开 token 的错误态。
    function hostLangOutcome(res, lang) {
        var payload = res.payload;
        var accepted = !!payload && (payload.ok === true || payload.code === 0);
        if (res.ok && accepted && payload.data) {
            var data = payload.data;
            var returned = typeof data.lang === 'string' ? data.lang : '';
            return returned === lang && langBody(data).trim()
                ? { kind: 'ok', data: data }
                : { kind: 'unavailable' };
        }
        var code = codeOf(payload);
        if (res.status === 400 && code === 'unsupported_lang') {
            return { kind: 'unsupported' };
        }
        if (res.status === 429 || code === 'rate_limited') {
            return { kind: 'rate', retry: retrySeconds(payload) };
        }
        return { kind: 'unavailable' };
    }

    function applyLangOutcome(outcome, lang, previous) {
        if (outcome.kind === 'ok') {
            var data = outcome.data;
            applyLanguage(langBody(data), lang);
            // 后端只在“尝试的全部单元都失败”时置 translation_unavailable；部分失败是
            // false + translated<total。两者都不能当成全译文，统一出一条部分未译提示。
            var partial = data.translation_unavailable === true || data.truncated === true
                || (typeof data.translated === 'number' && typeof data.total === 'number'
                    && data.total > 0 && data.translated < data.total);
            setLangStatus(partial ? partialNotice(data) : '');
            return;
        }
        if (outcome.kind === 'unsupported') {
            setLangSelect(previous);
            setLangStatus(LANG_UNSUPPORTED);
            return;
        }
        if (outcome.kind === 'rate') {
            setLangSelect(previous);
            setLangStatus(rateNotice(outcome.retry));
            return;
        }
        setLangSelect(previous);
        setLangStatus(COPY_TRANSLATE_UNAVAILABLE);
    }

    async function translateMinutes(lang) {
        if (!live.loaded || !TOKEN) {
            setLangSelect(live.lang);
            setLangStatus(COPY_TRANSLATE_UNAVAILABLE);
            return;
        }
        var previous = live.lang;
        var seq = ++langReq.seq;
        if (langReq.controller) {
            try { langReq.controller.abort(); } catch (err) { /* ignore */ }
        }
        var controller = new AbortController();
        langReq.controller = controller;
        setLangBusy(true);
        setLangStatus(COPY_TRANSLATING, 'busy');
        try {
            // 1) 优先公开 token 路由：与默认中文同一个资源，只多一个 lang 参数。
            var pub = await fetchLang(
                API_PATH + encodeURIComponent(TOKEN) + '?lang=' + encodeURIComponent(lang),
                controller.signal);
            if (seq !== langReq.seq) return;            // 已被更新的一次切换取代
            var outcome = publicLangOutcome(pub, lang);
            if (outcome.kind === 'error') {
                // token 失效/过期/分享关闭/服务不可用：沿用既有公开错误，绝不兜底。
                fail(outcome.payload, outcome.status);
                return;
            }
            if (outcome.kind === 'fallback') {
                // 公开路由没处理 lang（老部署）或请求根本没到服务端：走控制面兜底，
                // 与 #461 的既有行为一致（没配令牌时 401 → 译文暂不可用）。
                if (!live.meetingId) {
                    setLangSelect(previous);
                    setLangStatus(COPY_TRANSLATE_UNAVAILABLE);
                    return;
                }
                var host = await fetchLang(
                    HOST_MINUTES_PATH
                        + '?meeting_id=' + encodeURIComponent(live.meetingId)
                        + '&lang=' + encodeURIComponent(lang),
                    controller.signal);
                if (seq !== langReq.seq) return;
                outcome = hostLangOutcome(host, lang);
            }
            applyLangOutcome(outcome, lang, previous);
        } catch (err) {
            if (seq !== langReq.seq) return;            // abort 或已被新请求取代
            setLangSelect(previous);
            setLangStatus(COPY_TRANSLATE_UNAVAILABLE);
        } finally {
            if (seq === langReq.seq) {
                langReq.controller = null;
                setLangBusy(false);
            }
        }
    }

    function requestLanguage(lang) {
        if (lang === live.lang) { setLangStatus(''); return; }
        if (lang !== LANG_ZH && !TRANSLATE_LANGS[lang]) {
            // 简繁等未落地取值：禁用项之外若仍被程序化设值，不请求、只解释并回退。
            setLangSelect(live.lang);
            setLangStatus(LANG_UNSUPPORTED);
            return;
        }
        if (lang === LANG_ZH) {
            abortLangRequest();
            setLangBusy(false);
            applyLanguage(live.original, LANG_ZH);
            setLangStatus('');
            return;
        }
        translateMinutes(lang);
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
        resetLanguage();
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
        resetLanguage();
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
        langBar.hidden = false;
        setLangSelect(live.lang);
        setLangStatus('');
        // 译文走公开 token 路由，不再依赖内部 meeting id；有 token 即可切换。
        langSelect.disabled = !TOKEN;
        langSelect.title = TOKEN ? '' : '本场暂无可用语言切换';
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

    // 译文 Markdown 的结构和中文不同（标题/章节名都翻了），不能再用按中文小节名解析的
    // minutes-doc.js，否则摘要/文字记录会大面积落空。这里只按 #/##/- /数字前缀做一层
    // 安全的块级渲染，并用原文的小节顺序继续隐藏内部「资料依据/缺口」。
    function splitSections(markdown) {
        var lines = String(markdown || '').replace(/\r\n/g, '\n').split('\n');
        var preamble = [];
        var sections = [];
        var current = null;
        lines.forEach(function (raw) {
            var heading = raw.match(/^(#{1,6})\s+(.*)$/);
            if (heading && heading[1].length === 2) {
                current = { title: heading[2].trim(), lines: [] };
                sections.push(current);
                return;
            }
            if (heading && heading[1].length === 1) {
                preamble.push(raw);
                return;
            }
            if (current) current.lines.push(raw);
            else preamble.push(raw);
        });
        return { preamble: preamble, sections: sections };
    }

    function translationLayout(markdown) {
        var parsed = splitSections(markdown);
        var layout = { evidence: {}, transcript: {} };
        parsed.sections.forEach(function (section, index) {
            if (/^资料依据/.test(section.title) || /^资料缺口/.test(section.title)) {
                layout.evidence[index] = true;
            }
            if (/^对话记录/.test(section.title) || /^主持人动作/.test(section.title)) {
                layout.transcript[index] = true;
            }
        });
        return layout;
    }

    function blockNode(tag, cls, text) {
        var node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function renderBlocks(parent, lines) {
        var list = null;
        var code = null;
        var codeLines = [];
        function closeList() {
            if (!list) return;
            parent.appendChild(list);
            list = null;
        }
        function closeCode() {
            if (!code) return;
            code.textContent = codeLines.join('\n');
            parent.appendChild(code);
            code = null;
            codeLines = [];
        }
        lines.forEach(function (raw) {
            var line = raw.replace(/\s+$/, '');
            var trimmed = line.trim();
            if (code) {
                if (trimmed.indexOf('```') === 0) closeCode();
                else codeLines.push(raw);
                return;
            }
            if (trimmed.indexOf('```') === 0) {
                closeList();
                code = blockNode('pre', 'am-md-code');
                return;
            }
            if (!trimmed) { closeList(); return; }
            var heading = line.match(/^(#{1,6})\s+(.*)$/);
            if (heading) {
                closeList();
                var level = Math.min(4, heading[1].length);
                parent.appendChild(blockNode('h' + level, 'am-md-heading', heading[2].trim()));
                return;
            }
            if (trimmed.indexOf('>') === 0) {
                closeList();
                parent.appendChild(blockNode('blockquote', 'am-md-quote', trimmed.slice(1).trim()));
                return;
            }
            if (trimmed.indexOf('- ') === 0 || trimmed.indexOf('* ') === 0) {
                if (!list || list.tagName !== 'UL') {
                    closeList();
                    list = blockNode('ul', 'am-md-list');
                }
                list.appendChild(blockNode('li', '', trimmed.slice(2).trim()));
                return;
            }
            if (/^\d{1,3}\.\s+/.test(trimmed)) {
                if (!list || list.tagName !== 'OL') {
                    closeList();
                    list = blockNode('ol', 'am-md-list');
                }
                list.appendChild(blockNode('li', '', trimmed.replace(/^\d{1,3}\.\s+/, '')));
                return;
            }
            closeList();
            parent.appendChild(blockNode('p', 'am-md-line', trimmed));
        });
        closeList();
        closeCode();
    }

    function renderTranslatedView(markdown, view) {
        var parsed = splitSections(markdown);
        var layout = live.layout || { evidence: {}, transcript: {} };
        var root = blockNode('article', 'md-doc am-md-translated');
        root.dataset.lang = live.lang;
        var transcriptView = view === 'transcript';
        var rendered = 0;

        if (!transcriptView && parsed.preamble.length) {
            parsed.preamble.forEach(function (raw) {
                var title = raw.match(/^#\s+(.*)$/);
                if (title) {
                    var hero = blockNode('header', 'am-md-hero');
                    var text = title[1].trim();
                    var date = text.match(/^(.*?)\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})$/);
                    hero.appendChild(blockNode('h1', '', (date ? date[1] : text) || '会议纪要'));
                    if (date) hero.appendChild(blockNode('span', 'am-md-date', date[2]));
                    root.appendChild(hero);
                    rendered += 1;
                } else if (raw.trim()) {
                    root.appendChild(blockNode('p', 'am-md-line', raw.trim()));
                    rendered += 1;
                }
            });
        }

        parsed.sections.forEach(function (section, index) {
            if (layout.evidence[index]) return;                 // 内部依据/缺口不面向客户
            if (!!layout.transcript[index] !== transcriptView) return;
            root.appendChild(blockNode('h2', 'am-md-section-title', section.title));
            renderBlocks(root, section.lines);
            rendered += 1;
        });

        if (!rendered) {
            root.appendChild(blockNode(
                'p', 'md-empty', transcriptView ? '本场没有记录到发言。' : '这场会议没有可查看的纪要内容。'
            ));
        }
        return root;
    }

    function renderViews(markdown) {
        Object.keys(views).forEach(function (view) {
            var panel = views[view];
            Array.prototype.slice.call(panel.children).forEach(function (child) {
                if (child.classList.contains('am-print-label')) return;
                panel.removeChild(child);
            });
            var node = null;
            if (live.lang !== LANG_ZH) {
                node = renderTranslatedView(markdown, view);
            } else if (typeof window.renderMinutesMarkdown === 'function') {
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
            live.original = markdown;
            live.markdown = markdown;
            live.lang = LANG_ZH;
            live.layout = translationLayout(markdown);
            // 会议 id 只在内存里用于译文请求，不写进 DOM/URL/存储（客户页仍然只暴露 token）。
            var meetingData = data.meeting || null;
            live.meetingId = meetingData && typeof meetingData.id === 'string'
                ? meetingData.id : '';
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
        var name = live.fileName || '会议纪要.md';
        if (live.lang !== LANG_ZH) name = name.replace(/\.md$/i, '') + '-' + live.lang + '.md';
        a.download = name;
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

    langSelect.addEventListener('change', function () { requestLanguage(langSelect.value); });

    printBtn.addEventListener('click', function () { window.print(); });
    downloadBtn.addEventListener('click', downloadMarkdown);
    copyBtn.addEventListener('click', copyLink);
    retryBtn.addEventListener('click', function () { load(); });
    deckRetry.addEventListener('click', function () { loadDeck(); });
    recRetry.addEventListener('click', function () { loadRecording(); });

    setCopyEnabled(false);
    load();
})();
