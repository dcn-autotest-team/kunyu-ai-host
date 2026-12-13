/* 编导台「会议议程」运行单：与 meeting-agenda.html 同一套 .meeting-agenda 视觉。
 * 预览只读；唯一写操作是人工点击「下一环节」。以本场保存的节目单和大屏回执为准。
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

    let snap = {ok: false, live: false, state: '', from: '', to: '', key: '', standby:false};
    let timer = 0, destroyed = false, advancing = false, problem = '', readId = 0, pendingFollow = null;
    const nodes = new Map();
    // A reload may cancel the response after the server has already spoken.
    // Save only a prompt for a read-only check, never a lease or a replayable POST.
    const checkKey = 'kunyu.rundown.check';
    let review = null, rejected = null, checking = false;
    try { review=JSON.parse(sessionStorage.getItem(checkKey)); } catch (_) {}
    function remember(request) {
      review=request && Object.fromEntries(['meeting_key','rundown_id','plan_version','from_cue_id','to_cue_id',
        'expected_revision'].map(k=>[k,request[k]]));
      try {
        if(review)sessionStorage.setItem(checkKey,JSON.stringify(review));
        else sessionStorage.removeItem(checkKey);
      } catch (_) {}
    }
    function needsCheck(){
      const ctx=opts.runContext?.();
      return review && snap.live && snap.key===review.meeting_key && ctx &&
        ['meeting_key','rundown_id','plan_version'].every(k=>ctx[k]===review[k]);
    }
    function takeBadge(id,revision,run){
      const item=review||rejected;
      if(item && item.meeting_key===snap.key && item.rundown_id===run && item.to_cue_id===id && item.expected_revision+1===revision)
        return advancing?'待确认':'大屏未确认';
      return '';
    }

    host.classList.add('meeting-agenda', 'director-agenda');
    // 只有固定骨架是 HTML；所有环节文字一律走 textContent。
    host.innerHTML = `<div class="ma-top"><div><span class="da-summary" data-v="summary"></span></div>
      <div class="ma-actions"><span class="ma-badge" data-v="mode"></span>
      <button type="button" data-a="aside" aria-pressed="false"></button></div></div>
      <div class="ma-grid"><div class="ma-listbox"><h3>环节</h3><ol data-v="list"></ol></div>
      <div class="ma-main"><div class="ma-kicker" data-v="position"></div><h3 class="ma-title" id="agendaCueTitle" data-v="title"></h3>
      <p class="ma-line" data-v="script"></p><div class="da-editor" data-v="editor"></div><div class="ma-next" data-v="next"><strong data-v="nextTitle"></strong><span data-v="nextDeck"></span><span data-v="nextScript"></span></div>
      <div class="ma-actions da-run"><button type="button" class="ma-primary" data-a="advance">下一环节</button>
      <a class="ma-link" data-v="hostlink" target="_blank" rel="noopener">打开会议主持 ↗</a></div>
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
      if (snap.live) return list.findIndex(c => c && c.id === snap.from);
      const picked = list.findIndex((c) => c && c.id === selectedId());
      return picked >= 0 ? picked : 0;
    };

    function intent() {
      const ctx = opts.runContext?.();
      if (pendingFollow || !ctx?.meeting_key || ctx.meeting_key !== snap.key || !ctx.rundown_id || !ctx.lease_id ||
          !Number.isSafeInteger(ctx.plan_version) || ctx.plan_version < 1 ||
          !Number.isSafeInteger(ctx.expected_revision) || ctx.expected_revision < 0 ||
          !snap.ok || !snap.live || snap.state!=='discussing' || snap.standby || !snap.from || !snap.to ||
          snap.from===snap.to || selectedId()!==snap.from ||
          !cues().some(c=>c.id===snap.from) || !cues().some(c=>c.id===snap.to)) return null;
      return {...ctx,from_cue_id:snap.from,to_cue_id:snap.to};
    }
    let linkTarget=null,linkVersion=0;
    function updateHostLink() {
      const link=el('hostlink'), t=opts.hostTarget?.()||{};
      if(linkTarget && ['id','key','plan','blocked','presenter'].every(k=>t[k]===linkTarget[k]))return;
      linkTarget=t;const own=++linkVersion;
      link.removeAttribute('href');link.setAttribute('aria-disabled','true');
      link.title=t.blocked?'请先核对本场节目单':'正在准备主持页';
      const enable=href=>{link.href=href;link.removeAttribute('aria-disabled');link.removeAttribute('title');};
      if(t.blocked)return;
      if(!t.id){enable('./host.html');return;}
      Promise.resolve().then(()=>opts.hostLink(t)).then(href=>{
        if(!destroyed && own===linkVersion && typeof href==='string' && href)enable(href);
      }).catch(()=>{if(!destroyed && own===linkVersion)link.title='未能准备本场节目单，请刷新后重试';});
    }
    function rowState(cue, j, current) {
      if (!cue) return '';
      if (!Number(cue.minutes)) return '跳过';
      if (!snap.live) return j === current ? '预览' : cue.minutes + ' 分';
      if (current < 0) return '未核对';
      if (j < current) return '已过';
      if (j === current) return '当前';
      if (cue.id === snap.to) return '下一项';
      return '待播';
    }

    function render() {
      if (destroyed) return;
      updateHostLink();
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
        const tone = !snap.live ? 'preview' : j < current ? 'done' : j === current ? 'current' : c.id === snap.to ? 'next' : 'pending';
        state.textContent = rowState(c, j, current);
        state.dataset.tone = tone;
        b.setAttribute('aria-pressed', String(j === shown));
        if(snap.live && j===current)b.setAttribute('aria-current','step');else b.removeAttribute('aria-current');
        if (box.children[j] !== li) box.insertBefore(li, box.children[j] || null);
      });

      text('position', cue ? (snap.live && !lookingAhead ? '当前 ' : '预览 ') + pad(shown + 1) + ' / ' + pad(list.length) + ' · ' + kindText(cue) : '暂无环节');
      text('title', cue ? (cue.title || '未命名环节') : '还没有运行单');
      text('script', cue ? (String(cue.content || '').trim() || '本环节未填写串词，等待人工推进。') : '先从议程彩排交接运行单。');
      // Zero-minute/omitted programme items may move local row indices. Live identities
      // come only from the host's actual agenda. Before the meeting, preview stays local.
      const next = snap.live ? list.find(c=>c.id===snap.to) : list.slice(current+1).find(c=>Number(c.minutes)>0);
      const currentName = lookingAhead && list[current] ? '当前：'+list[current].title+' · ' : '';
      text('nextTitle',currentName+(next ? '下一项：'+next.title : snap.live && (!snap.from || snap.to) ? '环节待核对' : '没有下一环节'));
      text('nextDeck',next?.deck ? 'PPT：'+next.deck.title+' · 第 '+next.deck.startPage+' / '+next.deck.pages+' 页' : '');
      text('nextScript',next?.content?.trim() ? '串词：'+next.content.trim() : '');

      const advance = bt('advance');
      advance.disabled = advancing || !write || !intent();
      advance.textContent = advancing ? '等待大屏确认…' : pendingFollow ? '核对当前环节…' : '下一环节';
      const check=!advancing && needsCheck();
      advance.dataset.check=check?'1':'0';
      if(check){advance.textContent=checking?'核对中…':'核对状态';advance.disabled=checking||!write;}
      // 不给无法执行的「下一环节」主按钮；已提交、待核对的操作必须留在原处。
      advance.hidden = !!opts.inlineEditor && advance.disabled && !advancing && !pendingFollow && !check;
      let notice = '';
      if(check) notice = (snap.ok && list[current] ? '主持当前在「'+list[current].title+'」。' : '主持进度未知。')+
        '串场未确认。请核对大屏画面和口播，不要重播。';
      else if (!snap.ok) notice = '会议状态读取失败，稍后自动重试。';
      else if (problem) notice = problem;
      else if (!write) notice = '先接管播控，才能推进正式会议。';
      else if (!snap.live) notice = '在主持页点「开始听会」，再推进环节。';
      else if(pendingFollow) notice = '已收到大屏确认，正在核对主持进度。';
      else if(snap.standby) notice = '主持已暂停，保持当前画面。';
      else if(current<0) notice = '本场议程与节目单尚未对应。';
      else if(lookingAhead) notice = '正在预览其他环节，播出未变。';
      else if(!next) notice = snap.to?'下一项与节目单不匹配。':'这是最后一项，不会自动结束会议。';
      else if(!intent()) notice = '请先将本场节目单保存到会议，再串场。';
      else notice = '';
      text('notice', notice);

      const asideBtn = bt('aside');
      if(opts.inlineEditor){
        asideBtn.hidden=!lookingAhead || current<0;
        asideBtn.textContent='回到当前环节';
        asideBtn.removeAttribute('aria-pressed');
        return;
      }
      const collapsed = asideCollapsed();
      asideBtn.textContent = collapsed ? '展开文案编辑' : '收起文案编辑';
      asideBtn.setAttribute('aria-pressed', String(collapsed));
    }

    async function poll() {
      if (destroyed) return;
      const request = ++readId;
      try {
        const res = await fetch('./api/host/status', {cache: 'no-store', signal: AbortSignal.timeout(4000)});
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const json = await res.json();
        if (!json?.data || (json.code && json.code!==0)) throw Error('会议状态无效');
        const data = json.data;
        if (destroyed || request!==readId) return;
        const brain = data.brain || null, active=brain?.current, agenda=brain?.agenda;
        const valid=Array.isArray(agenda)&&Number.isSafeInteger(active)&&active>=0&&active<agenda.length;
        const id = row => typeof row?.id==='string' ? row.id : '';
        snap = {
          ok: true,
          live: !!(brain && LIVE.includes(brain.state)),
          state: (brain && brain.state) || '',
          key:brain?.meeting_key || '', standby:brain?.standby===true,
          from:valid?id(agenda[active]):'', to:valid?id(agenda[active+1]):''
        };
        if(pendingFollow){
          const f=pendingFollow;
          if(!snap.live||snap.key!==f.meeting_key||selectedId()!==f.from_cue_id)pendingFollow=null;
          else if(snap.from!==f.from_cue_id){
            pendingFollow=null;
            if(snap.from===f.to_cue_id){const now=cues()[index()]; if(now)opts.onSelect?.(now,true);}
          }
        }
      } catch (_) {
        if (destroyed || request!==readId) return;
        snap.ok = false;
      }
      render();
      return snap.ok;
    }

    async function checkResult(){
      const item=review;
      checking=true;render();
      try{
        // No writes. Never infer audible output from current cue or a transport ACK.
        const output=await opts.readOutput();
        const fresh=await poll();
        if(destroyed || !fresh || item!==review || !needsCheck() ||
          !Number.isSafeInteger(output?.revision) || output.revision<item.expected_revision || !snap.from)return;
        rejected=item;remember(null);
        const now=cues()[index()];
        if(now && selectedId()===item.from_cue_id && snap.from===item.to_cue_id)opts.onSelect?.(now,true);
        problem='已核对主持进度，未重播。请确认现场画面和声音。';
      }catch(_){ /* Keep the check action available. */ }
      finally{checking=false;render();}
    }

    function onClick(event) {
      if(event.target.closest('[data-v=hostlink]')){
        updateHostLink();
        if(!el('hostlink').hasAttribute('href'))event.preventDefault();
        return;
      }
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
      if (action !== 'advance' || advancing || checking) return;
      if (target.dataset.check==='1' || needsCheck()){
        if(needsCheck())void checkResult();else render();
        return;
      }
      const request = intent();
      if (!request || !canWrite() || !opts.advance) return;
      advancing = true; problem = ''; pendingFollow=null;
      rejected=null;remember(request);
      render();
      Promise.resolve().then(()=>opts.advance(request)).then(async receipt=>{
        if(receipt?.advanced!==true || receipt.stage_confirmed!==true ||
           !Number.isSafeInteger(receipt.revision) || receipt.revision!==request.expected_revision+1 ||
           ['meeting_key','rundown_id','plan_version','from_cue_id','to_cue_id'].some(k=>receipt[k]!==request[k]))
          throw Error('未收到本环节的大屏确认');
        if(destroyed)return;
        remember(null);pendingFollow=request;
        try{await opts.syncConfirmed?.(request,receipt.revision);}
        catch(_){if(!destroyed)problem='大屏已确认，正在同步播控状态。';}
      }).catch(async err=>{
        if(destroyed)return;
        if(err?.status>=400 && err.status<500 && err.status!==408 && err.code!=='in_progress'){
          rejected=request;remember(null);
          problem='串场未确认：'+(err.message || '请核对大屏与当前环节');
        }
        try{await opts.readOutput?.();}catch(_){ /* Never retry the POST. */ }
      }).finally(async()=>{
        if(destroyed)return;
        await poll();
        advancing=false;render();
        if(!destroyed)opts.paintOutput?.();
      });
    }

    const onVisibility = () => { if (!document.hidden) poll(); };
    host.addEventListener('click', onClick);
    document.addEventListener('visibilitychange', onVisibility);
    timer = setInterval(() => { if (!document.hidden) poll(); }, POLL_MS);
    render();
    poll();

    return {
      refresh: poll,
      takeBadge,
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
