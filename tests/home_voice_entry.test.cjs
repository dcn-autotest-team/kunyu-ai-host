// Service-free CI: execute the real entry module without npm packages.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const script = readFileSync(join(__dirname, '../web/assets/js/home-voice-chat.js'), 'utf8');

const flush = async (turns = 8) => {
  for (let i = 0; i < turns; i++) await new Promise(setImmediate);
};
function elem(extra = {}) {
  return Object.assign(new EventTarget(), {
    replaceChildren() {}, hidden:false, disabled:false, open:false, focused:false,
    textContent:'', title:'', dataset:{}, style:{setProperty() {}, removeProperty() {}},
    showModal() {this.open = true;},
    close() {this.open = false; this.dispatchEvent(new Event('close'));},
    focus() {this.focused = true;},
    closest() {return null;},
    prepend() {}, setAttribute() {}, removeAttribute() {},
  }, extra);
}

function fixture(search, fetch, extra = {}) {
  const entry = elem(), dialog = elem(), status = elem(), log = elem();
  const retry = elem({hidden:true, disabled:true}), stop = elem({disabled:true});
  const interrupt = elem({hidden:true}), nextTurn = elem({hidden:true}), close = elem();
  const notice = elem({hidden:true});
  const doc = elem(), body = elem(), home = elem();
  const bodyClasses = new Set(extra.bodyClasses || []);
  body.classList = {contains:name => bodyClasses.has(name)};
  body.dataset = extra.dataset || {};
  Object.assign(doc, {hidden:false, body});
  entry.parentElement = home;
  doc.getElementById = key => ({
    homeVoiceStart:entry, homeVoiceChat:dialog, homeVoiceNotice:notice,
    showBlackout: extra.showBlackout || null,
  })[key];
  dialog.querySelector = key => ({
    '[role=status]':status, '[role=log]':log, '[data-retry]':retry,
    '[data-stop]':stop, '[data-interrupt]':interrupt,
    '[data-next-turn]':nextTurn, '[data-close]':close,
  })[key];
  let mic = 0;
  const navigator = {mediaDevices:{getUserMedia() {
    mic++; throw Object.assign(Error('unexpected mic'), {name:'NotAllowedError'});
  }}};
  const window = elem();
  Object.assign(window, {isSecureContext:true, AudioWorkletNode:class {}}, extra.window || {});
  const location = new URL('https://example.test/kunyu/index.html' + search);
  const later = (fn, ms) => {const timer = setTimeout(fn, ms); timer.unref?.(); return timer;};
  vm.runInNewContext(script, {
    document:doc, window, navigator, location, fetch, URL, URLSearchParams,
    AbortController, setTimeout:later, clearTimeout, Event, Response,
    MutationObserver:class {observe() {}},
    AudioContext:class {
      constructor() {this.state = 'running';}
      resume() {return Promise.resolve();}
      close() {return Promise.resolve();}
    },
  });
  return {entry, dialog, status, notice, retry, stop, close, mic:()=>mic};
}

const ok = () => Response.json({available:true});
const disabled = () => Response.json(
  {reason:'device_not_enabled', message:'管理员尚未为这台设备开放语音对话。'}, {status:403});

test('audience and program projection never request the mic or probe access', () => {
  for (const search of ['?program_output=1&show_control=0', '?role=viewer&show_control=0']) {
    const f = fixture(search, () => assert.fail('should not fetch'));
    assert.equal(f.entry.hidden, true);
    f.entry.dispatchEvent(new Event('click'));
    assert.equal(f.mic(), 0);
    assert.equal(f.dialog.open, false);
  }
});

test('plain homepage probes once; stage output page hides private entry', async () => {
  let calls = 0;
  const home = fixture('', () => {calls++; return ok();});
  assert.equal(home.entry.hidden, false);
  await flush();
  assert.equal(calls, 1);
  assert.equal(home.entry.hidden, false);
  assert.equal(home.entry.disabled, false);
  assert.equal(home.entry.textContent, '和 AI 对话');

  // #901 安全契约变更：带 show_control 的独立舞台输出页（body.stage-page）不再提供私聊入口。
  let stageCalls = 0;
  const stage = fixture('?show_control=1', () => {stageCalls++; return ok();},
    {bodyClasses:['stage-page']});
  assert.equal(stage.entry.hidden, true);
  stage.entry.dispatchEvent(new Event('click'));
  await flush();
  assert.equal(stageCalls, 0);
  assert.equal(stage.dialog.open, false);
  assert.equal(stage.mic(), 0);
});

