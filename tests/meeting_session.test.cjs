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

test('ended closure requires authoritative archive identity, not creation clock', () => {
  const created = 1700000000000;
  const endedId = session.newId(created, Math.random);
  const laterId = session.newId(created + 60000, Math.random);
  const closed = {running: false, state: 'closed', phase: null, meeting_key: 'meet-A',
                  started_at: created + 1000, ended_at: created + 5000};
  const archive = {status: 'closed', meeting_key: 'meet-A', rundown_id: endedId};
  // Time alone is never enough: another meeting's closure must not end this draft.
  assert.equal(session.sessionEndedBy(endedId, closed), false);
  assert.equal(session.sessionEndedBy(endedId, closed, archive), true);
  assert.equal(session.sessionEndedBy(laterId, closed, archive), false);
  // Clock skew: same authoritative rundown still counts even if created after ended_at.
  assert.equal(session.sessionEndedBy(laterId, closed, {...archive, rundown_id: laterId}), true);
  assert.equal(session.archiveEndsSession(endedId, 'meet-A', archive), true);
  assert.equal(session.archiveEndsSession(endedId, 'meet-B', archive), false);
  assert.equal(session.archiveEndsSession(endedId, 'meet-A', {...archive, status: 'live'}), false);
  // Cancelled prepare has no started_at; idle/running meetings are not ended.
  assert.equal(session.sessionEndedBy(endedId, {...closed, started_at: 0, ended_at: 0}, archive), false);
  assert.equal(session.sessionEndedBy(endedId, {...closed, running: true}, archive), false);
  assert.equal(session.sessionEndedBy(endedId, {...closed, state: 'idle', phase: null}, archive), false);
  assert.equal(session.sessionEndedBy('legacy.draft', closed, {...archive, rundown_id: 'legacy.draft'}), false);
});

test('started marker and clearSession drop only the ended session', () => {
  const s = stores({'kunyu_control_token_v1': 'keep-token'});
  const ended = 'mtg-ended-1';
  const other = 'mtg-keep-2';
  s.localStorage.setItem('kunyu.session.last.v1', ended);
  s.localStorage.setItem('kunyu.last-rundown.v1', ended);
  s.localStorage.setItem(session.workspaceKey(ended), 'ended-workspace');
  s.localStorage.setItem(session.mirrorKey(ended), 'ended-mirror');
  s.sessionStorage.setItem(session.workspaceKey(ended), 'ended-workspace');
  s.sessionStorage.setItem('kunyu.rehearsal.rundown.v1', ended);
  s.sessionStorage.setItem('kunyu.control.rehearsal-plan.' + ended, '{}');
  s.localStorage.setItem(session.mirrorKey(other), 'other-mirror');
  s.sessionStorage.setItem(session.workspaceKey(other), 'other-workspace');
  assert.equal(session.markStarted(s.localStorage, ended), true);
  assert.equal(session.markStarted(s.localStorage, ended), true);
  assert.equal(session.wasStarted(s.localStorage, ended), true);
  assert.equal(session.wasStarted(s.localStorage, other), false);
  assert.equal(session.clearSession(s, ended), true);
  assert.equal(s.localStorage.getItem(session.workspaceKey(ended)), null);
  assert.equal(s.localStorage.getItem(session.mirrorKey(ended)), null);
  assert.equal(s.sessionStorage.getItem(session.workspaceKey(ended)), null);
  assert.equal(s.localStorage.getItem('kunyu.session.last.v1'), null);
  assert.equal(s.localStorage.getItem('kunyu.last-rundown.v1'), null);
  assert.equal(s.sessionStorage.getItem('kunyu.rehearsal.rundown.v1'), null);
  assert.equal(s.sessionStorage.getItem('kunyu.control.rehearsal-plan.' + ended), null);
  assert.equal(s.localStorage.getItem(session.STARTED_KEY), null);
  // Unrelated session and token stay intact.
  assert.equal(s.localStorage.getItem(session.mirrorKey(other)), 'other-mirror');
  assert.equal(s.sessionStorage.getItem(session.workspaceKey(other)), 'other-workspace');
  assert.equal(s.localStorage.getItem('kunyu_control_token_v1'), 'keep-token');
});

test('started marker survives other sessions and clears only its own id', () => {
  const s = stores();
  assert.equal(session.markStarted(s.localStorage, 's1'), true);
  assert.equal(session.markStarted(s.localStorage, 's2'), true);
  assert.deepEqual(session.startedIds(s.localStorage), ['s1', 's2']);
  s.localStorage.setItem('kunyu.session.last.v1', 's2');
  assert.equal(session.clearSession(s, 's1'), true);
  assert.deepEqual(session.startedIds(s.localStorage), ['s2']);
  assert.equal(s.localStorage.getItem('kunyu.session.last.v1'), 's2');
  assert.equal(session.wasStarted(s.localStorage, 's2'), true);
});
