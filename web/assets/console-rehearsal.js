(function () {
    'use strict';

    // This page has no transport. A cue, a request to cut and a simulated receipt
    // are separate objects so typing or pressing TAKE can't change the output early.
    const HOST = {scene: 'avatar_live', title: '', detail: ''};
    const SOURCES = {
        avatar_live: '主持人画面', lower_third: '嘉宾名牌', holding: '品牌待机',
    };
    function create(lesson = 'guest') {
        return {lesson, selected: null, preview: null, program: HOST, previous: [], pending: null,
            drafts: {
                lower_third: {scene: 'lower_third', title: '', detail: '产品负责人'},
                holding: {scene: 'holding', title: '请稍候', detail: '会议稍后继续'},
            }, received: false, playedGoal: false, complete: false, usedHint: false};
    }
    function draft(s) {
        if (!s.selected) return null;
        const d = s.drafts[s.selected];
        return {scene: d.scene, title: d.title.trim(), detail: d.detail.trim()};
    }
    function same(a, b) { return a === b || !!a && !!b && a.scene === b.scene && a.title === b.title && a.detail === b.detail; }
    function dirty(s) { return !!s.selected && !same(draft(s), s.preview); }
    function validation(s) {
        const d = draft(s);
        if (!d) return '先选一种信号源。';
        if (d.scene === 'lower_third' && !d.title) return '请填写嘉宾姓名。';
        if (!d.title && !d.detail) return '请填写标题或正文。';
        return '';
    }
    function apply(s) {
        if (s.complete || s.pending || validation(s)) return false;
        s.preview = draft(s);
        return true;
    }
    function takeBlock(s) {
        if (s.complete) return '已回到主持人画面。本场彩排完成。';
        if (s.pending) return '已下发，等待模拟舞台回执。';
        if (dirty(s)) return '草稿还没应用。重新打开素材，应用到预览后才能上屏。';
        if (!s.preview) return '还没有待播画面。先从信号源准备一张卡。';
        return same(s.program, s.preview) ? '这幅画面已经在节目输出。' : '';
    }
    function request(s, action) {
        if (s.complete || s.pending) return false;
        if (action === 'take' && !takeBlock(s)) s.pending = {action, target: s.preview};
        else if (action === 'rollback' && s.previous.length) s.pending = {action, target: s.previous[s.previous.length - 1]};
        else return false;
        return true;
    }
    function isGoal(s, card) {
        if (s.lesson === 'guest') return card?.scene === 'lower_third' && card.title === '林岚';
        return card?.scene === 'holding' && card.title === '茶歇十分钟';
    }
    function acknowledge(s) {
        const cut = s.pending;
        if (!cut) return;
        if (cut.action === 'take') {
            s.previous.push(s.program);
            if (s.previous.length > 20) s.previous.shift(); // Match the live desk's rollback history.
        } else s.previous.pop();
        s.program = cut.target;
        s.pending = null;
        s.received = true;
        if (cut.action === 'take' && isGoal(s, s.program)) s.playedGoal = true;
        if (cut.action === 'rollback' && s.playedGoal && s.program.scene === 'avatar_live') s.complete = true;
    }
    function direction(s) {
        const guest = s.lesson === 'guest';
        if (s.complete) return guest ? '你用待播准备了名牌，用节目输出核对了结果，也把画面交还给了主持人。'
            : (s.usedHint ? '茶歇卡已播出并回切。再练一次，可以试试不看提示。' : '你独立完成了待播、上屏和回切。');
        if (s.pending) return '口令已下发，等模拟舞台确认。此时不要重复切换。';
        if (isGoal(s, s.program)) return guest ? '名牌已经播出。介绍结束，请回到主持人画面。' : '茶歇结束，请把节目交还给主持人。';
        if (s.program.scene !== 'avatar_live') return '播出的不是这场需要的画面。先恢复主持人，再准备目标素材。';
        if (!dirty(s) && isGoal(s, s.preview)) return guest ? '上屏口令到了。核对待播预览中的「' + s.preview.title + '」，让观众看到这张名牌。'
            : '收到口令：茶歇开始。';
        if (guest && !dirty(s) && s.preview?.scene === 'lower_third') return '待播姓名是「' + s.preview.title + '」。这次登台的是林岚，先修正姓名；节目输出还没变。';
        if (s.preview && !dirty(s)) return guest ? '待播不是嘉宾名牌，可以重新准备。主持人画面还没变。' : '核对待播：需要一张标题为「茶歇十分钟」的品牌待机卡。';
        return guest ? '林岚准备上台。先备好一张嘉宾名牌，暂时别播。' : '请准备标题为「茶歇十分钟」的品牌待机卡，等口令播出，再回到主持人。';
    }
    function hint(s) {
        if (s.complete) return '在正式台上，拿到舞台回执后还要核对现场投影和外放。';
        if (s.pending) return '节目输出只在收到模拟回执后更新。';
        if (s.program.scene !== 'avatar_live') return '切换区的「回切」会恢复上一幅画面。';
        if (!dirty(s) && isGoal(s, s.preview)) return '待播预览还没有播出。核对后用「确认上屏」，再看节目输出。';
        return s.lesson === 'guest' ? '选「嘉宾名牌」，填写姓名，然后点「应用到预览」。节目输出仍应是主持人。'
            : '选「品牌待机」，把标题改为「茶歇十分钟」，应用到预览。';
    }

    if (typeof module !== 'undefined' && module.exports) module.exports = {create, dirty, validation, apply, takeBlock, request, acknowledge, direction};
    if (typeof document === 'undefined') return;

    const $ = id => document.getElementById(id);
    const desk = $('lessonDesk'), editor = $('lessonEditor'), buttons = [...document.querySelectorAll('[data-source]')];
    const write = (el, value) => { if (el.textContent !== value) el.textContent = value; };
    let state, timer, showHint = false;
    function bus(id, card, status) {
        const canvas = $(id + 'Canvas'), overlay = canvas.querySelector('.s-scene-card');
        canvas.dataset.scene = card?.scene || '';
        canvas.dataset.media = !card ? 'empty' : card.scene === 'lower_third' ? 'lower' : card.scene === 'holding' ? 'card' : 'image';
        canvas.querySelector('.monitor-img').hidden = !card || card.scene === 'holding';
        canvas.querySelector('.empty-preview').hidden = !!card;
        overlay.hidden = !card || card.scene === 'avatar_live';
        write(overlay.querySelector('.s-scene-title'), card ? card.title || (card.scene === 'holding' ? '请稍候' : '') : '');
        write(overlay.querySelector('.s-scene-text'), card?.detail || '');
        write($(id + 'Source'), card ? SOURCES[card.scene] : '尚未备播');
        write($(id + 'Status'), status);
    }
    function paint() {
        const s = state, guest = s.lesson === 'guest';
        write($('lessonNumber'), guest ? '彩排 01 / 02　·　跟着做' : '彩排 02 / 02　·　独立练习');
        write($('lessonTitle'), guest ? '嘉宾登台' : '会中茶歇');
        write($('lessonCue'), direction(s));
        $('nextLesson').hidden = !s.complete;
        write($('nextLesson'), guest ? '换个任务，自己来 →' : '再练一次');
        $('lessonHint').hidden = !showHint;
        $('hintToggle').setAttribute('aria-expanded', String(showHint));
        write($('hintToggle'), showHint ? '收起提示' : '给我一个提示');
        if (showHint) write($('lessonHint'), hint(s));
        for (const button of buttons) {
            button.disabled = s.complete || !!s.pending;
            button.setAttribute('aria-pressed', String(button.dataset.source === s.selected));
        }
        bus('pgm', s.program, s.pending ? '已下发 · 等待模拟回执' : s.received ? '模拟舞台已应用' : '初始画面 · 本机样例');
        bus('pvw', s.preview, dirty(s) ? '另有草稿 · 尚未应用' : same(s.preview, s.program) ? '与节目输出相同' : s.preview ? '已应用到待播' : '从信号源开始准备');
        const reason = takeBlock(s);
        $('take').setAttribute('aria-disabled', String(!!reason));
        write($('cutReason'), reason || '待播已就绪 · ' + (s.preview.title || SOURCES[s.preview.scene]));
        $('rollback').setAttribute('aria-disabled', String(s.complete || !s.previous.length || !!s.pending));
        write($('backReason'), s.previous.length ? '回到' + SOURCES[s.previous[s.previous.length - 1].scene] : '没有上一画面');
    }
    function validateEditor() {
        const message = validation(state);
        $('mainField').setAttribute('aria-invalid', String(!!message));
        $('applyPreview').disabled = !!message;
        write($('fieldHelp'), message || '应用后只更新待播，节目输出不会改变。');
    }
    function openEditor(scene) {
        if (!state || state.complete || state.pending) return;
        state.selected = scene;
        const d = state.drafts[scene], guest = scene === 'lower_third';
        write($('editorTitle'), '编辑' + SOURCES[scene]);
        write($('mainLabel'), guest ? '嘉宾姓名' : '标题');
        write($('detailLabel'), guest ? '头衔' : '正文');
        $('mainField').value = d.title;
        $('mainField').placeholder = guest ? '例如：林岚' : '输入画面标题';
        $('detailField').value = d.detail;
        validateEditor(); paint();
        editor.showModal();
        $('mainField').focus();
        $('mainField').select();
    }
    function send(action) {
        const s = state;
        if (!s || !request(s, action)) return;
        paint();
        timer = setTimeout(() => {
            if (state !== s) return;
            acknowledge(s); paint();
            if (s.complete && document.activeElement === $('rollback')) $('nextLesson').focus();
        }, 320);
    }
    function clear() {
        clearTimeout(timer);
        if (editor.open) editor.close();
        $('mainField').value = $('detailField').value = '';
        state = null; showHint = false;
    }
    function start(lesson, focus = true) {
        clear(); state = create(lesson);
        desk.hidden = $('exitLesson').hidden = false;
        $('ended').hidden = true;
        paint();
        if (focus) $('lessonTitle').focus();
    }
    function leave() {
        // Do not navigate to a console: the caller may already hold its lease.
        clear();
        bus('pgm', null, ''); bus('pvw', null, '');
        write($('lessonCue'), ''); write($('lessonHint'), '');
        desk.hidden = $('exitLesson').hidden = true;
        $('ended').hidden = false;
        $('exitTitle').focus();
    }

    buttons.forEach(b => b.addEventListener('click', () => openEditor(b.dataset.source)));
    $('editForm').addEventListener('input', () => {
        const d = state.drafts[state.selected];
        d.title = $('mainField').value; d.detail = $('detailField').value;
        validateEditor(); paint();
    });
    $('editForm').addEventListener('submit', e => {
        e.preventDefault();
        if (apply(state)) { editor.close(); paint(); }
    });
    $('closeEditor').addEventListener('click', () => editor.close());
    $('take').addEventListener('click', () => send('take'));
    $('rollback').addEventListener('click', () => send('rollback'));
    $('hintToggle').addEventListener('click', () => {
        showHint = !showHint;
        if (showHint) state.usedHint = true;
        paint();
    });
    $('nextLesson').addEventListener('click', () => start('break'));
    $('exitLesson').addEventListener('click', leave);
    $('again').addEventListener('click', () => start('guest'));
    document.addEventListener('keydown', e => {
        if (!state || e.isComposing) return;
        if (e.shiftKey && e.key === 'Enter') {
            e.preventDefault();
            if (!editor.open && !takeBlock(state)) $('take').focus();
        } else if (e.key === 'Escape' && !editor.open) {
            e.preventDefault(); leave();
        }
    });
    window.addEventListener('pagehide', clear);
    window.addEventListener('pageshow', e => { if (e.persisted) start('guest', false); });
    start('guest', false);
})();
