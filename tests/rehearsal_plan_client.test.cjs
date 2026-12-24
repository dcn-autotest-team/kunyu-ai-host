// rehearsal-plan-client.js: overwrite single-flight/unsynced, per-rundown conflicts, dialog close, broadcast scope.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const SRC = fs.readFileSync(path.join(__dirname, '../web/assets/js/rehearsal-plan-client.js'), 'utf8');
const MIRROR = 'kunyu.control.rehearsal-plan.';

const mirrorKey = id => MIRROR + id;
const resp = (status, body) => ({ok: status >= 200 && status < 300, status, json: async () => body});

function makeStorage(initial = {}) {
  const data = new Map(Object.entries(initial));
  return {
    getItem: k => data.has(k) ? data.get(k) : null,
    setItem: (k, v) => data.set(k, String(v)),
    removeItem: k => data.delete(k),
    clear: () => data.clear(),
  };
}

function createEnv({sessionData = {}, localData = {}, fetchImpl} = {}) {
  const body = makeElement('body');
  const head = makeElement('head');
  const winListeners = new Map();
  const docListeners = new Map();
  const document = {
    body, head, activeElement: null,
    createElement: tag => makeElement(tag),
    getElementById(id) {
      const walk = nodes => {
        for (const node of nodes) {
          if (node.id === id) return node;
          const found = walk(node.children || []);
          if (found) return found;
        }
        return null;
      };
      return walk(body.children) || walk(head.children);
    },
    querySelector(selector) {
      if (selector === 'dialog[open]') return findOpenDialog([body, head]);
      return null;
    },
    addEventListener(type, fn) {
      (docListeners.get(type) || docListeners.set(type, []).get(type)).push(fn);
    },
  };

  function findOpenDialog(nodes) {
    for (const node of nodes) {
      if (node.tagName === 'DIALOG' && (node.open || 'open' in node.attrs)) return node;
      const found = findOpenDialog(node.children || []);
      if (found) return found;
    }
    return null;
  }

  function makeElement(tag) {
    const el = {
      tagName: String(tag).toUpperCase(),
      id: '', textContent: '', disabled: false, open: false,
      style: {cssText: ''}, attrs: {}, children: [], handlers: {}, parent: null,
      isConnected: false,
      setAttribute(name, value) { this.attrs[name] = String(value); },
      addEventListener(type, fn) { (this.handlers[type] || (this.handlers[type] = [])).push(fn); },
      dispatchEvent(event) {
        for (const fn of this.handlers[event.type] || []) fn(event);
        return true;
      },
      append(...nodes) {
        for (const node of nodes) {
          if (node && typeof node === 'object') {
            node.parent = this;
            node.isConnected = this.isConnected;
          }
          this.children.push(node);
        }
      },
      appendChild(node) { this.append(node); return node; },
      remove() {
        if (this.parent) {
          this.parent.children = this.parent.children.filter(node => node !== this);
          this.parent = null;
        }
        this.isConnected = false;
      },
      showModal() { this.open = true; this.attrs.open = ''; },
      close() {
        if (!this.open) return;
        this.open = false;
        delete this.attrs.open;
        this.dispatchEvent({type: 'close', target: this});
      },
      focus() {},
    };
    return el;
  }

  const localStorage = makeStorage(localData);
  const sessionStorage = makeStorage(sessionData);
  const window = {
    addEventListener(type, fn) {
      (winListeners.get(type) || winListeners.set(type, []).get(type)).push(fn);
    },
    dispatchEvent(event) {
      for (const fn of winListeners.get(event.type) || []) fn(event);
      return true;
    },
  };

  const requests = [];
  const fetchGlobal = async (url, opts = {}) => {
    const method = String(opts.method || 'GET').toUpperCase();
    const body = opts.body ? JSON.parse(opts.body) : undefined;
    requests.push({url: String(url), method, body, opts});
    if (fetchImpl) return fetchImpl({url: String(url), method, body, opts});
    return resp(404, {message: 'not found'});
  };

  const channels = [];
  class FakeBroadcastChannel {
    constructor(name) {
      this.name = name;
      this.onmessage = null;
      this.posted = [];
      channels.push(this);
    }
    postMessage(msg) { this.posted.push(msg); }
    emit(msg) { if (typeof this.onmessage === 'function') this.onmessage({data: msg}); }
  }
  class FakeCustomEvent {
    constructor(type, init = {}) { this.type = type; this.detail = init.detail; }
  }

  let timerId = 0;
  const timers = new Map();
  const setTimeoutFake = (fn, ms) => {
    const id = ++timerId;
    timers.set(id, {fn, ms});
    return id;
  };
  const clearTimeoutFake = id => { timers.delete(id); };

  const context = {
    window, document, localStorage, sessionStorage, fetch: fetchGlobal,
    BroadcastChannel: FakeBroadcastChannel, CustomEvent: FakeCustomEvent,
    AbortSignal, URLSearchParams, URL,
    setTimeout: setTimeoutFake, clearTimeout: clearTimeoutFake,
    console: {warn() {}, log() {}, error() {}},
  };
  vm.runInNewContext(SRC, context);
  return {
    window, document, localStorage, sessionStorage,
    channels, requests,
    flushTimers() {
      for (const [id, timer] of [...timers]) { timers.delete(id); timer.fn(); }
    },
  };
}

