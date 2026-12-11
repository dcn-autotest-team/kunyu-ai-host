/* 编导台「会议议程」运行单：与 meeting-agenda.html 同一套 .meeting-agenda 视觉。
 * 只读：运行单在彩排交接时已锁定，这里只显示当前环节、串词与下一项；
 * 唯一写操作是「本环节结束，继续」→ /api/host/advance（需已接管播控，且会议进行中）。
 */
(function (root) {
  'use strict';
  const KINDS = {fixed: '数字人主持', human: '嘉宾发言', break: '茶歇', qa: '受控问答', buffer: '机动'};
  const POLL_MS = 4000;
  const LIVE = ['discussing', 'closing'];

  function mount(host, options) {
    if (!host) throw new Error('议程运行单缺少容器。');
    const opts = options || {};
    const cues = () => (typeof opts.getCues === 'function' ? (opts.getCues() || []) : []);
    const selectedId = () => (typeof opts.getSelected === 'function' ? (opts.getSelected() || '') : '');
    const canWrite = () => { try { return opts.canWrite?.() === true; } catch (_) { return false; } };
    const asideCollapsed = () => { try { return opts.asideCollapsed?.() === true; } catch (_) { return false; } };

    let snap = {ok: false, live: false, state: '', current: 0};
    let timer = 0, destroyed = false, advancing = false, problem = '';
    const nodes = new Map();

    host.classList.add('meeting-agenda', 'director-agenda');
    // 只有固定骨架是 HTML；所有环节文字一律走 textContent。
    host.innerHTML = `<div class="ma-top"><div><span class="da-summary" data-v="summary"></span></div>
      <div class="ma-actions"><span class="ma-badge" data-v="mode"></span>
      <button type="button" data-a="aside" aria-pressed="false"></button></div></div>
      <div class="ma-grid"><div class="ma-listbox"><h3>环节</h3><ol data-v="list"></ol></div>
      <div class="ma-main"><div class="ma-kicker" data-v="position"></div><h3 class="ma-title" id="agendaCueTitle" data-v="title"></h3>
      <p class="ma-line" data-v="script"></p><div class="da-editor" data-v="editor"></div><div class="ma-next" data-v="next"></div>
      <div class="ma-actions da-run"><button type="button" class="ma-primary" data-a="advance">本环节结束，继续</button>
      <a class="ma-link" data-v="hostlink" href="/host.html" target="_blank" rel="noopener">打开会议主持 ↗</a></div>
      <p class="ma-note" data-v="notice" role="status" aria-live="polite"></p></div></div>`;
    const el = (name) => host.querySelector('[data-v="' + name + '"]');
    const bt = (name) => host.querySelector('[data-a="' + name + '"]');

    const text = (name, value) => { const node = el(name); if (node && node.textContent !== value) node.textContent = value; };
    const pad = (n) => String(n).padStart(2, '0');
    const kindText = (cue) => {
      const kind = cue && cue.deck ? 'deck' : cue ? cue.kind : '';
      if (kind === 'deck') return '演示文稿';
      return KINDS[kind] || '环节';
    };
    const index = () => {
      const list = cues();
      if (!list.length) return 0;
      if (snap.live) return Math.max(0, Math.min(list.length - 1, Number(snap.current) || 0));
      const picked = list.findIndex((c) => c && c.id === selectedId());
      return picked >= 0 ? picked : 0;
    };

    function rowState(cue, j, current) {
      if (!cue) return '';
      if (!Number(cue.minutes)) return '跳过';
      if (!snap.live) return j === current ? '预览' : cue.minutes + ' 分';
      if (j < current) return '已播';
      if (j === current) return '当前';
      if (j === current + 1) return '下一项';
      return '待播';
    }

    function render() {
      if (destroyed) return;
      const list = cues(), current = index();
      // 主持进度与编导正在预览的环节是两件事；轮询不得改写正在输入的稿件。
      const picked = opts.inlineEditor ? list.findIndex(c => c.id === selectedId()) : -1;
      const shown = picked < 0 ? current : picked, cue = list[shown] || null;
      const lookingAhead = snap.live && shown !== current;
      const total = list.reduce((sum, c) => sum + (Number(c && c.minutes) || 0), 0);
      const label = typeof opts.planLabel === 'function' ? String(opts.planLabel() || '') : '运行单已锁定';
      text('summary', list.length + ' 个环节 · ' + total + ' 分钟 · ' + label);

      const write = canWrite();
      let mode = !snap.ok ? '会议状态不可用' : snap.live ? (snap.state === 'closing' ? '正式会议 · 收尾中' : '正式会议 · 进行中') : '会议未开始';
      text('mode', mode + ' · ' + (write ? '已接管' : '未接管'));
      host.dataset.tone = !snap.ok ? 'off' : snap.live ? 'live' : 'idle';

      const box = el('list'), ids = new Set(list.map((c) => c.id));
      for (const [id, node] of nodes) {
        if (!ids.has(id)) { node.remove(); nodes.delete(id); }
      }
      list.forEach((c, j) => {
        let li = nodes.get(c.id);
        if (!li) {
          li = document.createElement('li');
          li.dataset.rundownCue = c.id;
          const b = document.createElement('button');
          b.type = 'button';
          b.dataset.cue = c.id;
          const idx = document.createElement('span'); idx.className = 'da-idx';
          const name = document.createElement('span'); name.className = 'da-name';
          const mark = document.createElement('small'); mark.className = 'rundown-cue-mark'; mark.hidden = true;
          const state = document.createElement('em'); state.className = 'da-state';
          b.append(idx, name, mark, state);
          li.append(b);
          nodes.set(c.id, li);
        }
        const b = li.firstElementChild;
        b.firstElementChild.textContent = pad(j + 1);
        b.children[1].textContent = c.title || '未命名环节';
        const state = b.lastElementChild;
        const tone = !snap.live ? 'preview' : j < current ? 'done' : j === current ? 'current' : j === current + 1 ? 'next' : 'pending';
        state.textContent = rowState(c, j, current);
        state.dataset.tone = tone;
        b.setAttribute('aria-pressed', String(j === shown));
        if(snap.live && j===current)b.setAttribute('aria-current','step');else b.removeAttribute('aria-current');
        if (box.children[j] !== li) box.insertBefore(li, box.children[j] || null);
      });

      text('position', cue ? (snap.live && !lookingAhead ? '当前 ' : '预览 ') + pad(shown + 1) + ' / ' + pad(list.length) + ' · ' + kindText(cue) : '暂无环节');
      text('title', cue ? (cue.title || '未命名环节') : '还没有运行单');
      text('script', cue ? (String(cue.content || '').trim() || '本环节未填写串词，等待人工推进。') : '先从议程彩排交接运行单。');
      const next = list[current + 1] || null;
      text('next', cue ? (lookingAhead?'当前：'+(list[current]?.title||'未命名环节')+' · ':'')+(next ? '下一项：' + (next.title || '未命名环节') : '已到最后一项') : '');

      const advance = bt('advance');
      advance.disabled = advancing || !snap.live || !write;
      if (!snap.ok || lookingAhead) advance.disabled = true;
      advance.textContent = advancing ? '正在推进…' : '本环节结束，继续';
      let notice = '';
      if (problem) notice = problem;
      else if (!write) notice = '先接管播控，才能推进正式会议。';
      else if (!snap.live) notice = '会议未开始：到会议主持页开始听会后再推进。';
      else if(lookingAhead) notice = '正在预览其他环节，播出未变。';
      else notice = '';
      text('notice', notice);

      const asideBtn = bt('aside');
      if(opts.inlineEditor){
        asideBtn.hidden=!lookingAhead;
        asideBtn.textContent='回到当前环节';
        asideBtn.removeAttribute('aria-pressed');
        return;
      }
      const collapsed = asideCollapsed();
      asideBtn.textContent = collapsed ? '展开文案编辑' : '收起文案编辑';
      asideBtn.setAttribute('aria-pressed', String(collapsed));
    }

    async function poll(followFrom) {
      if (destroyed) return;
      try {
        const res = await fetch('/api/host/status', {cache: 'no-store', signal: AbortSignal.timeout(4000)});
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const json = await res.json();
        const data = (json && json.data) || {};
        const brain = data.brain || null;
        snap = {
          ok: true,
          live: !!(brain && LIVE.includes(brain.state)),
          state: (brain && brain.state) || '',
          current: brain ? (Number(brain.current) || 0) : 0
        };
        problem = '';
        if (!destroyed && opts.inlineEditor && typeof followFrom==='string' && followFrom === selectedId() && snap.live) {
          const now=cues()[index()];
          if(now && now.id!==followFrom)opts.onSelect?.(now);
        }
      } catch (_) {
        snap.ok = false;
        problem = '会议状态读取失败，稍后自动重试。';
      }
      render();
    }

    function onClick(event) {
      const target = event.target.closest('button');
      if (!target || target.disabled || !host.contains(target)) return;
      if (target.dataset.cue) {
        const cue = cues().find((c) => c && c.id === target.dataset.cue);
        if (!cue) return;
        try { opts.onSelect?.(cue); } catch (_) { /* 选中不影响运行单 */ }
        render();
        return;
      }
      const action = target.dataset.a;
      if (action === 'aside') {
        if(opts.inlineEditor){const current=cues()[index()];if(current)opts.onSelect?.(current);render();return}
        try { opts.toggleAside?.(); } catch (_) { /* 布局开关失败不阻断运行 */ }
        render();
        return;
      }
      if (action !== 'advance' || advancing) return;
      if (!snap.ok || !snap.live || !canWrite() || (opts.inlineEditor && cues()[index()]?.id !== selectedId())) return;
      const followFrom=selectedId();
      advancing = true;
      problem = '';
      render();
      Promise.resolve()
        .then(() => opts.advance?.())
        .then(() => { problem = ''; })
        .catch((err) => { problem = '推进未生效：' + (err && err.message ? err.message : '请稍后重试'); })
        .finally(() => { advancing = false; poll(followFrom); });
    }

    const onVisibility = () => { if (!document.hidden) poll(); };
    host.addEventListener('click', onClick);
    document.addEventListener('visibilitychange', onVisibility);
    timer = setInterval(() => { if (!document.hidden) poll(); }, POLL_MS);
    render();
    poll();

    return {
      refresh: poll,
      render,
      destroy() {
        if (destroyed) return;
        destroyed = true;
        clearInterval(timer);
        timer = 0;
        host.removeEventListener('click', onClick);
        document.removeEventListener('visibilitychange', onVisibility);
        host.replaceChildren();
        host.classList.remove('meeting-agenda', 'director-agenda');
      }
    };
  }

  root.KunyuDirectorAgendaBoard = Object.freeze({mount});
})(globalThis);
