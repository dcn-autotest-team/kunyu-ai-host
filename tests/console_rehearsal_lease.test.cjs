// Offline lease/pagehide/sendCommand races for web/assets/js/console-rehearsal.js.
// Loads the real client in a vm with deterministic storage, Web Locks and fetch.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..');
const SCRIPT = fs.readFileSync(path.join(ROOT, 'web/assets/js/console-rehearsal.js'), 'utf8');
const ACTOR_KEY = 'kunyu_show_actor_v1';
const LEASE_KEY = 'kunyu_console_tab_control_v2';
const RETURN_KEY = 'kunyu_director_return_hint_v1:/console-next.html';
const now = () => Date.now();

function storage(initial = {}) {
    const map = new Map(Object.entries(initial));
    return {
        getItem: key => (map.has(key) ? map.get(key) : null),
        setItem: (key, value) => { map.set(key, String(value)); },
        removeItem: key => { map.delete(key); },
    };
}

function target() {
    const listeners = new Map();
    return {
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(fn);
        },
        dispatch(type, event = {}) {
            for (const fn of listeners.get(type) || []) fn(event);
        },
    };
}

function makeLocks({gate = false} = {}) {
    const held = new Map();
    const records = [];
    const locks = {
        gate,
        records,
        held: () => [...held.keys()],
        request(name, options, callback) {
            const record = {name, options, started: false, granted: false, released: false};
            records.push(record);
            return new Promise((resolve, reject) => {
                record._start = () => {
                    if (record.started) return;
                    record.started = true;
                    if (held.has(name)) {
                        Promise.resolve().then(() => {
                            try { resolve(callback(null)); } catch (err) { reject(err); }
                        });
                        return;
                    }
                    held.set(name, record);
                    Promise.resolve().then(async () => {
                        try {
                            record.granted = true;
                            const result = callback({name, mode: options?.mode});
                            // Like Web Locks: the held callback promise decides release.
                            resolve(await result);
                        } catch (err) {
                            reject(err);
                        } finally {
                            if (held.get(name) === record) held.delete(name);
                            record.released = true;
                        }
                    });
                };
                record.start = record._start;
                record.cancel = () => reject(new Error('lock_cancelled'));
                if (!locks.gate) record.start();
            });
        },
    };
    return locks;
}

function response(status, payload, headers = {}) {
    return {
        ok: status >= 200 && status < 300,
        status,
        headers: {get: name => headers[name.toLowerCase()] ?? null},
        json: async () => payload,
    };
}

function clone(value) {
    return JSON.parse(JSON.stringify(value));
}

function futureLease(id = 'lease-1', actor = 'actor-1') {
    return {id, actor, control_run: 'run-1', expires_at: now() + 300000};
}

function baseState(meetingRunning = true, lease = null) {
    return {
        revision: 5,
        lease: lease ? clone(lease) : null,
        meeting: {running: meetingRunning, state: meetingRunning ? 'discussing' : null},
        program: {scene: 'avatar_live'},
        stage: {online: false, stale: false},
    };
}

