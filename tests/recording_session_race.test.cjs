// 录制会话身份竞态回归（#891）。
// 直接抽取 web/index.html 的精确录制/会话函数，用假时钟/假 fetch 复现：
// 旧 A 会话的 /record 请求迟到成功时，不能改写新 B 会话的录制状态。
// 纯标准库，无浏览器/网络/真实定时器。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'web', 'index.html'), 'utf8');

function section(startMarker, endMarker) {
  const start = html.indexOf(startMarker);
  const end = html.indexOf(endMarker, start + startMarker.length);
  assert.ok(start !== -1 && end > start, startMarker + ' → ' + endMarker);
  return html.slice(start, end);
}

class ClassList {
  constructor() { this.values = new Set(); }
  add(...names) { names.forEach(name => this.values.add(name)); }
  remove(...names) { names.forEach(name => this.values.delete(name)); }
  contains(name) { return this.values.has(name); }
}

class Element {
  constructor() {
    this.textContent = '';
    this.hidden = false;
    this.disabled = false;
    this.style = {};
    this.classList = new ClassList();
    this.title = '';
    this.attrs = {};
    this.children = [];
    this.className = '';
    this.offsetWidth = 0;
  }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name]; }
  appendChild(child) {
    this.children.push(child);
    this.textContent += child.textContent || '';
  }
}

function setup({sid = 'roomA'} = {}) {
  let now = 1000;
  let timerSeq = 0;
  const timers = new Map();

  function later(fn, ms, repeat = false) {
    const id = ++timerSeq;
    timers.set(id, {fn, ms, at: now + ms, repeat});
    return id;
  }
  function cancel(id) { timers.delete(id); }
  async function settle() {
    for (let i = 0; i < 6; i++) await new Promise(resolve => setImmediate(resolve));
  }
  async function advance(ms) {
    const end = now + ms;
    await settle();
    for (let guard = 0; ; guard++) {
      const next = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
      if (!next || next[1].at > end) break;
      if (guard > 2000) throw new Error('runaway timer');
      const [id, timer] = next;
      now = timer.at;
      if (timer.repeat) timer.at += timer.ms;
      else timers.delete(id);
      timer.fn();
      await settle();
    }
    now = end;
    await settle();
  }

  const elements = new Map();
  function el(id) {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  }
  for (const id of ['btnRecToggle', 'statRec', 'btnDownload', 'recToast',
                    'monitorRec', 'sessionIdDisplay']) el(id);
  el('btnDownload').disabled = true;
  el('btnRecToggle').hidden = true;
  el('btnRecToggle').setAttribute('aria-label', '开始录制');
  el('btnRecToggle').title = '开始录制';
  el('statRec').textContent = '未录制';
  el('monitorRec').hidden = true;

  const requests = [];
  const pending = [];
  const errors = [];
  let syncCount = 0;

  function fakeFetch(url, options = {}) {
    const target = String(url);
    const method = String(options.method || 'GET').toUpperCase();
    const body = options.body ? JSON.parse(options.body) : null;
    const request = {url: target, method, body, signal: options.signal, at: now};
    requests.push(request);
    if (target === '/record' && method === 'POST') {
      return new Promise((resolve, reject) => {
        pending.push({...request, resolve, reject, responded: false});
      });
    }
    if (target.startsWith('/record/') && method === 'HEAD') {
      return Promise.resolve({
        ok: true,
        status: 200,
        headers: {get: name => (name === 'Content-Length' ? '2097152' : '')},
      });
    }
    return Promise.resolve({ok: true, status: 200, json: async () => ({code: 0, data: {}})});
  }

  const windowObj = {
    StageControl: {syncNow() { syncCount += 1; }},
  };
  const ctx = vm.createContext({
    window: windowObj,
    document: {
      getElementById: el,
      createElement: () => new Element(),
    },
    fetch: fakeFetch,
    console: {log() {}, warn() {}, error() {}},
    Date: {now: () => now},
    setTimeout: later,
    clearTimeout: cancel,
    setInterval: (fn, ms) => later(fn, ms, true),
    clearInterval: cancel,
    AbortController,
    showError: message => errors.push(message),
    rememberStageSession() {},
    hideAudioHint() {},
  });

  const run = code => vm.runInContext(code, ctx);
  run(
    `let sessionid = ${JSON.stringify(sid)};\n`
    + `let connState = 'connected';\n`
    + `let recStartedAt = 0;\n`
    + `let recChipTimer = null;\n`
    + section('function notReadyMsg() {', '// 画面区覆盖层')
    + section('function setSessionId(sid) {', '// 外网入口')
    + section('function updateRecChip() {', 'function scheduleAutoReconnect(')
    + section('// ─── Recording ─', '// ─── 会议大屏投屏模式')
  );

  function respond(index, payload = {code: 0}, {status = 200} = {}) {
    const entry = pending[index];
    if (!entry || entry.responded) throw new Error('no pending record request ' + index);
    entry.responded = true;
    entry.resolve({
      ok: status >= 200 && status < 300,
      status,
      json: async () => payload,
    });
  }
  function rejectRequest(index, error) {
    const entry = pending[index];
    if (!entry || entry.responded) throw new Error('no pending record request ' + index);
    entry.responded = true;
    entry.reject(error);
  }
  function posts() {
    return requests.filter(item => item.url === '/record' && item.method === 'POST');
  }

  return {run, el, requests, pending, errors, settle, advance,
          respond, rejectRequest, posts, get syncCount() { return syncCount; }};
}

