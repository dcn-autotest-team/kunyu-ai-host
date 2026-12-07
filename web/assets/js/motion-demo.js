/* 动效选型 Demo：只维护 demo 页面状态，不接任何 API */
(function () {
    'use strict';

    const $ = (id) => document.getElementById(id);
    const SCENES = {
        avatar_live: {label: '数字人直播', kind: 'image'},
        holding: {label: '品牌待机', kind: 'card', title: '大会即将开始', text: '请各位来宾稍候，会议即将开始'},
        qa_card: {label: '观众问题卡', kind: 'card', title: 'AI 数字人如何保证会议内容不跑题？', text: '提问人：现场嘉宾'},
        lower_third: {label: '嘉宾名牌', kind: 'lower', title: '张明', text: '技术负责人'},
        emergency_line: {label: '应急提示', kind: 'card', title: '应急提示', text: '现场设备调整中，请稍候'},
        blackout: {label: '黑场', kind: 'none'},
    };
    const MOTION_TEXT = {
        A: 'A · 播出克制：180–220ms，快出慢收；只在 opacity/transform 上动，适合长时间盯屏。',
        B: 'B · 导播呼吸：220–260ms；PGM tally 和 ON AIR 更明显，切播后有一次闪光，适合需要更强确认感的现场。',
        C: 'C · 硬件即时：100–140ms；无呼吸、无 hover 位移，状态点常亮，适合熟练编导的快速操作。',
    };
    const state = {
        pgm: 'avatar_live',
        pvw: 'holding',
        prev: null,
        rec: false,
        muted: false,
        captions: true,
        safety: false,
    };
    let toastTimer = null;
    let takeFlashTimer = null;
    let demoTimers = [];
    let dialogKind = 'panic';

    function timeText() {
        return new Date().toLocaleTimeString('zh-CN', {hour12: false});
    }

    function paint(prefix, scene) {
        const info = SCENES[scene] || SCENES.avatar_live;
        const viewport = $(prefix + 'Viewport');
        const title = $(prefix + 'Title');
        const text = $(prefix + 'Text');
        if (!viewport) return;
        viewport.dataset.scene = scene;
        viewport.dataset.media = info.kind === 'lower' ? 'lower' : info.kind;
        if (title) title.textContent = info.kind === 'image' || info.kind === 'none' ? '' : (info.title || '');
        if (text) text.textContent = info.kind === 'image' || info.kind === 'none' ? '' : (info.text || '');
    }

    function renderChannel() {
        const audio = $('demoAudioState');
        const captions = $('demoCaptionsState');
        const rec = $('demoRecState');
        if (audio) {
            audio.textContent = state.muted ? '已静音' : '有声';
            audio.dataset.tone = state.muted ? 'warn' : 'ok';
            $('demoAudioToggle').textContent = state.muted ? '恢复声音' : '静音';
        }
        if (captions) {
            captions.textContent = state.captions ? '显示中' : '已隐藏';
            captions.dataset.tone = state.captions ? 'ok' : 'muted';
            $('demoCaptionsToggle').textContent = state.captions ? '隐藏字幕' : '显示字幕';
        }
        if (rec) {
            rec.textContent = state.rec ? '录制中' : '未录制';
            rec.dataset.tone = state.rec ? 'bad' : 'muted';
            $('demoRecToggle').textContent = state.rec ? '停止录制' : '开始录制';
        }
        $('demoAvatarState').textContent = '已连接 · 待机';
        $('demoAvatarState').dataset.tone = 'ok';
    }

    function render() {
        const pgm = SCENES[state.pgm] || SCENES.avatar_live;
        const pvw = SCENES[state.pvw] || SCENES.holding;
        const canTake = state.pgm !== state.pvw;

        document.body.dataset.onAir = 'true';
        document.body.dataset.recording = state.rec ? 'true' : 'false';
        document.body.dataset.transition = canTake ? 'armed' : 'idle';
        document.body.dataset.control = 'own';
        document.body.dataset.meeting = 'idle';

        paint('demoPgm', state.pgm);
        paint('demoPvw', state.pvw);
        $('demoProgramScene').textContent = pgm.label;
        $('demoPreviewScene').textContent = pvw.label;
        $('demoPreviewSummary').textContent = pvw.title ? pvw.title + ' · ' + pvw.text : (pvw.kind === 'image' ? '数字人信号' : (pvw.kind === 'none' ? '全黑画面' : ''));
        $('demoRuntimeProgram').textContent = pgm.label;
        $('demoRuntimePreview').textContent = pvw.label;

        $('demoProgramSync').textContent = '舞台已应用';
        $('demoProgramSync').dataset.tone = 'ok';
        $('demoPreviewStatus').textContent = '已确认';
        $('demoPreviewStatus').dataset.tone = 'ok';
        $('demoDirty').textContent = '预览已确认';

        document.querySelectorAll('.source[data-scene]').forEach((button) => {
            button.setAttribute('aria-pressed', String(button.dataset.scene === state.pvw));
            button.dataset.program = String(button.dataset.scene === state.pgm);
        });

        $('demoTake').disabled = !canTake;
        $('demoCommand').textContent = canTake ? '待切入节目 · ' + pvw.label : '预览与节目相同';
        $('demoHint').textContent = canTake ? '预览已确认，可以 TAKE' : '选择其他场景后可 TAKE';
        $('demoSafetyState').hidden = !state.safety;
        $('demoPanic').disabled = state.safety;
        $('demoRecover').disabled = !state.safety;
        renderChannel();
    }

    function showToast(message, isError) {
        const toast = $('demoToast');
        toast.textContent = message;
        toast.classList.toggle('is-error', !!isError);
        toast.classList.add('show');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => toast.classList.remove('show'), isError ? 4200 : 2600);
    }

    function flashTake() {
        document.body.classList.remove('take-flash');
        void document.body.offsetWidth;
        document.body.classList.add('take-flash');
        clearTimeout(takeFlashTimer);
        takeFlashTimer = setTimeout(() => document.body.classList.remove('take-flash'), 760);
    }

    function take() {
        if (state.pgm === state.pvw) return;
        const next = state.pvw;
        state.prev = state.pgm;
        state.pgm = next;
        state.safety = false;
        render();
        $('demoProgramSince').textContent = '切换于 ' + timeText();
        $('demoCommand').textContent = '已切到' + SCENES[next].label + ' · 确认完成';
        $('demoHint').textContent = 'TAKE 已完成，舞台画面已更新';
        flashTake();
        showToast('切播完成 · 已确认舞台画面');
    }

    function selectScene(scene) {
        if (!SCENES[scene]) return;
        state.pvw = scene;
        state.safety = false;
        render();
    }

    function rollback() {
        if (!state.prev) {
            showToast('暂无可回切画面', true);
            return;
        }
        const prev = state.prev;
        state.prev = state.pgm;
        state.pgm = prev;
        render();
        $('demoProgramSince').textContent = '切换于 ' + timeText();
        showToast('已回切到' + SCENES[prev].label);
    }

    function updateIndicator() {
        const checked = document.querySelector('input[name="demo-tab"]:checked');
        const strip = document.querySelector('.tab-strip');
        const indicator = $('demoTabIndicator');
        if (!checked || !strip || !indicator) return;
        const label = document.querySelector('label[for="' + checked.id + '"]');
        if (!label) return;
        indicator.style.width = label.offsetWidth + 'px';
        indicator.style.transform = 'translateX(' + label.offsetLeft + 'px)';
    }

    function setTab(id) {
        const radio = $(id);
        if (!radio) return;
        radio.checked = true;
        radio.dispatchEvent(new Event('change', {bubbles: true}));
    }

    function setMotion(letter, silent) {
        if (!MOTION_TEXT[letter]) letter = 'A';
        document.body.dataset.motion = letter;
        document.querySelectorAll('[data-motion-pick]').forEach((button) => {
            button.setAttribute('aria-pressed', String(button.dataset.motionPick === letter));
        });
        $('demoCaption').textContent = MOTION_TEXT[letter];
        try { localStorage.setItem('kunyu_motion_demo_v1', letter); } catch (err) { /* 隐私模式 */ }
        if (!silent) {
            setTimeout(replayEntrance, 80);
            setTimeout(updateIndicator, 100);
        }
    }

    function replayEntrance() {
        const selectors = '.demo-bar, .control-bar, .buses, .cues, .cut-bar, .activity, .channel-panel, .safety-panel, .speech';
        const elements = Array.from(document.querySelectorAll(selectors));
        elements.forEach((el) => { el.style.animation = 'none'; });
        void document.body.offsetWidth;
        elements.forEach((el) => { el.style.animation = ''; });
    }

    function openDialog(kind) {
        dialogKind = kind;
        const dialog = $('demoDialog');
        $('demoDialogTitle').textContent = kind === 'panic' ? '紧急遮断' : '恢复直播';
        $('demoDialogText').textContent = kind === 'panic'
            ? '会把节目切到安全待机、静音现场声音并隐藏字幕。'
            : '会回到数字人直播画面、恢复声音和字幕。';
        dialog.returnValue = '';
        if (!dialog.open) dialog.showModal();
    }

    function applyDialog() {
        if (dialogKind === 'panic') {
            state.pgm = 'holding';
            state.pvw = 'holding';
            state.muted = true;
            state.captions = false;
            state.safety = true;
            state.prev = null;
            render();
            $('demoProgramSince').textContent = '切换于 ' + timeText();
            showToast('安全画面已生效', true);
        } else {
            state.pgm = 'avatar_live';
            state.pvw = 'holding';
            state.muted = false;
            state.captions = true;
            state.safety = false;
            render();
            $('demoProgramSince').textContent = '切换于 ' + timeText();
            showToast('直播已恢复 · 声音和字幕已打开');
        }
    }

    function clearDemoTimers() {
        demoTimers.forEach((timer) => clearTimeout(timer));
        demoTimers = [];
    }

    function schedule(fn, ms) {
        demoTimers.push(setTimeout(fn, ms));
    }

    function playDemo() {
        clearDemoTimers();
        Object.assign(state, {pgm: 'avatar_live', pvw: 'holding', prev: null, rec: false, muted: false, captions: true, safety: false});
        const dialog = $('demoDialog');
        if (dialog.open) dialog.close('cancel');
        $('demoToast').classList.remove('show');
        setTab('tabCaptions');
        render();
        $('demoProgramSince').textContent = '切换于 ' + timeText();
        replayEntrance();

        schedule(() => selectScene('qa_card'), 500);
        schedule(take, 1400);
        schedule(() => setTab('tabPreflight'), 2300);
        schedule(() => showToast('预检 GO · 全部关键项通过'), 3100);
        schedule(() => { state.rec = true; render(); showToast('录制中 · 文件写入录像目录'); }, 3900);
        schedule(() => setTab('tabAudit'), 4800);
        schedule(() => setTab('tabCaptions'), 5600);
        schedule(() => selectScene('holding'), 6400);
    }

    function init() {
        let motion = 'A';
        try {
            const query = new URLSearchParams(location.search).get('motion');
            if (MOTION_TEXT[query]) motion = query;
            else {
                const stored = localStorage.getItem('kunyu_motion_demo_v1');
                if (MOTION_TEXT[stored]) motion = stored;
            }
        } catch (err) { /* 隐私模式 */ }
        setMotion(motion, true);
        setTab('tabCaptions');
        render();
        $('demoProgramSince').textContent = '切换于 ' + timeText();

        document.querySelectorAll('input[name="demo-tab"]').forEach((radio) => {
            radio.addEventListener('change', () => requestAnimationFrame(updateIndicator));
        });
        document.querySelectorAll('[data-motion-pick]').forEach((button) => {
            button.addEventListener('click', () => setMotion(button.dataset.motionPick));
        });
        document.querySelectorAll('.source[data-scene]').forEach((button) => {
            button.addEventListener('click', () => selectScene(button.dataset.scene));
        });

        $('demoTake').addEventListener('click', take);
        $('demoRollback').addEventListener('click', rollback);
        $('demoPlay').addEventListener('click', playDemo);
        $('demoReplay').addEventListener('click', replayEntrance);
        $('demoPanic').addEventListener('click', () => openDialog('panic'));
        $('demoRecover').addEventListener('click', () => openDialog('recover'));
        $('demoDialog').addEventListener('close', () => {
            if ($('demoDialog').returnValue === 'confirm') applyDialog();
        });

        $('demoAvatarToggle').addEventListener('click', () => showToast('演示模式：画面连接保持不变'));
        $('demoAudioToggle').addEventListener('click', () => {
            state.muted = !state.muted;
            render();
            showToast(state.muted ? '现场声音已静音' : '现场声音已恢复');
        });
        $('demoCaptionsToggle').addEventListener('click', () => {
            state.captions = !state.captions;
            render();
            showToast(state.captions ? '现场字幕已显示' : '现场字幕已隐藏');
        });
        $('demoRecToggle').addEventListener('click', () => {
            state.rec = !state.rec;
            render();
            showToast(state.rec ? '录制已开始' : '录制已停止');
        });
        $('demoSay').addEventListener('click', () => showToast('播报已发送 · 演示模式'));
        $('demoStop').addEventListener('click', () => showToast('已打断当前播报'));
        $('demoRelease').addEventListener('click', () => showToast('演示模式不交还控制'));
        $('demoMonitorToggle').addEventListener('change', (event) => {
            showToast(event.target.checked ? '节目监听已打开' : '节目监听已关闭');
        });

        document.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter' || !event.shiftKey) return;
            const tag = (event.target.tagName || '').toUpperCase();
            if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
            if ($('demoDialog').open) return;
            event.preventDefault();
            take();
        });

        if (window.ResizeObserver) {
            new ResizeObserver(() => requestAnimationFrame(updateIndicator)).observe(document.querySelector('.tab-strip'));
        }
        window.addEventListener('resize', () => requestAnimationFrame(updateIndicator));
        if (document.fonts && document.fonts.ready) {
            document.fonts.ready.then(() => requestAnimationFrame(updateIndicator));
        }

        const clock = () => { $('demoClock').textContent = timeText(); };
        clock();
        setInterval(clock, 1000);
        requestAnimationFrame(updateIndicator);
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
