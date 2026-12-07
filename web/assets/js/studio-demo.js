/* 科技演播室视觉概念 Demo：纯前端 mock，不接 API */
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
    const CONCEPTS = {
        space: 'S1 · 深空控制台：网格、红色扫描光、悬浮遥测',
        deck: 'S2 · 硬体切换台：金属机架、实体按键、LED tally',
        stage: 'S3 · 光幕演播厅：红色光幕、玻璃、留白',
    };
    const state = {
        pgm: 'avatar_live',
        pvw: 'holding',
        prev: null,
        ftb: false,
        panic: false,
        rec: false,
        muted: false,
        captions: true,
        rev: 91,
    };
    let toastTimer = null;
    let panicTimer = null;
    let playTimers = [];
    let dbTick = null;

    function pad(value) {
        return String(value).padStart(2, '0');
    }

    function clockParts() {
        const d = new Date();
        return {
            hms: pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()),
            tc: pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()) + ':' + pad(Math.floor(d.getMilliseconds() / 40)),
        };
    }

    function shortTime() {
        return clockParts().hms;
    }

    function paint(prefix, scene) {
        const info = SCENES[scene] || SCENES.avatar_live;
        const viewport = $(prefix + 'Viewport');
        const title = $(prefix + 'Title');
        const text = $(prefix + 'Text');
        if (!viewport) return;
        viewport.dataset.scene = scene;
        viewport.dataset.media = info.kind;
        if (title) title.textContent = info.kind === 'image' || info.kind === 'none' ? '' : (info.title || '');
        if (text) text.textContent = info.kind === 'image' || info.kind === 'none' ? '' : (info.text || '');
    }

    function setSignalRow(index, tone, value, buttonText) {
        const row = document.querySelectorAll('.signal-row')[index];
        if (!row) return;
        row.querySelector('.signal-led').dataset.tone = tone;
        const valueEl = row.querySelector('.signal-value');
        if (valueEl) valueEl.textContent = value;
        const button = row.querySelector('.signal-toggle');
        if (button) button.textContent = buttonText;
    }

    function render() {
        const pgm = SCENES[state.pgm] || SCENES.avatar_live;
        const pvw = SCENES[state.pvw] || SCENES.holding;
        const canTake = !state.panic && !state.ftb && state.pgm !== state.pvw;

        document.body.dataset.ftb = state.ftb ? 'true' : 'false';
        document.body.dataset.panic = state.panic ? 'true' : 'false';
        document.body.dataset.recording = state.rec ? 'true' : 'false';
        document.body.dataset.muted = state.muted ? 'true' : 'false';

        paint('studioPgm', state.pgm);
        paint('studioPvw', state.pvw);
        $('studioPgmScene').textContent = state.panic ? '安全待机' : state.ftb ? '黑场 / FTB' : pgm.label;
        $('studioPgmSince').textContent = '切换于 ' + ($('studioPgmSince').textContent.indexOf('切换于 ') === 0
            ? $('studioPgmSince').textContent.slice(4) : shortTime());
        $('studioPvwScene').textContent = pvw.label;
        $('studioPvwSummary').textContent = pvw.title ? pvw.title + ' · ' + pvw.text : (pvw.kind === 'image' ? '数字人信号' : (pvw.kind === 'none' ? '全黑画面' : ''));
        $('studioNextLabel').textContent = 'NEXT · ' + pvw.label;
        $('studioNextHint').textContent = state.panic ? '安全画面，先恢复直播'
            : state.ftb ? '已 FTB，先解除黑场'
                : state.pgm === state.pvw ? '预览与节目相同，先选下一场景'
                    : '预览已确认，可以 TAKE';
        $('studioArmed').textContent = state.panic || state.ftb ? 'HOLD' : state.pgm === state.pvw ? 'SAME' : 'ARMED';
        $('studioTake').disabled = !canTake;
        $('studioRollback').disabled = !state.prev;
        $('studioFtb').classList.toggle('is-active', state.ftb);
        $('studioFtb').setAttribute('aria-pressed', String(state.ftb));
        $('studioFtb').disabled = state.panic;
        $('studioPanic').hidden = state.panic;
        $('studioRecover').hidden = !state.panic;
        $('studioRecover').disabled = !state.panic;

        $('studioOnAirMode').textContent = state.panic ? 'SAFE' : state.ftb ? 'BLACK' : 'ON AIR';
        $('studioOnAir').dataset.mode = state.panic ? 'safe' : state.ftb ? 'ftb' : 'onair';
        $('studioPgmState').textContent = state.panic ? 'SAFE' : state.ftb ? 'BLACK' : 'ON AIR';
        $('studioPgmCover').textContent = state.panic ? 'SAFE / 安全待机' : 'FADE TO BLACK';
        $('studioPvwState').textContent = 'PREVIEW';
        $('studioRevChip').innerHTML = '<i></i>REV ' + state.rev;
        $('studioRev').textContent = state.rev;

        document.querySelectorAll('.rack-source').forEach((button) => {
            button.setAttribute('aria-pressed', String(button.dataset.scene === state.pvw));
            button.dataset.program = String(button.dataset.scene === state.pgm);
        });

        setSignalRow(0, 'ok', '已连接 · 待机', '断开');
        setSignalRow(1, state.muted ? 'warn' : 'ok', state.muted ? '已静音' : '有声', state.muted ? '恢复' : '静音');
        setSignalRow(2, state.captions ? 'ok' : 'muted', state.captions ? '显示中' : '已隐藏', state.captions ? '隐藏' : '显示');
        setSignalRow(3, state.rec ? 'bad' : 'muted', state.rec ? '录制中' : '未录制', state.rec ? '停止' : '录制');
        $('studioDb').textContent = state.muted ? '-∞ dB' : '-12.4 dB';
        $('studioCmd').textContent = state.panic ? 'panic · safe'
            : state.ftb ? 'ftb · black'
                : canTake ? 'standby ' + state.pvw + ' · preview ready'
                    : 'take ' + state.pgm + ' · applied';
    }

    function showToast(message, isError) {
        const toast = $('studioToast');
        toast.textContent = message;
        toast.classList.toggle('is-error', !!isError);
        toast.classList.add('show');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => toast.classList.remove('show'), isError ? 4200 : 2600);
    }

    function log(action, result, tone) {
        const list = $('studioLog');
        const parts = clockParts();
        const line = document.createElement('div');
        line.className = 'log-line';
        const time = document.createElement('span');
        time.className = 'log-time';
        time.textContent = parts.hms;
        const mark = document.createElement('span');
        mark.className = 'log-mark' + (tone === 'bad' ? ' bad' : tone === 'warn' ? ' warn' : '');
        mark.textContent = tone === 'bad' ? '×' : tone === 'warn' ? '!' : '✓';
        const body = document.createElement('span');
        body.className = 'log-body';
        const actionEl = document.createElement('b');
        actionEl.textContent = action;
        const resultEl = document.createElement('span');
        resultEl.textContent = ' · ' + result;
        body.append(actionEl, resultEl);
        line.append(time, mark, body);
        list.append(line);
        while (list.children.length > 8) list.removeChild(list.firstElementChild);
        list.scrollTop = list.scrollHeight;
    }

    function seedLog() {
        const list = $('studioLog');
        list.innerHTML = '';
        log('stage_hello', 'index.html · online');
        log('frame', '1080p50 · seq 004219');
        log('lease_renew', 'ok 1ms');
        log('lease_acquire', 'ok 2ms');
        log('preview_set', 'holding · ok 3ms');
        log('preflight', 'GO · 7 checks');
        log('stage_link', 'frame stable 25fps');
    }

    function makeTrace(container, count) {
        container.innerHTML = '';
        for (let i = 0; i < count; i += 1) {
            const bar = document.createElement('span');
            const base = 28 + Math.round(Math.abs(Math.sin(i * .42)) * 54);
            const jitter = Math.round(Math.random() * 16);
            bar.style.height = Math.min(100, base + jitter) + '%';
            bar.style.setProperty('--i', i);
            container.append(bar);
        }
    }

    function flashTake() {
        const take = $('studioTake');
        take.classList.remove('is-flashing');
        void take.offsetWidth;
        take.classList.add('is-flashing');
        setTimeout(() => take.classList.remove('is-flashing'), 700);
    }

    function take() {
        if ($('studioTake').disabled) return;
        state.prev = state.pgm;
        state.pgm = state.pvw;
        state.ftb = false;
        state.panic = false;
        state.rev += 1;
        render();
        $('studioPgmSince').textContent = '切换于 ' + shortTime();
        $('studioCmd').textContent = 'take ' + state.pgm + ' · applied';
        flashTake();
        log('take', state.pgm + ' · ok 3ms');
        showToast('切播完成 · 已确认舞台画面');
    }

    function selectScene(scene) {
        if (!SCENES[scene]) return;
        state.pvw = scene;
        render();
        $('studioCmd').textContent = 'standby ' + state.pvw + ' · preview ready';
        log('preview_set', state.pvw + ' · ok 3ms');
    }

    function rollback() {
        if (!state.prev) return;
        const prev = state.prev;
        state.prev = state.pgm;
        state.pgm = prev;
        state.ftb = false;
        state.panic = false;
        state.rev += 1;
        render();
        $('studioPgmSince').textContent = '切换于 ' + shortTime();
        $('studioCmd').textContent = 'rollback ' + state.pgm + ' · applied';
        log('rollback', state.pgm + ' · ok 2ms');
        showToast('已回切到' + SCENES[state.pgm].label);
    }

    function toggleFtb() {
        if (state.panic) return;
        state.ftb = !state.ftb;
        render();
        $('studioCmd').textContent = state.ftb ? 'ftb · black' : 'ftb · released';
        log('ftb', state.ftb ? 'black · ok' : 'released · ok');
        showToast(state.ftb ? '已切到 FTB 黑场' : 'FTB 已解除');
    }

    function triggerPanic() {
        state.panic = true;
        state.ftb = false;
        state.muted = true;
        state.captions = false;
        render();
        $('studioCmd').textContent = 'panic · safe';
        log('panic', 'safe · muted · captions off', 'bad');
        showToast('安全画面已生效', true);
    }

    function recover() {
        if (!state.panic) return;
        state.panic = false;
        state.muted = false;
        state.captions = true;
        state.ftb = false;
        state.pgm = 'avatar_live';
        state.pvw = 'holding';
        render();
        $('studioPgmSince').textContent = '切换于 ' + shortTime();
        $('studioCmd').textContent = 'recover · live';
        log('recover', 'avatar live · audio on · captions on');
        showToast('直播已恢复 · 声音和字幕已打开');
    }

    function startPanicHold(event) {
        if (state.panic) return;
        if (event && event.type === 'keydown' && event.repeat) return;
        event.preventDefault();
        const button = $('studioPanic');
        button.classList.add('is-holding');
        clearTimeout(panicTimer);
        panicTimer = setTimeout(() => {
            button.classList.remove('is-holding');
            triggerPanic();
        }, 420);
    }

    function cancelPanicHold() {
        clearTimeout(panicTimer);
        $('studioPanic').classList.remove('is-holding');
    }

    function setConcept(concept, silent) {
        if (!CONCEPTS[concept]) concept = 'space';
        document.body.dataset.concept = concept;
        $('studioConceptNote').textContent = CONCEPTS[concept];
        document.querySelectorAll('[data-concept-pick]').forEach((button) => {
            button.setAttribute('aria-pressed', String(button.dataset.conceptPick === concept));
        });
        try { localStorage.setItem('kunyu_studio_concept_v1', concept); } catch (err) { /* 隐私模式 */ }
        if (!silent) showToast('视觉概念：' + CONCEPTS[concept].split('：')[0]);
    }

    function setMotionTime() {
        const parts = clockParts();
        $('studioClock').textContent = parts.hms;
        $('studioTimecode').textContent = parts.tc;
        $('studioPgmTc').textContent = parts.tc;
        $('studioPvwTc').textContent = parts.tc;
        if (!state.muted) {
            const value = -12.4 + (Math.random() * 1.8 - .9);
            $('studioDb').textContent = value.toFixed(1) + ' dB';
        }
    }

    function makeBars(container, count) {
        container.innerHTML = '';
        for (let i = 0; i < count; i += 1) {
            const bar = document.createElement('span');
            bar.style.setProperty('--i', i);
            container.append(bar);
        }
    }

    function clearPlayTimers() {
        playTimers.forEach((timer) => clearTimeout(timer));
        playTimers = [];
    }

    function schedule(fn, ms) {
        playTimers.push(setTimeout(fn, ms));
    }

    function playDemo() {
        clearPlayTimers();
        Object.assign(state, {pgm: 'avatar_live', pvw: 'holding', prev: null, ftb: false, panic: false, rec: false, muted: false, captions: true, rev: 91});
        seedLog();
        render();
        $('studioPgmSince').textContent = '切换于 ' + shortTime();
        $('studioCmd').textContent = 'standby holding · preview ready';
        schedule(() => selectScene('qa_card'), 500);
        schedule(take, 1400);
        schedule(toggleFtb, 2600);
        schedule(toggleFtb, 3800);
        schedule(triggerPanic, 5000);
        schedule(recover, 6400);
        schedule(() => selectScene('holding'), 7200);
    }

    function init() {
        makeBars($('studioAudioBars'), 22);
        makeBars($('studioWave'), 24);
        makeTrace($('studioTrace'), 64);
        seedLog();

        let concept = 'space';
        try {
            const query = new URLSearchParams(location.search).get('concept');
            if (CONCEPTS[query]) concept = query;
            else {
                const stored = localStorage.getItem('kunyu_studio_concept_v1');
                if (CONCEPTS[stored]) concept = stored;
            }
        } catch (err) { /* 隐私模式 */ }
        setConcept(concept, true);
        render();
        $('studioPgmSince').textContent = '切换于 ' + shortTime();
        setMotionTime();
        setInterval(setMotionTime, 1000);

        document.querySelectorAll('[data-concept-pick]').forEach((button) => {
            button.addEventListener('click', () => setConcept(button.dataset.conceptPick));
        });
        document.querySelectorAll('.rack-source').forEach((button) => {
            button.addEventListener('click', () => selectScene(button.dataset.scene));
        });

        $('studioTake').addEventListener('click', take);
        $('studioRollback').addEventListener('click', rollback);
        $('studioFtb').addEventListener('click', toggleFtb);
        $('studioRecover').addEventListener('click', recover);
        $('studioPlay').addEventListener('click', playDemo);

        const panic = $('studioPanic');
        panic.addEventListener('pointerdown', startPanicHold);
        ['pointerup', 'pointerleave', 'pointercancel'].forEach((name) => panic.addEventListener(name, cancelPanicHold));
        panic.addEventListener('keydown', (event) => {
            if (event.key === ' ' || event.key === 'Enter') startPanicHold(event);
        });
        panic.addEventListener('keyup', (event) => {
            if (event.key === ' ' || event.key === 'Enter') cancelPanicHold();
        });
        panic.addEventListener('blur', cancelPanicHold);

        $('studioAudioToggle').addEventListener('click', () => {
            state.muted = !state.muted;
            render();
            log('audio_set', state.muted ? 'muted · ok' : 'unmuted · ok');
            showToast(state.muted ? '现场声音已静音' : '现场声音已恢复');
        });
        $('studioCaptionToggle').addEventListener('click', () => {
            state.captions = !state.captions;
            render();
            log('captions_set', state.captions ? 'visible · ok' : 'off · ok');
            showToast(state.captions ? '现场字幕已显示' : '现场字幕已隐藏');
        });
        $('studioRecToggle').addEventListener('click', () => {
            state.rec = !state.rec;
            render();
            log('record_' + (state.rec ? 'start' : 'stop'), 'ok');
            showToast(state.rec ? '录制已开始' : '录制已停止');
        });
        $('studioAvatarToggle').addEventListener('click', () => showToast('演示模式：画面连接保持不变'));

        document.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter' || !event.shiftKey) return;
            const tag = (event.target.tagName || '').toUpperCase();
            if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
            event.preventDefault();
            take();
        });
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