test('stage safety state hides private entry and blocks mic', async () => {
  const cases = [
    ['guest-standby-on', {bodyClasses:['guest-standby-on']}],
    ['emergency', {bodyClasses:['show-scene-emergency']}],
    ['non-live show scene', {dataset:{showScene:'blackout'}}],
    ['blackout overlay', {showBlackout:elem({hidden:false})}],
    ['server mute', {window:{ShowAgent:{status:() => ({server_muted:true})}}}],
    ['local page mute', {window:{__kunyuViewerAudio:{localMuted:true}}}],
  ];
  for (const [name, extra] of cases) {
    let calls = 0;
    const f = fixture('', () => {calls++; return ok();}, extra);
    assert.equal(f.entry.hidden, true, name);
    f.entry.dispatchEvent(new Event('click'));
    await flush();
    assert.equal(calls, 0, name);
    assert.equal(f.mic(), 0, name);
    assert.equal(f.dialog.open, false, name);
  }
});

test('unavailable device shows one human sentence and never opens the dialog', async () => {
  let calls = 0;
  const f = fixture('', () => {calls++; return disabled();});
  await flush();
  assert.equal(f.entry.disabled, true);
  assert.equal(f.entry.textContent, '语音对话暂未开通');
  assert.doesNotMatch(f.entry.textContent, /本机未开通|联系管理员|管理员/);
  f.entry.dispatchEvent(new Event('click'));
  await flush();
  assert.equal(calls, 1);
  assert.equal(f.mic(), 0);
  assert.equal(f.dialog.open, false);
});

test('gateway and token failures never open a dead dialog or leak details', async () => {
  for (const [name, response] of [
    ['server error', () => new Response('gateway detail', {status:500})],
    ['no token', () => new Response('gateway detail', {status:401})],
    ['unknown 403', () => Response.json({reason:'unknown', message:'管理员尚未为这台设备开放语音对话。'}, {status:403})],
    ['html 403', () => new Response('<html>gateway detail</html>', {status:403, headers:{'Content-Type':'text/html'}})],
  ]) {
    let calls = 0;
    const f = fixture('', async () => {calls++; return response();});
    await flush();
    assert.equal(f.entry.disabled, false, name);
    f.entry.dispatchEvent(new Event('click'));
    await flush(10);
    assert.equal(calls, 2, name);
    assert.equal(f.dialog.open, false, name);
    assert.equal(f.mic(), 0, name);
    assert.match(f.notice.textContent, /语音对话暂时不可用/, name);
    assert.doesNotMatch(f.notice.textContent, /gateway detail|<html>|管理员/, name);
  }
});

test('only a recognized home-chat response disables the entry', async () => {
  for (const response of [
    () => Response.json({reason:'device_not_enabled'}, {status:403}),
    () => Response.json({available:false}),
    () => Response.json({message:'管理员尚未为这台设备开放语音对话。'}, {status:403}),
  ]) {
    let calls = 0;
    const f = fixture('', async () => {calls++; return response();});
    await flush();
    assert.equal(f.entry.disabled, true);
    assert.equal(f.entry.textContent, '语音对话暂未开通');
    f.entry.dispatchEvent(new Event('click'));
    await flush();
    assert.equal(calls, 1);
    assert.equal(f.mic(), 0);
    assert.equal(f.dialog.open, false);
  }
  for (const response of [
    () => Response.json({reason:'home_entry_required'}, {status:403}),
    () => Response.json({reason:'unknown', message:'别乱猜'}, {status:403}),
    () => new Response('gateway detail', {status:403}),
  ]) {
    let calls = 0;
    const f = fixture('', async () => {calls++; return response();});
    await flush();
    assert.equal(f.entry.disabled, false);
    f.entry.dispatchEvent(new Event('click'));
    await flush(10);
    assert.equal(f.dialog.open, false);
    assert.match(f.notice.textContent, /语音对话暂时不可用/);
  }
});

test('enabled entry opens a usable dialog and only asks for the mic after access', async () => {
  const calls = [];
  const f = fixture('', async (url, options) => {
    calls.push([new URL(url).pathname, options.method]);
    return ok();
  });
  await flush(20);
  assert.equal(f.entry.disabled, false);
  assert.equal(f.stop.disabled, true);
  assert.equal(f.retry.disabled, true);
  f.entry.dispatchEvent(new Event('click'));
  await flush(30);
  assert.deepEqual(calls, [['/kunyu/api/home-chat/access','GET'],
    ['/kunyu/api/home-chat/access','GET']]);
  assert.equal(f.dialog.open, true);
  assert.match(f.status.textContent, /未获得麦克风权限/);
  assert.doesNotMatch(f.status.textContent, /未开通|管理员/);
  assert.equal(f.stop.disabled, true);
  assert.equal(f.retry.hidden, false);
  assert.equal(f.retry.disabled, false);
});

