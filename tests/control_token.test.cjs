// control-token.js: URL token hygiene, rotation/401 recovery, protected prefixes and Request/URL handling.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const SRC = fs.readFileSync(path.join(__dirname, '../web/assets/js/control-token.js'), 'utf8');
const KEY = 'kunyu_control_token_v1';

function createEnv({href = 'https://app.test/console.html', search = '', stored = '', realFetch} = {}) {
  let current = new URL(href + search);
  const store = new Map();
  if (stored) store.set(KEY, stored);
  const replaced = [];
  const location = {
    get href() { return current.href; },
    get search() { return current.search; },
    get origin() { return current.origin; },
    get pathname() { return current.pathname; },
  };
  const history = {
    state: {fixture: true},
    replaceState(state, title, url) {
      replaced.push({state, title, url});
      if (url) current = new URL(String(url), current.href);
    },
  };
  const localStorage = {
    getItem: k => store.has(k) ? store.get(k) : null,
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: k => store.delete(k),
  };
  const calls = [];
  const fetchMock = realFetch || (async (input, init) => {
    calls.push({input, init});
    return {status: 200, ok: true};
  });
  const window = {fetch: fetchMock};
  const context = {
    window, location, history, localStorage,
    URL, URLSearchParams, Headers, Request, console,
  };
  vm.runInNewContext(SRC, context);
  return {
    window, store, replaced, calls,
    location: () => current,
    fetch: window.fetch,
  };
}

test('url token is remembered and stripped from the address bar', () => {
  const env = createEnv({search: '?token=secret&panel=1#/agenda'});
  assert.equal(env.store.get(KEY), 'secret');
  assert.equal(env.location().search, '?panel=1');
  assert.equal(env.location().hash, '#/agenda');
  assert.equal(env.window.KunyuControlToken.get(), 'secret');
  assert.equal(env.replaced.length, 1);
  assert.equal(env.replaced[0].state.fixture, true);
});

test('url token rotates a stale local token instead of locking to old value', () => {
  const env = createEnv({stored: 'old-token', search: '?token=new-token'});
  assert.equal(env.store.get(KEY), 'new-token');
  assert.equal(env.window.KunyuControlToken.get(), 'new-token');
  assert.equal(env.location().search, '');
});

test('401 response clears the poisoned stored token', async () => {
  let sentHeader = '';
  const env = createEnv({
    stored: 'poison-token',
    realFetch: async (input, init) => {
      sentHeader = init && init.headers ? init.headers.get('X-Control-Token') : '';
      return {status: 401, ok: false};
    },
  });
  const response = await env.fetch('/api/show/state');
  assert.equal(response.status, 401);
  assert.equal(sentHeader, 'poison-token');
  assert.equal(env.store.has(KEY), false);
});

test('isProtected covers all control surfaces enforced by auth_middleware', () => {
  const env = createEnv();
  const protectedUrls = [
    '/api/host/status', '/api/admin/metrics', '/api/show/state',
    '/api/show/rehearsal-plan', '/api/programme', '/v1/audio/voices',
    '/v1/audio/speech', '/offer', '/record', '/record/session-1',
  ];
  for (const url of protectedUrls) {
    assert.equal(env.window.KunyuControlToken.isProtected(url), true, url);
  }
  assert.equal(env.window.KunyuControlToken.isProtected('/index.html'), false);
  assert.equal(env.window.KunyuControlToken.isProtected('https://evil.test/api/host/status'), false);
});

test('withToken preserves Request headers and merges init headers without overriding token', async () => {
  let seen = null;
  const env = createEnv({
    stored: 'stored-token',
    realFetch: async (input, init) => {
      seen = {input, init};
      return {status: 200, ok: true};
    },
  });
  const request = new Request('https://app.test/api/show/state', {
    headers: {'X-Existing': '1', 'X-Control-Token': 'request-token'},
  });
  await env.fetch(request, {headers: {'X-Init': '2'}});
  assert.ok(seen && seen.init && seen.init.headers);
  assert.equal(seen.init.headers.get('X-Existing'), '1');
  assert.equal(seen.init.headers.get('X-Init'), '2');
  assert.equal(seen.init.headers.get('X-Control-Token'), 'request-token');
});

test('withToken handles URL instances', async () => {
  let seen = null;
  const env = createEnv({
    stored: 'stored-token',
    realFetch: async (input, init) => {
      seen = {input, init};
      return {status: 200, ok: true};
    },
  });
  const url = new URL('https://app.test/api/programme');
  await env.fetch(url);
  assert.ok(seen && seen.init && seen.init.headers);
  assert.equal(seen.init.headers.get('X-Control-Token'), 'stored-token');
});
