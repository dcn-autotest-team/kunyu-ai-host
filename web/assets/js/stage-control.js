/*
 * 舞台页 → 远程编导台 控制桥（index.html 专用）
 *
 * 只做三件事：
 * 1. 把舞台连接/录制/大屏/字幕/缩略图状态送到 /api/control/ws；
 * 2. 接收编导台下发的白名单动作（大屏、字幕、静音、客屏待机、录制、重连）；
 * 3. 把舞台收到的字幕（TTS/ASR）同步给编导台，供远程监看。
 *
 * 不建立第二路 WebRTC；舞台页仍是唯一的渲染会话。
 */
(function () {
    'use strict';

    const LS_TOKEN = 'kunyu_control_token_v1';
    const params = new URLSearchParams(location.search);
    let token = params.get('control_token') || params.get('token') || '';
    if (token) {
        try { localStorage.setItem(LS_TOKEN, token); } catch (e) { /* 隐私模式 */ }
    } else {
        try { token = localStorage.getItem(LS_TOKEN) || ''; } catch (e) { /* ignore */ }
    }

    const st = {
        ws: null,
        retryTimer: null,
        retry: 0,
        stopped: false,
        replaced: false,
        statusTimer: null,
        speaking: false,
        canvas: null,
        pendingCaption: null,
        captionTimer: null,
        lastCaptionText: '',
        lastCaptionAt: 0,
        reconnectTimer: null,
    };

    function wsUrl() {
        const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
        let url = proto + location.host + '/api/control/ws?role=stage&page=index';
        if (token) url += '&token=' + encodeURIComponent(token);
        return url;
    }

    function send(payload) {
        const ws = st.ws;
        if (!ws || ws.readyState !== WebSocket.OPEN) return false;
        try {
            ws.send(JSON.stringify(payload));
            return true;
        } catch (e) {
            return false;
        }
    }

    function notice(text) {
        try {
            if (typeof flashMonitorNotice === 'function') flashMonitorNotice(text);
        } catch (e) { /* ignore */ }
    }

    function readConnState() {
        return (typeof connState !== 'undefined') ? connState : 'idle';
    }

    function readSessionId() {
        return (typeof sessionid !== 'undefined' && sessionid) ? sessionid : null;
    }

    function readRecording() {
        return (typeof recording !== 'undefined') ? !!recording : false;
    }

    function readLastFrameAt() {
        if (typeof window.stagePresentedFrameAgeMs === 'function') {
            const age = window.stagePresentedFrameAgeMs();
            return age === null ? 0 : Date.now() - age;
        }
        return (typeof lastVideoFrameAt !== 'undefined') ? Number(lastVideoFrameAt || 0) : 0;
    }

    function stageStatus() {
        const video = typeof window.activeStageVideo === 'function'
            ? window.activeStageVideo() : document.getElementById('video');
        const audio = document.getElementById('audio');
        const bigscreen = document.getElementById('bigscreen');
        const guest = document.getElementById('guestStandby');
        const avatar = document.getElementById('offerAvatar');
        const voice = document.getElementById('offerRefAudio');
        const conn = readConnState();
        const sid = readSessionId();
        const recording = readRecording();
        const lastFrame = readLastFrameAt();
        const frameAge = lastFrame ? Math.round(Date.now() - lastFrame) : null;
        let frames = 0, dropped = 0;
        try {
            if (video && typeof video.getVideoPlaybackQuality === 'function') {
                const q = video.getVideoPlaybackQuality();
                frames = Number(q.totalVideoFrames || 0);
                dropped = Number(q.droppedVideoFrames || 0);
            } else if (video) {
                frames = Number(video.webkitDecodedFrameCount || 0);
                dropped = Number(video.webkitDroppedFrameCount || 0);
            }
        } catch (e) { /* ignore */ }
        const online = conn === 'connected';
        return {
            page: 'index.html',
            title: document.title,
            ts: Date.now(),
            conn: conn,
            sessionid: sid || null,
            avatar: (avatar && avatar.value) || '',
            voice: (voice && voice.value) || '',
            recording: recording,
            speaking: !!st.speaking,
            bigscreen: !!(bigscreen && !bigscreen.hidden),
            standby: !!(guest && !guest.hidden),
            captions_visible: !document.body.classList.contains('captions-off'),
            muted: !!(audio && audio.muted),
            video: {
                width: Number(video && video.videoWidth || 0),
                height: Number(video && video.videoHeight || 0),
                ready_state: Number(video && video.readyState || 0),
                paused: !!(video && video.paused),
                current_time: Number(video && video.currentTime || 0),
                decoded_frames: frames,
                dropped_frames: dropped,
                last_frame_age_ms: frameAge,
                stalled: online && frameAge !== null && frameAge > 6000,
            },
            viewport: {
                width: window.innerWidth,
                height: window.innerHeight,
                dpr: window.devicePixelRatio || 1,
            },
            url: location.pathname,
        };
    }

    function statusNow() {
        send({type: 'status', data: stageStatus()});
    }

    function captureFrame() {
        const video = typeof window.activeStageVideo === 'function'
            ? window.activeStageVideo() : document.getElementById('video');
        if (!video || video.readyState < 2 || !video.videoWidth) return;
        if (document.visibilityState === 'hidden') return;
        if (readConnState() !== 'connected') return;
        const targetHeight = 420;
        const width = Math.max(2, Math.round(video.videoWidth * targetHeight / video.videoHeight));
        const height = targetHeight;
        try {
            if (!st.canvas) st.canvas = document.createElement('canvas');
            st.canvas.width = width;
            st.canvas.height = height;
            const ctx = st.canvas.getContext('2d');
            ctx.drawImage(video, 0, 0, width, height);
            const dataUrl = st.canvas.toDataURL('image/jpeg', 0.55);
            const jpeg = String(dataUrl || '').split(',')[1] || '';
            if (!jpeg) return;
            send({type: 'frame', data: {jpeg, w: width, h: height, ts: Date.now()}});
        } catch (e) {
            // 跨域/解码异常：停止推图，不影响媒体
            st.canvas = null;
        }
    }

    function startLoops() {
        if (st.statusTimer) return;
        st.statusTimer = setInterval(function () {
            statusNow();
            captureFrame();
        }, 2000);
        statusNow();
        captureFrame();
    }

    function stopLoops() {
        if (st.statusTimer) {
            clearInterval(st.statusTimer);
            st.statusTimer = null;
        }
    }

    function clearRetry() {
        if (st.retryTimer) {
            clearTimeout(st.retryTimer);
            st.retryTimer = null;
        }
    }

    function scheduleConnect(delay) {
        clearRetry();
        st.retryTimer = setTimeout(function () {
            st.retryTimer = null;
            connect();
        }, delay);
    }

    function cancelReconnectTimer() {
        if (st.reconnectTimer !== null) {
            clearTimeout(st.reconnectTimer);
            st.reconnectTimer = null;
        }
    }

    function scheduleReconnect() {
        if (st.stopped || st.replaced) return;
        const delay = Math.min(15000, 1000 * Math.pow(2, Math.min(st.retry, 4)));
        st.retry += 1;
        scheduleConnect(delay);
    }

    function connect() {
        if (st.stopped || st.replaced) return;
        clearRetry();
        if (st.ws && st.ws.readyState <= WebSocket.OPEN) return;
        let ws;
        try {
            ws = new WebSocket(wsUrl());
        } catch (e) {
            scheduleReconnect();
            return;
        }
        st.ws = ws;

        ws.onopen = function () {
            if (st.ws !== ws) return;
            st.retry = 0;
            send({type: 'hello', data: stageStatus()});
            send({type: 'status', data: stageStatus()});
            startLoops();
        };

        ws.onmessage = function (event) {
            if (st.ws !== ws) return;
            let msg;
            try { msg = JSON.parse(event.data); } catch (e) { return; }
            if (!msg || typeof msg !== 'object') return;
            if (msg.type === 'command') {
                handleCommand(msg, ws).catch(function (e) {
                    console.warn('[StageControl] command failed:', e);
                });
                return;
            }
            if (msg.type === 'registered') {
                // 注册成功后再推一次状态，缩短编导台看到画面的等待时间
                statusNow();
                if (msg.data && msg.data.online === false) {
                    // 理论上不会出现；留作诊断
                    console.warn('[StageControl] registered but not online:', msg.data);
                }
            }
        };

        ws.onclose = function (event) {
            if (st.ws !== ws) return;
            st.ws = null;
            stopLoops();
            if (event && event.code === 4009) {
                st.replaced = true;
                cancelReconnectTimer();
                notice('舞台控制已由另一个页面接管');
                return;
            }
            if (event && event.code === 4401) {
                st.stopped = true;
                cancelReconnectTimer();
                notice('编导台控制令牌无效：请在舞台页 URL 加 ?control_token=…');
                return;
            }
            if (event && event.code === 4008) {
                // 另一个舞台页正在投屏：保持低频重试，等它关闭/离线后再接管。
                cancelReconnectTimer();
                notice('另一个舞台页正在投屏；本页会在它离线后自动接管');
                scheduleConnect(5000);
                return;
            }
            scheduleReconnect();
        };

        ws.onerror = function () { /* 关闭后统一重连，避免浏览器报错 */ };
    }

    function closeControl() {
        st.stopped = true;
        clearRetry();
        cancelReconnectTimer();
        stopLoops();
        const ws = st.ws;
        st.ws = null;
        if (ws) {
            try { ws.close(); } catch (e) { /* ignore */ }
        }
    }

    async function setRecordRemote(on) {
        try {
            if (typeof setRecording === 'function') {
                return await setRecording(on);
            }
            // 兜底：页面没有 setRecording 时直接调 /record
            const sid = readSessionId();
            if (!sid) throw new Error('数字人还没连上');
            const response = await fetch('/record', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({type: on ? 'start_record' : 'end_record', sessionid: String(sid)}),
            });
            const data = await response.json().catch(function () { return null; });
            if (!response.ok || !data || data.code !== 0) {
                throw new Error((data && (data.msg || data.message))
                    || (response.ok ? '录像接口未返回有效结果' : 'HTTP ' + response.status));
            }
            return data;
        } catch (e) {
            throw new Error('录像操作失败：' + ((e && e.message) || e));
        }
    }

    function setCaptionsVisible(visible) {
        if (typeof window.applyStageCaptionPolicy === 'function') {
            window.applyStageCaptionPolicy('desk', visible);
        } else {
            document.body.classList.toggle('captions-off', !visible);
        }
        return {visible: !!visible};
    }

    function setAudioMuted(muted) {
        const audio = document.getElementById('audio');
        if (!audio) throw new Error('当前页面没有 #audio');
        if (typeof window.applyViewerAudio === 'function') window.applyViewerAudio(!!muted);
        else audio.muted = !!muted;
        const hint = document.getElementById('stageMuteHint');
        if (hint) hint.textContent = muted ? '节目已静音，由编导台恢复。' : '';
        return {muted: !!audio.muted};
    }

    function showStandby(text) {
        const el = document.getElementById('guestStandby');
        if (!el) return {shown: false};
        const title = document.getElementById('guestStandbyTitle');
        const sub = document.getElementById('guestStandbyText');
        const raw = String(text || '').trim() || '请稍候';
        const parts = raw.split('|');
        if (title) title.textContent = parts[0].trim() || '请稍候';
        if (sub) sub.textContent = (parts[1] || '大会即将开始，感谢您的等待').trim();
        el.hidden = false;
        document.body.classList.add('guest-standby-on');
        return {shown: true};
    }

    function hideStandby() {
        const el = document.getElementById('guestStandby');
        if (el) el.hidden = true;
        document.body.classList.remove('guest-standby-on');
        return {shown: false};
    }

    // ─── #328 双语字幕 ────────────────────────────────────────
    // 定稿句先按原时机发给编导台，译文返回后补一条同 speaker+text 的 caption，
    // 携带 translation/lang/terms/translation_unavailable；服务端按同文合并。
    const CAPTION_TRANSLATE_API = '/api/host/caption/translate';
    const CAPTION_LANG_DEFAULT = 'en';
    const CAPTION_TRANSLATE_TIMEOUT_MS = 5000;
    let captionTrSeq = 0;

    function captionTargetLang() {
        try {
            const fromQuery = String(new URLSearchParams(location.search).get('caption_lang') || '').trim();
            if (fromQuery) return fromQuery;
            const saved = String(localStorage.getItem('kunyu_caption_lang_v1') || '').trim();
            if (saved) return saved;
        } catch (e) { /* 隐私模式 / 无 location */ }
        return CAPTION_LANG_DEFAULT;
    }

    function captionMeetingScope() {
        const instance = String(window.ShowAgent?.meetingInstance?.() || '').trim();
        return instance ? {meeting_instance: instance} : {};
    }

    function patchCaptionTranslation(base) {
        const text = String((base && base.text) || '').trim();
        if (!text) return;
        const lang = captionTargetLang();
        const seq = ++captionTrSeq;
        const post = function (fields) {
            if (seq !== captionTrSeq) return;   // 新定稿已出：旧句译文不再回写
            const scope = {};
            if (base.meeting_instance) scope.meeting_instance = base.meeting_instance;
            if (base.program_session_id) scope.program_session_id = base.program_session_id;
            send({
                type: 'caption',
                data: Object.assign({
                    speaker: base.speaker,
                    text: text,
                    t: base.t,
                    final: true,
                    lang: lang,
                }, scope, fields),
            });
        };
        if (typeof fetch !== 'function' || text.length > 1200) {
            post({translation_unavailable: true});
            return;
        }
        let ctrl = null;
        try { ctrl = new AbortController(); } catch (e) { ctrl = null; }
        let timedOut = false;
        const timer = ctrl ? setTimeout(function () {
            timedOut = true;
            try { ctrl.abort(); } catch (e) { /* 已结束 */ }
        }, CAPTION_TRANSLATE_TIMEOUT_MS) : null;
        fetch(CAPTION_TRANSLATE_API, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({text: text, lang: lang, final: true}),
            cache: 'no-store',
            signal: ctrl ? ctrl.signal : undefined,
        }).then(function (resp) {
            if (!resp || !resp.ok) return null;
            return resp.json().catch(function () { return null; });
        }).then(function (payload) {
            clearTimeout(timer);
            if (seq !== captionTrSeq) return;
            const data = payload && payload.code === 0 && payload.data ? payload.data : null;
            const translation = data && !data.translation_unavailable
                ? String(data.translation || '').trim() : '';
            post(translation
                ? {
                    translation: translation,
                    lang: String(data.lang || lang),
                    terms: Array.isArray(data.terms) ? data.terms : [],
                    translation_unavailable: false,
                }
                : {translation_unavailable: true});
        }).catch(function (err) {
            clearTimeout(timer);
            if (timedOut || (err && err.name !== 'AbortError')) post({translation_unavailable: true});
        });
    }

    function flushCaption(force) {
        if (st.captionTimer) {
            clearTimeout(st.captionTimer);
            st.captionTimer = null;
        }
        const item = st.pendingCaption;
        if (!item || !item.text) return;
        st.pendingCaption = null;
        const text = String(item.text).trim();
        if (!text) return;
        if (!force && text === st.lastCaptionText && Date.now() - st.lastCaptionAt < 5000) return;
        st.lastCaptionText = text;
        st.lastCaptionAt = Date.now();
        const payload = Object.assign(
            {speaker: window.KunyuCaption?.speakerName?.(item.speaker) || item.speaker || '小泰', text: text, t: Date.now(), final: true},
            captionMeetingScope());
        send({type: 'caption', data: payload});
        patchCaptionTranslation(payload);
    }

    function onSubtitle(data, speaker, fullText) {
        if (!data) return;
        if (data.cancelled === true) {
            st.speaking = false;
            st.pendingCaption = null;
            if (st.captionTimer) {
                clearTimeout(st.captionTimer);
                st.captionTimer = null;
            }
            return;
        }
        if (data.status === 'start') {
            st.speaking = true;
            return;
        }
        if (data.status === 'partial' || data.partial) return;
        const fromUser = !!(data.from === 'user' || data.source === 'user' || data.speaker === 'user');
        if (fromUser) {
            st.speaking = false;
            const text = String(fullText || data.text || '').trim();
            if (text) {
                st.pendingCaption = {speaker: speaker || '你', text: text};
                flushCaption(true);
            }
            return;
        }
        if (data.status === 'end') {
            st.speaking = false;
            const text = String(fullText || data.text || '').trim();
            if (text) {
                st.pendingCaption = {speaker: speaker || '小泰', text: text};
                if (st.captionTimer) clearTimeout(st.captionTimer);
                st.captionTimer = setTimeout(function () { flushCaption(true); }, 900);
            }
            return;
        }
        if (!data.status) {
            st.speaking = false;
            const text = String(fullText || data.text || '').trim();
            if (text) {
                st.pendingCaption = {speaker: speaker || '小泰', text: text};
                flushCaption(true);
            }
        }
    }

    async function handleCommand(msg, sourceWs) {
        const id = msg.id;
        const action = String(msg.action || '');
        const args = msg.args && typeof msg.args === 'object' ? msg.args : {};
        let result = null;
        let error = '';
        try {
            switch (action) {
                case 'start_media': {
                    cancelReconnectTimer();
                    const conn = readConnState();
                    if (conn === 'connected') {
                        result = {state: 'connected'};
                    } else if (conn === 'connecting') {
                        result = {state: 'connecting'};
                    } else if (typeof start === 'function') {
                        start();
                        result = {state: 'starting'};
                    } else {
                        throw new Error('当前页面没有媒体连接');
                    }
                    break;
                }
                case 'stop_media': {
                    if (typeof stop !== 'function') throw new Error('当前页面没有媒体连接');
                    cancelReconnectTimer();
                    stop();
                    result = {state: 'stopped'};
                    break;
                }
                case 'reconnect_media': {
                    if (typeof stop !== 'function' || typeof start !== 'function') {
                        throw new Error('当前页面没有媒体连接');
                    }
                    cancelReconnectTimer();
                    stop();
                    st.reconnectTimer = setTimeout(function () {
                        st.reconnectTimer = null;
                        if (st.stopped || st.replaced) return;
                        try { start(); } catch (e) { console.warn('[StageControl] reconnect start failed:', e); }
                    }, 700);
                    result = {state: 'reconnecting'};
                    break;
                }
                case 'record_start':
                    result = {recording: true, data: await setRecordRemote(true)};
                    break;
                case 'record_stop':
                    result = {recording: false, data: await setRecordRemote(false)};
                    break;
                case 'bigscreen_enter': {
                    if (typeof enterBigScreen !== 'function') throw new Error('当前页面没有大屏模式');
                    // 远程调用拿不到浏览器手势，requestFullscreen 可能被拒；
                    // 页面仍会切到全屏覆盖层，现场用 F11/浏览器全屏即可。
                    enterBigScreen().catch(function () {});
                    result = {bigscreen: true};
                    break;
                }
                case 'bigscreen_exit':
                    if (typeof exitBigScreen === 'function') exitBigScreen();
                    result = {bigscreen: false};
                    break;
                case 'captions_set':
                    result = setCaptionsVisible(!!args.visible);
                    break;
                case 'captions_clear':
                    if (typeof clearSubtitles === 'function') clearSubtitles();
                    result = {cleared: true};
                    break;
                case 'audio_mute_set':
                    result = setAudioMuted(!!args.muted);
                    break;
                case 'enable_audio':
                    if (typeof enableAudio !== 'function') throw new Error('当前页面没有音频恢复入口');
                    enableAudio();
                    result = {enabled: true};
                    break;
                case 'standby_show':
                    result = showStandby(args.text);
                    break;
                case 'standby_hide':
                    result = hideStandby();
                    break;
                case 'ping':
                    result = {pong: Date.now()};
                    break;
                default:
                    throw new Error('unsupported action: ' + action);
            }
        } catch (e) {
            error = (e && e.message) || String(e);
        }
        if (sourceWs !== st.ws) return; // Never ACK a previous socket on its successor.
        send({
            type: 'ack',
            id: id,
            ok: !error,
            error: error || null,
            result: result,
        });
        statusNow();
        setTimeout(captureFrame, 800);
    }

    // 供舞台页其它逻辑主动同步（连接状态变化/发送完成时）
    window.StageControl = {
        syncNow: function () {
            statusNow();
            captureFrame();
        },
        onSubtitle: onSubtitle,
        close: closeControl,
        start: function () {
            st.stopped = false;
            st.replaced = false;
            st.retry = 0;
            cancelReconnectTimer();
            connect();
        },
        status: stageStatus,
    };

    // 现场热回滚：Ctrl+Alt+K 断开远程控制，媒体会话不受影响；
    // 需要恢复时在舞台页执行 StageControl.start() 或刷新页面。
    document.addEventListener('keydown', function (event) {
        if (event.ctrlKey && event.altKey && String(event.key).toLowerCase() === 'k') {
            event.preventDefault();
            closeControl();
            notice('远程编导台已断开（本机编导台仍可用）');
        }
    });

    connect();
})();