test('the × button and Esc both close and return focus to the trigger', async () => {
  for (const how of ['button', 'escape']) {
    const f = fixture('', async () => ok());
    await flush(20);
    f.entry.dispatchEvent(new Event('click'));
    await flush(30);
    assert.equal(f.dialog.open, true);
    if (how === 'button') f.close.dispatchEvent(new Event('click'));
    else f.dialog.dispatchEvent(new Event('cancel'));
    await flush();
    assert.equal(f.dialog.open, false, how);
    assert.equal(f.entry.focused, true, how);
    assert.equal(f.stop.disabled, true, how);
  }
});

// --- Transcript path: every entry goes through line(), JSON is sanitized, ---
// --- status markers are separate elements, and TTS only gets clean text. ---
function talkNode(tag = '') {
  const node = new EventTarget();
  Object.assign(node, {tagName:tag, children:[], dataset:{}, hidden:false, open:false,
    disabled:false, textContent:'', title:'', scrollTop:0, scrollHeight:0,
    style:{setProperty() {}, removeProperty() {}}, _attrs:new Map()});
  node.append = (...items) => {
    for (const item of items) {
      const child = typeof item === 'string' ? {textContent:item, nodeType:3} : item;
      child._parent = node; node.children.push(child);
    }
  };
  node.replaceChildren = (...items) => {node.children.length = 0; node.append(...items);};
  node.prepend = (...items) => {
    for (const item of items.reverse()) {
      const child = typeof item === 'string' ? {textContent:item, nodeType:3} : item;
      child._parent = node; node.children.unshift(child);
    }
  };
  node.remove = () => {
    const parent = node._parent;
    if (!parent) return;
    const at = parent.children.indexOf(node);
    if (at >= 0) parent.children.splice(at, 1);
  };
  node.setAttribute = (name, value) => node._attrs.set(name, String(value));
  node.removeAttribute = name => node._attrs.delete(name);
  node.closest = () => null;
  node.focus = () => {node.focused = true;};
  node.querySelector = () => null;
  Object.defineProperty(node, 'firstChild', {get: () => node.children[0] || null});
  return node;
}

const nodeText = node => node?.nodeType === 3 ? node.textContent
  : node?.children?.length ? node.children.map(nodeText).join('') : node?.textContent || '';
const rowsOf = log => log.children.map(item => ({
  speaker: nodeText(item.children[0]), body: nodeText(item.children[1]),
  status: nodeText(item.children[2]),
}));

function turnResponse(frames, type = 'text/event-stream', hold = false) {
  if (!type.startsWith('text/event-stream')) return new Response(frames, {headers:{'Content-Type':type}});
  let controller, closed = false;
  const stream = new ReadableStream({start(pump) {
    controller = pump;
    for (const frame of frames) pump.enqueue(new TextEncoder().encode(frame));
    if (!hold) {closed = true; pump.close();}
  }});
  return {response:new Response(stream, {headers:{'Content-Type':type}}),
    finish() {if (!closed) {closed = true; controller.close();}}};
}

async function until(check, turns = 400) {
  for (let i = 0; i < turns; i++) {
    if (check()) return;
    await new Promise(resolve => setTimeout(resolve, 0));
  }
  throw Error('condition not reached');
}