function waitFor(predicate, timeout = 1500) {
  const deadline = Date.now() + timeout;
  return new Promise((resolve, reject) => {
    const check = () => {
      if (predicate()) return resolve();
      if (Date.now() > deadline) return reject(new Error('waitFor timeout'));
      setTimeout(check, 5);
    };
    check();
  });
}

test('overwrite keeps blocked/pending when server load fails', async () => {
  let mode = 'conflict';
  const env = createEnv({
    sessionData: {[mirrorKey('rd1')]: JSON.stringify({version: 1, meeting_key: '', updated_at: ''})},
    fetchImpl: async ({method}) => {
      if (method === 'PUT' && mode === 'conflict') {
        return resp(409, {message: 'conflict', current_version: 2, updated_by: 'B'});
      }
      if (method === 'GET' && mode === 'fail-load') throw new Error('network down');
      return resp(500, {message: 'unexpected'});
    },
  });
  const client = env.window.KunyuRehearsalPlan;
  const plan = {schema: 'kunyu-kickoff-plan/1', cues: [{id: 'a', title: 'local'}]};
  client.save('rd1', '', plan);
  await client.flushOne('rd1').catch(() => {});
  assert.ok(client.conflict('rd1'));
  client.save('rd1', '', {...plan, cues: [{id: 'a', title: 'newer'}]});
  assert.equal(client.unsynced(), true);
  mode = 'fail-load';
  await assert.rejects(() => client.overwrite('rd1', '', plan), /network down/);
  assert.equal(client.unsynced(), true);
  assert.ok(client.conflict('rd1'));
});

test('overwrite is serialized with flushOne running state (one PUT at a time)', async () => {
  let releaseGet;
  const getGate = new Promise(resolve => { releaseGet = resolve; });
  let active = 0;
  let maxActive = 0;
  const puts = [];
  const env = createEnv({
    sessionData: {[mirrorKey('rd2')]: JSON.stringify({version: 1, meeting_key: '', updated_at: ''})},
    fetchImpl: async ({method, body}) => {
      if (method === 'GET') {
        await getGate;
        return resp(200, {plan: {
          rundown_id: 'rd2', version: 1, meeting_key: '', updated_at: '', plan: {cues: []},
        }});
      }
      if (method === 'PUT') {
        active += 1;
        maxActive = Math.max(maxActive, active);
        puts.push(body);
        await new Promise(resolve => setTimeout(resolve, 40));
        active -= 1;
        return resp(200, {version: (body.version || 0) + 1, updated_at: '2026-01-01T00:00:01Z'});
      }
      return resp(404, {});
    },
  });
  const client = env.window.KunyuRehearsalPlan;
  const overwrite = client.overwrite('rd2', '', {schema: 'kunyu-kickoff-plan/1', cues: [{id: 'a', title: 'A'}]});
  await waitFor(() => env.requests.some(r => r.method === 'GET'));
  client.save('rd2', '', {schema: 'kunyu-kickoff-plan/1', cues: [{id: 'a', title: 'B'}]});
  const flush = client.flushOne('rd2');
  await new Promise(resolve => setTimeout(resolve, 20));
  releaseGet();
  await overwrite;
  await flush.catch(() => {});
  await waitFor(() => puts.length === 2 && active === 0);
  assert.equal(maxActive, 1);
  assert.deepEqual(puts.map(item => item.plan.cues[0].title).sort(), ['A', 'B']);
});

test('conflicts are indexed by rundownId and do not clobber each other', async () => {
  const details = {rdA: {version: 2, by: 'A'}, rdB: {version: 5, by: 'B'}};
  const env = createEnv({
    sessionData: {
      [mirrorKey('rdA')]: JSON.stringify({version: 1, meeting_key: '', updated_at: ''}),
      [mirrorKey('rdB')]: JSON.stringify({version: 1, meeting_key: '', updated_at: ''}),
    },
    fetchImpl: async ({method, body}) => {
      if (method === 'PUT') {
        const item = details[body.rundown_id];
        return resp(409, {current_version: item.version, updated_by: item.by});
      }
      return resp(500, {});
    },
  });
  const client = env.window.KunyuRehearsalPlan;
  const plan = {schema: 'kunyu-kickoff-plan/1', cues: []};
  client.save('rdA', '', plan);
  await client.flushOne('rdA').catch(() => {});
  client.save('rdB', '', plan);
  await client.flushOne('rdB').catch(() => {});
  assert.equal(client.conflict('rdA').updatedBy, 'A');
  assert.equal(client.conflict('rdB').updatedBy, 'B');
  assert.equal(client.conflict().updatedBy, 'B');
});

