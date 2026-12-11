/* 彩排节目单的本地续存客户端：页面只在这里访问 /api/show/rehearsal-plan。
 * 服务端只保存当前一份节目单（没有版本历史）；version 仅用于乐观并发 CAS。
 * 版本镜像放 sessionStorage（每个标签页各自一份，双窗口编辑才能发现 409）；
 * localStorage 只记「本机最后一个 rundown」，供浏览器重启后找回本场。
 * 失败静默、不阻塞排练；409 只广播事件并挂起队列，绝不自动覆盖其他窗口的修改。 */
(() => {
  'use strict';
  const BASE = './api/show/rehearsal-plan';
  const MIRROR = 'kunyu.control.rehearsal-plan.';
  const LAST = 'kunyu.last-rundown.v1';
  const DEBOUNCE_MS = 300;
  const queues = new Map();
  let lastConflict = null;

  const validId = value => {
    const id = String(value || '');
    return /^[A-Za-z0-9._:-]{1,64}$/.test(id) && id.replace(/\./g, '') !== '';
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
  const dropMirror = id => { try { sessionStorage.removeItem(MIRROR + String(id || '')); } catch { /* ignore */ } };
  const remember = id => {
    if (!validId(id)) return;
    try { localStorage.setItem(LAST, String(id)); } catch { /* ignore */ }
  };
  const lastRundown = () => {
    try { const id = localStorage.getItem(LAST) || ''; return validId(id) ? id : ''; } catch { return ''; }
  };

  async function call(method, body, query = '', keepalive = false) {
    const headers = { 'Content-Type': 'application/json' };
    if (token()) headers['X-Control-Token'] = token();
    const res = await fetch(BASE + query, {
      method, cache: 'no-store', keepalive,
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
  async function load(rundownId, meetingKey = '') {
    if (!validId(rundownId)) throw new Error('节目单编号不合法');
    const params = new URLSearchParams({ rundown_id: String(rundownId) });
    if (meetingKey) params.set('meeting_key', String(meetingKey));
    const data = await call('GET', undefined, '?' + params.toString());
    if (!data || typeof data !== 'object' || (!('plan' in data) && !('version' in data))) {
      // 网关/旧安装可能对任意路径回 200 但不认识本接口；不发 PUT，退回本地行为。
      const error = new Error('节目单接口不可用');
      error.status = 404;
      throw error;
    }
    const record = data.plan || null;
    if (record && typeof record === 'object') {
      setMirror(rundownId, {
        version: Number.isSafeInteger(record.version) ? record.version : 0,
        meeting_key: String(record.meeting_key || ''),
        updated_at: String(record.updated_at || ''),
      });
      remember(rundownId);
    } else {
      setMirror(rundownId, { version: 0, meeting_key: String(meetingKey || ''), updated_at: '' });
      remember(rundownId);
    }
    return record;
  }

  function stateFor(id) {
    let state = queues.get(id);
    if (!state) { state = { timer: 0, pending: null, running: null, blocked: false }; queues.set(id, state); }
    return state;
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
    clearTimeout(state.timer); state.timer = 0;
    if (state.blocked) return; // 等页面按钮；pending 保留最新一次修改
    state.timer = setTimeout(() => { state.timer = 0; void flushOne(id); }, DEBOUNCE_MS);
  }

  async function putOnce(id, meetingKey, plan, state) {
    // 记下这次要写的内容：409 后横幅要拿它和服务端当前版做差异说明。
    state.lastAttempt = { meetingKey: String(meetingKey || ''), plan };
    const known = mirror(id) || {};
    const sameMeeting = String(known.meeting_key || '') === String(meetingKey || '');
    let version = sameMeeting && Number.isSafeInteger(known.version) ? known.version : null;
    if (version === null) {
      // 镜像缺失/会议变了：GET 一次取到服务端当前版本，避免拿旧计数硬写。
      await load(id, meetingKey);
      const fresh = mirror(id) || {};
      version = String(fresh.meeting_key || '') === String(meetingKey || '') && Number.isSafeInteger(fresh.version)
        ? fresh.version : 0;
    }
    try {
      const result = await call('PUT', {
        rundown_id: id, meeting_key: String(meetingKey || ''), actor: actor(), version, plan,
      }, '', true);
      setMirror(id, {
        version: Number.isSafeInteger(result.version) ? result.version : version + 1,
        meeting_key: String(meetingKey || ''),
        updated_at: String(result.updated_at || ''),
      });
      state.blocked = false; lastConflict = null;
      try {
        window.dispatchEvent(new CustomEvent('kunyu:rehearsal-plan-saved', {
          detail: { rundownId: id, version: Number(result.version) || version + 1 },
        }));
      } catch { /* ignore */ }
      return result;
    } catch (error) {
      if (error.status === 409) {
        state.blocked = true;
        const cur = error.data || {};
        lastConflict = {
          rundownId: id, message: error.message,
          currentVersion: Number(cur.current_version) || 0,
          updatedAt: String(cur.updated_at || ''),
          updatedBy: String(cur.updated_by || ''),
          meetingKey: String(cur.meeting_key || ''),
        };
        try { window.dispatchEvent(new CustomEvent('kunyu:rehearsal-plan-conflict', { detail: lastConflict })); }
        catch { /* ignore */ }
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
    state.running = (async () => {
      try { return await putOnce(id, item.meetingKey, item.plan, state); }
      finally {
        state.running = null;
        if (state.pending && !state.blocked) void flushOne(id);
      }
    })();
    return state.running;
  }

  /* 「保留本地」的显式动作：先 GET 服务端最新 version（同一会议记录），
   * 再 PUT 一次（CAS N→N+1）。只允许在用户点击后调用。 */
  async function overwrite(rundownId, meetingKey, plan) {
    const id = String(rundownId || '');
    if (!validId(id) || !plan || typeof plan !== 'object') throw new Error('节目单编号或内容不合法');
    const state = stateFor(id);
    state.blocked = false; state.pending = null;
    clearTimeout(state.timer); state.timer = 0;
    remember(id);
    if (state.running) await state.running;
    await load(id, meetingKey);
    const fresh = mirror(id) || {};
    if (String(fresh.meeting_key || '') !== String(meetingKey || '')) {
      // 服务端当前记录属于别的会议：仍按服务端 0 版本尝试，失败会再次 409。
    }
    return putOnce(id, meetingKey, plan, state);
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
    const useServer = make('用服务端', true);
    const keepLocal = make('保留本地');
    const note = document.createElement('span');
    note.style.cssText = 'flex-basis:100%;color:#f2b8b5;font-size:13px;min-height:0';
    const run = async (fn, button) => {
      if (typeof fn !== 'function') return;
      useServer.disabled = true; keepLocal.disabled = true;
      note.textContent = '';
      try { await fn(); try { box.close?.(); } catch { /* ignore */ } box.remove(); }
      catch (error) {
        note.textContent = '未完成：' + (error && error.message ? error.message : '稍后再试');
        useServer.disabled = false; keepLocal.disabled = false;
        if (typeof button.focus === 'function') button.focus();
      }
    };
    useServer.addEventListener('click', () => run(handlers.useServer, useServer));
    keepLocal.addEventListener('click', () => run(handlers.keepLocal, keepLocal));
    box.append(dot, text, useServer, keepLocal, meta, diffLine, note);
    document.body.appendChild(box);
    if (overDialog) { try { box.showModal(); } catch { /* ignore */ } }
    /* 本页待写/刚失败的那份内容（用户在 409 后又改过就用最新的 pending）。 */
    if (validId(detail && detail.rundownId)) {
      const id = String(detail.rundownId);
      const state = queues.get(id);
      const local = state ? (state.pending || state.lastAttempt || {}) : {};
      const localPlan = local && local.plan;
      if (localPlan) {
        load(id, String((detail && detail.meetingKey) || '')).then(record => {
          if (!record || !record.plan || !box.isConnected) return;
          if (Number(record.version) > v) {
            meta.textContent = (by ? 'v' + v + ' 由「' + by + '」保存' : 'v' + v + ' 已保存') + (at ? '于 ' + at : '')
              + '；服务端已前进到 v' + Number(record.version);
          }
          diffLine.textContent = describePlan(localPlan, record.plan);
        }).catch(() => { /* 读不到就只报版本，不阻塞裁决 */ });
      }
    }
    return box;
  }

  window.addEventListener('pagehide', () => { void flushAll(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden) void flushAll(); });

  function observe(rundownId, meetingKey = '') {
    if (validId(rundownId)) setMirror(rundownId, { version: 0, meeting_key: String(meetingKey || ''), updated_at: '' });
  }

  window.KunyuRehearsalPlan = {
    load, save, flush: flushAll, flushOne, overwrite, reset, observe, remember, lastRundown, showConflict,
    versionOf: id => Number((mirror(String(id || '')) || {}).version) || 0,
    conflict: () => lastConflict,
  };
})();