async function talk(turn, {playbackMs = 1} = {}) {
  const entry = talkNode('button'), dialog = talkNode('dialog'), status = talkNode('p');
  const log = talkNode('div'), notice = talkNode('div'), home = talkNode('div');
  const retry = talkNode('button'), stop = talkNode('button'), interrupt = talkNode('button');
  const nextTurn = talkNode('button'), close = talkNode('button');
  const doc = talkNode('document'), body = talkNode('body'), win = talkNode('window');
  retry.hidden = retry.disabled = stop.disabled = true;
  interrupt.hidden = nextTurn.hidden = true;
  body.classList = {contains:() => false};
  Object.assign(doc, {hidden:false, body, fullscreenElement:null});
  entry.parentElement = home;
  dialog.querySelector = key => ({
    '[role=status]':status, '[role=log]':log, '[data-retry]':retry, '[data-stop]':stop,
    '[data-interrupt]':interrupt, '[data-next-turn]':nextTurn, '[data-close]':close,
  })[key];
  dialog.showModal = () => {dialog.open = true;};
  dialog.close = () => {
    if (!dialog.open) return;
    dialog.open = false; dialog.dispatchEvent(new Event('close'));
  };
  doc.getElementById = key => ({
    homeVoiceStart:entry, homeVoiceChat:dialog, homeVoiceNotice:notice,
  })[key];
  doc.createElement = tag => talkNode(tag);
  const tts = [], sockets = [], calls = [], worklets = [];
  const fetchImpl = async (url, options = {}) => {
    const path = new URL(url).pathname;
    calls.push(path);
    if (path.endsWith('/api/home-chat/access')) return Response.json({available:true});
    if (path.endsWith('/api/home-chat/turn')) return turn();
    if (path.endsWith('/api/tts/preview')) {
      tts.push(JSON.parse(options.body).text);
      return new Response(new Uint8Array([0]), {headers:{'Content-Type':'audio/wav'}});
    }
    throw Error('unexpected request ' + path);
  };
  const track = {getSettings:() => ({echoCancellation:true}), stop() {}, onended:null};
  const stream = {getAudioTracks:() => [track], getTracks:() => [track]};
  const navigator = {connection:{saveData:false}, mediaDevices:{getUserMedia:async () => stream}};
  class FakeSocket {
    constructor(url) {this.url = url; sockets.push(this); this.bufferedAmount = 0; setImmediate(() => this.onopen?.());}
    send() {}
    close() {this.closed = true;}
  }
  class FakeNode {
    constructor() {this.port = {onmessage:null, close() {}}; worklets.push(this);}
    connect() {return this;}
    disconnect() {}
  }
  class FakeContext {
    constructor() {
      this.state = 'running'; this.sampleRate = 16000; this.currentTime = 0;
      this.outputLatency = 0; this.baseLatency = 0; this.destination = {};
      this.audioWorklet = {addModule:async () => {}};
    }
    resume() {return Promise.resolve();}
    close() {this.state = 'closed'; return Promise.resolve();}
    createMediaStreamSource() {return {connect() {}, disconnect() {}};}
    createGain() {return {gain:{value:0}, connect() {return this;}, disconnect() {}};}
    createBufferSource() {
      const out = {connect() {}, disconnect() {},
        start() {out.timer = setTimeout(() => out.onended?.(), playbackMs);},
        stop() {clearTimeout(out.timer);}};
      return out;
    }
    createBuffer(channels, length, rate) {
      return {duration:length / rate, sampleRate:rate, numberOfChannels:channels,
        getChannelData() {return new Float32Array(length);}};
    }
    decodeAudioData() {
      const samples = new Float32Array(8000);
      return Promise.resolve({duration:.5, sampleRate:16000, numberOfChannels:1,
        length:samples.length, getChannelData:() => samples});
    }
  }
  const later = (fn, ms) => {const timer = setTimeout(fn, ms); timer.unref?.(); return timer;};
  Object.assign(win, {isSecureContext:true, AudioWorkletNode:FakeNode});
  vm.runInNewContext(script, {
    document:doc, window:win, navigator, location:new URL('https://example.test/kunyu/index.html'),
    fetch:fetchImpl, URL, URLSearchParams, AbortController, Response, ReadableStream,
    TextEncoder, TextDecoder, atob:globalThis.atob, btoa:globalThis.btoa,
    Event, EventTarget, performance, setTimeout:later, clearTimeout, console,
    MutationObserver:class {observe() {}},
    AudioContext:FakeContext, AudioWorkletNode:FakeNode, WebSocket:FakeSocket,
  });
  await until(() => !entry.disabled);
  entry.dispatchEvent(new Event('click'));
  await until(() => sockets.length > 0 && dialog.open);
  await flush(10);
  // 与 web/assets/js/home-voice-input.js 的 paired 协议对齐：每帧带 AEC 参考与 at 时间戳；
  // 用 300Hz 正弦而不是 DC：voiceLike 会拒绝直流/平滑哼声，80ms 起音需要两个 1024 帧。
  const loud = new Float32Array(1024);
  for (let i = 0; i < loud.length; i++) loud[i] = .6 * Math.sin(2 * Math.PI * 300 * i / 16000);
  for (let f = 1; f <= 2; f++) {
    worklets[0].port.onmessage({data:{samples:new Float32Array(loud),
      output:new Float32Array(1024), at:1 + f * 0.064}});
  }
  for (let i = 0; i < 12; i++) {
    worklets[0].port.onmessage({data:{samples:new Float32Array(1024),
      output:new Float32Array(1024), at:1 + (i + 3) * 0.064}});
  }
  await until(() => status.textContent.includes('正在识别'));
  sockets[0].onmessage?.({data:JSON.stringify({is_final:true, text:'测试问题？'})});
  return {entry, dialog, status, log, interrupt, tts, sockets,
    rows:() => rowsOf(log), close:() => dialog.close()};
}

