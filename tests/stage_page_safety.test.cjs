// Offline regressions for stage page safety (#882): no browser, network or GPU.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const stageControl = fs.readFileSync(path.join(root, 'web/assets/js/stage-control.js'), 'utf8');
const indexHtml = fs.readFileSync(path.join(root, 'web/index.html'), 'utf8');

function between(text, start, end) {
    const i = text.indexOf(start);
    const j = text.indexOf(end, i + start.length);
    assert.ok(i >= 0 && j > i, `production boundaries missing: ${start} -> ${end}`);
    return text.slice(i, j);
}

function stageControlHarness() {
    const timeouts = new Map();
    const intervals = new Map();
    const sockets = [];
    let now = 0;
    let seq = 0;

    class FakeWebSocket {
        static CONNECTING = 0;
        static OPEN = 1;
        static CLOSING = 2;
        static CLOSED = 3;

        constructor(url) {
            this.url = url;
            this.readyState = FakeWebSocket.CONNECTING;
            this.sent = [];
            sockets.push(this);
        }
        send(payload) {
            this.sent.push(JSON.parse(payload));
        }
        close() {
            this.readyState = FakeWebSocket.CLOSING;
        }
        open() {
            this.readyState = FakeWebSocket.OPEN;
            this.onopen({});
        }
        fireClose(code) {
            this.readyState = FakeWebSocket.CLOSED;
            this.onclose({code});
        }
    }

    function setTimeoutFn(fn, delay) {
        const id = ++seq;
        timeouts.set(id, {fn, at: now + Math.max(0, Number(delay) || 0)});
        return id;
    }
    function clearTimeoutFn(id) { timeouts.delete(id); }
    function setIntervalFn(fn, delay) {
        const id = ++seq;
        const every = Math.max(1, Number(delay) || 1);
        intervals.set(id, {fn, every, at: now + every});
        return id;
    }
    function clearIntervalFn(id) { intervals.delete(id); }

    function advance(ms) {
        const target = now + ms;
        let guard = 0;
        for (;;) {
            let best = null;
            for (const [id, timer] of timeouts) {
                if (timer.at <= target && (!best || timer.at < best.at)) {
                    best = {kind: 'timeout', id, at: timer.at, ...timer};
                }
            }
            for (const [id, timer] of intervals) {
                if (timer.at <= target && (!best || timer.at < best.at)) {
                    best = {kind: 'interval', id, at: timer.at, ...timer};
                }
            }
            if (!best) break;
            if (++guard > 500) throw new Error('fake timer runaway');
            now = best.at;
            if (best.kind === 'timeout') {
                timeouts.delete(best.id);
                best.fn();
            } else {
                intervals.get(best.id).at += best.every;
                best.fn();
            }
        }
        now = target;
    }

    const sandbox = {
        console,
        URLSearchParams,
        WebSocket: FakeWebSocket,
        setTimeout: setTimeoutFn,
        clearTimeout: clearTimeoutFn,
        setInterval: setIntervalFn,
        clearInterval: clearIntervalFn,
        location: {search: '', protocol: 'http:', host: 'stage.test', pathname: '/index.html'},
        localStorage: {getItem: () => null, setItem() {}},
        document: {
            title: 'stage',
            visibilityState: 'visible',
            addEventListener() {},
            getElementById: () => null,
            createElement: () => ({getContext: () => ({}), toDataURL: () => ''}),
            body: {classList: {contains: () => false, add() {}, remove() {}}},
        },
        performance: {now: () => now},
        innerWidth: 1920,
        innerHeight: 1080,
    };
    sandbox.window = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(stageControl, sandbox);
    return {
        sandbox,
        sockets,
        advance,
        pendingTimeouts: () => timeouts.size,
        pendingIntervals: () => intervals.size,
    };
}

test('connect keeps a single socket while connecting or open', () => {
    const h = stageControlHarness();
    assert.equal(h.sockets.length, 1);
    h.sandbox.StageControl.start();
    assert.equal(h.sockets.length, 1, 'stage control must not open a second socket while CONNECTING');
    const ws = h.sockets[0];
    ws.open();
    h.sandbox.StageControl.start();
    assert.equal(h.sockets.length, 1, 'stage control must not open a second socket while OPEN');
});

test('close from a retired socket cannot stop the active loop or schedule reconnects', () => {
    for (const code of [1006, 4008, 4009, 4401]) {
        const h = stageControlHarness();
        const retired = h.sockets[0];
        h.sandbox.StageControl.close();
        h.sandbox.StageControl.start();
        assert.equal(h.sockets.length, 2);
        const active = h.sockets[1];
        active.open();
        const before = active.sent.length;
        retired.fireClose(code);
        assert.equal(h.pendingTimeouts(), 0, `stale close ${code} must not schedule a reconnect`);
        h.advance(2000);
        assert.ok(active.sent.length > before, `stale close ${code} must not stop the active status loop`);
        assert.equal(h.pendingTimeouts(), 0, `stale close ${code} must not leave timers behind`);
    }
});

