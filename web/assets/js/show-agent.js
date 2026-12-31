/*
 * 舞台页 ↔ Show Control Plane v1 代理（index.html 专用）
 *
 * 职责（与 deploy/docs/SHOW-CONTROL-CONTRACT-20261206.md 对齐）：
 * 1. 连接 /api/show/ws?role=stage&page=index，上报 hello/status；
 * 2. 接收全量 state，按 revision 去重并应用 Program/字幕/静音/大屏/数字人状态；
 * 3. 执行舞台本地命令（数字人启停、录像、清字幕、大屏、静音）并回 ack；
 * 4. 5fps 推预览帧；编导台监看时把节目音频降采样成 16k mono PCM 推回；
 * 5. 控制面断开时提供 Esc 本地兜底和 Ctrl+Alt+K 热回滚，不影响媒体会话。
 *
 * 与 stage-control.js 的区别：本文件只对接 Show Control Plane，不修改
 * index.html，也不接管 WebRTC/媒体生命周期；缺失的节目覆盖层会按需创建。
 */
(function () {
    'use strict';

    const VERSION = '1.0.1';
    if (window.ShowAgent && window.ShowAgent.__showAgent === true) return;

    const LS_TOKEN = 'kunyu_control_token_v1';
    const SS_OWNER = 'kunyu_stage_owner_v1';
    const params = new URLSearchParams(location.search);
    let token = params.get('control_token') || params.get('token') || params.get('show_token') || '';
    if (token) {
        try { localStorage.setItem(LS_TOKEN, token); } catch (e) { /* 隐私模式 */ }
    } else {
        try { token = localStorage.getItem(LS_TOKEN) || ''; } catch (e) { /* ignore */ }
    }

    // 舞台页身份：用 sessionStorage 而不是 localStorage——同一标签页刷新
    // 保持身份（刷新可接管自己），新开标签页拿到新身份，只能等主舞台让位。
    let stageOwner = '';
    function stageOwnerId() {
        if (stageOwner) return stageOwner;
        try {
            stageOwner = sessionStorage.getItem(SS_OWNER) || '';
            if (!stageOwner) {
                stageOwner = 'pg-' + (window.crypto && window.crypto.randomUUID
                    ? window.crypto.randomUUID()
                    : Date.now().toString(36) + Math.random().toString(36).slice(2));
                sessionStorage.setItem(SS_OWNER, stageOwner);
            }
        } catch (e) {
            stageOwner = 'pg-' + Date.now().toString(36) + Math.random().toString(36).slice(2);
        }
        return stageOwner;
    }

    const st = {
        ws: null,
        stopped: false,
        userStopped: false,
        standby: false,
        retry: 0,
        retryTimer: null,
        syncFallbackTimer: null,
        statusTimer: null,
        statusPaceTimer: null,
        statusLastAt: 0,
        frameTimer: null,
        viewerVisibleTimer: null,
        canvas: null,
        frameSeq: 0,
        audioSeq: 0,

        state: null,
        lastAppliedRevision: null,
        hasApplied: false,
        programScene: 'avatar_live',

        captionMode: 'all',
        captionVisible: true,
        speaking: false,
        lastCaptionText: '',
        lastCaptionAt: 0,
        captionHideTimer: null,

        monitorActive: false,
        lastMonitorSeq: null,
        bigscreenTransition: null,
        // 编导台最近一次下发的 display.bigscreen，以及本页用户最后一次手动
        // 大屏选择（null = 跟随编导台）。见 applyBigscreen。
        bigscreenState: null,
        bigscreenLocal: null,
        applyingBigscreen: false,

        audioTap: null,
        audioTapAttempted: false,
        audioPending: null,
        audioError: null,
        serverAudioMuted: false,

        avatarActionAt: 0,
        lastDesired: null,
        avatarReconnectTimer: null,
        // 最近一次 avatar_start 发起连接的时刻；connecting 卡太久就据此强制重连，
        // 避免「点连接后一直 connecting 不动、也不失败」。
        avatarStartAt: 0,
        // 被 4s 抑制窗口挡下的 desired，窗口结束后补执行，避免命令被永久吞掉。
        pendingDesired: null,
        pendingDesiredTimer: null,

        captionObserver: null,
        captionObserverTimer: null,
        captionLiveBound: false,

        stateRequestPending: false,
        pollTimer: null,
        pollInFlight: false,
        pollForceOnce: false,
        toastTimer: null,
        // 控制面链路：accepted 只表示当前这条 WS 已收到服务端 hello/registered，
        // 即“控制面真的接上了本页”。仅 onopen 不算——公网路径代理下舞台 WS
        // 会先 101 再被服务端以 4403 拒绝，把握手成功当已连接就会误报
        // “连接中断，正在重连…”。linkNotice 记录“重连中”提示是否还在屏上，
        // 恢复后换成“已重新连接”。
        accepted: false,
        everConnected: false,
        linkNotice: false,
        // Last control-plane rejection (for example a 4403 same-origin refusal
        // behind the public path proxy). Exposed in statusPayload so the
        // director can name the real blocker instead of guessing "network".
        controlError: '',
        controlCloseCode: 0,

        // 最近一次 ShowState 里的会议实例/状态：display 媒体据此加入当前节目，
        // 会议 closed 或实例切换时立即停播。
        meetingInstance: '',
        meetingState: '',
        meetingRunning: false,
    };

    // avatar_start 后处于 connecting 的容忍时长：超过就认为上一次连接卡死，
    // 主动 stop()+start() 重来，而不是继续回 connecting 让页面无限等待。
    const AVATAR_CONNECTING_GUARD_MS = 25000;

    // ─── 基础工具 ─────────────────────────────────────────────
    function nowMs() {
        try { return performance.now(); } catch (e) { return Date.now(); }
    }

    function shortError(e) {
        const text = (e && e.message) || String(e || '未知错误');
        return text.slice(0, 220);
    }

    function pageFn(name) {
        try {
            const fn = window[name];
            return typeof fn === 'function' ? fn : null;
        } catch (e) {
            return null;
        }
    }

    function readConnState() {
        try {
            if (typeof drivingState !== 'undefined' && drivingState === 'error') return 'error';
            if (typeof connState !== 'undefined' && connState && connState !== 'idle') {
                return String(connState);
            }
        } catch (e) { /* TDZ 或未声明 */ }
        try {
            if (window.connState) return String(window.connState);
        } catch (e) { /* ignore */ }
        try {
            if (typeof connState !== 'undefined') return String(connState);
        } catch (e) { /* ignore */ }
        return 'idle';
    }

    function readSessionId() {
        try {
            if (typeof sessionid !== 'undefined' && sessionid) return String(sessionid);
        } catch (e) { /* ignore */ }
        try {
            if (window.sessionid) return String(window.sessionid);
        } catch (e) { /* ignore */ }
        return null;
    }

    function readRecording() {
        try {
            if (typeof recording !== 'undefined') return !!recording;
        } catch (e) { /* ignore */ }
        try {
            if (typeof window.recording !== 'undefined') return !!window.recording;
        } catch (e) { /* ignore */ }
        return !!(st.state && st.state.avatar && st.state.avatar.recording);
    }

    function readLastFrameAt() {
        if (typeof window.stagePresentedFrameAgeMs === 'function') {
            const age = window.stagePresentedFrameAgeMs();
            return age === null ? 0 : Date.now() - age;
        }
        try {
            if (typeof lastVideoFrameAt !== 'undefined' && lastVideoFrameAt) {
                return Number(lastVideoFrameAt) || 0;
            }
        } catch (e) { /* ignore */ }
        try {
            return Number(window.lastVideoFrameAt) || 0;
        } catch (e) {
            return 0;
        }
    }

    function viewportInfo() {
        return {
            width: Math.max(0, Number(window.innerWidth) || 0),
            height: Math.max(0, Number(window.innerHeight) || 0),
            dpr: Number(window.devicePixelRatio) || 1,
            visible: document.visibilityState !== 'hidden',
        };
    }

    // 大屏覆盖层会完整盖住主 #video；统计/预览必须读当前可见的元素，
    // 否则会拿到上百秒的 frame_age 和接近 100% 的 dropped。
    function activeVideo() {
        const big = document.getElementById('bigscreenVideo');
        const main = document.getElementById('video');
        const stage = document.getElementById('bigscreen');
        if (stage && !stage.hidden) return big || main;
        return main || big;
    }

    function bigscreenOn() {
        const stage = document.getElementById('bigscreen');
        return !!stage && !stage.hidden;
    }

    // 主 #video 在大屏时被完全盖住，Chrome 会停止它的 rVFC；舞台的
    // “假在线”看门狗只认全局 lastVideoFrameAt。这里给真正可见的
    // #bigscreenVideo 单独挂一个帧时钟，大屏期间持续刷新它。
    function syncBigscreenClock(force) {
        if (typeof window.stagePresentedFrameAgeMs === 'function') return;  // New stage owns the observer.
        const big = document.getElementById('bigscreenVideo');
        if (!big || typeof big.requestVideoFrameCallback !== 'function') return;
        if (big.__kunyuBigClock && !force) return;
        big.__kunyuBigClock = true;
        const gen = (big.__kunyuBigClockGen || 0) + 1;
        big.__kunyuBigClockGen = gen;
        const tick = () => {
            if (gen !== big.__kunyuBigClockGen) return;
            if (bigscreenOn() && big.srcObject) {
                try { if (typeof lastVideoFrameAt !== 'undefined') lastVideoFrameAt = Date.now(); } catch (e) { /* 非舞台页 */ }
            }
            if (typeof big.requestVideoFrameCallback === 'function') {
                big.requestVideoFrameCallback(tick);
            }
        };
        big.requestVideoFrameCallback(tick);
    }

    // 页面从后台切回来时先给看门狗一个宽限期。后台期间浏览器会暂停
    // rVFC，不能把这段“不可见”误判成媒体断流；同时重新挂一次大屏时钟，
    // 防止浏览器在后台把 rVFC 回调取消。
    document.addEventListener('visibilitychange', function () {
        if (st.viewer) sendViewerVisibility(st.ws);
        else if (st.accepted) statusNow();
        if (document.hidden) return;
        try { if (typeof lastVideoFrameAt !== 'undefined') lastVideoFrameAt = Date.now(); } catch (e) { /* 非舞台页 */ }
        syncBigscreenClock(true);
    });

    // 进入大屏时 #bigscreenVideo 才真正可见。若它在隐藏期间被浏览器暂停
    // rVFC，必须强制重挂一次时钟；否则大屏刚打开时看门狗仍可能误判。
    function hookBigscreenToggle() {
        if (window.__kunyuBigscreenToggleHook) return;
        const realEnter = window.enterBigScreen;
        const realExit = window.exitBigScreen;
        if (typeof realEnter !== 'function' || typeof realExit !== 'function') return;
        // 自动探测 / 脚本加载期间，用户可能已经点过进入大屏或 Esc。
        if (typeof _bigscreenIntent !== 'undefined' && _bigscreenIntent > 0) {
            st.bigscreenLocal = bigscreenOn();
        }
        window.__kunyuBigscreenToggleHook = true;
        document.addEventListener('fullscreenchange', function () {
            syncBlackoutSurface();
            syncHomeProgramSurface();
        });
        window.enterBigScreen = function () {
            // 本页手动进大屏：记住本页选择，后续 state 对账不再收回（编导台
            // 真正切换 display.bigscreen 时才清掉）。
            if (!st.applyingBigscreen) st.bigscreenLocal = true;
            const result = realEnter.apply(this, arguments);
            // enterBigScreen 先同步打开覆盖层，再等待原生全屏授权；不能先闪出节目。
            syncBlackoutSurface();
            syncHomeProgramSurface();
            const after = () => {
                try { if (typeof lastVideoFrameAt !== 'undefined') lastVideoFrameAt = Date.now(); } catch (e) { /* 非舞台页 */ }
                syncBigscreenClock(true);
            };
            if (result && typeof result.then === 'function') {
                return result.then(function (value) { after(); return value; });
            }
            after();
            return result;
        };
        window.exitBigScreen = function () {
            if (!st.applyingBigscreen) st.bigscreenLocal = false;
            const result = realExit.apply(this, arguments);
            syncBlackoutSurface();
            syncHomeProgramSurface();
            try { if (typeof lastVideoFrameAt !== 'undefined') lastVideoFrameAt = Date.now(); } catch (e) { /* 非舞台页 */ }
            return result;
        };
    }

    function videoStats() {
        const video = activeVideo();
        let width = 0;
        let height = 0;
        let ready = 0;
        let paused = true;
        let frames = 0;
        let dropped = 0;
        if (video) {
            width = Number(video.videoWidth) || 0;
            height = Number(video.videoHeight) || 0;
            ready = Number(video.readyState) || 0;
            paused = !!video.paused;
            try {
                if (typeof video.getVideoPlaybackQuality === 'function') {
                    const q = video.getVideoPlaybackQuality();
                    frames = Number(q.totalVideoFrames) || 0;
                    dropped = Number(q.droppedVideoFrames) || 0;
                } else {
                    frames = Number(video.webkitDecodedFrameCount) || 0;
                    dropped = Number(video.webkitDroppedFrameCount) || 0;
                }
            } catch (e) { /* ignore */ }
        }
        const lastFrame = readLastFrameAt();
        const age = lastFrame ? Math.max(0, Math.round(Date.now() - lastFrame)) : null;
        const conn = readConnState();
        // Firefox MediaStream: a zero decoder counter may coexist with real
        // compositor callbacks. No active frame evidence means no fallback.
        if (!frames && age !== null && typeof window.stagePresentedFrameCount === 'function') {
            frames = window.stagePresentedFrameCount(video);
        }
        return {
            width: width,
            height: height,
            frames: frames,
            dropped: dropped,
            last_frame_age_ms: age,
            ready_state: ready,
            paused: paused,
            presented: typeof drivingState !== 'undefined' && drivingState === 'live' && conn === 'connected'
                && typeof _remoteVideoStream !== 'undefined' && !!_remoteVideoStream
                && video?.srcObject === _remoteVideoStream && ready >= 2 && width > 2 && height > 2 && !paused && !video.ended
                && _remoteVideoStream.getVideoTracks().some(track => track.readyState === 'live' && !track.muted)
                // A decoded image or loadeddata alone is not proof the active surface presented it.
                && typeof stageSurfaceCanPresent === 'function' && stageSurfaceCanPresent(video)
                && typeof window.stagePresentedFrameAgeMs === 'function' && age !== null,
            stalled: conn === 'connected' && age !== null && age > 6000,
        };
    }

    // Read the applied player, not the last programme command. A MediaStream
    // can stay attached and unpaused even when its audio track is disabled.
    function observeStageAudio() {
        const element = document.getElementById('audio');
        const stream = element?.srcObject;
        const viewer = window.__kunyuViewerAudio;
        const pageMuted = viewer?.localMuted === true;
        const zero = element?.volume === 0;
        const muted = element ? element.muted || zero : !!st.serverAudioMuted;
        // The server only emits audio frames while TTS is active; an idle
        // remote track therefore starts muted until the first speech frame.
        // A live, enabled track is usable (the element is playing and its clock
        // advances); requiring !track.muted blocked start/background advance
        // after any reconnect that happened between speeches.
        const hasTrack = !!stream?.getAudioTracks?.().some(track =>
            track.readyState === 'live' && track.enabled);
        return {element, stream, muted, hasTrack, pageMuted, zero, viewer,
            localMuted: pageMuted || zero,
            ready: !!(element && hasTrack && !element.paused && !muted && element.readyState >= 2)};
    }

    // Pair the current background document with its server-side primary
    // status. This opaque ID is not a credential and is never reused on reload.
    let openingReceiverId = '', backgroundAudioClock = null, openingSentAt = -Infinity;
    function backgroundAudioAge(output, revision) {
        if (!document.hidden || !st.accepted || st.viewer || st.standby ||
            st.ws?.readyState !== WebSocket.OPEN ||
            st.serverAudioMuted || !output.ready || output.localMuted ||
            output.viewer?.avatarOwnerMuted || output.viewer?.owner === false && !output.viewer.override) {
            backgroundAudioClock = null;
            return null;
        }
        const a=output.element, stream=output.stream, sid=readSessionId();
        const track=stream?.getAudioTracks?.().find(t=>t.readyState==='live'&&t.enabled);
        if(!sid||!track||!Number.isFinite(a.currentTime)){backgroundAudioClock=null;return null;}
        const now=performance.now(), time=a.currentTime;
        let mark=backgroundAudioClock;
        if(!mark||mark.a!==a||mark.stream!==stream||mark.track!==track||mark.sid!==sid||
           mark.revision!==revision||mark.ws!==st.ws||time<mark.time) {
            mark=backgroundAudioClock={a,stream,track,sid,revision,ws:st.ws,time,first:time,at:now};
        }
        if(time>mark.time){mark.time=time;mark.at=now;}
        if(now-mark.at>1600||time-mark.first<.12)return null;
        return Math.max(0,Math.round(now-mark.at));
    }
    function backgroundOpening(output, revision) {
        const age=backgroundAudioAge(output, revision);
        if(!document.hidden)return null;
        // Pre-meeting only: a leftover lower-third/title-card from an earlier
        // run may still cover the stage while the hidden receiver decodes and
        // plays normally. Match the upcoming first cue after start, without
        // accepting paused audio or a stalled/covered-out picture.
        const leftover=st.state?.meeting?.running!==true&&st.programScene==='lower_third';
        if(st.programScene!=='avatar_live'&&!leftover)return null;
        // Start measuring video alongside the audio clock. A throttled tab
        // may get only one timer tick before the receipt deadline.
        const video=window.stageOpeningBackgroundVideo?.(leftover);
        if(!video||age===null)return null;
        if(!openingReceiverId)openingReceiverId=Array.from(crypto.getRandomValues(new Uint8Array(16)),
            x=>x.toString(16).padStart(2,'0')).join('');
        return {...video,receiver:openingReceiverId,audio_age_ms:age};
    }

    function statusPayload() {
        const output = observeStageAudio();
        const conn = readConnState();
        const revision = Number.isFinite(st.lastAppliedRevision) ? st.lastAppliedRevision : 0;
        return {
            page: 'index.html',
            title: document.title || '',
            ts: Date.now(),
            sessionid: readSessionId(),
            conn: conn,
            recording: readRecording(),
            speaking: !!st.speaking,
            video: videoStats(),
            lowband: typeof window.__kunyuLowbandEvidence === 'function'
                ? window.__kunyuLowbandEvidence() : null,
            opening_background: backgroundOpening(output,revision),
            applied_revision: (() => {
                // 收到黑场不等于本机正在显示它，尤其是退出大屏但节目版本没变时。
                if (st.state?.program?.scene === 'blackout' &&
                    (st.programScene !== 'blackout' || !isShown(document.getElementById('showBlackout')))) return null;
                // 普通首页在会议未运行时隐藏残留节目覆盖层，也不算已上屏。
                const deferredScene = st.state?.program?.scene;
                if (deferredScene && deferredScene !== 'avatar_live' && deferredScene !== 'blackout'
                    && homeProgramDeferred(st.state)) return null;
                // 本地 Esc 兜底清掉覆盖层后，状态里的节目版本就不再是本机正在显示的画面。
                const overlayId = {holding:'guestStandby', emergency_line:'guestStandby',
                    qa_card:'showQaCard', lower_third:'showLowerThird'}[deferredScene];
                if (overlayId && (st.programScene !== deferredScene
                        || !isShown(document.getElementById(overlayId)))) return null;
                const slide = document.getElementById('stageDeckPage');
                return slide && !slide.hidden && !(slide.complete && slide.naturalWidth) ? null : revision;
            })(),
            program_scene: st.programScene,
            role: st.viewer ? 'viewer' : 'stage',
            viewer: !!st.viewer,
            accepted: st.accepted,
            ever_connected: !!st.everConnected,
            monitor_active: !!st.monitorActive,
            audio_monitor_error: st.audioError || null,
            captions_visible: !!st.captionVisible && st.captionMode !== 'off',
            captions_mode: st.captionMode,
            muted: output.muted,
            server_muted: !!st.serverAudioMuted,
            output_local_muted: output.localMuted,
            bigscreen: readBigscreen(),
            transport: (st.ws && st.ws.readyState === WebSocket.OPEN)
                ? 'ws'
                : (st.pollTimer ? 'poll' : 'off'),
            control_error: st.controlError || '',
            control_error_code: st.controlCloseCode || null,
            viewport: viewportInfo(),
            url: location.pathname,
        };
    }

    function helloPayload() {
        return {
            page: 'index.html',
            title: document.title || '',
            ts: Date.now(),
            sessionid: readSessionId(),
            conn: readConnState(),
            viewport: viewportInfo(),
            // 控制面新名字：operator=可写舞台，display=只读订阅（旧 stage/viewer 兼容）。
            role: st.viewer ? 'display' : 'operator',
            viewer: !!st.viewer,
            display: !!st.viewer,
        };
    }

    function wsUrl(role) {
        const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
        // 注册时带 visible：服务端据此允许可见页从后台占位页手里接管舞台位。
        // role=viewer 是只读观众屏：收同一份 ShowState，不执行命令、不报帧。
        const viewerMode = role === 'viewer';
        let url = proto + location.host + '/api/show/ws?role=' + (viewerMode ? 'viewer' : 'stage')
            + '&page=index'
            + '&owner=' + encodeURIComponent(stageOwnerId())
            + '&visible=' + (document.visibilityState === 'hidden' ? '0' : '1');
        if (viewerMode) {
            // 只有因 4008/4009 待命的舞台页能接回舞台位；显式观众页和编导台
            // 监视器是永久只读，不能算作“有人接班”而让服务端收回舞台页。
            url += '&standby=' + (st.standby ? '1' : '0');
            // 旧缓存页/外部监看若仍带 director_monitor=1，继续声明为只读监视器，
            // 防止被看护器当成可接班舞台；该页不再投影字幕或跟随大屏布局。
            if (params.get('director_monitor') === '1') url += '&monitor=1';
        }
        const plan = params.get('rundown_id') || params.get('rundown') || '';
        if (plan) url += '&plan=' + encodeURIComponent(plan);
        if (token) url += '&token=' + encodeURIComponent(token);
        return url;
    }

    function send(payload, maxBuffered) {
        const ws = st.ws;
        if (!ws || ws.readyState !== WebSocket.OPEN) return false;
        if (typeof maxBuffered === 'number' && ws.bufferedAmount > maxBuffered) return false;
        try {
            ws.send(JSON.stringify(payload));
            return true;
        } catch (e) {
            return false;
        }
    }

    const STATUS_PACE_MS = 100;
    function statusNow() {
        // 观众屏是只读的：不上报状态，也不参与监视/命令。
        if (st.viewer) return false;
        st.statusLastAt = Date.now();
        if (st.statusPaceTimer) {
            clearTimeout(st.statusPaceTimer);
            st.statusPaceTimer = null;
        }
        return send({type: 'status', data: statusPayload()});
    }

    // 播报起止状态变化时立即补报，100ms 内的连续变化合并成一次；2s 心跳仍由 tickStatus 保留。
    function statusChangeSoon() {
        if (st.viewer) return false;
        const wait = STATUS_PACE_MS - (Date.now() - st.statusLastAt);
        if (wait <= 0) return statusNow();
        if (!st.statusPaceTimer) {
            st.statusPaceTimer = setTimeout(function () {
                st.statusPaceTimer = null;
                statusNow();
            }, wait);
        }
        return false;
    }

    // ─── 用户可见提示 ─────────────────────────────────────────
    function showFallbackToast(text) {
        try {
            if (!document.body) return;
            let el = document.getElementById('showAgentToast');
            if (!el) {
                el = document.createElement('div');
                el.id = 'showAgentToast';
                el.style.position = 'fixed';
                el.style.top = '16px';
                el.style.left = '50%';
                el.style.transform = 'translateX(-50%)';
                el.style.zIndex = '4000';
                el.style.maxWidth = '86vw';
                el.style.padding = '9px 14px';
                el.style.borderRadius = '9px';
                el.style.background = 'rgba(24,24,27,.94)';
                el.style.color = '#FFFFFF';
                el.style.font = '13px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif';
                el.style.boxShadow = '0 12px 30px rgba(0,0,0,.35)';
                el.style.pointerEvents = 'none';
                document.body.appendChild(el);
            }
            el.textContent = text;
            el.style.display = 'block';
            clearTimeout(st.toastTimer);
            st.toastTimer = setTimeout(function () {
                const node = document.getElementById('showAgentToast');
                if (node) node.style.display = 'none';
            }, 5200);
        } catch (e) { /* 提示失败不影响控制面 */ }
    }

    // opts 直接交给页面层 flashMonitorNotice：sticky=true 表示提示在屏上
    // 保留到下一次 notice（重连中→已重新连接），否则沿用 2.2s 自动淡出。
    function notice(text, opts) {
        const msg = String(text || '').slice(0, 300);
        try {
            const el = document.getElementById('monitorNotice');
            const fn = pageFn('flashMonitorNotice');
            if (fn && el) {
                fn(msg, opts);
                return;
            }
        } catch (e) { /* ignore */ }
        console.warn('[ShowAgent]', msg);
        showFallbackToast(msg);
    }

    // ─── 节目覆盖层（缺失时动态创建）──────────────────────────
    const DYNAMIC_FLAG = '__showAgentDynamic';

    function applyStyle(el, styles) {
        if (!el || !styles) return;
        Object.keys(styles).forEach(function (key) {
            try { el.style[key] = styles[key]; } catch (e) { /* ignore */ }
        });
    }

    function ensureRoot(id, className, display, styles) {
        let el = document.getElementById(id);
        if (el) return el;
        el = document.createElement('div');
        el.id = id;
        if (className) el.className = className;
        el[DYNAMIC_FLAG] = true;
        el.__showAgentDisplay = display || 'flex';
        el.style.display = 'none';
        applyStyle(el, styles);
        document.body.appendChild(el);
        return el;
    }

    function ensureChild(id, parent, tag, className, text, styles) {
        let el = document.getElementById(id);
        if (el) return el;
        el = document.createElement(tag || 'div');
        el.id = id;
        if (className) el.className = className;
        if (text) el.textContent = text;
        applyStyle(el, styles);
        if (parent) parent.appendChild(el);
        return el;
    }

    function ensureOverlays() {
        if (!document.body) return;

        // 客屏待机 / holding / emergency_line 共用一块品牌待机层
        const standby = ensureRoot('guestStandby', 'guest-standby', 'flex', {
            position: 'fixed',
            top: '0',
            right: '0',
            bottom: '0',
            left: '0',
            zIndex: '2000',
            display: 'none',
            alignItems: 'center',
            justifyContent: 'center',
            flexDirection: 'column',
            textAlign: 'center',
            boxSizing: 'border-box',
            padding: '6vw',
            color: '#FFFFFF',
            gap: 'clamp(12px, 1.6vw, 22px)',
            background: 'radial-gradient(ellipse at 50% 30%, rgba(215,0,27,.16), transparent 58%), radial-gradient(ellipse at 50% 120%, #1A1B20 0%, #050506 66%)',
        });
        ensureChild('guestStandbyTitle', standby, 'div', 'guest-standby-title', '请稍候', {
            fontSize: 'clamp(24px, 3.6vw, 64px)',
            fontWeight: '700',
            lineHeight: '1.2',
            margin: '0',
        });
        ensureChild('guestStandbyText', standby, 'div', 'guest-standby-text', '大会即将开始，感谢您的等待', {
            fontSize: 'clamp(14px, 1.6vw, 24px)',
            color: '#D4D4D8',
            margin: '0',
        });
        if (standby[DYNAMIC_FLAG] || !standby.querySelector('.guest-standby-brand')) {
            ensureChild('guestStandbyBrand', standby, 'div', 'guest-standby-brand', '神州鲲泰 · 智算神州 鲲泰领航', {
                position: 'absolute',
                bottom: 'clamp(18px, 3vh, 42px)',
                left: '0',
                right: '0',
                fontSize: 'clamp(9px, .9vw, 14px)',
                letterSpacing: '.24em',
                color: '#71717A',
            });
        }

        // 黑场
        const blackout = ensureRoot('showBlackout', 'show-overlay show-blackout', 'flex', {
            position: 'fixed',
            top: '0',
            right: '0',
            bottom: '0',
            left: '0',
            zIndex: '1900',
            display: 'none',
            background: '#000000',
        });
        ensureChild('showBlackoutNote', blackout, 'span', '', '', {
            position: 'absolute',
            bottom: '12px',
            fontSize: '10px',
            color: '#1A1A1A',
            pointerEvents: 'none',
        });

        // 观众问题卡
        const qa = ensureRoot('showQaCard', 'show-overlay show-qa', 'flex', {
            position: 'fixed',
            top: '0',
            right: '0',
            bottom: '0',
            left: '0',
            zIndex: '1900',
            display: 'none',
            alignItems: 'center',
            justifyContent: 'center',
            flexDirection: 'column',
            textAlign: 'center',
            boxSizing: 'border-box',
            padding: '6vw',
            gap: 'clamp(10px, 1.4vw, 20px)',
            color: '#FFFFFF',
            background: 'radial-gradient(ellipse at 50% 28%, rgba(215,0,27,.20), transparent 60%), radial-gradient(ellipse at 50% 120%, #1A1B20 0%, #050506 70%)',
        });
        if (qa[DYNAMIC_FLAG] && !qa.__showAgentLogoAdded) {
            try {
                const logo = document.createElement('img');
                logo.src = '/assets/kutai-logo-white.png';
                logo.alt = '神州鲲泰 KUTAI';
                logo.style.height = 'clamp(38px, 5vw, 74px)';
                logo.style.width = 'auto';
                logo.style.opacity = '.96';
                qa.appendChild(logo);
                qa.__showAgentLogoAdded = true;
            } catch (e) { /* ignore */ }
        }
        if (qa[DYNAMIC_FLAG]) {
            ensureChild('showQaLabel', qa, 'div', 'show-qa-label', '观众提问 · AUDIENCE Q&A', {
                fontSize: 'clamp(10px, 1vw, 14px)',
                letterSpacing: '.24em',
                color: '#A1A1AA',
            });
        }
        ensureChild('showQaQuestion', qa, 'div', 'show-qa-question', '', {
            maxWidth: 'min(84vw, 1200px)',
            fontSize: 'clamp(24px, 4vw, 60px)',
            lineHeight: '1.35',
            fontWeight: '700',
            letterSpacing: '.01em',
        });
        ensureChild('showQaAsker', qa, 'div', 'show-qa-asker', '', {
            fontSize: 'clamp(13px, 1.4vw, 20px)',
            color: '#D4D4D8',
        });

        // 嘉宾名牌
        const lower = ensureRoot('showLowerThird', 'show-lower-third', 'block', {
            position: 'fixed',
            left: 'clamp(20px, 4vw, 72px)',
            bottom: 'clamp(40px, 7vh, 110px)',
            zIndex: '1900',
            display: 'none',
            minWidth: 'min(34vw, 520px)',
            maxWidth: 'min(78vw, 900px)',
            boxSizing: 'border-box',
            padding: '14px 20px 15px 18px',
            borderLeft: '4px solid #D7001B',
            background: 'rgba(6, 7, 9, .78)',
            color: '#FFFFFF',
            boxShadow: '0 18px 50px rgba(0,0,0,.35)',
        });
        ensureChild('showLowerName', lower, 'div', 'show-lower-name', '', {
            fontSize: 'clamp(18px, 2.2vw, 34px)',
            fontWeight: '700',
            lineHeight: '1.2',
        });
        ensureChild('showLowerTitle', lower, 'div', 'show-lower-title', '', {
            marginTop: '4px',
            fontSize: 'clamp(11px, 1.2vw, 18px)',
            color: '#D4D4D8',
        });
    }

    function isShown(el) {
        if (!el) return false;
        if (el[DYNAMIC_FLAG]) return el.style.display !== 'none';
        return !el.hasAttribute('hidden') && el.style.display !== 'none';
    }

    function setShown(el, shown) {
        if (!el) return;
        if (el[DYNAMIC_FLAG]) {
            el.style.display = shown ? (el.__showAgentDisplay || 'flex') : 'none';
            return;
        }
        if (shown) {
            el.removeAttribute('hidden');
        } else {
            el.setAttribute('hidden', '');
        }
    }

    function hideAllProgramOverlays() {
        setShown(document.getElementById('guestStandby'), false);
        setShown(document.getElementById('showBlackout'), false);
        setShown(document.getElementById('showQaCard'), false);
        setShown(document.getElementById('showLowerThird'), false);
        try { document.body.classList.remove('guest-standby-on'); } catch (e) { /* ignore */ }
        try { document.body.classList.remove('show-scene-emergency'); } catch (e) { /* ignore */ }
    }

    function setText(id, text) {
        const el = document.getElementById(id);
        if (el) el.textContent = String(text === null || text === undefined ? '' : text);
    }

    function applyStandbyCover(standby, id, title) {
        if (!standby) return;
        const src = typeof stageCoverAsset === 'function' ? stageCoverAsset(id) : '';
        const current = standby.querySelector('.show-standby-cover');
        if (src && current?.getAttribute('src') === src) {
            current.alt = title || '品牌待机画面';
            return;
        }
        current?.remove();
        standby.classList.remove('has-cover');
        if (!src) return;
        const image = new Image();
        image.className = 'show-standby-cover';
        image.alt = title || '品牌待机画面';
        image.hidden = true;
        image.onload = () => {
            if (image.parentNode !== standby) return;
            image.hidden = false;
            standby.classList.add('has-cover');
        };
        // 图片缺失时保留原有待机提示，不让画面退成一张黑底。
        standby.prepend(image);
        image.src = src;
    }

    function applyProgram(program, state) {
        ensureOverlays();
        const source = state || st.state;
        const data = (program && typeof program.data === 'object' && program.data) ? program.data : {};
        let scene = String((program && program.scene) || 'avatar_live');
        if (scene === '') scene = 'avatar_live';

        hideAllProgramOverlays();

        if (scene === 'blackout') {
            setText('showBlackoutNote', data.note || '');
            if (deferHomeBlackout()) scene = 'avatar_live';
            else setShown(document.getElementById('showBlackout'), true);
        } else if (homeProgramDeferred(source)) {
            // 普通首页在会议未运行时不是节目输出面：旧名牌/问答/待机不能盖住入口。
            scene = 'avatar_live';
        } else if (scene === 'holding' || scene === 'emergency_line') {
            const standby = document.getElementById('guestStandby');
            const emergency = scene === 'emergency_line';
            setText('guestStandbyTitle',
                data.title || (emergency ? '应急台词' : '请稍候'));
            setText('guestStandbyText',
                data.text || (emergency ? '' : '大会即将开始，感谢您的等待'));
            applyStandbyCover(standby, emergency ? '' : data.cover_id, data.title);
            setShown(standby, true);
            try {
                document.body.classList.add('guest-standby-on');
                document.body.classList.toggle('show-scene-emergency', emergency);
            } catch (e) { /* ignore */ }
        } else if (scene === 'qa_card') {
            setText('showQaQuestion', data.question || data.text || '');
            setText('showQaAsker', data.asker || '');
            setShown(document.getElementById('showQaCard'), true);
        } else if (scene === 'lower_third') {
            setText('showLowerName', data.name || '');
            setText('showLowerTitle', data.title || '');
            const lower = document.getElementById('showLowerThird');
            if (lower) {
                const card = data.note === 'kunyu:title-card';
                lower.classList.toggle('is-title-card', card);
                window.KunyuTitleCard?.paint(lower, card && data.titleStyle ? data.name || '' : null, data.titleStyle);
            }
            setShown(lower, true);
        } else {
            // avatar_live 或未知场景：保持正常画面，不把观众锁在覆盖层里
            scene = 'avatar_live';
        }

        st.programScene = scene;
        try { document.body.dataset.showScene = scene; } catch (e) { /* ignore */ }
        return scene;
    }

    function applyGraphic(graphic, scene) {
        const program = (graphic && typeof graphic === 'object') ? graphic.program : null;
        const hook = typeof window.kunyuApplyProgramGraphic === 'function'
            ? window.kunyuApplyProgramGraphic : null;
        if (!hook) return {graphic: null, applied: false};
        try {
            hook(program, scene);
            return {graphic: program ? program.id : null, applied: true};
        } catch (e) {
            console.warn('[ShowAgent] graphic apply failed:', e);
            return {graphic: null, applied: false};
        }
    }

    // This is a browser-surface receipt, not proof from a projector or speakers.
    function outputReady(state) {
        if (document.hidden || window.innerWidth <= 0 || window.innerHeight <= 0) return false;
        const scene = state.program?.scene, data = state.program?.data || {};
        const live = scene === 'avatar_live' || scene === 'lower_third';
        const graphic = live ? state.graphic?.program : null;
        if (live && state.display?.presenter === 'a924-glide-b' && graphic?.layout !== 'full' && graphic?.kind !== 'deck' && data.note !== 'kunyu:title-card'
                && !window.KunyuStagePresenter?.ready('a924-glide-b')) return false;
        const drawn = el => {
            if (!el || el.hidden || getComputedStyle(el).visibility !== 'visible') return false;
            const box = el.getBoundingClientRect();
            return box.width > 0 && box.height > 0;
        };
        const loaded = img => drawn(img) && img.complete && img.naturalWidth > 0 &&
            img.currentSrc === img.src;
        const slide = document.getElementById('stageDeckPage');
        if (graphic?.kind === 'deck') {
            return loaded(slide) && new URL(slide.currentSrc).pathname.endsWith(
                '/api/show/decks/' + graphic.id + '/' + Number(graphic.page) + '.jpg');
        }
        if (slide && !slide.hidden) return false;
        if (graphic) {
            const sig = 'show|' + graphic.id + '|' + (Number(graphic.page) || 1) + '/' + (Number(graphic.pages) || 1);
            if (typeof _sidebarSig === 'undefined' || _sidebarSig !== sig ||
                !['stageSidebar','bigscreenSidebar'].some(id => drawn(document.getElementById(id)))) return false;
            if (graphic.layout === 'full') return true;
        }
        if (scene === 'avatar_live') {
            const video = videoStats();
            return !!(video.presented && !video.stalled);
        }
        const id = {holding:'guestStandby', emergency_line:'guestStandby', blackout:'showBlackout',
            qa_card:'showQaCard', lower_third:'showLowerThird'}[scene];
        const element = id && document.getElementById(id);
        if (!drawn(element)) return false;
        if (scene === 'holding' && data.cover_id) {
            const image = element.querySelector('.show-standby-cover');
            return loaded(image) && typeof stageCoverAsset === 'function' &&
                image.getAttribute('src') === stageCoverAsset(data.cover_id);
        }
        return scene === st.programScene;
    }

    // A relay must advance both the underlying media and the visible output.
    // Keep the direct RTC contract. Never carry proof across a link replacement.
    function watchSourceProgress() {
        const link = typeof pc === 'undefined' ? null : pc;
        if (link?.transport !== 'https') return () => typeof pc === 'undefined' || pc?.transport !== 'https';
        if (typeof link.sourceFrames !== 'function') return () => false;
        let start = link.sourceFrames(activeVideo()), outerAtStart = 0;
        return outerFrames => {
            if (pc !== link) return false;
            const frames = link.sourceFrames(activeVideo());
            if (!Number.isSafeInteger(frames) || frames <= 0) return false;
            // During startup the relay may briefly have metadata only. The first
            // usable count is a baseline, never evidence of a new picture.
            if (!Number.isSafeInteger(start) || start <= 0) {
                start = frames;
                outerAtStart = outerFrames;
                return false;
            }
            return frames > start && outerFrames > outerAtStart;
        };
    }

    // A background meeting cue can be applied without a compositor paint.
    // Check its own media and binding. This must never acknowledge a normal TAKE.
    function backgroundCueReady(state) {
        const data = state.program?.data, deck = state.graphic?.program;
        if (!data?.rundown_id || !data.cue_id || st.programScene !== state.program.scene ||
                !st.accepted || st.serverAudioMuted || !state.lease?.id ||
                stageAudioLease?.id !== state.lease.id || stageAudioLease.control_run !== state.lease.control_run)
            return false;
        const slide = document.getElementById('stageDeckPage');
        if (deck) {
            if (deck.kind !== 'deck' || deck.rundown_id !== data.rundown_id || deck.cue_id !== data.cue_id ||
                    !slide || slide.hidden || !slide.complete || !slide.naturalWidth || slide.currentSrc !== slide.src ||
                    !new URL(slide.currentSrc).pathname.endsWith('/api/show/decks/' + deck.id + '/' + Number(deck.page) + '.jpg'))
                return false;
        } else if (slide && !slide.hidden) return false;
        const card = document.getElementById('showLowerThird');
        if (st.programScene === 'lower_third') {
            if (data.note !== 'kunyu:title-card' || !card || card.hidden ||
                    !card.classList.contains('is-title-card') || document.getElementById('showLowerName')?.textContent !== data.name)
                return false;
        } else if (st.programScene !== 'avatar_live' || (card && !card.hidden)) return false;
        const low = window.__kunyuLowbandEvidence?.();
        if (low?.active) {
            const now = Date.now();
            const fresh = at => Number.isFinite(at) && at <= now && now-at <= 1800;
            return low.audio_running && low.audio_connected && low.audio_packets > 0 && fresh(low.audio_at) &&
                fresh(low.frame_at) && ['live','render','stage'].includes(low.frame_source);
        }
        if (readConnState() !== 'connected' || !state.avatar?.sessionid || state.avatar.sessionid !== readSessionId())
            return false;
        // A hidden/minimized browser tab throttles timers and compositor work,
        // can freeze decoder frame counters, and an idle audio track's element
        // clock may stop advancing. For a live meeting the durable facts are:
        // this handler applied the committed revision, the lease is current,
        // the bound RTC session is live, and the actual stage elements have
        // attached, unpaused, unmuted audio/video. Paused or muted media still
        // never acknowledges.
        const video = activeVideo();
        const audio = observeStageAudio();
        const videoLive = !!video && !video.paused && !video.ended &&
            Number(video.readyState) >= 2 && Number(video.videoWidth) > 2 && Number(video.videoHeight) > 2 &&
            !!video.srcObject?.getVideoTracks?.().some(track => track.readyState === 'live' && track.enabled);
        const audioLive = audio.ready && !audio.localMuted && !audio.viewer?.avatarOwnerMuted &&
            !(audio.viewer?.owner === false && !audio.viewer?.override);
        const picture = !!deck || st.programScene === 'lower_third' ||
            !!window.stageOpeningBackgroundVideo?.() || videoLive;
        return audioLive && picture;
    }

    function reportOutput(ws, state, verify = null, rundown = false) {
        const revision = state.revision, started = nowMs(), deadline = started + 1800;
        const proof = state.confirm_presenter === true;
        const frames = proof ? videoStats().frames : 0;
        const sourceAdvanced = proof && watchSourceProgress();
        const backgroundAllowed = rundown && !proof && !verify;
        let raf1 = 0, raf2 = 0, wakeTimer = null, checkTimer = null, visibilityListener = null;
        function onAirStillApplied() {
            if (st.lastAppliedRevision === revision) return true;
            const cur = st.state;
            if (!cur || !state || typeof state !== 'object') return false;
            try {
                return JSON.stringify([cur.program, cur.graphic?.program, cur.audio,
                    cur.display?.voice, cur.display?.voice_theme])
                    === JSON.stringify([state.program, state.graphic?.program, state.audio,
                    state.display?.voice, state.display?.voice_theme]);
            } catch (_) { return false; }
        }
        const alive = () => ws === st.ws && !st.viewer && !st.standby && !st.stopped
            && Number.isSafeInteger(revision) && onAirStillApplied() && nowMs() < deadline;
        function clearVisibleWait() {
            if (wakeTimer) { clearTimeout(wakeTimer); wakeTimer = null; }
            if (raf1) { cancelAnimationFrame(raf1); raf1 = 0; }
            if (raf2) { cancelAnimationFrame(raf2); raf2 = 0; }
        }
        function stopWait() {
            clearVisibleWait();
            if (checkTimer) { clearTimeout(checkTimer); checkTimer = null; }
            if (visibilityListener) {
                document.removeEventListener('visibilitychange', visibilityListener);
                visibilityListener = null;
            }
        }
        function scheduleCheck() {
            if (!alive()) { stopWait(); return; }
            checkTimer = setTimeout(() => { checkTimer = null; check(); }, 60);
        }
        // Defer until the browser has had a render opportunity; image decoding is asynchronous.
        function check() {
            if (!alive()) { stopWait(); return; }
            if (proof && (state.avatar?.sessionid !== readSessionId() || stageAudioLease?.id !== state.lease?.id ||
                    stageAudioLease?.control_run !== state.lease?.control_run || document.hidden)) return;
            const video = proof && videoStats();
            const fresh = !proof || (sourceAdvanced(video.frames) && video.frames>frames && video.last_frame_age_ms!=null && video.last_frame_age_ms<=nowMs()-started &&
                    window.KunyuStagePresenter?.ready(state.display?.presenter));
            if (backgroundAllowed && document.hidden) {
                // Hidden receipts use the background applied contract only.
                if (!backgroundCueReady(state)) { scheduleCheck(); return; }
                if (statusNow()) { stopWait(); send({type:'rundown_applied', revision}); return; }
                scheduleCheck();
                return;
            }
            if (fresh && outputReady(state)) {
                stopWait();
                send(verify ? {type:'graphic_output_verified', revision, nonce:verify}
                    : {type:'output_applied', revision});
                return;
            }
            scheduleCheck();
        }
        function armVisible() {
            if (!alive()) { stopWait(); return; }
            if (raf1 || raf2) return;
            raf1 = requestAnimationFrame(() => {
                raf1 = 0;
                raf2 = requestAnimationFrame(() => { raf2 = 0; check(); });
            });
            if (backgroundAllowed) {
                if (wakeTimer) clearTimeout(wakeTimer);
                // A tab hidden before the rAF fires suspends callbacks; continue
                // the same receipt through the background applied contract.
                wakeTimer = setTimeout(() => {
                    wakeTimer = null;
                    if (!alive()) { stopWait(); return; }
                    if (document.hidden) { clearVisibleWait(); check(); }
                    else armVisible();
                }, 120);
            }
        }
        if (backgroundAllowed) {
            visibilityListener = () => {
                if (!alive()) { stopWait(); return; }
                clearVisibleWait();
                if (document.hidden) check();
                else armVisible();
            };
            document.addEventListener('visibilitychange', visibilityListener);
            if (document.hidden) check();
            else armVisible();
        } else requestAnimationFrame(() => requestAnimationFrame(check));
    }

    function applyCaptions(captions) {
        const c = (captions && typeof captions === 'object') ? captions : {};
        if (c.visible == null && c.mode == null) return {visible: st.captionVisible, mode: st.captionMode};
        let mode = c.mode == null ? st.captionMode : String(c.mode);
        if (mode !== 'all' && mode !== 'host_only' && mode !== 'off') mode = 'off';
        const visible = (c.visible == null ? st.captionVisible : c.visible === true) && mode !== 'off';
        st.captionMode = mode;
        st.captionVisible = visible;
        try {
            if (typeof window.applyStageCaptionPolicy === 'function') {
                window.applyStageCaptionPolicy('desk', visible, mode);
            } else {
                document.body.classList.toggle('captions-off', !visible);
                document.body.classList.toggle('captions-host-only', mode === 'host_only');
            }
            document.body.dataset.showCaptionMode = mode;
            if (mode !== 'host_only' || !visible) {
                clearUserCaptionVisibility();
            }
        } catch (e) { /* ignore */ }
        return {visible: visible, mode: mode};
    }

    // 独立提醒走唯一主舞台声道，不复用数字人的 <audio>，不改节目画面。
    let stageAudioKey = '', stageAudioGeneration = 0, stageAudioLease = null, stageAudioMeetingRunning = false, stageClip = null;
    // 文字提醒播放期间同屏上字幕；停止/播完/切换时撤下，避免字幕比声音多留。
    let stageClipCaption = false;

    function stopStageClip(reason) {
        const clip = stageClip;
        if (!clip) return;
        stageClip = null;
        clearTimeout(clip.deadline);
        clearTimeout(clip.leaseTimer);
        clip.controller.abort();
        if (clip.el) {
            clip.el.onended = clip.el.onerror = null;
            clip.el.pause();
            clip.el.removeAttribute('src');
            clip.el.load();
        }
        if (clip.url) URL.revokeObjectURL(clip.url);
        if (stageClipCaption) {
            stageClipCaption = false;
            const clear = pageFn('clearSubtitles');
            if (clear) try { clear(); } catch (e) { /* ignore */ }
        }
        clip.cancel(Error(reason || '本条语音已停止'));
    }

    function resetStageAudio() {
        stopStageClip('主舞台连接已变化');
        stageAudioKey = '';
        stageAudioGeneration = 0;
        stageAudioLease = null;
        stageAudioMeetingRunning = false;
    }

    function stageClipBlockReason() {
        if (st.serverAudioMuted || st.state?.audio?.muted === true) return '节目已静音，提醒未播放';
        if (st.state?.audio?.muted !== false) return '舞台声音状态尚未同步，提醒未播放';
        const {element, viewer, pageMuted, zero} = observeStageAudio();
        if (pageMuted) return '大屏本页已静音，提醒未播放';
        if (zero) return '大屏本页音量为零，提醒未播放';
        // The RTC mixer may mute only the avatar track. The short WAV is a
        // different element delivered solely to the authorized show-stage socket.
        // Never infer this exception for display pages or unknown/older mixers.
        if (!viewer?.avatarOwnerMuted && (element?.muted || (viewer?.owner === false && !viewer.override))) {
            return '大屏音频输出已静音，提醒未播放';
        }
        return '';
    }

    function stageAudioAuthority(ws) {
        return !!stageAudioKey && !st.viewer && !st.standby && !st.stopped &&
            st.ws === ws && ws?.readyState === WebSocket.OPEN;
    }

    // A page turn is safe. A new TAKE or cue during preparation is not.
    function stageDeckKey(state) {
        const deck = state?.graphic?.program;
        if (deck?.kind !== 'deck' || !deck.rundown_id || !deck.cue_id) return '';
        return JSON.stringify([state.meeting?.instance_id, state.meeting?.program_session_id,
            deck.id, deck.rundown_id, deck.cue_id, deck.taken_at]);
    }

    function checkStageClip(clip) {
        if (stageClip !== clip || !stageAudioAuthority(clip.ws)) throw Error('舞台语音指令已失效');
        if (clip.pendingDeck && clip.pendingDeck !== stageDeckKey(st.state)) {
            throw Error('当前环节已变化，提醒未播出');
        }
        const blocked = stageClipBlockReason();
        if (blocked) throw Error(blocked);
        const lease = stageAudioLease;
        if (!lease || lease.id !== clip.lease || !(Number(lease.expires_at) > Date.now())) {
            throw Error('编导控制权已失效');
        }
    }

    function refreshStageClip() {
        const clip = stageClip;
        if (!clip) return;
        try {
            checkStageClip(clip);
            clearTimeout(clip.leaseTimer);
            clip.leaseTimer = setTimeout(refreshStageClip, Math.max(1, stageAudioLease.expires_at - Date.now()));
        } catch (e) {
            stopStageClip(e.message);
        }
    }

    function confirmStageClip(clip, args) {
        checkStageClip(clip);
        if (clip.el.paused || clip.el.muted) throw Error('舞台尚未开始播放');
        clip.pendingDeck = '';
        // 文字提醒带 text：与声音同时上字幕；WAV 上传没有文本就不猜字幕。
        if (args.text) {
            const show = pageFn('showSubtitleCue');
            if (show) try {
                show(String(args.text).slice(0, 1200), '小泰', false);
                stageClipCaption = true;
            } catch (e) { /* 字幕失败不影响声音 */ }
        }
        clearTimeout(clip.deadline);
        return {started: true};
    }

    async function commitStageClip(args, ws) {
        const clip = stageClip;
        if (!clip?.ready || clip.ws !== ws || clip.id !== args.clip_id ||
                clip.lease !== args.lease_id || args.generation !== stageAudioGeneration) {
            throw Error('本条提醒已失效，未播出');
        }
        clip.ready = false; // a delayed duplicate cannot start this clip twice
        try {
            checkStageClip(clip);
            // Keep the decoder silent briefly for a revocation already in
            // transit on this same socket (host speaker edits need no slide change).
            await Promise.race([clip.cancelled, new Promise(resolve => setTimeout(resolve, 80))]);
            checkStageClip(clip);
            // A queued grant may precede a stop by more than the local grace.
            // Ask the same, primary-only route for fresh permission, not bytes.
            const url = new URL('./api/show/stage-audio/' + clip.id + '?recheck=1', location.href);
            const fresh = await Promise.race([clip.cancelled, fetch(url, {
                mode: 'same-origin', credentials: 'same-origin', redirect: 'error',
                cache: 'no-store', signal: clip.controller.signal,
                headers: {...stateHeaders(), 'X-Kunyu-Stage': stageAudioKey}})]);
            if (fresh.status !== 204) throw Error('本条提醒已失效，未播出');
            checkStageClip(clip);
            clip.el.loop = false;
            // 已在 0 点时赋 currentTime=0 不保证派发 seeked；只在确实需要回跳时等它。
            if (clip.el.currentTime > 0) {
                const seeked = new Promise(resolve => clip.el.addEventListener('seeked', resolve, {once: true}));
                clip.el.currentTime = 0;
                await Promise.race([clip.cancelled, seeked]);
                checkStageClip(clip);
            }
            // stage_audio_prepare 已静音循环 play()；按规范仅改 muted 不会在已播放元素上
            // 再派发 playing（seek 未停顿时也不会），不能再死等它到 6s deadline。
            if (clip.el.paused || clip.el.readyState < 3) {
                const playing = new Promise(resolve => clip.el.addEventListener('playing', resolve, {once: true}));
                clip.el.muted = false;
                const started = clip.el.play();
                const outcomes = [clip.cancelled, playing];
                if (started && typeof started.then === 'function') outcomes.push(started);
                await Promise.race(outcomes);
                checkStageClip(clip);
            } else {
                clip.el.muted = false;
            }
            return confirmStageClip(clip, args);
        } catch (e) {
            if (stageClip === clip) stopStageClip();
            throw e;
        }
    }

    async function stageAudioCommand(action, args, ws, revision) {
        if (!stageAudioAuthority(ws)) throw Error('当前页面不是已授权的主舞台');
        if (action === 'stage_audio_commit') return commitStageClip(args, ws);
        const generation = args.generation;
        if (!Number.isSafeInteger(generation) || generation <= 0 ||
            generation < stageAudioGeneration ||
            (generation === stageAudioGeneration && action !== 'stage_audio_stop')) {
            throw Error('舞台语音指令已过期');
        }
        if (action === 'stage_audio_stop') {
            stageAudioGeneration = generation;
            stopStageClip();
            return {stopped: true};
        }
        if (!/^[a-f0-9]{32}$/.test(args.clip_id) || typeof args.lease_id !== 'string' ||
            !args.lease_id || (Number.isInteger(revision) && revision < st.lastAppliedRevision)) {
            throw Error('舞台语音指令无效或已过期');
        }
        // A pre-upgrade server can only send one-shot play. A bound full-screen
        // deck needs the server's speaker recheck, even if the page hasn't changed.
        if (action === 'stage_audio_play' && st.state?.graphic?.program?.layout === 'full' &&
                stageDeckKey(st.state)) {
            throw Error('主舞台与服务版本不一致，提醒未播出');
        }
        stageAudioGeneration = generation;
        stopStageClip('已切换到新的语音提醒');
        const clip = {ws, id: args.clip_id, lease: args.lease_id, meetingRunning: stageAudioMeetingRunning, controller: new AbortController()};
        clip.cancelled = new Promise((_, reject) => { clip.cancel = reject; });
        stageClip = clip;
        const timeout = Math.min(6000, Number.isFinite(args.expires_at) ? args.expires_at - Date.now() : 6000);
        clip.deadline = setTimeout(() => {
            if (stageClip === clip) stopStageClip('舞台未及时开始播放，请重新发送');
        }, Math.max(0, timeout));
        try {
            await Promise.race([clip.cancelled, (async () => {
                if (timeout <= 0) throw Error('舞台语音指令已过期');
                if (action === 'stage_audio_prepare') {
                    clip.pendingDeck = stageDeckKey(st.state);
                    if (!clip.pendingDeck) throw Error('当前环节已变化，提醒未播出');
                }
                checkStageClip(clip);
                refreshStageClip();
                // 只允许本页同源、固定目录的短期文件 ID；不接受命令传来的 URL。
                const url = new URL('./api/show/stage-audio/' + args.clip_id, location.href);
                const response = await fetch(url, {mode: 'same-origin', credentials: 'same-origin',
                    redirect: 'error', cache: 'no-store', signal: clip.controller.signal,
                    headers: {...stateHeaders(), 'X-Kunyu-Stage': stageAudioKey}});
                checkStageClip(clip);
                if (!response.ok) throw Error('舞台语音下载失败（HTTP ' + response.status + '）');
                if (!/^audio\/(?:x-)?wav(?:e)?(?:;|$)/i.test(response.headers.get('content-type') || '')) {
                    throw Error('舞台语音格式不正确');
                }
                const blob = await response.blob();
                checkStageClip(clip);
                if (!blob.size) throw Error('舞台语音为空');
                clip.url = URL.createObjectURL(blob);
                clip.el = new Audio(clip.url);
                const programAudio = document.getElementById('audio');
                if (programAudio) clip.el.volume = programAudio.volume;
                clip.el.onended = () => { if (stageClip === clip) stopStageClip(); };
                clip.el.onerror = () => { if (stageClip === clip) stopStageClip('主舞台音频无法解码或播放'); };
                if (clip.pendingDeck) {
                    // One native play, kept silent through download, decoder
                    // readiness and server revalidation of the live speaker.
                    clip.el.muted = true;
                    clip.el.loop = true;
                }
                await clip.el.play();
                checkStageClip(clip);
            })()]);
            if (clip.pendingDeck) {
                clip.ready = true;
                return {ready: true}; // not an audible-start ACK
            }
            return confirmStageClip(clip, args);
        } catch (e) {
            if (stageClip === clip) stopStageClip();
            if (e.name === 'NotAllowedError') throw Error('浏览器阻止播放：请在主舞台点击一次，再重新发送');
            throw e;
        }
    }

    function applyAudio(audio) {
        const stateMuted = !!(audio && audio.muted);
        const {element, viewer, pageMuted} = observeStageAudio();
        st.serverAudioMuted = stateMuted;
        if (stateMuted) stopStageClip('节目已静音，提醒已停止');
        else if (pageMuted) stopStageClip('大屏本页已静音，提醒已停止');
        // The current index page owns the player and native control indicator.
        // Do not write an intermediate mute here and then write it again in
        // applyViewerAudio: its asynchronous media events can look user-issued.
        if (typeof window.applyViewerAudio === 'function') {
            try { window.applyViewerAudio(stateMuted); }
            catch (e) { if (stateMuted && element) element.muted = true; }
        } else if (element) {
            // Keep old stage shells safe; never clear explicit local/owner mute.
            element.muted = stateMuted || pageMuted || (viewer?.owner === false && !viewer.override);
        }
        const hint = document.getElementById('stageMuteHint');
        if (hint) {
            hint.textContent = stateMuted ? '节目已静音，由编导台恢复。' : '';
        }
        const actual = observeStageAudio();
        return {muted: actual.muted, audio_ready: actual.ready};
    }

    // Explicit console request only. Never promote a read-only screen or make
    // an old successful play promise an acknowledgement for a newer command.
    async function restoreStageOutput(ws, revision, leaseId) {
        const current = () => stageAudioAuthority(ws) && Number.isInteger(revision)
            && revision === st.lastAppliedRevision && revision === st.state?.revision
            && !!leaseId && stageAudioLease?.id === leaseId && Number(stageAudioLease.expires_at) > Date.now()
            && st.state?.audio?.muted === false && !st.serverAudioMuted;
        const check = () => { if (!current()) throw Error('恢复声音指令已过期或主舞台已更换'); };
        check();
        const reason = typeof window.restoreDirectorStageOutput === 'function' ? window.restoreDirectorStageOutput() : 'unavailable';
        const {element: audio, stream, hasTrack} = observeStageAudio();
        const result = (reason, ready = false, actual = observeStageAudio()) => ({
            muted: actual.muted, audio_ready: ready, output_reason: reason, local_muted: actual.localMuted});
        if (reason) return result(reason);
        if (!hasTrack) return result('no_track');
        let timer;
        try {
            await Promise.race([audio.play(), new Promise((_, reject) => {
                timer = setTimeout(() => reject(Error('timeout')), 1000);
            })]);
        } catch (e) {
            check();
            return result(e.name === 'NotAllowedError' ? 'autoplay_blocked' : e.message === 'timeout' ? 'play_pending' : 'play_failed');
        } finally { clearTimeout(timer); }
        check();
        const actual = observeStageAudio();
        const ready = stream === actual.stream && actual.ready;
        return result(ready ? 'playing' : 'not_playing', ready, actual);
    }

    function readBigscreen() {
        const stage = document.getElementById('bigscreen');
        if (!stage || stage.hidden) return false;
        // A normal monitor can use the overlay; the explicit program output
        // is only ready once the native fullscreen has actually been granted.
        return params.get('program_output') !== '1' || document.fullscreenElement === document.documentElement;
    }

    function personalHomeSurface() {
        return !st.viewer && !st.standby && !params.has('show_control') && !params.has('role')
            && window.isPersonalStagePage?.() === true && readConnState() === 'idle' && !readSessionId()
            && !activeVideo()?.srcObject && !document.getElementById('audio')?.srcObject;
    }

    // 普通首页上的旧 SID 只是恢复线索，不能单凭它把一个空场投成大屏。
    // 租约过期以服务端预检为准（快照可能保留上次租约），不按本机时间或后台可见性猜测。
    function idlePersonalHome(state) {
        const {avatar, meeting, stage, preflight} = state || {};
        return personalHomeSurface() && meeting?.running === false
            && meeting.state === null && meeting.phase === null
            && meeting.starts_at === null && meeting.program_session_id === null
            && state.program?.scene === 'avatar_live' && state.graphic?.program === null
            && avatar?.desired === 'disconnected' && avatar.conn === 'idle' && avatar.sessionid === null
            && avatar.speaking === false && avatar.recording === false && avatar.video?.presented === false
            && avatar.stalled === false && stage?.stale === false
            && stage.monitor_active === false && Array.isArray(preflight?.checks)
            && stage.frame?.available === false
            && preflight.checks.find(c => c?.id === 'lease')?.ok === false;
    }

    // 黑场是否属于本机普通首页（非输出面）。只按页面角色与真实大屏判断：
    // 首页打开几秒后才收到的上一场黑场快照可能仍带旧租约、会话、监看和预检
    // 字段；这些残留不代表本机正在投屏，不能拿它们当成本机输出证据。
    // 正式大屏、观众/待命页、program_output 与 show_control 仍必须保留安全黑场。
    function deferHomeBlackout() {
        return !bigscreenOn() && !st.viewer && !st.standby
            && !params.has('show_control') && !params.has('role')
            && window.isPersonalStagePage?.() === true;
    }

    // 普通首页（非大屏、非观众/待命、无 show_control/role）在会议未运行时
    // 不是节目输出面：上一场残留的名牌/问答卡/资料不能盖住首页入口。
    // 会议进行中的主舞台、正式大屏、观众页与 show_control 入口不受影响。
    function homeProgramDeferred(state) {
        if (bigscreenOn() || st.viewer || st.standby) return false;
        if (params.has('show_control') || params.has('role')) return false;
        if (window.isPersonalStagePage?.() !== true) return false;
        const meeting = state && state.meeting && typeof state.meeting === 'object' ? state.meeting : null;
        return !meeting || meeting.running !== true;
    }

    function syncHomeProgramSurface(state) {
        const source = state || st.state;
        if (!source) return;
        const scene = source.program?.scene;
        if (!scene || scene === 'avatar_live' || scene === 'blackout') return;
        const shouldShow = !homeProgramDeferred(source);
        const id = {holding:'guestStandby', emergency_line:'guestStandby',
            qa_card:'showQaCard', lower_third:'showLowerThird'}[scene];
        if (!id || isShown(document.getElementById(id)) === shouldShow) return;
        applyProgram(source.program, source);
        applyGraphic(source.graphic || {}, shouldShow ? scene : 'holding');
        statusNow();
    }

    function syncBlackoutSurface() {
        if (st.state?.program?.scene !== 'blackout') return;
        const shouldShow = !deferHomeBlackout();
        if (isShown(document.getElementById('showBlackout')) === shouldShow) return;
        applyProgram(st.state.program, st.state);
        statusNow();
    }

    function applyBigscreen(display, fromCommand, state) {
        const stateOn = !!(display && display.bigscreen);
        // 编导台从“关”切到“开”是一次明确的现场指令：即使还没连上节目也要
        // 把大屏层拉起来（否则操作员点了「舞台大屏」却什么也没发生）。
        // 页面刷新后的首次对账仍走 allowAuto 的门槛，避免只剩一块空大屏。
        const explicitOn = stateOn && (fromCommand || st.bigscreenState === false);
        // display.bigscreen 是编导台的期望值；舞台页本机点「大屏模式」也是现场
        // 常用入口。编导台没改期望值时（state 里值没变化），必须保留本页的选择，
        // 否则状态对账/重连 syncNow 会把刚打开的大屏连同大屏字幕一起收回去。
        // 只有编导台真的切换了 display.bigscreen（或下发 display_set 命令）才以它为准。
        // 初次快照只建立基线，不是切换指令。显式 display_set 仍优先。
        if (st.bigscreenState !== null && stateOn !== st.bigscreenState) st.bigscreenLocal = null;
        st.bigscreenState = stateOn;
        const on = st.bigscreenLocal === null ? stateOn : st.bigscreenLocal;
        const stage = document.getElementById('bigscreen');
        if (!stage) return {bigscreen: false, applied: false};
        const shown = !stage.hidden;
        const bodyOn = !!(document.body && document.body.classList.contains('bigscreen-on'));
        // 页面还没连上节目（也没有可恢复会话）时，先不自动进大屏；
        // 否则刚打开主页就只剩一块空大屏，形象下拉/开始连接都被盖住。
        const ignoreOldSession = on && !explicitOn && st.bigscreenLocal === null
            && !shown && !bodyOn && window.storedStageSession?.()
            && (idlePersonalHome(st.state) || (st.state?.program?.scene === 'blackout' && deferHomeBlackout()));
        const allowAuto = explicitOn
            || (!ignoreOldSession && (typeof window.kunyuAllowAutoBigscreen === 'function'
            ? !!window.kunyuAllowAutoBigscreen() : true));
        // 这里的 enter/exit 是状态落地，不是用户本页操作，不能记成本页选择。
        st.applyingBigscreen = true;
        try {
            if (on) {
                if (allowAuto && !shown && !bodyOn) {
                    const enter = pageFn('enterBigScreen');
                    if (enter) {
                        try {
                            const p = enter();
                            if (p && typeof p.then === 'function') {
                                const settled = Promise.resolve(p).catch(function () {});
                                st.bigscreenTransition = settled;
                                settled.then(function () {
                                    if (st.bigscreenTransition === settled) st.bigscreenTransition = null;
                                });
                            }
                        } catch (e) { /* 覆盖层仍会显示，全屏失败不影响 */ }
                    } else {
                        stage.hidden = false;
                        try { document.body.classList.add('bigscreen-on'); } catch (e) { /* ignore */ }
                        const sync = pageFn('syncBigscreenVideo');
                        if (sync) { try { sync(); } catch (e) { /* ignore */ } }
                    }
                }
            } else if (shown || bodyOn) {
                const exit = pageFn('exitBigScreen');
                if (exit) {
                    try { exit(); } catch (e) { /* ignore */ }
                } else {
                    stage.hidden = true;
                    try { document.body.classList.remove('bigscreen-on'); } catch (e) { /* ignore */ }
                }
            }
        } finally {
            st.applyingBigscreen = false;
        }
        const actual = readBigscreen();
        return {bigscreen: actual, applied: actual === on && (on || stage.hidden)};
    }

    function cancelAvatarReconnect() {
        if (st.avatarReconnectTimer !== null) {
            clearTimeout(st.avatarReconnectTimer);
            st.avatarReconnectTimer = null;
        }
    }

    function cancelPendingDesired() {
        if (st.pendingDesiredTimer !== null) {
            clearTimeout(st.pendingDesiredTimer);
            st.pendingDesiredTimer = null;
        }
        st.pendingDesired = null;
    }

    function _desireFlags(desire) {
        return {
            wantsConnected: ['connected', 'start', 'started', 'running', 'live', 'on'].indexOf(desire) >= 0,
            wantsStop: ['idle', 'stop', 'stopped', 'disconnected', 'off', 'offline'].indexOf(desire) >= 0,
        };
    }

    // 真正按 desired 执行 start/stop（不含“是否变化”的判定），供首次与窗口补执行共用。
    function actOnDesired(desire) {
        if (st.viewer || st.standby || st.stopped) return null;
        const flags = _desireFlags(desire);
        const conn = readConnState();
        const stamp = Date.now();
        try {
            if (flags.wantsConnected && conn === 'idle') {
                const start = pageFn('start');
                if (start) {
                    st.avatarActionAt = stamp;
                    st.avatarStartAt = stamp;
                    start();
                    return {action: 'start'};
                }
            } else if (flags.wantsStop && conn !== 'idle') {
                const stop = pageFn('stop');
                if (stop) {
                    st.avatarActionAt = stamp;
                    stop();
                    return {action: 'stop'};
                }
            }
        } catch (e) {
            console.warn('[ShowAgent] avatar.desired apply failed:', e);
        }
        return null;
    }

    function applyDesired(avatar) {
        const desire = (avatar && typeof avatar.desired === 'string')
            ? avatar.desired.trim().toLowerCase()
            : null;
        if (!desire) return null;
        const flags = _desireFlags(desire);
        const stamp = Date.now();
        const first = st.lastDesired === null || st.lastDesired === undefined;
        const changed = first || desire !== st.lastDesired;
        st.lastDesired = desire;
        // 默认 disconnected 只表示“不要自动拉起媒体”，不能把舞台页本机手动
        // 点的「开始连接」在下一帧 state 里强制停掉；只有 desired 发生变化才执行。
        if (!changed) return null;
        if (flags.wantsStop && !first) cancelAvatarReconnect();
        if (!flags.wantsConnected && first) return null;
        if (stamp - st.avatarActionAt < 4000) {
            // 刚点过连接/断开（4s 抑制窗口）。不能直接丢弃：同一 revision 的
            // desired 不会再次下发，丢了就表现为“连接命令没反应”。窗口结束后
            // 按记录的最近 desired 补执行一次。
            st.pendingDesired = desire;
            if (st.pendingDesiredTimer === null) {
                const wait = 4000 - (stamp - st.avatarActionAt) + 20;
                st.pendingDesiredTimer = setTimeout(function () {
                    st.pendingDesiredTimer = null;
                    const pending = st.pendingDesired;
                    st.pendingDesired = null;
                    if (pending) { try { actOnDesired(pending); } catch (e) { /* ignore */ } }
                }, wait);
            }
            return null;
        }
        return actOnDesired(desire);
    }

    function resetAudioBuffers() {
        const tap = st.audioTap;
        if (!tap) return;
        tap.pending = [];
        tap.resamplePos = 0;
        tap.lastSample = null;
    }

    function setMonitorActive(active) {
        const on = !!active;
        st.monitorActive = on;
        if (on) {
            ensureAudioTap();
            resumeAudioTap();
        } else {
            resetAudioBuffers();
        }
    }

    function extractState(data) {
        if (!data || typeof data !== 'object') return null;
        if (data.state && typeof data.state === 'object') return data.state;
        if (data.revision !== undefined && (data.program || data.avatar || data.captions)) {
            return data;
        }
        return null;
    }

    function clearSyncFallback() {
        if (st.syncFallbackTimer) {
            clearTimeout(st.syncFallbackTimer);
            st.syncFallbackTimer = null;
        }
    }

    // stage.monitor_seq is independent of the program revision.  The first
    // monitor connecting and the last one leaving do not change revision, so
    // the normal snapshot dedupe must not swallow this transition.
    function applyMonitorState(state, stale, revisionEqual) {
        const stage = state.stage && typeof state.stage === 'object' ? state.stage : null;
        if (!stage) return false;
        const seq = Number(stage.monitor_seq);
        const seqKnown = Number.isFinite(seq);
        if (seqKnown) {
            if (Number.isFinite(st.lastMonitorSeq) && seq <= st.lastMonitorSeq) return false;
            st.lastMonitorSeq = seq;
            const on = !!stage.monitor_active;
            if (on !== st.monitorActive) {
                setMonitorActive(on);
                statusNow();
                return true;
            }
            return false;
        }
        // Backward compatibility with a server that predates monitor_seq:
        // trust forced/full syncs and equal-revision pushes (monitor changes
        // do not bump revision), but never a stale lower-revision snapshot.
        if (!stale || revisionEqual) {
            const on = !!stage.monitor_active;
            if (on !== st.monitorActive) {
                setMonitorActive(on);
                statusNow();
                return true;
            }
        }
        return false;
    }

    // A primary may briefly present a candidate to prove actual pixels. Only ShowState
    // commits it. Never let a lost ACK/socket leave an uncommitted choice on the projector.
    let pendingPresenter = null, lastPresenterAttempt = 0;
    function presenterContext(s) {
        return JSON.stringify([s.display, s.program, s.preview, s.graphic, s.audio?.muted, s.avatar?.desired,
            s.meeting?.instance_id, s.meeting?.program_session_id, s.meeting?.ended_at,
            s.meeting?.running, s.meeting?.state, s.meeting?.started_at, s.meeting?.event_id]);
    }
    function finishPresenter(restore, only) {
        if (!pendingPresenter || (only && pendingPresenter !== only)) return;
        pendingPresenter.cancelPaint?.();
        clearTimeout(pendingPresenter.timer); pendingPresenter = null;
        if (restore) window.KunyuStagePresenter?.apply(st.state || {});
    }

    function applyState(next, opts) {
        const options = opts || {};
        const readOnly = !!options.readOnly || !!st.viewer;   // 观众屏：只落显示层，不执行舞台动作。
        const state = next && typeof next === 'object' ? next : null;
        if (!state) return false;
        // 能拿到 ShowState 就说明 v1 控制面在跑：舞台资料层改为只认
        // 编导台 TAKE 的 graphic.program，host_log/DataChannel 不再自动上屏。
        try { window.__kunyuShowControl = true; } catch (e) { /* ignore */ }
        ensureOverlays();

        const revision = Number(state.revision);
        const revisionKnown = Number.isFinite(revision);
        const revisionEqual = revisionKnown && Number.isFinite(st.lastAppliedRevision)
            && revision === st.lastAppliedRevision;
        // Force reconciles the same revision. It must not roll back a newer
        // PANIC pushed on this connection. A new socket resets the baseline.
        const stale = revisionKnown && Number.isFinite(st.lastAppliedRevision)
            && (revision < st.lastAppliedRevision || (revisionEqual && !options.force));

        // Apply the monitor transition before the revision gate: it is
        // ordered by monitor_seq, not by command revision.
        // 观众屏不听舞台监看音频（避免多屏重复出声）。
        if (!readOnly) applyMonitorState(state, stale, revisionEqual);
        // Lease acquisition/renewal and meeting end need not bump the programme
        // revision. Only the current websocket can grant this playback authority;
        // never replace it with a slow HTTP/poll snapshot.
        if (options.stageAuthority && !readOnly && (!stale || revisionEqual)) {
            stageAudioLease = state.lease || null;
            stageAudioMeetingRunning = state.meeting?.running === true;
            if (stageClip?.meetingRunning && state.meeting?.running === false) stopStageClip('会议已结束');
            if (stageClip && stageAudioMeetingRunning) stageClip.meetingRunning = true;
            refreshStageClip();
        }
        // 租约/会议/监看可能在同一节目版本内变化，只重算黑场可见性，不能重放
        // 节目动作。WS 已获准后迟到的同版本 HTTP 对账不能撤销现场的安全遮罩。
        if (stale && revisionEqual && state.program?.scene === 'blackout'
                && st.state?.program?.scene === 'blackout'
                && (options.stageAuthority || !st.accepted)) syncBlackoutSurface();
        // 会议结束/取消可能不推进节目版本：普通首页要同步收起残留覆盖层。
        if (stale && revisionEqual && state.meeting && state.meeting.running !== true
                && state.program?.scene && state.program.scene !== 'avatar_live'
                && state.program.scene !== 'blackout'
                && (options.stageAuthority || !st.accepted)) syncHomeProgramSurface(state);
        if (stale) {
            // Same-revision WS states still carry authoritative projection fields
            // (meeting phase, lease, speaking). Offer them to read-only page
            // projections without replaying programme commands; HTTP snapshots
            // never become a reason to skip the 1.5s safety poll.
            if (revisionEqual && options.stageAuthority) {
                try { window.dispatchEvent(new CustomEvent('kunyu-show-state', {detail: state})); } catch (e) { /* ignore */ }
            }
            if (revisionEqual && options.stageAuthority && pendingPresenter &&
                    (state.lease?.id !== pendingPresenter.lease || state.lease?.control_run !== pendingPresenter.run))
                finishPresenter(true);
            return false;
        }
        // A media reconnect schedules a read-only full sync. Its unchanged
        // snapshot must not erase an in-flight two-frame presenter audition.
        // Continue applying audio, safety and all other state as usual.
        const probe = pendingPresenter;
        const audition = probe && options.syncSource === probe.ws && probe.ws === st.ws &&
            revisionEqual && revision === probe.revision && !st.standby && !st.viewer && !document.hidden &&
            stageAudioLease?.id === probe.lease && stageAudioLease?.control_run === probe.run &&
            state.lease?.id === probe.lease && state.lease?.control_run === probe.run &&
            probe.sid && probe.sid === readSessionId() && (!state.avatar?.sessionid || probe.sid === state.avatar.sessionid) &&
            presenterContext(state) === probe.context;
        if (!audition) finishPresenter(false);
        st.state = state;
        try { window.dispatchEvent(new CustomEvent('kunyu-show-state', {detail: state})); } catch (e) { /* ignore */ }
        if (stageClip?.pendingDeck) refreshStageClip();

        // 会议实例/状态：display 媒体用 meeting.instance_id 加入当前节目；
        // 会议 closed（或 running 由 true 变 false）时由页面停掉 display 订阅。
        const meeting = state.meeting && typeof state.meeting === 'object' ? state.meeting : null;
        if (meeting) {
            const prevInstance = st.meetingInstance;
            const prevRunning = st.meetingRunning;
            const instance = typeof meeting.instance_id === 'string' ? meeting.instance_id.trim() : '';
            if (instance) st.meetingInstance = instance;
            st.meetingState = String(meeting.state || '').toLowerCase();
            st.meetingRunning = meeting.running === true;
            if (!readOnly) stageAudioMeetingRunning = st.meetingRunning;
            const closed = ['closed', 'ended', 'failed'].includes(st.meetingState)
                || (prevRunning && meeting.running === false);
            try {
                window.dispatchEvent(new CustomEvent('kunyu-show-meeting-state', {detail: {
                    instance_id: st.meetingInstance,
                    state: st.meetingState,
                    running: st.meetingRunning,
                    closed: closed,
                    instance_changed: !!instance && !!prevInstance && instance !== prevInstance,
                }}));
            } catch (e) { /* 宿主无 CustomEvent 时忽略 */ }
        }

        let scene = st.programScene || 'avatar_live';
        let programError = null;
        try {
            scene = applyProgram(state.program || {}, state);
        } catch (e) {
            // A broken program render must never skip safety audio or advance the
            // applied revision; a later same-revision snapshot is allowed to retry.
            programError = e;
            console.warn('[ShowAgent] program apply failed:', e);
        }
        // 本机保留首页不等于真实节目已切回直播。黑场与普通首页残留资料/PPT 不得显露。
        const graphicScene = (state.program?.scene === 'blackout' || homeProgramDeferred(state))
            ? 'blackout' : scene;
        try { applyGraphic(state.graphic || {}, graphicScene); }
        catch (e) { console.warn('[ShowAgent] graphic apply failed:', e); }
        if (!audition) {
            try { window.KunyuStagePresenter?.apply(state); }
            catch (e) { console.warn('[ShowAgent] presenter apply failed:', e); }
        }
        try { applyCaptions(state.captions || {}); }
        catch (e) { console.warn('[ShowAgent] captions apply failed:', e); }
        try {
            applyAudio(state.audio || {});
        } catch (e) {
            console.warn('[ShowAgent] audio apply failed:', e);
            try {
                if (state.audio?.muted) {
                    const audio = document.getElementById('audio');
                    if (audio) audio.muted = true;
                }
            } catch (fallbackError) { /* ignore */ }
        }
        refreshStageClip();
        if (!programError && revisionKnown) st.lastAppliedRevision = revision;
        st.hasApplied = !programError;
        if (!programError) clearSyncFallback();
        // 首次 HTTP 快照可能早于握手结论。黑场下不能凭别台的意愿把闲置首页
        // 自动拉进大屏/连接媒体；本机获准后 hello 会重新完整应用同版本状态。
        const pendingHome = state.program?.scene === 'blackout' && !st.everConnected && personalHomeSurface();
        if (!readOnly && !pendingHome) {
            // 大屏/形象连接是舞台页的输出动作，普通观众屏不跟随，只显示节目内容。
            applyBigscreen(state.display || {}, false, state);
            applyDesired(state.avatar || {});
        }

        statusNow();
        return !programError;
    }

    // ─── 音频监看（节目音频 → 16k mono PCM）──────────────────
    function attachAudioTap(ctx, audio) {
        try {
            const source = ctx.createMediaElementSource(audio);
            // 先直连输出，保证 createMediaElementSource 后舞台声音不断。
            source.connect(ctx.destination);

            const processor = typeof ctx.createScriptProcessor === 'function'
                ? ctx.createScriptProcessor(1024, 2, 2)
                : (typeof ctx.createJavaScriptNode === 'function'
                    ? ctx.createJavaScriptNode(1024, 2, 2)
                    : null);
            if (!processor) throw new Error('浏览器不支持 ScriptProcessor');

            const sink = ctx.createGain();
            sink.gain.value = 0;
            source.connect(processor);
            processor.connect(sink);
            sink.connect(ctx.destination);

            const tap = {
                ctx: ctx,
                source: source,
                processor: processor,
                sink: sink,
                pending: [],
                resamplePos: 0,
                lastSample: null,
            };
            processor.onaudioprocess = function (event) {
                try {
                    onAudioProcess(event);
                } catch (e) {
                    st.audioError = ('音频监看处理失败：' + shortError(e)).slice(0, 240);
                }
            };
            st.audioTap = tap;
            st.audioPending = null;
            st.audioError = null;
            if (ctx.state === 'suspended') {
                try { ctx.resume().catch(function () {}); } catch (e) { /* ignore */ }
            }
            console.info('[ShowAgent] program audio tap ready, sampleRate=', ctx.sampleRate);
        } catch (e) {
            st.audioPending = null;
            st.audioError = ('音频监看不可用：' + shortError(e)).slice(0, 240);
            console.warn('[ShowAgent] audio tap failed:', e);
        }
    }

    function ensureAudioTap() {
        if (st.audioTap) return;
        if (st.audioPending) {
            resumeAudioTap();
            return;
        }
        if (st.audioTapAttempted) return;
        st.audioTapAttempted = true;
        try {
            const audio = document.getElementById('audio');
            if (!audio) throw new Error('页面缺少 #audio');
            const Ctor = window.AudioContext || window.webkitAudioContext;
            if (!Ctor) throw new Error('浏览器不支持 WebAudio AudioContext');
            const ctx = new Ctor();
            if (ctx.state === 'suspended') {
                // 媒体元素一旦接入 suspended 的音频图会静音；等 resume 成功再接管。
                st.audioPending = {ctx: ctx, audio: audio};
                try {
                    ctx.resume().then(function () {
                        const pending = st.audioPending;
                        if (pending && pending.ctx === ctx && ctx.state === 'running') {
                            attachAudioTap(ctx, audio);
                        }
                    }).catch(function () {
                        st.audioError = '音频上下文等待用户手势（suspended）';
                    });
                } catch (e) {
                    st.audioError = ('音频上下文恢复失败：' + shortError(e)).slice(0, 240);
                }
                return;
            }
            attachAudioTap(ctx, audio);
        } catch (e) {
            st.audioError = ('音频监看不可用：' + shortError(e)).slice(0, 240);
            console.warn('[ShowAgent] audio tap failed:', e);
        }
    }

    function resumeAudioTap() {
        const pending = st.audioPending;
        if (pending) {
            try {
                if (pending.ctx.state === 'running') {
                    attachAudioTap(pending.ctx, pending.audio);
                } else if (pending.ctx.state === 'suspended') {
                    pending.ctx.resume().then(function () {
                        const item = st.audioPending;
                        if (item === pending && pending.ctx.state === 'running') {
                            attachAudioTap(pending.ctx, pending.audio);
                        }
                    }).catch(function () {
                        st.audioError = '音频上下文等待用户手势（suspended）';
                    });
                }
            } catch (e) {
                st.audioError = ('音频上下文恢复失败：' + shortError(e)).slice(0, 240);
            }
            return;
        }
        const tap = st.audioTap;
        if (!tap) return;
        try {
            if (tap.ctx.state === 'suspended') {
                tap.ctx.resume().catch(function () {});
            }
        } catch (e) { /* ignore */ }
    }

    function pcmToBase64(samples) {
        const buffer = new ArrayBuffer(samples.length * 2);
        const view = new DataView(buffer);
        for (let i = 0; i < samples.length; i += 1) {
            view.setInt16(i * 2, samples[i], true);
        }
        const bytes = new Uint8Array(buffer);
        let binary = '';
        const step = 0x8000;
        for (let i = 0; i < bytes.length; i += step) {
            binary += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(i + step, bytes.length)));
        }
        return btoa(binary);
    }

    function sendPcmChunk(chunk) {
        if (!chunk || !chunk.length) return false;
        if (!st.monitorActive) return false;
        const ws = st.ws;
        if (!ws || ws.readyState !== WebSocket.OPEN || ws.bufferedAmount > 524288) return false;
        try {
            const pcm = pcmToBase64(chunk);
            const payload = {
                type: 'audio',
                data: {
                    pcm: pcm,
                    seq: st.audioSeq + 1,
                    ts: Date.now(),
                },
            };
            if (!send(payload)) return false;
            st.audioSeq += 1;
            return true;
        } catch (e) {
            st.audioError = ('音频编码失败：' + shortError(e)).slice(0, 240);
            return false;
        }
    }

    function onAudioProcess(event) {
        if (!st.monitorActive) return;
        const tap = st.audioTap;
        if (!tap) return;
        const ws = st.ws;
        if (!ws || ws.readyState !== WebSocket.OPEN || ws.bufferedAmount > 524288) return;

        const input = event && event.inputBuffer;
        if (!input || !input.length) return;
        const length = input.length;
        const channels = Math.max(1, Number(input.numberOfChannels) || 1);

        const mono = new Float32Array(length);
        try {
            for (let ch = 0; ch < channels; ch += 1) {
                const data = input.getChannelData(ch);
                for (let i = 0; i < length; i += 1) mono[i] += data[i];
            }
            if (channels > 1) {
                for (let i = 0; i < length; i += 1) mono[i] /= channels;
            }
        } catch (e) {
            st.audioError = ('读取音频失败：' + shortError(e)).slice(0, 240);
            return;
        }

        const inRate = Number(input.sampleRate) || Number(tap.ctx.sampleRate) || 48000;
        const ratio = inRate / 16000;
        if (!Number.isFinite(ratio) || ratio <= 0) return;

        const maxOut = Math.ceil(length / ratio) + 2;
        const out = new Float32Array(maxOut);
        let count = 0;
        let pos = tap.resamplePos || 0;
        const previous = tap.lastSample;

        while (pos < length && count < maxOut) {
            const idx = Math.floor(pos);
            const frac = pos - idx;
            let s0;
            let s1;
            if (idx === 0 && frac > 0 && previous !== null && previous !== undefined) {
                s0 = previous;
                s1 = mono[0];
            } else {
                s0 = mono[idx];
                s1 = (idx + 1 < length) ? mono[idx + 1] : s0;
            }
            out[count] = s0 + (s1 - s0) * frac;
            count += 1;
            pos += ratio;
        }
        tap.resamplePos = pos - length;
        tap.lastSample = mono[length - 1];

        let pending = tap.pending;
        if (!pending) {
            pending = [];
            tap.pending = pending;
        }
        for (let i = 0; i < count; i += 1) {
            let v = out[i];
            if (v > 1) v = 1;
            if (v < -1) v = -1;
            pending.push(v < 0 ? Math.round(v * 32768) : Math.round(v * 32767));
        }

        // 20ms @ 16k = 320 个采样点；多块积压时只保留最近约 0.6s。
        while (pending.length >= 320) {
            const chunk = pending.splice(0, 320);
            sendPcmChunk(chunk);
        }
        if (pending.length > 9600) pending.splice(0, pending.length - 9600);
    }

    // ─── 字幕同步 / host_only 本地显示 ────────────────────────
    function isUserSpeaker(data, speaker) {
        if (window.KunyuCaption?.isAudience) return KunyuCaption.isAudience(data) || speaker === '你';
        return !!(data && (data.from === 'user' || data.source === 'user' || data.speaker === 'user'))
            || String(speaker || '').indexOf('你') === 0;
    }

    // ─── #328 双语字幕 ────────────────────────────────────────
    // 只翻译定稿句：首条 caption 仍按原节奏立即上报（不阻塞播放/监看），
    // 译文返回后再补一条同 speaker+text 的 caption；服务端 add_caption 在
    // 5s 内按同文合并，把 translation/lang/terms/translation_unavailable
    // 留在 /api/show/state 的 captions.recent。降级/失败同样回写空译文标记。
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
        const meeting = st.state && st.state.meeting && typeof st.state.meeting === 'object'
            ? st.state.meeting : null;
        const instance = String((meeting && meeting.instance_id) || st.meetingInstance || '').trim();
        const program = String((meeting && meeting.program_session_id) || '').trim();
        const out = {};
        if (instance) out.meeting_instance = instance;
        if (program) out.program_session_id = program;
        return out;
    }

    function patchCaptionTranslation(base) {
        const text = String((base && base.text) || '').trim();
        if (!text) return;
        const lang = captionTargetLang();
        const seq = ++captionTrSeq;
        const post = function (fields) {
            // 新定稿已出：旧句译文不再回写，避免在 recent 里追加一条错位旧字幕。
            if (seq !== captionTrSeq) return;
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
        // 没有 fetch（离线/测试夹具）就没有翻译结果，不要额外造一条 caption。
        if (typeof fetch !== 'function') return;
        // 超过接口 1200 字上限的句子不请求，但仍把降级事实写回状态。
        if (text.length > 1200) {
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

    function clearUserCaptionVisibility() {
        const body = document.body;
        if (!body) return;
        body.classList.remove('show-caption-user');
        body.classList.remove('preview-caption-user');
    }

    function updateUserCaptionVisibility(fromUser, previewOnly) {
        try {
            if (!document.body) return;
            if (st.captionMode === 'host_only' && st.captionVisible && fromUser) {
                // A guest final may overlap real host playout. Keep the ordinary
                // monitor's guest-turn mask, but never cover the host on program.
                clearUserCaptionVisibility();
                document.body.classList.add(previewOnly ? 'preview-caption-user' : 'show-caption-user');
                clearTimeout(st.captionHideTimer);
                st.captionHideTimer = setTimeout(clearUserCaptionVisibility, 4500);
            } else if (!fromUser) {
                clearUserCaptionVisibility();
            }
        } catch (e) { /* ignore */ }
    }

    function emitCaption(text, speaker, fromUser, distinctPlayback) {
        if (st.viewer) return;
        const content = String(text || '').trim();
        if (!content) return;
        // A real host/guest caption replaced the reminder caption; stopping the
        // reminder must not clear this newer sentence.
        stageClipCaption = false;
        const stamp = Date.now();
        if (!distinctPlayback && content === st.lastCaptionText && stamp - st.lastCaptionAt < 600) return;
        st.lastCaptionText = content;
        st.lastCaptionAt = stamp;
        updateUserCaptionVisibility(!!fromUser, fromUser && window.kunyuCaptionPlayoutEvents && st.speaking);
        const payload = Object.assign({
            speaker: String(window.KunyuCaption?.speakerName?.(speaker) || speaker || '小泰').slice(0, 40),
            text: content.slice(0, 2000),
            t: stamp,
            final: true,
        }, captionMeetingScope());
        send({type: 'caption', data: payload});
        patchCaptionTranslation(payload);
    }

    function setSpeaking(value) {
        const next = !!value;
        if (st.speaking === next) return;
        st.speaking = next;
        statusChangeSoon();
    }

    function trackSubtitle(data, speaker, fullText) {
        if (!data || st.viewer) return;
        const fromUser = isUserSpeaker(data, speaker);
        if (data.cancelled === true) {
            stageClipCaption = false;
            setSpeaking(false);
            return; // 没有已确认的终点，不把旧句上报为定稿
        }
        if (data.status === 'start') {
            stageClipCaption = false;
            setSpeaking(true);
            updateUserCaptionVisibility(fromUser);
            return;
        }
        if (data.status === 'partial' || data.partial) {
            return;
        }
        stageClipCaption = false;
        if (!fromUser || !window.kunyuCaptionPlayoutEvents) setSpeaking(false);
        const text = String(fullText || data.text || '').trim();
        if (!text) return;
        emitCaption(text, speaker, fromUser, window.kunyuCaptionPlayoutEvents && data._remote_speech_id != null);
    }

    // 舞台候选广告字幕起止：只从现役舞台页发往服务端，供只读预览同步。
    function installCaptionLiveRelay() {
        if (st.captionLiveBound) return;
        st.captionLiveBound = true;
        window.addEventListener('kunyu-stage-caption-live', function (event) {
            try {
                if (st.viewer || st.standby) return;
                const ws = st.ws;
                if (!ws || ws.readyState !== WebSocket.OPEN) return;
                const detail = (event && event.detail) || {};
                const payload = Object.assign({
                    active: detail.active === true,
                    text: String(detail.text || '').slice(0, 2000),
                    speaker: String(detail.speaker || '').slice(0, 40),
                    from_user: detail.from_user === true,
                    seq: Number(detail.seq) || 0,
                }, captionMeetingScope());
                send({type: 'caption_live', data: payload});
            } catch (_) { /* ignore */ }
        });
    }

    function installCaptionHook() {
        if (window.kunyuCaptionPlayoutEvents) return;
        try {
            const sc = window.StageControl;
            if (!sc || typeof sc.onSubtitle !== 'function') return;
            if (sc.onSubtitle.__showAgentWrapped === true) return;
            const original = sc.onSubtitle;
            const wrapped = function (data, speaker, fullText) {
                try { trackSubtitle(data, speaker, fullText); } catch (e) { /* ignore */ }
                return original.apply(sc, arguments);
            };
            wrapped.__showAgentWrapped = true;
            sc.onSubtitle = wrapped;
        } catch (e) {
            console.warn('[ShowAgent] caption hook install failed:', e);
        }
    }

    function installCaptionObserverFallback() {
        if (st.viewer) return;
        if (window.kunyuCaptionPlayoutEvents || window.StageControl || st.captionObserver) return;
        const line = document.getElementById('vcLine');
        if (!line || typeof MutationObserver !== 'function') return;
        try {
            const observer = new MutationObserver(function () {
                if (st.viewer) return;
                clearTimeout(st.captionObserverTimer);
                st.captionObserverTimer = setTimeout(function () {
                    try {
                        const node = document.getElementById('vcLine');
                        if (!node) return;
                        let text = String(node.textContent || '').trim();
                        if (!text) return;
                        const sp = node.querySelector('.vc-speaker');
                        const speaker = sp ? String(sp.textContent || '').trim() : '小泰';
                        if (sp && speaker) text = text.replace(speaker, '').trim();
                        if (!text) return;
                        emitCaption(text, speaker, speaker.indexOf('你') === 0);
                    } catch (e) { /* ignore */ }
                }, 1800);
            });
            observer.observe(line, {childList: true, subtree: true, characterData: true});
            st.captionObserver = observer;
            console.info('[ShowAgent] caption observer fallback installed');
        } catch (e) {
            console.warn('[ShowAgent] caption observer install failed:', e);
        }
    }

    // ─── 预览帧 ───────────────────────────────────────────────
    function captureFrame() {
        if (st.viewer) return;   // 观众屏不回报监视帧
        const ws = st.ws;
        if (!ws || ws.readyState !== WebSocket.OPEN) return;
        if (ws.bufferedAmount > 1500000) return;
        // 导播台在前台时舞台标签可能在后台，仍要发送监看帧。
        const video = activeVideo();
        if (!video || video.readyState < 2) return;
        if (!video.videoWidth || !video.videoHeight) return;
        // 1×1/2×2 是占位视频，不是真实舞台帧；推上去只会让播出窗闪黑。
        if (video.videoWidth < 16 || video.videoHeight < 16) return;
        if (!video.srcObject && !video.src) return;

        const now = Date.now();
        const isA924 = st.state?.display?.presenter === 'a924-glide-b';
        const presenterPhase = isA924 ? (window.KunyuStagePresenter?.phase?.() || '') : '';
        // 本机实时播报用 st.speaking；会议状态用 stageAudioMeetingRunning（同 revision 也会更新），
        // 不依赖同 revision 不会回发的旧节目快照，避免播报/开会时误降到 1fps。
        const speaking = st.speaking === true;
        const meetingRunning = stageAudioMeetingRunning === true;
        const idle = isA924
            ? (presenterPhase === 'listen' && !speaking && !meetingRunning)
            : (!speaking && !meetingRunning);
        // 待机态按 1fps 推帧（远低于服务端 6s 新鲜度阈值），播报/会议态保持 5fps（200ms）。
        if (idle && st.lastFrameAt && now - st.lastFrameAt < 1000) return;

        const targetHeight = Math.min(480, Number(video.videoHeight));
        if (!targetHeight) return;
        const width = Math.max(2, Math.round(Number(video.videoWidth) * targetHeight / Number(video.videoHeight)));
        const height = Math.max(2, Math.round(targetHeight));

        try {
            if (!st.canvas) {
                st.canvas = document.createElement('canvas');
                st.canvasCtx = null;
            }
            if (st.canvas.width !== width) st.canvas.width = width;
            if (st.canvas.height !== height) st.canvas.height = height;
            const ctx = st.canvasCtx || (st.canvasCtx = st.canvas.getContext('2d'));
            if (!ctx) return;
            if (isA924) {
                if (!window.KunyuStagePresenter?.copyFrame(ctx, width, height)) return;
            } else ctx.drawImage(video, 0, 0, width, height);
            const dataUrl = st.canvas.toDataURL('image/jpeg', 0.5);
            const jpeg = String(dataUrl || '').split(',')[1] || '';
            if (!jpeg) return;
            if (!send({
                type: 'frame',
                data: {
                    jpeg: jpeg,
                    w: width,
                    h: height,
                    ts: now,
                    seq: st.frameSeq + 1,
                },
            }, 1500000)) {
                return;
            }
            st.frameSeq += 1;
            st.lastFrameAt = now;
        } catch (e) {
            // 跨域/解码异常时停止推图重试，不影响媒体。
            st.canvas = null;
            st.canvasCtx = null;
        }
    }

    // ─── 命令执行（舞台本地动作）─────────────────────────────
    function setRecordingRemote(on) {
        const fn = pageFn('setRecording');
        if (fn) return fn(on);
        const sid = readSessionId();
        if (!sid) throw new Error('数字人还没连上');
        return fetch('/record', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({type: on ? 'start_record' : 'end_record', sessionid: String(sid)}),
        }).then(function (response) {
            return response.json().catch(function () { return null; }).then(function (data) {
                if (!response.ok || data?.code !== 0) {
                    throw new Error(data?.msg || data?.message || (response.ok
                        ? '录像接口未返回有效结果' : '录像操作失败（HTTP ' + response.status + '）'));
                }
                return data;
            });
        });
    }

    function clearCaptionsLocal() {
        const fn = pageFn('clearSubtitles');
        if (fn) {
            try { fn(); } catch (e) { /* ignore */ }
            return {cleared: true};
        }
        const line = document.getElementById('vcLine');
        const partial = document.getElementById('vcPartial');
        const wrap = document.getElementById('videoCaption');
        const big = document.getElementById('bigscreenCaption');
        if (line) line.textContent = '';
        if (partial) partial.textContent = '';
        if (wrap) wrap.classList.remove('show');
        if (big) big.classList.remove('show');
        return {cleared: true};
    }

    function handleCommand(msg, sourceWs) {
        return Promise.resolve().then(function () {
            const id = msg && msg.id !== undefined && msg.id !== null ? String(msg.id) : '';
            const action = String((msg && msg.action) || '');
            const args = (msg && msg.args && typeof msg.args === 'object') ? msg.args : {};
            const started = nowMs();
            let result = null;
            let error = '';

            return Promise.resolve().then(async function () {
                // A delayed stop from a finished meeting must not cut its successor
                // (nor may a delayed start reopen a deliberately stopped show).
                if (['avatar_stop', 'avatar_start', 'avatar_reconnect'].includes(action) &&
                        Number.isInteger(msg.revision) && Number.isFinite(st.lastAppliedRevision) &&
                        msg.revision < st.lastAppliedRevision) {
                    const desired = st.state?.avatar?.desired;
                    if ((action === 'avatar_stop' && desired === 'connected') ||
                            (action !== 'avatar_stop' && desired === 'disconnected')) {
                        throw new Error('数字人指令已被更新的会议状态取代');
                    }
                }
                switch (action) {
                    case 'stage_audio_prepare':
                    case 'stage_audio_commit':
                    case 'stage_audio_play':
                    case 'stage_audio_stop':
                        result = await stageAudioCommand(action, args, sourceWs, msg.revision);
                        break;
                    case 'avatar_start': {
                        cancelAvatarReconnect();
                        cancelPendingDesired();
                        const conn = readConnState();
                        st.avatarActionAt = Date.now();
                        if (conn === 'connected') {
                            result = {state: 'connected'};
                        } else if (conn === 'connecting') {
                            // 已经连了很久还不成：多半是上一次 start() 卡死
                            // （服务端建会话慢/上次 offer 半途失败未复位）。此时
                            // 不能只回 connecting 让页面无限等，强制重连一次。
                            const stale = st.avatarStartAt && (Date.now() - st.avatarStartAt > AVATAR_CONNECTING_GUARD_MS);
                            const stop = pageFn('stop');
                            const start = pageFn('start');
                            if (stale && stop && start) {
                                stop();
                                st.avatarStartAt = Date.now();
                                const timer = setTimeout(function () {
                                    if (st.avatarReconnectTimer !== timer) return;
                                    st.avatarReconnectTimer = null;
                                    try { start(); } catch (e) { console.warn('[ShowAgent] forced reconnect start failed:', e); }
                                }, 700);
                                st.avatarReconnectTimer = timer;
                                result = {state: 'reconnecting'};
                            } else {
                                result = {state: 'connecting'};
                            }
                        } else {
                            const start = pageFn('start');
                            if (!start) throw new Error('当前页面没有媒体连接');
                            st.avatarStartAt = Date.now();
                            start();
                            result = {state: 'starting'};
                        }
                        break;
                    }
                    case 'avatar_stop': {
                        cancelAvatarReconnect();
                        cancelPendingDesired();
                        const stop = pageFn('stop');
                        if (!stop) throw new Error('当前页面没有媒体连接');
                        st.avatarActionAt = Date.now();
                        stop();
                        result = {state: 'stopped'};
                        break;
                    }
                    case 'avatar_reconnect': {
                        const stop = pageFn('stop');
                        const start = pageFn('start');
                        if (!stop || !start) throw new Error('当前页面没有媒体连接');
                        st.avatarActionAt = Date.now();
                        cancelAvatarReconnect();
                        cancelPendingDesired();
                        stop();
                        const timer = setTimeout(function () {
                            if (st.avatarReconnectTimer !== timer) return;
                            st.avatarReconnectTimer = null;
                            try { start(); } catch (e) { console.warn('[ShowAgent] reconnect start failed:', e); }
                        }, 700);
                        st.avatarReconnectTimer = timer;
                        result = {state: 'reconnecting'};
                        break;
                    }
                    case 'record_start':
                        result = {recording: true, data: await setRecordingRemote(true)};
                        break;
                    case 'record_stop':
                        result = {recording: false, data: await setRecordingRemote(false)};
                        break;
                    case 'captions_clear':
                        result = clearCaptionsLocal();
                        break;
                    case 'presenter_set': {
                        const covered = args.prepare_covered === true;
                        const fromCover = () => st.state?.program?.scene === 'holding' && st.state.program.data?.cover_id &&
                            !st.state.audio?.muted && !st.state.meeting?.running && !st.state.graphic?.program && !st.state.graphic?.preview &&
                            st.state.preview?.scene === 'avatar_live' && !Object.keys(st.state.preview.data || {}).length &&
                            args.control_run === stageAudioLease?.control_run && !!args.sessionid && args.sessionid === readSessionId() &&
                            readConnState() === 'connected' && window.stageHasProgrammePixels?.(activeVideo());
                        const current = () => sourceWs === st.ws && !st.viewer && !st.standby && !st.stopped &&
                            !document.hidden && Number.isSafeInteger(msg.revision) && msg.revision === st.lastAppliedRevision &&
                            stageAudioLease?.id === args.lease_id && ['native','a924-glide-b'].includes(args.presenter) &&
                            (covered ? fromCover() : ['avatar_live','lower_third'].includes(st.state?.program?.scene)) &&
                            st.state?.graphic?.program?.layout !== 'full' && st.state?.graphic?.program?.kind !== 'deck' &&
                            st.state?.program?.data?.note !== 'kunyu:title-card';
                        if (!current() || !Number.isSafeInteger(args.attempt) || args.attempt <= lastPresenterAttempt)
                            throw Error('舞台状态已变化');
                        lastPresenterAttempt = args.attempt;
                        finishPresenter(true);
                        const attempt = pendingPresenter = {lease:args.lease_id,run:stageAudioLease.control_run,timer:0,
                            ws:sourceWs,revision:msg.revision,sid:readSessionId(),context:presenterContext(st.state)};
                        attempt.timer = setTimeout(() => finishPresenter(true,attempt), 2600);
                        try {
                            // No trial pixels on a brand cover. The stage may prepare a feed but
                            // only an authoritative programme revision is allowed to unmask it.
                            const frames = covered ? videoStats().frames : 0;
                            const sourceAdvanced = covered && watchSourceProgress();
                            if (covered) {
                                if (!frames || !outputReady(st.state) || !window.KunyuStagePresenter) throw Error('待机画面未确认');
                            } else window.KunyuStagePresenter?.apply({...st.state,display:{...st.state.display,presenter:args.presenter}});
                            const deadline = nowMs() + 1400;
                            const valid=()=>current() && pendingPresenter === attempt &&
                                stageAudioLease.control_run === attempt.run && readSessionId() === attempt.sid;
                            for (;;) {
                                // Use the original budget for both draws. A short repeating
                                // timeout can discard the first draw forever on slower devices.
                                const painted = await new Promise(resolve => {
                                    let frame;
                                    const finish=value=>{
                                        clearTimeout(timer); cancelAnimationFrame(frame);
                                        document.removeEventListener('visibilitychange',attempt.cancelPaint);
                                        attempt.cancelPaint=null; resolve(value);
                                    };
                                    attempt.cancelPaint=()=>finish(false);
                                    const timer=setTimeout(attempt.cancelPaint,Math.max(0,deadline-nowMs()));
                                    document.addEventListener('visibilitychange',attempt.cancelPaint);
                                    frame=requestAnimationFrame(()=>{
                                        if (!valid()) return finish(false);
                                        frame=requestAnimationFrame(()=>finish(true));
                                    });
                                });
                                if (!valid()) throw Error('舞台状态已变化');
                                if (!painted || nowMs()>=deadline) throw Error('主舞台尚未显示所选主持形象');
                                const video=videoStats();
                                if (covered) {
                                    if (sourceAdvanced(video.frames) && video.frames>frames && outputReady(st.state)) break;
                                } else if (video.presented && !video.stalled && window.KunyuStagePresenter?.ready(args.presenter)) break;
                            }
                            result = covered ? {prepared:true,presenter:args.presenter} : {applied:true,presenter:args.presenter};
                            break;
                        } catch(e) { finishPresenter(true,attempt); throw e; }
                    }
                    case 'display_set': {
                        const bigscreen = args.bigscreen !== undefined ? !!args.bigscreen : !!args.on;
                        // 编导台命令是权威操作，清掉本页大屏选择后再落地。
                        st.bigscreenLocal = null;
                        st.bigscreenState = bigscreen;
                        result = applyBigscreen({bigscreen: bigscreen}, true);
                        if (bigscreen && st.bigscreenTransition) {
                            await st.bigscreenTransition;
                            const actual = readBigscreen();
                            result = {bigscreen: actual, applied: actual};
                        }
                        if (!result.applied) throw new Error(bigscreen
                            ? '请在舞台页点击「进入浏览器全屏」'
                            : '舞台大屏未退出，请检查连接');
                        break;
                    }
                    case 'audio_set': {
                        const muted = args.muted !== undefined ? !!args.muted : !!args.mute;
                        // A backpressured command may land after a newer state
                        // push. Keep the authoritative program audio; other
                        // imperative commands still run under their old contract.
                        const known = st.state && st.state.audio;
                        if (Number.isInteger(msg.revision) && Number.isFinite(st.lastAppliedRevision)
                                && msg.revision <= st.lastAppliedRevision && known
                                && typeof known.muted === 'boolean' && muted !== known.muted) {
                            throw new Error('音频指令已被更新的状态取代');
                        }
                        if (sourceWs !== st.ws || st.viewer || st.standby || st.stopped) throw Error('主舞台连接已变更');
                        result = !muted && args.restore_stage_output === true
                            ? await restoreStageOutput(sourceWs, msg.revision, args.lease_id)
                            : applyAudio({muted: muted});
                        break;
                    }
                    case 'captions_set':
                        // 控制面通常走 state；兼容直接下发命令的旧编导台。
                        result = applyCaptions(args);
                        break;
                    case 'ping':
                        result = {pong: Date.now()};
                        break;
                    case 'say':
                    case 'say_text':
                    case 'interrupt':
                        // 播报/打断由服务端舞台会话处理，舞台代理不重复执行。
                        throw new Error('action handled by server: ' + action);
                    default:
                        throw new Error('unsupported action: ' + action);
                }
            }).then(function () {
                return undefined;
            }, function (e) {
                error = (e && e.message) || String(e);
            }).then(function () {
                if (sourceWs !== st.ws) return; // Never ACK a previous socket on its successor.
                const effect = Math.max(0, Math.round(nowMs() - started));
                send({
                    type: 'ack',
                    id: id,
                    ok: !error,
                    effect_ms: effect,
                    result: result,
                    error: error || null,
                });
                statusNow();
                setTimeout(captureFrame, 500);
            });
        });
    }

    // ─── 全量状态请求 / HTTP 兜底轮询 ─────────────────────────
    function stateHeaders() {
        const headers = {};
        if (token) headers['X-Control-Token'] = token;
        return headers;
    }

    function pollStateOnce() {
        if (st.pollInFlight) return;
        if (st.stopped) {
            stopPolling();
            return;
        }
        if (st.accepted && st.ws && st.ws.readyState === WebSocket.OPEN) {
            stopPolling();
            return;
        }
        st.pollInFlight = true;
        const source = st.ws;
        // WS 断开期间只读 state，不发送任何写命令；state 生效后由 applyState 落地。
        fetch('/api/show/state', {headers: stateHeaders(), cache: 'no-store', credentials: 'same-origin'})
            .then(function (response) {
                if (!response.ok) throw new Error('HTTP ' + response.status);
                return response.json();
            })
            .then(function (body) {
                if (st.stopped || st.ws !== source) return;
                if (st.accepted && st.ws && st.ws.readyState === WebSocket.OPEN) return;
                const data = body && body.data;
                const state = extractState(data);
                if (state) {
                    // 每次从 WS 切到 HTTP 轮询后，同 revision 也重新对账一次。
                    applyState(state, {force: st.pollForceOnce, readOnly: !!st.viewer});
                    st.pollForceOnce = false;
                }
            })
            .catch(function (e) {
                console.debug('[ShowAgent] state poll failed:', e);
            })
            .then(function () {
                st.pollInFlight = false;
            });
    }

    function startPolling() {
        if (st.stopped || st.pollTimer) return;
        st.pollForceOnce = true;
        pollStateOnce();
        st.pollTimer = setInterval(pollStateOnce, 3000);
    }

    function stopPolling() {
        if (st.pollTimer) {
            clearInterval(st.pollTimer);
            st.pollTimer = null;
        }
    }

    function requestFullState() {
        if (st.stateRequestPending) return;
        st.stateRequestPending = true;
        const source = st.ws;
        fetch('/api/show/state', {headers: stateHeaders(), cache: 'no-store', credentials: 'same-origin'})
            .then(function (response) {
                if (!response.ok) throw new Error('HTTP ' + response.status);
                return response.json();
            })
            .then(function (body) {
                if (st.stopped || st.ws !== source) return;
                const data = body && body.data;
                const state = extractState(data);
                if (state) applyState(state, {force: true, syncSource: source, readOnly: !!st.viewer});
            })
            .catch(function (e) {
                console.debug('[ShowAgent] state sync failed:', e);
            })
            .then(function () {
                st.stateRequestPending = false;
            });
    }

    function syncNow() {
        ensureOverlays();
        installCaptionHook();
        const ws = st.ws;
        if (ws && ws.readyState === WebSocket.OPEN) {
            // 重新注册一次 hello，服务端会回 registered/state，完成全量对账。
            send({type: 'hello', data: helloPayload()});
            statusNow();
            setTimeout(requestFullState, 600);
        } else {
            requestFullState();
        }
    }

    // ─── 生命周期 ─────────────────────────────────────────────
    function stopLoops() {
        if (st.statusTimer) {
            clearInterval(st.statusTimer);
            st.statusTimer = null;
        }
        if (st.statusPaceTimer) {
            clearTimeout(st.statusPaceTimer);
            st.statusPaceTimer = null;
        }
        if (st.frameTimer) {
            clearInterval(st.frameTimer);
            st.frameTimer = null;
        }
    }

    function startLoops() {
        if (!st.statusTimer) {
            st.statusTimer = setInterval(tickStatus, 2000);
        }
        if (!st.frameTimer) {
            st.frameTimer = setInterval(captureFrame, 200);
        }
    }

    function markStageHere() {
        try { localStorage.setItem('kunyu_stage_here_v1', String(Date.now())); } catch (e) { /* 隐私模式 */ }
    }

    function tickStatus() {
        markStageHere();
        installCaptionHook();
        ensureOverlays();
        if (st.monitorActive && !st.audioTap && !st.audioTapAttempted) ensureAudioTap();
        // 新的媒体轨道会把 audio.muted 重置为 false；统一用页面的
        // applyViewerAudio 落一次（节目静音、副屏静音、本页静音都算在内）。
        if (typeof window.applyViewerAudio === 'function') {
            try { window.applyViewerAudio(); } catch (e) { /* ignore */ }
        } else {
            const audio = document.getElementById('audio');
            const stateMuted = !!(st.state && st.state.audio && st.state.audio.muted);
            const viewer = window.__kunyuViewerAudio;
            if (audio && (st.state?.audio?.muted !== undefined || st.serverAudioMuted || viewer)) {
                const silent = stateMuted || !!st.serverAudioMuted
                    || viewer?.localMuted === true || (viewer?.owner === false && !viewer.override);
                if (audio.muted !== silent) audio.muted = silent;
            }
        }
        statusNow();
    }

    function scheduleReconnect() {
        if (st.stopped) return;
        // WS 断开期间用只读 HTTP 轮询兜底，WS 恢复后由 onopen 停掉。
        startPolling();
        if (st.retryTimer) return;
        const cap = st.standby ? 8000 : 15000;
        const delay = Math.min(cap, 1000 * Math.pow(2, Math.min(st.retry, 4)));
        st.retry += 1;
        st.retryTimer = setTimeout(function () {
            st.retryTimer = null;
            connect();
        }, delay);
    }

    function enterStandby(code) {
        cancelPendingDesired();
        if (st.standby) return;
        st.standby = true;
        resetStageAudio();
        window.dispatchEvent(new Event('kunyu-stage-media-standby'));
        notice(code === 4009
            ? '舞台页已由另一个页面接管；本页待命并转为只读观众屏，节目照常跟随。'
            : '另一个大屏页占着舞台位（可能已最小化）；本页待命并转为只读观众屏，舞台页关闭后会自动接管。');
        // 让位是被服务端接管，不是链路中断：撤掉“重连中”标记，避免 viewer 重连后误报“已重新连接”。
        st.linkNotice = false;
    }

    // 服务端在舞台页离开后通知观众屏去抢舞台位；可见页才抢，后台页等切到前台。
    function promoteToStage() {
        if (st.stopped) return;
        cancelPendingDesired();
        const ws = st.ws;
        st.ws = null;
        if (ws) { try { ws.close(1000, 'promote'); } catch (e) { /* ignore */ } }
        st.viewer = false;
        st.standby = false;
        st.promotePending = false;
        connect('stage');
    }

    function handlePromote(data) {
        const state = extractState(data);
        if (state) applyState(state, {readOnly: st.viewer, force: true});
        // URL 显式只读的 display 页永远不抢舞台位；因 4008/4009 临时让位待命
        // 的舞台页（st.standby）必须接受 promote，否则原舞台离开后永远接不回。
        if (st.viewer && (isExplicitDisplayPage() || !st.standby)) {
            st.promotePending = false;
            return;
        }
        if (document.hidden) {
            st.promotePending = true;
            return;
        }
        promoteToStage();
    }

    // 服务端 hello/registered 才表示控制面真正接纳了本页。只有这时才重置
    // 退避、停掉 HTTP 兜底轮询，并把“重连中”换成“已重新连接”。仅 onopen
    // 触发时，被 4403 等拒绝的握手会伪造成一次“断线”。
    function markAccepted() {
        st.accepted = true;
        st.everConnected = true;
        markStageHere();
        st.retry = 0;
        st.controlError = '';
        st.controlCloseCode = 0;
        stopPolling();
        if (st.linkNotice) {
            st.linkNotice = false;
            notice('已重新连接');
        }
    }

    let mediaKey = '', returnMediaKey = '', mediaGrantEpoch = 0;
    function handleServerHello(data) {
        const viewerHello = !!(data && data.viewer);
        markAccepted();
        const nextKey = viewerHello ? '' : (typeof data?.media_key === 'string' ? data.media_key : '');
        if (nextKey !== mediaKey) mediaGrantEpoch++;
        const audioKey = viewerHello || st.viewer ? '' : (typeof data?.stage_audio_key === 'string' ? data.stage_audio_key : '');
        if (stageAudioKey !== audioKey) resetStageAudio();
        stageAudioKey = audioKey;
        mediaKey = nextKey;
        returnMediaKey = nextKey;  // RAM only: reloads and new pages do not inherit an active receiver.
        if (viewerHello) cancelPendingDesired();
        else st.standby = false;  // WS 打开后仍可能被拒绝；服务端 hello 才表示获准接管。
        if (viewerHello || mediaKey) window.dispatchEvent(
            viewerHello ? new Event('kunyu-stage-media-standby')
                : new CustomEvent('kunyu-stage-media-granted', {detail: {epoch: mediaGrantEpoch}}));
        installCaptionHook();
        // A server restart resets its monitor_seq to 0/1.  A new hello is a
        // new ordering authority, so re-baseline instead of comparing against
        // the previous process's sequence.
        st.lastMonitorSeq = null;
        const state = extractState(data);
        if (state) {
            const applied = applyState(state, {force: true, readOnly: viewerHello || st.viewer, stageAuthority: true});
            // 主台重新获批与 HTTPS 媒体授权是两回事。无媒体 key 时，只复原空闲首页；
            // 不伪造 media-granted、不重连媒体，不让只读副屏获得私人对话。
            if (applied && audioKey && !mediaKey && document.body.classList.contains('audience-standby')
                    && idlePersonalHome(state)) {
                document.body.classList.remove('audience-standby');
                window.dispatchEvent(new Event('kunyu-stage-home-restored'));
            }
        } else {
            requestFullState();
        }
        statusNow();
    }

    function handleRegistered(data) {
        markAccepted();
        if (!st.viewer) st.standby = false;
        installCaptionHook();
        const state = extractState(data);
        if (state) {
            applyState(state, {force: true, readOnly: !!st.viewer});
        } else {
            requestFullState();
        }
        statusNow();
    }

    function sendViewerVisibility(ws) {
        if (!ws || ws !== st.ws || !st.viewer || ws.readyState !== WebSocket.OPEN) return;
        send({type: 'ping', visible: document.visibilityState !== 'hidden'});
    }

    function startViewerVisibility(ws) {
        clearInterval(st.viewerVisibleTimer);
        st.viewerVisibleTimer = setInterval(function () {
            sendViewerVisibility(ws);
        }, 5000);
        sendViewerVisibility(ws);
    }

    // 显式观众/大屏入口：role=display|viewer 或 viewer=1，只订阅不抢舞台位。
    function isExplicitDisplayPage() {
        const role = String(params.get('role') || '').toLowerCase();
        return role === 'display' || role === 'viewer' || params.get('viewer') === '1';
    }

    function connect(role) {
        if (st.stopped) return;
        if (st.ws && (st.ws.readyState === WebSocket.CONNECTING || st.ws.readyState === WebSocket.OPEN)) {
            return;
        }
        if (st.retryTimer) {
            clearTimeout(st.retryTimer);
            st.retryTimer = null;
        }

        const asViewer = role === 'viewer' || (role !== 'stage' && isExplicitDisplayPage());
        let ws;
        try {
            ws = new WebSocket(wsUrl(asViewer ? 'viewer' : 'stage'));
        } catch (e) {
            console.warn('[ShowAgent] websocket create failed:', e);
            scheduleReconnect();
            return;
        }
        resetStageAudio();
        st.ws = ws;
        st.viewer = asViewer;
        st.accepted = false;  // hello/registered 才置 true；拒绝的握手不算接上。
        // 重连后必须重新应用一次同 revision 的全量 state。
        st.lastAppliedRevision = null;
        st.hasApplied = false;
        clearSyncFallback();

        ws.onopen = function () {
            if (st.ws !== ws) return;
            mediaKey = '';  // This socket needs its own server hello, even after a hot restart.
            installCaptionHook();
            installCaptionLiveRelay();
            if (asViewer) {
                // 观众屏只读：不发 status、不报帧；只报“是否真的在屏幕前”，
                // 服务端据此避免把现役舞台位让给后台的观众屏（乒乓）。
                // hello 仍声明 role=display/viewer=true，便于控制面区分两种只读页。
                send({type: 'hello', data: helloPayload()});
                startViewerVisibility(ws);
                return;
            }
            clearInterval(st.viewerVisibleTimer);
            st.viewerVisibleTimer = null;
            const hello = helloPayload();
            if (returnMediaKey) hello.return_media = returnMediaKey;
            returnMediaKey = '';
            send({type: 'hello', data: hello});
            statusNow();
            startLoops();
            captureFrame();
            // 服务端没有主动发 hello 时，1.5s 后兜底拉一次全量 state。
            st.syncFallbackTimer = setTimeout(function () {
                st.syncFallbackTimer = null;
                if (st.ws === ws && !st.hasApplied) requestFullState();
            }, 1500);
        };

        ws.onmessage = function (event) {
            if (st.ws !== ws) return;
            let msg;
            try { msg = JSON.parse(event.data); } catch (e) { return; }
            if (!msg || typeof msg !== 'object') return;
            const type = String(msg.type || '');
            if (type === 'hello') {
                handleServerHello(msg.data);
                return;
            }
            if (type === 'registered') {
                handleRegistered(msg.data);
                return;
            }
            if (type === 'verify_graphic_output') {
                const revision = msg.revision, nonce = msg.nonce;
                const snapshot = st.state;
                if (!st.viewer && st.accepted && Number.isSafeInteger(revision) &&
                        /^[0-9a-f]{32}$/.test(String(nonce || '')) && snapshot?.revision === revision &&
                        ['deck', 'material'].includes(snapshot.graphic?.program?.kind))
                    reportOutput(ws, snapshot, nonce);
                return;
            }
            if (type === 'state') {
                const state = extractState(msg.data);
                if (state) {
                    applyState(state, {readOnly: st.viewer, stageAuthority: true});
                    if (msg.confirm_output === true && !st.viewer)
                        reportOutput(ws, state, null, msg.confirm_rundown === true);
                }
                return;
            }
            if (type === 'promote') {
                handlePromote(msg.data);
                return;
            }
            if (type === 'command') {
                if (asViewer || st.viewer) return;
                handleCommand(msg, ws).catch(function (e) {
                    console.warn('[ShowAgent] command failed:', e);
                });
                return;
            }
            if (type === 'error') {
                const text = (msg.data && msg.data.message) || msg.message || '控制面返回错误';
                if (text === '另一个舞台页正在控制；本页进入待命') {
                    enterStandby(4008);
                } else if (st.accepted) {
                    notice(String(text));
                } else {
                    // 握手后即被拒绝（如路径代理下的 4403）不是断线，也不该
                    // 弹给首页访客看；留一条控制台线索足够定位部署问题。
                    st.controlError = String(text).slice(0, 160);
                    console.info('[ShowAgent] 控制面拒绝：' + st.controlError);
                }
            }
        };

        ws.onclose = function (event) {
            if (st.ws !== ws) return;
            finishPresenter(true); lastPresenterAttempt = 0;
            st.ws = null;
            const wasAccepted = st.accepted;
            st.accepted = false;
            resetStageAudio();
            mediaKey = '';
            clearInterval(st.viewerVisibleTimer);
            st.viewerVisibleTimer = null;
            stopLoops();
            resetAudioBuffers();
            clearSyncFallback();
            const code = event && Number(event.code);
            st.controlCloseCode = Number.isFinite(code) ? code : 0;
            if (code === 4403 && !st.everConnected) {
                if (!st.controlError) st.controlError = '舞台播控被服务器以 4403 拒绝（来源校验未通过）';
                syncBlackoutSurface();
            }
            if (code === 4008 || code === 4009) {
                // 另一个舞台页在控制/已接管：本页不再空等，转为只读观众屏，
                // 继续显示同一份节目状态（名牌/资料/字幕/安全画面）。让出舞台位
                // 时取消本页待发的媒体重连，避免抢播。
                cancelAvatarReconnect();
                enterStandby(code);
                st.retry = 0;
                st.promotePending = true;
                connect('viewer');
                return;
            }
            if (code === 4401) {
                cancelAvatarReconnect();
                cancelPendingDesired();
                st.userStopped = true;
                st.stopped = true;
                stopPolling();
                notice('控制面令牌无效或已变更：请在舞台页 URL 加 ?control_token=… 后刷新。');
                return;
            }
            if (st.stopped) {
                cancelAvatarReconnect();
                cancelPendingDesired();
                return;
            }
            // 普通控制 WS 抖动/被服务端短暂断开：不要动 avatar_reconnect 的
            // 700ms 定时器——它是“媒体层 stop()+start()”，与这条控制 WS 无关，
            // 无条件取消会让「连接数字人」在有残留/刚抖线时表现为“什么都没发生”。
            // 但断线本身要可见：只有这条 WS 曾被控制面接纳（收到 hello）才
            // 算真断线。被 4403 等拒绝的握手从不显示“重连中”，避免首页误报。
            if (wasAccepted && !st.linkNotice) {
                st.linkNotice = true;
                notice('连接中断，正在重连…', {sticky: true, warn: true});
            }
            scheduleReconnect();
        };

        ws.onerror = function () {
            // 关闭后统一走 onclose 重连，避免浏览器控制台报错。
        };
    }

    function closeControl(showNotice) {
        finishPresenter(true); lastPresenterAttempt = 0;
        returnMediaKey = '';
        resetStageAudio();
        cancelAvatarReconnect();
        cancelPendingDesired();
        const wasActive = !!(st.ws || st.pollTimer);
        st.userStopped = true;
        st.stopped = true;
        st.standby = false;
        st.linkNotice = false;  // 手动断开后不再等重连提示；下一次 start 也不报“已重新连接”。
        if (st.retryTimer) {
            clearTimeout(st.retryTimer);
            st.retryTimer = null;
        }
        clearSyncFallback();
        stopLoops();
        stopPolling();
        resetAudioBuffers();
        if (st.ws) {
            const ws = st.ws;
            st.ws = null;
            try { ws.close(1000, 'show-agent hot rollback'); } catch (e) { /* ignore */ }
        }
        if (showNotice && wasActive) {
            notice('控制面已断开（本次会议媒体不受影响；需要恢复时执行 ShowAgent.start()）。');
        }
    }

    function startControl() {
        const asViewer = !!st.viewer;
        st.stopped = false;
        st.userStopped = false;
        st.retry = 0;
        if (st.retryTimer) {
            clearTimeout(st.retryTimer);
            st.retryTimer = null;
        }
        ensureOverlays();
        installCaptionHook();
        if (st.ws && st.ws.readyState === WebSocket.OPEN) {
            send({type: 'hello', data: helloPayload()});
            statusNow();
            return;
        }
        if (asViewer) {
            connect('viewer');
            return;
        }
        connect();
        startPolling();
    }

    // ─── Esc 本地兜底 / Ctrl+Alt+K 热回滚 ─────────────────────
    function clearBlockingOverlaysLocal() {
        ensureOverlays();
        const guest = document.getElementById('guestStandby');
        const black = document.getElementById('showBlackout');
        const qa = document.getElementById('showQaCard');
        const lower = document.getElementById('showLowerThird');
        const big = document.getElementById('bigscreen');
        const anyOverlay = isShown(guest) || isShown(black) || isShown(qa) || isShown(lower);
        const bigOn = !!(big && (!big.hidden || (document.body && document.body.classList.contains('bigscreen-on'))));
        const nonLiveScene = st.programScene && st.programScene !== 'avatar_live';
        if (!anyOverlay && !bigOn && !nonLiveScene) return false;

        hideAllProgramOverlays();
        if (bigOn) {
            // 本机 Esc 兜底：即使编导台期望大屏开着也先关掉，并记成本页选择，
            // 否则下一次 state 对账又会把大屏拉回来。
            st.bigscreenLocal = false;
            applyBigscreen({bigscreen: false});
        }
        st.programScene = 'avatar_live';
        try { document.body.dataset.showScene = 'avatar_live'; } catch (e) { /* ignore */ }
        if (anyOverlay || bigOn) {
            notice('已用 Esc 清除节目覆盖层（本地兜底；控制面恢复后会重新对账）。');
        }
        statusNow();
        return true;
    }

    function bindKeys() {
        document.addEventListener('keydown', function (event) {
            const key = String(event.key || '').toLowerCase();
            if (event.ctrlKey && event.altKey && key === 'k') {
                event.preventDefault();
                closeControl(true);
                return;
            }
            if (event.key === 'Escape') {
                clearBlockingOverlaysLocal();
            }
        });
        document.addEventListener('visibilitychange', function () {
            // 切到后台/被遮挡也要立刻上报：编导台靠 viewport.visible 判断
            // “回传的是黑帧”，只在恢复时上报会让暂停提示晚到一整个心跳。
            statusNow();
            // 之前在待命/观众屏：切到前台后如果是“等接管”状态就抢舞台位；
            // 完全没有连接时重新注册（服务端会判断后台页是否让位）。
            if (document.hidden || st.stopped) return;
            if (st.promotePending && st.standby) {
                promoteToStage();
                return;
            }
            if (st.standby && !st.ws) {
                st.retry = 0;
                if (st.retryTimer) { clearTimeout(st.retryTimer); st.retryTimer = null; }
                connect();
            }
        });
    }

    function bindAudioResume() {
        const resume = function () { resumeAudioTap(); };
        document.addEventListener('pointerdown', resume, true);
        document.addEventListener('keydown', resume, true);
    }

    function installStyles() {
        try {
            if (document.getElementById('showAgentStyle')) return;
            const style = document.createElement('style');
            style.id = 'showAgentStyle';
            style.textContent = [
                'body.captions-host-only.preview-caption-user #videoCaption,',
                'body.captions-host-only.preview-caption-user:not(.directed-projection) #bigscreenCaption,',
                'body.captions-host-only.show-caption-user #videoCaption,',
                'body.captions-host-only.show-caption-user #bigscreenCaption {',
                '  display: none !important;',
                '}',
                'body.show-scene-emergency #guestStandbyTitle { color: #FFD0D3; }',
            ].join('\n');
            document.head.appendChild(style);
        } catch (e) { /* ignore */ }
    }

    // ─── 对外接口 ─────────────────────────────────────────────
    window.ShowAgent = {
        __showAgent: true,
        version: VERSION,
        status: function () { return statusPayload(); },
        reportOpening: function () {
            const now=performance.now();
            if(now-openingSentAt<500)return false;
            const data=statusPayload();
            if(!data.opening_background)return false;
            openingSentAt=now;
            return send({type:'status',data});
        },
        // 页面角色：operator 持有舞台位并写控制面；display 只订阅 ShowState/媒体。
        role: function () { return st.viewer ? 'display' : 'operator'; },
        isDisplay: function () { return !!st.viewer; },
        meetingInstance: function () { return st.meetingInstance || ''; },
        meetingState: function () { return st.meetingState || ''; },
        syncNow: syncNow,
        syncBigscreenClock: syncBigscreenClock,
        wsOpen: () => st.ws?.readyState === WebSocket.OPEN,
        // The server broadcasts meeting-phase changes to display/viewer sockets on
        // the same revision; the primary operator socket has no such push.
        statePush: () => !!st.viewer,
        mediaAvailable: () => !!mediaKey && !st.standby && st.ws?.readyState === WebSocket.OPEN,
        mediaGrantEpoch: () => mediaGrantEpoch,  // Opaque local generation; never expose the key.
        supportsMediaResume: true,
        async mediaTicket(viewer, resume, signal, resumeOnly = false) {
            if (!this.mediaAvailable()) throw Error('当前页面不是已接管的主舞台');
            const response = await fetch('/api/show/media-ticket', {method: 'POST', mode: 'same-origin',
                cache: 'no-store', signal, headers: {...stateHeaders(), 'Content-Type': 'application/json', 'X-Kunyu-Stage': mediaKey},
                body: JSON.stringify({viewer_id: viewer, resume, ...(resumeOnly ? {resume_only: true} : {})})}).catch(err => {
                if (err.name === 'TypeError') err.stageTransient = true;
                throw err;
            });
            if (!response.ok) {
                const err = Error('同源媒体授权失败（HTTP ' + response.status + '）');
                err.stageTransient = [502, 503, 504].includes(response.status);
                throw err;
            }
            const result = await response.json();
            if (resumeOnly && result.resume_only !== true) throw Error('服务端不支持安全续接，请手动连接');
            return result.ticket;
        },
        close: function () { closeControl(true); },
        start: startControl,
    };

    // 浏览器断网时已建立的 WS 不会马上触发 onclose（Chromium 只在网络事件上
    // 报 navigator.onLine=false）：显式关掉这条死连接，让 scheduleReconnect
    // 接管，恢复后 onopen 负责把“重连中”换成“已重新连接”。
    function bindNetworkLink() {
        window.addEventListener('offline', function () {
            if (st.stopped || st.standby || !st.accepted || st.linkNotice) return;
            st.linkNotice = true;
            notice('网络已断开，正在等待重连…', {sticky: true, warn: true});
            const ws = st.ws;
            if (ws) { try { ws.close(4000, 'offline'); } catch (e) { /* ignore */ } }
        });
        window.addEventListener('online', function () {
            if (st.stopped || !st.linkNotice) return;
            // 网络恢复：不要等退避计时（最坏 15s），立即重连。
            if (st.retryTimer) {
                clearTimeout(st.retryTimer);
                st.retryTimer = null;
            }
            st.retry = 0;
            if (!st.ws) connect();
        });
    }

    function init() {
        installStyles();
        ensureOverlays();
        syncBigscreenClock();
        hookBigscreenToggle();
        window.addEventListener('kunyu-stage-connected', function () {
            try { syncNow(); } catch (e) { /* ignore */ }
        });
        window.addEventListener('kunyu-stage-caption', e => {
            if (!window.kunyuCaptionPlayoutEvents || !e.detail) return;
            trackSubtitle(e.detail.data, e.detail.speaker, e.detail.text);
        });
        installCaptionHook();
        bindKeys();
        bindAudioResume();
        bindNetworkLink();
        window.addEventListener('kunyu-local-output-changed', refreshStageClip);
        document.getElementById('audio')?.addEventListener('volumechange', function () {
            refreshStageClip();
            if (stageClip?.el) stageClip.el.volume = this.volume;
        });
        setTimeout(installCaptionObserverFallback, 5000);
        connect();
        startPolling();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init, {once: true});
    } else {
        init();
    }

    window.addEventListener('pagehide', function () {
        resetStageAudio();
        cancelAvatarReconnect();
        cancelPendingDesired();
        st.stopped = true;
        if (st.retryTimer) { clearTimeout(st.retryTimer); st.retryTimer = null; }
        clearInterval(st.viewerVisibleTimer);
        st.viewerVisibleTimer = null;
        clearSyncFallback();
        stopLoops();
        stopPolling();
        const ws = st.ws;
        st.ws = null;
        if (ws) {
            try { ws.close(1000, 'pagehide'); } catch (e) { /* ignore */ }
        }
    });
    window.addEventListener('pageshow', function (event) {
        if (!event || !event.persisted || st.userStopped || !st.stopped) return;
        startControl();
    });
})();
