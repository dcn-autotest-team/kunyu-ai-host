// Offline regressions for #906: stage-audio races, token storage sync, return confirms->rendered.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const WEB = path.join(__dirname, '..', 'web');
const CLIENT = fs.readFileSync(path.join(WEB, 'assets/js/console-rehearsal.js'), 'utf8');
const RETURN = fs.readFileSync(path.join(WEB, 'assets/js/director-meeting-return.js'), 'utf8');
const CORE = fs.readFileSync(path.join(WEB, 'assets/js/kickoff-core.js'), 'utf8');

function storage(initial = {}) {
  const data = new Map(Object.entries(initial));
  return {
    data,
    getItem: key => (data.has(key) ? data.get(key) : null),
    setItem: (key, value) => data.set(String(key), String(value)),
    removeItem: key => data.delete(key),
  };
}

function mountClient({token = ''} = {}) {
  const localStorage = storage(token ? {kunyu_control_token_v1: token} : {});
  const sessionStorage = storage();
  const fetchCalls = [];
  const pendingAudio = [];
  let nextLease = 'lease-A';
  let seq = 0;
  const live = {
    stage: {online: true}, revision: 9, audio: {muted: false}, meeting: {running: false},
    graphic: {program: {kind: 'deck', page: 7}},
  };
  const reply = data => Promise.resolve({
    ok: true, status: 200, headers: {get: () => null},
    json: async () => ({code: 0, data}),
  });
  const fetch = (url, opts = {}) => {
    fetchCalls.push({url, headers: opts.headers || {}, signal: opts.signal});
    if (url === './api/show/state' || url === '/api/show/state') return reply(live);
    if (url === './api/show/command' || url === '/api/show/command') {
      const body = JSON.parse(opts.body);
      if (body.action === 'lease_acquire' || body.action === 'lease_takeover') {
        live.lease = {id: nextLease, actor: body.actor, control_run: 'run-1', expires_at: Date.now() + 600000};
        live.revision += 1;
        return reply({lease_id: nextLease, state: live});
      }
      live.revision += 1;
      return reply({state: live});
    }
    if (url === './api/show/stage-audio/preset') return reply({prepared: true});
    if (url === './api/show/stage-audio' || url === './api/show/stage-audio/stop') {
      return new Promise((resolve, reject) => {
        const entry = {
          url, opts, resolve, reject, aborted: false,
          complete: data => resolve({
            ok: true, status: 200, headers: {get: () => null},
            json: async () => ({code: 0, data}),
          }),
        };
        pendingAudio.push(entry);
        opts.signal?.addEventListener('abort', () => {
          entry.aborted = true;
          const err = new Error('aborted');
          err.name = 'AbortError';
          reject(err);
        }, {once: true});
      });
    }
    return reply({});
  };
  const windowListeners = {};
  const window = {
    crypto: {randomUUID: () => 'id-' + (++seq)},
    addEventListener(type, fn) { (windowListeners[type] ||= []).push(fn); },
  };
  const document = {
    hidden: false,
    addEventListener() {},
    dispatchEvent() {},
    body: {appendChild() {}},
    documentElement: {appendChild() {}},
  };
  const ctx = {
    window, document, localStorage, sessionStorage, fetch,
    location: {
      search: '?rehearsal=1&remote=1', hostname: 'localhost',
      pathname: '/kunyu/console-next.html',
      href: 'https://kunyu.test/kunyu/console-next.html?rehearsal=1&remote=1',
      origin: 'https://kunyu.test',
    },
    navigator: {}, performance: {now: () => Date.now()}, Date, console,
    URLSearchParams, AbortController,
    File: class File {}, FormData: class FormData {},
    Event: class Event { constructor(type) { this.type = type; } },
    setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {},
  };
  vm.createContext(ctx);
  vm.runInContext(CLIENT, ctx);
  return {
    api: window.KunyuRehearsal, ctx, fetchCalls, pendingAudio, live, localStorage, windowListeners,
    setNextLease(id) { nextLease = id; },
  };
}

async function startedClient(options) {
  const mounted = mountClient(options);
  mounted.api.start();
  mounted.api.stop();
  await mounted.api.refresh();
  await mounted.api.acquire();
  return mounted;
}

test('second stage audio is rejected while the first is pending and stop still aborts it', async () => {
  const m = await startedClient();
  const first = m.api.stageAudio('第一条提醒');
  first.catch(() => {});
  assert.equal(m.pendingAudio.length, 1);
  let secondError = null;
  const second = m.api.stageAudio('第二条提醒').catch(error => { secondError = error; });
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(m.pendingAudio.length, 1, 'second play must not overwrite the in-flight notice');
  assert.match(secondError?.message || '', /上一条|还在|发送|等待/);
  m.pendingAudio[0].complete({started: true});
  await first;
  await second;
});