function mount({
    search = '?rehearsal=1&remote=1&token=fixture',
    initialLocal = {},
    initialSession = {},
    sharedLocal = null,
    sharedLocks = null,
    state = baseState(),
    navType = 'reload',
    gateLocks = false,
    onReturn = null,
    onCommand = null,
    referrer = '',
} = {}) {
    const local = sharedLocal || storage(initialLocal);
    const session = storage(initialSession);
    const win = target();
    const doc = target();
    doc.hidden = false;
    doc.referrer = referrer;
    doc.body = {appendChild() {}};
    const location = {
        pathname: '/console-next.html',
        search,
        hostname: '127.0.0.1',
        origin: 'http://127.0.0.1:8010',
        href: 'http://127.0.0.1:8010/console-next.html' + search,
    };
    win.location = location;
    win.document = doc;
    win.localStorage = local;
    win.sessionStorage = session;
    win.crypto = {randomUUID: () => 'cmd-' + Math.random().toString(16).slice(2)};
    const locks = sharedLocks || makeLocks({gate: gateLocks});
    let currentState = state;
    const requests = [];
    async function fetch(pathname, options = {}) {
        const request = {
            path: String(pathname),
            method: options.method || 'GET',
            body: typeof options.body === 'string' ? JSON.parse(options.body) : options.body,
            leaseAtCall: session.getItem(LEASE_KEY),
            hintAtCall: local.getItem(RETURN_KEY),
            options,
        };
        requests.push(request);
        if (request.path.endsWith('/api/show/state') && request.method === 'GET') {
            return response(200, {code: 0, data: clone(currentState)});
        }
        if (request.path.endsWith('/api/show/command') && request.method === 'POST') {
            if (onCommand) return onCommand(request, response);
            const next = clone(currentState);
            if (request.body?.action === 'lease_release') next.lease = null;
            if (request.body?.action === 'lease_acquire' || request.body?.action === 'lease_takeover') {
                next.lease = futureLease('lease-acquired', request.body.actor || 'actor-1');
            }
            currentState = next;
            const headers = ['lease_acquire', 'lease_takeover'].includes(request.body?.action)
                ? {'x-kunyu-return-enabled': '1'} : {};
            return response(200, {code: 0, data: {lease_id: next.lease?.id, state: next, duplicate: false}}, headers);
        }
        if (request.path.endsWith('/api/show/director-return') && request.method === 'POST') {
            if (onReturn) return onReturn(request, response);
            const lease = currentState.lease || futureLease();
            return response(200, {code: 0, data: {
                actor: lease.actor, lease_id: lease.id, state: clone(currentState),
            }}, {'x-kunyu-return-enabled': '1', 'x-kunyu-live-return': '1'});
        }
        return response(404, {code: 'not_found', message: request.path});
    }
    const context = vm.createContext({
        window: win,
        document: doc,
        location,
        navigator: {locks},
        localStorage: local,
        sessionStorage: session,
        URLSearchParams,
        URL,
        performance: {now: () => Date.now(), getEntriesByType: () => [{type: navType}]},
        fetch,
        setTimeout: () => 0,
        clearTimeout: () => {},
        setInterval: () => 0,
        clearInterval: () => {},
        AbortController,
        console,
    });
    vm.runInContext(SCRIPT, context);
    const api = win.KunyuRehearsal;
    api.start();
    return {
        api,
        win,
        doc,
        locks,
        requests,
        local,
        session,
        setState: next => { currentState = next; },
        getState: () => currentState,
    };
}

async function flush(rounds = 12) {
    for (let i = 0; i < rounds; i++) await new Promise(resolve => setImmediate(resolve));
}

function commands(app) {
    return app.requests.filter(req => req.path.endsWith('/api/show/command') && req.method === 'POST');
}

test('meeting pagehide keeps the lease for private continuation instead of releasing it', async () => {
    const lease = futureLease();
    const app = mount({
        state: baseState(true, lease),
        initialSession: {[ACTOR_KEY]: lease.actor, [LEASE_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '',
        })},
        initialLocal: {[RETURN_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '', live: true,
        })},
    });
    await app.api.refresh();
    assert.equal(app.api.status().writable, true);
    app.win.dispatch('pagehide', {persisted: false});
    await flush();
    assert.deepEqual(commands(app), [], 'meeting refresh/close must not send lease_release');
    assert.equal(app.session.getItem(LEASE_KEY), '', 'local copyable lease is cleared before reload');
    assert.ok(app.local.getItem(RETURN_KEY), 'non-secret hint stays so reload can ask for private proof');
});