function snapshot(h) {
  const btn = h.el('btnRecToggle');
  const stat = h.el('statRec');
  return {
    recording: h.run('recording'),
    aria: btn.getAttribute('aria-label'),
    title: btn.title,
    isRec: btn.classList.contains('is-rec'),
    stat: stat.textContent,
    statLive: stat.classList.contains('is-live'),
    downloadDisabled: h.el('btnDownload').disabled,
    monitorHidden: h.el('monitorRec').hidden,
    toast: h.el('recToast').classList.contains('show'),
    busy: h.run('_recBusy'),
  };
}

function assertIdle(h, {downloadReady = false, busy = false} = {}) {
  const s = snapshot(h);
  assert.equal(s.recording, false, JSON.stringify(s));
  assert.equal(s.aria, '开始录制', JSON.stringify(s));
  assert.equal(s.title, '开始录制', JSON.stringify(s));
  assert.equal(s.isRec, false, JSON.stringify(s));
  assert.equal(s.stat, '未录制', JSON.stringify(s));
  assert.equal(s.statLive, false, JSON.stringify(s));
  assert.equal(s.downloadDisabled, !downloadReady, JSON.stringify(s));
  assert.equal(s.monitorHidden, true, JSON.stringify(s));
  assert.equal(s.busy, busy, JSON.stringify(s));
}

function assertRecording(h) {
  const s = snapshot(h);
  assert.equal(s.recording, true, JSON.stringify(s));
  assert.equal(s.aria, '停止录制', JSON.stringify(s));
  assert.equal(s.title, '停止录制', JSON.stringify(s));
  assert.equal(s.isRec, true, JSON.stringify(s));
  assert.equal(s.stat, '录制中', JSON.stringify(s));
  assert.equal(s.statLive, true, JSON.stringify(s));
  assert.equal(s.downloadDisabled, true, JSON.stringify(s));
  assert.equal(s.monitorHidden, false, JSON.stringify(s));
  assert.equal(s.busy, false, JSON.stringify(s));
}

test('同会话正常开始/结束：录制状态、按钮与下载保持一致', async () => {
  const h = setup({sid: 'roomA'});
  const start = h.run('setRecording(true)');
  await h.settle();
  assert.equal(h.posts().length, 1);
  assert.deepEqual(h.posts()[0].body, {type: 'start_record', sessionid: 'roomA'});
  h.respond(0, {code: 0});
  await start;
  await h.settle();
  assertRecording(h);

  const stop = h.run('setRecording(false)');
  await h.settle();
  assert.equal(h.posts().length, 2);
  assert.deepEqual(h.posts()[1].body, {type: 'end_record', sessionid: 'roomA'});
  h.respond(1, {code: 0});
  await stop;
  await h.settle();
  assertIdle(h, {downloadReady: true});
  assert.equal(snapshot(h).toast, true);
  assert.equal(h.requests.some(r => r.url === '/record/roomA' && r.method === 'HEAD'), true);
});

