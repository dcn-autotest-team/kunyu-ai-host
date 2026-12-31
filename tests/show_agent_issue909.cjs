// Issue #909 regressions: ShowAgent pending desired / readOnly / applyProgram /
// pagehide-bfcache / viewer captions plus stage-control reconnect and ACK paths.
// Pure node:vm against the production scripts, deterministic clock, no server.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const agentSource = fs.readFileSync(path.join(root, 'web/assets/js/show-agent.js'), 'utf8');
const controlSource = fs.readFileSync(path.join(root, 'web/assets/js/stage-control.js'), 'utf8');

function createClock(start = 10000) {
    let now = start, seq = 0;
    const timers = new Map();
    function setTimeoutF(fn, ms) {
        const id = ++seq;
        timers.set(id, {at: now + Math.max(0, Number(ms) || 0), fn, interval: 0});
        return id;
    }
    function clearTimeoutF(id) { timers.delete(id); }
    function setIntervalF(fn, ms) {
        const id = ++seq;
        const interval = Math.max(1, Number(ms) || 10);
        timers.set(id, {at: now + interval, fn, interval});
        return id;
    }
    function clearIntervalF(id) { timers.delete(id); }
    function advance(ms) {
        const end = now + ms;
        for (;;) {
            let bestId = null, best = null;
            for (const [id, timer] of timers) {
                if (timer.at > end) continue;
                if (!best || timer.at < best.at || (timer.at === best.at && id < bestId)) {
                    best = timer; bestId = id;
                }
            }
            if (!best) break;
            now = best.at;
            if (best.interval) best.at = now + best.interval;
            else timers.delete(bestId);
            best.fn();
        }
        now = end;
    }
    return {
        now: () => now,
        timers,
        setTimeout: setTimeoutF,
        clearTimeout: clearTimeoutF,
        setInterval: setIntervalF,
        clearInterval: clearIntervalF,
        advance,
    };
}

function memoryStorage() {
    const map = new Map();
    return {
        getItem: k => (map.has(k) ? map.get(k) : null),
        setItem: (k, v) => map.set(k, String(v)),
        removeItem: k => map.delete(k),
        clear: () => map.clear(),
    };
}

function createDom() {
    const byId = new Map();
    const docListeners = new Map();
    function makeEl(id, tag) {
        const attrs = new Map();
        const classes = new Set();
        const el = {
            id: id || '',
            tagName: String(tag || 'div').toUpperCase(),
            style: {},
            dataset: {},
            hidden: false,
            textContent: '',
            children: [],
            parentNode: null,
            complete: true,
            naturalWidth: 100,
            naturalHeight: 100,
            videoWidth: 0,
            videoHeight: 0,
            readyState: 0,
            paused: true,
            srcObject: null,
            src: '',
            currentSrc: '',
            volume: 1,
            muted: false,
            _attrs: attrs,
            _classes: classes,
            className: '',
            classList: {
                contains: cls => classes.has(cls),
                add: (...items) => items.forEach(cls => classes.add(cls)),
                remove: (...items) => items.forEach(cls => classes.delete(cls)),
                toggle: (cls, force) => {
                    const on = force === undefined ? !classes.has(cls) : !!force;
                    if (on) classes.add(cls); else classes.delete(cls);
                    return on;
                },
            },
            appendChild(child) {
                child.parentNode = el;
                el.children.push(child);
                if (child.id) byId.set(child.id, child);
                return child;
            },
            prepend(child) {
                child.parentNode = el;
                el.children.unshift(child);
                if (child.id) byId.set(child.id, child);
                return child;
            },
            remove() {
                if (el.parentNode) {
                    const index = el.parentNode.children.indexOf(el);
                    if (index >= 0) el.parentNode.children.splice(index, 1);
                }
                if (el.id && byId.get(el.id) === el) byId.delete(el.id);
            },
            querySelector(selector) {
                if (!selector || selector[0] !== '.') return null;
                const wanted = selector.slice(1);
                const walk = node => {
                    for (const child of node.children) {
                        if (String(child.className || '').split(/\s+/).includes(wanted)
                                || child._classes.has(wanted)) return child;
                        const found = walk(child);
                        if (found) return found;
                    }
                    return null;
                };
                return walk(el);
            },
            querySelectorAll() { return []; },
            replaceChildren(...children) {
                el.children = [];
                children.forEach(child => el.appendChild(child));
            },
            addEventListener() {},
            removeEventListener() {},
            setAttribute(key, value) {
                attrs.set(key, String(value));
                if (key === 'hidden') el.hidden = true;
                if (key === 'src') el.src = String(value);
                if (key === 'class') {
                    el.className = String(value);
                    String(value).split(/\s+/).filter(Boolean).forEach(cls => classes.add(cls));
                }
            },
            removeAttribute(key) {
                attrs.delete(key);
                if (key === 'hidden') el.hidden = false;
            },
            hasAttribute(key) {
                return key === 'hidden' ? (el.hidden || attrs.has('hidden')) : attrs.has(key);
            },
            getAttribute(key) {
                if (key === 'src') return el.src || attrs.get(key) || null;
                return attrs.has(key) ? attrs.get(key) : null;
            },
            getBoundingClientRect() { return {width: 100, height: 100, left: 0, top: 0}; },
            getContext() { return {drawImage() {}}; },
            toDataURL() { return 'data:image/jpeg;base64,'; },
            play() { el.paused = false; return Promise.resolve(); },
            pause() { el.paused = true; },
            load() {},
            requestVideoFrameCallback() { return 0; },
        };
        if (id) byId.set(id, el);
        return el;
    }
    const body = makeEl('body', 'body');
    const head = makeEl('head', 'head');
    const html = makeEl('html', 'html');
    const audio = makeEl('audio', 'audio');
    const bigscreen = makeEl('bigscreen', 'div');
    bigscreen.hidden = true;
    const video = makeEl('video', 'video');
    video.readyState = 2; video.videoWidth = 1280; video.videoHeight = 720; video.paused = false;
    const bigscreenVideo = makeEl('bigscreenVideo', 'video');
    bigscreenVideo.readyState = 2;
    makeEl('vcLine', 'div');
    makeEl('vcPartial', 'div');
    makeEl('videoCaption', 'div');
    makeEl('bigscreenCaption', 'div');
    const document = {
        body, head, documentElement: html,
        fullscreenElement: null,
        readyState: 'loading',
        visibilityState: 'visible',
        hidden: false,
        title: '',
        getElementById: id => byId.get(id) || null,
        createElement: tag => makeEl('', tag),
        querySelector: selector => (selector && selector[0] === '.') ? body.querySelector(selector) : null,
        querySelectorAll: () => [],
        addEventListener(type, fn, opts) {
            if (!docListeners.has(type)) docListeners.set(type, []);
            docListeners.get(type).push({fn, once: !!(opts && opts.once)});
        },
        removeEventListener(type, fn) {
            const list = docListeners.get(type);
            if (!list) return;
            const index = list.findIndex(item => item.fn === fn);
            if (index >= 0) list.splice(index, 1);
        },
        _fire(type, event = {}) {
            const list = [...(docListeners.get(type) || [])];
            for (const item of list) {
                if (item.once) {
                    const current = docListeners.get(type) || [];
                    const index = current.indexOf(item);
                    if (index >= 0) current.splice(index, 1);
                }
                item.fn(event);
            }
        },
        _byId: byId,
    };
    return {document, byId, makeEl, audio, bigscreen, video, bigscreenVideo};
}

