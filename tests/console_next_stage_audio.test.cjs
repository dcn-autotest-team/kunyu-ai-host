// Offline regressions for console-next.html (#883) extracted from the real page.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'web', 'console-next.html'), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));
async function settle(rounds = 4) { for (let i = 0; i < rounds; i++) await tick(); }
function bounded(promise, label, ms = 500) {
    let timer;
    return Promise.race([promise,
        new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(label)), ms); })]).finally(() => clearTimeout(timer));
}

function surfaceHint() {
    const start = html.indexOf('let directorReportAt=0;');
    const end = html.indexOf('function directorBackgroundStage', start);
    assert.ok(start >= 0 && end > start, 'directorSurfaceHint slice missing');
    const context = {
        KunyuRehearsal: {status: () => ({lastError: null})},
        performance: {now: () => 0},
    };
    vm.createContext(context);
    vm.runInContext(html.slice(start, end) + '\nthis.hint=directorSurfaceHint;', context);
    return context.hint;
}

function speechHarness() {
    const start = html.indexOf('let sendingSpeech=null, cueWritable, cueGate;');
    const end = html.indexOf(' const noticeDialog=', start);
    assert.ok(start >= 0 && end > start, 'speech handler slice missing');
    const nodes = new Map();
    function node(id) {
        return {id, value: '', dataset: {}, disabled: false, textContent: '', title: '', attrs: {},
            addEventListener() {}, setAttribute(k, v) { this.attrs[k] = v; },
            removeAttribute(k) { delete this.attrs[k]; }, closest() { return null; }, parentNode: null,
            append() {}, click() {}};
    }
    for (const id of ['say', 'standby', 'speech', 'edit', 'cueModify']) nodes.set(id, node(id));
    nodes.get('edit').dataset.cueMode = 'editable';
    const row = {append() {}};
    nodes.get('speech').closest = () => row;
    nodes.get('speech').parentNode = row;
    const calls = [], notes = [];
    let pendingSay = null;
    const state = {stage: {online: true, page: 'index', stale: false},
        graphic: {program: {layout: 'full'}}, program: {scene: 'avatar_live'}, audio: {muted: false}};
    const context = {
        $: id => nodes.get(id),
        note: (message, tone) => notes.push([message, tone || 'info']),
        el: tag => ({tag, append() {}, style: {}}),
        button: text => ({textContent: text, onclick: null, title: ''}),
        rundownProblem: false,
        explicitAuthorityBlocked: () => false,
        rehearsalSafe: () => false,
        localScreen: null,
        formalEntry: false,
        meetingIsLive: data => !!(data?.brain && ['discussing', 'closing'].includes(data.brain.state)),
        stageAudioErrorText: message => String(message || '未收到大屏确认'),
        directorSurfaceHint: () => '',
        fetch: async () => ({ok: true, json: async () => ({data: {brain: {state: 'idle'}}})}),
        KunyuRehearsal: {
            state,
            status: () => ({writable: true, leaseId: 'lease-1', connected: true, stageOnline: true}),
            freshState: async () => state,
            stageAudio: (text, {stop = false} = {}) => {
                calls.push({text, stop});
                if (stop) {
                    const pending = pendingSay;
                    pendingSay = null;
                    if (pending) pending.reject(Object.assign(new Error('提醒已被停止'), {name: 'AbortError'}));
                    return Promise.resolve({stopped: true});
                }
                return new Promise((resolve, reject) => { pendingSay = {resolve, reject}; });
            },
            command: async (action, args) => { calls.push({action, args}); return {}; },
            post: async (url, body) => { calls.push({post: url, body}); return {}; },
        },
        AbortController,
    };
    vm.createContext(context);
    vm.runInContext(html.slice(start, end), context);
    return {
        nodes, calls, notes, state,
        resolveSay: data => { const p = pendingSay; pendingSay = null; p.resolve(data); },
        rejectSay: err => { const p = pendingSay; pendingSay = null; p.reject(err); },
        say(text) {
            nodes.get('speech').value = text;
            const pending = nodes.get('say').onclick();
            return settle().then(() => ({pending}));
        },
    };
}

function noticeHarness() {
    const start = html.indexOf('const MAX_NOTICE=320;');
    const end = html.indexOf('function noticeBlock', start);
    assert.ok(start >= 0 && end > start, 'notice limit slice missing');
    const noticeText = {
        value: '', selectionStart: 0, selectionEnd: 0, _sel: null,
        setSelectionRange(a, b) { this._sel = [a, b]; },
    };
    const context = {noticeText};
    vm.createContext(context);
    vm.runInContext(
        html.slice(start, end)
        + '\nthis.noticeLength=noticeLength;this.noticeClamp=noticeClamp;this.enforceNoticeLimit=enforceNoticeLimit;',
        context);
    return context;
}