test('dialog close removes conflict box and restores later notices', () => {
  const env = createEnv({fetchImpl: async () => resp(404, {})});
  const client = env.window.KunyuRehearsalPlan;
  const editor = env.document.createElement('dialog');
  editor.open = true;
  editor.attrs.open = '';
  env.document.body.appendChild(editor);

  const box = client.showConflict({rundownId: 'rd1', currentVersion: 1},
    {useServer: async () => {}, keepLocal: async () => {}});
  assert.equal(box.tagName, 'DIALOG');
  assert.equal(env.document.getElementById('kunyuPlanConflict'), box);
  box.close();
  assert.equal(env.document.getElementById('kunyuPlanConflict'), null);

  env.channels[env.channels.length - 1].emit({
    type: 'saved', rundownId: 'rd2', meetingKey: '', version: 2, updatedBy: 'B',
  });
  assert.ok(env.document.getElementById('kunyuPlanNotice'));
});

test('broadcast adoption requires matching local meeting_key', async () => {
  const env = createEnv({
    sessionData: {[mirrorKey('rd3')]: JSON.stringify({version: 1, meeting_key: 'meet-A', updated_at: ''})},
    fetchImpl: async ({method}) => {
      if (method === 'GET') {
        return resp(200, {plan: {
          rundown_id: 'rd3', version: 2, meeting_key: 'meet-B', updated_at: '', plan: {cues: []},
        }});
      }
      return resp(404, {});
    },
  });
  const client = env.window.KunyuRehearsalPlan;
  const adopted = [];
  client.onRemote(detail => { adopted.push(detail); return true; });
  env.channels[env.channels.length - 1].emit({
    type: 'saved', rundownId: 'rd3', meetingKey: 'meet-B', version: 2, updatedBy: 'B',
  });
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(adopted.length, 0);
  assert.equal(client.versionOf('rd3'), 1);
});

test('non-409 save failure keeps pending for explicit retry without auto loop', async () => {
  let puts = 0;
  const env = createEnv({
    sessionData: {[mirrorKey('rd4')]: JSON.stringify({version: 1, meeting_key: '', updated_at: ''})},
    fetchImpl: async ({method}) => {
      if (method === 'PUT') {
        puts += 1;
        if (puts === 1) return resp(500, {message: 'boom'});
        return resp(200, {version: 2, updated_at: '2026-01-01T00:00:02Z'});
      }
      return resp(500, {});
    },
  });
  const client = env.window.KunyuRehearsalPlan;
  client.save('rd4', '', {schema: 'kunyu-kickoff-plan/1', cues: [{id: 'a', title: 'keep'}]});
  await client.flushOne('rd4').catch(() => {});
  assert.equal(puts, 1);
  await new Promise(resolve => setTimeout(resolve, 30));
  assert.equal(puts, 1);
  await client.flush();
  assert.equal(puts, 2);
});

test('saveChecked can explicitly retry after a non-409 failure', async () => {
  let puts = 0;
  const env = createEnv({
    sessionData: {[mirrorKey('rd5')]: JSON.stringify({version: 1, meeting_key: '', updated_at: ''})},
    fetchImpl: async ({method}) => {
      if (method === 'PUT') {
        puts += 1;
        if (puts === 1) return resp(503, {message: 'busy'});
        return resp(200, {version: 2, updated_at: '2026-01-01T00:00:03Z'});
      }
      return resp(500, {});
    },
  });
  const client = env.window.KunyuRehearsalPlan;
  const plan = {schema: 'kunyu-kickoff-plan/1', cues: [{id: 'a', title: 'compact'}]};
  await assert.rejects(() => client.saveChecked('rd5', plan, {version: 1}));
  assert.equal(puts, 1);
  const ack = await client.saveChecked('rd5', plan, {version: 1});
  assert.equal(puts, 2);
  assert.equal(ack.version, 2);
});

