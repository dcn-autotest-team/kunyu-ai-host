(function () {
    'use strict';

    const TOKEN_KEY = 'kunyu_control_token_v1';
    const ACTOR_KEY = 'kunyu_show_actor_v1';
    const LEASE_TTL_SEC = 45;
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
    let preflight = null;
    let auditItems = [];
    let cmdSamples = [];
    let lastAuditSig = '';
    let lastCaptionSig = '';
    let auditSoonTimer;
    let toastTimer;
    let pendingAction = '';
    let takeFlashTimer = null;
    let ftbActive = false;
    let ftbPrev = null;
    let panicHoldTimer = null;
    let renewing = false;
    let commandResult = null;
    let confirmationAction = null;
    let stateRequest = null;
    let formDirty = false;
    let editorOpen = false;
    let lastPreviewSig = '';
    let sourceDrafts = {};
    let appliedProgram = null;
    let frameUrl = '';
    let frameStamp = '';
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
        $(id).dataset.tone = tone;
    }

    function setDisabled(id, disabled) {
        $(id).disabled = disabled;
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
        return !!state && !showMissing && !stateError && Date.now() - stateAt < 5500;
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
        return controlReady() && !!state.stage?.online;
    }

    function avatarInfo() {
        return state?.avatar || {};
    }

    function hasStageSession() {
        const avatar = avatarInfo();
        return !!avatar.sessionid && avatar.conn === 'connected';
    }

    function captionsVisible() {
        return state?.captions?.visible !== false && state?.captions?.mode !== 'off';
    }

    function setState(next, seenVersion) {
        if (!next || !Number.isInteger(next.revision)) return;
        // 较早发出的请求可能晚于新命令返回，包括 revision 不变的交接/续租。
        if (state && seenVersion !== stateVersion && (next.revision < state.revision ||
            (next.revision === state.revision && next.updated_at <= state.updated_at))) return;
        state = next;
        stateVersion += 1;
        stateAt = Date.now();
        stateError = '';
        if (showMissing) {
            showMissing = false;
            refreshAudit();
        }
        if (leaseId && next.lease?.id !== leaseId) {
            leaseId = '';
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
    }

    // 顶栏和权限
    function renderControl() {
        const ready = controlReady();
        const mine = ownLease();
        const other = otherLease();
        const acquiring = pendingAction === 'lease_acquire' || pendingAction === 'lease_takeover';
        $('stageOnlineChip').dataset.tone = !ready ? 'muted' : stageOnline() ? 'ok' : 'warn';
        setText('stageOnlineText', !ready ? '控制面未连接' : stageOnline() ? '舞台在线' : '舞台离线');
        const pf = preflightView();
        $('btnPreflight').dataset.tone = !ready || !pf.checks.length ? 'muted' : pf.status === 'GO' ? 'ok' : 'warn';
        setText('sPreflight', !ready ? '—' : pf.checks.length ? pf.status : '等待');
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
            setText('leaseHint', ready ? '控制权空闲' : '等待控制面连接');
        }
        $('leaseStatus').dataset.tone = $('leaseStatusText').dataset.tone;
        $('btnLeaseAcquire').hidden = !!mine && !authError;
        $('btnLeaseRelease').hidden = !mine || authError;
        setText('btnLeaseAcquire', acquiring ? '接管中…' : authError ? '填写令牌' : other && ready ? '接管…' : '接管播控');
        setText('btnLeaseRelease', pendingAction === 'lease_release' ? '交还中…' : '交还控制');
        setDisabled('btnLeaseAcquire', !ready || !!pendingAction);
        setDisabled('btnLeaseRelease', !canWrite() || !!pendingAction);
        if (settings.open) {
            setDisabled('leaseActor', !!mine);
            setDisabled('settingsToken', !!mine && !authError);
            setDisabled('clearToken', !!mine && !authError);
            setDisabled('btnSaveSettings', !!pendingAction);
            setText('settingsAuth', authError ? '当前令牌无效或缺失' : mine ? '交还控制后可更改编导名称和令牌' : token ? '已保存令牌，留空可继续使用' : '仅在控制面要求令牌时填写');
        }
    }

    function renderBanner() {
        let message = '';
        let kind = 'warn';
        if (showMissing) {
            message = '播控服务尚未加载。页面将自动重连。';
            kind = 'bad';
        } else if (stateError || (state && !controlReady())) {
            message = '控制面连接中断，正在重连。现场写入暂时停用。';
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
        return SCENES[scene]?.label || scene || '—';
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
        return stageOnline() && Number.isInteger(applied) && applied >= state.revision;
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

        signal('programSync', !stage ? (state ? '舞台离线' : '等待状态') : !synced ? '等待舞台确认'
            : staleFrame ? '数字人回传停滞' : '舞台已应用', !stage ? 'muted' : !synced || staleFrame ? 'warn' : 'ok');
        setText('programScene', sceneLabel(programTarget?.scene));
        setText('programSince', appliedProgram?.since ? '切换于 ' + fmtTime(appliedProgram.since) : program ? '控制面场景' : '');
        paintCanvas('program', appliedProgram, !stage ? '等待舞台回传' : !appliedProgram ? '等待舞台确认'
            : liveFrame ? '等待数字人回传' : '数字人画面未连接', !stage ? '在投屏电脑打开舞台页' : '');

        signal('previewStatus', !next ? '等待状态' : formDirty ? '草稿 · 待确认' : '已确认',
            !next ? 'muted' : formDirty ? 'warn' : 'ok');
        setText('previewScene', sceneLabel(next?.scene));
        setText('previewSummary', next ? (title || (next.scene === 'blackout' ? '全黑画面' : '数字人信号')) + (text ? ' · ' + text : '') : '');
        $('previewSummary').title = $('previewSummary').textContent;
        setText('runtimeProgram', programTarget ? sceneLabel(programTarget.scene) : '—');
        setText('runtimePreview', next ? (formDirty ? '草稿 · ' : '') + sceneLabel(next.scene) : '—');
        paintCanvas('preview', next, next ? '数字人信号' : '等待待播场景', next ? (stage ? '等待画面回传' : '舞台离线') : '');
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
            button.setAttribute('aria-pressed', String(!!state && button.dataset.scene === scene));
            button.dataset.program = String(!!appliedProgram && button.dataset.scene === appliedProgram.scene);
        });
        for (const name of FIELD_NAMES) setDisabled('pv' + cap(name), !writable);
        $('cueActions').hidden = !formDirty;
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
        if (ftbActive) return showToast('FTB 黑场中，先解除 FTB', true);
        if ($('safetyState') && !$('safetyState').hidden) return showToast('安全画面中，先恢复直播', true);
        return runShowCommand('take', {}, '切到' + sceneLabel(state.preview.scene));
    }

    function renderCut() {
        const enabled = canWrite() && !pendingAction;
        const safe = $('safetyState') && !$('safetyState').hidden;
        const prev = state?.program?.prev?.at(-1);
        let hint = '接管播控后可准备待播场景';
        if (safe) hint = '安全画面中，先恢复直播';
        else if (ftbActive) hint = 'FTB 黑场中，再按 FTB 解除';
        else if (canWrite()) {
            if (formDirty) hint = '先应用草稿到预览';
            else if (!stageOnline()) hint = '舞台离线，仍可准备预览';
            else if (!previewDiffers()) hint = '预览与节目相同，选择下一场景';
            else hint = '待切入节目 · ' + sceneLabel(state.preview.scene);
        }
        setDisabled('btnTake', !enabled || safe || ftbActive || !stageOnline() || formDirty || !previewDiffers());
        setDisabled('btnRollback', !enabled || safe || ftbActive || !stageOnline() || !prev);
        setDisabled('btnFtb', !enabled || safe);
        $('btnFtb').classList.toggle('is-active', ftbActive);
        $('btnFtb').setAttribute('aria-pressed', String(ftbActive));
        $('btnRollback').title = prev ? '回切到' + sceneLabel(prev.scene) : '暂无上一画面';
        setText('programHint', hint);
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
        const soundLabel = muted ? '已静音' : '有声';
        const connLabel = avatar.speaking && avatar.stalled ? '发言画面停滞'
            : connected ? (avatar.speaking ? '发言中' : '已连接 · 待机')
            : connecting ? '连接中' : avatar.conn === 'error' ? '连接异常' : '未连接';
        signal('avatarStatus', online ? connLabel : '—', online ? (avatar.speaking && avatar.stalled) || connecting ? 'warn' : connected ? 'ok' : 'muted' : 'muted');
        signal('stateAudio', online ? soundLabel : '—', online ? muted ? 'warn' : 'ok' : 'muted');
        signal('stateCaptions', online ? captions ? '显示中' : '已隐藏' : '—', online && captions ? 'ok' : 'muted');
        signal('stateBigscreen', online ? bigscreen ? '大屏中' : '常规画面' : '—', online && bigscreen ? 'ok' : 'muted');
        signal('stateRecording', online ? recording ? '录制中' : '未录制' : '—', online && recording ? 'bad' : 'muted');
        setText('stageHint', !online ? '等待舞台上线' : canWrite() ? '' : '只读监看');
        setText('btnStageToggle', connecting ? '连接中…' : connected ? '断开画面' : '连接画面');
        setText('btnAudioToggle', muted ? '恢复声音' : '静音');
        setText('btnCaptionsToggle', captions ? '隐藏字幕' : '显示字幕');
        setText('btnBigToggle', bigscreen ? '退出大屏' : '进入大屏');
        setText('btnRecToggle', recording ? '停止录制' : '开始录制');
        setDisabled('btnStageToggle', !active || connecting);
        setDisabled('btnStageReconnect', !active || connecting);
        setDisabled('btnAudioToggle', !active);
        setDisabled('btnCaptionsToggle', !active);
        setDisabled('btnCaptionsClear', !active);
        setDisabled('btnBigToggle', !active);
        setDisabled('btnRecToggle', !active || (!connected && !recording));
        setDisabled('btnDownload', !avatar.sessionid || recording);
        const frame = state?.stage?.frame;
        let syncText = '等待舞台同步';
        if (online) {
            if (!connected) syncText = '数字人未连接';
            else if (avatar.speaking) syncText = frame?.available ? '发言回传帧龄 ' + fmtAge(frame.age_sec) : '等待发言画面回传';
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
        setDisabled('btnSay', !speechReady || uploadBusy);
        setDisabled('btnSayInterrupt', !speechReady);
        setDisabled('btnAudioUpload', !speechReady || uploadBusy);
    }

    function preflightView() {
        const checks = preflight?.checks || [];
        const critical = checks.filter((check) => !check.ok && check.critical);
        const warnings = checks.filter((check) => !check.ok && !check.critical);
        return {checks, critical, warnings, status: checks.length && !critical.length && preflight?.status === 'GO' ? 'GO' : 'NO-GO'};
    }

    function renderPreflight() {
        const {checks, status, critical, warnings} = preflightView();
        setText('preflightStatus', status);
        $('preflightStatus').className = 'preflight-status ' + (!checks.length ? 'is-unknown' : status === 'GO' ? 'is-go' : '');
        setText('preflightSummary', !checks.length ? '等待预检数据' : critical.length ? '待处理 · ' + critical.map((check) => check.label || check.id).join('、')
            : warnings.length ? '关键项通过 · ' + warnings.length + ' 项提示' : status === 'GO' ? '全部检查通过' : '等待关键项确认');
        $('preflightChecks').innerHTML = checks.map((check) => {
            const cls = check.ok ? 'is-ok' : check.critical ? 'is-bad' : 'is-warn';
            return '<div class="check-row ' + cls + '"><span class="check-dot"></span><div class="check-main">'
                + '<div class="check-label">' + escapeHtml(check.label || check.id) + '</div>'
                + '<div class="check-detail">' + escapeHtml(check.detail) + '</div></div>'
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
        set('stage', state?.stage?.online ? 'online' : 'offline');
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
        const mode = safe ? 'SAFE' : ftbActive ? 'BLACK' : stage && programSynced() ? 'ON AIR' : 'STANDBY';
        setText('studioOnAirMode', mode);
        const lamp = $('studioOnAir');
        if (lamp) lamp.dataset.mode = safe ? 'safe' : ftbActive ? 'ftb' : stage && programSynced() ? 'onair' : 'standby';
        setText('footStatusText', stage ? 'STAGE ONLINE' : 'STAGE OFFLINE');
        if ($('footStatus')) $('footStatus').dataset.tone = stage ? 'ok' : 'bad';
        setText('monitorLock', stage ? 'SYNC' : 'NO LINK');
        if ($('monitorLock')) $('monitorLock').dataset.tone = stage ? 'ok' : 'muted';
        setText('studioPgmCover', safe ? 'SAFE / 安全待机' : 'FADE TO BLACK');
        setText('studioRev', String(state?.revision ?? 0));
        const revChip = $('studioRevChip');
        if (revChip) revChip.innerHTML = '<i></i>REV ' + (state?.revision ?? 0);
        setText('studioArmed', formDirty ? 'DRAFT' : safe || ftbActive || !stage ? 'HOLD'
            : !state?.preview ? 'STANDBY' : previewDiffers() ? 'ARMED' : 'SAME');
        if ($('btnPanic')) $('btnPanic').hidden = safe;
        if ($('btnRecover')) $('btnRecover').hidden = !safe;
        if ($('safetyState')) $('safetyState').dataset.tone = 'warn';
        setText('studioDb', state?.audio?.muted ? '-∞ dB' : '-12.4 dB');
        let command = 'standby · 等待状态';
        if (pendingAction) command = 'pending ' + pendingAction;
        else if (safe) command = 'panic · safe';
        else if (ftbActive) command = 'ftb · black';
        else if (!stage) command = 'standby · stage offline';
        else if (formDirty) command = 'draft ' + ($('previewSceneSelect')?.value || '—') + ' · apply to preview';
        else if (!canWrite()) command = 'readonly · ' + (state?.preview?.scene || '—');
        else if (state?.preview) command = 'standby ' + state.preview.scene + ' · preview ready';
        setText('studioCmd', command);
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
            if (action === 'lease_acquire' || action === 'lease_takeover') leaseId = data.lease_id || '';
            if (action === 'lease_release') leaseId = '';
            if (action === 'preview_set') {
                formDirty = false;
                editorOpen = false;
                sourceDrafts = {};
                lastPreviewSig = '';
                syncPreviewForm();
            }
            commandResult = describeResult(action, data, started);
            renderAll();
            if (!options.silent) showToast(label + (commandResult.note ? ' · ' + commandResult.note : ''), commandResult.tone === 'bad');
            refreshAuditSoon();
            if (!data.state || action === 'preview_set' || action === 'take') {
                refreshState();
                if (['take', 'panic', 'recover'].includes(action)) awaitConfirm(action);
            }
            return data;
        } catch (err) {
            if (err.name === 'AbortError') showToast('请求超时，正在核对控制面状态', true);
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
        const sceneAction = ['take', 'panic', 'recover'].includes(action);
        if (data.duplicate) return {text: prefix + ' · 已确认', tone: 'ok', note: elapsed + 'ms'};
        if (data.degraded || ack.stage_online === false) return {text: prefix + ' · 已写入，切换待舞台确认', tone: 'warn', note: elapsed + 'ms'};
        if (sceneAction && (!Number.isInteger(applied) || applied < data.revision)) {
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

    async function awaitConfirm(action) {
        const revision = state?.revision;
        for (let attempt = 0; attempt < 16 && (pendingAction === '' || pendingAction === action); attempt += 1) {
            await new Promise((resolve) => setTimeout(resolve, attempt < 4 ? 250 : 500));
            await refreshState();
            if (stageOnline() && state?.stage?.applied_revision >= revision) {
                commandResult = {text: '舞台已应用 · 确认完成', tone: 'ok'};
                if (action === 'take') flashTake();
                renderCut();
                if (action === 'take') return showToast('切播完成 · 已确认舞台画面');
                if (action === 'recover') return showToast('直播已恢复 · 声音和字幕已打开');
                return showToast('安全画面已生效');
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
        confirmation.returnValue = '';
        confirmation.showModal();
        // 默认把焦点放在取消：安全动作必须由操作者主动选择确认。
        confirmation.querySelector('[value="cancel"]').focus();
        return new Promise((resolve) => {
            const onClose = () => resolve(confirmation.returnValue === 'confirm' ? bound : null);
            confirmation.addEventListener('close', onClose, {once: true});
        });
    }

    async function safetyAction(action) {
        if (!canWrite() || pendingAction) return;
        const safe = action === 'panic';
        const current = {leaseId, actor};
        const result = await confirmAction({
            title: safe ? '紧急遮断' : '恢复直播',
            text: safe ? '会把节目切到安全待机、静音现场声音并隐藏字幕。' : '会回到数字人直播画面、恢复声音和字幕。',
            label: safe ? '紧急遮断' : '恢复直播',
        });
        if (!result) return;
        if (!current.leaseId || result.leaseId !== leaseId || result.actor !== actor) {
            showToast('控制权已变化，请重新确认', true);
            return;
        }
        await runShowCommand(action === 'panic' ? 'panic' : 'recover', {},
            action === 'panic' ? '已切到安全画面' : '已恢复直播');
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
        if (!canWrite() || renewing || pendingAction || document.visibilityState === 'hidden') return;
        renewing = true;
        api('/api/show/command', {
            method: 'POST', headers: {'Content-Type': 'application/json'}, timeout: 6000,
            body: JSON.stringify({command_id: newCommandId(), actor, action: 'lease_renew', args: {ttl_sec: LEASE_TTL_SEC}, lease_id: leaseId}),
        }).then((payload) => {
            if (payload?.data?.state) setState(payload.data.state);
        }).catch((err) => {
            if (err.code === 'lease_required' || err.status === 403) {
                leaseId = '';
                renderAll();
                showToast('控制权已失效，请重新接管', true);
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

    function sendSay() {
        if (!canWrite() || pendingAction || !stageOnline()) return;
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
    // 字幕、命令记录与轮询
    function renderCaptions(items) {
        const listed = (items || []).slice(-40);
        setText('captionCount', listed.length + ' 条');
        const sig = JSON.stringify(listed);
        if (sig === lastCaptionSig) return;
        lastCaptionSig = sig;
        const feed = $('captionFeed');
        if (!listed.length) {
            feed.innerHTML = '<p class="feed-empty">等待舞台字幕</p>';
            return;
        }
        const atBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 24;
        feed.innerHTML = listed.map((item) => {
            const speaker = String(item.speaker || '鲲语');
            const user = ['你', 'user', 'guest', '会场'].includes(speaker);
            return '<div class="cap-item"><div class="cap-meta"><span class="cap-speaker' + (user ? ' is-user' : '') + '">'
                + escapeHtml(speaker) + '</span><span>' + fmtTime(item.t) + '</span></div>'
                + '<p class="cap-text">' + escapeHtml(item.text) + '</p></div>';
        }).join('');
        if (atBottom) feed.scrollTop = feed.scrollHeight;
    }

    function renderAudit() {
        const items = (auditItems || []).slice(0, 20);
        const sig = JSON.stringify(items);
        if (sig === lastAuditSig) return;
        lastAuditSig = sig;
        if (!items.length) {
            $('auditList').innerHTML = '<tr><td colspan="7" class="audit-empty">暂无命令记录</td></tr>';
            renderS1Log([]);
            return;
        }
        $('auditList').innerHTML = items.map((row) => {
            const result = row.status || row.result || (row.ok ? 'ok' : '—');
            const bad = /error|deny|fail/.test(String(result));
            const warn = result === 'ok' && row.degraded;
            const effect = row.effect_ms ?? row.ack?.effect_ms;
            return '<tr><td class="mono">' + fmtTime(row.ts || row.at || row.time) + '</td>'
                + '<td>' + escapeHtml(row.actor || '—') + '</td>'
                + '<td>' + escapeHtml(ACTION_LABELS[row.action] || row.action || '—') + '</td>'
                + '<td class="mono">' + (row.revision == null ? '—' : 'r' + row.revision) + '</td>'
                + '<td><span class="audit-result ' + (bad ? 'bad' : warn ? 'warn' : 'ok') + '">' + escapeHtml(result) + '</span></td>'
                + '<td>' + (row.degraded ? '待舞台确认' : '—') + '</td>'
                + '<td class="mono">' + (effect == null ? '—' : effect + 'ms') + '</td></tr>';
        }).join('');
        renderS1Log(items);
    }

    function renderS1Log(items) {
        const log = $('studioLog');
        if (!log) return;
        if (!items.length) {
            log.innerHTML = '<div class="log-line"><span class="log-time">—</span><span class="log-mark">·</span><span class="log-body">等待命令记录</span></div>';
            return;
        }
        const rows = items.slice(0, 8).reverse();
        log.innerHTML = rows.map((row) => {
            const result = row.status || row.result || (row.ok ? 'ok' : '—');
            const bad = /error|deny|fail/.test(String(result));
            const warn = !bad && row.degraded;
            const effect = row.effect_ms ?? row.ack?.effect_ms;
            const mark = bad ? '×' : warn ? '!' : '✓';
            return '<div class="log-line"><span class="log-time">' + escapeHtml(fmtTime(row.ts || row.at || row.time)) + '</span>'
                + '<span class="log-mark ' + (bad ? 'bad' : warn ? 'warn' : '') + '">' + mark + '</span>'
                + '<span class="log-body"><b>' + escapeHtml(ACTION_LABELS[row.action] || row.action || '—') + '</b> · '
                + escapeHtml(result) + (effect == null ? '' : ' · ' + effect + 'ms') + '</span></div>';
        }).join('');
        log.scrollTop = log.scrollHeight;
    }

    function renderCommandStats() {
        if (!cmdSamples.length) {
            setText('cmdLatency', 'p95 —');
            return;
        }
        const sorted = cmdSamples.slice().sort((a, b) => a - b);
        setText('cmdLatency', 'p95 ' + sorted[Math.max(0, Math.ceil(sorted.length * .95) - 1)] + 'ms');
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
        const isShowing = !!state?.stage?.frame?.available && stageOnline()
            && ((appliedProgram?.scene || state?.program?.scene) === 'avatar_live'
                || $('previewSceneSelect').value === 'avatar_live');
        if (!isShowing || document.visibilityState === 'hidden') return;
        frames: {
            const response = await fetch('/api/show/frame?ts=' + Date.now(), {
                cache: 'no-store', signal: AbortSignal.timeout(1000),
            }).catch(() => null);
            if (!response?.ok) break frames;
            if (!response.headers.get('X-Frame-Ts')) break frames;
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
            if (previous) URL.revokeObjectURL(previous);
            renderScenes();
            return;
        }
        // 待机态没有新帧时保留最后一帧；只有节目离开数字人场景或舞台离线时才隐藏。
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

    function openDrawer(panel, title) {
        const drawer = $('consoleDrawer');
        const backdrop = $('drawerBackdrop');
        if (!drawer || !backdrop) return;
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
    }

    function closeDrawer() {
        const drawer = $('consoleDrawer');
        const backdrop = $('drawerBackdrop');
        if (drawer) { drawer.hidden = true; drawer.setAttribute('aria-hidden', 'true'); }
        if (backdrop) backdrop.hidden = true;
    }

    function openEditorPanel() {
        openDrawer('editor', '编辑待播文案');
        const scene = state?.preview?.scene;
        if (!scene || !SCENES[scene]) return;
        setForm(scene, state.preview.data || {});
        editorOpen = (SCENES[scene].fields || []).length > 0;
        formDirty = false;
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
            const prev = ftbPrev || {scene: 'avatar_live', data: {}};
            const res = await runShowCommand('program_set', {scene: prev.scene || 'avatar_live', data: prev.data || {}}, '已解除 FTB');
            if (res) { ftbActive = false; ftbPrev = null; }
        } else {
            const current = state?.program;
            ftbPrev = current ? {scene: current.scene, data: current.data || {}} : {scene: 'avatar_live', data: {}};
            const res = await runShowCommand('program_set', {scene: 'blackout', data: {}}, '已切到 FTB');
            if (res) ftbActive = true;
        }
        renderAll();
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
            runShowCommand('panic', {}, '已切到安全画面');
        }, 420);
    }

    function cancelPanicHold() {
        clearTimeout(panicHoldTimer);
        if ($('btnPanic')) $('btnPanic').classList.remove('is-holding');
    }

    function bind() {
        const click = (id, fn) => $(id).addEventListener('click', fn);

        click('btnLeaseAcquire', takeoverControl);
        click('btnLeaseRelease', releaseControl);
        click('btnSettings', openSettings);
        click('btnCloseSettings', () => settings.close());
        click('btnTake', takeNow);
        click('btnRollback', () => runShowCommand('rollback', {}, '已回切上一画面'));
        click('btnPreviewSet', previewSet);
        click('btnPreviewReset', resetPreview);
        click('btnRecover', () => runShowCommand('recover', {}, '已恢复直播'));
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
        click('btnOpenSpeech', () => openDrawer('speech', '数字人播报'));
        click('btnOpenAudit', () => openDrawer('audit', '命令记录'));
        click('btnOpenMeeting', () => openDrawer('meeting', '会议运行'));
        click('drawerClose', closeDrawer);
        $('drawerBackdrop').addEventListener('click', closeDrawer);
        const drawerTitles = {editor: '编辑待播文案', preflight: '上线预检', audit: '命令记录', speech: '数字人播报', meeting: '会议运行'};
        document.querySelectorAll('[data-drawer-jump]').forEach((button) => {
            button.addEventListener('click', () => {
                const panel = button.dataset.drawerJump;
                if (panel === 'editor') openEditorPanel();
                else openDrawer(panel, drawerTitles[panel] || '控制面板');
            });
        });

        click('btnStageToggle', () => runShowCommand(avatarInfo().conn === 'connected' ? 'avatar_stop' : 'avatar_start', {},
            avatarInfo().conn === 'connected' ? '数字人画面断开' : '数字人画面连接'));
        click('btnStageReconnect', () => runShowCommand('avatar_reconnect', {}, '数字人画面重连'));
        click('btnAudioToggle', () => runShowCommand('audio_set', {muted: !state?.audio?.muted},
            state?.audio?.muted ? '现场声音已恢复' : '现场声音已静音'));
        click('btnCaptionsToggle', () => {
            const mode = state?.captions?.mode;
            runShowCommand('captions_set', {
                visible: !captionsVisible(),
                mode: captionsVisible() ? 'off' : mode && mode !== 'off' ? mode : 'all',
            });
        });
        click('btnCaptionsClear', () => runShowCommand('captions_clear', {}, '字幕已清空'));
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

        for (const button of sourceButtons) button.addEventListener('click', () => {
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
            if (document.activeElement?.matches('textarea, input, select') || settings.open || confirmation.open) return;
            event.preventDefault();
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
                const base = 28 + Math.round(Math.abs(Math.sin(i * .42)) * 54);
                bar.style.height = Math.min(100, base + Math.round(Math.random() * 16)) + '%';
                bar.style.setProperty('--i', i);
                trace.append(bar);
            }
        }
    }

    async function startLoops() {
        bind();
        ensureStudioBars();
        clockTick();
        renderAll();
        await fetchState();
        refreshPreflight();
        refreshAudit();
        setInterval(clockTick, 1000);
        setInterval(() => { if (document.visibilityState !== 'hidden') fetchState(); }, 1500);
        setInterval(() => {
            if (document.visibilityState === 'hidden') return;
            refreshPreflight();
            refreshAudit();
        }, 5000);
        setInterval(renewControl, 8000);
        const frameLoop = async () => {
            try { await refreshFrame(); } catch (err) { /* 下一帧再试 */ }
            setTimeout(frameLoop, 200);
        };
        frameLoop();
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible') {
                stateAt = 0;
                setTimeout(fetchState, 1000);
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