test('reconnect and 4008 retry timers are tracked and cleared by close', () => {
    for (const code of [4008, 1006]) {
        const h = stageControlHarness();
        const ws = h.sockets[0];
        ws.fireClose(code);
        assert.equal(h.pendingTimeouts(), 1, `close ${code} should schedule one retry`);
        h.sandbox.StageControl.close();
        assert.equal(h.pendingTimeouts(), 0, `closeControl must cancel the retry timer for code ${code}`);
    }
});

test('starting a new connection cancels any pending retry timer', () => {
    const h = stageControlHarness();
    h.sockets[0].fireClose(1006);
    assert.equal(h.pendingTimeouts(), 1);
    h.sandbox.StageControl.start();
    assert.equal(h.sockets.length, 2);
    assert.equal(h.pendingTimeouts(), 0, 'new connect must clear the pending retry timer');
    h.advance(1500);
    assert.equal(h.sockets.length, 2, 'the old retry timer must not open a third socket');
});

function setupFrameFallback(createImageBitmap) {
    const stateSrc = between(indexHtml, 'let _frameFallback =', 'function frameFallbackBadge()');
    const pollSrc = between(indexHtml, 'function frameFallbackPoll()', 'window.__kunyuFrameFallback =');
    const timers = [];
    const sandbox = {
        console,
        Date: {now: () => 1700000000000},
        performance: {now: () => 0},
        document: {getElementById: () => null},
        _lowAudio: {connected: false},
        disableFrameFallback() { throw new Error('unexpected disableFrameFallback'); },
        frameFallbackCopy: () => '',
        setTimeout(fn, ms) { timers.push({fn, ms}); return timers.length; },
        clearTimeout() {},
        fetch: async () => ({
            status: 200,
            ok: true,
            headers: {
                get(name) {
                    if (name === 'X-Frame-Ts') return '123';
                    if (name === 'X-Frame-Source') return 'ws';
                    return '';
                },
            },
            blob: async () => ({size: 1}),
        }),
        createImageBitmap,
    };
    vm.createContext(sandbox);
    vm.runInContext(
        `${stateSrc}\n${pollSrc}\nglobalThis.__poll = frameFallbackPoll;\n`
        + 'globalThis.__state = _frameFallback;',
        sandbox,
    );
    return sandbox;
}

const tick = () => new Promise(resolve => setImmediate(resolve));
async function flush(rounds = 24) {
    for (let i = 0; i < rounds; i += 1) await tick();
}

test('frameFallbackPoll releases decoded bitmap when the fallback became stale', async () => {
    for (const reason of ['inactive', 'canvas-replaced']) {
        let resolveBitmap = null;
        let closed = 0;
        let drawn = 0;
        const h = setupFrameFallback(() => new Promise(resolve => {
            resolveBitmap = () => resolve({
                width: 16,
                height: 9,
                close() { closed += 1; },
            });
        }));
        const state = h.__state;
        const target = {
            width: 0,
            height: 0,
            getContext: () => ({drawImage() { drawn += 1; }}),
        };
        state.active = true;
        state.canvas = target;
        state.badge = {textContent: ''};
        state.lastTs = 0;
        state.inFlight = false;
        h.__poll();
        for (let i = 0; i < 24 && !resolveBitmap; i += 1) await tick();
        assert.ok(resolveBitmap, 'createImageBitmap was not reached');
        if (reason === 'inactive') state.active = false;
        else state.canvas = {width: 0, height: 0, getContext: () => ({drawImage() {}})};
        resolveBitmap();
        await flush();
        assert.equal(drawn, 0, `${reason}: stale bitmap must not be drawn`);
        assert.equal(closed, 1, `${reason}: stale ImageBitmap must be closed on early return`);
    }
});

test('frameFallbackPoll still draws and closes a fresh bitmap', async () => {
    let closed = 0;
    let drawn = 0;
    const h = setupFrameFallback(async () => ({
        width: 16,
        height: 9,
        close() { closed += 1; },
    }));
    const state = h.__state;
    state.active = true;
    state.canvas = {
        width: 0,
        height: 0,
        getContext: () => ({drawImage(bitmap) { drawn += 1; assert.equal(bitmap.width, 16); }}),
    };
    state.badge = {textContent: ''};
    state.lastTs = 0;
    state.inFlight = false;
    h.__poll();
    await flush();
    assert.equal(drawn, 1);
    assert.equal(closed, 1);
});
