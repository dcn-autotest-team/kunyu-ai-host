/* 主页「开始会议」创建的新会话：一条会议 = 一个全新的 rundown_id。
 * 会前草稿、已选环节和历史台账都按 rundown_id 分开存；旧会议的 sessionStorage /
 * localStorage 残留不能成为新会话的输入。会话真正开会时仍由服务端生成唯一的
 * meeting_key 与 instance_id，这里不提前伪造。 */
(function (root, build) {
  'use strict';
  const api = build();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.KunyuMeetingSession = api;
}(globalThis, function () {
  'use strict';
  const WORKSPACE_PREFIX = 'kunyu.session.workspace.v1.';
  const MIRROR_PREFIX = 'kunyu.session.mirror.v1.';
  const LAST_KEY = 'kunyu.session.last.v1';
  const STARTED_KEY = 'kunyu.session.started.v1';
  const REHEARSAL_LAST_KEY = 'kunyu.last-rundown.v1';
  const REHEARSAL_SESSION_KEYS = Object.freeze([
    'kunyu.rehearsal.rundown.v1', 'kunyu.meeting-agenda.rundown',
  ]);
  const REHEARSAL_MIRROR_PREFIX = 'kunyu.control.rehearsal-plan.';
  const LEGACY_SESSION_KEYS = Object.freeze([
    'kunyu.console.agenda', 'kunyu.demo.plan', 'kunyu.demo.incoming',
    'kunyu.demo.workspace', 'kunyu.simple-opening.v1', 'kunyu.rundown.check',
    'kunyu.meeting-agenda.incoming', 'kunyu.meeting-agenda.last-handoff',
    'kunyu.meeting-agenda.rundown', 'kunyu.rehearsal.rundown.v1',
    'kunyu_console_tab_control_v2',
  ]);
  const LEGACY_LOCAL_KEYS = Object.freeze(['kunyu.demo.workspace.v1']);
  const ID_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;
  const MEETING_KEY_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$/;
  const validId = value => typeof value === 'string' && ID_RE.test(value);
  const validMeetingKey = value => typeof value === 'string' && MEETING_KEY_RE.test(value);
  const PHASE_RETIRED_KEY = 'kunyu.session.phase-retired.v1';
  const SESSION_TIME_RE = /^mtg-([0-9a-z]+)-[0-9a-z]+$/;

  function newId(now, random) {
    const clock = Number.isFinite(now) ? now : Date.now();
    const pick = typeof random === 'function' ? random : Math.random;
    let rnd = '';
    try {
      const bytes = new Uint32Array(3);
      if (globalThis.crypto && typeof globalThis.crypto.getRandomValues === 'function') {
        globalThis.crypto.getRandomValues(bytes);
      } else {
        for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(pick() * 0xffffffff);
      }
      rnd = Array.from(bytes, n => n.toString(36).padStart(7, '0')).join('').slice(0, 16);
    } catch (_) {
      rnd = Math.floor(pick() * 0xffffffffffff).toString(36).padStart(10, '0');
    }
    const id = 'mtg-' + clock.toString(36) + '-' + rnd;
    return id.length <= 64 ? id : id.slice(0, 64);
  }

  function freshPlan(core) {
    if (!core || typeof core.exportPlan !== 'function') throw new Error('缺少节目单模板');
    const template = core.defaultProgramme && core.defaultProgramme.cues;
    if (!Array.isArray(template) || !template.length) throw new Error('缺少节目单模板');
    // New cue ids keep any stray per-cue local draft from matching by accident.
    const cues = template.map((cue, index) => Object.assign({}, cue, {id: 'cue-' + String(index + 1)}));
    return core.exportPlan(cues);
  }

  function adoptPlan(core, source) {
    if (!core || typeof core.importPlan !== 'function' || typeof core.exportPlan !== 'function')
      throw new Error('缺少节目单解析');
    const parsed = core.importPlan(typeof source === 'string' ? source : JSON.stringify(source));
    if (!Array.isArray(parsed) || !parsed.length) throw new Error('节目单为空');
    return core.exportPlan(parsed.map((cue, index) => Object.assign({}, cue, {
      id: String(cue && cue.id || ('cue-' + String(index + 1))),
    })));
  }

  const workspaceKey = id => validId(id) ? WORKSPACE_PREFIX + id : '';
  const mirrorKey = id => validId(id) ? MIRROR_PREFIX + id : '';

  // 新会话 id 里带创建时刻（ms, base36）：观众屏可据此区分「上一场的结束卡」
  // 和「本场新建会议后的新大屏」，不依赖服务器时钟或内存里有没有跑过旧会议。
  function sessionCreatedAt(id) {
    const match = SESSION_TIME_RE.exec(String(id || ''));
    if (!match) return 0;
    const ms = parseInt(match[1], 36);
    return Number.isFinite(ms) && ms > 0 ? ms : 0;
  }

  function phaseKey(meeting, mode) {
    if (!meeting || typeof meeting !== 'object') return '';
    const id = String(meeting.instance_id || meeting.event_id || '').trim();
    const rest = [String(meeting.started_at || meeting.starts_at || ''), String(meeting.title || '')].join('|');
    return String(mode || '') + ':' + (id || rest);
  }

  // 新建下一场会议时把上一场「会议已结束」的结束卡记为本机已退休：
  // 已打开的旧观众屏会收起旧卡，新打开的大屏也不再重放它。只记 key，不改 ShowState。
  function retireClosedPhase(meeting, store) {
    if (!meeting || typeof meeting !== 'object' || meeting.running === true) return '';
    const name = String(meeting.state || '').toLowerCase();
    const phase = String(meeting.phase || '').toLowerCase();
    if (!['closed', 'ended', 'failed'].includes(name) && phase !== 'closed') return '';
    if (!(Number(meeting.started_at || 0) > 0)) return '';
    const key = phaseKey(meeting, 'closed');
    try { if (store) store.setItem(PHASE_RETIRED_KEY, key); } catch (_) { /* 隐私模式 */ }
    return key;
  }
  // 会议已真正结束（取消准备落成 closed 但没有 started_at，不算散场）。
  function meetingEndedAt(meeting) {
    if (!meeting || typeof meeting !== 'object' || meeting.running === true) return 0;
    const name = String(meeting.state || '').toLowerCase();
    const phase = String(meeting.phase || '').toLowerCase();
    if (!['closed', 'ended', 'failed'].includes(name) && phase !== 'closed') return 0;
    const started = Number(meeting.started_at || 0);
    if (!(started > 0)) return 0;
    const ended = Number(meeting.ended_at || 0);
    return ended > 0 ? ended : started;
  }

  // 只有服务端同场归档才能证明 session 已结束：归档 status=closed 且
  // rundown_id 精确等于该 session，meeting_key 也必须与请求键一致（若带）。
  // 时间先后会被跨场、复用的时钟或其它会议污染，不再作为删除草稿的依据。
  function archiveEndsSession(id, key, record) {
    if (!validId(id) || !validMeetingKey(key) || !record || typeof record !== 'object') return false;
    if (String(record.status || '').toLowerCase() !== 'closed') return false;
    if (String(record.rundown_id || '') !== id) return false;
    const recordKey = String(record.meeting_key || '');
    return !recordKey || recordKey === key;
  }
  function sessionEndedBy(id, meeting, archive, key) {
    if (!(meetingEndedAt(meeting) > 0)) return false;
    const archiveKey = validMeetingKey(key) ? key : String(archive?.meeting_key || '');
    return archiveEndsSession(id, archiveKey, archive);
  }

  // 会议实际开过后记下 session id：即使 ShowState 之后回落成 idle，也不能再当
  // 未开始草稿恢复。只存 id，不存台词或租约。
  function startedIds(store) {
    if (!store) return [];
    try {
      const raw = JSON.parse(store.getItem(STARTED_KEY) || '[]');
      return Array.isArray(raw) ? raw.filter(validId) : [];
    } catch (_) {
      return [];
    }
  }

  function markStarted(store, id) {
    if (!store || !validId(id)) return false;
    const list = startedIds(store);
    if (list.includes(id)) return true;
    list.push(id);
    try {
      store.setItem(STARTED_KEY, JSON.stringify(list.slice(-64)));
      return true;
    } catch (_) {
      return false;
    }
  }

  function wasStarted(store, id) {
    return validId(id) && startedIds(store).includes(id);
  }

  // 结束会议后清掉对应 session 的草稿/续接标记；其它 session 的键不动。
  function clearSession(stores, id) {
    if (!validId(id)) return false;
    const safe = stores || {};
    let cleared = false;
    const remove = (store, key) => {
      if (!store || !key) return;
      try {
        if (store.getItem(key) !== null) { store.removeItem(key); cleared = true; }
      } catch (_) { /* 隐私模式 */ }
    };
    const removeIfValue = (store, key) => {
      if (!store) return;
      try {
        if (store.getItem(key) === id) { store.removeItem(key); cleared = true; }
      } catch (_) { /* 隐私模式 */ }
    };
    remove(safe.sessionStorage, workspaceKey(id));
    remove(safe.localStorage, workspaceKey(id));
    remove(safe.sessionStorage, mirrorKey(id));
    remove(safe.localStorage, mirrorKey(id));
    remove(safe.sessionStorage, REHEARSAL_MIRROR_PREFIX + id);
    for (const key of REHEARSAL_SESSION_KEYS) removeIfValue(safe.sessionStorage, key);
    for (const key of [LAST_KEY, REHEARSAL_LAST_KEY]) {
      removeIfValue(safe.localStorage, key);
      removeIfValue(safe.sessionStorage, key);
    }
    for (const store of [safe.localStorage, safe.sessionStorage]) {
      if (!store) continue;
      const list = startedIds(store);
      if (!list.includes(id)) continue;
      const next = list.filter(value => value !== id);
      try {
        if (next.length) store.setItem(STARTED_KEY, JSON.stringify(next));
        else store.removeItem(STARTED_KEY);
        cleared = true;
      } catch (_) { /* 隐私模式 */ }
    }
    return cleared;
  }

  const blankSnapshot = (id, plan) => ({
    plan, drafts: [], selected: '', rundownId: id, meetingWorkspaceKey: '',
  });

  function readWorkspace(store, id) {
    if (!store || !validId(id)) return null;
    try {
      const raw = JSON.parse(store.getItem(workspaceKey(id)) || 'null');
      if (!raw || typeof raw !== 'object' || raw.rundownId !== id ||
          typeof raw.plan !== 'string' || !Array.isArray(raw.drafts)) return null;
      return raw;
    } catch (_) {
      return null;
    }
  }

  function writeWorkspace(sessionStore, localStore, id, value) {
    if (!validId(id) || !value) return false;
    let ok = false;
    try {
      if (sessionStore) { sessionStore.setItem(workspaceKey(id), JSON.stringify(value)); ok = true; }
    } catch (_) { /* quota/private mode */ }
    try {
      if (localStore) { localStore.setItem(mirrorKey(id), JSON.stringify(value)); ok = true; }
    } catch (_) { /* quota/private mode */ }
    return ok;
  }

  function clearLegacySession(sessionStore, localStore) {
    try {
      if (sessionStore) for (const key of LEGACY_SESSION_KEYS) sessionStore.removeItem(key);
    } catch (_) { /* ignore */ }
    try {
      if (localStore) for (const key of LEGACY_LOCAL_KEYS) localStore.removeItem(key);
    } catch (_) { /* ignore */ }
  }

  function startNew(stores, options) {
    const safe = stores || {};
    const opts = options || {};
    const id = newId(opts.now, opts.random);
    const plan = opts.plan ? adoptPlan(opts.core, opts.plan) : freshPlan(opts.core);
    const value = blankSnapshot(id, plan);
    // Old tab state is cleared before the new session page is opened; the new
    // session itself is written only under its own scoped workspace key.
    clearLegacySession(safe.sessionStorage, safe.localStorage);
    writeWorkspace(safe.sessionStorage, safe.localStorage, id, value);
    try { if (safe.localStorage) safe.localStorage.setItem(LAST_KEY, id); } catch (_) { /* quota/private mode */ }
    const params = {session: id, new: '1'};
    // Loopback hosts run the console and its screen in one browser; remote
    // consoles still use a separate audience/stage window.
    if (opts.localOutput) params.output = 'local';
    const query = new URLSearchParams(params).toString();
    return {id, snapshot: value, url: './console.html?' + query};
  }

  return Object.freeze({
    WORKSPACE_PREFIX, MIRROR_PREFIX, LAST_KEY, STARTED_KEY, REHEARSAL_LAST_KEY,
    LEGACY_SESSION_KEYS, LEGACY_LOCAL_KEYS, PHASE_RETIRED_KEY,
    validId, validMeetingKey, newId, freshPlan, adoptPlan, workspaceKey, mirrorKey, blankSnapshot,
    readWorkspace, writeWorkspace, clearLegacySession, startNew,
    sessionCreatedAt, phaseKey, retireClosedPhase,
    meetingEndedAt, archiveEndsSession, sessionEndedBy, startedIds, markStarted, wasStarted, clearSession,
  });
}));