function createSandbox(overrides = {}) {
    const clock = createClock(overrides.start || 10000);
    const dom = createDom();
    const winListeners = new Map();
    const fetchCalls = [];
    const wsInstances = [];
    let fetchHandler = overrides.fetch || (() => Promise.resolve({
        ok: true, status: 200, json: () => Promise.resolve({code: 0, data: {}}),
    }));

    class FakeEvent {
        constructor(type, init) {
            this.type = type;
            Object.assign(this, init || {});
        }
    }
    class FakeCustomEvent extends FakeEvent {
        constructor(type, init) {
            super(type, init);
            this.detail = init && init.detail;
        }
    }
    class FakeWS {
        constructor(url) {
            this.url = String(url);
            this.readyState = 0;
            this.sent = [];
            this.bufferedAmount = 0;
            this.onopen = null;
            this.onmessage = null;
            this.onclose = null;
            this.onerror = null;
            wsInstances.push(this);
        }
        send(data) {
            this.sent.push(typeof data === 'string' ? JSON.parse(data) : data);
            return true;
        }
        close(code, reason) {
            this.readyState = 3;
            this.closeCode = code || 1000;
            this.closeReason = reason || '';
            if (this.onclose) this.onclose({code: this.closeCode, reason: this.closeReason});
        }
        open() {
            this.readyState = 1;
            if (this.onopen) this.onopen({});
        }
        message(message) {
            if (this.onmessage) this.onmessage({data: JSON.stringify(message)});
        }
    }
    FakeWS.CONNECTING = 0; FakeWS.OPEN = 1; FakeWS.CLOSING = 2; FakeWS.CLOSED = 3;

    const sandbox = {
        console,
        URL,
        URLSearchParams,
        Intl,
        Promise,
        setTimeout: clock.setTimeout,
        clearTimeout: clock.clearTimeout,
        setInterval: clock.setInterval,
        clearInterval: clock.clearInterval,
        Date: {now: () => clock.now()},
        performance: {now: () => clock.now()},
        document: dom.document,
        localStorage: memoryStorage(),
        sessionStorage: memoryStorage(),
        navigator: {},
        devicePixelRatio: 1,
        innerWidth: 1280,
        innerHeight: 720,
        location: {
            search: overrides.search || '',
            href: 'https://stage.test/index.html' + (overrides.search || ''),
            pathname: '/index.html',
            protocol: 'https:',
            host: 'stage.test',
        },
        fetch: (url, options) => {
            fetchCalls.push({url: String(url), options});
            return Promise.resolve().then(() => fetchHandler(String(url), options));
        },
        WebSocket: FakeWS,
        Event: FakeEvent,
        CustomEvent: FakeCustomEvent,
        MutationObserver: class {
            constructor(fn) { this.fn = fn; this.observed = []; }
            observe(target, opts) { this.observed.push({target, opts}); }
            disconnect() {}
        },
        requestAnimationFrame: cb => { cb(0); return 1; },
        cancelAnimationFrame() {},
        btoa: value => Buffer.from(String(value), 'binary').toString('base64'),
        atob: value => Buffer.from(String(value), 'base64').toString('binary'),
        crypto: {
            getRandomValues(arr) { for (let i = 0; i < arr.length; i++) arr[i] = i; return arr; },
            randomUUID: () => 'test-uuid',
        },
        addEventListener(type, fn, opts) {
            if (!winListeners.has(type)) winListeners.set(type, []);
            winListeners.get(type).push({fn, once: !!(opts && opts.once)});
        },
        removeEventListener(type, fn) {
            const list = winListeners.get(type);
            if (!list) return;
            const index = list.findIndex(item => item.fn === fn);
            if (index >= 0) list.splice(index, 1);
        },
        dispatchEvent(event) {
            const list = [...(winListeners.get(event.type) || [])];
            for (const item of list) item.fn(event);
            return true;
        },
        _fire(type, event = {}) {
            const list = [...(winListeners.get(type) || [])];
            for (const item of list) item.fn(event);
        },
    };
    sandbox.window = sandbox;
    sandbox.self = sandbox;
    sandbox.top = sandbox;
    for (const [key, value] of Object.entries(overrides.globals || {})) sandbox[key] = value;

    return {
        sandbox, clock, dom, fetchCalls, wsInstances,
        setFetch(handler) { fetchHandler = handler; },
        flush: () => new Promise(resolve => setImmediate(resolve)),
        fireWindow: (type, event = {}) => sandbox._fire(type, event),
    };
}