test('fresh Tai rundown adopts the server default voice instead of a hardcoded one', async () => {
  const puts = [];
  const env = createEnv({
    sessionData: {[mirrorKey('fresh')]: JSON.stringify({
      version: 0, meeting_key: '', updated_at: '', presenter: 'a924-glide-b', newTai: true,
    })},
    fetchImpl: async ({url, method, body}) => {
      if (method === 'GET' && url.includes('rehearsal-plan')) return resp(200, {plan: null, version: 0});
      if (url.endsWith('api/programme')) {
        return resp(200, {code: 0, data: {voice: '', default_voice: 'zh_meet_m01'}});
      }
      if (url.endsWith('api/host/voices')) {
        return resp(200, {code: 0, data: {voices: ['zh_meet_f01', 'zh_meet_m01'], default: 'zh_meet_m01'}});
      }
      if (method === 'PUT') {
        puts.push(body);
        return resp(200, {version: 1, updated_at: '2026-01-01T00:00:00Z'});
      }
      return resp(404, {});
    },
  });
  const client = env.window.KunyuRehearsalPlan;
  client.save('fresh', '', {schema: 'kunyu-kickoff-plan/1', cues: []});
  await client.flushOne('fresh');
  assert.equal(puts.length, 1);
  assert.equal(puts[0].plan.stage_presenter, 'a924-glide-b');
  assert.deepEqual(puts[0].plan.stage_host, {avatar_id: 'a924-glide-b', voice: 'zh_meet_m01'});
});

test('fresh Tai keeps an explicit host pair and never invents an unavailable default', async () => {
  const puts = [];
  const env = createEnv({
    sessionData: {
      [mirrorKey('picked')]: JSON.stringify({
        version: 1, meeting_key: '', updated_at: '', presenter: 'a924-glide-b', newTai: true,
        host: {avatar_id: 'a924-glide-b', voice: 'zh_meet_f01'},
      }),
      [mirrorKey('unavailable')]: JSON.stringify({
        version: 0, meeting_key: '', updated_at: '', presenter: 'a924-glide-b', newTai: true,
      }),
    },
    fetchImpl: async ({url, method, body}) => {
      if (method === 'GET' && url.includes('rehearsal-plan')) return resp(200, {plan: null, version: 0});
      if (url.endsWith('api/programme')) {
        return resp(200, {code: 0, data: {voice: '', default_voice: 'zh_meet_m01'}});
      }
      if (url.endsWith('api/host/voices')) {
        return resp(200, {code: 0, data: {voices: ['zh_meet_f01'], default: 'zh_meet_m01'}});
      }
      if (method === 'PUT') {
        puts.push(body);
        return resp(200, {version: 1, updated_at: '2026-01-01T00:00:00Z'});
      }
      return resp(404, {});
    },
  });
  const client = env.window.KunyuRehearsalPlan;
  client.save('picked', '', {schema: 'kunyu-kickoff-plan/1', cues: []});
  await client.flushOne('picked');
  client.save('unavailable', '', {schema: 'kunyu-kickoff-plan/1', cues: []});
  await client.flushOne('unavailable');
  assert.equal(puts.length, 2);
  assert.deepEqual(puts[0].plan.stage_host, {avatar_id: 'a924-glide-b', voice: 'zh_meet_f01'});
  assert.equal(puts[1].plan.stage_host, undefined);
  assert.equal(puts[1].plan.stage_presenter, 'a924-glide-b');
});

test('meeting title is persisted with plan saves and restored from server record', async () => {
  const puts = [];
  const plan = {schema: 'kunyu-kickoff-plan/1', cues: [{id: 'a', title: '开场'}]};
  const env = createEnv({
    fetchImpl: async ({method, body}) => {
      if (method === 'GET') {
        return resp(200, {plan: {
          rundown_id: 'rdtitle', version: 2, meeting_key: '', updated_at: '',
          title: '服务器会名', plan,
        }});
      }
      if (method === 'PUT') {
        puts.push(body);
        return resp(200, {version: (body.version || 0) + 1, updated_at: '2026-01-01T00:00:00Z'});
      }
      return resp(404, {});
    },
  });
  const client = env.window.KunyuRehearsalPlan;
  // 新浏览器/换机：localStorage 无会名，仍能读到服务端记录的 title。
  const record = await client.load('rdtitle', '');
  assert.equal(record.title, '服务器会名');
  assert.equal(client.titleFor('rdtitle'), '服务器会名');
  // 本机改名随下一次保存进入 PUT，但 plan 本体保持原样。
  client.setTitle('rdtitle', '年度启动会');
  assert.equal(client.titleFor('rdtitle'), '年度启动会');
  client.save('rdtitle', '', record.plan);
  await client.flushOne('rdtitle');
  assert.equal(puts.length, 1);
  assert.equal(puts[0].title, '年度启动会');
  assert.deepEqual(puts[0].plan, plan);
  assert.equal(puts[0].version, 2);
  // 显式清空会名不会被镜像里的旧标题复活。
  client.setTitle('rdtitle', '');
  assert.equal(client.titleFor('rdtitle'), '');
  client.save('rdtitle', '', record.plan);
  await client.flushOne('rdtitle');
  assert.equal(puts.length, 2);
  assert.equal(puts[1].title, '');
});
