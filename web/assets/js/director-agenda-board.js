/* 编导台「会议议程」运行单：与 meeting-agenda.html 同一套 .meeting-agenda 视觉。
 * 预览只读；正式推进须显式点击，结束另行确认。以本场保存的节目单和大屏回执为准。
 */
(function (root) {
  'use strict';
  const KINDS = {fixed: '数字人主持', human: '嘉宾发言', break: '茶歇', qa: '受控问答', buffer: '机动'};
  const POLL_MS = 2000;
  const SPEAKING_POLL_MS = 300;
  const LIVE = ['discussing', 'closing'];
  const REVIEWED_NOTICE = '主持进度已同步，可以继续下一步。';

  // Switching to Materials remounts the board, but must never free an in-flight take.
  // One director workspace owns the request, independently of the visible tab.
  let advancing=false, pendingFollow=null, currentBoard=null, unlockAt=0;
  const checkKey='kunyu.rundown.check';
  let review=null, rejected=null;
  try { review=JSON.parse(sessionStorage.getItem(checkKey)); } catch (_) {}

  function mount(host, options) {
    if (!host) throw new Error('议程运行单缺少容器。');
    const opts = options || {};
    const cues = () => (typeof opts.getCues === 'function' ? (opts.getCues() || []) : []);
    const selectedId = () => (typeof opts.getSelected === 'function' ? (opts.getSelected() || '') : '');
    const canWrite = () => { try { return opts.canWrite?.() === true; } catch (_) { return false; } };
    const asideCollapsed = () => { try { return opts.asideCollapsed?.() === true; } catch (_) { return false; } };

    let snap = {ok: false, live: false, state: '', from: '', to: '', key: '', standby:false,
      speaking:false, muted:false, ttsError:'', script:''};
    let timer = 0, destroyed = false, problem = '', readId = 0, unlockTimer = 0;
    let activePoll = null, queuedPoll = null;
    let polledOnce = false;
    let autoChecked = null;
    const nodes = new Map();
    // A reload may cancel the response after the server has already spoken.
    // Save only a prompt for a read-only check, never a lease or a replayable POST.
    let checking = false, finishing = false;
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
      <a class="ma-link" data-v="hostlink" target="_blank" rel="noopener" hidden>开会准备 ↗</a></div></div>
      <div class="ma-grid"><div class="ma-listbox"><h3>环节</h3><ol data-v="list"></ol></div>
      <div class="ma-main"><div class="ma-kicker" data-v="position"></div><h3 class="ma-title" id="agendaCueTitle" tabindex="-1" data-v="title"></h3>
      <p class="ma-line" data-v="script"></p><div class="da-editor" data-v="editor"></div><div class="ma-next" data-v="next"><strong data-v="nextTitle"></strong><span data-v="nextDeck"></span><span data-v="nextScript"></span></div>
      <div class="ma-actions da-run">
      <button type="button" class="ma-primary" data-a="preview" hidden></button>
      <button type="button" class="ma-primary" data-a="advance" hidden></button>
      <button type="button" data-a="aside" hidden></button>
      <button type="button" data-a="locate" hidden></button>
      <button type="button" data-a="finish" hidden>结束会议…</button>
      <a class="ma-link" data-v="minutes" hidden>查看本场纪要</a></div>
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

    // The host owns live order. A missing next ID is not proof of the last cue.
    function currentRun(allowMute=false) {
      const ctx = opts.runContext?.();
      if (pendingFollow || !ctx?.meeting_key || ctx.meeting_key !== snap.key || !ctx.rundown_id || !ctx.lease_id ||
          !Number.isSafeInteger(ctx.plan_version) || ctx.plan_version < 1 ||
          !Number.isSafeInteger(ctx.expected_revision) || ctx.expected_revision < 0 ||
          !snap.ok || !snap.live || snap.state!=='discussing' || snap.standby || snap.busy&&!(allowMute&&snap.muted&&!snap.speaking) ||
          !snap.from || selectedId()!==snap.from || !cues().some(c=>c.id===snap.from)) return null;
      return ctx;
    }
    function intent() {
      const ctx=currentRun();
      if(!ctx || !liveNext(cues(),index()) || opts.blocker?.())return null;
      return {...ctx,from_cue_id:snap.from,to_cue_id:snap.to};
    }
    function localNext(list, from) {
      return list.slice(from+1).find(c=>Number(c.minutes)>0);
    }
    function liveNext(list, current) {
      // Match the server's locked order as well as the host's live pair. A
      // reordered host array must never offer a jump or advertise a wrong cue.
      const next = current>=0 && localNext(list,current);
      return next && next.id===snap.to && snap.from!==snap.to ? next : null;
    }
    function selectHere(cue, fromList=false) {
      if(!cue)return;
      try { opts.onSelect?.(cue); } catch (_) { return; }
      render();
      const title=el('title');
      if(fromList){
        // On narrow screens the entire editor sits above the list; a tap
        // far down the page would otherwise look like it did nothing.
        if(!opts.inlineEditor || !matchMedia('(max-width:880px)').matches)return;
        const r=title.getBoundingClientRect();
        if(r.top>=0 && r.bottom<=innerHeight && title.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)))return;
      }
      title.focus({preventScroll:true});
      title.scrollIntoView({block:'nearest'});
    }
    let linkTarget=null,linkVersion=0,linkStamp='';
    const targetStamp = t => {
      try { return JSON.stringify([t.id, t.key, t.blocked, t.presenter, t.hostPair, t.plan]); }
      catch (_) { return ''; }
    };
    function updateHostLink() {
      const link=el('hostlink'), t=opts.hostTarget?.()||{};
      const stamp=targetStamp(t);
      if(linkTarget && stamp===linkStamp)return;
      linkTarget=t;linkStamp=stamp;const own=++linkVersion;
      link.removeAttribute('href');link.setAttribute('aria-disabled','true');
      link.title=t.blocked?'请先核对本场节目单':'正在准备主持页';
      const enable=href=>{link.href=href;link.removeAttribute('aria-disabled');link.title='连接画面并选择是否收音，开会后回到这里推进';};
      if(t.blocked)return;
      if(!t.id){enable('./host.html');return;}
      Promise.resolve().then(()=>opts.hostLink(t)).then(href=>{
        if(!destroyed && own===linkVersion && typeof href==='string' && href)enable(href);
      }).catch(()=>{if(!destroyed && own===linkVersion)link.title='未能准备本场节目单，请刷新后重试';});
    }
    function rowState(cue, j, current, next) {
      if (!cue) return '';
      if (!Number(cue.minutes)) return '跳过';
      if (!snap.live) return j === current ? '预览' : '';
      if (current < 0) return '未核对';
      if (j < current) return '已过';
      if (j === current) return '当前';
      if (cue === next) return '下一项';
      return '待播';
    }

    function render() {
      if (destroyed) return;
      updateHostLink();
      const list = cues(), current = index();
      // 主持进度与编导正在预览的环节是两件事；轮询不得改写正在输入的稿件。
      const picked = opts.inlineEditor ? list.findIndex(c => c.id === selectedId()) : -1;
      const shown = picked < 0 ? current : picked, cue = list[shown] || null;
      const next = snap.live ? liveNext(list,current) : localNext(list,shown);
      const lookingAhead = snap.live && shown !== current;
      const total = list.reduce((sum, c) => sum + (Number(c && c.minutes) || 0), 0);
      const label = typeof opts.planLabel === 'function' ? String(opts.planLabel() || '') : '运行单已锁定';
      text('summary', list.length + ' 个环节 · ' + total + ' 分钟 · ' + label);

      const write = canWrite();
      let mode = !snap.ok ? '会议状态不可用' : snap.live ? (snap.state === 'closing' ? '正式会议 · 收尾中' : '正式会议 · 进行中') : '会议未开始';
      const ended=snap.ok && snap.state==='closed' && !!snap.key && snap.key===linkTarget?.key;
      // Never fall back to the latest document, which can belong to a different meeting.
      const minutes=el('minutes'), file=ended && snap.minutes;
      minutes.hidden=!file;
      if(file)minutes.href='./minutes.html?'+new URLSearchParams({file});
      else minutes.removeAttribute('href');
      if(ended)mode='本场已结束';
      text('mode', mode + ' · ' + (write ? '已接管' : '未接管'));
      // Opening belongs to the meeting, not to any one cue. It never grants the microphone.
      el('hostlink').hidden=!snap.ok || snap.live || ended || !!linkTarget?.blocked;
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
          const meta = document.createElement('span'); meta.className = 'da-meta';
          const duration = document.createElement('span'); duration.className = 'da-duration';
          meta.append(state, duration);
          b.append(idx, name, mark, meta);
          li.append(b);
          nodes.set(c.id, li);
        }
        const b = li.firstElementChild;
        b.firstElementChild.textContent = pad(j + 1);
        b.children[1].textContent = c.title || '未命名环节';
        const meta = b.lastElementChild;
        const state = meta.firstElementChild;
        const duration = meta.lastElementChild;
        const tone = !snap.live ? 'preview' : j < current ? 'done' : j === current ? 'current' : c === next ? 'next' : 'pending';
        const status = rowState(c, j, current, next);
        if (state.textContent !== status) state.textContent = status;
        state.hidden = !status;
        const minutes = (Number(c.minutes) || 0) + ' 分';
        if (duration.textContent !== minutes) duration.textContent = minutes;
        state.dataset.tone = tone;
        b.setAttribute('aria-pressed', String(j === shown));
        if(snap.live && j===current)b.setAttribute('aria-current','step');else b.removeAttribute('aria-current');
        if (box.children[j] !== li) box.insertBefore(li, box.children[j] || null);
      });

      // Only the guided desk numbers active cues; the full rundown still lists omitted items.
      const numbered = snap.live && document.body.dataset.guide && Number(cue?.minutes)>0 ?
        list.filter(item=>Number(item?.minutes)>0) : list;
      text('position', cue ? (snap.live && !lookingAhead ? '当前 ' : '预览 ') + pad(numbered.indexOf(cue)+1) + ' / ' + pad(numbered.length) + ' · ' + kindText(cue) : '暂无环节');
      text('title', cue ? (cue.title || '未命名环节') : '还没有运行单');
      text('script', cue ? (String(cue.content || '').trim() || '本环节未填写串词，等待人工推进。') : '先从编辑议程交接运行单。');
      // Zero-minute/omitted programme items may move local row indices. Live identities
      // come only from the host's actual agenda. Before the meeting, preview stays local.
      const currentName = lookingAhead && list[current] ? '当前：'+list[current].title+' · ' : '';
      const last=snap.live && snap.last && current>=0 && !localNext(list,current);
      text('nextTitle',currentName+(next ? '下一项：'+next.title :
        snap.live && !last ? '环节待核对' : cue ? '已到最后一项' : ''));
      text('nextDeck',next?.deck ? 'PPT：'+next.deck.title+' · 第 '+next.deck.startPage+' / '+next.deck.pages+' 页' :
        next ? [next.kind==='fixed'?'数字人主持':'标题卡',next.owner].filter(Boolean).join(' · ') : '');
      // brain.advance generates a transition even when the approved cue has no script.
      const script=next?.content?.trim();
      text('nextScript',script ? (snap.live?'将播报：':'串词：')+script :
        next ? '未填串词，正式进入时将自动播报转场。' : '');

      const advance = bt('advance');
      advance.disabled = advancing || !write || !intent();
      advance.textContent = advancing ? '等待大屏确认…' : pendingFollow ? '核对当前环节…' : next ? '进入：'+next.title : '下一环节';
      const check=!advancing && needsCheck();
      advance.dataset.check=check?'1':'0';
      if(check){
        advance.textContent=checking?'核对中…':'核对当前环节';
        advance.disabled=checking||!write;
        // 上次推进请求结果未确认（如刷新/关页）时自动做一次只读核对，
        // 用户不必手动再点「核对当前环节」；只读、不重播、不写播控。
        if(write && review && autoChecked!==review){
          const item=review;
          autoChecked=item;
          setTimeout(()=>{
            if(!destroyed && !checking && needsCheck() && review===item && canWrite()) void checkResult();
          },120);
        }
      }
      // 不给无法执行的「下一环节」主按钮；已提交、待核对的操作必须留在原处。
      advance.hidden = !!opts.inlineEditor && advance.disabled && !advancing && !pendingFollow && !check;
      const preview=bt('preview'), asideBtn=bt('aside'), locate=bt('locate'), finish=bt('finish');
      preview.hidden=asideBtn.hidden=locate.hidden=finish.hidden=true;
      const busy=advancing || pendingFollow || check || finishing;
      if(opts.inlineEditor && !busy && !snap.live && !ended && cue){
        const to=next||list.find(c=>Number(c.minutes)>0);
        if(to && to!==cue){
          preview.hidden=false;
          preview.dataset.to=to.id;
          preview.textContent=(next?'预览：':'回到首项：')+to.title;
        }
      }
      function point(id,label) {
        const node=opts.control?.(id);
        if(!node || node.hidden || node.disabled || !node.getClientRects().length)return;
        locate.hidden=false;
        locate.dataset.control=id;
        locate.textContent=label;
      }
      let notice = '';
      if(check) notice = checking ? '正在核对当前环节，只核对不重播。' :
        (snap.ok && list[current] ? '主持当前在「'+list[current].title+'」。' : '主持进度未知。')+
        '正在核对当前环节，只核对不重播。';
      else if(finishing){finish.hidden=false;finish.disabled=true;notice='正在确认结束会议…';}
      else if (!snap.ok) notice = '会议状态读取失败，稍后自动重试。';
      else if (ended) notice = file ? '' : '本场纪要暂未生成，稍后自动更新。';
      // #703：本机预览的状态已在编导台顶栏写明一次，这里不再复述。
      else if (!snap.live) notice = !cue?'请先载入节目单。':'';
      else if(pendingFollow) notice = '已收到大屏确认，正在核对主持进度。';
      else if(advancing) notice = opts.outputBusy?.() ? '正在等待资料操作确认，确认后只推进一次。' : '';
      else if(snap.state==='closing') notice = '正在收尾，请等待结束确认。';
      else if(current<0) notice = '本场议程与节目单尚未对应，请核对节目单。';
      else if(lookingAhead) {
        asideBtn.hidden=false;
        asideBtn.textContent='回到当前：'+list[current].title;
        notice='正在预览其他环节，播出未变。';
      } else if(!write) {
        const other=opts.control?.('rbAcquire')?.textContent==='交接控制';
        notice=other?'其他编导正在控制，请先交接。':'先接管播控，才能推进正式会议。';
        point('rbAcquire',other?'去交接控制':'去接管播控');
      } else if(snap.standby) notice = '主持已暂停，恢复后再推进。';
      else if(last && opts.finish && currentRun(true)){
        finish.hidden=false;finish.disabled=false;
        notice='结束前会再次确认。';
      }else if(snap.busy) notice = snap.busy;
      else if(!currentRun()){
        notice='本场节目单尚未确认，请核对后再推进。';
        point('saveMeetingPlan','去保存节目单');
      } else if(!next) notice='下一项与节目单不匹配，请核对环节。';
      else if(opts.blocker?.()){
        const block=opts.blocker();
        notice=block.message;
        if(block.id)point(block.id,block.label);
      } else if(opts.outputBusy?.()) notice='资料操作正在确认，点击下一步会等待最新状态后再推进。';
      else if(!intent()) notice='请先核对本场节目单和当前环节。';
      // A fast ACK can arrive between the two taps of a single double-tap.
      const cooldown=unlockAt-performance.now();
      if(cooldown>0 && ((!advance.hidden && !advance.disabled && !check) || (!finish.hidden && !finish.disabled))){
        advance.disabled=finish.disabled=true;
        clearTimeout(unlockTimer);
        unlockTimer=setTimeout(render,Math.ceil(cooldown));
      }
      text('notice', notice || (!busy && snap.live ? problem : ''));

      // The guided view follows the same identity-checked poll and transaction as the full desk.
      opts.onPhase?.(!snap.ok?(snap.live?'uncertain':'unknown'):ended?'ended':snap.live?snap.state:'idle', polledOnce);
      if(opts.inlineEditor)return;
      asideBtn.hidden=false;
      const collapsed = asideCollapsed();
      asideBtn.textContent = collapsed ? '展开文案编辑' : '收起文案编辑';
      asideBtn.setAttribute('aria-pressed', String(collapsed));
    }

    async function pollOnce() {
      if (destroyed) return false;
      const request = ++readId;
      try {
        const res = await fetch('./api/host/status', {cache: 'no-store', signal: AbortSignal.timeout(4000)});
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const serverMs = Number(res.headers?.get?.('x-kunyu-server-time-ms'));
        const json = await res.json();
        if (!json?.data || (json.code && json.code!==0)) throw Error('会议状态无效');
        const data = json.data;
        if (destroyed || request!==readId) return false;
        const brain = data.brain || null, active=brain?.current, agenda=brain?.agenda;
        const valid=Array.isArray(agenda)&&Number.isSafeInteger(active)&&active>=0&&active<agenda.length;
        const id = row => typeof row?.id==='string' ? row.id : '';
        const file=String(brain?.minutes_path||'').split(/[\\/]/).pop();
        const num=(value,positive=false)=>{const n=Number(value);return Number.isFinite(n)&&(!positive||n>0)?n:null;};
        if(snap.key!==(brain?.meeting_key||'') || snap.from!==(valid?id(agenda[active]):''))problem='';
        snap = {
          ok: true,
          live: !!(brain && LIVE.includes(brain.state)),
          state: (brain && brain.state) || '',
          key:brain?.meeting_key || '', standby:brain?.standby===true,
          last:valid && active===agenda.length-1,
          minutes:/^[^\x00-\x1F\x7F]+\.md$/i.test(file) ? file : '',
          muted:brain?.muted===true,speaking:brain?.speaking===true,
          // #923：语音合成失败（500/全静音）随状态透出，编导台据此停止误报正常播报。
          ttsError:String(data.tts_error||'').trim(),
          script:valid?String(agenda[active].script||agenda[active].content||'').trim():'',
          busy:brain?.speaking?'主持正在播报，播完后再推进。':brain?.muted?'主持已静音，请先确认声音设置。':'',
          from:valid?id(agenda[active]):'', to:valid?id(agenda[active+1]):'',
          timing: brain ? {
            startedAt:num(brain.started_at,true), itemStartedAt:num(brain.item_started_at,true),
            itemElapsedSec:num(brain.item_elapsed_sec), itemRemainingSec:Number.isInteger(brain.item_remaining_sec)?brain.item_remaining_sec:null,
            serverMs:Number.isFinite(serverMs)&&serverMs>0?serverMs:null,
            cueId:valid?id(agenda[active]):'', at:performance.now()
          } : null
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
        if (destroyed || request!==readId) return false;
        snap.ok = false;
      }
      polledOnce = true;
      render();
      return snap.ok;
    }

    // 仅在可见、已接管、绑定本场正式会议且正在播报时加密只读轮询，
    // 让 speech_done 后主按钮能在下一个刷新周期内恢复可点。
    function fastPolling() {
      if (destroyed || document.hidden) return false;
      if (!snap.ok || !snap.live || snap.state !== 'discussing' || snap.standby ||
          !snap.speaking || !snap.key || !canWrite()) return false;
      const ctx = opts.runContext?.();
      return !!(ctx && ctx.meeting_key === snap.key && ctx.rundown_id && ctx.lease_id &&
        Number.isSafeInteger(ctx.plan_version) && ctx.plan_version >= 1 &&
        Number.isSafeInteger(ctx.expected_revision) && ctx.expected_revision >= 0);
    }

    function arm() {
      if (timer) { clearTimeout(timer); timer = 0; }
      if (destroyed || document.hidden) return;
      timer = setTimeout(function () {
        timer = 0;
        if (destroyed || document.hidden) return;
        poll();
      }, fastPolling() ? SPEAKING_POLL_MS : POLL_MS);
    }

    function poll() {
      if (destroyed) return Promise.resolve(false);
      // 串行只读：已有请求在途时最多排队一次，绝不并发多个 GET。
      if (activePoll) {
        if (!queuedPoll) {
          const next = function () {
            queuedPoll = null;
            if (destroyed || document.hidden) return false;
            return poll();
          };
          queuedPoll = activePoll.then(next, next);
        }
        return queuedPoll;
      }
      const run = pollOnce().finally(function () {
        if (activePoll === run) activePoll = null;
      });
      activePoll = run;
      const settle = function () {
        if (!destroyed && !document.hidden && !queuedPoll) arm();
      };
      run.then(settle, settle);
      return run;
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
        problem=REVIEWED_NOTICE;
      }catch(_){ /* Keep the check action available. */ }
      finally{checking=false;render();}
    }

    function finishHere(target,afterFinish) {
      if(target.hidden||target.disabled)return;
      if(!finishing && !advancing && !needsCheck() && snap.last && canWrite() && currentRun(true) && !localNext(cues(),index()) && performance.now()>=unlockAt){
        const ctx=currentRun(true), from=snap.from;
        // Revalidate after the confirmation as well. Never end a different or newly opened meeting.
        const same=data=>{
          const live=data?.brain, now=currentRun(true);
          return !destroyed && snap.last && snap.from===from && now &&
            Object.keys(ctx).every(k=>ctx[k]===now[k]) && live?.state==='discussing' &&
            live.meeting_key===ctx.meeting_key && !live.standby && !live.speaking &&
            Array.isArray(live.agenda) && live.current===live.agenda.length-1 && live.agenda[live.current]?.id===from;
        };
        finishing=true;render();
        Promise.resolve(opts.finish(target,same)).finally(async()=>{
          await poll();finishing=false;render();afterFinish?.();
        });
      }
    }

    function onClick(event) {
      if(event.target.closest('[data-v=hostlink]')){
        updateHostLink();
        if(!el('hostlink').hasAttribute('href'))event.preventDefault();
        return;
      }
      const target = event.target.closest('button');
      if (!target || target.disabled || target.hidden || !host.contains(target)) return;
      if (target.dataset.cue) {
        const cue = cues().find((c) => c && c.id === target.dataset.cue);
        selectHere(cue,true);
        return;
      }
      const action = target.dataset.a;
      if (action === 'preview') {
        if(snap.live || finishing || advancing || checking || pendingFollow)return;
        const list=cues(), to=localNext(list,index())||list.find(c=>Number(c.minutes)>0);
        if(to && to.id===target.dataset.to)selectHere(to);
        return;
      }
      if(action==='locate'){
        const node=opts.control?.(target.dataset.control);
        if(node && !node.disabled && !node.hidden){
          node.focus({preventScroll:true});
          node.scrollIntoView({block:'center'});
        }
        return;
      }
      if(action==='finish'){finishHere(target);return;}
      if (action === 'aside') {
        if(opts.inlineEditor){selectHere(cues()[index()]);return}
        try { opts.toggleAside?.(); } catch (_) { /* 布局开关失败不阻断运行 */ }
        render();
        return;
      }
      if (action !== 'advance' || advancing || checking || finishing) return;
      if (target.dataset.check==='1' || needsCheck()){
        if(needsCheck())void checkResult();else render();
        return;
      }
      const request = intent();
      if (!request || !canWrite() || !opts.advance || performance.now()<unlockAt){render();return;}
      unlockAt=performance.now()+120;
      advancing = true; problem = ''; pendingFollow=null;
      rejected=null;remember(request);
      render();
      Promise.resolve().then(()=>opts.advance(request)).then(async receipt=>{
        const submitted=Number.isSafeInteger(receipt?.expected_revision)?receipt.expected_revision:request.expected_revision;
        if(Number.isSafeInteger(receipt?.expected_revision))request.expected_revision=receipt.expected_revision;
        if(receipt?.advanced!==true || receipt.stage_confirmed!==true ||
           !Number.isSafeInteger(receipt.revision) || receipt.revision!==submitted+1 ||
           ['meeting_key','rundown_id','plan_version','from_cue_id','to_cue_id'].some(k=>receipt[k]!==request[k]))
          throw Error('未收到本环节的大屏确认');
        remember(null);pendingFollow=request;
        try{await opts.syncConfirmed?.(request,receipt.revision);}
        catch(_){if(!destroyed)problem='大屏已确认，正在同步播控状态。';}
      }).catch(async err=>{
        const explicit=err?.status>=400 && err.status<500 && err.status!==408 &&
          !(err.status===409 && err.code==='in_progress');
        if(explicit){
          // A 4xx reply is a definitive rejection (the server did not advance).
          // Clear the pending-check token and show its reason; leaving `review`
          // set turned every later click into a silent read-only "核对当前环节".
          rejected=request;remember(null);
          problem=err.message || (err.status===409
            ? '大屏未确认画面，主持未推进；请核对大屏后重试。'
            : '串场未确认：请核对大屏与当前环节');
        }
        try{await opts.readOutput?.();}catch(_){ /* Never retry the POST. */ }
      }).finally(async()=>{
        // The current view may already be a new board. No replay on a tab change.
        try{await currentBoard?.poll();}
        finally{
          advancing=false;
          unlockAt=Math.max(unlockAt,performance.now()+80);
          currentBoard?.render();
          currentBoard?.paintOutput?.();
        }
      });
    }

    currentBoard={poll,render,paintOutput:opts.paintOutput};
    const onVisibility = () => {
      if (document.hidden) {
        if (timer) { clearTimeout(timer); timer = 0; }
        return;
      }
      poll();
    };
    host.addEventListener('click', onClick);
    document.addEventListener('visibilitychange', onVisibility);
    render();
    poll();

    return {
      guideView() {
        const list=cues(), i=index();
        const valid=snap.live&&i>=0, cue=valid?list[i]:null;
        const advance=bt('advance'), finish=bt('finish');
        const minutes=el('minutes');
        const action=!advance.hidden&&advance.dataset.check==='1'?'verify':
          !advance.hidden&&!advance.disabled?'advance':!finish.hidden&&!finish.disabled?'finish':'';
        const wait=advancing?'等待大屏确认…':pendingFollow?'核对当前环节…':finishing?'正在结束会议…':
          performance.now()<unlockAt?'正在同步当前环节…':'';
        // The host's live cue and the professional editor's local selection
        // can diverge. Never follow on a poll or reuse a stage command to align.
        const ctx=opts.runContext?.();
        const editable=!!(opts.inlineEditor && cue && snap.ok && snap.state==='discussing' &&
          snap.key && ctx?.meeting_key===snap.key && !wait && !checking && !needsCheck());
        const aligned=editable && selectedId()===cue.id;
        return {cue,rundown:ctx?.rundown_id||'',next:valid?liveNext(list,i):null,aligned,
          reviewedCue:snap.ok&&snap.live&&problem===REVIEWED_NOTICE?cue?.id:null,
          align:editable && !aligned ? ()=>{
            if(destroyed || snap.from!==cue.id || snap.key!==ctx.meeting_key || cues()[index()]!==cue)return false;
            opts.onSelect?.(cue,true); // edit() saves the draft keyed by the old cue.
            return selectedId()===cue.id;
          } : null,
          minutes:!minutes.hidden?minutes.getAttribute('href'):'',action,wait,speaking:snap.ok&&snap.speaking,hostMuted:snap.ok&&snap.muted,notice:problem,
          ttsError:snap.ok?snap.ttsError:'',speechScript:snap.ok?snap.script:'',
          timing:snap.ok&&snap.live?snap.timing:null,
          run:afterFinish=>{
            if(action==='finish')finishHere(finish,afterFinish);
            else if(action&& !advance.hidden&&!advance.disabled)advance.click();
          }};
      },
      refresh: poll,
      takeBadge,
      render,
      destroy() {
        if (destroyed) return;
        destroyed = true;
        clearTimeout(timer);
        clearTimeout(unlockTimer);
        if(currentBoard?.poll===poll)currentBoard=null;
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