test('directorSurfaceHint never dereferences a missing viewport', () => {
    const hint = surfaceHint();
    const state = viewport => ({revision: 3, stage: {online: true, stale: false, page: 'index',
        viewport, applied_revision: 3, last_seen_age_sec: 0}});
    const good = {visible: true, width: 1920, height: 1080};
    assert.equal(hint(state(good)), '');
    // Background/foreground opening proofs must still verify viewport geometry.
    assert.equal(hint(state({visible: false, width: 1920, height: 1080}), true), '');
    for (const viewport of [null, undefined,
        {visible: true, height: 1080}, {visible: true, width: 1920},
        {visible: true, width: 0, height: 1080}, {visible: true, width: 1920, height: 0},
        {visible: true, width: NaN, height: 1080}, {visible: true, width: 1920, height: null}]) {
        assert.equal(hint(state(viewport), true), '大屏待确认', `openingBackground ${JSON.stringify(viewport)}`);
        assert.equal(hint(state(viewport), false, true), '大屏待确认', `liveVisible ${JSON.stringify(viewport)}`);
        assert.equal(hint(state(viewport)), '大屏待确认');
    }
});

test('stopping while stage audio is synthesizing sends stage stop before interrupt', async () => {
    const h = speechHarness();
    const {pending: saying} = await h.say('提醒嘉宾还有一分钟');
    assert.deepEqual(h.calls, [{text: '提醒嘉宾还有一分钟', stop: false}]);
    await bounded(h.nodes.get('standby').onclick(), 'stop handler did not settle');
    await bounded(saying, 'say handler did not settle');
    await settle();
    assert.deepEqual(h.calls, [{text: '提醒嘉宾还有一分钟', stop: false}, {text: '', stop: true}]);
    assert.deepEqual(h.notes.map(n => n[0]), ['正在合成舞台播报…', '已停止舞台播报']);
});

test('late started ACK after stop does not claim the stage broadcast succeeded', async () => {
    const h = speechHarness();
    const {pending: saying} = await h.say('提醒嘉宾还有一分钟');
    h.resolveSay({started: true});
    await bounded(h.nodes.get('standby').onclick(), 'stop handler did not settle');
    await bounded(saying, 'say handler did not settle');
    await settle();
    assert.deepEqual(h.calls, [{text: '提醒嘉宾还有一分钟', stop: false}, {text: '', stop: true}]);
    assert.deepEqual(h.notes.map(n => n[0]), ['正在合成舞台播报…', '已停止舞台播报']);
});

test('stop after stage audio started still sends stage stop', async () => {
    const h = speechHarness();
    const {pending: saying} = await h.say('提醒嘉宾还有一分钟');
    h.resolveSay({started: true});
    await bounded(saying, 'say handler did not settle');
    await settle();
    assert.deepEqual(h.notes.map(n => n[0]), ['正在合成舞台播报…', '已通过舞台独立音轨发送播报']);
    await bounded(h.nodes.get('standby').onclick(), 'stop handler did not settle');
    await settle();
    assert.deepEqual(h.calls, [{text: '提醒嘉宾还有一分钟', stop: false}, {text: '', stop: true}]);
    assert.equal(h.notes.at(-1)[0], '已停止舞台播报');
});

test('failed stage audio clears the stage flag so stop falls back to interrupt', async () => {
    const h = speechHarness();
    const {pending: saying} = await h.say('提醒嘉宾还有一分钟');
    h.rejectSay(new Error('tts_error'));
    await bounded(saying, 'say handler did not settle');
    await settle();
    assert.ok(h.notes.at(-1)[0].startsWith('播报未生效'));
    await bounded(h.nodes.get('standby').onclick(), 'stop handler did not settle');
    await settle();
    assert.deepEqual(h.calls.map(c => c.action || (c.stop ? 'stage-stop' : 'stage-say')),
        ['stage-say', 'interrupt']);
    assert.equal(h.notes.at(-1)[0], '已打断当前播报');
});

test('voice reminder counts and clamps by Unicode code points, not UTF-16 units (#918)', () => {
    assert.doesNotMatch(html, /<textarea id="stageAudioText"[^>]*\bmaxlength\b/);
    const h = noticeHarness();
    assert.equal(h.noticeLength('😀'.repeat(161)), 161);
    assert.equal(h.noticeLength('字'.repeat(320)), 320);
    assert.equal(h.noticeLength(''), 0);

    const exact = h.noticeClamp('😀'.repeat(320));
    assert.equal(exact.trimmed, false);
    assert.equal(exact.value, '😀'.repeat(320));
    assert.equal(exact.value.length, 640);

    const over = h.noticeClamp('😀'.repeat(321));
    assert.equal(over.trimmed, true);
    assert.equal(over.value, '😀'.repeat(320));
    assert.equal([...over.value].length, 320);

    const mixed = h.noticeClamp('😀中'.repeat(161));
    assert.equal(mixed.trimmed, true);
    assert.equal(mixed.value, '😀中'.repeat(160));
    assert.equal([...mixed.value].length, 320);

    // Editing over the limit keeps the caret inside the clamped value and never splits a pair.
    h.noticeText.value = '😀'.repeat(320) + 'x';
    h.noticeText.selectionStart = h.noticeText.selectionEnd = 641;
    assert.equal(h.enforceNoticeLimit(), true);
    assert.equal(h.noticeText.value, '😀'.repeat(320));
    assert.deepEqual(h.noticeText._sel, [640, 640]);
    h.noticeText.value = '字'.repeat(321);
    h.noticeText.selectionStart = h.noticeText.selectionEnd = 10;
    assert.equal(h.enforceNoticeLimit(), true);
    assert.equal(h.noticeText.value, '字'.repeat(320));
    assert.deepEqual(h.noticeText._sel, [10, 10]);
});