test('meeting pagehide with a handback-only hint keeps the local lease for reload', async () => {
    const lease = futureLease();
    const app = mount({
        state: baseState(true, lease),
        initialSession: {[ACTOR_KEY]: lease.actor, [LEASE_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '',
        })},
        initialLocal: {[RETURN_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '', live: false,
        })},
    });
    await app.api.refresh();
    assert.equal(app.api.status().writable, true);
    app.win.dispatch('pagehide', {persisted: false});
    await flush();
    assert.deepEqual(commands(app), [], 'meeting refresh must not release the public lease');
    assert.ok(app.session.getItem(LEASE_KEY), 'same-tab local lease survives when no live proof exists');
    assert.ok(app.local.getItem(RETURN_KEY));
});

test('meeting reload with a handback-only hint restores the same local lease without private proof', async () => {
    const lease = futureLease();
    const app = mount({
        state: baseState(true, lease),
        initialSession: {[ACTOR_KEY]: lease.actor, [LEASE_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '',
        })},
        initialLocal: {[RETURN_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '', live: false,
        })},
    });
    await app.api.refresh();
    const returned = app.requests.filter(req => req.path.endsWith('/api/show/director-return'));
    assert.equal(returned.length, 0, 'no-token/legacy hints must not call the private endpoint');
    assert.equal(app.api.status().writable, true);
    assert.equal(app.api.state.lease.id, lease.id, 'same lease id is retained');
    assert.deepEqual(commands(app), []);
});

test('meeting reload continues the same lease through the private proof endpoint', async () => {
    const lease = futureLease();
    const app = mount({
        state: baseState(true, lease),
        initialSession: {[ACTOR_KEY]: lease.actor},
        initialLocal: {[RETURN_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '', live: true,
        })},
    });
    await app.api.refresh();
    const returned = app.requests.filter(req => req.path.endsWith('/api/show/director-return'));
    assert.equal(returned.length, 1);
    assert.equal(returned[0].options.headers['X-Kunyu-Director-Return'], '1');
    assert.equal(app.api.status().writable, true);
    assert.equal(app.api.state.lease.id, lease.id, 'same lease id is retained');
    assert.equal(JSON.parse(app.local.getItem(RETURN_KEY)).live, true,
        'a successful live return keeps the hint live for the next reload');
    assert.deepEqual(commands(app), []);
});

test('meeting reload without the real private proof gets 403 and stays read-only', async () => {
    const lease = futureLease();
    const app = mount({
        state: baseState(true, lease),
        initialSession: {[ACTOR_KEY]: lease.actor},
        initialLocal: {[RETURN_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '', live: true,
        })},
        onReturn: (_req, respond) => respond(403, {code: 'return_unavailable', message: 'denied'}),
    });
    await app.api.refresh();
    const returned = app.requests.filter(req => req.path.endsWith('/api/show/director-return'));
    assert.equal(returned.length, 1);
    assert.equal(app.api.status().writable, false);
    assert.equal(app.local.getItem(RETURN_KEY), null, 'denied proof clears the local hint');
});

test('pre-meeting pagehide releases through the relative command after clearing local state', async () => {
    const lease = futureLease();
    const app = mount({
        state: baseState(false, lease),
        initialSession: {[ACTOR_KEY]: lease.actor, [LEASE_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '',
        })},
        initialLocal: {},
    });
    await app.api.refresh();
    assert.equal(app.api.status().writable, true);
    app.win.dispatch('pagehide', {persisted: false});
    await flush();
    const posted = commands(app);
    assert.equal(posted.length, 1);
    assert.equal(posted[0].path, './api/show/command', 'prefix-safe relative path');
    assert.equal(posted[0].body.action, 'lease_release');
    assert.equal(posted[0].body.lease_id, lease.id);
    assert.equal(posted[0].leaseAtCall, '', 'local lease cleared before release fetch');
    assert.equal(posted[0].hintAtCall, null);
});

