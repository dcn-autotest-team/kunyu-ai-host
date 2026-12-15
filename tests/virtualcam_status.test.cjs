// Service-free: 直接跑 web/virtualcam.html 的页内脚本，验证 /is_speaking 状态判定。
// 回归 #370：没有引擎会话时后端回 HTTP 404 + JSON {message:"session not found"}，
// 页面必须显示「引擎未连接」，不能误判成「引擎连接异常 / 检查服务是否重启」。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const html = readFileSync(join(__dirname, '../web/virtualcam.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];

function fixture(fetchImpl) {
  const nodes = new Map();
  function node(id) {
    if (!nodes.has(id)) {
      nodes.set(id, {
        id, className: '', innerHTML: '', textContent: '', hidden: true, value: '',
        dataset: {}, tabIndex: 0, replaceChildren() {}, append() {},
        addEventListener() {}, setAttribute() {},
      });
    }
    return nodes.get(id);
  }
  const listeners = new Map();
  const intervals = [];
  const timeouts = [];
  const errors = [];
  const sandbox = {
    document: {
      getElementById: node,
      createElement: () => node('created-' + nodes.size),
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
    },
    fetch: fetchImpl,
    console: {log() {}, error: (...args) => errors.push(args)},
    JSON, String, Promise, Error,
    localStorage: {getItem: () => null, setItem() {}},
    setTimeout: (fn, ms) => { timeouts.push([fn, ms]); return timeouts.length; },
    setInterval: (fn, ms) => { intervals.push([fn, ms]); return intervals.length; },
    clearTimeout() {}, clearInterval() {},
    KunyuDialog: {once: (key, fn) => fn(), notice() {}, confirm: () => Promise.resolve(true)},
  };
  vm.runInNewContext(script, sandbox);
  return {
    sandbox, node, intervals, timeouts, errors,
    domReady() { (listeners.get('DOMContentLoaded') || []).forEach((fn) => fn()); },
  };
}

const jsonResponse = (body, status = 200) => new Response(
  JSON.stringify(body), {status, headers: {'Content-Type': 'application/json'}});

function snapshot(f) {
  const hint = f.node('engineHint');
  return {
    indicator: f.node('statusIndicator').innerHTML,
    hint: hint.innerHTML + hint.textContent,
    hintHidden: hint.hidden,
  };
}

async function statusFor(response) {
  const f = fixture(async () => response);
  await f.sandbox.checkStatus();
  return snapshot(f);
}

function assertOffline(s) {
  assert.match(s.indicator, /引擎未连接/);
  assert.doesNotMatch(s.indicator, /引擎连接异常/);
  assert.match(s.hint, /引擎会话未建立（session not found）/);
  assert.doesNotMatch(s.hint, /请检查服务是否运行/);
}

function assertEngineError(s) {
  assert.match(s.indicator, /引擎连接异常/);
  assert.match(s.hint, /无法连接播控引擎/);
  assert.doesNotMatch(s.hint, /引擎会话未建立/);
}

test('没有会话（404 + JSON session not found）显示「引擎未连接」，不是「连接异常」', async () => {
  // 线上实测响应体（server/routes.py json_error）
  assertOffline(await statusFor(jsonResponse({code: -1, message: 'session not found', msg: 'session not found'}, 404)));
  // 只带 message 的新信封
  assertOffline(await statusFor(jsonResponse({code: -1, message: 'session not found'}, 404)));
  // 只带历史 msg 字段
  assertOffline(await statusFor(jsonResponse({code: -1, msg: 'No session'}, 404)));
  // 200 + code!==0 的老口径仍然识别
  assertOffline(await statusFor(jsonResponse({code: -1, msg: 'session not found'})));
});

test('真实故障仍然报「引擎连接异常」：非 JSON、5xx、其它 404 文案、网络错误', async () => {
  assertEngineError(await statusFor(new Response('502 Bad Gateway', {status: 500})));
  assertEngineError(await statusFor(new Response('<html>not found</html>', {
    status: 200, headers: {'Content-Type': 'text/html'}})));
  assertEngineError(await statusFor(new Response('', {status: 500})));
  assertEngineError(await statusFor(jsonResponse({code: -1, message: 'upstream boom'}, 502)));
  assertEngineError(await statusFor(jsonResponse({code: -1, message: 'not found'}, 404)));
  const f = fixture(async () => { throw new TypeError('Failed to fetch'); });
  await f.sandbox.checkStatus();
  assertEngineError(snapshot(f));
  // 真错误不被静默：网络失败仍然 console.error
  assert.equal(f.errors.length, 1);
});

test('有会话时按 /is_speaking 的 data 显示说话中/静音中，并隐藏引擎提示', async () => {
  const speaking = await statusFor(jsonResponse({code: 0, data: true}));
  assert.match(speaking.indicator, /说话中/);
  assert.equal(speaking.hintHidden, true);
  const silent = await statusFor(jsonResponse({code: 0, data: false}));
  assert.match(silent.indicator, /静音中/);
  assert.equal(silent.hintHidden, true);
  assert.equal(silent.hint, '');
});

test('轮询节奏保持 3 秒一次，首屏立即检查一次', async () => {
  let polls = 0;
  const f = fixture(async () => { polls++; return jsonResponse({code: 0, data: false}); });
  f.domReady();
  assert.equal(polls, 1);
  assert.equal(f.intervals.length, 1);
  assert.equal(f.intervals[0][1], 3000);
  // 每次 tick 只发一次查询，不再叠加新的轮询任务
  f.intervals[0][0]();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(polls, 2);
  assert.equal(f.intervals.length, 1);
});
