// Homepage new-meeting session helper: unique ids, scoped workspace, legacy cleanup.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const session = require('../web/assets/js/meeting-session.js');
const core = require('../web/assets/js/kickoff-core.js');

function stores(seed = {}) {
  const make = (initial) => {
    const data = new Map(Object.entries(initial));
    return {
      getItem: k => data.has(k) ? data.get(k) : null,
      setItem: (k, v) => data.set(k, String(v)),
      removeItem: k => data.delete(k),
      dump: () => Object.fromEntries([...data.entries()].sort()),
    };
  };
  return {sessionStorage: make(seed), localStorage: make(seed)};
}

test('new ids are unique and valid rundown ids', () => {
  const ids = new Set();
  for (let i = 0; i < 200; i++) {
    const id = session.newId(1700000000000 + i, Math.random);
    assert.match(id, /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/);
    assert.equal(session.validId(id), true);
    ids.add(id);
  }
  assert.equal(ids.size, 200);
  assert.equal(session.validId('../old'), false);
  assert.equal(session.validId(''), false);
  assert.equal(session.validId('a.b'), false);
});

test('startNew creates a fresh plan and clears old tab leftovers', () => {
  const s = stores({
    'kunyu.console.agenda': 'old',
    'kunyu.demo.plan': 'old',
    'kunyu.demo.workspace': 'old',
    'kunyu.simple-opening.v1': 'old',
    'kunyu.rundown.check': 'old',
    'kunyu_console_tab_control_v2': 'old',
    'kunyu.demo.workspace.v1': 'old',
    'kunyu_control_token_v1': 'keep-token',
  });
  const started = session.startNew(s, {core, now: 1700000000000, localOutput: true});
  assert.match(started.id, /^mtg-/);
  assert.match(started.url, /^\.\/console\.html\?/);
  const query = new URLSearchParams(started.url.split('?')[1]);
  assert.equal(query.get('session'), started.id);
  assert.equal(query.get('new'), '1');
  assert.equal(query.get('output'), 'local');
  for (const key of session.LEGACY_SESSION_KEYS) {
    assert.equal(s.sessionStorage.getItem(key), null, key);
  }
  assert.equal(s.localStorage.getItem('kunyu.demo.workspace.v1'), null);
  // The control token is not session state and survives.
  assert.equal(s.localStorage.getItem('kunyu_control_token_v1'), 'keep-token');
  const plan = JSON.parse(started.snapshot.plan);
  assert.equal(plan.schema, 'kunyu-kickoff-plan/1');
  assert.equal(plan.cues.some(c => c.id === 'cue-1'), true);
  assert.equal(plan.cues.some(c => c.id === '01'), false);
  const scoped = JSON.parse(s.sessionStorage.getItem(session.workspaceKey(started.id)));
  assert.equal(scoped.rundownId, started.id);
  assert.equal(scoped.meetingWorkspaceKey, '');
  assert.deepEqual(scoped.drafts, []);
});

test('workspaces and mirrors are isolated per rundown id', () => {
  const s = stores();
  const a = session.startNew(s, {core, now: 1});
  const b = session.startNew(s, {core, now: 2});
  assert.notEqual(a.id, b.id);
  const valueA = JSON.parse(s.sessionStorage.getItem(session.workspaceKey(a.id)));
  const valueB = JSON.parse(s.sessionStorage.getItem(session.workspaceKey(b.id)));
  assert.equal(valueA.rundownId, a.id);
  assert.equal(valueB.rundownId, b.id);
  assert.equal(session.readWorkspace(s.sessionStorage, a.id).rundownId, a.id);
  // A wrong or foreign record under a different key is never accepted.
  s.sessionStorage.setItem(session.workspaceKey(b.id), JSON.stringify({rundownId: a.id, plan: '{}', drafts: []}));
  assert.equal(session.readWorkspace(s.sessionStorage, b.id), null);
  assert.equal(session.readWorkspace(s.sessionStorage, 'missing'), null);
});

test('new session ids carry creation time for stale ended-card isolation', () => {
  const id = session.newId(1700000000000, Math.random);
  assert.equal(session.sessionCreatedAt(id), 1700000000000);
  assert.equal(session.sessionCreatedAt('old-a'), 0);
  assert.equal(session.sessionCreatedAt(''), 0);
});

test('retiring a closed phase only records ended meetings with a real start', () => {
  const s = stores();
  const closed = {running: false, state: 'closed', phase: null, started_at: 1010,
                  ended_at: 2020, instance_id: 'inst-old', title: '上一场'};
  assert.equal(session.retireClosedPhase(closed, s.localStorage), 'closed:inst-old');
  assert.equal(s.localStorage.getItem(session.PHASE_RETIRED_KEY), 'closed:inst-old');
  assert.equal(session.phaseKey(closed, 'closed'), 'closed:inst-old');
  // running / idle / cancelled-without-start never retire the ended card.
  assert.equal(session.retireClosedPhase({...closed, running: true}, s.localStorage), '');
  assert.equal(session.retireClosedPhase({...closed, state: 'idle'}, s.localStorage), '');
  assert.equal(session.retireClosedPhase({...closed, started_at: null}, s.localStorage), '');
  assert.equal(s.localStorage.getItem(session.PHASE_RETIRED_KEY), 'closed:inst-old');
});