function loadAgent(overrides = {}) {
    const env = createSandbox(overrides);
    const seam = `
    window.__t = {
        st,
        applyDesired, actOnDesired, applyState, applyProgram, applyAudio, applyCaptions,
        applyBigscreen, applyGraphic, ensureOverlays, hideAllProgramOverlays, applyStandbyCover,
        pollStateOnce, requestFullState, handleServerHello, handleRegistered, handlePromote,
        tickStatus, enterStandby, promoteToStage, closeControl, startControl, connect,
        clearBlockingOverlaysLocal, handleCommand, statusPayload, emitCaption, trackSubtitle,
        installCaptionObserverFallback, installCaptionHook, confirmStageClip, stopStageClip,
        stageAudioCommand, hookBigscreenToggle, syncHomeProgramSurface, syncBlackoutSurface,
        reportOutput, backgroundCueReady, stopLoops, startLoops, captureFrame,
        setStageClip: value => { stageClip = value; },
        getStageClip: () => stageClip,
        getStageClipCaption: () => stageClipCaption,
        setStageAudioLease: value => { stageAudioLease = value; },
        setStageAudioKey: value => { stageAudioKey = value; },
    };
`;
    const source = agentSource.replace('    // ─── 对外接口', seam + '\n    // ─── 对外接口');
    assert.notEqual(source, agentSource, 'show-agent seam injection failed');
    vm.createContext(env.sandbox);
    vm.runInContext(source, env.sandbox);
    env.agent = env.sandbox.__t;
    env.ShowAgent = env.sandbox.ShowAgent;
    return env;
}

function loadControl(overrides = {}) {
    const env = createSandbox(overrides);
    vm.createContext(env.sandbox);
    vm.runInContext(controlSource, env.sandbox);
    env.StageControl = env.sandbox.StageControl;
    env.ws = env.wsInstances[0];
    assert.ok(env.ws, 'stage-control connects on load');
    return env;
}

function snapshot(overrides = {}) {
    return {
        revision: 7,
        program: {scene: 'avatar_live', data: {}},
        preview: {scene: 'avatar_live', data: {}},
        graphic: {preview: null, program: null},
        captions: {visible: true, mode: 'all'},
        audio: {muted: false},
        display: {bigscreen: false},
        avatar: {desired: 'disconnected', sessionid: null},
        meeting: {running: false},
        stage: {online: true},
        lease: {id: null, control_run: null, expires_at: 0},
        ...overrides,
    };
}

function fakeControlWs(env) {
    const ws = new env.sandbox.WebSocket('wss://stage.test/api/show/ws?role=stage');
    ws.readyState = env.sandbox.WebSocket.OPEN;
    return ws;
}

// ─── #909-1 pendingDesiredTimer ───────────────────────────────
test('#909-1 pending desired start is cancelled on yield, stop, close and pagehide', async () => {
    const cases = [
        ['enterStandby', env => env.agent.enterStandby(4008)],
        ['closeControl', env => env.agent.closeControl(false)],
        ['pagehide', env => env.fireWindow('pagehide', {persisted: false})],
        ['avatar_stop', async env => {
            const ws = fakeControlWs(env);
            env.agent.st.ws = ws;
            env.sandbox.stop = () => { env.sandbox.connState = 'idle'; };
            await env.agent.handleCommand({id: 'stop1', action: 'avatar_stop'}, ws);
        }],
    ];
    for (const [name, kill] of cases) {
        const env = loadAgent();
        const calls = [];
        env.sandbox.start = () => calls.push('start');
        env.sandbox.stop = () => calls.push('stop');
        env.sandbox.connState = 'idle';
        env.agent.st.avatarActionAt = env.clock.now();
        env.agent.applyDesired({desired: 'connected'});
        assert.equal(env.agent.st.pendingDesired, 'connected', name + ': pending desired scheduled');
        await kill(env);
        assert.equal(env.agent.st.pendingDesiredTimer, null, name + ': timer cleared immediately');
        env.clock.advance(4100);
        assert.deepEqual(calls, [], name + ': must not start after cancellation');
    }
});

test('#909-1 actOnDesired refuses viewer, standby and stopped states', () => {
    for (const state of ['viewer', 'standby', 'stopped']) {
        const env = loadAgent();
        const calls = [];
        env.sandbox.start = () => calls.push('start');
        env.sandbox.connState = 'idle';
        env.agent.st[state] = true;
        env.agent.actOnDesired('connected');
        assert.deepEqual(calls, [], state + ': actOnDesired must not start');
    }
});