test('bfcache pagehide sends nothing and keeps the local lease and lock', async () => {
    const lease = futureLease();
    const app = mount({
        state: baseState(true, lease),
        initialSession: {[ACTOR_KEY]: lease.actor, [LEASE_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '',
        })},
        initialLocal: {[RETURN_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '',
        })},
    });
    await app.api.refresh();
    assert.equal(app.api.status().writable, true);
    app.win.dispatch('pagehide', {persisted: true});
    await flush();
    assert.deepEqual(commands(app), []);
    assert.ok(app.session.getItem(LEASE_KEY));
    assert.ok(app.local.getItem(RETURN_KEY));
    assert.equal(app.locks.held().length, 1, 'bfcache keeps its tab lock');
});

test('sendCommand rechecks controlVersion after await ownTab and posts nothing', async () => {
    const app = mount({state: baseState(true), gateLocks: true});
    await app.api.refresh();
    const pending = app.api.acquire();
    await flush();
    assert.equal(app.locks.records.length, 1);
    app.api.forgetControl();
    app.locks.records[0].start();
    await assert.rejects(pending, /播控状态已变化/);
    await flush();
    assert.deepEqual(commands(app), [], 'stale acquire must not create an orphan server lease');
    assert.equal(app.locks.held().length, 0, 'lock is dropped when the awaited acquire is abandoned');
});

test('sendCommand rechecks departed after await ownTab and posts nothing', async () => {
    const app = mount({state: baseState(true), gateLocks: true});
    await app.api.refresh();
    const pending = app.api.acquire();
    await flush();
    assert.equal(app.locks.records.length, 1);
    app.win.dispatch('pagehide', {persisted: false});
    app.locks.records[0].start();
    await assert.rejects(pending, /播控状态已变化/);
    await flush();
    assert.deepEqual(commands(app), [], 'page departure must cancel the waiting acquire');
    assert.equal(app.locks.held().length, 0, 'lock is dropped when the page departs');
});

test('sendCommand does not post when waiting for the tab lock is cancelled', async () => {
    const app = mount({state: baseState(true), gateLocks: true});
    await app.api.refresh();
    const pending = app.api.acquire();
    await flush();
    assert.equal(app.locks.records.length, 1);
    app.locks.records[0].cancel();
    await assert.rejects(pending, /播控锁/);
    await flush();
    assert.deepEqual(commands(app), []);
});

test('concurrent ownTab callers serialize to one same-name lock request', async () => {
    const lease = futureLease();
    const app = mount({
        state: baseState(true, lease),
        initialSession: {[ACTOR_KEY]: lease.actor, [LEASE_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '',
        })},
        initialLocal: {[RETURN_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '',
        })},
    });
    await app.api.refresh();
    assert.equal(app.api.status().writable, true);
    app.locks.records.length = 0;
    app.locks.gate = true;
    app.win.dispatch('pagehide', {persisted: false});
    app.win.dispatch('pageshow', {persisted: false});
    // pageshow already started a refresh; acquire() races it on the same tab lock.
    const acquired = app.api.acquire().catch(err => err);
    await flush();
    const sameName = app.locks.records.filter(rec => rec.name.endsWith(':' + lease.actor));
    assert.equal(sameName.length, 1, 'concurrent callers share one in-flight lock request');
    for (const rec of app.locks.records) rec.start();
    await Promise.allSettled([acquired]);
    await flush();
});