const noRawJson = rows => {
  const text = rows.map(row => row.body + row.status).join('\n');
  assert.doesNotMatch(text, /{"|text"\s*:/, text);
  assert.doesNotMatch(text, /\{"text"/, text);
};

test('normal SSE answer renders one labelled line and TTS gets clean text', async () => {
  const f = await talk(() => turnResponse([
    'event: sentence\ndata: {"text":"你好，很高兴见到你！"}\n\n',
    'event: done\ndata: {}\n\n',
  ]).response);
  try { await until(() => f.rows().some(row => row.speaker === '小泰' && row.body)); } catch(e) { console.log('NORMAL DEBUG', f.status.textContent, JSON.stringify(f.rows()), f.tts, f.log.children.length); throw e; }
  await until(() => f.status.textContent.includes('正在听'));
  const rows = f.rows();
  assert.deepEqual(rows.map(row => row.speaker), ['你', '小泰']);
  assert.equal(rows[1].body, '你好，很高兴见到你！');
  assert.equal(rows[1].status, '');
  noRawJson(rows);
  assert.deepEqual(f.tts, ['你好，很高兴见到你！']);
  f.close();
});

test('nested JSON is unwrapped before render and TTS; interruption is a badge', async () => {
  const held = turnResponse([
    'event: sentence\ndata: {"text":"{\\"text\\":\\"哈哈，也许吧。\\"}"}\n\n',
  ], 'text/event-stream', true);
  const f = await talk(() => held.response, {playbackMs:2000});
  await until(() => f.rows().some(row => row.speaker === '小泰' && row.body));
  f.interrupt.dispatchEvent(new Event('click'));
  await until(() => f.rows()[1]?.status === '（已打断）');
  const rows = f.rows();
  assert.equal(rows[1].body, '哈哈，也许吧。');
  assert.equal(rows[1].status, '（已打断）');
  assert.equal(rows[1].status.includes('哈哈'), false);
  assert.doesNotMatch(rows[1].body, /（已打断）/);
  noRawJson(rows);
  assert.deepEqual(f.tts, ['哈哈，也许吧。']);
  f.close();
});

test('voice error keeps the transcript clean and shows a human status', async () => {
  const f = await talk(() => turnResponse([
    'event: error\ndata: {"stage":"voice"}\n\n',
  ]).response);
  await until(() => f.status.textContent.includes('语音暂时不可用'));
  const rows = f.rows();
  assert.deepEqual(rows.map(row => row.speaker), ['你']);
  noRawJson(rows);
  assert.deepEqual(f.tts, []);
  f.close();
});

test('legacy non-SSE JSON fallback is sanitized before render and TTS', async () => {
  for (const field of ['text', 'content']) {
    const body = JSON.stringify({[field]:'{"text":"旧版回答"}'});
    const f = await talk(() => turnResponse(body, 'application/json'));
    await until(() => f.rows().some(row => row.speaker === '小泰' && row.body));
    const rows = f.rows();
    assert.equal(rows[1].body, '旧版回答', field);
    noRawJson(rows);
    assert.deepEqual(f.tts, ['旧版回答'], field);
    f.close();
  }
});

test('partial or malformed sentence data never reaches the transcript', async () => {
  const f = await talk(() => turnResponse([
    'event: sentence\ndata: {"text":\n\n',
  ]).response);
  await until(() => f.status.textContent.includes('回复格式异常'));
  const rows = f.rows();
  assert.deepEqual(rows.map(row => row.speaker), ['你']);
  noRawJson(rows);
  assert.deepEqual(f.tts, []);
  f.close();
});

test('unknown events are skipped and multi-line SSE data still renders', async () => {
  const f = await talk(() => turnResponse([
    'event: note\ndata: not-json\n\n',
    ': keepalive\n\n',
    'event: sentence\ndata: {"text":\ndata: "多行回答"}\n\n',
    'event: done\ndata: {}\n\n',
  ]).response);
  await until(() => f.rows().some(row => row.speaker === '小泰' && row.body));
  const rows = f.rows();
  assert.equal(rows[1].body, '多行回答');
  assert.deepEqual(f.tts, ['多行回答']);
  f.close();
});