test('#909-1 pending desired still runs when the window expires without cancellation', () => {
    const env = loadAgent();
    const calls = [];
    env.sandbox.start = () => calls.push('start');
    env.sandbox.connState = 'idle';
    env.agent.st.avatarActionAt = env.clock.now();
    env.agent.applyDesired({desired: 'connected'});
    env.clock.advance(4100);
    assert.deepEqual(calls, ['start']);
});

// ─── #909-2 readOnly viewer paths ─────────────────────────────
test('#909-2 viewer polling, full-state sync and registered stay read-only', async () => {
    const state = snapshot({
        revision: 9,
        display: {bigscreen: true},
        avatar: {desired: 'connected', sessionid: null},
    });
    const paths = [
        ['pollStateOnce', async env => { env.setFetch(() => Promise.resolve({ok: true, status: 200, json: () => Promise.resolve({code: 0, data: state})})); env.agent.pollStateOnce(); await env.flush(); }],
        ['requestFullState', async env => { env.setFetch(() => Promise.resolve({ok: true, status: 200, json: () => Promise.resolve({code: 0, data: state})})); env.agent.requestFullState(); await env.flush(); }],
        ['handleRegistered', async env => { env.agent.handleRegistered({state}); await env.flush(); }],
    ];
    for (const [name, run] of paths) {
        const env = loadAgent();
        const calls = [];
        env.sandbox.start = () => calls.push('start');
        env.sandbox.enterBigScreen = () => { calls.push('bigscreen'); };
        env.agent.st.viewer = true;
        env.agent.st.standby = true;
        await run(env);
        assert.deepEqual(calls, [], name + ': read-only display must not trigger stage actions');
        if (name === 'handleRegistered') {
            assert.equal(env.agent.st.standby, true, name + ': viewer standby must not be cleared');
        }
    }
});

// ─── #909-3 applyProgram failure safety ────────────────────────
test('#909-3 applyProgram failure still mutes audio, withholds receipt and retries same revision', async () => {
    const env = loadAgent();
    const mutedCalls = [];
    env.sandbox.applyViewerAudio = muted => {
        mutedCalls.push(!!muted);
        env.dom.audio.muted = !!muted;
    };
    env.sandbox.stageCoverAsset = () => { throw new Error('injected graphic render failure'); };
    const state = snapshot({
        revision: 3,
        program: {scene: 'holding', data: {title: '请稍候', cover_id: 'cover-1'}},
        audio: {muted: true},
        stage: {online: true},
    });
    let result;
    assert.doesNotThrow(() => {
        result = env.agent.applyState(state, {force: false, stageAuthority: true});
    });
    assert.equal(result, false);
    assert.equal(env.dom.audio.muted, true, 'safety mute must still be applied');
    assert.ok(mutedCalls.includes(true));
    assert.notEqual(env.agent.st.lastAppliedRevision, 3, 'failed program must not advance applied revision');
    assert.notEqual(env.ShowAgent.status().applied_revision, 3);

    // Same revision, non-force retry must not be considered stale once rendering works.
    env.sandbox.stageCoverAsset = () => '';
    const retried = env.agent.applyState(state, {force: false, stageAuthority: true});
    assert.equal(retried, true);
    assert.equal(env.agent.st.lastAppliedRevision, 3);
    assert.equal(env.agent.st.programScene, 'holding');
    assert.equal(env.ShowAgent.status().applied_revision, 3);
});

// ─── #909-4 pagehide / pageshow bfcache ────────────────────────
test('#909-4 pageshow(persisted) restores control after pagehide, respecting user stop and viewer role', () => {
    const env = loadAgent();
    env.agent.connect();
    const ws = env.wsInstances[env.wsInstances.length - 1];
    ws.readyState = env.sandbox.WebSocket.OPEN;
    env.fireWindow('pagehide', {persisted: true});
    assert.equal(env.agent.st.stopped, true);
    const before = env.wsInstances.length;
    env.fireWindow('pageshow', {persisted: true});
    assert.equal(env.agent.st.stopped, false, 'persisted pageshow must resume control');
    assert.ok(env.wsInstances.length > before, 'persisted pageshow must reconnect');

    // Non-persisted pageshow is a normal navigation, not a bfcache restore.
    const env2 = loadAgent();
    env2.agent.connect();
    env2.wsInstances[0].readyState = env2.sandbox.WebSocket.OPEN;
    env2.fireWindow('pagehide', {persisted: false});
    const before2 = env2.wsInstances.length;
    env2.fireWindow('pageshow', {persisted: false});
    assert.equal(env2.agent.st.stopped, true);
    assert.equal(env2.wsInstances.length, before2);

    // Explicit user close must stay closed across bfcache restoration.
    const env3 = loadAgent();
    env3.agent.closeControl(false);
    env3.fireWindow('pagehide', {persisted: true});
    env3.fireWindow('pageshow', {persisted: true});
    assert.equal(env3.agent.st.stopped, true);
    assert.equal(env3.wsInstances.length, 0);

    // A read-only display restored from bfcache must reconnect as a viewer.
    const env4 = loadAgent();
    env4.agent.st.viewer = true;
    env4.fireWindow('pagehide', {persisted: true});
    env4.fireWindow('pageshow', {persisted: true});
    const restored = env4.wsInstances[env4.wsInstances.length - 1];
    assert.ok(restored && restored.url.includes('role=viewer'), 'display stays read-only after bfcache');
    assert.equal(env4.agent.st.viewer, true);
});

