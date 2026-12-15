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

function fixture(search, fetch) {
  const entry = elem(), dialog = elem(), status = elem(), log = elem();
  const retry = elem({hidden:true, disabled:true}), stop = elem({disabled:true});
  const interrupt = elem({hidden:true}), nextTurn = elem({hidden:true}), close = elem();
  const notice = elem({hidden:true});
  const doc = elem(), body = elem(), home = elem();
  body.classList = {contains:()=>false};
  Object.assign(doc, {hidden:false, body});
  entry.parentElement = home;
  doc.getElementById = key => ({
    homeVoiceStart:entry, homeVoiceChat:dialog, homeVoiceNotice:notice,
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
  Object.assign(window, {isSecureContext:true, AudioWorkletNode:class {}});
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

test('plain homepage and stage-control page probe once and keep the enabled entry', async () => {
  for (const search of ['', '?show_control=1']) {
    let calls = 0;
    const f = fixture(search, () => {calls++; return ok();});
    assert.equal(f.entry.hidden, false);
    await flush();
    assert.equal(calls, 1);
    assert.equal(f.entry.hidden, false);
    assert.equal(f.entry.disabled, false);
    assert.equal(f.entry.textContent, '和 AI 对话');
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
