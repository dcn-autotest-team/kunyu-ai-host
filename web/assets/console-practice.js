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
        if (s.complete) return '本场已完成。';
        if (s.pending) return '已下发，等待模拟舞台回执。';
        if (dirty(s)) return '草稿尚未应用。';
        if (!s.preview) return '尚无待播画面。';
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
    // Progress comes from material actually applied to preview/program, never clicks.
    function step(s) {
        if (s.complete) return 4;
        if (s.program.scene !== 'avatar_live') return 3;
        return !dirty(s) && isGoal(s, s.preview) ? 2 : 1;
    }
    function direction(s) {
        const guest = s.lesson === 'guest';
        if (s.complete) return guest ? '已回到主持人，嘉宾登台彩排完成。' : '已独立完成茶歇切换。';
        if (s.pending) return '等待模拟回执，不要重复切换。';
        if (isGoal(s, s.program)) return '点「回切」，回到主持人画面。';
        if (s.program.scene !== 'avatar_live') return '画面不符。先回切，再更换待播素材。';
        if (step(s) === 2) return guest ? '核对待播姓名「林岚」，确认上屏。' : '茶歇开始：核对待播卡，确认上屏。';
        if (!dirty(s) && s.preview) return guest && s.preview.scene === 'lower_third'
            ? '先修正姓名：把名牌改为「林岚」。'
            : guest ? '请改用「嘉宾名牌」，填写林岚。' : '请把品牌待机标题改为「茶歇十分钟」。';
        return guest ? '给林岚准备一张「嘉宾名牌」。' : '准备一张标题为「茶歇十分钟」的品牌待机卡。';
    }
    function hint(s) {
        if (s.complete) return '正式播出时，还要核对现场投影和声音。';
        if (s.pending) return '收到模拟回执前，节目画面不会改变。';
        if (step(s) === 3) return '回切会恢复上一幅节目画面。';
        if (step(s) === 2) return '待播只有编导可见。确认上屏后看节目画面。';
        return s.lesson === 'guest' ? '填好姓名后点「应用到预览」。' : '修改品牌待机标题，再点「应用到预览」。';
    }

    if (typeof module !== 'undefined' && module.exports) module.exports = {create, dirty, validation, apply, takeBlock, request, acknowledge, direction, step};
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
        write($(id + 'Source'), card ? SOURCES[card.scene] : '');
        write($(id + 'Status'), status);
    }
    function paint() {
        const s = state, guest = s.lesson === 'guest';
        const current = step(s);
        write($('lessonNumber'), guest ? '第 1 场 · 跟着练' : '第 2 场 · 自己试');
        write($('lessonStep'), current === 4 ? '练习完成' : '第 ' + current + ' / 3 步 · ' + ['准备待播', '确认上屏', '回到主持人'][current - 1]);
        $('skipTask').hidden = !guest || s.complete;
        for (const el of [...buttons, $('take'), $('rollback')]) {
            const target = current === 1 ? el.dataset.source === (guest ? 'lower_third' : 'holding') :
                current === 2 ? el.id === 'take' : current === 3 && el.id === 'rollback';
            el.classList.toggle('lesson-target', !!(target && !s.pending));
        }
        write($('lessonTitle'), guest ? '嘉宾登台' : '会中茶歇');
        write($('lessonCue'), direction(s));
        $('nextLesson').hidden = !s.complete;
        write($('nextLesson'), guest ? '换个任务：会中茶歇 →' : '再练本场');
        $('lessonHint').hidden = !showHint;
        $('hintToggle').setAttribute('aria-expanded', String(showHint));
        write($('hintToggle'), showHint ? '收起提示' : '提示');
        if (showHint) write($('lessonHint'), hint(s));
        for (const button of buttons) {
            button.disabled = s.complete || !!s.pending;
            button.setAttribute('aria-pressed', String(button.dataset.source === s.selected));
        }
        bus('pgm', s.program, s.pending ? '已下发 · 等待模拟回执' : s.received ? '模拟舞台已应用' : '初始画面 · 本机样例');
        bus('pvw', s.preview, dirty(s) ? '另有草稿 · 尚未应用' : same(s.preview, s.program) ? '与节目输出相同' : s.preview ? '已应用到待播' : '');
        const reason = takeBlock(s);
        $('take').setAttribute('aria-disabled', String(!!reason));
        write($('cutReason'), s.pending || dirty(s) ? reason : '');
        $('rollback').setAttribute('aria-disabled', String(s.complete || !s.previous.length || !!s.pending));
        write($('backReason'), s.previous.length ? '回到' + SOURCES[s.previous[s.previous.length - 1].scene] : '没有上一画面');
    }
    function validateEditor() {
        const message = validation(state);
        $('mainField').setAttribute('aria-invalid', String(!!message));
        $('applyPreview').disabled = !!message;
        write($('fieldHelp'), message || '只更新待播，不会上屏。');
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
    function revealAction(id) {
        const button = $(id);
        button.focus({preventScroll: true});
        button.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'instant'});
    }
    function send(action) {
        const s = state;
        if (!s || !request(s, action)) return;
        paint();
        timer = setTimeout(() => {
            if (state !== s) return;
            acknowledge(s); paint();
            if (action === 'take' && step(s) === 3 &&
                (document.activeElement === $('take') || document.activeElement === document.body)) {
                revealAction('rollback');
            }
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
        if (apply(state)) {
            editor.close();
            paint();
            if (step(state) === 2) revealAction('take');
        }
    });
    $('closeEditor').addEventListener('click', () => editor.close());
    $('take').addEventListener('click', () => send('take'));
    $('rollback').addEventListener('click', () => send('rollback'));
    $('hintToggle').addEventListener('click', () => {
        showHint = !showHint;
        if (showHint) state.usedHint = true;
        paint();
    });
    $('skipTask').addEventListener('click', () => start('break'));
    $('nextLesson').addEventListener('click', () => start('break'));
    $('exitLesson').addEventListener('click', leave);
    $('again').addEventListener('click', () => start('guest'));
    document.addEventListener('keydown', e => {
        if (!state || e.isComposing) return;
        // A held confirm key must not also activate the next focused action.
        if (e.repeat && (e.key === 'Enter' || e.key === ' ') &&
            (e.target === $('take') || e.target === $('rollback'))) {
            e.preventDefault();
            return;
        }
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
