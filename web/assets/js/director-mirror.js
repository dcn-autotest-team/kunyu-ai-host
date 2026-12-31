/* 编导台只读节目预览（Program Mirror）
 *
 * 预览直接由权威 ShowState 投影，不再嵌入第二份 index.html：
 * - 不建 RTC /display peer，不抢舞台位，不占音频归属，不发送 viewer-leave；
 * - 同一个 a924 小泰渲染器 / 舞台真实帧通道只读显示当前节目；
 * - 字幕来自舞台上报的 captions.current（开始/清除），不再拿 recent 历史猜 3.5s；
 * - 舞台大屏布局、前后台、已应用 revision 随状态推送即时跟随。
 */
(function () {
    'use strict';

    const CAP_THEME_KEY = 'kunyu_caption_theme_v1';
    const CAP_SIZE_KEY = 'kunyu_caption_size_v1';
    const POLL_MS = 350;
    const FRAME_FIRST_TIMEOUT_MS = 6000;
    const FRAME_STREAM_TIMEOUT_MS = 4000;
    const STATE_POLL_MS = 250;
    const FRAME_SLOW_LATENCY_MS = 1200;

    let surface = null;
    let els = null;
    let active = false;
    let stateTimer = null;
    let stateBusy = false;
    let stateAbort = null;
    let stateGen = 0;
    let stateSig = '';
    let stateTag = '';
    let liveState = null;
    let lastRender = null;
    let syncQueued = false;
    let frameTimer = null;
    let frameBusy = false;
    let frameTs = 0;
    let frameHash = '';
    let frameGen = 0;
    let frameHas = false;
    let frameAbort = null;
    let frameActive = false;
    let frameSlow = false;
    let frameNoFrame = false;
    let frameMetaKey = null;
    let lastFrameState = null;
    let audio = null;
    let audioRequested = false;
    let visibilityBound = false;


    function injectStyle() {
        if (document.getElementById('gmMirrorStyle')) return;
        const style = document.createElement('style');
        style.id = 'gmMirrorStyle';
        style.textContent = "\n/* \u2500\u2500 \u53ea\u8bfb\u8282\u76ee\u6295\u5f71\uff08\u72b6\u6001\u9a71\u52a8\uff0c\u65e0\u7b2c\u4e8c\u821e\u53f0\u9875\uff09 \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500 */\n#guideSurface #guideMirrorFrame{position:absolute;inset:0;z-index:0;width:100%;height:100%;\n  object-fit:contain;background:#000;pointer-events:none}\n#guideSurface #guideMirrorFrame[hidden]{display:none}\n#guideSurface #guideMirrorSafety{position:absolute;inset:0;z-index:4;display:grid;place-items:center;\n  background:radial-gradient(120% 90% at 50% 0%,#1b1e26 0%,#0a0b0f 70%);pointer-events:none;overflow:hidden}\n#guideSurface #guideMirrorSafety[hidden]{display:none}\n#guideSurface #guideMirrorSafety .gm-safety-cover{position:absolute;inset:0;width:100%;height:100%;\n  object-fit:contain;opacity:.9}\n#guideSurface #guideMirrorSafety .gm-safety-cover[hidden]{display:none}\n#guideSurface #guideMirrorSafety .gm-safety-card{position:relative;z-index:1;display:flex;flex-direction:column;\n  align-items:center;gap:8px;max-width:78%;padding:22px 28px;border-radius:18px;text-align:center;\n  background:rgba(9,10,14,.72);border:1px solid rgba(255,255,255,.14);backdrop-filter:blur(16px);\n  box-shadow:0 18px 48px rgba(0,0,0,.45);color:#F4F5F7}\n#guideSurface #guideMirrorSafety .gm-safety-title{font-size:clamp(16px,1.8cqw,24px);font-weight:650;line-height:1.35}\n#guideSurface #guideMirrorSafety .gm-safety-text{font-size:clamp(12px,1.1vw,15px);line-height:1.6;color:rgba(244,245,247,.78)}\n#guideSurface #guideMirrorSafety .gm-safety-title[hidden],\n#guideSurface #guideMirrorSafety .gm-safety-text[hidden]{display:none}\n#guideSurface #guideMirrorSafety.gm-safety-blackout{background:#000}\n#guideSurface #guideMirrorSafety.gm-safety-emergency_line{background:radial-gradient(120% 90% at 50% 0%,#3a0a0f 0%,#09090b 68%)}\n#guideSurface #guideMirrorSafety.gm-safety-qa_card .gm-safety-card{background:rgba(245,246,248,.94);color:#14161A;\n  border-color:rgba(20,22,26,.12);max-width:70%}\n#guideSurface #guideMirrorSafety.gm-safety-qa_card .gm-safety-text{color:#4B5059}\n\n#guideSurface #guideMirrorLower{position:absolute;z-index:3;left:4%;bottom:16%;display:flex;flex-direction:column;\n  gap:2px;max-width:min(58%,520px);padding:10px 16px;border-radius:12px;background:rgba(10,11,14,.78);\n  border:1px solid rgba(255,255,255,.16);backdrop-filter:blur(12px);color:#fff;pointer-events:none}\n#guideSurface #guideMirrorLower[hidden]{display:none}\n#guideSurface #guideMirrorLower .gm-lower-name{font-size:clamp(14px,1.3vw,20px);font-weight:700;line-height:1.3}\n#guideSurface #guideMirrorLower .gm-lower-title{font-size:clamp(11px,1vw,14px);color:rgba(255,255,255,.82);line-height:1.4}\n#guideSurface #guideMirrorLower [hidden]{display:none}\n\n#guideSurface #guideMirrorGraphic{position:absolute;z-index:3;pointer-events:none}\n#guideSurface #guideMirrorGraphic[hidden]{display:none}\n#guideSurface #guideMirrorGraphic .gm-graphic-card{display:flex;flex-direction:column;gap:8px;height:100%;\n  overflow:hidden;box-sizing:border-box;padding:18px 20px;border-radius:16px;background:rgba(10,11,14,.78);\n  border:1px solid rgba(255,255,255,.15);backdrop-filter:blur(16px);color:#F4F5F7}\n#guideSurface #guideMirrorGraphic .gm-graphic-kicker{font-size:11px;letter-spacing:.08em;color:rgba(244,245,247,.6)}\n#guideSurface #guideMirrorGraphic .gm-graphic-title{font-size:clamp(14px,1.3vw,19px);line-height:1.35;font-weight:650}\n#guideSurface #guideMirrorGraphic .gm-graphic-text{flex:1 1 auto;min-height:0;overflow:hidden;white-space:pre-wrap;\n  font-size:clamp(11px,1.02vw,14px);line-height:1.55;color:rgba(244,245,247,.9);word-break:break-word}\n#guideSurface #guideMirrorGraphic .gm-graphic-page{align-self:flex-end;font-size:11px;color:rgba(244,245,247,.58);\n  font-variant-numeric:tabular-nums}\n#guideSurface #guideMirrorGraphic .gm-graphic-page[hidden]{display:none}\n#guideSurface #guideMirrorGraphic.gm-graphic-side{top:12px;right:12px;bottom:12px;width:min(46%,420px)}\n#guideSurface #guideMirrorGraphic.gm-graphic-over{top:12px;right:12px;width:min(40%,360px);max-height:58%}\n#guideSurface #guideMirrorGraphic.gm-graphic-full{inset:0}\n#guideSurface #guideMirrorGraphic.gm-graphic-full .gm-graphic-card{border-radius:0;background:rgba(8,9,12,.94)}\n\n#guideSurface #guideMirrorCaption{position:absolute;z-index:5;left:50%;bottom:22px;transform:translateX(-50%);\n  display:flex;align-items:baseline;gap:.4em;\n  width:fit-content;min-width:0;max-width:min(88%,34em);box-sizing:border-box;padding:7px 14px 8px;\n  border-radius:10px;border:1px solid rgba(255,255,255,.18);background:rgba(10,11,14,.88);\n  backdrop-filter:blur(12px) saturate(1.08);box-shadow:0 8px 24px rgba(0,0,0,.34);\n  color:#fff;font-size:clamp(12px,1vw,15px);line-height:1.55;letter-spacing:.01em;\n  white-space:pre-line;text-shadow:0 1px 2px rgba(0,0,0,.4);pointer-events:none}\n#guideSurface #guideMirrorCaption[hidden]{display:none}\n#guideSurface #guideMirrorCaption .gm-cap-speaker{flex:0 0 auto;max-width:5em;overflow:hidden;white-space:nowrap;\n  text-overflow:ellipsis;font-size:.86em;font-weight:600;color:rgba(255,255,255,.9)}\n#guideSurface #guideMirrorCaption .gm-cap-speaker::after{content:\"\uff1a\";}\n#guideSurface #guideMirrorCaption .gm-cap-text{min-width:0;overflow-wrap:anywhere;display:block}\n#guideSurface #guideMirrorCaption.gm-caption-theme-light{background:rgba(255,255,255,.97);color:#111317;\n  border-color:rgba(31,35,41,.12);box-shadow:0 8px 24px rgba(0,0,0,.18);text-shadow:none}\n#guideSurface #guideMirrorCaption.gm-caption-theme-light .gm-cap-speaker{color:#3F444D}\n#guideSurface #guideMirrorCaption.gm-caption-theme-yellow{color:#FFE27A}\n#guideSurface #guideMirrorCaption.gm-caption-theme-yellow .gm-cap-speaker{color:#FFE9A6}\n#guideSurface #guideMirrorCaption.gm-caption-size-small{font-size:clamp(11px,.88vw,13px)}\n#guideSurface #guideMirrorCaption.gm-caption-size-large{font-size:clamp(14px,1.2vw,18px)}\n#guideSurface #guideMirrorCaption.gm-caption-bigscreen{bottom:clamp(42px,7%,84px);max-width:min(76%,44em);\n  font-size:clamp(15px,1.45vw,25px);padding:9px 18px 10px;border-radius:12px}\n#guideSurface #guideMirrorCaption.gm-caption-bigscreen.gm-caption-size-small{font-size:clamp(13px,1.15vw,21px)}\n#guideSurface #guideMirrorCaption.gm-caption-bigscreen.gm-caption-size-large{font-size:clamp(17px,1.7vw,30px)}\n#guideSurface[data-bigscreen=\"1\"] #guideMirrorLower{bottom:22%}\n\n/* Preview audio toggle keeps its former placement next to the expand button. */\n#guideSurface #guideLiveAudio{position:absolute;z-index:6;top:4px;right:52px;min-height:36px;padding:0 12px;\n  border:0;border-radius:999px;background:rgba(10,11,14,.62);backdrop-filter:blur(6px);color:#F2F3F5;\n  font-size:var(--kt-fs-meta);cursor:pointer}\n#guideSurface #guideLiveAudio[aria-pressed=\"true\"]{background:rgba(215,0,27,.82);color:#fff}\n#guideSurface #guideLiveAudio[hidden]{display:none}\n";
        document.head.appendChild(style);
        if (!document.getElementById('gmMirrorBlocksStyle')) {
            const blocksStyle = document.createElement('style');
            blocksStyle.id = 'gmMirrorBlocksStyle';
            blocksStyle.textContent =
                "#guideSurface #guideMirrorGraphic .gm-graphic-text .ss-table-wrap{margin:4px 0;overflow:auto}\n" +
                "#guideSurface #guideMirrorGraphic .gm-graphic-text .ss-table{width:100%;border-collapse:collapse;font-size:.95em;line-height:1.45;white-space:normal}\n" +
                "#guideSurface #guideMirrorGraphic .gm-graphic-text .ss-table th,\n" +
                "#guideSurface #guideMirrorGraphic .gm-graphic-text .ss-table td{padding:3px 6px;border-bottom:1px solid rgba(255,255,255,.14);text-align:left;vertical-align:top}\n" +
                "#guideSurface #guideMirrorGraphic .gm-graphic-text .ss-table th{font-weight:600;color:rgba(244,245,247,.82)}\n" +
                "#guideSurface #guideMirrorGraphic .gm-graphic-text :is(.ss-p,.ss-h,.ss-list,.ss-quote,.ss-pre){margin:0 0 6px;white-space:normal}\n" +
                "#guideSurface #guideMirrorGraphic .gm-graphic-text :is(.ss-p,.ss-h,.ss-list,.ss-quote,.ss-pre):last-child{margin-bottom:0}\n" +
                "#guideSurface #guideMirrorGraphic .gm-graphic-text .ss-list{padding-left:1.4em}\n" +
                "#guideSurface #guideMirrorGraphic .gm-graphic-text .ss-pre{overflow:auto;font-family:ui-monospace,monospace}";
            document.head.appendChild(blocksStyle);
        }
    }

    function byId(id) { return document.getElementById(id); }
    function showEl(el, on) {
        if (!el) return;
        el.hidden = !on;
        if (on) el.removeAttribute('hidden'); else el.setAttribute('hidden', '');
    }
    function setText(el, value) {
        if (!el) return;
        const next = String(value == null ? '' : value);
        if (el.textContent !== next) el.textContent = next;
    }
    function controlToken() {
        try {
            return localStorage.getItem('kunyu_control_token_v1') ||
                new URLSearchParams(location.search).get('token') || '';
        } catch (_) { return ''; }
    }
    function wsUrl(path) {
        const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
        let url = proto + location.host + path;
        const token = controlToken();
        if (token) url += (url.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(token);
        return url;
    }
    function captionPrefs() {
        let theme = 'dark', size = 'normal';
        try {
            const t = localStorage.getItem(CAP_THEME_KEY);
            if (t === 'light' || t === 'yellow' || t === 'dark') theme = t;
            const s = localStorage.getItem(CAP_SIZE_KEY);
            if (s === 'small' || s === 'large' || s === 'normal') size = s;
        } catch (_) { /* private mode */ }
        return {theme, size};
    }
    function captionSpeaker(cur) {
        if (!cur) return '';
        if (cur.from_user) return '你';
        const raw = String(cur.speaker || '').trim();
        if (window.KunyuCaption?.speakerName) {
            try { return window.KunyuCaption.speakerName(raw); } catch (_) { /* ignore */ }
        }
        return raw || '小泰';
    }
    function wrappedCaption(text, bigscreen) {
        const clean = String(text || '').trim();
        if (!clean) return '';
        if (window.KunyuCaption?.wrap) {
            try {
                return window.KunyuCaption.wrap(clean, bigscreen ? 24 : 20, 2).text;
            } catch (_) { /* ignore */ }
        }
        return clean;
    }

    function ensureDom(surfaceEl) {
        if (els && surface === surfaceEl && els.frame?.isConnected) return els;
        stopFramePolling(true);
        surface = surfaceEl;
        const make = (tag, id, cls) => {
            let node = byId(id);
            if (!node) {
                node = document.createElement(tag);
                node.id = id;
                surface.appendChild(node);
            }
            if (cls) node.className = cls;
            return node;
        };
        const frame = make('canvas', 'guideMirrorFrame', 'gm-frame');
        frame.setAttribute('aria-hidden', 'true');
        frame.hidden = true;

        const safety = make('div', 'guideMirrorSafety', 'gm-safety');
        safety.hidden = true;
        if (!safety.firstElementChild) {
            const img = document.createElement('img');
            img.className = 'gm-safety-cover';
            img.alt = '';
            img.hidden = true;
            const card = document.createElement('div');
            card.className = 'gm-safety-card';
            const title = document.createElement('strong');
            title.className = 'gm-safety-title';
            const text = document.createElement('span');
            text.className = 'gm-safety-text';
            card.append(title, text);
            safety.append(img, card);
        }

        const graphic = make('div', 'guideMirrorGraphic', 'gm-graphic');
        graphic.hidden = true;
        if (!graphic.firstElementChild) {
            const card = document.createElement('div');
            card.className = 'gm-graphic-card';
            const kicker = document.createElement('span');
            kicker.className = 'gm-graphic-kicker';
            const title = document.createElement('strong');
            title.className = 'gm-graphic-title';
            const body = document.createElement('div');
            body.className = 'gm-graphic-text';
            const pager = document.createElement('span');
            pager.className = 'gm-graphic-page';
            card.append(kicker, title, body, pager);
            graphic.appendChild(card);
        }

        const lower = make('div', 'guideMirrorLower', 'gm-lower');
        lower.hidden = true;
        if (!lower.firstElementChild) {
            const name = document.createElement('b');
            name.className = 'gm-lower-name';
            const title = document.createElement('span');
            title.className = 'gm-lower-title';
            lower.append(name, title);
        }

        const caption = make('div', 'guideMirrorCaption', 'gm-caption');
        caption.hidden = true;
        caption.setAttribute('aria-live', 'off');
        if (!caption.firstElementChild) {
            const speaker = document.createElement('span');
            speaker.className = 'gm-cap-speaker';
            const text = document.createElement('span');
            text.className = 'gm-cap-text';
            caption.append(speaker, text);
        }

        // Audio preview button lives next to the expand control (matches old UI).
        let audioBtn = byId('guideLiveAudio');
        if (!audioBtn) {
            audioBtn = document.createElement('button');
            audioBtn.type = 'button';
            audioBtn.id = 'guideLiveAudio';
            audioBtn.className = 'gm-audio-btn';
            audioBtn.hidden = true;
            audioBtn.setAttribute('aria-pressed', 'false');
            audioBtn.addEventListener('click', toggleAudio);
            const anchor = byId('guideEnlarge');
            if (anchor && anchor.parentNode === surface) surface.insertBefore(audioBtn, anchor);
            else surface.appendChild(audioBtn);
        }
        els = {
            surface,
            frame,
            safety,
            safetyImg: safety.querySelector('.gm-safety-cover'),
            safetyTitle: safety.querySelector('.gm-safety-title'),
            safetyText: safety.querySelector('.gm-safety-text'),
            graphic,
            graphicKicker: graphic.querySelector('.gm-graphic-kicker'),
            graphicTitle: graphic.querySelector('.gm-graphic-title'),
            graphicText: graphic.querySelector('.gm-graphic-text'),
            graphicPage: graphic.querySelector('.gm-graphic-page'),
            lower,
            lowerName: lower.querySelector('.gm-lower-name'),
            lowerTitle: lower.querySelector('.gm-lower-title'),
            caption,
            capSpeaker: caption.querySelector('.gm-cap-speaker'),
            capText: caption.querySelector('.gm-cap-text'),
            audioBtn,
        };
        if (!visibilityBound) {
            visibilityBound = true;
            document.addEventListener('visibilitychange', () => {
                if (!active) return;
                if (document.hidden) stopFramePolling(false);
                else if (lastRender && lastRender.wantFrame) startFramePolling();
                queueSync();
            });
            window.addEventListener('pagehide', () => { stopAudio(); });
        }
        return els;
    }

    function queueSync() {
        if (syncQueued) return;
        syncQueued = true;
        const run = () => {
            syncQueued = false;
            try { window.KunyuDirectorGuide?.sync(); } catch (_) { /* ignore */ }
        };
        if (typeof requestAnimationFrame === 'function') requestAnimationFrame(run);
        else setTimeout(run, 16);
    }

    function extractState(data) {
        if (!data || typeof data !== 'object') return null;
        if (data.state && typeof data.state === 'object') return data.state;
        if (data.revision !== undefined) return data;
        return null;
    }

    function projectionSig(s) {
        return JSON.stringify([
            s.revision, s.updated_at, s.program, s.graphic?.program,
            s.captions?.visible, s.captions?.mode, s.captions?.current,
            s.display, s.stage?.online, s.stage?.stale, s.stage?.bigscreen,
            s.stage?.viewport?.visible, s.stage?.applied_revision,
            s.avatar?.speaking, s.avatar?.conn, s.avatar?.desired,
            s.meeting?.running, s.meeting?.title, s.meeting?.instance_id,
            s.voice, s.voice_theme, s.render?.degraded, s.speech?.degraded,
        ]);
    }
    async function pollState() {
        if (!active || stateBusy || document.hidden) return;
        stateBusy = true;
        const gen = stateGen;
        const controller = typeof AbortController === 'function' ? new AbortController() : null;
        stateAbort = controller;
        const timeout = setTimeout(() => { try { controller?.abort(); } catch (_) { /* ignore */ } }, 1500);
        try {
            const headers = {};
            const token = controlToken();
            if (token) headers['X-Control-Token'] = token;
            // 只读 HTTP 快照：不注册观众位、不建媒体连接、不改变任何播控状态。
            if (stateTag && liveState) headers['If-None-Match'] = stateTag;
            const response = await fetch('./api/show/state?view=mirror', {
                cache: 'no-store', headers, credentials: 'same-origin', signal: controller?.signal,
            });
            if (!active || gen !== stateGen) return;
            if (!response.ok) return;
            const body = await response.json();
            if (!active || gen !== stateGen) return;
            const state = extractState(body && body.data);
            if (!state) return;
            liveState = state;
            stateTag = response.headers.get('ETag') || '';
            const sig = projectionSig(state);
            if (sig !== stateSig) {
                stateSig = sig;
                queueSync();
            }
        } catch (_) {
            /* 状态轮询失败时保留上一份快照 / 编导台自身轮询状态，不闪回黑屏。 */
        } finally {
            clearTimeout(timeout);
            if (stateAbort === controller) stateAbort = null;
            if (gen === stateGen) stateBusy = false;
        }
    }
    function startStatePolling() {
        if (stateTimer) return;
        stateGen += 1;
        pollState();
        stateTimer = setInterval(pollState, STATE_POLL_MS);
    }
    function stopStatePolling() {
        stateGen += 1;
        if (stateTimer) { clearInterval(stateTimer); stateTimer = null; }
        if (stateAbort) { try { stateAbort.abort(); } catch (_) { /* ignore */ } stateAbort = null; }
        stateBusy = false;
    }

    function pickState(fallback) {
        if (liveState && fallback) {
            const a = Number(liveState.revision);
            const b = Number(fallback.revision);
            if (Number.isFinite(a) && Number.isFinite(b)) {
                if (a > b) return liveState;
                if (a < b) return fallback;
                return liveState; // same revision: polled snapshot carries live projection fields
            }
        }
        return liveState || fallback || null;
    }

    // ─── 真实舞台帧（native 形象；服务端已过滤后台/过期舞台帧） ─────────
    function stopFramePolling(hideCanvas) {
        frameActive = false;
        frameGen += 1;
        if (frameTimer) { clearInterval(frameTimer); frameTimer = null; }
        frameBusy = false;
        if (frameAbort) { try { frameAbort.abort(); } catch (_) { /* ignore */ } frameAbort = null; }
        if (hideCanvas) {
            frameHas = false;
            frameTs = 0;
            frameHash = '';
            frameNoFrame = true;
            if (els?.frame) els.frame.hidden = true;
        }
    }
    function startFramePolling() {
        if (frameActive) return;
        frameActive = true;
        frameGen += 1;
        pollFrame();
        frameTimer = setInterval(pollFrame, POLL_MS);
    }
    async function pollFrame() {
        if (!frameActive || frameBusy || document.hidden || !els) return;
        frameBusy = true;
        const gen = frameGen;
        const controller = typeof AbortController === 'function' ? new AbortController() : null;
        frameAbort = controller;
        const startedAt = (typeof performance !== 'undefined' ? performance.now() : Date.now());
        // 首帧等待弱网/慢解码留余量；有帧后缩短超时，慢流再延长，避免失效连接长期挂起。
        // frameBusy 保证同一时刻只有一个取帧请求，不并发积压。
        const timeoutMs = !frameHas ? FRAME_FIRST_TIMEOUT_MS
            : (frameSlow ? FRAME_FIRST_TIMEOUT_MS : FRAME_STREAM_TIMEOUT_MS);
        let timedOut = false;
        const timeout = setTimeout(() => {
            timedOut = true;
            try { controller?.abort(); } catch (_) { /* ignore */ }
        }, timeoutMs);
        try {
            const headers = {};
            const token = controlToken();
            if (token) headers['X-Control-Token'] = token;
            let frameUrl = './api/show/frame?ts=' + Date.now();
            // Two sources can publish different bytes in the same millisecond.
            if (frameHash) frameUrl += '&since_hash=' + encodeURIComponent(frameHash);
            else if (frameTs) frameUrl += '&since_ts=' + frameTs;
            const response = await fetch(frameUrl, {
                cache: 'no-store', headers, signal: controller?.signal,
            });
            if (!frameActive || gen !== frameGen) return;
            if (response.status === 401 || response.status === 403) {
                stopFramePolling(true);
                queueSync();
                return;
            }
            if (response.status === 204) return;
            if (response.status === 404) {
                if (frameHas || !frameNoFrame) {
                    frameHas = false;
                    frameTs = 0;
                    frameHash = '';
                    frameNoFrame = true;
                    if (els?.frame) els.frame.hidden = true;
                    queueSync();
                }
                return;
            }
            if (!response.ok) return;
            const ts = Number(response.headers.get('X-Frame-Ts') || 0);
            const hash = String(response.headers.get('X-Frame-Hash') || '');
            const fw = Number(response.headers.get('X-Frame-Width') || 0);
            const fh = Number(response.headers.get('X-Frame-Height') || 0);
            if ((fw && fw < 64) || (fh && fh < 64)) return;
            if (!ts || (frameHas && (hash ? hash === frameHash : ts === frameTs))) return;
            const source = String(response.headers.get('X-Frame-Source') || '');
            // 旧服务端可能在后台回传黑帧；本端再按当前状态兜底拒绝。
            if (!source && lastFrameState?.stage?.viewport?.visible === false) return;
            const blob = await response.blob();
            if (!frameActive || gen !== frameGen) return;
            const bitmap = await createImageBitmap(blob).catch(() => null);
            if (!bitmap) return;
            if (!frameActive || gen !== frameGen || !els?.frame) { bitmap.close?.(); return; }
            const canvas = els.frame;
            if (canvas.width !== bitmap.width) canvas.width = bitmap.width;
            if (canvas.height !== bitmap.height) canvas.height = bitmap.height;
            const ctx = canvas.getContext('2d');
            if (!ctx) { bitmap.close?.(); return; }
            ctx.drawImage(bitmap, 0, 0);
            bitmap.close?.();
            const recovered = !frameHas || frameNoFrame;
            frameTs = ts;
            frameHash = hash;
            frameHas = true;
            frameNoFrame = false;
            canvas.hidden = false;
            const art = byId('guideArt');
            if (art) art.hidden = true;
            if (recovered) queueSync();
            const elapsed = (typeof performance !== 'undefined' ? performance.now() : Date.now()) - startedAt;
            if (elapsed > FRAME_SLOW_LATENCY_MS) frameSlow = true;
            else if (elapsed < 900) frameSlow = false;
        } catch (_) {
            if (timedOut) frameSlow = true;
            /* 网络抖动/离线：保留上一帧或缩略图，不把预览闪黑。 */
        } finally {
            clearTimeout(timeout);
            if (frameAbort === controller) frameAbort = null;
            if (gen === frameGen) frameBusy = false;
        }
    }

    // ─── 可选预览声音：/api/show/audio 只读 PCM 旁路（无 RTC/无音频归属） ─
    function paintAudioButton() {
        const btn = els?.audioBtn || byId('guideLiveAudio');
        if (!btn) return;
        const showIt = active && !!(lastRender && lastRender.visible);
        btn.hidden = !showIt;
        if (!showIt) return;
        const on = audioRequested && audio?.connected;
        btn.textContent = audioRequested ? (on ? '预览声音：开' : '预览声音：连接中…') : '开启预览声音';
        btn.setAttribute('aria-pressed', String(!!(audioRequested && audio?.connected)));
        btn.title = audioRequested ? '点击关闭编导台预览声音' : '默认静音；点击只在本机打开预览声音';
    }
    function toggleAudio() {
        if (audioRequested) stopAudio(); else startAudio();
        paintAudioButton();
    }
    function startAudio() {
        if (audio) return;
        audioRequested = true;
        const stream = {
            ws: null, ctx: null, gain: null, meta: null, nextAt: 0, nodes: [], connected: false,
            pending: false, closed: false, retry: 0, retryTimer: null,
        };
        audio = stream;
        const connect = () => {
            if (stream.closed) return;
            let socket;
            try {
                socket = new WebSocket(wsUrl('/api/show/audio'));
            } catch (_) { scheduleAudioRetry(stream); return; }
            stream.ws = socket;
            socket.binaryType = 'arraybuffer';
            socket.onopen = () => {
                if (stream.ws !== socket || stream.closed) return;
                stream.retry = 0;
                stream.connected = true;
                paintAudioButton();
            };
            socket.onmessage = (event) => {
                if (stream.ws !== socket || stream.closed) return;
                if (typeof event.data === 'string') {
                    try {
                        const meta = JSON.parse(event.data);
                        if (meta && (meta.sampleRate || meta.sample_rate)) {
                            stream.meta = {
                                sampleRate: Number(meta.sampleRate || meta.sample_rate) || 16000,
                                channels: Number(meta.channels) || 1,
                            };
                        }
                    } catch (_) { /* ignore */ }
                    return;
                }
                const handle = (data) => { if (data && !stream.closed) playPcm(stream, data); };
                if (event.data instanceof ArrayBuffer) handle(event.data);
                else if (event.data?.arrayBuffer) event.data.arrayBuffer().then(handle).catch(() => {});
            };
            socket.onclose = () => {
                if (stream.ws !== socket) return;
                stream.ws = null;
                stream.connected = false;
                paintAudioButton();
                if (!stream.closed) scheduleAudioRetry(stream);
            };
            socket.onerror = () => { try { socket.close(); } catch (_) { /* ignore */ } };
        };
        connect();
    }
    function scheduleAudioRetry(stream) {
        if (stream.closed || stream.retryTimer) return;
        const delay = Math.min(8000, 1000 * Math.pow(2, stream.retry++));
        stream.retryTimer = setTimeout(() => {
            stream.retryTimer = null;
            if (stream.closed || audio !== stream) return;
            // 重新连接一次；若源不可用则交给 onclose 继续退避。
            startAudioReconnect(stream);
        }, delay);
    }
    function startAudioReconnect(stream) {
        if (stream.closed || stream.ws) return;
        stream.retry += 0;
        let socket;
        try {
            socket = new WebSocket(wsUrl('/api/show/audio'));
        } catch (_) { scheduleAudioRetry(stream); return; }
        stream.ws = socket;
        socket.binaryType = 'arraybuffer';
        socket.onopen = () => {
            if (stream.ws !== socket || stream.closed) return;
            stream.retry = 0;
            stream.connected = true;
            paintAudioButton();
        };
        socket.onmessage = (event) => {
            if (stream.ws !== socket || stream.closed) return;
            if (typeof event.data === 'string') {
                try {
                    const meta = JSON.parse(event.data);
                    if (meta && (meta.sampleRate || meta.sample_rate)) {
                        stream.meta = {
                            sampleRate: Number(meta.sampleRate || meta.sample_rate) || 16000,
                            channels: Number(meta.channels) || 1,
                        };
                    }
                } catch (_) { /* ignore */ }
                return;
            }
            const handle = (data) => { if (data && !stream.closed) playPcm(stream, data); };
            if (event.data instanceof ArrayBuffer) handle(event.data);
            else if (event.data?.arrayBuffer) event.data.arrayBuffer().then(handle).catch(() => {});
        };
        socket.onclose = () => {
            if (stream.ws !== socket) return;
            stream.ws = null;
            stream.connected = false;
            paintAudioButton();
            if (!stream.closed) scheduleAudioRetry(stream);
        };
        socket.onerror = () => { try { socket.close(); } catch (_) { /* ignore */ } };
    }
    function audioContext(stream) {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        if (!Ctx || !stream.meta) return null;
        const rate = stream.meta.sampleRate;
        if (stream.ctx && stream.ctx.sampleRate === rate) return stream.ctx;
        if (stream.ctx) { try { stream.ctx.close(); } catch (_) { /* ignore */ } }
        stream.gain = null;
        try { stream.ctx = new Ctx({sampleRate: rate}); }
        catch (_) { stream.ctx = new Ctx(); }
        const ctx = stream.ctx;
        try {
            stream.gain = ctx.createGain();
            stream.gain.connect(ctx.destination);
            stream.gain.gain.value = 1;
        } catch (_) { stream.gain = null; }
        try {
            const resumed = ctx.resume?.();
            if (resumed && typeof resumed.then === 'function') resumed.catch(() => {});
        } catch (_) { /* ignore */ }
        stream.nextAt = ctx.currentTime + 0.06;
        return ctx;
    }
    function playPcm(stream, data) {
        if (!data || typeof data.byteLength !== 'number' || data.byteLength < 2) return;
        const ctx = audioContext(stream);
        if (!ctx || !stream.gain) return;
        if (ctx.state !== 'running') return;
        const channels = Math.max(1, Number(stream.meta?.channels) || 1);
        const samples = Math.floor(data.byteLength / 2);
        if (!samples) return;
        let pcm = null;
        try {
            if (data instanceof ArrayBuffer) pcm = new Int16Array(data, 0, samples);
            else if (ArrayBuffer.isView(data)) {
                const raw = data.buffer.slice(data.byteOffset, data.byteOffset + samples * 2);
                pcm = new Int16Array(raw);
            }
        } catch (_) { return; }
        if (!pcm) return;
        const frames = Math.floor(pcm.length / channels);
        if (!frames) return;
        const buf = ctx.createBuffer(channels, frames, stream.meta?.sampleRate || 16000);
        for (let c = 0; c < channels; c++) {
            const out = buf.getChannelData(c);
            for (let i = 0; i < frames; i++) out[i] = pcm[i * channels + c] / 32768;
        }
        if (stream.nextAt > ctx.currentTime + 0.30) {
            for (const node of stream.nodes.splice(0)) { try { node.stop(); } catch (_) { /* ignore */ } }
            stream.nextAt = ctx.currentTime + 0.06;
        }
        if (stream.nextAt < ctx.currentTime + 0.03) stream.nextAt = ctx.currentTime + 0.04;
        const node = ctx.createBufferSource();
        node.buffer = buf;
        node.connect(stream.gain);
        node.onended = () => { stream.nodes = stream.nodes.filter((n) => n !== node); };
        stream.nodes.push(node);
        node.start(stream.nextAt);
        stream.nextAt += buf.duration;
    }
    function stopAudio() {
        audioRequested = false;
        const stream = audio;
        audio = null;
        if (!stream) return;
        stream.closed = true;
        if (stream.retryTimer) { clearTimeout(stream.retryTimer); stream.retryTimer = null; }
        if (stream.ws) {
            const socket = stream.ws;
            stream.ws = null;
            socket.onopen = socket.onmessage = socket.onclose = socket.onerror = null;
            try { socket.close(); } catch (_) { /* ignore */ }
        }
        for (const node of stream.nodes.splice(0)) { try { node.stop(); } catch (_) { /* ignore */ } }
        if (stream.ctx) { try { stream.ctx.close(); } catch (_) { /* ignore */ } }
        stream.ctx = null;
        stream.gain = null;
    }

    // ─── 渲染 ─────────────────────────────────────────────────────────
    function resetLayers() {
        if (!els) return;
        showEl(els.frame, false);
        showEl(els.safety, false);
        showEl(els.graphic, false);
        showEl(els.lower, false);
        showEl(els.caption, false);
        const art = byId('guideArt');
        if (art) art.hidden = true;
        const card = byId('guideCard');
        if (card) card.hidden = true;
        const stage = byId('agendaProgrammeStage');
        if (stage) stage.hidden = true;
        const pager = byId('guideDeckPager');
        if (pager) pager.hidden = true;
        const retry = byId('guideImageRetry');
        if (retry) retry.hidden = true;
        const fallback = byId('guideFallback');
        if (fallback) fallback.hidden = true;
    }

    function deckSrc(graphic) {
        if (!graphic || graphic.kind !== 'deck' || !graphic.id) return '';
        const page = Math.max(1, Math.min(Number(graphic.pages) || 50, Number(graphic.page) || 1));
        return './api/show/decks/' + encodeURIComponent(graphic.id) + '/' + page + '.jpg';
    }
    function setArt(src) {
        const art = byId('guideArt');
        if (!art) return;
        if (!src) { art.hidden = true; art.removeAttribute('src'); return; }
        if (art.getAttribute('src') !== src) art.src = src;
        art.hidden = false;
    }
    function setSafety(scene, data) {
        const safety = els.safety;
        safety.className = 'gm-safety gm-safety-' + scene;
        showEl(safety, true);
        let title = '', text = '';
        if (scene === 'holding') {
            title = data.title || '请稍候';
            text = data.text || '大会即将开始，感谢您的等待';
        } else if (scene === 'emergency_line') {
            title = data.title || '应急台词';
            text = data.text || '';
        } else if (scene === 'qa_card') {
            title = data.question || data.text || '';
            text = data.asker ? ('提问：' + data.asker) : '';
        } else if (scene === 'blackout') {
            title = data.note || '';
        }
        setText(els.safetyTitle, title);
        setText(els.safetyText, text);
        showEl(els.safetyTitle, !!title);
        showEl(els.safetyText, !!text);
        let cover = '';
        if (scene === 'holding' && data.cover_id) {
            try {
                cover = typeof window.stageCoverAsset === 'function'
                    ? window.stageCoverAsset(data.cover_id) : '';
            } catch (_) { cover = ''; }
        }
        if (els.safetyImg) {
            if (cover) {
                if (els.safetyImg.getAttribute('src') !== cover) els.safetyImg.src = cover;
                els.safetyImg.hidden = false;
            } else {
                els.safetyImg.hidden = true;
                els.safetyImg.removeAttribute('src');
            }
        }
    }
    function mirrorPageOptions(pageRows) {
        const frozen = Math.floor(Number(pageRows) || 0);
        const height = Number(window.innerHeight) || 1080;
        const responsive = height >= 1000 ? 6 : height >= 850 ? 5 : height >= 780 ? 4 : 3;
        const maxRows = frozen >= 1 && frozen <= 24 ? frozen : responsive;
        return {maxRows: maxRows, maxBlocks: 4, maxListItems: maxRows};
    }
    function renderGraphicText(text, graphic) {
        const box = els.graphicText;
        const page = Math.max(1, Number(graphic.page) || 1);
        const pages = Math.max(1, Number(graphic.pages) || 1);
        const sidebar = window.KunyuStageSidebar;
        let pageBlocks = null;
        if (text && sidebar && typeof sidebar.parseBlocks === 'function'
                && typeof sidebar.paginateBlocks === 'function'
                && typeof sidebar.renderInto === 'function') {
            try {
                const blocks = sidebar.parseBlocks(text);
                if (blocks.length) {
                    const localPages = sidebar.paginateBlocks(blocks, mirrorPageOptions(graphic.page_rows));
                    const list = localPages.length !== pages ? [blocks] : localPages;
                    pageBlocks = list[Math.max(1, Math.min(list.length, page)) - 1] || blocks;
                }
            } catch (_) { pageBlocks = null; }
        }
        if (!pageBlocks) { setText(box, text); return; }
        box.replaceChildren();
        const root = document.createElement('div');
        const body = document.createElement('div');
        body.setAttribute('data-ss-body', '');
        root.appendChild(body);
        sidebar.renderInto(root, pageBlocks, '', [], {silent: true});
        while (body.firstChild) box.appendChild(body.firstChild);
    }
    function setGraphic(graphic) {
        const panel = els.graphic;
        const layout = graphic.layout === 'full' ? 'full' : graphic.layout === 'over_shoulder' ? 'over' : 'side';
        panel.className = 'gm-graphic gm-graphic-' + layout;
        showEl(panel, true);
        const kindLabel = graphic.kind === 'material' ? '屏幕资料' :
            graphic.kind === 'deck' ? '演示文稿' : '屏幕资料';
        setText(els.graphicKicker, kindLabel + (graphic.layout === 'side' ? ' · 侧栏' : ''));
        setText(els.graphicTitle, graphic.title || '');
        const text = String(graphic.text || '').trim();
        const page = Number(graphic.page) || 1;
        const pages = Number(graphic.pages) || 1;
        const sig = [graphic.id || '', page, pages, Number(graphic.page_rows) || 0, text].join('\u0001');
        if (els.graphicText.__mirrorSig !== sig) {
            renderGraphicText(text, graphic);
            els.graphicText.__mirrorSig = sig;
        }
        setText(els.graphicPage, pages > 1 ? (page + ' / ' + pages) : '');
        showEl(els.graphicPage, pages > 1);
    }
    function setLower(data, titleCard) {
        if (titleCard) {
            const card = byId('guideCard');
            if (card) {
                const title = data.name || data.title || data.question || '';
                try { window.KunyuTitleCard?.paint(card, title, data.titleStyle); }
                catch (_) { const b = card.querySelector('b'); if (b) b.textContent = title; }
                if (card.querySelector('b') && card.querySelector('b').textContent !== title) {
                    card.querySelector('b').textContent = title;
                }
                showEl(card, true);
            }
            return;
        }
        showEl(els.lower, true);
        setText(els.lowerName, data.name || '');
        setText(els.lowerTitle, data.title || '');
        showEl(els.lowerName, !!data.name);
        showEl(els.lowerTitle, !!data.title);
    }

    function renderCaption(s, opts) {
        const caption = els.caption;
        const bigscreen = !!opts.bigscreen;
        const caps = (s.captions && typeof s.captions === 'object') ? s.captions : {};
        const stage = s.stage || {};
        const stageOk = !(stage.online === false || stage.stale === true);
        let current = caps.current;
        if (current === undefined) {
            // 兼容尚未上报 captions.current 的旧快照：只接受 3.5s 内的新句。
            const recent = Array.isArray(caps.recent) ? caps.recent : [];
            const last = recent.length ? recent[recent.length - 1] : null;
            const age = Date.now() - Number(last?.t || 0);
            if (last && last.text && last.final !== false && age >= 0 && age < 3500) {
                current = {text: last.text, speaker: last.speaker || '', from_user: false};
            } else {
                current = null;
            }
        }
        const visible = !!current && !!String(current.text || '').trim()
            && stageOk && caps.visible !== false && String(caps.mode || 'all') !== 'off'
            && !(String(caps.mode || 'all') === 'host_only' && current.from_user === true)
            && !opts.safety && !opts.fullGraphic && !opts.titleCard;
        if (!visible) {
            showEl(caption, false);
            return null;
        }
        const prefs = captionPrefs();
        caption.className = 'gm-caption' + (bigscreen ? ' gm-caption-bigscreen' : '')
            + ' gm-caption-theme-' + prefs.theme + ' gm-caption-size-' + prefs.size;
        const text = wrappedCaption(current.text, bigscreen);
        if (!text) { showEl(caption, false); return null; }
        setText(els.capSpeaker, captionSpeaker(current));
        setText(els.capText, text);
        showEl(caption, true);
        return {text: String(current.text || ''), speaker: captionSpeaker(current)};
    }

    function render(opts) {
        const options = opts || {};
        const wantActive = !!options.active && !options.full;
        if (!wantActive) {
            active = false;
            stopStatePolling();
            stopFramePolling(true);
            stopAudio();
            resetLayers();
            paintAudioButton();
            return {active: false, visible: false, tag: '', onair: false, caption: null};
        }
        const surfaceEl = options.surface || byId('guideSurface');
        if (!surfaceEl) return {active: false, visible: false, tag: '', onair: false, caption: null};
        ensureDom(surfaceEl);
        const wasActive = active;
        active = true;
        if (!wasActive || !stateTimer) startStatePolling();

        const s = pickState(options.state);
        lastRender = {visible: !!options.visible, wantFrame: false};
        if (!s) {
            resetLayers();
            const fallback = byId('guideFallback');
            if (fallback) { setText(fallback, '正在同步节目状态…'); showEl(fallback, true); }
            paintAudioButton();
            return {active: true, visible: true, tag: '预览同步中…', onair: false, caption: null};
        }
        const program = (s.program && typeof s.program === 'object') ? s.program : {};
        const sceneRaw = String(program.scene || 'avatar_live');
        const scene = ['avatar_live', 'holding', 'emergency_line', 'blackout', 'qa_card', 'lower_third']
            .includes(sceneRaw) ? sceneRaw : 'avatar_live';
        const data = (program.data && typeof program.data === 'object') ? program.data : {};
        const graphic = (s.graphic && s.graphic.program && typeof s.graphic.program === 'object')
            ? s.graphic.program : null;
        const deck = !!(graphic && graphic.kind === 'deck');
        const fullGraphic = !!(graphic && (graphic.layout === 'full' || deck));
        const sideGraphic = !!(graphic && !fullGraphic);
        const safety = ['blackout', 'holding', 'emergency_line', 'qa_card'].includes(scene);
        const titleCard = scene === 'lower_third' && data.note === 'kunyu:title-card';
        const presenter = String(s.display?.presenter || 'a924-glide-b');
        const silver = !safety && !fullGraphic && !titleCard && presenter === 'a924-glide-b';
        const nativeAvatar = !safety && !fullGraphic && !titleCard && !silver;
        const face = String(options.avatarId || s.display?.avatar_id || '');
        const bigscreen = s.stage?.bigscreen === true;
        surfaceEl.dataset.bigscreen = bigscreen ? '1' : '0';

        // Reset layers; the scene branch below turns on only what the audience sees.
        resetLayers();
        const art = byId('guideArt');
        const stageNode = byId('agendaProgrammeStage');
        const card = byId('guideCard');

        if (safety) {
            try { window.KunyuRehearsalWings?.show(false); } catch (_) { /* ignore */ }
            setSafety(scene, data);
        } else if (deck) {
            try { window.KunyuRehearsalWings?.show(false); } catch (_) { /* ignore */ }
            if (stageNode) stageNode.hidden = true;
            setArt(deckSrc(graphic));
        } else if (fullGraphic) {
            try { window.KunyuRehearsalWings?.show(false); } catch (_) { /* ignore */ }
            setGraphic(graphic);
        } else if (titleCard) {
            try { window.KunyuRehearsalWings?.show(false); } catch (_) { /* ignore */ }
            setLower(data, true);
        } else {
            // avatar_live / lower_third
            if (!silver) {
                try { window.KunyuRehearsalWings?.show(false); } catch (_) { /* ignore */ }
            }
            if (silver) {
                if (stageNode) stageNode.hidden = false;
                const voice = String(s.voice || s.display?.voice || '').trim();
                const theme = String(s.voice_theme || s.display?.voice_theme || '').toLowerCase() || undefined;
                try {
                    window.KunyuRehearsalWings?.theme?.({voice, theme});
                    window.KunyuRehearsalWings?.show(true);
                    window.KunyuRehearsalWings?.phase?.(s.avatar?.speaking === true ? 'reply' : 'listen', null, null);
                } catch (_) { /* ignore */ }
            } else if (nativeAvatar) {
                if (face) setArt('./api/avatar/' + encodeURIComponent(face) + '/thumbnail');
                const frameKey = String(s.meeting?.instance_id || '') + '|' + String(s.meeting?.program_session_id || '') + '|' + String(s.avatar?.sessionid || '');
                if (frameMetaKey !== null && frameMetaKey !== frameKey) {
                    stopFramePolling(true);
                    frameSlow = false;
                }
                frameMetaKey = frameKey;
                lastFrameState = s;
                lastRender.wantFrame = true;
                if (frameHas && els.frame) { els.frame.hidden = false; if (art) art.hidden = true; }
                if (!document.hidden) startFramePolling();
            }
            if (sideGraphic) setGraphic(graphic);
            if (scene === 'lower_third') setLower(data, false);
        }
        if (!lastRender.wantFrame) stopFramePolling(true);

        const captionInfo = renderCaption(s, {bigscreen, safety, fullGraphic, titleCard});
        const fallback = byId('guideFallback');
        if (fallback) { setText(fallback, ''); showEl(fallback, false); }
        const retry = byId('guideImageRetry');
        if (retry) showEl(retry, false);
        paintAudioButton();

        const stageInfo = s.stage || {};
        const stageOnline = stageInfo.online !== false && stageInfo.stale !== true;
        const applied = stageInfo.applied_revision;
        const revision = s.revision;
        const appliedCurrent = stageOnline && Number.isFinite(Number(applied))
            && Number(applied) === Number(revision);
        const background = stageInfo.viewport?.visible === false;
        const frameWaiting = nativeAvatar && lastRender.wantFrame && !frameHas && frameNoFrame;
        const onair = appliedCurrent && !frameWaiting;
        let tag = '';
        if (!stageOnline) tag = '大屏离线 · 示意';
        else if (background) tag = '后台大屏 · 实况';
        else if (frameWaiting) tag = '等待舞台画面 · 示意';
        else if (appliedCurrent) tag = '当前环节 · 已上屏';
        else tag = '当前环节 · 待确认';
        return {
            active: true,
            visible: !!options.visible,
            tag,
            onair,
            degraded: false,
            caption: captionInfo,
            scene,
            presenter,
            bigscreen,
        };
    }

    function deactivate() {
        active = false;
        stopStatePolling();
        stopFramePolling(true);
        stopAudio();
        resetLayers();
        paintAudioButton();
    }

    try { injectStyle(); } catch (_) { /* ignore */ }

    window.KunyuDirectorMirror = Object.freeze({
        render,
        deactivate,
        state: () => liveState || window.KunyuRehearsal?.state || null,
        active: () => active,
        frameVisible: () => !!(frameHas && els?.frame && !els.frame.hidden),
        audioOn: () => !!(audioRequested && audio?.connected),
    });
})();