// ─── #909-7 tickStatus old-shell mute fallback ─────────────────
test('#909-7 tickStatus fallback respects server, page and owner mute', () => {
    const env = loadAgent();
    env.agent.st.state = {audio: {muted: false}};
    env.agent.st.serverAudioMuted = true;
    env.agent.tickStatus();
    assert.equal(env.dom.audio.muted, true, 'server mute');

    const env2 = loadAgent();
    env2.agent.st.state = {audio: {muted: false}};
    env2.sandbox.__kunyuViewerAudio = {localMuted: true, owner: true, override: false};
    env2.agent.tickStatus();
    assert.equal(env2.dom.audio.muted, true, 'page mute');

    const env3 = loadAgent();
    env3.agent.st.state = {audio: {muted: false}};
    env3.sandbox.__kunyuViewerAudio = {localMuted: false, owner: false, override: false};
    env3.agent.tickStatus();
    assert.equal(env3.dom.audio.muted, true, 'owner mute');

    const env4 = loadAgent();
    env4.agent.st.state = {audio: {muted: false}};
    env4.agent.tickStatus();
    assert.equal(env4.dom.audio.muted, false, 'unmuted stays audible');
});

// ─── #909-8 reminder caption ownership ─────────────────────────
test('#909-8 stopping a voice reminder does not clear a newer host caption', () => {
    const env = loadAgent();
    const clearCalls = [];
    env.sandbox.showSubtitleCue = () => {};
    env.sandbox.clearSubtitles = () => {
        clearCalls.push('clear');
        // Mirror index.html clearSubtitles: any active cue is reported cancelled.
        env.agent.trackSubtitle({status: 'end', cancelled: true, text: ''}, '小泰', '');
    };
    const ws = fakeControlWs(env);
    env.agent.st.ws = ws;
    env.agent.st.state = {audio: {muted: false}, graphic: {program: null}, meeting: {running: true}};
    env.agent.setStageAudioKey('k');
    env.agent.setStageAudioLease({id: 'lease-1', expires_at: env.clock.now() + 60000});
    const clip = {
        ws, lease: 'lease-1', id: 'clip-1', controller: {abort() {}}, cancel() {},
        deadline: null, leaseTimer: null, pendingDeck: '', ready: false, meetingRunning: true,
        el: {paused: false, muted: false, onended: null, onerror: null, pause() {}, removeAttribute() {}, load() {}},
    };
    env.agent.setStageClip(clip);
    env.agent.confirmStageClip(clip, {text: '请各位嘉宾就座'});
    assert.equal(env.agent.getStageClipCaption(), true);

    // A new host sentence starts while the reminder is still playing.
    env.agent.trackSubtitle({status: 'start', text: '下面进入主题演讲'}, '小泰', '下面进入主题演讲');
    env.agent.stopStageClip('done');
    assert.deepEqual(clearCalls, [], 'new host caption must not be cleared');
    assert.equal(env.agent.st.speaking, true, 'host speaking state must not be cancelled');

    // Without a newer caption, the reminder caption still gets removed on stop.
    const env2 = loadAgent();
    const clearCalls2 = [];
    env2.sandbox.showSubtitleCue = () => {};
    env2.sandbox.clearSubtitles = () => { clearCalls2.push('clear'); };
    const ws2 = fakeControlWs(env2);
    env2.agent.st.ws = ws2;
    env2.agent.st.state = {audio: {muted: false}, graphic: {program: null}, meeting: {running: true}};
    env2.agent.setStageAudioKey('k');
    env2.agent.setStageAudioLease({id: 'lease-2', expires_at: env2.clock.now() + 60000});
    const clip2 = {
        ws: ws2, lease: 'lease-2', id: 'clip-2', controller: {abort() {}}, cancel() {},
        deadline: null, leaseTimer: null, pendingDeck: '', ready: false, meetingRunning: true,
        el: {paused: false, muted: false, onended: null, onerror: null, pause() {}, removeAttribute() {}, load() {}},
    };
    env2.agent.setStageClip(clip2);
    env2.agent.confirmStageClip(clip2, {text: '请各位嘉宾就座'});
    env2.agent.stopStageClip('done');
    assert.deepEqual(clearCalls2, ['clear']);
});

// ─── #909-9 bigscreen toggle home surface sync ─────────────────
test('#909-9 bigscreen enter, exit and fullscreenchange reconcile home program surface', async () => {
    const state = snapshot({
        revision: 11,
        program: {scene: 'lower_third', data: {name: '张三', title: '嘉宾'}},
        meeting: {running: false},
    });
    const env = loadAgent();
    env.sandbox.isPersonalStagePage = () => true;
    env.sandbox.enterBigScreen = async () => { env.dom.bigscreen.hidden = false; };
    env.sandbox.exitBigScreen = () => { env.dom.bigscreen.hidden = true; };
    env.agent.hookBigscreenToggle();
    env.agent.st.state = state;

    // Personal home without a bigscreen defers the stale lower-third.
    env.agent.applyProgram(state.program, state);
    env.agent.st.programScene = 'avatar_live';
    const overlay = env.dom.byId.get('showLowerThird');
    assert.ok(overlay, 'lower third overlay exists');
    overlay.style.display = 'none';

    await env.sandbox.enterBigScreen();
    await env.flush();
    assert.notEqual(overlay.style.display, 'none', 'enter shows deferred overlay');
    env.sandbox.exitBigScreen();
    await env.flush();
    assert.equal(overlay.style.display, 'none', 'exit hides deferred overlay');
    // A native fullscreen change directly (without wrapper) must reconcile too.
    overlay.style.display = 'flex';
    env.dom.document._fire('fullscreenchange', {});
    assert.equal(overlay.style.display, 'none', 'fullscreenchange reconciles');
});