test('A 会话迟到的 start_record 成功响应不会把 B 会话标成录制中', async () => {
  const h = setup({sid: 'roomA'});
  const late = h.run('setRecording(true)');
  await h.settle();
  assert.equal(h.posts()[0].body.sessionid, 'roomA');

  // 断开/连接失败：清会话并复位录制，随后 B 重连。
  h.run('setSessionId(null); resetRecording();');
  h.run("setSessionId('roomB');");

  h.respond(0, {code: 0});   // A 的成功响应迟到
  await late;
  await h.settle();
  assertIdle(h);
  assert.equal(h.errors.length, 0, JSON.stringify(h.errors));

  // B 可以正常重新发起录制，请求必须带 B 的 sessionid。
  const bStart = h.run('setRecording(true)');
  await h.settle();
  assert.equal(h.posts().length, 2);
  assert.deepEqual(h.posts()[1].body, {type: 'start_record', sessionid: 'roomB'});
  h.respond(1, {code: 0});
  await bStart;
  await h.settle();
  assertRecording(h);
});

test('A 会话迟到的 end_record 响应不会清掉 B 会话已开始的录制', async () => {
  const h = setup({sid: 'roomA'});
  let p = h.run('setRecording(true)');
  await h.settle();
  h.respond(0, {code: 0});
  await p;
  await h.settle();

  const lateStop = h.run('setRecording(false)');
  await h.settle();
  assert.deepEqual(h.posts()[1].body, {type: 'end_record', sessionid: 'roomA'});

  h.run('setSessionId(null); resetRecording();');
  h.run("setSessionId('roomB');");
  const bStart = h.run('setRecording(true)');
  await h.settle();
  assert.deepEqual(h.posts()[2].body, {type: 'start_record', sessionid: 'roomB'});
  h.respond(2, {code: 0});
  await bStart;
  await h.settle();
  assertRecording(h);

  h.respond(1, {code: 0});   // A 的停止响应迟到
  await lateStop;
  await h.settle();
  assertRecording(h);
  assert.equal(snapshot(h).toast, false);
});

test('同 sid 新 peer（经历 resetRecording）也不接受旧会话响应', async () => {
  const h = setup({sid: 'roomA'});
  const late = h.run('setRecording(true)');
  await h.settle();
  // 连接失败后同一个 sessionid 被新 peer 续接：代次已变，旧响应必须作废。
  h.run('setSessionId(null); resetRecording();');
  h.run("setSessionId('roomA');");

  h.respond(0, {code: 0});
  await late;
  await h.settle();
  assertIdle(h);
});

test('A 会话迟到的失败响应不会把错误提示带到 B 会话', async () => {
  const h = setup({sid: 'roomA'});
  const late = h.run('setRecording(true)');
  await h.settle();
  h.run('setSessionId(null); resetRecording();');
  h.run("setSessionId('roomB');");

  h.rejectRequest(0, new TypeError('Failed to fetch'));
  await late;
  await h.settle();
  assertIdle(h);
  assert.equal(h.errors.length, 0, JSON.stringify(h.errors));
});

test('录制请求挂起时有限超时、释放按钮锁，迟到响应不影响重试', async () => {
  const h = setup({sid: 'roomA'});
  const first = h.run('toggleRecord()');
  await h.settle();
  assert.equal(h.posts().length, 1);

  await h.advance(20000);
  let settled = false;
  await Promise.race([
    first.then(() => { settled = true; }),
    h.settle(),
  ]);
  assert.equal(settled, true, '挂起的录像请求必须在有限时间内结束');
  assert.match(h.errors[0] || '', /录像操作失败：.*超时/);
  assert.equal(h.pending[0].signal && h.pending[0].signal.aborted, true);
  assertIdle(h);

  // 重试：同一会话发起第二次请求；第一次的成功响应迟到必须被丢弃。
  const retry = h.run('toggleRecord()');
  await h.settle();
  assert.equal(h.posts().length, 2);
  h.respond(0, {code: 0});
  await h.settle();
  assertIdle(h, {busy: true});

  h.respond(1, {code: 0});
  await retry;
  await h.settle();
  assertRecording(h);
});

test('请求进行中重复点击只发一次请求，完成后状态正常', async () => {
  const h = setup({sid: 'roomA'});
  const first = h.run('setRecording(true)');
  await h.settle();
  await assert.rejects(h.run('setRecording(true)'), /录像操作进行中/);
  assert.equal(h.posts().length, 1);

  h.respond(0, {code: 0});
  await first;
  await h.settle();
  assertRecording(h);

  const stop = h.run('setRecording(false)');
  await h.settle();
  await assert.rejects(h.run('setRecording(false)'), /录像操作进行中/);
  assert.equal(h.posts().length, 2);

  h.respond(1, {code: 0});
  await stop;
  await h.settle();
  assertIdle(h, {downloadReady: true});
  assert.equal(snapshot(h).toast, true);
});