test('lease change aborts the old pending notice and stop falls back to the new lease', async () => {
  const m = await startedClient();
  const first = m.api.stageAudio('交接前提醒');
  first.catch(() => {});
  assert.equal(m.pendingAudio.length, 1);
  m.api.forgetControl();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(m.pendingAudio[0].aborted, true, 'forgetControl must abort the orphaned notice');
  m.setNextLease('lease-B');
  await m.api.acquire();
  const stopPromise = m.api.stageAudio(null, {stop: true});
  assert.equal(m.pendingAudio.length, 2, 'stop must still reach the stage after a lease change');
  assert.equal(m.pendingAudio[1].url, './api/show/stage-audio/stop');
  assert.equal(m.pendingAudio[1].opts.headers['X-Show-Lease'], 'lease-B');
  m.pendingAudio[1].complete({stopped: true});
  await stopPromise;
});

test('clearing the control token in another tab clears the in-memory token', async () => {
  const m = await startedClient({token: 'tok-before'});
  const stateCalls = () => m.fetchCalls.filter(call => call.url.endsWith('/api/show/state'));
  assert.equal(stateCalls().at(-1).headers['X-Control-Token'], 'tok-before');
  m.localStorage.removeItem('kunyu_control_token_v1');
  for (const listener of m.windowListeners.storage || []) {
    listener({key: 'kunyu_control_token_v1', newValue: null});
  }
  await new Promise(resolve => setTimeout(resolve, 0));
  await m.api.refresh();
  assert.equal(stateCalls().at(-1).headers['X-Control-Token'], undefined);
});

test('console-rehearsal requests stay under the page-relative ./api prefix', async () => {
  const m = await startedClient();
  const first = m.api.stageAudio('提醒');
  first.catch(() => {});
  m.pendingAudio[0].complete({started: true});
  await first;
  assert.ok(m.fetchCalls.length > 0);
  assert.ok(m.fetchCalls.every(call => call.url.startsWith('./api/')), m.fetchCalls.map(c => c.url));
});

test('confirms(next,dirty) renders the confirmed plan instead of leaving local cues stale', async () => {
  const coreCtx = {};
  vm.createContext(coreCtx);
  vm.runInContext(CORE, coreCtx);
  const core = coreCtx.KunyuKickoffCore;
  const oldCues = [{...core.template[0], id: 'c1', title: '旧稿', content: '旧台词'}];
  let next = {
    meeting_key: 'M1', version: 1, rundown_id: 'R1', status: 'live',
    plan: JSON.parse(core.exportPlan(oldCues)), program: {},
  };
  const notes = [];
  const receiveCalls = [];
  const save = {hidden: true, disabled: false, onclick: null};
  const statusEl = {textContent: '', hidden: true};
  const win = {addEventListener() {}};
  const window = win;
  let currentCues = oldCues;
  const ctx = {
    window, core, dialog: {open: false},
    document: {
      hidden: false,
      createElement: () => ({style: {}, setAttribute() {}, append() {}, remove() {},
        contains: () => false, querySelector: () => null, parentElement: null,
        id: '', type: '', className: '', textContent: '', onclick: null}),
      body: {append() {}},
      getElementById: id => (id === 'saveMeetingPlan' ? save : id === 'meetingPlanStatus' ? statusEl : null),
      addEventListener() {}, dispatchEvent() {}, querySelector: () => null,
    },
    location: {search: '?remote=1', href: 'https://kunyu.test/console-next.html?remote=1'},
    URLSearchParams, Event: class Event { constructor(type) { this.type = type; } },
    setInterval: () => 1, clearInterval() {}, console,
    meetingWorkspaceKey: '', rundownId: '',
    get cues() { return currentCues; },
    set cues(value) { currentCues = value; },
    validRundownId: id => /^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/.test(String(id || '')),
    receivePlan(text, opts = {}) {
      receiveCalls.push({text, opts});
      currentCues = core.importPlan(text);
      if (opts.identity) ctx.rundownId = opts.identity;
    },
    paintRundown() {},
    note(message, tone) { notes.push([message, tone]); },
  };
  ctx.window.KunyuRehearsal = {
    enabled: true,
    state: {graphic: {program: null}, program: null},
    status: () => ({writable: true, connected: false}),
    getMeetingSession: async () => next,
    saveMeetingPlan: async (key, expectedVersion, rundownId, plan) => {
      next = {meeting_key: key, version: expectedVersion + 1, rundown_id: rundownId,
        status: 'live', plan, program: {}};
      throw new Error('response lost');
    },
  };
  vm.createContext(ctx);
  vm.runInContext(RETURN, ctx);
  const api = ctx.window.KunyuDirectorMeetingReturn;
  await api.refresh(true);
  assert.equal(currentCues[0].content, '旧台词');
  assert.equal(receiveCalls.length, 1);
  api.edit();
  currentCues = [{...currentCues[0], content: '新台词断线'}];
  assert.equal(await api.accepted(), false, 'lost save ack must return false');
  // saveGuideCueScriptLive rolls the local cue back after the failed save.
  currentCues = [{...currentCues[0], content: '旧台词'}];
  await api.refresh(true);
  assert.equal(currentCues[0].content, '新台词断线',
    'confirmed save must repaint local cues from the server plan');
  assert.equal(receiveCalls.length, 2);
  assert.ok(notes.some(([message]) => message.includes('本场节目单已同步')));
});