// ─── live hidden background receipt: no timer/clock dependency ─
test('live hidden rundown ACK uses applied state + live media without frame/audio clock progress', () => {
    const env = loadAgent();
    const audioTrack = {readyState: 'live', enabled: true, muted: true};
    const videoTrack = {readyState: 'live', enabled: true, muted: false};
    env.dom.audio.paused = false;
    env.dom.audio.muted = false;
    env.dom.audio.volume = 1;
    env.dom.audio.readyState = 4;
    env.dom.audio.currentTime = 10; // frozen: hidden tab/idle track must not block
    env.dom.audio.srcObject = {getAudioTracks: () => [audioTrack]};
    env.dom.video.paused = false;
    env.dom.video.readyState = 4;
    env.dom.video.videoWidth = 1280;
    env.dom.video.videoHeight = 720;
    env.dom.video.srcObject = {getVideoTracks: () => [videoTrack]};
    env.sandbox.document.hidden = true;
    env.sandbox.document.visibilityState = 'hidden';
    env.sandbox.connState = 'connected';
    env.sandbox.sessionid = 'sid-1';
    env.sandbox.drivingState = 'live';
    env.sandbox.__kunyuViewerAudio = {avatarOwnerMuted: false, owner: true, override: false, localMuted: false};
    const state = snapshot({
        revision: 8,
        program: {scene: 'avatar_live', data: {rundown_id: 'run-1', cue_id: 'cue-2'}},
        graphic: {preview: null, program: null},
        meeting: {running: true, instance_id: 'inst-1'},
        avatar: {desired: 'connected', conn: 'connected', sessionid: 'sid-1', stalled: false},
        lease: {id: 'lease-1', control_run: 'run-1', expires_at: env.clock.now() + 60000},
        stage: {online: true, applied_revision: 8, viewport: {visible: false}},
        audio: {muted: false},
    });
    const ws = fakeControlWs(env);
    ws.readyState = env.sandbox.WebSocket.OPEN;
    env.agent.st.ws = ws;
    env.agent.st.accepted = true;
    env.agent.st.programScene = 'avatar_live';
    env.agent.st.lastAppliedRevision = 8;
    env.agent.st.state = state;
    env.agent.setStageAudioLease(state.lease);
    assert.equal(env.agent.backgroundCueReady(state), true, 'live hidden media with frozen clock is ready');
    env.agent.reportOutput(ws, state, null, true);
    const ack = ws.sent.find(m => m.type === 'rundown_applied' && m.revision === 8);
    assert.ok(ack, 'rundown_applied is sent without waiting for a throttled timer');
    env.dom.audio.paused = true;
    assert.equal(env.agent.backgroundCueReady(state), false, 'paused audio must not acknowledge');
    env.dom.audio.paused = false;
    env.agent.setStageAudioLease({id: 'lease-old', control_run: 'run-1', expires_at: env.clock.now() + 60000});
    assert.equal(env.agent.backgroundCueReady(state), false, 'stale lease must not acknowledge');
});

// ─── visibility change reports viewport immediately ────────────
test('stage visibilitychange sends a status update immediately for the new viewport', () => {
    const env = loadAgent();
    env.agent.connect();
    const ws = env.wsInstances[env.wsInstances.length - 1];
    ws.readyState = env.sandbox.WebSocket.OPEN;
    env.agent.st.ws = ws;
    env.agent.st.accepted = true;
    env.dom.document.hidden = true;
    env.dom.document.visibilityState = 'hidden';
    env.dom.document._fire('visibilitychange', {});
    const status = ws.sent.filter(m => m.type === 'status').pop();
    assert.ok(status, 'visibilitychange must publish a status immediately');
    assert.equal(status.data.viewport.visible, false);
});

// ─── #909-10 Esc clear applied_revision ────────────────────────
test('#909-10 Esc-local overlay clear stops reporting applied_revision', () => {
    for (const scene of ['holding', 'qa_card', 'lower_third']) {
        const env = loadAgent();
        const state = snapshot({
            revision: 5,
            program: {scene, data: scene === 'qa_card'
                ? {question: '问题'}
                : scene === 'lower_third' ? {name: '嘉宾', title: ''} : {title: '请稍候'}},
            meeting: {running: true},
        });
        env.agent.applyState(state, {force: true, stageAuthority: true});
        assert.equal(env.ShowAgent.status().applied_revision, 5, scene + ': initially applied');
        assert.equal(env.agent.clearBlockingOverlaysLocal(), true);
        assert.equal(env.ShowAgent.status().applied_revision, null, scene + ': Esc clear must not report applied');
    }
});

// ─── #909-11 viewer captions ───────────────────────────────────
test('#909-11 viewer never posts captions or installs caption observers', () => {
    const env = loadAgent();
    env.agent.st.viewer = true;
    env.agent.trackSubtitle({status: 'end', text: '观众屏不应该翻译', _remote_speech_id: 1}, '小泰', '观众屏不应该翻译');
    env.agent.emitCaption('直接发射字幕', '小泰', false, false);
    assert.equal(env.fetchCalls.filter(call => call.url.includes('/api/host/caption/translate')).length, 0);
    const captionMessages = env.wsInstances.flatMap(ws => ws.sent).filter(msg => msg.type === 'caption');
    assert.equal(captionMessages.length, 0);
    env.agent.installCaptionObserverFallback();
    assert.equal(env.agent.st.captionObserver, null);
});