test('same-actor duplicate tab explicit takeover rotates actor instead of deadlocking on the tab lock', async () => {
    const old = futureLease('lease-old', 'console-next-same');
    const sharedLocal = storage({[RETURN_KEY]: JSON.stringify({
        id: old.id, actor: old.actor, run: old.control_run, session: '',
    })});
    const sharedLocks = makeLocks();
    const first = mount({
        state: baseState(true, old),
        sharedLocal, sharedLocks,
        initialSession: {[ACTOR_KEY]: old.actor, [LEASE_KEY]: JSON.stringify({
            id: old.id, actor: old.actor, run: old.control_run, session: '',
        })},
    });
    await first.api.refresh();
    assert.equal(first.api.status().writable, true);
    assert.ok(sharedLocks.held().some(name => name.endsWith(':' + old.actor)));

    // A duplicated tab inherits the same sessionStorage actor and therefore
    // competes for the same per-actor Web Lock.
    const second = mount({
        state: baseState(true, old),
        sharedLocal, sharedLocks,
        initialSession: {[ACTOR_KEY]: old.actor, [LEASE_KEY]: JSON.stringify({
            id: old.id, actor: old.actor, run: old.control_run, session: '',
        })},
    });
    await second.api.refresh();
    assert.equal(second.api.status().writable, false, 'second tab must not silently write too');

    const rotated = await second.api.takeover();
    assert.equal(rotated.lease_id, 'lease-acquired');
    const newActor = second.session.getItem(ACTOR_KEY);
    assert.notEqual(newActor, old.actor, 'explicit takeover gives this tab a fresh actor');
    const posted = commands(second);
    assert.equal(posted.length, 1);
    assert.equal(posted[0].body.action, 'lease_takeover');
    assert.equal(posted[0].body.actor, newActor);
    assert.equal(posted[0].body.args.expected_lease_id, old.id);
    assert.equal(second.api.status().writable, true);
    assert.ok(sharedLocks.held().some(name => name.endsWith(':' + newActor)));

    first.setState(second.getState());
    await first.api.refresh();
    assert.equal(first.api.status().writable, false, 'old tab loses authority after takeover');
});

test('failed private director-return releases the tab lock it acquired', async () => {
    const lease = futureLease('lease-x', 'actor-x');
    const app = mount({
        state: baseState(true, lease),
        initialSession: {[ACTOR_KEY]: 'actor-other'},
        initialLocal: {[RETURN_KEY]: JSON.stringify({
            id: lease.id, actor: lease.actor, run: lease.control_run, session: '', live: true,
        })},
        onReturn: (_req, respond) => respond(500, {code: 'internal', message: 'boom'}),
    });
    await app.api.refresh();
    assert.equal(app.api.status().writable, false);
    assert.equal(app.locks.held().length, 0, 'failed return must not keep another owner lock');
});

test('handback-only acquisition keeps the tab lock and marks the hint non-live', async () => {
    const leaseId = 'lease-handback';
    let app;
    const appRef = () => app;
    app = mount({
        state: baseState(true),
        onCommand: (request, respond) => {
            if (request.body?.action !== 'lease_acquire')
                return respond(500, {code: 'unexpected', message: 'unexpected action'});
            const next = baseState(true, futureLease(leaseId, request.body.actor));
            appRef().setState(next);
            return respond(200, {code: 0, data: {lease_id: leaseId, state: next, duplicate: false}},
                {'x-kunyu-return-enabled': '1'});
        },
    });
    await app.api.refresh();
    await app.api.acquire();
    const hint = JSON.parse(app.local.getItem(RETURN_KEY));
    assert.equal(hint.id, leaseId);
    assert.equal(hint.live, false, 'handback-only acquisition is not a live private proof');
    assert.ok(app.locks.held().some(name => name.endsWith(':' + hint.actor)),
        'handback hint still keeps this tab exclusive');
});

test('live acquisition marks the hint live for private continuation', async () => {
    const leaseId = 'lease-live';
    let app;
    const appRef = () => app;
    app = mount({
        state: baseState(true),
        onCommand: (request, respond) => {
            if (request.body?.action !== 'lease_acquire')
                return respond(500, {code: 'unexpected', message: 'unexpected action'});
            const next = baseState(true, futureLease(leaseId, request.body.actor));
            appRef().setState(next);
            return respond(200, {code: 0, data: {lease_id: leaseId, state: next, duplicate: false}},
                {'x-kunyu-return-enabled': '1', 'x-kunyu-live-return': '1'});
        },
    });
    await app.api.refresh();
    await app.api.acquire();
    const hint = JSON.parse(app.local.getItem(RETURN_KEY));
    assert.equal(hint.live, true);
});
