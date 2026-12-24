/* 彩排节目单的本地续存客户端：页面只在这里访问 /api/show/rehearsal-plan。
 * 服务端只保存当前一份节目单（没有版本历史）；version 仅用于乐观并发 CAS。
 * 版本镜像放 sessionStorage（每个标签页各自一份，双窗口编辑才能发现 409）；
 * localStorage 只记「本机最后一个 rundown」，供浏览器重启后找回本场。
 * 失败静默、不阻塞排练；409 只广播事件并挂起队列，绝不自动覆盖其他窗口的修改。 */
(() => {
  'use strict';
  const BASE = 'api/show/rehearsal-plan';
  const MIRROR = 'kunyu.control.rehearsal-plan.';
  const LAST = 'kunyu.last-rundown.v1';
  const TITLES = 'kunyu.rundown-title.v1.';
  const TITLE_WRITE_FALLBACK = 'kunyu.rundown-title.failed-write.v1.';
  const DEBOUNCE_MS = 300;
  const queues = new Map();
  /* 冲突按 rundownId 索引：多个节目单同时撞 409/收到广播时互不覆盖；
     无参 conflict() 仍返回最近一次，兼容既有调用。 */
  const conflicts = new Map();
  let lastConflictId = '';
  const setConflict = (id, detail) => {
    const key = String(id || '');
    conflicts.set(key, detail);
    lastConflictId = key;
    return detail;
  };
  const clearConflict = id => {
    const key = String(id || '');
    conflicts.delete(key);
    if (lastConflictId === key) {
      const remaining = [...conflicts.keys()];
      lastConflictId = remaining.length ? remaining[remaining.length - 1] : '';
    }
  };
  const conflictFor = id => {
    if (id) return conflicts.get(String(id)) || null;
    return lastConflictId ? (conflicts.get(lastConflictId) || null) : null;
  };

  const validId = value => {
    const id = String(value || '');
    return /^[A-Za-z0-9._:-]{1,64}$/.test(id) && id.replace(/\./g, '') !== '';
  };
  /* 本场会名：本机键保留给同机离线/换 rundown 的隔离显示；同时作为可选的
     record 顶层 title 随 PUT 持久化（不放进 plan，避免改变节目单摘要和 plan_sha256）。
     服务端列表据此显示会议名称；服务端记录仍以最后保存的标题为准。
     只接受可打印文本，最长 48 字，与页面输入框一致。 */
  const cleanTitle = value => String(value == null ? '' : value)
    .replace(/[\u0000-\u001f\u007f]/g, '').trim().slice(0, 48);
  const storedTitle = id => {
    try { return localStorage.getItem(TITLES + id) || ''; } catch { return null; }
  };
  const mirrorTitle = id => {
    try {
      const known = mirror(id);
      return cleanTitle(known && typeof known.title === 'string' ? known.title : '');
    } catch { return ''; }
  };
  const titleFor = id => {
    if (!validId(id)) return '';
    const persistent = storedTitle(id);
    try {
      const fallback = JSON.parse(sessionStorage.getItem(TITLE_WRITE_FALLBACK + id) || 'null');
      // Only a failed write in this tab can outrank the exact previous persisted value.
      // Once another tab saves a different title, use that newer durable value.
      if (typeof fallback?.title === 'string') {
        if (persistent === null || fallback.previous === persistent) return cleanTitle(fallback.title);
        sessionStorage.removeItem(TITLE_WRITE_FALLBACK + id);
      }
    } catch { /* missing or unusable fallback */ }
    // A record restored from the server (fresh browser / another machine) carries its
    // title in this tab's mirror; use it when local storage has no title.
    return cleanTitle(persistent) || mirrorTitle(id);
  };
  const setTitle = (id, value) => {
    if (!validId(id)) return false;
    const title = cleanTitle(value), previous = storedTitle(id);
    const known = mirror(id);
    if (known) setMirror(id, {...known, title});
    try {
      if (title) localStorage.setItem(TITLES + id, title);
      else localStorage.removeItem(TITLES + id);
    } catch {
      try {
        sessionStorage.setItem(TITLE_WRITE_FALLBACK + id, JSON.stringify({title, previous}));
      } catch { /* neither storage can save the new title */ }
      return false;
    }
    try { sessionStorage.removeItem(TITLE_WRITE_FALLBACK + id); } catch { /* persistent save succeeded */ }
    return true;
  };
  /* 服务端时间戳是 UTC（…Z）：横幅里一律换成本机时间显示，避免心算时区。 */
  const localTime = value => {
    const raw = String(value || '').trim();
    if (!raw) return '';
    const at = new Date(raw);
    if (Number.isNaN(at.getTime())) return raw;
    const pad = n => (n < 10 ? '0' + n : String(n));
    return at.getFullYear() + '-' + pad(at.getMonth() + 1) + '-' + pad(at.getDate())
      + ' ' + pad(at.getHours()) + ':' + pad(at.getMinutes()) + ':' + pad(at.getSeconds())
      + '（本机时间）';
  };
  /* 冲突横幅不只报版本号：按环节 id 比出「对方改了什么」，让人看完再选。
     只认 {cues:[{id,…}]} 这一种节目单形状；别的形状退化成一句无差异说明。 */
  const stable = value => {
    if (Array.isArray(value)) return '[' + value.map(stable).join(',') + ']';
    if (value && typeof value === 'object') {
      return '{' + Object.keys(value).sort()
        .map(key => JSON.stringify(key) + ':' + stable(value[key])).join(',') + '}';
    }
    return JSON.stringify(value);
  };
  const describePlan = (local, server) => {
    const cues = plan => {
      const list = plan && typeof plan === 'object' && Array.isArray(plan.cues) ? plan.cues : null;
      if (!list || !list.every(cue => cue && typeof cue === 'object' && typeof cue.id === 'string')) return null;
      return new Map(list.map(cue => [cue.id, stable(cue)]));
    };
    const mine = cues(local), theirs = cues(server);
    if (!mine || !theirs) return '';
    let added = 0, removed = 0, changed = 0;
    theirs.forEach((json, id) => {
      if (!mine.has(id)) added += 1;
      else if (mine.get(id) !== json) changed += 1;
    });
    mine.forEach((json, id) => { if (!theirs.has(id)) removed += 1; });
    const parts = [];
    if (added) parts.push('新增 ' + added + ' 项');
    if (removed) parts.push('删除 ' + removed + ' 项');
    if (changed) parts.push('改动 ' + changed + ' 项');
    if (!parts.length) return '对方版本与本页环节内容一致（只有节目单外层字段不同）。';
    return '对方版本：' + parts.join('、') + '（环节 ' + mine.size + ' → ' + theirs.size + ' 项）';
  };

  /* ---- 跨窗口同步（2026-12-11）----
   * 保存成功→广播；其它窗口：有未写改动就立刻升级成人工裁决横幅（不再等自己下一次写才撞 409），
   * 干净且页面注册了 onRemote 就静默采纳新版，干净但没注册/正在编辑则只提示、不动版本镜像。
   * 广播不可用（老浏览器）时一切照旧退化成 409 兜底。 */
  const CHANNEL = 'kunyu.rehearsal-plan.v1';
  const channel = (() => {
    try { return typeof BroadcastChannel === 'function' ? new BroadcastChannel(CHANNEL) : null; }
    catch (_) { return null; }
  })();
  const remoteHandlers = new Set();
  let noticeTimer = 0;
  /* 页面注册的采纳回调：返回 true 表示真的换了本页节目单（客户端才会更新版本镜像）。
     不同步时返回 false，客户端宁可不刷新也不制造静默覆盖。 */
  const onRemote = handler => {
    if (typeof handler !== 'function') return () => {};
    remoteHandlers.add(handler);
    return () => remoteHandlers.delete(handler);
  };
  /* 正在编辑（弹窗打开或输入框有焦点）时不自动替换本页内容，避免吞掉没提交的输入。 */
  const editingNow = () => {
    try {
      if (document.querySelector('dialog[open]')) return true;
      const focus = document.activeElement;
      return !!focus && /^(INPUT|TEXTAREA|SELECT)$/.test(String(focus.tagName || ''));
    } catch (_) { return false; }
  };
  function showNotice(message) {
    if (typeof document === 'undefined' || !message) return;
    if (document.getElementById('kunyuPlanConflict')) return; // 人工裁决横幅优先
    let node = document.getElementById('kunyuPlanNotice');
    if (!node) {
      node = document.createElement('div');
      node.id = 'kunyuPlanNotice';
      node.style.cssText = 'position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:2147482900;'
        + 'max-width:min(640px,calc(100vw - 32px));padding:10px 16px;border-radius:18px;color:#f4f5f7;'
        + 'background:rgba(20,21,25,.62);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);'
        + 'border:1px solid rgba(255,255,255,.14);box-shadow:0 18px 60px rgba(0,0,0,.4);'
        + 'font:13px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",sans-serif;'
        + 'pointer-events:none;text-align:center';
      document.body.appendChild(node);
    }
    node.textContent = message;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { node.remove(); }, 4200);
  }
  if (channel) channel.onmessage = event => handleRemoteSave(event && event.data);
  const readJSON = (store, key, fallback) => {
    try { const value = JSON.parse(store.getItem(key) || 'null'); return value == null ? fallback : value; }
    catch { return fallback; }
  };
  const token = () => { try { return (localStorage.getItem('kunyu_control_token_v1') || '').trim(); } catch { return ''; } };
  const actor = () => {
    try { return (sessionStorage.getItem('kunyu_show_actor_v1') || '').trim().slice(0, 64) || '彩排操作员'; } catch { return '彩排操作员'; }
  };
  const mirror = id => {
    const entry = readJSON(sessionStorage, MIRROR + String(id || ''), null);
    return entry && typeof entry === 'object' ? entry : null;
  };
  const setMirror = (id, entry) => {
    try { sessionStorage.setItem(MIRROR + String(id || ''), JSON.stringify(entry)); } catch { /* quota/private mode */ }
  };
  // A rehearsal preference is NOT live display state. Only an explicit mint by an
  // editor seeds it. A missing field on an existing plan must keep legacy behaviour.
  const asPresenter = value => value === 'a924-glide-b' || value === 'native' ? value : '';
  const presenterFor = id => {
    if (!validId(id)) return '';
    const known = mirror(id);
    return known?.meeting_key === '' ? asPresenter(known.presenter) : '';
  };
  // A saved pair is a rehearsal preference, never an instruction to the renderer.
  // Only accept an exact pair on a versioned, unbound record for this rundown.
  const presenterOf = host => host.avatar_id === 'a924-glide-b' ? host.avatar_id : 'native';
  function asHost(value, presenter) {
    if (!value || typeof value.avatar_id !== 'string' || !/^(tpl_[A-Za-z0-9_]+|wave_stage_man|a924-glide-b)$/.test(value.avatar_id) ||
        typeof value.voice !== 'string' || !value.voice || value.voice.length > 200 || value.voice !== value.voice.trim() ||
        presenterOf(value) !== presenter) return null;
    return {avatar_id:value.avatar_id, voice:value.voice};
  }
  function hostFor(id) {
    const known = validId(id) && mirror(id);
    return known?.meeting_key === '' && Number.isSafeInteger(known.version) && known.version > 0
      ? asHost(known.host, known.presenter) : null;
  }
  // A local desk can survive a browser restart while its per-tab presenter
  // metadata does not. Never use a save (or advance CAS on stale cues) to read it.
  async function restorePresenter(id, plan, stillCurrent) {
    if (!validId(id) || plan?.schema !== 'kunyu-kickoff-plan/1') return false;
    const state = stateFor(id);
    const allowed = () => !mirror(id) && !state.pending && !state.running && !state.blocked && stillCurrent();
    if (!allowed()) return false;
    const record = await peek(id);
    if (!allowed() || !record?.presenter || record.rundown_id !== id || record.meeting_key !== '' ||
        !Number.isSafeInteger(record.version) || record.version < 1 || stable(record.plan) !== stable(plan)) return false;
    setMirror(id, { version: record.version, meeting_key: '', updated_at: String(record.updated_at || ''),
      title: cleanTitle(record.title || ''), presenter: record.presenter, host: record.host || null });
    return !!presenterFor(id);
  }
  async function verifyHost(id, plan) {
    const state = stateFor(id);
    if (!hostFor(id) || state.blocked) return null;
    await flushOne(id);
    const record = await peek(id);
    if (state.pending || state.running || state.blocked || !record?.host ||
        record.version !== mirror(id)?.version || stable(record.host) !== stable(hostFor(id)) ||
        stable(record.plan) !== stable(plan)) return null;
    return record.host;
  }
  // Only a genuinely new, unbound rundown can acquire the default host pair.
  // Programme settings, imported/old plans and explicit choices remain authoritative.
  // An empty programme voice resolves to the server's effective default
  // (/api/programme.default_voice); never hardcode a different voice that
  // rundown-start would reject as host_changed before the first meeting.
  const freshTai = id => {
    const current=validId(id)&&mirror(id);
    return !!(current?.newTai&&current.version===0&&current.meeting_key===''&&
      current.presenter==='a924-glide-b'&&!current.host);
  };
  let defaultTaiVoiceProbe=null;
  function defaultTaiVoice(){
    if(defaultTaiVoiceProbe)return defaultTaiVoiceProbe;
    if(typeof AbortSignal.timeout!=='function')return Promise.resolve('');
    const signal=AbortSignal.timeout(1250);
    const read=async path=>{
      const resp=await fetch('api/'+path,{cache:'no-store',redirect:'error',signal});
      const json=resp.ok&&await resp.json();
      return json?.code===0?json.data:null;
    };
    defaultTaiVoiceProbe=Promise.all([read('programme'),read('host/voices')]).then(([active,catalogue])=>{
      if(!active||typeof active.voice!=='string'||active.voice.trim())return '';
      const voice=String(active.default_voice||catalogue?.default||'').trim();
      const voices=Array.isArray(catalogue?.voices)?catalogue.voices:[];
      return voice&&voices.includes(voice)?voice:'';
    }).catch(()=>'').finally(()=>{defaultTaiVoiceProbe=null});
    return defaultTaiVoiceProbe;
  }
  function seedPresenter(id) {
    if (validId(id) && !mirror(id)) {
      // A collision must be a v0 conflict, not a GET followed by an overwrite.
      setMirror(id, {version:0, meeting_key:'', updated_at:'', presenter:'a924-glide-b',newTai:true});
    }
  }
  async function completeTaiHandoff(id, plan){
    const state=stateFor(id);
    if(!freshTai(id)||state.running||state.pending||state.blocked||plan?.schema!=='kunyu-kickoff-plan/1')return;
    // The previous page never waits more than 700ms. Re-read once in this
    // same-tab handoff; never overwrite an existing draft or higher revision.
    const stored=await peek(id);
    if(!freshTai(id)||state.running||state.pending||state.blocked)return;
    if(stored){
      if(stored.meeting_key===''&&stored.updated_by===actor()&&stable(stored.plan)===stable(plan))
        setMirror(id,{version:stored.version,meeting_key:'',updated_at:stored.updated_at,
          presenter:stored.presenter,host:stored.host});
      return;
    }
    save(id,'',plan);
    await flushOne(id);
  }
  function choosePresenter(id, value, allowBlocked = false) {
    if (!asPresenter(value) || !presenterFor(id) || (!allowBlocked && stateFor(id).blocked)) return false;
    setMirror(id, {...mirror(id), presenter:value, newTai:value==='a924-glide-b'&&freshTai(id), host:asHost(mirror(id)?.host, value)});
    return presenterFor(id) === value;
  }
  // Store metadata alongside the persisted cues (same PUT and CAS), never in the
  // portable cue JSON or the live host API. Its 64 KiB budget stays unchanged.
  function unpack(record, id) {
    if (!record) return record;
    if (record.rundown_id != null && record.rundown_id !== id) throw new Error('收到的不是本场节目单。');
    if (record.meeting_key || record.plan?.schema !== 'kunyu-kickoff-plan/1') return record;
    const {stage_presenter, stage_host, ...plan} = record.plan;
    const owned = record.rundown_id === id && record.meeting_key === '' &&
      Number.isSafeInteger(record.version) && record.version > 0;
    return {...record, plan, presenter:owned ? asPresenter(stage_presenter) : '',
      host:owned ? asHost(stage_host, stage_presenter) : null};
  }
  const dropMirror = id => { try { sessionStorage.removeItem(MIRROR + String(id || '')); } catch { /* ignore */ } };
  const remember = id => {
    if (!validId(id)) return;
    try { localStorage.setItem(LAST, String(id)); } catch { /* ignore */ }
  };
  const lastRundown = () => {
    try { const id = localStorage.getItem(LAST) || ''; return validId(id) ? id : ''; } catch { return ''; }
  };

  async function call(method, body, query = '', keepalive = false, maxWait=0) {
    const signal=maxWait>0&&typeof AbortSignal.timeout==='function'?AbortSignal.timeout(maxWait):undefined;
    const headers = { 'Content-Type': 'application/json' };
    if (token()) headers['X-Control-Token'] = token();
    const res = await fetch(BASE + query, {
      method, cache: 'no-store', keepalive,signal,
      headers, body: body === undefined ? undefined : JSON.stringify(body),
    });
    let data = null;
    try { data = await res.json(); } catch { /* 网关错误页不是 JSON */ }
    if (!res.ok) {
      const error = new Error((data && data.message) || ('节目单同步失败（HTTP ' + res.status + '）'));
      error.status = res.status; error.data = data || {};
      throw error;
    }
    return data || {};
  }

  /* GET 一份记录；返回服务端 record（含 plan/version/rundown_id/meeting_key）或 null。
   * 每次 GET 都刷新本标签页的版本镜像；plan=null 表示服务端还没有本场。 */
  async function load(rundownId, meetingKey = '',maxWait=0) {
    if (!validId(rundownId)) throw new Error('节目单编号不合法');
    const params = new URLSearchParams({ rundown_id: String(rundownId) });
    if (meetingKey) params.set('meeting_key', String(meetingKey));
    const data = await call('GET', undefined, '?' + params.toString(),false,maxWait);
    if (!data || typeof data !== 'object' || (!('plan' in data) && !('version' in data))) {
      // 网关/旧安装可能对任意路径回 200 但不认识本接口；不发 PUT，退回本地行为。
      const error = new Error('节目单接口不可用');
      error.status = 404;
      throw error;
    }
    const record = unpack(data.plan || null, String(rundownId));
    if (record && typeof record === 'object') {
      setMirror(rundownId, {
        version: Number.isSafeInteger(record.version) ? record.version : 0,
        meeting_key: String(record.meeting_key || ''),
        updated_at: String(record.updated_at || ''),
        title: cleanTitle(record.title || ''),
        presenter: asPresenter(record.presenter), host:record.host || null,
      });
      remember(rundownId);
    } else {
      setMirror(rundownId, { version: 0, meeting_key: String(meetingKey || ''), updated_at: '' });
      remember(rundownId);
    }
    return record;
  }

  /* 只读 GET：不更新版本镜像。跨窗口同步用它判断「对方那版是什么」，
     本页不采纳时不至于把自己「假装」成最新版而静默覆盖别人。 */
  async function peek(rundownId, meetingKey = '',maxWait=0) {
    if (!validId(rundownId)) throw new Error('节目单编号不合法');
    const params = new URLSearchParams({ rundown_id: String(rundownId) });
    if (meetingKey) params.set('meeting_key', String(meetingKey));
    const data = await call('GET', undefined, '?' + params.toString(),false,maxWait);
    if (!data || typeof data !== 'object' || (!('plan' in data) && !('version' in data))) {
      const error = new Error('节目单接口不可用');
      error.status = 404;
      throw error;
    }
    return unpack(data.plan || null, String(rundownId));
  }

  /* 取服务端最近保存的一份节目单（默认入口没有本地 rundown 时用）。 */
  async function latest(maxWait=0) {
    const data = await call('GET', undefined, '?latest=1', false, maxWait);
    if (!data || typeof data !== 'object' || (!('plan' in data) && !('version' in data))) {
      const error = new Error('节目单接口不可用');
      error.status = 404;
      throw error;
    }
    const raw = data.plan || null;
    if (!raw || typeof raw !== 'object' || !validId(raw.rundown_id)) return null;
    const id = String(raw.rundown_id);
    const record = unpack(raw, id);
    if (record && typeof record === 'object') {
      setMirror(id, {
        version: Number.isSafeInteger(record.version) ? record.version : 0,
        meeting_key: String(record.meeting_key || ''),
        updated_at: String(record.updated_at || ''),
        title: cleanTitle(record.title || ''),
        presenter: asPresenter(record.presenter), host: record.host || null,
      });
      remember(id);
    }
    return record;
  }

  /* 采纳一份已经核对过的精确记录：更新本标签页版本镜像；显式深链读取
     默认不改 LAST 指针，除非页面明确要求（正常 session 新建/编辑）。 */
  function adopt(rundownId, record, rememberLast = false) {
    const id = String(rundownId || '');
    if (!validId(id)) throw new Error('节目单编号不合法');
    if (record && record.rundown_id != null && String(record.rundown_id) !== id)
      throw new Error('收到的不是本场节目单。');
    if (record && typeof record === 'object') {
      setMirror(id, {
        version: Number.isSafeInteger(record.version) ? record.version : 0,
        meeting_key: String(record.meeting_key || ''),
        updated_at: String(record.updated_at || ''),
        title: cleanTitle(record.title || ''),
        presenter: asPresenter(record.presenter), host: record.host || null,
      });
    } else {
      setMirror(id, { version: 0, meeting_key: '', updated_at: '' });
    }
    if (rememberLast) remember(id);
    return record;
  }

  function stateFor(id) {
    let state = queues.get(id);
    if (!state) { state = { timer: 0, pending: null, running: null, blocked: false, failedPending: null }; queues.set(id, state); }
    return state;
  }

  /* 409 与跨窗口广播共用同一条人工裁决路径（页面监听同一个事件）。 */
  const announceConflict = detail => {
    try { window.dispatchEvent(new CustomEvent('kunyu:rehearsal-plan-conflict', { detail })); }
    catch { /* ignore */ }
  };

  /* 另一窗口保存成功的广播：dirty 立即转人工裁决；干净则交给页面 onRemote（拿不到就不刷新）。 */
  function handleRemoteSave(msg) {
    if (!msg || msg.type !== 'saved' || !validId(msg.rundownId)) return;
    const id = String(msg.rundownId);
    const key = String(msg.meetingKey || '');
    const version = Number(msg.version) || 0;
    const local = mirror(id);
    if (local && String(local.meeting_key || '') !== key) return; // 别的会议记录不串台
    const state = stateFor(id);
    if (state.blocked) return; // 已经有横幅，不叠加
    if (state.pending || state.running) {
      state.blocked = true;
      const detail = setConflict(id, {
        rundownId: id, message: '节目单已被更新',
        currentVersion: version,
        updatedAt: String(msg.updatedAt || ''),
        updatedBy: String(msg.updatedBy || ''),
        meetingKey: key,
      });
      announceConflict(detail);
      return;
    }
    if (editingNow()) {
      showNotice('其他窗口已保存节目单（v' + version + '），本页有正在编辑的内容，未自动刷新。');
      return;
    }
    if (!remoteHandlers.size) {
      showNotice('其他窗口已保存节目单（v' + version + '），本页未自动刷新，保存前请核对。');
      return;
    }
    peek(id, key).then(record => {
      if (!record || !record.plan || state.blocked || state.pending || state.running || editingNow()) return;
      const localMirror = mirror(id);
      if (localMirror && String(localMirror.meeting_key || '') !== key) return;
      if ((record.rundown_id && record.rundown_id !== id) ||
          String(record.meeting_key || '') !== key || Number(record.version) <= Number(localMirror?.version || 0)) return;
      let adopted = false;
      remoteHandlers.forEach(handler => {
        try {
          if (handler({
            rundownId: id,
            version: Number(record.version) || version,
            plan: record.plan,
            updatedBy: String(msg.updatedBy || ''),
            updatedAt: String(record.updated_at || ''),
          })) adopted = true;
        } catch { /* 单个页面失败不影响其它订阅者 */ }
      });
      if (!adopted) {
        showNotice('其他窗口已保存节目单（v' + version + '），本页未自动刷新，保存前请核对。');
        return;
      }
      // 真采纳了才对齐镜像；版本号以服务端为准。
      const localTitle = titleFor(id);
      setMirror(id, {
        version: Number.isSafeInteger(record.version) ? record.version : version,
        meeting_key: String(record.meeting_key || key),
        updated_at: String(record.updated_at || ''),
        title: cleanTitle(record.title || localTitle),
        presenter: asPresenter(record.presenter), host:record.host || null,
      });
    }).catch(() => {
      // 读不到服务端也至少让人知道「另一边存了」，别以为本页是最新的。
      showNotice('其他窗口已保存节目单（v' + version + '），本页未自动刷新，保存前请核对。');
    });
  }

  /* 保存：300ms 合并同一次输入风暴；单飞，不并发两个 PUT。
   * 409 后 blocked 挂起队列：用户必须在页面上显式选择「用服务端/保留本地」，
   * 这里绝不自动重试、也不覆盖。 */
  function save(rundownId, meetingKey, plan) {
    const id = String(rundownId || '');
    if (!validId(id) || !plan || typeof plan !== 'object') return;
    remember(id);
    const state = stateFor(id);
    state.pending = { meetingKey: String(meetingKey || ''), plan };
    state.failedPending = null;
    clearTimeout(state.timer); state.timer = 0;
    if (state.blocked) return; // 等页面按钮；pending 保留最新一次修改
    state.timer = setTimeout(() => { state.timer = 0; void flushOne(id).catch(() => {}); }, DEBOUNCE_MS);
  }

  // Only an explicit confirmation may introduce a pair. Never change the
  // mirror (or what the next desk will see) before this CAS succeeds.
  async function confirmHost(id, plan, value) {
    const host = value && asHost(value, presenterOf(value));
    if (!host || !validId(id) || plan?.schema !== 'kunyu-kickoff-plan/1') throw Error('请重新选择本场主持人。');
    const state = stateFor(id);
    await flushOne(id);
    if (state.pending || state.running || state.blocked) throw Error('节目单有更新，请核对后重试。');
    if (!mirror(id)) {
      // A saved ID from another tab may already belong to a different plan.
      const rec = await peek(id);
      if (rec && (rec.meeting_key !== '' || stable(rec.plan) !== stable(plan))) throw Error('请先载入本场最新节目单。');
      if (state.pending || state.running || state.blocked || mirror(id)) throw Error('节目单有更新，请重试。');
      setMirror(id, {version:rec?.version || 0, meeting_key:'', title:cleanTitle(rec?.title || titleFor(id)), presenter:rec?.presenter || '', host:rec?.host || null});
    }
    if (mirror(id)?.meeting_key !== '') throw Error('已进入正式会议，不能修改彩排主持人。');
    state.pending = {meetingKey:'', plan, host};
    const result = await flushOne(id);
    if (!Number.isSafeInteger(result?.version) || result.version < 1 || stable(hostFor(id)) !== stable(host))
      throw Error('主持人尚未保存，请重试。');
    remember(id);
    return result;
  }

  async function putOnce(id, meetingKey, plan, state, selectedHost, retryVersion, observed) {
    // 记下这次要写的内容：409 后横幅要拿它和服务端当前版做差异说明。
    state.lastAttempt = { meetingKey: String(meetingKey || ''), plan, host:selectedHost };
    const known = mirror(id) || {};
    const sameMeeting = String(known.meeting_key || '') === String(meetingKey || '');
    let version = sameMeeting && Number.isSafeInteger(known.version) ? known.version : null;
    if(observed) version=observed.version;
    else if (Number.isSafeInteger(retryVersion)) version = retryVersion;
    else if (version === 0 && !meetingKey && asPresenter(known.presenter)) {
      // The local seed is not proof that the deployment supports persistence.
      // Keep the normal GET probe (including its 404 guard), never adopt a
      // colliding server version before this draft's first CAS.
      await peek(id, meetingKey);
    } else if (version === null) {
      // 镜像缺失/会议变了：GET 一次取到服务端当前版本，避免拿旧计数硬写。
      await load(id, meetingKey);
      const fresh = mirror(id) || {};
      version = String(fresh.meeting_key || '') === String(meetingKey || '') && Number.isSafeInteger(fresh.version)
        ? fresh.version : 0;
    }
    const draft = !meetingKey && plan.schema === 'kunyu-kickoff-plan/1';
    let host = draft && (selectedHost || (observed?.version>0?observed.host:hostFor(id)));
    if (draft && !host && version===0 && !Number.isSafeInteger(retryVersion) && freshTai(id) &&
        !window.KunyuRehearsal?.state?.meeting?.running) {
      const voice=await defaultTaiVoice();
      // A slow result cannot override a concurrent selection, handoff or restore.
      if(voice&&freshTai(id)&&!state.pending?.host&&!state.pending?.meetingKey&&
          !state.blocked&&!window.KunyuRehearsal?.state?.meeting?.running)
        host={avatar_id:'a924-glide-b',voice};
    }
    const choice = draft && (host ? presenterOf(host) :
      observed?.version>0?observed.presenter:presenterFor(id));
    if (choice) plan = {...plan, stage_presenter:choice};
    if (host) plan = {...plan, stage_host:host};
    const titleForSend = titleFor(id);
    try {
      const result = await call('PUT', {
        rundown_id: id, meeting_key: String(meetingKey || ''), actor: actor(), version, plan,
        title: titleForSend,
      }, '', true, observed?6250:0);
      if (host && (!Number.isSafeInteger(result.version) || result.version < 1))
        throw Error('未收到本场主持人的保存确认。');
      setMirror(id, {
        version: Number.isSafeInteger(result.version) ? result.version : version + 1,
        meeting_key: String(meetingKey || ''),
        updated_at: String(result.updated_at || ''),
        title: titleForSend,
        // An older response must not reset a newer local choice queued during PUT.
        presenter: observed ? choice||'' : host ? choice : !meetingKey ? presenterFor(id) : '',
        host: host || null,
      });
      state.blocked = false; clearConflict(id);
      try {
        window.dispatchEvent(new CustomEvent('kunyu:rehearsal-plan-saved', {
          detail: { rundownId: id, version: Number(result.version) || version + 1 },
        }));
      } catch { /* ignore */ }
      /* 广播给其它窗口：干净窗口会自动同步，脏窗口立刻转成人工裁决。
         幂等 200 说明服务端没变，不用广播。 */
      if (channel && !result.idempotent) {
        try {
          channel.postMessage({
            type: 'saved', rundownId: id, meetingKey: String(meetingKey || ''),
            version: Number(result.version) || version + 1,
            updatedAt: String(result.updated_at || ''), updatedBy: actor(),
          });
        } catch { /* 广播失败不影响保存 */ }
      }
      return result;
    } catch (error) {
      if (error.status === 409) {
        state.blocked = true;
        const cur = error.data || {};
        const detail = setConflict(id, {
          rundownId: id, message: error.message,
          currentVersion: Number(cur.current_version) || 0,
          updatedAt: String(cur.updated_at || ''),
          updatedBy: String(cur.updated_by || ''),
          meetingKey: String(cur.meeting_key || ''),
        });
        announceConflict(detail);
      } else {
        // 网络/5xx/404：页面照常，下一次编辑会再试。
        try { console.warn('[rehearsal-plan] save failed', id, error.status || '', error.message); } catch { /* ignore */ }
      }
      throw error;
    }
  }

  function flushOne(rundownId) {
    const id = String(rundownId || '');
    const state = queues.get(id);
    if (!state) return Promise.resolve();
    clearTimeout(state.timer); state.timer = 0;
    if (state.running) return state.running;
    if (state.blocked) return Promise.resolve();
    const item = state.pending;
    if (!item) return Promise.resolve();
    state.pending = null;
    state.failedPending = null;
    state.running = (async () => {
      let failedItem = null;
      try { return await putOnce(id, item.meetingKey, item.plan, state, item.host,undefined,item.observed); }
      catch (error) {
        if (error?.status !== 409 && !state.blocked && !state.pending) {
          // 网络/5xx/404 不能静默丢掉待写内容：保留 pending 供下一次编辑/显式 flush 重试，
          // 但不在 finally 自动重试，避免故障时形成无限 PUT 循环。
          state.pending = item;
          state.failedPending = item;
          failedItem = item;
        }
        throw error;
      }
      finally {
        state.running = null;
        if (state.pending && !state.blocked && state.pending !== failedItem) {
          void flushOne(id).catch(() => {});
        }
      }
    })();
    return state.running;
  }

  // Same write queue and server CAS. Compact handoff uses the exact read-only
  // revision it compared, never adopting a different concurrent record.
  async function saveChecked(id, plan, observed) {
    if (!validId(id)||!Number.isSafeInteger(observed?.version)||observed.version<0)
      throw Error('本场版本尚未核对。');
    const state=stateFor(id);
    if(state.blocked){const e=Error('节目单版次冲突。');e.status=409;throw e;}
    if(state.running||(state.pending&&state.pending!==state.failedPending))
      throw Error('上次同步尚未完成，请稍后重试。');
    remember(id);
    state.pending={meetingKey:'',plan,observed};
    state.failedPending=null;
    const ack=await flushOne(id);
    if(!Number.isSafeInteger(ack?.version)||ack.version<1)throw Error('未收到节目单保存确认。');
    return ack;
  }

  /* 「保留本地」的显式动作：先 GET 服务端最新 version（同一会议记录），
   * 再 PUT 一次（CAS N→N+1）。只允许在用户点击后调用。 */
  async function overwrite(rundownId, meetingKey, plan) {
    const id = String(rundownId || '');
    if (!validId(id) || !plan || typeof plan !== 'object') throw new Error('节目单编号或内容不合法');
    const state = stateFor(id);
    // 与 flushOne 共用 state.running 单飞队列：已有 PUT 在途时先等它结束，
    // overwrite 自身的 GET+PUT 也占用 running，期间任何 save/flush 不会并发 PUT。
    while (state.running) {
      try { await state.running; } catch { /* 前一次失败不阻塞用户显式裁决 */ }
    }
    // A failed host selection was deliberately never published to the mirror.
    // Only this explicit “keep local” click can retry it against the latest CAS.
    const attempt = state.blocked && !meetingKey && state.lastAttempt?.host;
    const pendingBefore = state.pending;
    clearTimeout(state.timer); state.timer = 0;
    const work = (async () => {
      let succeeded = false;
      try {
        if (attempt) {
          const current = await peek(id);
          if (!current || current.rundown_id !== id || current.meeting_key !== '' ||
              !Number.isSafeInteger(current.version) || current.version < 1)
            throw Error('本场状态已变，请先核对节目单。');
          const result = await putOnce(id, '', plan, state, attempt, current.version);
          succeeded = true;
          return result;
        }
        remember(id);
        const localChoice = !meetingKey && presenterFor(id), localHost = !meetingKey && hostFor(id);
        await load(id, meetingKey);
        if (localChoice) choosePresenter(id, localChoice, true);
        const fresh = mirror(id) || {};
        if (String(fresh.meeting_key || '') !== String(meetingKey || '')) {
          // 服务端当前记录属于别的会议：仍按服务端 0 版本尝试，失败会再次 409。
        }
        const result = await putOnce(id, meetingKey, plan, state, localHost);
        succeeded = true;
        return result;
      } finally {
        state.running = null;
        if (succeeded) {
          // putOnce 成功（_blocked 已清）后才清本次裁决前的 pending/lastAttempt；
          // 期间新到的 pending 保留并由下面的队列继续写。
          if (state.pending === pendingBefore) state.pending = null;
          state.failedPending = null;
          state.lastAttempt = null;
        }
        if (succeeded && state.pending && !state.blocked) void flushOne(id).catch(() => {});
      }
    })();
    state.running = work;
    return work;
  }

  /* 清空某 rundown 的本地版本镜像（新运行单不继承旧版本号）。 */
  function reset(rundownId) { dropMirror(String(rundownId || '')); }

  /* 交接/刷新/关页前尽量把挂起的保存送出去。 */
  function flushAll() {
    const ids = [...queues.entries()].filter(([, state]) => state.pending || state.running).map(([id]) => id);
    return Promise.all(ids.map(id => flushOne(id).catch(() => {})));
  }

  /* 409 的一次性提示条：明确两个选择，不用 confirm 静默决策。
   * handlers.useServer / handlers.keepLocal 由页面提供；抛错时按钮恢复可点。 */
  function showConflict(detail, handlers = {}) {
    if (typeof document === 'undefined') return null;
    const current = document.getElementById('kunyuPlanConflict');
    if (current) current.remove();
    const stale = document.getElementById('kunyuPlanNotice');
    if (stale) stale.remove(); // 提示条和裁决横幅不叠在一起
    /* 编辑弹窗是 <dialog>（top layer），普通 fixed 浮层会被它挡住；
       有弹窗打开时用嵌套 modal dialog，按钮才能在弹窗之上可点。 */
    const overDialog = !!document.querySelector('dialog[open]');
    const box = document.createElement(overDialog ? 'dialog' : 'div');
    box.id = 'kunyuPlanConflict';
    box.setAttribute('role', 'alert');
    box.style.cssText = 'position:fixed;left:50%;bottom:24px;margin:0;transform:translateX(-50%);z-index:2147483000;'
      + 'display:flex;flex-wrap:wrap;align-items:center;gap:10px;max-width:min(760px,calc(100vw - 32px));'
      + 'padding:14px 16px;border-radius:26px;color:#f4f5f7;background:rgba(20,21,25,.68);'
      + 'backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);'
      + 'border:1px solid rgba(255,255,255,.16);box-shadow:0 24px 80px rgba(0,0,0,.45);'
      + 'font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",sans-serif';
    if (overDialog) {
      if (!document.getElementById('kunyuPlanConflictStyle')) {
        const style = document.createElement('style');
        style.id = 'kunyuPlanConflictStyle';
        style.textContent = '#kunyuPlanConflict{max-width:none;max-height:none;border:0;padding:0;background:transparent}'
          + '#kunyuPlanConflict::backdrop{background:transparent}';
        document.head.append(style);
      }
    }
    const dot = document.createElement('span');
    dot.style.cssText = 'flex:none;width:5px;height:5px;border-radius:50%;background:#d92d20';
    const text = document.createElement('span');
    text.style.cssText = 'flex:1;min-width:220px';
    const v = detail && Number(detail.currentVersion) >= 0 ? Number(detail.currentVersion) : '?';
    text.textContent = '节目单已在其他窗口更新（服务端 v' + v + '），本页修改尚未覆盖服务端。';
    /* 第二行：谁、什么时候（本机时间）；第三行等 GET 到服务端当前版再填「改了哪几项」。
       拉不到差异就不显示，横幅照旧可用 — 绝不因为多一次 GET 挡住人工裁决。 */
    const by = String((detail && detail.updatedBy) || '').trim();
    const at = localTime(detail && detail.updatedAt);
    const meta = document.createElement('span');
    meta.style.cssText = 'flex-basis:100%;font-size:13px;line-height:1.5;color:rgba(244,245,247,.66)';
    meta.textContent = (by ? 'v' + v + ' 由「' + by + '」保存' : 'v' + v + ' 已保存') + (at ? '于 ' + at : '');
    const diffLine = document.createElement('span');
    diffLine.style.cssText = 'flex-basis:100%;font-size:13px;line-height:1.5;color:rgba(244,245,247,.86)';
    const make = (label, primary) => {
      const b = document.createElement('button');
      b.type = 'button'; b.textContent = label;
      b.style.cssText = 'flex:none;padding:7px 14px;border-radius:14px;cursor:pointer;font:14px/1.4 inherit;'
        + 'color:#f4f5f7;background:' + (primary ? 'rgba(255,255,255,.12)' : 'transparent') + ';'
        + 'border:1px solid rgba(255,255,255,' + (primary ? '.3' : '.2') + ')';
      return b;
    };
    const useServer = make(handlers.reviewOnly?'载入新版':'用服务端', true);
    const keepLocal = make('保留本地');
    const cancel = make('返回本机稿');
    cancel.addEventListener('click',()=>{try{box.close?.()}catch(_){}box.remove();});
    // 原生 <dialog> 按 Esc 关闭时只触发 close 事件、不移除节点；不清理会让
    // #kunyuPlanConflict 永久占位，后续 showNotice 全部被吞掉。
    box.addEventListener('close', () => box.remove());
    if(handlers.reviewOnly)text.textContent='别人已保存新版（v'+v+'）。当前修改未覆盖新版；载入新版前会保留一份本机备份。';
    const note = document.createElement('span');
    note.style.cssText = 'flex-basis:100%;color:#f2b8b5;font-size:13px;min-height:0';
    const run = async (fn, button) => {
      if (typeof fn !== 'function') return;
      useServer.disabled = true; keepLocal.disabled = true;
      note.textContent = '';
      try {
        await fn();
        const id = String((detail && detail.rundownId) || '');
        if (button === useServer && detail && detail === conflictFor(id)) {
          const state = stateFor(id);
          state.pending = state.lastAttempt = state.failedPending = null;
          state.blocked = false;
          clearConflict(id);
        }
        try { box.close?.(); } catch { /* ignore */ }
        box.remove();
      }
      catch (error) {
        note.textContent = '未完成：' + (error && error.message ? error.message : '稍后再试');
        useServer.disabled = false; keepLocal.disabled = false;
        if (typeof button.focus === 'function') button.focus();
      }
    };
    useServer.addEventListener('click', () => run(handlers.useServer, useServer));
    keepLocal.addEventListener('click', () => run(handlers.keepLocal, keepLocal));
    box.append(dot, text, useServer, handlers.reviewOnly?cancel:keepLocal, meta, diffLine, note);
    if(handlers.reviewOnly&&typeof handlers.backup==='function'){
      const backup=make('下载本机稿');
      backup.addEventListener('click',handlers.backup);
      box.append(backup);
    }
    document.body.appendChild(box);
    if (overDialog) { try { box.showModal(); } catch { /* ignore */ } }
    /* 本页待写/刚失败的那份内容（用户在 409 后又改过就用最新的 pending）。 */
    if (validId(detail && detail.rundownId)) {
      const id = String(detail.rundownId);
      const state = queues.get(id);
      const local = state ? (state.pending || state.lastAttempt || {}) : {};
      const localPlan = handlers.localPlan || (local && local.plan);
      if (localPlan) {
        peek(id, String((detail && detail.meetingKey) || '')).then(record => {
          if (!record || !record.plan || !box.isConnected) return;
          if (Number(record.version) > v) {
            meta.textContent = (by ? 'v' + v + ' 由「' + by + '」保存' : 'v' + v + ' 已保存') + (at ? '于 ' + at : '')
              + '；服务端已前进到 v' + Number(record.version);
          }
          diffLine.textContent = describePlan(localPlan, record.plan);
          const host = state.lastAttempt?.host || hostFor(id);
          if (host && stable(host) !== stable(record.host)) diffLine.textContent += ' 本场主持人或音色也不同。';
        }).catch(() => { /* 读不到就只报版本，不阻塞裁决 */ });
      }
    }
    return box;
  }

  window.addEventListener('pagehide', () => { void flushAll(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden) void flushAll(); });

  /* 挂起在人工裁决上的修改，pagehide 的 flush 是发不出去的：
     关页/刷新前提醒一次，避免「没选就关掉」把本页改动静默丢掉。 */
  const unsyncedOnExit = () => {
    for (const state of queues.values()) {
      if (state.blocked && (state.pending || state.lastAttempt)) return true;
    }
    return false;
  };
  window.addEventListener('beforeunload', event => {
    if (!unsyncedOnExit()) return;
    event.preventDefault();
    event.returnValue = '节目单有未同步的修改：请先选「用服务端」或「保留本地」。';
  });

  function observe(rundownId, meetingKey = '') {
    if (validId(rundownId)) setMirror(rundownId, { version: 0, meeting_key: String(meetingKey || ''), updated_at: '' });
  }

  window.KunyuRehearsalPlan = {
    load, latest, save, saveChecked, peek, adopt, flush: flushAll, flushOne, overwrite, reset, observe, remember, lastRundown, showConflict, onRemote,
    seedPresenter, presenterFor, freshTai, completeTaiHandoff, choosePresenter, hostFor, confirmHost, verifyHost, restorePresenter,
    titleFor, setTitle,
    versionOf: id => Number((mirror(String(id || '')) || {}).version) || 0,
    conflict: id => conflictFor(id),
    unsynced: unsyncedOnExit,
  };
})();