// ─── #909-5 stage-control reconnect timer ──────────────────────
test('#909-5 stage-control reconnect_media timer is cancelled by stop, takeover and close', async () => {
    // stop_media cancels the pending reconnect start
    {
        const env = loadControl();
        env.ws.readyState = env.sandbox.WebSocket.OPEN;
        const calls = [];
        env.sandbox.start = () => calls.push('start');
        env.sandbox.stop = () => calls.push('stop');
        env.sandbox.connState = 'connected';
        env.ws.message({type: 'command', id: 'r1', action: 'reconnect_media', args: {}});
        await env.flush();
        env.ws.message({type: 'command', id: 's1', action: 'stop_media', args: {}});
        await env.flush();
        env.clock.advance(800);
        assert.deepEqual(calls, ['stop', 'stop'], 'stop_media must cancel pending reconnect start');
    }
    // 4009 takeover cancels the pending reconnect start
    {
        const env = loadControl();
        env.ws.readyState = env.sandbox.WebSocket.OPEN;
        const calls = [];
        env.sandbox.start = () => calls.push('start');
        env.sandbox.stop = () => calls.push('stop');
        env.sandbox.connState = 'connected';
        env.ws.message({type: 'command', id: 'r2', action: 'reconnect_media', args: {}});
        await env.flush();
        env.ws.onclose({code: 4009});
        env.clock.advance(800);
        assert.deepEqual(calls, ['stop'], 'takeover must cancel pending reconnect start');
    }
    // closeControl cancels the pending reconnect start
    {
        const env = loadControl();
        env.ws.readyState = env.sandbox.WebSocket.OPEN;
        const calls = [];
        env.sandbox.start = () => calls.push('start');
        env.sandbox.stop = () => calls.push('stop');
        env.sandbox.connState = 'connected';
        env.ws.message({type: 'command', id: 'r3', action: 'reconnect_media', args: {}});
        await env.flush();
        env.StageControl.close();
        env.clock.advance(800);
        assert.deepEqual(calls, ['stop'], 'close must cancel pending reconnect start');
    }
});

// ─── #909-6 stage-control record/audio/stop ACKs ───────────────
async function sendControlCommand(env, id, action, args = {}) {
    env.ws.message({type: 'command', id, action, args});
    await env.flush();
    await env.flush();
    const ack = env.ws.sent.find(msg => msg.type === 'ack' && msg.id === id);
    return ack;
}

test('#909-6 stage-control /record fallback rejects HTTP errors and malformed bodies', async () => {
    const env = loadControl();
    env.ws.readyState = env.sandbox.WebSocket.OPEN;
    env.sandbox.sessionid = 42;
    delete env.sandbox.setRecording;
    env.setFetch(() => Promise.resolve({ok: false, status: 500, json: () => Promise.resolve({code: 0})}));
    let ack = await sendControlCommand(env, 'rec-http', 'record_start');
    assert.ok(ack && ack.ok === false, 'HTTP 500 with code 0 must fail');

    env.setFetch(() => Promise.resolve({ok: true, status: 200, json: () => Promise.resolve({})}));
    ack = await sendControlCommand(env, 'rec-shape', 'record_start');
    assert.ok(ack && ack.ok === false, 'missing code must fail');

    env.setFetch(() => Promise.resolve({ok: true, status: 200, json: () => Promise.resolve({code: 0})}));
    ack = await sendControlCommand(env, 'rec-ok', 'record_start');
    assert.ok(ack && ack.ok === true, 'valid code 0 succeeds');
});

test('#909-6 stage-control missing DOM/handlers fail instead of false ACK and report real mute', async () => {
    const env = loadControl();
    env.ws.readyState = env.sandbox.WebSocket.OPEN;

    // Missing #audio must fail.
    env.dom.byId.delete('audio');
    let ack = await sendControlCommand(env, 'mute-missing', 'audio_mute_set', {muted: true});
    assert.ok(ack && ack.ok === false, 'missing #audio must not ACK success');

    // Real audio.muted is reported even when applyViewerAudio did not follow the request.
    const env2 = loadControl();
    env2.ws.readyState = env2.sandbox.WebSocket.OPEN;
    env2.sandbox.applyViewerAudio = () => { env2.dom.audio.muted = true; };
    ack = await sendControlCommand(env2, 'mute-real', 'audio_mute_set', {muted: false});
    assert.equal(ack.ok, true);
    assert.equal(ack.result.muted, true, 'ACK must report actual audio.muted');

    // Missing enableAudio / stop must fail.
    delete env2.sandbox.enableAudio;
    delete env2.sandbox.stop;
    ack = await sendControlCommand(env2, 'enable-missing', 'enable_audio');
    assert.ok(ack && ack.ok === false, 'missing enableAudio must not ACK success');
    ack = await sendControlCommand(env2, 'stop-missing', 'stop_media');
    assert.ok(ack && ack.ok === false, 'missing stop must not ACK success');
});

