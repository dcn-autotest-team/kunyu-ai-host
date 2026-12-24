(function () {
    'use strict';

    const TOKEN_KEY = 'kunyu_control_token_v1';
    const ACTOR_KEY = 'kunyu_show_actor_v1';
    const LEASE_KEY = 'kunyu_show_lease_v1';
    // 租约 TTL 要覆盖浏览器对后台页面的定时器节流（隐藏页 interval 会被
    // 压到约 1 次/分钟）；45 秒会让编导台一被遮挡就丢控制权。
    const LEASE_TTL_SEC = 300;
    const SCENES = {
        avatar_live: {label: '数字人直播', fields: []},
        holding: {label: '品牌待机', fields: ['title', 'text']},
        emergency_line: {label: '应急提示', fields: ['title', 'text']},
        blackout: {label: '黑场', fields: ['note']},
        qa_card: {label: '观众问题卡', fields: ['question', 'asker']},
        lower_third: {label: '嘉宾名牌', fields: ['name', 'title', 'note']},
    };
    const FIELD_NAMES = ['title', 'text', 'question', 'asker', 'name', 'note'];
    const ACTION_LABELS = {
        lease_acquire: '接管播控', lease_takeover: '交接控制', lease_renew: '自动续约', lease_release: '交还控制',
        preview_set: '应用到预览', take: '切到节目', rollback: '回切画面', program_set: '设置节目',
        panic: '紧急遮断', recover: '恢复直播', avatar_start: '连接画面', avatar_stop: '断开画面',
        avatar_reconnect: '重连画面', record_start: '开始录制', record_stop: '停止录制',
        display_set: '大屏切换', captions_set: '切换字幕', captions_clear: '清空字幕', audio_set: '切换现场声音',
        say_text: '播报文本', interrupt: '打断播报', audio_upload: '播放驱动音频',
        graphic_preview: '资料到预览', graphic_take: '资料上屏', graphic_clear: '清除图形',
        graphic_page: '资料翻页',
        stage_audio_play: '语音提醒', stage_audio_stop: '停止提醒',
    };
    const STAGE_CONFIRMED = {
        captions_set: '字幕设置已应用', take: '切播完成', panic: '安全画面已生效', recover: '直播已恢复',
        graphic_take: '屏幕资料已上屏', graphic_clear: '屏幕资料已清除', graphic_page: '资料翻页已确认',
        program_set: '节目切换完成', rollback: '已回切上一画面',
    };
    const GRAPHIC_LAYOUTS = {
        side: '两栏 · 数字人左 / 资料右',
        over_shoulder: '肩上卡 · 画面右侧',
        full: '全屏资料 · 确认后上屏',
    };

    const $ = (id) => document.getElementById(id);
    const cap = (text) => text.charAt(0).toUpperCase() + text.slice(1);
    const sourceButtons = Array.from(document.querySelectorAll('.source[data-scene]'));
    const settings = $('settingsDialog');
    const confirmation = $('confirmDialog');
    const query = new URLSearchParams(location.search);
    let token = (query.get('token') || query.get('control_token') || stored(TOKEN_KEY)).trim();
    let actor = (query.get('actor') || stored(ACTOR_KEY)).trim().slice(0, 32);
    if (!actor) actor = '编导-' + newCommandId().slice(-4).toUpperCase();
    store(ACTOR_KEY, actor);
    if (query.has('token') || query.has('control_token')) {
        store(TOKEN_KEY, token);
        const url = new URL(location.href);
        url.searchParams.delete('token');
        url.searchParams.delete('control_token');
        history.replaceState(history.state, '', url);
    }

    let state = null;
    let stateAt = 0;
    let stateVersion = 0;
    let serverSkewMs = 0;
    let stateError = '';
    let authError = false;
    let showMissing = false;
    let leaseId = '';
    let autoLeaseAt = 0;
    let leaseNoticeShown = false;
    // 同一浏览器重开/刷新编导台时自动接回原来的控制权（服务器重启、页面
    // 刷新、窗口被遮挡都会重建租约）。只在最近 15 分钟内持有过才自动接回。
    try {
        const savedLease = JSON.parse(stored(LEASE_KEY) || 'null');
        if (savedLease && savedLease.id && savedLease.actor === actor
                && Date.now() - Number(savedLease.at || 0) < 15 * 60 * 1000) {
            leaseId = savedLease.id;
        }
    } catch (err) { /* 存储损坏时按无租约处理 */ }
    let preflight = null;
    let auditItems = [];
    let cmdSamples = [];
    let lastAuditSig = '';
    let auditSoonTimer;
    let toastTimer;
    let pendingAction = '';
    let takeFlashTimer = null;
    let ftbActive = false;
    let panicHoldTimer = null;
    let drawerReturnFocus = null;
    let renewing = false;
    let commandResult = null;
    let confirmationAction = null;
    let stateRequest = null;
    let formDirty = false;
    let editorOpen = false;
    let lastPreviewSig = '';
    let sourceDrafts = {};
    let appliedProgram = null;
    // 屏幕资料（DSK）草稿：独立于场景预览；预览/take/翻页都走 ShowState。
    let graphicDirty = false;
    let graphicEditRevision = 0;
    let graphicCitations = [];
    let graphicSaving = false;
    let materialDesk = null;
    let lastGraphicSig = '';
    let frameUrl = '';
    let frameStamp = '';
    // 换形象后旧回传帧还是上一张脸：只接受晚于这个时间戳的新帧。
    let frameFloorTs = 0;
    let avatarSwitchAt = 0;
    let avatarSwitchSid = '';
    let traceSamples = [];
    let traceSampleAt = 0;
    let uploadBusy = false;
    let voice = null;
    const monitor = {
        enabled: false, ws: null, ctx: null, gain: null, nextTime: 0,
        chunks: 0, retries: 0, timer: null, errors: 0, levelTimer: null, error: '',
    };

    function stored(key) {
        try { return localStorage.getItem(key) || ''; } catch (err) { return ''; }
    }

    function store(key, value) {
        try {
            if (value) localStorage.setItem(key, value);
            else localStorage.removeItem(key);
        } catch (err) { /* 浏览器可能阻止存储 */ }
    }

    function setText(id, value) {
        const text = String(value ?? '');
        const el = $(id);
        if (!el) return;  // 兼容旧缓存页面与后续增量字段
        if (el.textContent !== text) el.textContent = text;
    }

    function signal(id, text, tone = 'muted') {
        setText(id, text);
        const el = $(id);
        if (el) el.dataset.tone = tone;
    }

    function setDisabled(id, disabled) {
        const el = $(id);
        if (el) el.disabled = disabled;
    }

    function showToast(message, isError = false) {
        setText('toast', message);
        $('toast').classList.toggle('is-error', isError);
        $('toast').classList.add('show');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => $('toast').classList.remove('show'), isError ? 4200 : 2600);
    }

    function escapeHtml(text) {
        return String(text ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    function fmtTime(value) {
        const n = Number(value);
        if (!Number.isFinite(n) || n <= 0) return '—';
        return new Date(n < 1e12 ? n * 1000 : n).toLocaleTimeString('zh-CN', {hour12: false});
    }

    function fmtClock() {
        return fmtTime(Date.now());
    }

    function fmtRemain(seconds) {
        const n = Number(seconds);
        if (!Number.isFinite(n)) return '—';
        const abs = Math.round(Math.abs(n));
        const mm = String(Math.floor(abs / 60)).padStart(2, '0');
        const ss = String(abs % 60).padStart(2, '0');
        return (n < 0 ? '超时 ' : '') + mm + ':' + ss;
    }

    function fmtAge(seconds) {
        return Number.isFinite(seconds) && seconds >= 0 ? seconds.toFixed(seconds < 10 ? 1 : 0) + ' 秒' : '—';
    }

    function newCommandId() {
        return window.crypto?.randomUUID?.() || ('cmd-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10));
    }

    async function api(path, options = {}) {
        const {timeout = 8000, headers = {}, ...opts} = options;
        const requestToken = token;
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeout);
        const started = Date.now();
        try {
            const response = await fetch(path, {
                cache: 'no-store', ...opts, signal: controller.signal,
                headers: requestToken ? {...headers, 'X-Control-Token': requestToken} : headers,
            });
            const serverMs = Date.parse(response.headers.get('Date'));
            if (Number.isFinite(serverMs)) serverSkewMs = serverMs + 500 - (started + Date.now()) / 2;
            const payload = await response.json().catch(() => null);
            if (response.status === 401 && requestToken === token) authError = true;
            if (!response.ok || !payload || (payload.code && payload.code !== 0)) {
                const err = new Error(payload?.message || payload?.msg || '请求失败（HTTP ' + response.status + '）');
                err.status = response.status;
                err.code = payload?.code;
                err.payload = payload;
                throw err;
            }
            return payload;
        } finally {
            clearTimeout(timer);
        }
    }

    function controlReady() {
        // 后台标签页的轮询会被浏览器节流到约 1 次/分钟；5.5 秒窗口会让编导台
        // 刚被遮挡就显示“播控服务未连接”并拒绝写入。状态过期由服务端 revision
        // 校验兜底（过期 revision 会返回 409 并自动重新同步）。
        const maxAge = 90000;
        return !!state && !showMissing && !stateError && Date.now() - stateAt < maxAge;
    }

    function leaseActive() {
        const lease = state?.lease;
        return lease?.id && Number(lease.expires_at) > Date.now() + serverSkewMs ? lease : null;
    }

    function ownLease() {
        const lease = leaseActive();
        return lease?.id === leaseId ? lease : null;
    }

    function canWrite() {
        return controlReady() && !authError && !!ownLease();
    }

    function otherLease() {
        return ownLease() ? null : leaseActive();
    }

    function stageOnline() {
        const stage = state?.stage;
        if (!controlReady() || !stage) return false;
        // 新版服务端用 connected（WS 连接态）判断舞台是否在线；老页面回退 online。
        return typeof stage.connected === 'boolean' ? !!stage.connected : !!stage.online;
    }

    function stageFresh() {
        const stage = state?.stage;
        return stageOnline() && !stage?.stale;
    }

    function rememberLease(id) {
        try {
            store(LEASE_KEY, id ? JSON.stringify({id, actor, at: Date.now()}) : '');
        } catch (err) { /* 浏览器可能阻止存储 */ }
    }

    function rememberedLeaseId() {
        if (leaseId) return leaseId;
        try {
            const saved = JSON.parse(stored(LEASE_KEY) || 'null');
            if (saved && saved.id && saved.actor === actor
                    && Date.now() - Number(saved.at || 0) < 15 * 60 * 1000) return saved.id;
        } catch (err) { /* 存储损坏时按无租约处理 */ }
        return '';
    }

    // 刷新/服务器重启/页面被遮挡都会让租约失效；自动接回，但绝不抢其他编导
    // 的有效租约（服务端会返回 lease_held）。
    async function autoLease(force) {
        const intent = rememberedLeaseId();
        if (!intent || !controlReady() || authError || pendingAction) return false;
        if (!force && (ownLease() || otherLease())) return !!ownLease();
        if (Date.now() - autoLeaseAt < 10000) return false;
        autoLeaseAt = Date.now();
        try {
            const payload = await api('/api/show/command', {
                method: 'POST', headers: {'Content-Type': 'application/json'}, timeout: 8000,
                body: JSON.stringify({
                    command_id: newCommandId(), actor, action: 'lease_acquire',
                    args: {ttl_sec: LEASE_TTL_SEC},
                }),
            });
            const data = payload?.data || {};
            if (data.lease_id) {
                leaseId = data.lease_id;
                rememberLease(leaseId);
            }
            if (data.state) setState(data.state);
            if (!leaseNoticeShown) {
                leaseNoticeShown = true;
                showToast('已自动接回控制权');
            }
            renderAll();
            return true;
        } catch (err) {
            autoLeaseAt = Date.now() + 30000;
            if (err.code === 'lease_held') {
                // 其他编导正在控制：尊重对方，别再自动抢回；等本机显式接管。
                rememberLease('');
                leaseNoticeShown = false;
            }
            return false;
        }
    }

    function queueAutoLease() {
        if (!rememberedLeaseId() || !controlReady() || authError) return;
        if (ownLease() || otherLease()) return;
        setTimeout(() => { autoLease().catch(() => {}); }, 400);
    }

    function avatarInfo() {
        return state?.avatar || {};
    }

    function avatarResolution() {
        const video = avatarInfo().video || {};
        return video.width && video.height ? video.width + '×' + video.height : '';
    }

    function percentile(values, ratio) {
        if (!values.length) return null;
        const sorted = values.slice().sort((a, b) => a - b);
        return sorted[Math.min(sorted.length - 1, Math.max(0, Math.ceil((sorted.length - 1) * ratio)))];
    }

    function renderTraceBars(age) {
        const trace = $('studioTrace');
        if (!trace) return;
        const online = stageOnline();
        if (online && Number.isFinite(age) && Date.now() - traceSampleAt >= 1400) {
            traceSamples.push(age);
            if (traceSamples.length > 64) traceSamples.shift();
            traceSampleAt = Date.now();
        }
        if (!online) {
            traceSamples = [];
            traceSampleAt = 0;
        }
        const p95 = percentile(traceSamples, .95);
        setText('studioTraceP95', p95 == null ? '—' : fmtAge(p95));
        const bars = Array.from(trace.children);
        bars.forEach((bar, index) => {
            const value = traceSamples[traceSamples.length - bars.length + index];
            if (!online || value == null) {
                bar.style.height = '6%';
                bar.style.opacity = '.16';
                return;
            }
            const level = Math.min(1.5, Math.max(0, Number(value)));
            bar.style.height = (8 + level / 1.5 * 92).toFixed(1) + '%';
            bar.style.opacity = (0.3 + level / 1.5 * 0.55).toFixed(2);
        });
    }

    function hasStageSession() {
        const avatar = avatarInfo();
        return !!avatar.sessionid && avatar.conn === 'connected';
    }

    function captionsVisible() {
        return state?.captions?.visible !== false && state?.captions?.mode !== 'off';
    }

    function captionScope() {
        // 旧版本把范围写成 off，已无法还原；重新开启前展示保守的范围。
        return ['off', 'host_only'].includes(state?.captions?.mode) ? 'host_only' : 'all';
    }

    function setState(next, seenVersion) {
        if (!next || !Number.isInteger(next.revision)) return;
        // 较早发出的请求可能晚于新命令返回，包括 revision 不变的交接/续租。
        if (state && seenVersion !== stateVersion && (next.revision < state.revision ||
            (next.revision === state.revision && next.updated_at <= state.updated_at))) return;
        state = next;
        // FTB belongs to the show, not this tab. Ordinary black cues stay independent.
        ftbActive = next.program?.scene === 'blackout' && next.program?.data?.ftb === '1';
        stateVersion += 1;
        stateAt = Date.now();
        stateError = '';
        if (showMissing) {
            showMissing = false;
            refreshAudit();
        }
        const nextLease = next.lease;
        const nextLeaseActive = !!nextLease && Number(nextLease.expires_at) > Date.now() + serverSkewMs;
        // 只有“另一个有效的租约”才清掉本机控制权；服务端重启后 lease=null
        // 或本机租约过期时保留 leaseId，交给 autoLease 自动接回。
        if (leaseId && nextLeaseActive && nextLease.id !== leaseId) {
            leaseId = '';
            // 控制权已被别的编导接管：清掉自动接回意图，避免对方交还后本页
            // 又悄悄抢回控制（需要显式点“接管”）。
            rememberLease('');
            // 失去控制权时收起编辑区并丢弃本机草稿，避免只读页显示旧预览。
            editorOpen = false;
            if (formDirty) {
                formDirty = false;
                sourceDrafts = {};
                lastPreviewSig = '';
            }
        }
        if (Array.isArray(next.preflight?.checks)) preflight = next.preflight;
        syncPreviewForm();
        renderAll();
        queueAutoLease();
    }

    // 顶栏和权限
    function renderControl() {
        const ready = controlReady();
        const mine = ownLease();
        const other = otherLease();
        const acquiring = pendingAction === 'lease_acquire' || pendingAction === 'lease_takeover';
        const stage = stageOnline();
        const fresh = stageFresh();
        $('stageOnlineChip').dataset.tone = !ready ? 'muted' : !stage ? 'warn' : fresh ? 'ok' : 'warn';
        setText('stageOnlineText', !ready ? '播控服务未连接'
            : !stage ? '舞台离线' : fresh ? '舞台在线' : '舞台在线 · 画面暂停');
        const stageAge = state?.stage?.last_seen_age_sec;
        $('stageOnlineChip').title = !stage ? '舞台页未连接播控服务'
            : fresh ? '舞台心跳正常'
            : '舞台连接仍在，但页面心跳已停 ' + fmtAge(stageAge) + '（页面可能在后台或已冻结）';
        const pf = preflightView();
        $('btnPreflight').dataset.tone = !ready || !pf.checks.length ? 'muted' : pf.status === 'GO' ? 'ok' : 'warn';
        setText('sPreflight', !ready ? '—' : pf.checks.length ? (pf.status === 'GO' ? '通过' : '未通过') : '等待');
        setText('operatorName', actor.startsWith('编导') ? actor : '编导 · ' + actor);
        $('operatorName').title = '本机编导 ' + actor;
        if (canWrite()) {
            signal('leaseStatusText', '本机控制中', 'ok');
            setText('leaseHint', '控制权自动续约');
        } else if (ready && authError) {
            signal('leaseStatusText', '只读监看', 'warn');
            setText('leaseHint', '请在设置中填写有效的控制令牌');
        } else if (ready && other) {
            signal('leaseStatusText', '其他编导控制中', 'warn');
            setText('leaseHint', '当前编导 ' + (other.actor || '未命名'));
        } else {
            signal('leaseStatusText', '只读监看');
            setText('leaseHint', ready ? '控制权空闲' : '等待播控服务连接');
        }
        $('leaseStatus').dataset.tone = $('leaseStatusText').dataset.tone;
        $('btnLeaseAcquire').hidden = !!mine && !authError;
        $('btnLeaseRelease').hidden = !mine || authError;
        setText('btnLeaseAcquire', acquiring ? '接管中…' : authError ? '填写令牌' : other && ready ? '接管控制' : '接管播控');
        $('btnLeaseAcquire').title = authError ? '控制令牌无效，请先在设置中填写'
            : other && ready ? '从当前编导手中接管控制' : '取得编导控制权，开始操作';
        setText('btnLeaseRelease', pendingAction === 'lease_release' ? '交还中…' : '交还控制');
        setDisabled('btnLeaseAcquire', !ready || !!pendingAction);
        setDisabled('btnLeaseRelease', !canWrite() || !!pendingAction);
        if (settings.open) {
            setDisabled('leaseActor', !!mine);
            setDisabled('settingsToken', !!mine && !authError);
            setDisabled('clearToken', !!mine && !authError);
            setDisabled('btnSaveSettings', !!pendingAction);
            setText('settingsAuth', authError ? '当前令牌无效或缺失' : mine ? '交还控制后可更改编导名称和令牌' : token ? '已保存令牌，留空可继续使用' : '仅在播控服务要求令牌时填写');
        }
    }

    function renderBanner() {
        let message = '';
        let kind = 'warn';
        if (showMissing) {
            message = '播控服务尚未加载。页面将自动重连。';
            kind = 'bad';
        } else if (stateError || (state && !controlReady())) {
            message = '播控服务连接中断，正在重连。现场写入暂时停用。';
            kind = 'bad';
        } else if (authError) {
            message = '控制令牌无效或缺失，请检查设置。';
            kind = 'bad';
        } else if (stageOnline() && avatarInfo().speaking && avatarInfo().stalled) {
            message = '数字人发言中超过 6 秒没有新画面，可在「维护与录像」中重连画面。';
        }
        $('mainBanner').hidden = !message;
        $('mainBanner').className = 'banner ' + kind;
        setText('mainBanner', message);
    }

    // PGM 取舞台已应用状态。PVW 直接显示本机草稿。
    function sceneLabel(scene) {
        return SCENES[scene]?.label || (scene ? '其他场景' : '—');
    }

    // 安全控制画面（panic holding / 黑场 / 应急提示）不进入普通回切；
    // 带封面图的 holding 是正常待机画面，仍可回切。
    function rollbackPrev() {
        const prev = state?.program?.prev;
        if (!Array.isArray(prev)) return null;
        for (let i = prev.length - 1; i >= 0; i--) {
            const entry = prev[i];
            if (!entry || typeof entry !== 'object') continue;
            if (entry.scene === 'blackout' || entry.scene === 'emergency_line') continue;
            if (entry.scene === 'holding' && !entry.data?.cover_id) continue;
            return entry;
        }
        return null;
    }

    function sceneParts(scene, data = {}) {
        const parts = {
            holding: [data.title || '请稍候', data.text || '大会即将开始，感谢您的等待'],
            emergency_line: [data.title || '应急提示', data.text || ''],
            qa_card: [data.question || '待填写观众问题', data.asker || ''],
            lower_third: [data.name || '待填写嘉宾姓名', data.title || ''],
        };
        return parts[scene] || ['', ''];
    }

    function programSynced() {
        const applied = state?.stage?.applied_revision;
        return stageFresh() && Number.isInteger(state.revision) && state.revision >= 0 && applied === state.revision;
    }

    function paintCanvas(bus, scene, emptyTitle, emptyText) {
        const program = bus === 'program';
        const frame = $(program ? 'stageFrame' : 'previewFrame');
        const empty = $(program ? 'previewEmpty' : 'nextEmpty');
        const sceneId = scene?.scene || '';
        const [title, text] = sceneParts(sceneId, scene?.data);
        const canShowFrame = sceneId === 'avatar_live' || sceneId === 'lower_third';
        // 数字人待机时渲染端不产生新帧；最后一帧仍是舞台画面，不能按帧龄隐藏。
        const hasFrame = canShowFrame && stageOnline() && !!frameUrl;
        const cover = sceneId === 'blackout' || (!!title && sceneId !== 'lower_third');
        $(bus + 'Canvas').dataset.scene = sceneId;
        let media = 'empty';
        if (sceneId === 'blackout') media = 'none';
        else if (title) media = sceneId === 'lower_third' ? 'lower' : 'card';
        else if (hasFrame) media = 'image';
        $(bus + 'Canvas').dataset.media = media;
        if (hasFrame && frame.getAttribute('src') !== frameUrl) frame.src = frameUrl;
        frame.hidden = !hasFrame;
        empty.hidden = !!hasFrame || cover;
        setText(program ? 'previewEmptyTitle' : 'nextEmptyTitle', emptyTitle);
        setText(program ? 'previewEmptyText' : 'nextEmptyText', emptyText);
        $(bus + 'Card').hidden = !title;
        setText(bus + 'CardTitle', title);
        setText(bus + 'CardText', text);
        $(bus + 'CardText').hidden = !text;
    }

    function renderScenes() {
        const stage = stageOnline();
        const program = state?.program;
        const synced = programSynced();
        if (!stage) appliedProgram = null;
        else if (synced) appliedProgram = program;
        // PGM 只展示舞台实际已应用的节目，不把服务器意图当成已上屏。
        const programTarget = appliedProgram;
        const avatar = avatarInfo();
        const liveFrame = avatar.conn === 'connected';
        const staleFrame = liveFrame && !!avatar.speaking
            && (!!avatar.stalled || Number(state?.stage?.frame?.age_sec) > 5);
        const next = formDirty ? collectPreview() : state?.preview;
        const [title, text] = sceneParts(next?.scene, next?.data);

        signal('programSync', !stage ? (state ? '舞台离线' : '等待状态') : !stageFresh() ? '舞台状态过期' : !synced ? '等待舞台确认'
            : staleFrame ? '数字人回传停滞' : '舞台已应用', !stage ? 'muted' : !synced || staleFrame ? 'warn' : 'ok');
        setText('programScene', sceneLabel(programTarget?.scene));
        setText('programSince', appliedProgram?.since ? '切换于 ' + fmtTime(appliedProgram.since) : program ? '等待舞台确认' : '');
        // 换形象后舞台要重建会话；这段时间旧帧已经摘掉，明确说“切换中”。
        const switchingAvatar = !!avatarSwitchAt && Date.now() - avatarSwitchAt < 20000;
        paintCanvas('program', appliedProgram, !stage ? '等待舞台回传'
            : switchingAvatar ? '形象切换中'
            : !appliedProgram ? '等待舞台确认'
            : liveFrame ? '等待数字人回传' : '数字人画面未连接',
        !stage ? '在投屏电脑打开舞台页'
            : switchingAvatar ? '正在重建数字人画面，约需 1–3 秒' : '');

        signal('previewStatus', !next ? '等待状态' : formDirty ? '草稿 · 待确认' : '预览就绪',
            !next ? 'muted' : formDirty ? 'warn' : 'ok');
        setText('previewScene', sceneLabel(next?.scene));
        setText('previewSummary', next ? (title || (next.scene === 'blackout' ? '全黑画面' : '数字人信号')) + (text ? ' · ' + text : '') : '');
        $('previewSummary').title = $('previewSummary').textContent;
        setText('runtimeProgram', programTarget ? sceneLabel(programTarget.scene) : '—');
        setText('runtimePreview', next ? (formDirty ? '草稿 · ' : '') + sceneLabel(next.scene) : '—');
        paintCanvas('preview', next, next ? '数字人信号' : '等待待播场景',
            next ? (stage ? (switchingAvatar ? '形象切换中' : '等待画面回传') : '舞台离线') : '');
    }

    function draftFields(scene, source) {
        const data = {};
        for (const field of SCENES[scene]?.fields || []) {
            const value = String(source[field] ?? '').trim();
            if (value) data[field] = value;
        }
        return data;
    }

    function sceneSignature(scene) {
        return JSON.stringify([scene?.scene, draftFields(scene?.scene, scene?.data || {})]);
    }

    function collectPreview() {
        const scene = $('previewSceneSelect').value;
        const fields = Object.fromEntries(FIELD_NAMES.map((name) => [name, $('pv' + cap(name)).value]));
        return {scene, data: draftFields(scene, fields)};
    }

    function setForm(scene, data) {
        $('previewSceneSelect').value = scene;
        const visibleFields = SCENES[scene]?.fields || [];
        for (const field of FIELD_NAMES) {
            $('field' + cap(field)).hidden = !visibleFields.includes(field);
            $('pv' + cap(field)).value = data?.[field] ?? '';
        }
        $('previewFields').hidden = !visibleFields.length;
        setText('pvTitleLabel', scene === 'lower_third' ? '头衔 / 副标题' : '标题');
    }

    function syncPreviewForm() {
        if (!state?.preview || formDirty) return;
        const preview = state.preview;
        const sig = sceneSignature(preview);
        if (sig === lastPreviewSig) return;
        lastPreviewSig = sig;
        setForm(preview.scene, preview.data);
        sourceDrafts = {};
    }

    function resetPreview() {
        formDirty = false;
        editorOpen = false;
        lastPreviewSig = '';
        syncPreviewForm();
        closeDrawer();
        renderAll();
    }

    function updateDraft() {
        formDirty = sceneSignature(collectPreview()) !== sceneSignature(state?.preview);
        renderScenes();
        renderCueControls();
        renderCut();
        renderS1();
    }

    function renderCueControls() {
        const writable = canWrite() && !pendingAction;
        const scene = $('previewSceneSelect').value;
        sourceButtons.forEach((button) => {
            button.disabled = !writable;
            button.title = !writable ? '先接管播控再选待播素材' : '选择为待播预览；有文案的场景会打开编辑面板';
            button.setAttribute('aria-pressed', String(!!state && button.dataset.scene === scene));
            button.dataset.program = String(!!appliedProgram && button.dataset.scene === appliedProgram.scene);
        });
        for (const name of FIELD_NAMES) setDisabled('pv' + cap(name), !writable);
        $('cueActions').hidden = !formDirty;
        if ($('btnOpenEditor')) {
            setText('btnOpenEditor', formDirty ? '继续编辑草稿' : '编辑文案');
            $('btnOpenEditor').dataset.tone = formDirty ? 'warn' : 'muted';
            $('btnOpenEditor').title = formDirty ? '草稿尚未应用，继续编辑后需点「应用到预览」' : '编辑当前待播场景文案';
        }
        const hasFields = (SCENES[scene]?.fields || []).length > 0;
        $('previewFields').hidden = !hasFields || (!formDirty && !editorOpen);
        $('btnEditPreview').hidden = !writable || formDirty || !hasFields;
        setDisabled('btnPreviewSet', !writable);
        setDisabled('btnPreviewReset', !!pendingAction);
        signal('formDirtyHint', formDirty ? '草稿未应用' : state ? '预览已确认' : '等待预览', formDirty ? 'warn' : 'muted');
    }

    function previewSet() {
        if (!formDirty || !canWrite() || pendingAction) return;
        const args = collectPreview();
        const required = {qa_card: 'question', lower_third: 'name'}[args.scene];
        if (required && !args.data[required]) {
            showToast(args.scene === 'qa_card' ? '请填写观众问题' : '请填写嘉宾姓名', true);
            $('pv' + cap(required)).focus();
            return;
        }
        if (['holding', 'emergency_line'].includes(args.scene) && !args.data.title && !args.data.text) {
            showToast('请填写标题或正文', true);
            $('pvTitle').focus();
            return;
        }
        return runShowCommand('preview_set', args, '已应用到预览');
    }

    function previewDiffers() {
        return !!state?.preview && sceneSignature(state.preview) !== sceneSignature(state.program);
    }

    function takeNow() {
        if ($('btnTake').disabled || !canWrite() || !stageOnline() || formDirty || !previewDiffers()) return;
        if (ordinaryView() && !stageFresh()) return showToast('舞台状态过期，请先核对现场', true);
        if (ftbActive) return showToast('黑场中，请先解除黑场', true);
        if ($('safetyState') && !$('safetyState').hidden) return showToast('安全画面中，先恢复直播', true);
        return runShowCommand('take', {}, '切到' + sceneLabel(state.preview.scene));
    }

    // ─── 屏幕资料（独立 DSK 键）──────────────────────────────
    function graphicProgram() {
        return (state && state.graphic && state.graphic.program) || null;
    }

    function graphicPreviewObj() {
        return (state && state.graphic && state.graphic.preview) || null;
    }

    function graphicPageOptions() {
        const height = Number(state?.stage?.viewport?.height)
            || Number(window.innerHeight) || 1080;
        const maxRows = height >= 1000 ? 6 : height >= 850 ? 5
            : height >= 780 ? 4 : 3;
        return {maxRows: maxRows, maxBlocks: 4, maxListItems: maxRows};
    }

    function graphicPages(text, options) {
        try {
            const lib = window.KunyuStageSidebar;
            if (!lib || !lib.pageCount) return 1;
            return Math.max(1, lib.pageCount(lib.parseBlocks(text),
                options || graphicPageOptions()));
        } catch (err) { return 1; }
    }

    function graphicSignature(item) {
        if (!item) return '';
        return [item.id, item.title, item.layout, item.page, item.pages, item.text].join('|');
    }

    function syncGraphicForm(force) {
        const preview = graphicPreviewObj();
        const program = graphicProgram();
        const source = preview || program;
        if (!source) return;
        if (graphicDirty && !force) return;
        const sig = graphicSignature(source);
        if (!force && sig === lastGraphicSig) return;
        $('graphicTitle').value = source.title || '';
        $('graphicText').value = source.text || '';
        $('graphicLayout').value = source.layout || 'side';
        graphicCitations = Array.isArray(source.citations) ? source.citations.slice() : [];
        graphicDirty = false;
        lastGraphicSig = sig;
    }

    function openGraphicPanel() {
        syncGraphicForm(false);
        openDrawer('graphic', '屏幕资料');
        renderGraphic();
    }

    function markGraphicEdited() {
        graphicDirty = true;
        graphicEditRevision += 1;
    }

    function graphicPreview() {
        if (!canWrite() || pendingAction) return;
        const text = String($('graphicText').value || '');
        if (!text.trim()) {
            showToast('请先粘贴屏幕资料', true);
            $('graphicText').focus();
            return;
        }
        const submittedEdit = graphicEditRevision;
        const pageOptions = graphicPageOptions();
        const pages = graphicPages(text, pageOptions);
        graphicSaving = true;
        renderGraphic();
        runShowCommand('graphic_preview', {
            id: 'g-' + newCommandId(),
            title: String($('graphicTitle').value || '').trim(),
            kind: 'material',
            layout: String($('graphicLayout').value || 'side'),
            text: text,
            citations: graphicCitations,
            pages: pages,
            page: 1,
            page_rows: pageOptions.maxRows,
            source: 'console',
        }, '屏幕资料已到预览').then((data) => {
            graphicSaving = false;
            if (data && graphicEditRevision === submittedEdit) {
                graphicDirty = false;
                lastGraphicSig = '';
                syncGraphicForm(true);
                showToast('资料已到预览；核对后点「确认上屏」。');
            } else if (data) {
                showToast('上一版资料已到预览；新编辑仍是草稿，请重新应用');
            }
            renderGraphic();
        });
    }

    function graphicTake() {
        const preview = graphicPreviewObj();
        if (graphicDirty || !preview) return showToast('先把资料应用到预览', true);
        if (!canWrite() || pendingAction || !stageOnline()) return;
        const program = graphicProgram();
        if (program && program.id === preview.id && program.page === preview.page) {
            return showToast('这张资料已经在节目上', true);
        }
        runShowCommand('graphic_take', {}, '屏幕资料上屏').then((data) => {
            if (data) closeDrawer(); // awaitConfirm owns the stage-applied flash.
        });
    }

    function graphicClear() {
        if (!canWrite() || pendingAction) return;
        if (!graphicProgram() && !graphicPreviewObj()) return;
        const submittedEdit = graphicEditRevision;
        runShowCommand('graphic_clear', {target: 'all'}, '屏幕资料已清除').then((data) => {
            if (!data || graphicEditRevision !== submittedEdit) return;
            graphicDirty = false;
            lastGraphicSig = '';
            closeDrawer();
        });
    }

    function graphicPageTarget() {
        const program = graphicProgram();
        const preview = graphicPreviewObj();
        if (!preview) return program ? {item: program, name: 'program'} : null;
        if (!program) return {item: preview, name: 'preview'};
        if (program.id === preview.id) {
            // 同一张已上屏：翻节目页，所有观众同步。
            return {item: program, name: 'program'};
        }
        // 正在准备新资料：翻预览页，TAKE 后再上屏。
        return {item: preview, name: 'preview'};
    }

    function graphicPage(delta) {
        const target = graphicPageTarget();
        if (!target || !canWrite() || pendingAction) return;
        const pages = Math.max(1, Number(target.item.pages) || 1);
        const page = Math.max(1, Math.min(pages, (Number(target.item.page) || 1) + delta));
        if (page === (Number(target.item.page) || 1)) return;
        runShowCommand('graphic_page', {
            page: page,
            target: target.name,
        }, '资料翻到第 ' + page + ' 页');
    }

    async function grabLatestGraphic() {
        if (!canWrite() || pendingAction) return;
        let text = '';
        let title = '';
        let citations = [];
        const previousEdit = graphicEditRevision;
        let capped = false;
        let source = '';
        try {
            const resp = await fetch('/api/host/status', {cache: 'no-store'});
            if (resp.ok) {
                const body = await resp.json();
                const log = (body.data && body.data.brain && body.data.brain.host_log) || [];
                const lib = window.KunyuStageSidebar;
                const pick = lib && lib.pickLatestAnswer ? lib.pickLatestAnswer(log) : null;
                if (pick && pick.structured) {
                    const entry = pick.entry || {};
                    text = pick.text;
                    title = (entry.citations && entry.citations[0]
                        && entry.citations[0].title) || '最近答疑';
                    citations = Array.isArray(entry.citations) ? entry.citations.slice() : [];
                    source = '会议答疑';
                }
            }
        } catch (err) { /* 会议未启动时继续试最近 chat 回答 */ }
        if (!text) {
            try {
                const resp = await fetch('/api/host/last-chat', {cache: 'no-store'});
                if (resp.ok) {
                    const body = await resp.json();
                    const data = body.data || {};
                    if (data.text) {
                        text = String(data.text);
                        title = '最近回答';
                        capped = !!data.capped;
                        source = capped ? '最近 chat（远超朗读预算）' : '最近 chat';
                    }
                }
            } catch (err) { /* 两个来源都失败时下面统一提示 */ }
        }
        if (!text) {
            showToast('最近没有可上屏的答疑或 chat 回答', true);
            return;
        }
        if (previousEdit !== graphicEditRevision) return;
        $('graphicText').value = text.slice(0, 6000);
        $('graphicTitle').value = title;
        graphicCitations = citations;
        markGraphicEdited();
        renderGraphic();
        showToast('已抓取' + source + (capped ? ' · 完整回答，朗读已截断' : '')
            + ' · 检查后点「预览资料」');
    }

    let draftDeckId=null, draftDeckPage=0;
    function deckLiveAllowed() {
        return canWrite() && !pendingAction && stageFresh()
            && ['avatar_live','lower_third'].includes(state?.program?.scene);
    }
    function renderDeckControls() {
        if (!$('onAirDeckTools') || !window.KunyuDecks) return;
        const live = graphicProgram(), preview = graphicPreviewObj(), ok = deckLiveAllowed();
        const on = live?.kind === 'deck', ready = preview?.kind === 'deck';
        for (const [id,item,visible] of [['liveSlideMonitor',live,on && ['avatar_live','lower_third'].includes(state?.program?.scene)],['previewSlideMonitor',preview,ready]]) {
            const img=$(id);
            img.hidden = !visible;
            if (visible) {
                const src=KunyuDecks.url(item.id,item.page);
                if(img.getAttribute('src')!==src) img.src=src;
                img.alt=item.title+' · '+item.page+' / '+item.pages;
            }
        }
        $('onAirDeckTools').hidden=!on;
        setText('deckPageNum',on?'正在播出：'+live.title+' · '+live.page+' / '+live.pages:'');
        setDisabled('deckPrev',!ok || !on || live.page<=1);
        setDisabled('deckNext',!ok || !on || live.page>=live.pages);
        setDisabled('deckBack',!ok || !on || !state?.graphic?.previous_deck);
        setDisabled('deckOff',!ok || !on);
        setDisabled('takeDeck',!ready || !ok || preview.id!==draftDeckId || preview.page!==draftDeckPage || (live?.id===preview?.id && live?.page===preview?.page));
        setText('deckReadyNote',ready?'待播：'+preview.title+' · 第 '+preview.page+' 页':'请将选定页应用到待播。');
    }
    function buildDeckRows(){
        if (!window.KunyuDecks) return;
        const rows=$('deckCueRows'), body=$('cueDeckBody');
        const cues=KunyuDecks.libraryCues();
        for(const cue of cues){
            const row=document.createElement('button');
            row.type='button';row.className='deck-cue';row.textContent=cue.title;row.dataset.cue=cue.id;
            row.setAttribute('aria-expanded','false');row.setAttribute('aria-controls',body.id);
            rows.append(row);
            row.onclick=()=>{
                const expand=row.getAttribute('aria-expanded')!=='true';
                for(const other of rows.querySelectorAll('.deck-cue'))other.setAttribute('aria-expanded','false');
                body.hidden=!expand;
                if(!expand){KunyuDecks.unmount();return}
                row.after(body);row.setAttribute('aria-expanded','true');
                draftDeckId=null;draftDeckPage=0;
                KunyuDecks.mount({list:$('liveDeckLibrary'),editor:$('liveDeckEditor'),title:$('liveDeckTitle'),
                    apply:$('prepareDeck'),actions:$('deckDraft'),cues:[cue],cueId:cue.id,inline:true,
                    changed:(d,page)=>{draftDeckId=d.id;draftDeckPage=page;renderDeckControls()},stage:d=>{
                        if(!canWrite()||pendingAction)return showToast('请先接管播控，再准备待播页',true);
                        runShowCommand('graphic_preview',{id:d.id,kind:'deck',source:'slides',layout:'full',page:d.page,pages:d.pages,
                            title:[d.speaker,d.title].filter(Boolean).join(' · '),text:d.title},'文稿已到待播');
                    }});
                renderDeckControls();
            };
        }
    }
    function openSlideLibrary(){
        const row=$('deckCueRows').querySelector('[aria-expanded="true"]')||Array.from($('deckCueRows').children).find(row=>KunyuDecks.countForCue(row.dataset.cue))||$('deckCueRows').firstElementChild;
        if(!row)return;
        if(row.getAttribute('aria-expanded')!=='true')row.click();
        row.focus();row.scrollIntoView({block:'nearest'});
    }
    function renderGraphic() {
        renderDeckControls();
        const source = $('btnGraphicSource');
        if (!source) return;
        const program = graphicProgram();
        const preview = graphicPreviewObj();
        const applied = !!program && stageFresh() && programSynced();
        const layerVisible = ['avatar_live', 'lower_third'].includes(state?.program?.scene);
        source.dataset.program = String(applied && layerVisible);
        source.setAttribute('aria-pressed', String(!!preview));
        const pageTarget = graphicPageTarget();
        const target = pageTarget ? pageTarget.item : null;
        const page = target ? Number(target.page) || 1 : 1;
        const pages = target ? Math.max(1, Number(target.pages) || 1) : 1;
        setText('graphicPageLabel', pageTarget
            ? (pageTarget.name === 'program' ? '播出 ' : '待播 ') + page + ' / ' + pages
            : '—');
        const writable = canWrite() && !pendingAction && !graphicSaving;
        setDisabled('btnGraphicGrab', !writable);
        setDisabled('btnGraphicPreview', !writable);
        setDisabled('btnGraphicTake', !writable || !stageOnline() || graphicDirty || !preview
            || (!!program && program.id === preview.id && program.page === preview.page));
        setDisabled('btnGraphicClear', !writable || (!program && !preview));
        setDisabled('btnGraphicPrev', !writable || !target || page <= 1);
        setDisabled('btnGraphicNext', !writable || !target || page >= pages);
        let text = '先点「预览资料」核对，再点「确认上屏」给观众看。';
        let tone = 'muted';
        if (graphicDirty) {
            text = canWrite() ? '这是草稿，尚未上屏。下一步点「预览资料」。' : '这是本机草稿，尚未上屏。需要上屏时，请先接管播控。';
            tone = 'warn';
        } else if (program) {
            // The control-plane target and the stage receipt are different. PVW may also
            // be paging a different graphic: the PGM description must use its own page.
            const receipt = !controlReady() ? '舞台状态待核实'
                : !stageOnline() ? '舞台离线，尚不能确认'
                : !stageFresh() ? '舞台状态过期，尚不能确认'
                : !applied ? '等待舞台确认' : '舞台已应用';
            text = receipt + ' · 节目资料：' + (program.title || '屏幕资料')
                + ' · 第 ' + (Number(program.page) || 1) + '/' + (Number(program.pages) || 1) + ' 页'
                + (applied && !layerVisible ? '（当前场景不显示图形）' : '');
            tone = applied && layerVisible ? 'ok' : 'warn';
        } else if (preview) {
            text = '预览就绪：' + (preview.title || '屏幕资料')
                + ' · 第 ' + page + '/' + pages + ' 页';
            tone = 'muted';
        }
        signal('graphicStatus', text, tone);
        if (!graphicDirty) syncGraphicForm(false);
    }


    function renderCut() {
        const enabled = canWrite() && !pendingAction;
        const safe = !!state && state.program?.scene === 'holding' && !!state.audio?.muted && !captionsVisible();
        const prev = rollbackPrev();
        let hint = '第 1 步 · 点顶栏「接管播控」开始';
        if (authError) hint = '控制令牌无效 · 点「设置」填写后再接管';
        else if (!controlReady()) hint = '播控服务连接中 · 连接恢复后再操作';
        else if (safe) hint = '安全画面中 · 先点「恢复直播」';
        else if (ftbActive) hint = '黑场中 · 声音不变，点「解除黑场」恢复画面';
        else if (!canWrite()) hint = otherLease() ? '第 1 步 · 点顶栏「接管控制」取得控制' : '第 1 步 · 点顶栏「接管播控」开始';
        else if (formDirty) hint = '第 3 步 · 在文案面板点「应用到预览」';
        else if (!stageOnline()) hint = previewDiffers() ? '预览已就绪 · 舞台离线，恢复后点「确认上屏」' : '舞台离线 · 可先选择待播素材';
        else if (!previewDiffers()) hint = '第 2 步 · 从「待播素材」选择待播画面';
        else hint = ordinaryView() ? '第 4 步 · 核对待播后点「确认上屏」' : '第 4 步 · 点「确认上屏」（Shift+Enter）';
        let block = '';
        if (pendingAction) block = '等待当前操作完成';
        else if (!controlReady()) block = '检查控制台连接';
        else if (!enabled) block = '先接管播控';
        else if (safe) block = '安全画面中，先恢复直播';
        else if (ftbActive) block = '黑场中，请先解除黑场';
        else if (!stageOnline()) block = '舞台离线，恢复后才能上屏';
        else if (ordinaryView() && !stageFresh()) block = '舞台状态过期，请先核对现场';
        else if (formDirty) block = '先应用草稿到预览';
        else if (!previewDiffers()) block = '先从「待播素材」选择待播画面';
        setDisabled('btnTake', !enabled || safe || ftbActive || !stageOnline() || (ordinaryView() && !stageFresh()) || formDirty || !previewDiffers());
        setDisabled('btnRollback', !enabled || safe || ftbActive || !stageOnline() || !prev);
        setDisabled('btnFtb', !enabled || safe);
        setDisabled('btnPanic', !enabled);
        setDisabled('btnRecover', !enabled);
        $('btnPanic').title = enabled ? '长按切到安全画面，同时静音并关闭字幕' : '先接管播控才能紧急遮断';
        $('btnRecover').title = enabled ? '恢复数字人直播、声音和字幕' : '先接管播控才能恢复直播';
        if ($('commandStatus')) $('commandStatus').dataset.idle = String(!pendingAction && !commandResult);
        renderTakeHint(block);
        setText('ftbLabel', ftbActive ? '解除黑场' : '黑场');
        $('btnFtb').classList.toggle('is-active', ftbActive);
        $('btnFtb').setAttribute('aria-pressed', String(ftbActive));
        $('btnRollback').title = prev ? '回切到' + sceneLabel(prev.scene) : '暂无上一画面';
        $('btnTake').dataset.block = block;
        setText('programHint', ordinaryView() ? hint : block);

        renderDirectorTask();
        signal('commandStatus', pendingAction ? '执行中 · ' + ACTION_LABELS[pendingAction] : commandResult?.text || '节目切换',
            pendingAction ? 'muted' : commandResult?.tone || 'muted');
    }

    function renderPlayout() {
        const available = canWrite() && !pendingAction;
        const online = stageOnline();
        const active = available && online;
        const avatar = avatarInfo();
        const connected = avatar.conn === 'connected';
        const connecting = avatar.conn === 'connecting';
        const recording = !!avatar.recording;
        const muted = !!state?.audio?.muted;
        const bigscreen = !!state?.display?.bigscreen;
        const captions = captionsVisible();
        const soundLabel = !programSynced() ? '待确认' : muted ? '已静音' : '未静音';
        const presented = connected && stageFresh() && avatar.video?.presented === true && !avatar.stalled;
        const connLabel = connected && avatar.stalled ? '画面停滞'
            : connected && !presented ? '已接流 · 等待首帧'
            : presented ? (avatar.speaking ? '发言中' : '已出画 · 待机')
            : connecting ? '连接中' : avatar.conn === 'error' ? '连接异常' : '未连接';
        signal('avatarStatus', online ? connLabel : '—', online ? connecting || (connected && !presented) ? 'warn' : presented ? 'ok' : 'muted' : 'muted');
        signal('stateAudio', online ? soundLabel : '—', online ? !programSynced() || muted ? 'warn' : 'ok' : 'muted');
        const captionConfirmed = online && programSynced();
        signal('stateCaptions', !online ? '等待舞台' : !captionConfirmed ? '待确认' : captions ? '已开启' : '已关闭',
            !online ? 'muted' : !captionConfirmed ? 'warn' : captions ? 'ok' : 'muted');
        signal('stateBigscreen', online ? bigscreen ? '大屏中' : '常规画面' : '—', online && bigscreen ? 'ok' : 'muted');
        signal('stateRecording', online ? recording ? '录制中' : '未录制' : '—', online && recording ? 'bad' : 'muted');
        setText('stageHint', !online ? '等待舞台上线' : canWrite() ? '' : '只读监看');
        setText('btnStageToggle', connecting ? '取消连接' : connected ? '断开画面' : '连接画面');
        setText('btnAudioToggle', muted ? '恢复声音' : '静音');
        setText('btnCaptionsToggle', state ? (captions ? '开' : '关') : '—');
        $('btnCaptionsToggle').setAttribute('aria-checked', String(!!state && captions));
        $('captionScope').value = captionScope();
        setText('btnBigToggle', bigscreen ? '退出大屏' : '进入大屏');
        setText('btnRecToggle', recording ? '停止录制' : '开始录制');
        setDisabled('btnStageToggle', !active);
        setDisabled('btnStageReconnect', !active || connecting);
        setDisabled('btnAudioToggle', !active);
        setDisabled('btnCaptionsToggle', !active);
        setDisabled('captionScope', !active);
        setDisabled('btnBigToggle', !active);
        setDisabled('btnRecToggle', !active || (!connected && !recording));
        setDisabled('btnDownload', !avatar.sessionid || recording);
        const frame = state?.stage?.frame;
        let syncText = '等待舞台同步';
        if (online) {
            if (!connected) syncText = '数字人未连接';
            else if (avatar.speaking) syncText = frame?.available ? '距上次发言画面更新 ' + fmtAge(frame.age_sec) : '等待发言画面回传';
            else syncText = '数字人待机' + (frame?.available ? ' · 末帧 ' + fmtAge(frame.age_sec) + '前' : '');
            syncText += ' · 版本 ' + state.revision;
        }
        setText('stageSync', syncText);
        const holding = state?.program?.scene === 'holding' && muted && !captions;
        $('safetyState').hidden = !holding;
        signal('safetyState', '安全画面', 'warn');
        setDisabled('btnPanic', !available || holding);
        setDisabled('btnRecover', !active || (state.program?.scene === 'avatar_live' && !muted && captions));
        const speechReady = active && hasStageSession();
        setDisabled('btnVoice', !available);
        const speechBlock = speechSendBlock();
        setText('sayHint', speechBlock || (muted ? '注意：舞台声音已静音。' : ''));
        setDisabled('btnSay', !!speechBlock);
        setDisabled('btnSayInterrupt', !speechReady);
        setDisabled('btnAudioUpload', !speechReady || uploadBusy);
    }

    function preflightView() {
        const checks = preflight?.checks || [];
        const critical = checks.filter((check) => !check.ok && check.critical);
        const warnings = checks.filter((check) => !check.ok && !check.critical);
        return {checks, critical, warnings, status: checks.length && !critical.length && preflight?.status === 'GO' ? 'GO' : 'NO-GO'};
    }

    // Translate known service fields at the display boundary (never change protocol values).
    function checkCopy(check) {
        const detail = String(check.detail || '');
        if (check.id === 'avatar') {
            const state = detail.match(/^媒体连接 (\w+)$/)?.[1];
            const labels = {idle: '未连接', connecting: '连接中', connected: '已连接', disconnected: '已断开', error: '连接异常'};
            if (state) return ['数字人画面', labels[state] || '连接状态待核实'];
        }
        if (check.id === 'stage') return ['舞台连接', detail.replace('舞台 WS 已注册', '舞台连接已建立').replace('控制面', '播控服务')];
        if (check.id === 'frame') return ['舞台回传', detail.replace(/(\d)s 前$/, '$1 秒前')];
        if (check.id === 'lease') return ['播控权限', detail.replace('当前无人持有租约', '当前无人控制').replace(/ 持有租约$/, ' 正在控制')];
        if (check.id === 'audio') return ['舞台声音', detail === '声音输出正常' ? '未静音；外放仍需现场核对' : detail];
        return [check.label || '其他检查', detail];
    }

    function renderPreflight() {
        const {checks, status, critical, warnings} = preflightView();
        setText('preflightStatus', !checks.length ? '等待预检' : status === 'GO' ? '通过' : '未通过');
        $('preflightStatus').className = 'preflight-status ' + (!checks.length ? 'is-unknown' : status === 'GO' ? 'is-go' : '');
        setText('preflightSummary', !checks.length ? '等待预检数据' : critical.length ? '待处理 · ' + critical.map((check) => checkCopy(check)[0]).join('、')
            : warnings.length ? '关键项通过 · ' + warnings.length + ' 项提示' : status === 'GO' ? '全部检查通过' : '等待关键项确认');
        $('preflightChecks').innerHTML = checks.map((check) => {
            const [label, detail] = checkCopy(check);
            const cls = check.ok ? 'is-ok' : check.critical ? 'is-bad' : 'is-warn';
            return '<div class="check-row ' + cls + '"><span class="check-dot"></span><div class="check-main">'
                + '<div class="check-label">' + escapeHtml(label) + '</div>'
                + '<div class="check-detail">' + escapeHtml(detail) + '</div></div>'
                + '<span class="check-critical' + (check.critical ? '' : ' optional') + '">'
                + (check.ok ? '通过' : check.critical ? '关键项' : '提示') + '</span></div>';
        }).join('');
    }

    function renderMeeting() {
        const meeting = state?.meeting || {};
        const labels = {discussing: '讨论中', closing: '收尾中', idle: '待启动', closed: '已结束'};
        const stateText = meeting.running ? labels[meeting.state] || '进行中' : '未运行';
        const itemText = meeting.item_title || '—';
        const remainText = meeting.remaining_sec == null ? '—' : fmtRemain(meeting.remaining_sec);
        setText('meetingState', stateText);
        setText('meetingItem', itemText);
        setText('meetingRemain', remainText);
        setText('meetingChipState', stateText);
        setText('meetingChipItem', itemText);
        setText('meetingChipRemain', remainText);
        const chip = $('meetingChipState');
        if (chip) chip.dataset.tone = !meeting.running ? 'muted' : meeting.state === 'closing' ? 'warn' : 'ok';
    }

    // 显式状态类：让 CSS 不依赖 :has()，也便于跨状态动效与可访问性。
    function renderVisualState() {
        const body = document.body;
        const set = (key, value) => {
            if (body.dataset[key] !== value) body.dataset[key] = value;
        };
        set('stage', stageOnline() ? 'online' : 'offline');
        set('onAir', programSynced() ? 'true' : 'false');
        set('recording', avatarInfo().recording ? 'true' : 'false');
        const writable = canWrite();
        const safe = $('safetyState') && !$('safetyState').hidden;
        const canTake = writable && !formDirty && !safe && !ftbActive && stageOnline() && previewDiffers();
        set('control', writable ? 'own' : otherLease() ? 'other' : 'readonly');
        set('transition', writable && formDirty ? 'draft' : canTake ? 'armed' : 'idle');
        set('meeting', state?.meeting?.running ? 'running' : 'idle');
        set('ftb', ftbActive ? 'true' : 'false');
        set('panic', safe ? 'true' : 'false');
        set('muted', state?.audio?.muted ? 'true' : 'false');
    }

    function renderS1() {
        const safe = $('safetyState') && !$('safetyState').hidden;
        const stage = stageOnline();
        const applied = stage && programSynced();
        const mode = !stage ? '未连接' : !applied ? '待舞台确认' : safe ? '安全画面' : ftbActive ? '黑场' : '舞台已应用';
        setText('studioOnAirMode', mode);
        const lamp = $('studioOnAir');
        if (lamp) lamp.dataset.mode = safe ? 'safe' : ftbActive ? 'ftb' : applied ? 'onair' : 'standby';
        const pgmHud = $('studioPgmLive');
        if (pgmHud) {
            pgmHud.textContent = mode;
            pgmHud.dataset.tone = safe || ftbActive ? 'bad' : applied ? 'ok' : 'muted';
        }
        const railLive = $('studioRailLive');
        if (railLive) {
            railLive.dataset.tone = !stage ? 'bad' : stageFresh() ? 'ok' : 'warn';
            setText('studioRailLiveText', !stage ? '离线' : stageFresh() ? '舞台在线' : '心跳过期');
        }
        setText('footStatusText', stage ? '舞台在线' : '舞台离线');
        if ($('footStatus')) $('footStatus').dataset.tone = stage ? 'ok' : 'bad';
        setText('monitorLock', !stage ? '未连接' : programSynced() ? '舞台已应用' : '等待回执');
        if ($('monitorLock')) $('monitorLock').dataset.tone = programSynced() ? 'ok' : 'muted';
        setText('studioPgmCover', safe ? '安全画面' : '黑场');
        setText('studioRev', String(state?.revision ?? 0));
        const revChip = $('studioRevChip');
        if (revChip) revChip.innerHTML = '<i></i>版本 ' + (state?.revision ?? 0);
        setText('studioArmed', formDirty ? '草稿' : safe || ftbActive || !stage ? '暂不可上屏'
            : !state?.preview ? '等待预览' : previewDiffers() ? '可核对' : '与播出相同');
        const frame = state?.stage?.frame;
        const ageValue = frame && Number.isFinite(Number(frame.age_sec)) ? Number(frame.age_sec) : null;
        const ageText = ageValue == null ? '—' : fmtAge(ageValue);
        setText('studioFrameAge', stage ? ageText : '—');
        setText('studioTraceAge', stage ? ageText : '—');
        const avatar = avatarInfo();
        const resolution = avatarResolution();
        const frameRes = frame?.width && frame?.height ? frame.width + '×' + frame.height : '';
        const pgmRes = stage ? (avatar.conn === 'connected' && resolution ? resolution : frameRes || '无回传') : '未连接';
        setText('studioPgmRes', pgmRes);
        setText('studioPvwRes', stage ? (frameRes || resolution || '无回传') : '未连接');
        setText('studioStageState', stage ? '在线' : '离线');
        if ($('studioStageState')) $('studioStageState').dataset.tone = stage ? 'ok' : 'bad';
        const lagging = stage && ageValue != null && ageValue > 1.5;
        const hasFrame = !!(stage && frame?.available);
        const signalText = !stage ? '未连接' : !hasFrame ? '无回传' : lagging ? '回传更新慢' : '有画面回传';
        setText('studioBaySignalText', signalText);
        if ($('studioBaySignal')) $('studioBaySignal').dataset.tone = !stage ? 'bad' : !hasFrame || lagging ? 'warn' : 'ok';
        const traceState = !stage ? '离线' : !applied ? '等待回执' : safe ? '安全画面' : ftbActive ? '黑场' : signalText;
        setText('studioTraceStateText', traceState);
        if ($('studioTraceState')) $('studioTraceState').dataset.tone = !stage ? 'bad' : safe || lagging || !hasFrame || !applied ? 'warn' : 'ok';
        renderTraceBars(ageValue);
        if ($('btnPanic')) $('btnPanic').hidden = safe;
        if ($('btnRecover')) $('btnRecover').hidden = !safe;
        if ($('safetyState')) $('safetyState').dataset.tone = 'warn';
        const meterText = state?.audio?.muted ? '已静音' : '无电平数据';
        setText('studioDb', meterText);
        document.body.dataset.meter = 'none';
        if ($('studioRec')) $('studioRec').hidden = !avatar.recording || !stage;
    }

    function renderMonitor() {
        $('monitorToggle').checked = monitor.enabled;
        setDisabled('monitorToggle', !stageOnline() && !monitor.enabled);
        $('monitorInfo').hidden = !monitor.enabled && !monitor.error;
        const connected = monitor.ws?.readyState === WebSocket.OPEN;
        setText('monitorStatus', monitor.error || (connected ? (monitor.chunks ? '监听中' : '等待节目音频') : '正在连接节目音频'));
        $('monitorStatus').classList.toggle('is-error', !!monitor.error);
    }

    function renderAll() {
        renderControl();
        renderScenes();
        renderCueControls();
        renderCut();
        renderPlayout();
        renderGraphic();
        renderMeeting();
        renderMonitor();
        renderPreflight();
        renderAudit();
        renderBanner();
        renderVisualState();
        renderS1();
    }
    // 命令成功后以后端返回的全量状态为准；失败时补拉一次，防止 stale revision。
    async function runShowCommand(action, args = {}, label = '', options = {}) {
        if (showMissing || (options.mutation !== false && !canWrite()) || pendingAction) return null;
        pendingAction = action;
        commandResult = null;
        if (action !== 'lease_release') focusPrimary(action);
        renderAll();
        const started = Date.now();
        try {
            const payload = await api('/api/show/command', {
                method: 'POST', headers: {'Content-Type': 'application/json'}, timeout: 12000,
                body: JSON.stringify({
                    command_id: newCommandId(),
                    actor,
                    action,
                    args,
                    ...(action === 'lease_renew' || action === 'lease_release' ? {lease_id: leaseId} : {}),
                    ...(options.leaseAction ? {} : {lease_id: leaseId, expected_revision: state?.revision}),
                }),
            });
            const data = payload.data || {};
            if (data.state) setState(data.state);
            if (action === 'lease_acquire' || action === 'lease_takeover') {
                leaseId = data.lease_id || '';
                rememberLease(leaseId);
                leaseNoticeShown = false;
            }
            if (action === 'lease_release') {
                leaseId = '';
                rememberLease('');
            }
            if (action === 'preview_set') {
                formDirty = false;
                editorOpen = false;
                sourceDrafts = {};
                lastPreviewSig = '';
                syncPreviewForm();
                closeDrawer();
            }
            commandResult = describeResult(action, data, started);
            renderAll();
            const verifyStage = Object.prototype.hasOwnProperty.call(STAGE_CONFIRMED, action);
            if (verifyStage) {
                if (!options.silent) showToast('命令已提交，等待舞台确认');
                // A successful HTTP response confirms control-plane state, not stage output.
                if (Number.isInteger(data.revision)) awaitConfirm(action, data.revision);
            } else if (!options.silent) {
                showToast(label + (commandResult.note ? ' · ' + commandResult.note : ''), commandResult.tone === 'bad');
            }
            refreshAuditSoon();
            if (!data.state || action === 'preview_set' || action === 'graphic_preview') refreshState();
            return data;
        } catch (err) {
            if (err.name === 'AbortError') showToast('请求超时，正在核对播控服务状态', true);
            else if (err.status === 401) {
                authError = true;
                showToast('控制令牌无效或缺失，请在设置中填写', true);
                renderAll();
            } else if (err.status === 404 || err.status === 405) {
                showMissing = true;
                showToast('播控服务尚未加载，页面会在后台重连', true);
                renderAll();
            } else if (err.code === 'lease_held' || err.code === 'lease_changed') {
                if (err.payload?.data?.state) setState(err.payload.data.state);
                else refreshState();
                if (err.code === 'lease_held') showToast('控制权刚被其他编导接管，请重新确认', true);
                else showToast('控制人已变化，请重新确认后再操作', true);
            } else if (err.code === 'lease_required') {
                leaseId = '';
                showToast('控制权已失效，请重新接管', true);
                refreshState();
            } else if (err.status === 409) {
                if (err.payload?.data?.state) setState(err.payload.data.state);
                showToast('节目状态刚刚更新，已同步，请再确认', true);
            } else if (err.code === 'confirm_required') {
                showToast('这项切换需要确认', true);
            } else {
                showToast(ACTION_LABELS[action] + '失败：' + err.message, true);
            }
            if (options.leaseAction) leaseId = '';
            return null;
        } finally {
            pendingAction = '';
            renderAll();
        }
    }

    function describeResult(action, data, started) {
        const ack = data.ack || {};
        const effect = Number(ack.effect_ms);
        const elapsed = Math.round(effect >= 0 && Number.isFinite(effect) ? effect : Date.now() - started);
        const prefix = ACTION_LABELS[action] || action;
        const applied = data.state?.stage?.applied_revision;
        const sceneAction = Object.prototype.hasOwnProperty.call(STAGE_CONFIRMED, action);
        if ((action === 'avatar_start' || action === 'avatar_reconnect') && ack.acked && !ack.error) {
            return {text: prefix + ' · 命令已送达，请看画面状态', tone: 'muted', note: elapsed + 'ms'};
        }
        if (data.duplicate && !sceneAction) return {text: prefix + ' · 已确认', tone: 'ok', note: elapsed + 'ms'};
        if (data.degraded || ack.stage_online === false) return {text: prefix + ' · 已写入，切换待舞台确认', tone: 'warn', note: elapsed + 'ms'};
        if (sceneAction && (!Number.isInteger(data.revision) || data.revision < 0 || applied !== data.revision)) {
            return {text: prefix + ' · 已下发，等待舞台应用', tone: 'ok', note: elapsed + 'ms'};
        }
        if (ack.delivered && !ack.acked) return {text: prefix + ' · 已送达舞台', tone: 'ok', note: elapsed + 'ms'};
        if (ack.error) return {text: prefix + ' · 舞台未确认', tone: 'warn', note: elapsed + 'ms'};
        return {text: prefix + ' · 已确认', tone: 'ok', note: elapsed + 'ms'};
    }

    function flashTake() {
        document.body.classList.remove('take-flash');
        void document.body.offsetWidth;
        document.body.classList.add('take-flash');
        clearTimeout(takeFlashTimer);
        takeFlashTimer = setTimeout(() => document.body.classList.remove('take-flash'), 760);
    }

    async function awaitConfirm(action, revision) {
        for (let attempt = 0; attempt < 16 && (pendingAction === '' || pendingAction === action); attempt += 1) {
            await new Promise((resolve) => setTimeout(resolve, attempt < 4 ? 250 : 500));
            await refreshState();
            // A newer cue may skip this one. Do not attribute its ACK to the old cue.
            if (state?.revision > revision) return;
            if (programSynced() && state?.revision === revision) {
                commandResult = {text: '舞台已应用 · 确认完成', tone: 'ok'};
                if (action === 'take' || action === 'graphic_take') flashTake();
                renderCut();
                return showToast(STAGE_CONFIRMED[action] + ' · 舞台已确认');
            }
        }
        if (state?.stage?.online) showToast((ACTION_LABELS[action] || '操作') + '已下发，舞台确认较慢', true);
    }

    function focusPrimary(action) {
        if (action === 'preview_set') $('previewStatus').scrollIntoView({block: 'nearest', behavior: 'smooth'});
        if (action === 'take') $('programSync').scrollIntoView({block: 'nearest', behavior: 'smooth'});
    }

    function confirmAction({title, text, label = '确认'}) {
        if (confirmation.open) return Promise.resolve(null);
        const bound = {leaseId, actor};
        setText('confirmHeading', title);
        setText('confirmText', text);
        setText('btnConfirm', label);
        return KunyuDialog.decide(confirmation).then(accepted => accepted ? bound : null);
    }

    async function releaseControl() {
        if (!ownLease() || pendingAction) return;
        if (formDirty) {
            showToast('请先应用或还原待播草稿，再交还控制', true);
            return;
        }
        const current = {leaseId, actor};
        const result = await confirmAction({
            title: '交还播控',
            text: '交还后本页立即变为只读，其他编导可以接管播控。',
            label: '交还控制',
        });
        if (!result) return;
        if (result.leaseId !== leaseId || result.actor !== actor) {
            showToast('控制权已变化，请重新确认', true);
            return;
        }
        await runShowCommand('lease_release', {}, '已交还播控', {leaseAction: true});
    }

    async function takeoverControl() {
        if (authError) return openSettings();
        if (!controlReady() || pendingAction) return;
        const target = leaseActive();
        if (target) {
            const current = {leaseId: target.id, actor: target.actor};
            const result = await confirmAction({
                title: '接管播控',
                text: '当前由「' + (target.actor || '另一位编导') + '」控制。接管后对方将立即变为只读。',
                label: '接管播控',
            });
            if (!result) return;
            if (leaseActive()?.id !== current.leaseId) {
                showToast('控制权刚刚变化，请重新确认', true);
                return;
            }
            await runShowCommand('lease_takeover', {expected_lease_id: target.id}, '已接管播控',
                {leaseAction: true, mutation: false});
            return;
        }
        await runShowCommand('lease_acquire', {ttl_sec: LEASE_TTL_SEC}, '已接管播控',
            {leaseAction: true, mutation: false});
    }

    function renewControl() {
        // 不再跳过 visibilityState=hidden：编导台常被放在后台/被舞台页遮挡，
        // 跳过后 TTL 一到就丢控制权。TTL 300 秒足以覆盖后台定时器节流。
        if (!canWrite() || renewing || pendingAction) return;
        renewing = true;
        api('/api/show/command', {
            method: 'POST', headers: {'Content-Type': 'application/json'}, timeout: 6000,
            body: JSON.stringify({command_id: newCommandId(), actor, action: 'lease_renew', args: {ttl_sec: LEASE_TTL_SEC}, lease_id: leaseId}),
        }).then((payload) => {
            rememberLease(leaseId);
            if (payload?.data?.state) setState(payload.data.state);
        }).catch((err) => {
            if (err.code === 'lease_required' || err.status === 403) {
                leaseId = '';
                renderAll();
                autoLease(true).then((ok) => {
                    if (!ok) showToast('控制权已失效，请重新接管', true);
                });
            }
        }).finally(() => { renewing = false; });
    }

    function releaseOnUnload() {
        if (!leaseId || !actor) return;
        try {
            fetch('/api/show/command', {
                method: 'POST', keepalive: true,
                headers: {'Content-Type': 'application/json', ...(token ? {'X-Control-Token': token} : {})},
                body: JSON.stringify({command_id: newCommandId(), actor, action: 'lease_release', lease_id: leaseId}),
            }).catch(() => {});
        } catch (err) { /* 页面正在卸载 */ }
    }

    // 设置与快捷操作
    function openSettings() {
        $('leaseActor').value = actor;
        $('settingsToken').value = '';
        $('clearToken').checked = false;
        $('clearTokenRow').hidden = !token;
        renderControl();
        settings.showModal();
        $('leaseActor').focus();
        $('leaseActor').select();
    }

    function saveSettings() {
        const name = $('leaseActor').value.trim();
        if (!name) {
            $('leaseActor').focus();
            return;
        }
        if (leaseId && name !== actor) {
            showToast('请先交还控制，再修改编导名称', true);
            $('leaseActor').focus();
            return;
        }
        actor = name.slice(0, 32);
        store(ACTOR_KEY, actor);
        if ($('clearToken').checked) {
            token = '';
            store(TOKEN_KEY, '');
        } else if ($('settingsToken').value.trim()) {
            token = $('settingsToken').value.trim();
            store(TOKEN_KEY, token);
        }
        authError = false;
        settings.close();
        toast('设置已保存');
        fetchState();
        renderAll();
    }

    function toast(message) {
        showToast(message);
    }

    function speechSendBlock() {
        if (!stageOnline()) return '请先在投屏电脑打开舞台页。';
        if (!canWrite()) return '当前为只读，接管播控后才能播报。';
        if (!hasStageSession()) return '请先在投屏电脑连接数字人画面。';
        // 安全前置条件与工作区无关：专家台也不能在状态过期或紧急遮断中开口播。
        if (!stageFresh()) return '舞台状态过期，等连接恢复后再播报。';
        if (!$('safetyState').hidden) return '紧急遮断中，恢复直播后再播报。';
        return pendingAction || uploadBusy ? '请等待当前操作完成。' : '';
    }

    function sendSay() {
        if (speechSendBlock()) return;
        const text = $('sayText').value.trim();
        if (!text) {
            $('sayText').focus();
            showToast('请先输入要播报的内容', true);
            return;
        }
        return runShowCommand('say_text', {
            text, type: $('sayType').value, interrupt: $('sayInterrupt').checked,
        }, $('sayInterrupt').checked ? '已打断并发送播报' : '播报已发送');
    }

    function interruptSay() {
        return canWrite() && runShowCommand('interrupt', {}, '已打断当前播报');
    }

    async function uploadAudio() {
        if (!canWrite() || pendingAction || uploadBusy || !stageOnline() || !hasStageSession()) return;
        const file = $('audioFile').files[0];
        if (!file) {
            showToast('请先选择音频文件', true);
            return;
        }
        uploadBusy = true;
        renderPlayout();
        const form = new FormData();
        form.append('file', file, file.name || 'audio');
        try {
            const payload = await api('/api/show/audio', {
                method: 'POST', timeout: 60000,
                headers: {
                    'X-Show-Actor': actor,
                    'X-Show-Lease': leaseId,
                    'X-Show-Revision': String(state.revision),
                    'X-Show-Command-Id': newCommandId(),
                },
                body: form,
            });
            if (payload.data?.state) setState(payload.data.state);
            $('audioFile').value = '';
            showToast('驱动音频已发送');
            refreshAuditSoon();
        } catch (err) {
            if (err.code === 'lease_required' || err.status === 403) leaseId = '';
            showToast('音频上传失败：' + err.message, true);
            refreshState();
        } finally {
            uploadBusy = false;
            renderAll();
        }
    }
    // 操作记录与轮询
    function auditOutcome(result, bad, warn) {
        if (result === 'denied') return '已拒绝';
        if (bad) return '失败';
        if (warn) return '待确认';
        if (result === 'pending') return '处理中';
        if (result === 'ok') return '已受理';
        return /[\u4e00-\u9fff]/.test(result) ? result : '未确认';
    }
    function renderAudit() {
        const items = (auditItems || []).slice(0, 20);
        const sig = JSON.stringify(items);
        if (sig === lastAuditSig) return;
        lastAuditSig = sig;
        if (!items.length) {
            $('auditList').innerHTML = '<tr><td colspan="7" class="audit-empty">暂无操作记录</td></tr>';
            renderS1Log([]);
            return;
        }
        $('auditList').innerHTML = items.map((row) => {
            const result = row.status || row.result || (row.ok ? 'ok' : '—');
            const bad = /error|deny|denied|fail/.test(String(result));
            const warn = result === 'ok' && row.degraded;
            const effect = row.effect_ms ?? row.ack?.effect_ms;
            return '<tr><td class="mono">' + fmtTime(row.ts || row.at || row.time) + '</td>'
                + '<td>' + escapeHtml(row.actor || '—') + '</td>'
                + '<td>' + escapeHtml(ACTION_LABELS[row.action] || '其他操作') + '</td>'
                + '<td class="mono">' + (row.revision == null ? '—' : row.revision) + '</td>'
                + '<td><span class="audit-result ' + (bad ? 'bad' : warn ? 'warn' : 'ok') + '">' + escapeHtml(auditOutcome(result, bad, warn)) + '</span></td>'
                + '<td>' + (row.degraded ? '待舞台确认' : '—') + '</td>'
                + '<td class="mono">' + (effect == null ? '—' : effect + 'ms') + '</td></tr>';
        }).join('');
        renderS1Log(items);
    }

    function renderS1Log(items) {
        const log = $('studioLog');
        if (!log) return;
        if (!items.length) {
            log.innerHTML = '<div class="log-empty"><span>暂无操作</span></div>';
            return;
        }
        const rows = items.slice(0, 8).reverse();
        log.innerHTML = rows.map((row) => {
            const result = row.status || row.result || (row.ok ? 'ok' : '—');
            const bad = /error|deny|denied|fail/.test(String(result));
            const warn = !bad && row.degraded;
            const effect = row.effect_ms ?? row.ack?.effect_ms;
            const mark = bad ? '×' : warn ? '!' : '✓';
            return '<div class="log-line"><span class="log-time">' + escapeHtml(fmtTime(row.ts || row.at || row.time)) + '</span>'
                + '<span class="log-mark ' + (bad ? 'bad' : warn ? 'warn' : '') + '">' + mark + '</span>'
                + '<span class="log-body"><b>' + escapeHtml(ACTION_LABELS[row.action] || '其他操作') + '</b> · '
                + escapeHtml(auditOutcome(result, bad, warn)) + (effect == null ? '' : ' · ' + effect + 'ms') + '</span></div>';
        }).join('');
        log.scrollTop = log.scrollHeight;
    }

    function renderCommandStats() {
        if (!cmdSamples.length) {
            setText('cmdLatency2', '操作耗时（95%）：—');
            setText('cmdLatency', '—');
            return;
        }
        const sorted = cmdSamples.slice().sort((a, b) => a - b);
        const p95 = sorted[Math.max(0, Math.ceil(sorted.length * .95) - 1)] + ' 毫秒';
        setText('cmdLatency', p95);
        setText('cmdLatency2', '操作耗时（95%）：' + p95);
    }

    async function refreshAudit() {
        if (showMissing) return;
        try {
            const payload = await api('/api/show/audit?limit=20');
            auditItems = Array.isArray(payload.data?.items) ? payload.data.items : [];
            for (const item of auditItems) {
                const effect = item.ack?.effect_ms;
                if (Number.isFinite(effect) && !item.duplicate) {
                    cmdSamples.push(effect);
                    if (cmdSamples.length > 50) cmdSamples.shift();
                }
            }
            setText('auditNote', '最近 ' + auditItems.length + ' 条 · 1.5 秒刷新');
            renderCommandStats();
            renderAudit();
        } catch (err) { /* 状态轮询会提示断线 */ }
    }

    function refreshAuditSoon() {
        clearTimeout(auditSoonTimer);
        auditSoonTimer = setTimeout(refreshAudit, 400);
    }

    const refreshState = () => fetchState();

    async function fetchState() {
        if (stateRequest) return stateRequest;
        const version = stateVersion;
        stateRequest = (async () => {
            try {
                const payload = await api('/api/show/state');
                if (payload?.data) setState(payload.data, version);
            } catch (err) {
                if (err.status === 404 || err.status === 405) {
                    if (!showMissing) {
                        showMissing = true;
                        renderAll();
                    }
                } else if (err.status !== 401) {
                    stateError = err.message;
                    renderBanner();
                }
            } finally {
                stateRequest = null;
            }
        })();
        return stateRequest;
    }

    async function refreshPreflight() {
        if (showMissing) return;
        try {
            const payload = await api('/api/show/preflight');
            if (payload?.data) {
                preflight = payload.data;
                renderPreflight();
                renderControl();
            }
        } catch (err) { /* 状态轮询会提示断线 */ }
    }

    // 回传帧用 CAS 加载；仅舞台已应用 avatar_live（或预览选它）时展示。
    async function refreshFrame() {
        const stage = state?.stage || {};
        const frameInfo = stage.frame || {};
        // 舞台页在后台时回传黑帧，占位帧（2×2）也不能贴到播出窗。
        const frameUsable = !(stage.viewport && stage.viewport.visible === false)
            && !(Number(frameInfo.width) && Number(frameInfo.width) < 64);
        const isShowing = !!frameInfo.available && stageOnline() && frameUsable
            && ((appliedProgram?.scene || state?.program?.scene) === 'avatar_live'
                || $('previewSceneSelect').value === 'avatar_live');
        if (!isShowing || document.visibilityState === 'hidden') return;
        frames: {
            const response = await fetch('/api/show/frame?ts=' + Date.now(), {
                cache: 'no-store', signal: AbortSignal.timeout(1000),
            }).catch(() => null);
            if (!response?.ok) break frames;
            if (!response.headers.get('X-Frame-Ts')) break frames;
            const frameWidth = Number(response.headers.get('X-Frame-Width') || 0);
            if (frameWidth && frameWidth < 64) break frames;
            // 形象切换后服务端还留着上一张脸；等舞台重建会话、发出新帧再用。
            if (Number(response.headers.get('X-Frame-Ts')) <= frameFloorTs) break frames;
            if (avatarSwitchAt && Date.now() - avatarSwitchAt < 20000
                    && (state?.avatar?.sessionid || '') === avatarSwitchSid) break frames;
            const blob = await response.blob();
            const stamp = response.headers.get('X-Frame-Ts') + ':' + response.headers.get('X-Frame-Width');
            if (stamp === frameStamp) break frames;
            const url = URL.createObjectURL(blob);
            const probe = new Image();
            const loaded = await new Promise((resolve) => {
                probe.onload = () => resolve(true);
                probe.onerror = () => resolve(false);
                probe.src = url;
            });
            if (!loaded) {
                URL.revokeObjectURL(url);
                break frames;
            }
            if (stamp === frameStamp) {
                URL.revokeObjectURL(url);
                break frames;
            }
            const previous = frameUrl;
            frameUrl = url;
            frameStamp = stamp;
            frameFloorTs = 0;
            avatarSwitchAt = 0;
            avatarSwitchSid = '';
            if (previous) URL.revokeObjectURL(previous);
            renderScenes();
            return;
        }
        // 待机态没有新帧时保留最后一帧；只有节目离开数字人场景或舞台离线时才隐藏。
    }

    // 换形象后先把旧帧摘掉：新画面要等舞台重建 WebRTC 会话才有。
    function holdFrameForAvatarSwitch() {
        const now = Date.now();
        frameFloorTs = now;
        avatarSwitchAt = now;
        avatarSwitchSid = state?.avatar?.sessionid || '';
        frameStamp = '';
        const previous = frameUrl;
        frameUrl = '';
        if (previous) URL.revokeObjectURL(previous);
        renderScenes();
    }

    // 节目音频监听：共享 16k PCM 用 AudioContext 平滑播放。
    function monitorUrl() {
        return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/api/show/monitor'
            + (token ? '?token=' + encodeURIComponent(token) : '');
    }

    function startMonitor() {
        if (!stageOnline()) {
            showToast('舞台离线，监听不可用', true);
            return false;
        }
        const Audio = window.AudioContext || window.webkitAudioContext;
        if (!Audio) {
            showToast('当前浏览器不支持音频监听', true);
            return false;
        }
        try {
            if (!monitor.ctx || monitor.ctx.state === 'closed') {
                monitor.ctx = new Audio();
                monitor.gain = monitor.ctx.createGain();
                monitor.gain.connect(monitor.ctx.destination);
            }
            monitor.ctx.resume?.().catch(() => {});
        } catch (err) {
            showToast('无法启动音频监听：' + err.message, true);
            return false;
        }
        Object.assign(monitor, {enabled: true, chunks: 0, retries: 0, errors: 0, nextTime: 0, error: ''});
        openMonitorWs();
        renderMonitor();
        return true;
    }

    function openMonitorWs() {
        if (!monitor.enabled) return;
        clearTimeout(monitor.timer);
        let ws;
        try { ws = new WebSocket(monitorUrl()); } catch (err) {
            monitor.error = '无法建立监听：' + err.message;
            monitor.enabled = false;
            renderMonitor();
            return;
        }
        monitor.ws = ws;
        ws.onopen = () => { monitor.retries = 0; renderMonitor(); };
        ws.onmessage = (event) => handleMonitorMessage(event.data);
        ws.onerror = () => { monitor.error = '监听连接异常'; renderMonitor(); };
        ws.onclose = (event) => {
            if (monitor.ws === ws) monitor.ws = null;
            if (event?.code === 4401 || event?.code === 4403) {
                monitor.enabled = false;
                monitor.error = '监听被拒绝：控制令牌无效';
                renderMonitor();
                return;
            }
            if (!monitor.enabled) return renderMonitor();
            if (monitor.retries < 3) {
                monitor.retries += 1;
                monitor.error = '监听断开，重连 ' + monitor.retries + '/3';
                monitor.timer = setTimeout(openMonitorWs, 1500);
            } else {
                monitor.error = '监听已断开';
                monitor.enabled = false;
            }
            renderMonitor();
        };
    }

    function stopMonitor() {
        monitor.enabled = false;
        clearTimeout(monitor.timer);
        clearTimeout(monitor.levelTimer);
        monitor.ws?.close();
        monitor.ws = null;
        monitor.error = '';
        monitor.nextTime = 0;
        $('monitorLevel').style.width = '0%';
        monitor.ctx?.suspend?.().catch(() => {});
        renderMonitor();
    }

    function handleMonitorMessage(raw) {
        let payload;
        try { payload = JSON.parse(raw); } catch (err) { payload = null; }
        if (payload?.type === 'error') {
            monitor.enabled = false;
            monitor.error = '监听错误：' + (payload.message || '服务端拒绝');
            renderMonitor();
            return;
        }
        const pcm = payload?.type === 'audio' ? payload?.data?.pcm || payload?.pcm : '';
        if (pcm) decodePlayPcm(pcm);
    }

    function decodePlayPcm(base64) {
        if (!monitor.ctx || !monitor.enabled) return;
        let binary;
        try { binary = atob(String(base64).replace(/^data:[^,]*,/, '')); } catch (err) { return; }
        if (binary.length < 4) return;
        const samples = Math.floor(binary.length / 2);
        const int16 = new Int16Array(samples);
        let peak = 0;
        for (let i = 0; i < samples; i += 1) {
            let value = binary.charCodeAt(i * 2) | (binary.charCodeAt(i * 2 + 1) << 8);
            if (value >= 0x8000) value -= 0x10000;
            int16[i] = value;
            peak = Math.max(peak, Math.abs(value));
        }
        const buffer = monitor.ctx.createBuffer(1, samples, 16000);
        const channel = buffer.getChannelData(0);
        for (let i = 0; i < samples; i += 1) channel[i] = int16[i] / 32768;
        const source = monitor.ctx.createBufferSource();
        source.buffer = buffer;
        source.connect(monitor.gain || monitor.ctx.destination);
        const now = monitor.ctx.currentTime;
        if (monitor.nextTime < now + .04 || monitor.nextTime > now + .6) monitor.nextTime = now + .12;
        source.start(monitor.nextTime);
        monitor.nextTime += buffer.duration;
        monitor.chunks += 1;
        $('monitorLevel').style.width = Math.min(100, Math.round(peak / 32768 * 160)) + '%';
        clearTimeout(monitor.levelTimer);
        monitor.levelTimer = setTimeout(() => { $('monitorLevel').style.width = '0%'; }, 160);
        if (monitor.chunks === 1 || monitor.chunks % 20 === 0) renderMonitor();
    }

    // 本机语音输入
    function voiceStatus(text, error = false) {
        setText('voiceStatus', text);
        $('voiceStatus').classList.toggle('is-error', error);
    }

    function stopVoiceTracks() {
        voice?.stream?.getTracks().forEach((track) => track.stop());
        voice = null;
        $('btnVoice').classList.remove('is-recording');
        setText('btnVoiceLabel', '语音输入');
    }

    async function startVoice() {
        if (voice) return stopVoice();
        if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
            voiceStatus('麦克风需要 https 或 127.0.0.1 页面', true);
            return;
        }
        try {
            const stream = await navigator.mediaDevices.getUserMedia({audio: {
                channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
            }});
            const chunks = [];
            const mime = MediaRecorder.isTypeSupported?.('audio/webm;codecs=opus') ? 'audio/webm;codecs=opus' : '';
            const recorder = mime ? new MediaRecorder(stream, {mimeType: mime}) : new MediaRecorder(stream);
            voice = {stream, recorder, chunks};
            recorder.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
            recorder.onstop = () => uploadVoice();
            recorder.start();
            $('btnVoice').classList.add('is-recording');
            setText('btnVoiceLabel', '结束识别');
            voiceStatus('正在收音，再点一次结束');
            voice.timer = setTimeout(() => { if (voice) stopVoice(); }, 60000);
        } catch (err) {
            voiceStatus(err.name === 'NotAllowedError' ? '麦克风权限被拒绝' : '打开麦克风失败：' + err.message, true);
        }
    }

    function stopVoice() {
        if (!voice) return;
        clearTimeout(voice.timer);
        try { voice.recorder.stop(); } catch (err) { /* 未开始录音 */ }
        $('btnVoice').classList.remove('is-recording');
        setText('btnVoiceLabel', '语音输入');
        voiceStatus('正在识别…');
    }

    async function uploadVoice() {
        const recorded = voice;
        if (!recorded) return;
        const chunks = recorded.chunks.slice();
        const mime = recorded.recorder.mimeType || 'audio/webm';
        stopVoiceTracks();
        if (!chunks.length) return voiceStatus('没有录到声音', true);
        const form = new FormData();
        form.append('file', new Blob(chunks, {type: mime}), 'voice.webm');
        try {
            const payload = await api('/api/tts/transcribe', {method: 'POST', body: form, timeout: 30000});
            const text = String(payload.data?.text || '').trim();
            if (!text) return voiceStatus('没有识别出文字', true);
            $('sayText').value = text;
            voiceStatus('已识别：' + text.slice(0, 70) + (text.length > 70 ? '…' : ''));
            if ($('voiceAutoSend').checked) sendSay();
        } catch (err) {
            voiceStatus('识别失败：' + err.message, true);
        }
    }

    // ─── 节目设置（形象/音色）：下一次打开或重连画面生效 ─────────────
    // 舞台页不再放这两个选择；形象走 /api/avatar/activate（会中 409），
    // 音色写 /api/programme，舞台建会话时不带 refaudio 时由服务端读这份设置。
    let programme = null;
    let programmeAvatars = [];
    let programmeVoices = {};
    let programmeCoverage = {avatar: '', voices: {}};
    let programmeBusy = false;
    let programmeReadId = 0;

    function programmeStatus(text, error) {
        setText('programmeStatus', text);
        const el = $('programmeStatus');
        if (el) el.classList.toggle('is-error', !!error);
    }

    function renderProgramme() {
        const avatarSel = $('programmeAvatar');
        const voiceSel = $('programmeVoice');
        if (!avatarSel || !voiceSel) return;
        const current = programmeAvatars.find((item) => item.renderable) || null;
        avatarSel.innerHTML = '';
        programmeAvatars.forEach((item) => {
            const opt = document.createElement('option');
            opt.value = item.avatar_id;
            opt.textContent = item.name || item.avatar_id;
            avatarSel.appendChild(opt);
        });
        if (current) avatarSel.value = current.avatar_id;
        if (!avatarSel.options.length) {
            avatarSel.add(new Option('形象列表不可用', ''));
            avatarSel.disabled = true;
        }

        const data = programme || {};
        const defaultVoice = String(data.default_voice || '');
        voiceSel.innerHTML = '';
        voiceSel.add(new Option(defaultVoice ? `服务端默认（${defaultVoice}）` : '服务端默认音色', ''));
        const names = Array.isArray(programmeVoices.voices) ? programmeVoices.voices : [];
        const display = programmeVoices.display_names || {};
        names.forEach((name) => {
            voiceSel.add(new Option(display[name] ? `${display[name]}（${name}）` : name, name));
        });
        const saved = String(data.voice || '');
        if (saved && !names.includes(saved)) {
            voiceSel.add(new Option(`${saved}（不在音色库）`, saved));
        }
        voiceSel.value = saved;
        updateProgrammeVoiceNote();
    }

    // 音色可选 ≠ 音色已就绪：固定话术缓存按 avatar×voice 分目录，未命中的音色
    // 会让开场/推进/收尾等固定句全部退回实时 TTS。
    function updateProgrammeVoiceNote() {
        const note = $('programmeVoiceNote');
        const voiceSel = $('programmeVoice');
        if (!note || !voiceSel) return;
        const base = '音色按会话生效：下一次打开/重连画面才换音色，当前节目保持原音色。';
        const current = programmeAvatars.find((item) => item.renderable) || null;
        const avatar = current ? current.avatar_id : '';
        const voice = voiceSel.value || String((programme || {}).default_voice || '');
        if (!avatar || programmeCoverage.avatar !== avatar) {
            note.textContent = base;
            note.classList.remove('is-error');
            return;
        }
        const cached = Number(programmeCoverage.voices[voice] || 0);
        if (cached > 0) {
            note.textContent = base + ` 固定话术缓存：${cached} 条（${voice}）。`;
            note.classList.remove('is-error');
        } else {
            note.textContent = base + ` 该音色没有固定话术缓存（${voice}）：固定句会走实时 TTS。`;
            note.classList.add('is-error');
        }
    }

    async function loadProgrammeCoverage() {
        const current = programmeAvatars.find((item) => item.renderable) || null;
        programmeCoverage = {avatar: '', voices: {}};
        if (!current) {
            updateProgrammeVoiceNote();
            return;
        }
        try {
            const payload = await api(
                '/api/host/cache-coverage?avatar=' + encodeURIComponent(current.avatar_id),
                {timeout: 8000});
            const data = payload.data || {};
            programmeCoverage = {avatar: String(data.avatar || ''), voices: data.voices || {}};
        } catch (err) {
            programmeCoverage = {avatar: '', voices: {}};
        }
        updateProgrammeVoiceNote();
    }

    async function loadProgramme(options = {}) {
        const readId = ++programmeReadId;
        programme = null;
        setDisabled('btnProgrammeSave', true);
        if (!options.quiet) programmeStatus('正在读取节目设置…');
        try {
            const [progPayload, avatarPayload] = await Promise.all([
                api('/api/programme'),
                api('/api/avatar'),
            ]);
            if (readId !== programmeReadId) return;
            if (typeof progPayload.data?.voice !== 'string') throw new Error('未读到节目音色，请重新打开节目设置');
            let voices = {};
            try {
                const voicePayload = await api('/api/host/voices', {timeout: 20000});
                voices = voicePayload.data || {};
            } catch (err) {
                // 音色库不可达时仍保留已保存的选项。
            }
            if (readId !== programmeReadId) return;
            const avatars = (avatarPayload.data && avatarPayload.data.avatars) || [];
            programmeAvatars = avatars.filter((item) => {
                if (!item || item.status !== 'completed') return false;
                return item.renderable === true
                    || item.avatar_id.startsWith('tpl_')
                    || item.avatar_id === 'wave_stage_man';
            });
            programmeVoices = voices;
            programme = progPayload.data;
            renderProgramme();
            setDisabled('btnProgrammeSave', programmeBusy);
            loadProgrammeCoverage();
            if (!options.quiet) {
                const current = programmeAvatars.find((item) => item.renderable);
                programmeStatus('当前形象：' + (current ? current.name || current.avatar_id : '未知')
                    + '；音色：' + (programme.voice || '服务端默认'));
            }
        } catch (err) {
            if (readId !== programmeReadId) return;
            programme = null;
            programmeStatus('读取失败：' + err.message, true);
        }
    }

    async function saveProgramme() {
        if (programmeBusy || !programme) return;
        const avatarSel = $('programmeAvatar');
        const voiceSel = $('programmeVoice');
        // 未载入选项时 select.value 也是 ""，不能误当作主动恢复默认。
        if (!voiceSel || voiceSel.selectedIndex < 0) return programmeStatus('请先选择音色', true);
        const wantedAvatar = avatarSel ? avatarSel.value : '';
        const wantedVoice = voiceSel.value;
        const currentAvatar = (programmeAvatars.find((item) => item.renderable) || {}).avatar_id || '';
        programmeBusy = true;
        setDisabled('btnProgrammeSave', true);
        try {
            let avatarLabel = '';
            if (wantedAvatar && wantedAvatar !== currentAvatar) {
                programmeStatus('正在切换形象…');
                const payload = await api('/api/avatar/activate', {
                    method: 'POST', headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({avatar_id: wantedAvatar}), timeout: 30000,
                });
                avatarLabel = avatarSel.selectedOptions[0]?.textContent || wantedAvatar;
                // 服务端切换成功后会立即通知舞台重建会话；这里先把旧画面摘掉，
                // 新帧到了自动换上，不用再切标签页。
                holdFrameForAvatarSwitch();
                programmeStatus('形象已切换：' + avatarLabel + '，正在重建画面…');
            }
            const payload = await api('/api/programme', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({voice: wantedVoice, actor}),
            });
            programme = payload.data || {};
            const notes = [];
            if (avatarLabel) notes.push('形象已切换：' + avatarLabel);
            notes.push(wantedVoice ? `已保存音色「${wantedVoice}」` : '已恢复服务端默认音色');
            notes.push(avatarLabel ? '画面重建中，几秒后自动恢复' : '下一次打开/重连画面生效。');
            programmeStatus(notes.join('；'));
            await loadProgramme({quiet: true});
        } catch (err) {
            const conflict = err.status === 409;
            programmeStatus((conflict ? '形象切换被拒绝：' : '保存失败：')
                + (err.message || '未知错误'), true);
        } finally {
            programmeBusy = false;
            setDisabled('btnProgrammeSave', !programme);
        }
    }

    function openProgrammePanel() {
        const voiceSel = $('programmeVoice');
        if (voiceSel && !voiceSel.dataset.coverageBound) {
            voiceSel.dataset.coverageBound = '1';
            voiceSel.addEventListener('change', updateProgrammeVoiceNote);
        }
        openDrawer('programme', '节目设置');
        if (!programmeBusy) loadProgramme();
    }

    function openDrawer(panel, title) {
        if (panel !== 'materials') materialDesk?.leave();
        const drawer = $('consoleDrawer');
        const backdrop = $('drawerBackdrop');
        if (!drawer || !backdrop) return;
        if (drawer.hidden) {
            drawerReturnFocus = document.activeElement;
            if ($('drawerSafety')) {
                cancelPanicHold();
                $('drawerSafety').append($('btnPanic'), $('btnRecover'));
            }
        }
        setText('drawerTitle', title);
        drawer.querySelectorAll('[data-drawer-panel]').forEach((section) => {
            section.hidden = section.dataset.drawerPanel !== panel;
        });
        drawer.hidden = false;
        backdrop.hidden = false;
        drawer.setAttribute('aria-hidden', 'false');
        drawer.querySelectorAll('[data-drawer-jump]').forEach((button) => {
            button.classList.toggle('is-active', button.dataset.drawerJump === panel);
        });
        const input = panel === 'speech' ? $('sayText') : panel === 'graphic' ? $('graphicText') : null;
        (input && !input.disabled ? input : drawer).focus();
        if (panel === 'materials') materialDesk?.open();
    }

    function closeDrawer() {
        materialDesk?.leave();
        const drawer = $('consoleDrawer');
        const backdrop = $('drawerBackdrop');
        if ($('drawerSafety')?.contains($('btnPanic'))) {
            cancelPanicHold();
            $('btnTake').before($('btnPanic'), $('btnRecover'));
        }
        if (drawer) { drawer.hidden = true; drawer.setAttribute('aria-hidden', 'true'); }
        if (backdrop) backdrop.hidden = true;
        if (drawerReturnFocus && document.contains(drawerReturnFocus)) {
            try { drawerReturnFocus.focus(); } catch (err) { /* 已卸载 */ }
        }
        drawerReturnFocus = null;
    }

    function openEditorPanel() {
        const draftScene = $('previewSceneSelect')?.value;
        const scene = formDirty && draftScene && SCENES[draftScene] ? draftScene : state?.preview?.scene;
        if (!scene || !SCENES[scene]) return;
        openDrawer('editor', formDirty ? '继续编辑待播草稿' : '编辑待播文案');
        if (!formDirty) {
            setForm(scene, state.preview?.data || {});
            formDirty = false;
        }
        editorOpen = (SCENES[scene].fields || []).length > 0;
        renderScenes();
        renderCueControls();
        renderCut();
        const first = (SCENES[scene].fields || [])[0];
        if (first) setTimeout(() => $('pv' + cap(first)).focus(), 30);
    }

    async function toggleFtb() {
        if (!canWrite() || pendingAction) return;
        if ($('safetyState') && !$('safetyState').hidden) {
            showToast('安全画面中，先恢复直播', true);
            return;
        }
        if (ftbActive) {
            // Roll back the server's live program stack; never resend audience text
            // as a new, unconfirmed program_set, or trust a stale local snapshot.
            if (rollbackPrev()) {
                await runShowCommand('rollback', {}, '解除黑场');
            } else {
                await runShowCommand('program_set', {scene: 'avatar_live', data: {}}, '解除黑场');
            }
        } else {
            await runShowCommand('program_set', {scene: 'blackout', data: {ftb: '1'}}, '切到黑场');
        }
        renderAll();
    }

    function safetyCommand(action, notice) {
        // The pressed key disappears on success. Keep keyboard focus in the open dialog.
        if ($('drawerSafety')?.contains(document.activeElement)) $('consoleDrawer').focus();
        return runShowCommand(action, {}, notice);
    }

    function startPanicHold(event) {
        if (!canWrite() || pendingAction) return;
        if ($('safetyState') && !$('safetyState').hidden) return;
        if (event && event.type === 'keydown' && event.repeat) return;
        event.preventDefault();
        const button = $('btnPanic');
        button.classList.add('is-holding');
        clearTimeout(panicHoldTimer);
        panicHoldTimer = setTimeout(() => {
            button.classList.remove('is-holding');
            safetyCommand('panic', '已切到安全画面');
        }, 420);
    }

    function cancelPanicHold() {
        clearTimeout(panicHoldTimer);
        if ($('btnPanic')) $('btnPanic').classList.remove('is-holding');
    }

    // The ordinary view derives every live label from the existing state, never from
    // advancing the tutorial. The coach can focus a control or open a read-only drawer;
    // it cannot claim a lease, preview a scene, cut or recover.
    function ordinaryView() { return $('directorMode')?.value === 'normal'; }
    function renderTakeHint(block = '') {
        const hint = ordinaryView() ? 'Shift+Enter 定位「确认上屏」，再按 Enter 上屏' : 'Shift+Enter 直接上屏';
        setText('settingsTakeShortcut', hint);
        const take = $('btnTake');
        if (take && (block || !take.disabled)) take.title = block || hint;
    }
    function taskForDirector() {
        const pf = preflightView();
        if (!controlReady() || !stageOnline() || !stageFresh()) return ['检查现场连接', '先查看预检中的舞台状态。未恢复前可以在本机练习，不要切播。', '查看预检', 'preflight'];
        if (!canWrite()) return ['确认谁在播控', otherLease() ? '另一位编导正在控制。先与对方交接，再决定是否接管。' : '现在只读。准备操作时，再用顶栏按钮接管播控。', '定位控制权', 'btnLeaseAcquire'];
        if (pendingAction) return ['正在执行，请勿重复操作', '等当前命令返回，再核对舞台回执。', '看节目输出', 'directorOutput'];
        if (ftbActive || ($('safetyState') && !$('safetyState').hidden)) return ['检查安全画面或黑场', '确认可以恢复后，再使用对应的现场安全控制。', '定位安全控制', ftbActive ? 'btnFtb' : 'btnRecover'];
        if (!pf.checks.length || pf.status !== 'GO') return ['核对播前预检', '关键项未确认时，先排除阻塞。查看预检不会改变现场。', '查看预检', 'preflight'];
        if (formDirty) return ['把文案应用到待播', '草稿不会上屏。检查文案，使用「应用到预览」完成准备。', '继续编辑', 'editor'];
        if (previewDiffers()) return ['核对即将上屏的内容', '比较待播与节目输出。确认素材和导播口令后，再按「确认上屏」。', '定位上屏核对区', 'normalReview'];
        if (!programSynced()) return ['等待舞台确认', '现场没有该版本的回执，请勿重发。', '看节目输出', 'directorOutput'];
        return ['准备下一幅画面', '从素材中选一种。有姓名或文案的画面可以先填好再预览。', '定位素材', 'directorSources'];
    }
    function renderDirectorTask() {
        if (!$('normalTask') || !ordinaryView()) return;
        const pf = preflightView(), [title, hint, action] = taskForDirector();
        setText('normalTitle', title); setText('normalHint', hint); setText('normalGo', action);
        setText('normalPreflight', !controlReady() || !pf.checks.length ? '等待预检' : pf.status === 'GO' ? '关键项已通过' : '未通过，先查阻塞');
        setText('normalReceipt', !controlReady() ? '未取得现场状态' : !stageOnline() ? '舞台离线' : !stageFresh() ? '舞台状态过期' :
            !programSynced() ? '等待舞台确认 · 不代表已上屏' : '舞台已应用 · 投影和外放仍须现场核对');
        const next = state?.preview;
        const detail = next ? sceneParts(next.scene, next.data || {}).filter(Boolean).join(' · ') : '';
        setText('normalReviewText', formDirty ? '草稿尚未应用到待播。' : !next ? '等待待播素材。'
            : !previewDiffers() ? '待播与节目设置相同，无需切换。'
            : '将切到：' + sceneLabel(next.scene) + (detail ? ' · ' + detail : '') + '。');
    }
    function followDirectorTask() {
        if (!ordinaryView()) return;
        const target = taskForDirector()[3];
        if (target === 'preflight') return openDrawer('preflight', '上线预检');
        if (target === 'editor') return openEditorPanel();
        const el = $(target);
        if (el && !el.hidden && !el.disabled) el.focus();
    }


    // Reading or changing the view must never invoke a real show command.
    function bindDirectorGuide() {
        const desk = $('directorDesk');
        if (!desk) return; // New JS may briefly be served alongside old HTML.
        const mode = $('directorMode'), toggle = $('directorGuideToggle'), guide = $('directorGuide');
        const guidePrev = $('directorGuidePrev'), guideNext = $('directorGuideNext');
        $('normalGo')?.addEventListener('click', followDirectorTask);
        const steps = [
            ['先看舞台，再接管', '看顶栏的舞台连接和「预检」；舞台离线或预检未通过时，先不要上屏。要操作时再点「接管播控」。若已有编导控制，先和对方交接。'],
            ['选源，准备待播', '从「待播素材」选画面。例如选「嘉宾名牌」，核对姓名和头衔，再点「应用到预览」。待播仅编导可见；标为草稿时还不能上屏。'],
            ['核对待播，再上屏', '比较「播出」和「待播」。收到导演口令后点「确认上屏」，才会切换现场画面。表格、长文等屏幕资料走独立通道：在「屏幕资料」中先点「预览资料」，再点「确认上屏」。'],
            ['核对舞台回执与现场', '「已下发」只表示命令已提交，不要重复点。「舞台已应用」是舞台端的回执，不代表投影或音响正常；让现场同事核对大屏、外放和口型。'],
            ['撤下或交还', '撤屏幕资料用「撤下资料」，会同时清除节目和预览里的资料。撤场景用「回切」。点「黑场」只黑画面，不静音；长按「紧急遮断」切安全画面并静音，确认安全再点「恢复直播」。交班用「交还控制」。'],
        ];
        let step = 0;
        if (mode) mode.value = stored('kunyu_console_view_v1') === 'expert' ? 'expert' : 'normal';
        let opened = false; // Open help on demand; show the live desk first.
        function render(workspaceChanged = false) {
            const expert = !mode || mode.value === 'expert';
            desk.hidden = false;
            if (document.body) document.body.dataset.directorView = expert ? 'expert' : 'normal';
            if ($('normalTask')) $('normalTask').hidden = expert;
            $('btnTake')?.setAttribute('aria-keyshortcuts', expert ? 'Shift+Enter' : 'Enter');
            renderTakeHint();
            renderDirectorTask();
            document.querySelectorAll('[data-director-diagnostic]').forEach((el) => { el.hidden = !expert; });
            if (workspaceChanged && $('extraSignals')) $('extraSignals').open = expert;
            if (!expert && $('expertDetails')) $('expertDetails').open = false;
            if (expert) setText('programHint', $('btnTake')?.dataset.block || '');
            setText('directorModeHint', expert ? '' : '普通台：按准备、核对、上屏操作；与专家台共用同一现场。');
            toggle.setAttribute('aria-expanded', String(opened));
            guide.hidden = !opened;
            if (guidePrev && guideNext) {
                setText('directorGuideStep', '第 ' + (step + 1) + ' / ' + steps.length + ' 步 · ' + steps[step][0]);
                setText('directorGuideText', steps[step][1]);
                guidePrev.disabled = step === 0;
                guideNext.textContent = step === steps.length - 1 ? '读完指引' : '下一步';
            }
        }
        function dismiss() {
            opened = false;
            render();
            toggle.focus();
        }
        mode?.addEventListener('change', () => {
            store('kunyu_console_view_v1', mode.value === 'expert' ? 'expert' : 'normal');
            render(true);
        });
        toggle.addEventListener('click', () => {
            if (opened) return dismiss();
            opened = true; step = 0; render();
        });
        guidePrev?.addEventListener('click', () => {
            if (step > 0) step -= 1;
            render();
            if (guidePrev.disabled) guideNext.focus();
        });
        guideNext?.addEventListener('click', () => {
            if (step === steps.length - 1) return dismiss();
            step += 1; render();
        });
        $('directorGuideClose')?.addEventListener('click', dismiss);
        // Shift+Enter is a scene TAKE elsewhere. Reading the guide isn't an armed shortcut.
        desk.addEventListener('keydown', (event) => {
            if (event.key === 'Enter' && event.shiftKey) {
                event.preventDefault(); event.stopPropagation();
            } else if (event.key === 'Escape' && opened) {
                event.preventDefault(); dismiss();
            }
        });
        // Reading a disclosure with the keyboard is not a scene-cut shortcut.
        $('expertDetails')?.addEventListener('keydown', event => {
            if (event.key === 'Enter' && event.shiftKey) { event.preventDefault(); event.stopPropagation(); }
        });
        render(true);
    }

    function bind() {
        bindDirectorGuide();
        const click = (id, fn) => $(id).addEventListener('click', fn);

        click('btnLeaseAcquire', takeoverControl);
        click('btnLeaseRelease', releaseControl);
        click('btnSettings', openSettings);
        click('btnProgramme', openProgrammePanel);
        click('btnProgrammeSave', saveProgramme);
        click('btnCloseSettings', () => settings.close());
        // Capture what a normal operator saw at press time. Polling, lease handoff or
        // a changed PVW between pointer/key down and click must not cut a different cue.
        let armedPress = null;
        const takeContext = () => JSON.stringify([leaseId, state?.revision, sceneSignature(state?.preview)]);
        const armPress = () => { armedPress = ordinaryView() ? takeContext() : null; };
        $('btnTake').addEventListener('pointerdown', armPress);
        $('btnTake').addEventListener('keydown', e => { if (!e.repeat && (e.key === 'Enter' || e.key === ' ')) armPress(); });
        for (const name of ['pointercancel', 'blur']) $('btnTake').addEventListener(name, () => { armedPress = null; });
        click('btnTake', () => {
            const changed = ordinaryView() && armedPress !== null && armedPress !== takeContext();
            armedPress = null;
            if (changed) return showToast('待播内容或控制权已更新，请重新核对', true);
            return takeNow();
        });
        click('btnRollback', () => runShowCommand('rollback', {}, '已回切上一画面'));
        click('btnPreviewSet', previewSet);
        click('btnPreviewReset', resetPreview);
        click('btnRecover', () => safetyCommand('recover', '已恢复直播'));
        click('btnFtb', toggleFtb);
        click('btnPreflight', () => openDrawer('preflight', '上线预检'));
        const panic = $('btnPanic');
        panic.addEventListener('pointerdown', startPanicHold);
        ['pointerup', 'pointerleave', 'pointercancel'].forEach((name) => panic.addEventListener(name, cancelPanicHold));
        panic.addEventListener('keydown', (event) => {
            if (event.key === ' ' || event.key === 'Enter') startPanicHold(event);
        });
        panic.addEventListener('keyup', (event) => {
            if (event.key === ' ' || event.key === 'Enter') cancelPanicHold();
        });
        panic.addEventListener('blur', cancelPanicHold);
        click('btnOpenEditor', openEditorPanel);
        materialDesk = window.createMaterialDesk?.({
            api,
            hasDraft: (kind, hit) => kind === 'graphic' ? graphicDirty
                : !!$('sayText').value.trim() && $('sayText').value.trim() !== hit.excerpt,
            confirmReplace: kind => confirmAction({
                title: '替换现有' + (kind === 'speech' ? '播报' : '上屏') + '草稿？',
                text: '原草稿有编辑过的内容。取消会保留原文，替换也不会发声或上屏。',
                label: '替换草稿',
            }),
            useDraft(kind, hit, question) {
                if (kind === 'speech') {
                    $('sayText').value = hit.excerpt;
                    $('sayType').value = 'echo';
                    $('sayInterrupt').checked = false;
                    openDrawer('speech', '数字人播报');
                    showToast('已放入播报草稿，尚未播报。核对后点「发送播报」。');
                } else {
                    $('graphicTitle').value = question;
                    $('graphicText').value = hit.text;
                    $('graphicLayout').value = 'side';
                    graphicCitations = [hit.citation];
                    markGraphicEdited();
                    openGraphicPanel();
                }
            },
        });
        click('btnGraphicSource', openGraphicPanel);
        click('btnGraphicPreview', graphicPreview);
        buildDeckRows();
        click('openDecks',openSlideLibrary);
        click('takeDeck',()=>{if(deckLiveAllowed()&&graphicPreviewObj()?.kind==='deck')runShowCommand('graphic_take',{},'文稿上屏')});
        for(const [id,delta] of [['deckPrev',-1],['deckNext',1]])click(id,()=>{
            const current=graphicProgram();
            if(!deckLiveAllowed()||current?.kind!=='deck')return;
            const page=current.page+delta;
            if(page>=1 && page<=current.pages)runShowCommand('graphic_page',{page,target:'program'},'播出文稿翻页');
        });
        click('deckBack',()=>{if(deckLiveAllowed())runShowCommand('deck_back',{},'回切上份文稿')});
        click('deckOff',()=>{if(deckLiveAllowed())runShowCommand('graphic_clear',{target:'program'},'已撤下文稿')});
        click('btnGraphicTake', graphicTake);
        click('btnGraphicClear', graphicClear);
        click('btnGraphicGrab', grabLatestGraphic);
        click('btnGraphicPrev', () => graphicPage(-1));
        click('btnGraphicNext', () => graphicPage(1));
        ['graphicTitle', 'graphicText'].forEach((id) => {
            const el = $(id);
            if (el) el.addEventListener('input', () => { markGraphicEdited(); renderGraphic(); });
        });
        if ($('graphicLayout')) {
            $('graphicLayout').addEventListener('change', () => { markGraphicEdited(); renderGraphic(); });
        }
        click('btnOpenSpeech', () => openDrawer('speech', '数字人播报'));
        click('btnOpenAudit', () => openDrawer('audit', '操作记录'));
        click('btnOpenMeeting', () => openDrawer('meeting', '会议运行'));
        click('drawerClose', closeDrawer);
        $('drawerBackdrop').addEventListener('click', closeDrawer);
        $('consoleDrawer').addEventListener('keydown', (event) => {
            if (event.key === 'Escape') { event.preventDefault(); closeDrawer(); return; }
            if (event.key !== 'Tab') return;
            const focusables = Array.from($('consoleDrawer').querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'))
                .filter((el) => !el.disabled && !el.closest('[hidden]') && el.offsetParent !== null);
            if (!focusables.length) return;
            const first = focusables[0];
            const last = focusables[focusables.length - 1];
            if (event.shiftKey && (document.activeElement === first || document.activeElement === $('consoleDrawer'))) { event.preventDefault(); last.focus(); }
            else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        });
        const drawerTitles = {materials: '查本场资料', editor: '编辑待播文案', graphic: '屏幕资料', preflight: '上线预检', audit: '操作记录', speech: '数字人播报', meeting: '会议运行', programme: '节目设置'};
        document.querySelectorAll('[data-drawer-jump]').forEach((button) => {
            button.addEventListener('click', () => {
                const panel = button.dataset.drawerJump;
                if (panel === 'editor') openEditorPanel();
                else if (panel === 'graphic') openGraphicPanel();
                else if (panel === 'programme') openProgrammePanel();
                else openDrawer(panel, drawerTitles[panel] || '控制面板');
            });
        });

        click('btnStageToggle', () => {
            const stop = ['connecting', 'connected'].includes(avatarInfo().conn);
            return runShowCommand(stop ? 'avatar_stop' : 'avatar_start', {},
                stop ? '已下发断开命令' : '已下发连接命令');
        });
        click('btnStageReconnect', () => runShowCommand('avatar_reconnect', {}, '数字人画面重连'));
        click('btnAudioToggle', () => runShowCommand('audio_set', {muted: !state?.audio?.muted},
            state?.audio?.muted ? '现场声音已恢复' : '现场声音已静音'));
        click('btnCaptionsToggle', () => runShowCommand('captions_set', {
            visible: !captionsVisible(), mode: captionScope(),
        }));
        $('captionScope').addEventListener('change', () => runShowCommand('captions_set', {
            visible: captionsVisible(), mode: $('captionScope').value,
        }));
        click('btnBigToggle', () => runShowCommand('display_set', {bigscreen: !state?.display?.bigscreen}));
        click('btnRecToggle', () => runShowCommand(avatarInfo().recording ? 'record_stop' : 'record_start', {}));
        click('btnDownload', () => {
            const sessionid = avatarInfo().sessionid;
            if (sessionid) window.open('/record/' + encodeURIComponent(sessionid), '_blank');
        });
        click('btnSay', sendSay);
        click('btnSayInterrupt', interruptSay);
        click('btnVoice', () => voice ? stopVoice() : startVoice());
        click('btnAudioUpload', uploadAudio);
        click('btnSaveSettings', (event) => { event.preventDefault(); saveSettings(); });

        for (const button of sourceButtons) button.addEventListener('click', async () => {
            const scene = button.dataset.scene;
            const previous = $('previewSceneSelect').value;
            if (formDirty) sourceDrafts[previous] = collectPreview();
            const initial = sourceDrafts[scene]
                || (scene === state?.preview?.scene ? state.preview.data : {});
            setForm(scene, initial);
            editorOpen = (SCENES[scene]?.fields || []).length > 0;
            formDirty = sceneSignature(collectPreview()) !== sceneSignature(state?.preview);
            updateDraft();
            if (editorOpen) {
                openDrawer('editor', '编辑待播文案');
                $('pv' + cap(SCENES[scene].fields[0])).focus();
            } else if (formDirty) {
                await previewSet();
            }
        });
        click('btnEditPreview', () => {
            if (!state?.preview) return;
            setForm(state.preview.scene, state.preview.data);
            editorOpen = true;
            formDirty = false;
            renderScenes();
            renderCueControls();
            renderCut();
            const first = (SCENES[state.preview.scene]?.fields || [])[0];
            openDrawer('editor', '编辑待播文案');
            if (first) $('pv' + cap(first)).focus();
        });
        for (const name of FIELD_NAMES) $('pv' + cap(name)).addEventListener('input', updateDraft);
        $('previewSceneSelect').addEventListener('change', updateDraft);

        $('sayText').addEventListener('keydown', (event) => {
            if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
                event.preventDefault();
                sendSay();
            }
        });
        $('settingsForm').addEventListener('submit', (event) => {
            event.preventDefault();
            saveSettings();
        });
        $('presetList').querySelectorAll('button').forEach((button) => button.addEventListener('click', () => {
            $('sayText').value = button.textContent.trim();
            $('sayType').value = button.dataset.kind || 'chat';
            $('sayText').focus();
        }));
        $('monitorToggle').addEventListener('change', () => {
            if ($('monitorToggle').checked) {
                if (!startMonitor()) $('monitorToggle').checked = false;
            } else stopMonitor();
        });
        window.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter' || !event.shiftKey || event.defaultPrevented) return;
            if (document.activeElement?.matches('textarea, input, select') || settings.open || confirmation.open || !$('consoleDrawer').hidden) return;
            event.preventDefault();
            if (ordinaryView()) { if (!$('btnTake').disabled) $('btnTake').focus(); return; }
            takeNow();
        });
        window.addEventListener('pagehide', releaseOnUnload);
    }

    function fmtTimecode() {
        const d = new Date();
        const pad = (n) => String(n).padStart(2, '0');
        return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()) + ':' + pad(Math.floor(d.getMilliseconds() / 40));
    }

    function clockTick() {
        setText('clock', fmtClock());
        setText('studioTimecode', fmtTimecode());
        setText('studioPgmTc', fmtTimecode());
        setText('studioPvwTc', fmtTimecode());
        if (state && !stateError && !showMissing) renderControl();
        renderCut();
        if (!controlReady()) renderBanner();
    }

    function ensureStudioBars() {
        const wave = $('studioWave');
        if (wave && !wave.children.length) {
            for (let i = 0; i < 24; i += 1) {
                const bar = document.createElement('span');
                bar.style.setProperty('--i', i);
                wave.append(bar);
            }
        }
        const audio = $('studioAudioBars');
        if (audio && !audio.children.length) {
            for (let i = 0; i < 22; i += 1) {
                const bar = document.createElement('span');
                bar.style.setProperty('--i', i);
                audio.append(bar);
            }
        }
        const trace = $('studioTrace');
        if (trace && !trace.children.length) {
            for (let i = 0; i < 64; i += 1) {
                const bar = document.createElement('span');
                bar.style.setProperty('--i', i);
                bar.style.height = '6%';
                bar.style.opacity = '.16';
                trace.append(bar);
            }
        }
    }

    async function startLoops() {
        bind();
        if (query.get('desk') === 'presentations' && $('openDecks')) openSlideLibrary();
        ensureStudioBars();
        clockTick();
        renderAll();
        await fetchState();
        refreshPreflight();
        refreshAudit();
        setInterval(clockTick, 1000);
        // 后台也要轮询：浏览器对隐藏页节流到约 1 次/分钟，但这仍足以让
        // controlReady 保持可用并在服务端重启后自动接回控制权。
        setInterval(fetchState, 1500);
        setInterval(() => {
            if (document.visibilityState === 'hidden') return;
            refreshPreflight();
            refreshAudit();
        }, 5000);
        setInterval(renewControl, 15000);
        const frameLoop = async () => {
            try { await refreshFrame(); } catch (err) { /* 下一帧再试 */ }
            setTimeout(frameLoop, 200);
        };
        frameLoop();
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible') {
                stateAt = 0;
                fetchState();
                queueAutoLease();
            }
        });
    }

    startLoops();
    window.addEventListener('unhandledrejection', (event) => {
        const message = event.reason?.message;
        if (message) showToast('后台操作失败：' + message, true);
        event.preventDefault();
    });
})();