// ─── #909-12 stage-control cancelled subtitle / stale socket ACK ─
test('#909-12 stage-control ignores cancelled subtitles and does not ACK on an old socket', async () => {
    const env = loadControl();
    env.ws.readyState = env.sandbox.WebSocket.OPEN;
    env.sandbox.setCaptionsVisible = () => {};
    env.StageControl.onSubtitle({status: 'start'}, '小泰', '');
    env.StageControl.onSubtitle({status: 'end', cancelled: true}, '小泰', '被打断的句子');
    env.clock.advance(1000);
    await env.flush();
    const captions = env.ws.sent.filter(msg => msg.type === 'caption');
    assert.deepEqual(captions, [], 'cancelled subtitle must not be emitted');

    // A command resolved after the socket was replaced must not ACK on the new socket.
    const env2 = loadControl();
    env2.ws.readyState = env2.sandbox.WebSocket.OPEN;
    let resolveRecording;
    env2.sandbox.setRecording = () => new Promise(resolve => { resolveRecording = resolve; });
    env2.ws.message({type: 'command', id: 'stale', action: 'record_start', args: {}});
    await env2.flush();
    assert.ok(resolveRecording, 'record_start pending');
    env2.ws.onclose({code: 1000});
    env2.StageControl.start();
    const ws2 = env2.wsInstances[env2.wsInstances.length - 1];
    ws2.readyState = env2.sandbox.WebSocket.OPEN;
    ws2.sent.length = 0;
    resolveRecording({code: 0});
    await env2.flush();
    await env2.flush();
    const staleAcks = [...env2.wsInstances].flatMap(ws =>
        ws.sent.filter(msg => msg.type === 'ack' && msg.id === 'stale'));
    assert.deepEqual(staleAcks, [], 'old socket command must not ACK on the successor socket');
});

// ─── #909-13 viewer WS distinguishes standby stage from readonly display ────
test('#909-13 monitor/display viewers advertise capacity for stage candidates', () => {
    const monitor = loadAgent({search: '?role=viewer&director_monitor=1'});
    monitor.agent.connect();
    const mws = monitor.wsInstances[monitor.wsInstances.length - 1];
    assert.ok(mws && mws.url.includes('role=viewer'), 'monitor connects read-only');
    assert.ok(mws.url.includes('standby=0'), 'monitor never takes the stage slot');
    assert.ok(mws.url.includes('monitor=1'), 'server can exclude the read-only monitor');

    const display = loadAgent({search: '?role=viewer'});
    display.agent.connect();
    const dws = display.wsInstances[display.wsInstances.length - 1];
    assert.ok(dws && dws.url.includes('role=viewer'));
    assert.ok(dws.url.includes('standby=0'), 'explicit display page never takes the stage slot');
    assert.ok(!dws.url.includes('monitor=1'), 'plain viewer is not the director monitor');

    const standby = loadAgent();
    standby.agent.st.standby = true;
    standby.agent.connect('viewer');
    const sws = standby.wsInstances[standby.wsInstances.length - 1];
    assert.ok(sws && sws.url.includes('role=viewer'));
    assert.ok(sws.url.includes('standby=1'), 'demoted stage page advertises that it can take over');
    assert.ok(!sws.url.includes('monitor=1'));
});

// ─── #991 live speaking / meeting state must not be throttled to 1fps ───
test('#991 captureFrame uses live speaking and same-revision meeting state', () => {
    const frames = env => env.agent.st.ws.sent.filter(msg => msg.type === 'frame');
    const setup = (presenter = 'a924-glide-b') => {
        const env = loadAgent();
        env.sandbox.KunyuStagePresenter = {phase: () => 'listen', copyFrame: () => true, apply: () => {}};
        const ws = fakeControlWs(env);
        ws.readyState = env.sandbox.WebSocket.OPEN;
        env.agent.st.ws = ws;
        env.agent.st.state = snapshot({display: {presenter}});
        env.dom.video.srcObject = {};
        env.agent.st.canvas = {
            width: 0, height: 0,
            toDataURL: () => 'data:image/jpeg;base64,AAAA',
            getContext: () => ({drawImage() {}}),
        };
        env.agent.st.canvasCtx = {drawImage() {}};
        return env;
    };

    let env = setup();
    env.agent.captureFrame();
    assert.equal(frames(env).length, 1, 'idle first frame sends');
    env.clock.advance(300);
    env.agent.captureFrame();
    assert.equal(frames(env).length, 1, 'idle still throttled below 1fps');
    env.clock.advance(900);
    env.agent.captureFrame();
    assert.equal(frames(env).length, 2, 'idle resumes after one second');

    env = setup('tpl_t16');
    env.agent.trackSubtitle({status: 'start', text: '播报开始'}, '小泰', '播报开始');
    assert.equal(env.agent.st.speaking, true);
    env.agent.captureFrame();
    env.clock.advance(210);
    env.agent.captureFrame();
    assert.equal(frames(env).length, 2, 'native pre-meeting speech keeps 5fps');

    env = setup();
    env.agent.trackSubtitle({status: 'start', text: '播报开始'}, '小泰', '播报开始');
    env.agent.captureFrame();
    env.clock.advance(210);
    env.agent.captureFrame();
    assert.equal(frames(env).length, 2, 'A924 local speech keeps 5fps');

    env = setup();
    const base = snapshot({revision: 7, display: {presenter: 'a924-glide-b'}, meeting: {running: false}});
    env.agent.applyState(base, {force: true, stageAuthority: true});
    env.agent.st.state = base;
    const sameRevision = snapshot({revision: 7, display: {presenter: 'a924-glide-b'}, meeting: {running: true}});
    env.agent.applyState(sameRevision, {stageAuthority: true});
    assert.equal(env.agent.st.state.meeting.running, false, 'same-revision snapshot remains stale');
    env.agent.captureFrame();
    env.clock.advance(210);
    env.agent.captureFrame();
    assert.equal(frames(env).length, 2, 'A924 meeting listen keeps 5fps');
});
