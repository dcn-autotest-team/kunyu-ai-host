/* Programme preparation: explicit document uploads only; no live stage controls or automatic transitions. */
(() => {
  'use strict';
  function start() {
    const el = id => document.getElementById(id);
    const core = globalThis.KunyuKickoffCore;
    const notice = el('notice'), saveFeedback = el('save-feedback');
    const say = text => { notice.textContent = text; if (saveFeedback) saveFeedback.textContent = ''; };
    if (!core?.templates) { say('节目编排未加载成功，不能上屏。请重新打开本页。'); return; }
    /* 服务端彩排节目单客户端：本页不在白名单里改 HTML，按需加载同一网络层；
       加载失败/服务端不可达时完全退回本地 sessionStorage 行为。 */
    const planClientReady = (() => {
      if (globalThis.KunyuRehearsalPlan) return Promise.resolve(globalThis.KunyuRehearsalPlan);
      return new Promise(resolve => {
        const script = document.createElement('script');
        script.src = './assets/js/rehearsal-plan-client.js?v=20261218-title-write-fallback&pair=1';
        script.defer = true;
        script.onload = () => resolve(globalThis.KunyuRehearsalPlan || null);
        script.onerror = () => resolve(null);
        document.head.append(script);
      });
    })();
    const clientId = value => typeof value === 'string'
      && /^[A-Za-z0-9._:-]{1,64}$/.test(value) && value.replace(/\./g, '') !== '';
    const knownRundown = () => {
      let fromWorkspace = '';
      try { fromWorkspace = JSON.parse(sessionStorage.getItem('kunyu.demo.workspace') || 'null')?.rundownId || ''; } catch (_) { /* ignore */ }
      if (clientId(fromWorkspace)) return fromWorkspace;
      try {
        const fromUrl = new URLSearchParams(location.search).get('rundown') || '';
        if (clientId(fromUrl)) { sessionStorage.setItem('kunyu.rehearsal.rundown.v1', fromUrl); return fromUrl; }
        const saved = sessionStorage.getItem('kunyu.rehearsal.rundown.v1') || '';
        if (clientId(saved)) return saved;
      } catch (_) { /* ignore */ }
      return '';
    };
    const planRundown = () => {
      const known = knownRundown();
      if (known) return known;
      const id = (globalThis.crypto?.randomUUID?.() || 'plan-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2));
      try { sessionStorage.setItem('kunyu.rehearsal.rundown.v1', id); } catch (_) { /* ignore */ }
      // Only this branch creates a new identity. URL/session, imported files
      // and the back path keep their own choice (including legacy no-choice).
      if (!resumedFromBack && !filePlan) globalThis.KunyuRehearsalPlan?.seedPresenter?.(id);
      try { globalThis.KunyuRehearsalPlan?.remember?.(id); } catch (_) { /* ignore */ }
      return id;
    };
    /* 本场会议名称：普通彩排入口自己可改，只做显示，不进节目单/播控。
       本机会名要过刷新、议程往返和模板起步三关（#708）：有 rundown 时同时写
       rundown 会名键与本页标题草稿，恢复时 rundown 键优先；两者都只在本机存储里。 */
    const DEFAULT_MEETING_TITLE = '年度启动会';
    const titleInput = el('plan-title');
    const cleanTitle = value => String(value == null ? '' : value)
      .replace(/[\u0000-\u001f\u007f]/g, '').trim().slice(0, 48);
    // 草稿范围在下方确定后才读本机；节目单客户端的 titleFor 也可能稍后才加载完成。
    let meetingTitle = DEFAULT_MEETING_TITLE, titleTouched = false, titleStoreWarned = false, titleTimer = 0;
    const shownMeetingTitle = () => meetingTitle || DEFAULT_MEETING_TITLE;
    function paintMeetingTitle(syncInput = true) {
      text(el('meetingTitleLabel'), shownMeetingTitle());
      text(el('mastMeetingTitle'), shownMeetingTitle() + '节目编排');
      document.title = shownMeetingTitle() + '节目编排 · 鲲语';
      if (syncInput && titleInput && titleInput.value !== meetingTitle) titleInput.value = meetingTitle;
    }
    function setMeetingTitle(value) {
      meetingTitle = cleanTitle(value);
      paintMeetingTitle();
    }
    // createRundown：只有改完（change）或交接时才给这场会分配 rundown；
    // 边打字边分配会把临时输入当成一场新会，还会顺手写入主持人偏好。
    function persistMeetingTitle(createRundown = false) {
      if (!knownRundown() && !meetingTitle) return true;
      if (createRundown) planRundown();
      return writeStoredTitle();
    }
    /* #711 会名只随 rundown 身份：交接时不再写一个全标签页共用的标题键，
       否则另一个 rundown 的议程页会顶着上一场的会名；顺手清掉旧版留下的全局键。 */
    function rememberHandoffTitle(plan, extraKeys = []) {
      try {
        sessionStorage.removeItem('kunyu.meeting-agenda.title.v1');
        for (const key of extraKeys) sessionStorage.setItem(key, plan);
      } catch (_) { /* ignore */ }
    }
    /* #715 交接前判断会名能否跟走：同一标签页的 sessionStorage 可用就带得走；
       它也不可用时，只有 localStorage 能写才算安全，否则交接前明确告知会丢。 */
    const titleHandoffRisk = () => {
      if (!meetingTitle) return '';
      try {
        const probe = 'kunyu.storage-probe.v1';
        sessionStorage.setItem(probe, '1'); sessionStorage.removeItem(probe);
        return '';
      } catch (_) { /* 继续试探 localStorage */ }
      try {
        const probe = 'kunyu.storage-probe.v1';
        localStorage.setItem(probe, '1'); localStorage.removeItem(probe);
        return titleStoreWarned ? '会名仅本次页面保留，交接后可能丢失。' : '';
      } catch (_) { return '会名仅本次页面保留，交接后可能丢失。'; }
    };
    const saveRehearsalPlan = planText => {
      try {
        const id = planRundown();
        if (id) writeStoredTitle();
        if (id && planText) globalThis.KunyuRehearsalPlan?.save(id, '', JSON.parse(planText));
        return id;
      } catch (_) { return ''; }
    };
    const flushThen = task => {
      let done = false;
      const run = () => { if (!done) { done = true; task(); } };
      try { Promise.resolve(globalThis.KunyuRehearsalPlan?.flush?.()).then(run, run); } catch (_) { run(); }
      setTimeout(run, 700); // 服务端不可达时不阻塞跳转
    };
    const make = (tag, cls, label) => {
      const n = document.createElement(tag);
      if (cls) n.className = cls;
      if (label != null) n.textContent = label;
      return n;
    };
    const text = (node, value) => { if (node.textContent !== value) node.textContent = value; };
    const clock = m => [Math.floor(m / 60), m % 60].map(n => String(n).padStart(2, '0')).join(':');
    const list = el('cue-list'), log = el('event-log'), form = el('edit-form');
    const take = el('take-button'), takeover = el('takeover-button'), reset = el('reset-button');
    const playMode = el('mode-play'), editMode = el('mode-edit');
    const pickTemplate = el('template-select'), useTemplate = el('template-apply');
    const importButton = el('plan-import-button'), fileInput = el('plan-import'), exportButton = el('plan-export');
    const add = el('cue-add'), up = el('cue-up'), down = el('cue-down'), remove = el('cue-delete');
    const qa = el('qa-panel'), answer = el('qa-answer'), draft = el('qa-draft');
    const approve = el('qa-approve'), release = el('qa-release');
    const kinds = {fixed:'数字人主持',human:'嘉宾环节',break:'茶歇',qa:'受控问答',buffer:'机动'};
    const cards = globalThis.KunyuTitleCard;
    const fields = ['title','minutes','owner','topic','kind','titleStyle','question','backupQuestion','content','backup'];
    const inputs = Object.fromEntries(fields.map(k => [k, el('edit-' + (k === 'backupQuestion' ? 'backup-question' : k))]));
    cards?.setup(inputs.titleStyle);
    const identity = el('desk-plan-identity');
    const save = form.querySelector('button[type="submit"]'), edits = new Map(), nodes = new Map();
    const fieldLimits = {title:120,owner:80,topic:500,question:500,backupQuestion:500,content:4000,backup:4000};
    // Long speech fields use the shared 4000-code-point validation instead of native
    // UTF-16 maxlength, so emoji are not double-counted and over-limit edits stay visible.
    for (const [k, max] of Object.entries(fieldLimits))
      if (k !== 'content' && k !== 'backup') inputs[k].maxLength = max;
    const deskPrograms = globalThis.KunyuKickoffDeskPrograms?.(core) || core.templates;
    for (const template of deskPrograms) {
      const option = make('option', '', template.label); option.value = template.id; pickTemplate.append(option);
    }
    const titleRequired = '环节名称不能为空（不能只有空格）。';
    const titleTooLong = '环节名称不能超过 ' + inputs.title.maxLength + ' 字符。';
    const minutesRequired = '时长需在 0–180 分钟之间（整数）。';
    function titleProblem() {
      const value = inputs.title.value;
      return !value.trim() ? titleRequired : [...value].length > fieldLimits.title ? titleTooLong : '';
    }
    function syncTitleValidity() {
      inputs.title.setCustomValidity(titleProblem());
    }
    function syncMinutesValidity() {
      const raw = inputs.minutes.value, value = inputs.minutes.valueAsNumber;
      inputs.minutes.setCustomValidity(!raw.trim() || !Number.isFinite(value) ||
        !Number.isInteger(value) || value < 0 || value > 180 ? minutesRequired : '');
    }
    function resetValidation() {
      for (const input of [inputs.title, inputs.minutes]) {
        input.removeAttribute('aria-invalid');
        input.setCustomValidity('');
      }
    }
    inputs.title.addEventListener('invalid', () => {
      inputs.title.setAttribute('aria-invalid', 'true');
      say(titleProblem() || inputs.title.validationMessage || titleRequired);
    });
    inputs.minutes.addEventListener('invalid', () => {
      inputs.minutes.setAttribute('aria-invalid', 'true');
      say(minutesRequired);
    });
    let state = core.create(), editing = false, editorId = null, shownId = null;
    let replacedPlan = false, filePlan = false;
    /* 流程条“上一步”回到本页时恢复上次交接的运行单，避免回退把已排好的节目单退回默认模板。 */
    let resumedFromBack = false;
    if (new URLSearchParams(location.search).get('from')) {
      let resume = '';
      try {
        resume = sessionStorage.getItem('kunyu.meeting-agenda.last-handoff') ||
          sessionStorage.getItem('kunyu.console.agenda') || '';
      } catch (error) { resume = ''; }
      if (resume) {
        try { state = core.create(core.importPlan(resume)); resumedFromBack = true; }
        catch (error) { /* 交接单损坏时保留默认节目单 */ }
      }
    }
    let armed = false, answerEdited = false, lastLog, exportURL = null, revision = 0;
    let batch = null;
    function bumpRevision() {
      if (batch) clearBatch('编辑状态已改变，原节目单未替换，请重新核对。');
      return ++revision;
    }
    const original = id => state.cues.find(c => c.id === id);
    const values = () => Object.fromEntries(fields.map(k => [k,
      k==='titleStyle' && !cards ? edits.get(editorId)?.titleStyle || original(editorId)?.titleStyle || '' : inputs[k].value]));
    const clearAnswer = () => { answer.value = ''; answerEdited = false; };
    const canEdit = () => editing && state.mode !== 'program';
    const locked = cue => cue.minutes === 0 ? '已跳过' : state.interruptedIds.includes(cue.id) ? '已中断' : '';
    const dirty = id => edits.has(id);
    /* 本机未保存的环节修改只存在这个标签页：离开前拦一次（#371）。
       beforeunload 负责关页/刷新等浏览器原生路径；页面内换页先用应用内确认，
       确认离开后放行，避免同一个离开动作弹两次。 */
    let leaving = false;
    const unsavedLeaveText = () => compactDesk?'还有未保存的修改，离开后会丢失。请先点「保存并返回」。':
      '编排模式还有未保存的环节修改，离开后会丢失。请先点「保存环节修改」，或导出节目单备份。';
    window.addEventListener('beforeunload', event => {
      if (leaving || !edits.size) return;
      event.preventDefault();
      event.returnValue = unsavedLeaveText();
    });
    document.addEventListener('click', event => {
      if (leaving || !edits.size || event.defaultPrevented || event.button !== 0
          || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey
          || typeof globalThis.KunyuDialog?.ask !== 'function') return;
      const link = event.target.closest?.('a[href]');
      if (!link || (link.target && link.target !== '_self')) return;
      let url;
      try { url = new URL(link.href, location.href); } catch (_) { return; }
      // 同页锚点不离开；指向其他页面的链接才需要确认。
      if (url.origin !== location.origin
          || (url.pathname === location.pathname && url.search === location.search)) return;
      // 「去编辑议程」走交接：会校验并确认整份节目单，不算丢弃修改。
      if (link.matches('.kt-flow-next,[data-next-key]')) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      globalThis.KunyuDialog.ask('离开当前页面？', unsavedLeaveText(), '仍要离开').then(ok => {
        if (!ok) return;
        leaving = true;
        location.assign(url.href);
      });
    }, true);
    const cueWord = window.KunyuCueWord?.({get:el,script:inputs.content,notify:say}) ||
      {sync(){},remove(){},clear(){},firstPending(){return null;}};
    function materialStatus(cue) {
      if (!cue || String(cue.minutes).trim()==='' || !Number.isInteger(Number(cue.minutes)) ||
          Number(cue.minutes)<0 || Number(cue.minutes)>180) return '待填时长';
      if (Number(cue.minutes)===0) return '已跳过';
      if (pendingDecks.has(cue.id)) return '文稿转换中';
      if (deckNotes.has(cue.id)) return cue.deck ? '文稿未更新' : '文稿未添加';
      const text=cue.content.trim();
      if(cue.deck)return '文稿 '+cue.deck.pages+' 页'+(text?' · 有台词':'');
      if(text)return '有台词';
      return ({fixed:'待补台词',qa:'待补串词',human:'嘉宾现场',break:'茶歇',buffer:'机动'})[cue.kind];
    }
    const board = id => {
      const kicker = make('p','panel-kicker'), title = make('h4','panel-title'), copy = make('p','panel-copy');
      const surface = make('div','kt-title-card');surface.append(make('strong','kt-title-text'));surface.hidden=true;
      el(id).replaceChildren(kicker,title,surface,copy);
      return (label, name, body, cue) => {
        text(kicker,label); text(title,name); text(copy,body);
        cards?.cue(surface,cue);
        title.hidden = !surface.hidden;
        el(id).classList.toggle('has-title-card', !surface.hidden);
      };
    };
    const previewScreen = board('preview-panel'), programScreen = board('program-panel');
    const qaState = make('p','qa-state'); answer.closest('label').before(qaState);

    // Each pending file belongs to the selected cue of this specific programme.
    // Switching rows is safe; replacing/deleting a programme invalidates old requests.
    const pendingDecks = new Map(), deckNotes = new Map();
    // A reload belongs to this browser tab's current history entry, not to the next
    // meeting opened at the same URL. Never write a draft to the shared rundown.
    const params=new URLSearchParams(location.search);
    const draftKey='kunyu.kickoff.local-draft.v1', draftBadge=el('local-draft-status') || document.querySelector('#plan-tools .tag');
    // Local file previews have no stable site boundary; keep their explicit JSON import/export flow.
    const standalone=window.parent===window && !params.has('desk') && !params.has('embedded')
      && ['http:','https:'].includes(location.protocol);
    let draftTimer=0;
    function draftScope() {
      try {
        const workspace=JSON.parse(sessionStorage.getItem('kunyu.demo.workspace') || 'null');
        return JSON.stringify([location.pathname,params.get('rundown'),params.get('from'),
          workspace?.rundownId,workspace?.meetingWorkspaceKey,sessionStorage.getItem('kunyu.rehearsal.rundown.v1')]);
      } catch (_) { return ''; }
    }
    let boundScope=standalone ? draftScope() : '';
    /* #708 会名本机存储：按「页面路径 + 本标签页」分桶——query/hash 不参与，
       `?from=agenda` 回到同一页取自同一桶；不同标签页互不覆盖。
       rundown 存在时再写一份 rundown 会名键（rehearsal-plan-client 的 TITLES），恢复时以它为准。
       会名不进 {schema,cues}：服务端 plan_sha256 只该由节目单内容变化引起。 */
    const TITLE_DRAFT = 'kunyu.kickoff.meeting-title.v1';
    // #715 同标签页交接/刷新的兜底键，按 rundown 分开，绝不跨场共用。
    const TITLE_SESSION = 'kunyu.meeting-agenda.title.v1.';
    const titleTab = (() => {
      try {
        let tab = sessionStorage.getItem('kunyu.kickoff.tab.v1') || '';
        if (!clientId(tab)) {
          tab = globalThis.crypto?.randomUUID?.() || 'tab-' + Date.now().toString(36) + Math.random().toString(36).slice(2);
          sessionStorage.setItem('kunyu.kickoff.tab.v1', tab);
        }
        return tab;
      } catch (_) { return ''; }
    })();
    const titleScope = () => JSON.stringify([location.pathname, titleTab]);
    // 旧版把完整草稿范围（含 query/from）当分桶键；升级后先读回旧桶，下次输入再写新桶。
    const legacyTitleScope = () => JSON.stringify([draftScope(), titleTab]);
    const titleDrafts = () => {
      try {
        const stored = JSON.parse(localStorage.getItem(TITLE_DRAFT) || 'null');
        return stored && typeof stored === 'object' && !Array.isArray(stored) ? stored : {};
      } catch (_) { return {}; }
    };
    function readStoredTitle() {
      const id = knownRundown();
      if (id) {
        const fromRundown = cleanTitle(globalThis.KunyuRehearsalPlan?.titleFor?.(id) || '');
        if (fromRundown) return fromRundown;
        // localStorage 不可用（隐私/配额）时，同一标签页的交接与刷新靠 rundown 专属的 sessionStorage 键。
        try { return cleanTitle(sessionStorage.getItem(TITLE_SESSION + id) || ''); } catch (_) { return ''; }
      }
      const drafts = titleDrafts();
      return cleanTitle(drafts[titleScope()] || drafts[legacyTitleScope()] || '');
    }
    function writeStoredTitle() {
      const title = cleanTitle(meetingTitle), id = knownRundown();
      let saved = true, sessionSaved = true;
      if (id) {
        if (globalThis.KunyuRehearsalPlan?.setTitle)
          saved = globalThis.KunyuRehearsalPlan.setTitle(id, title) !== false && saved;
        try {
          if (title) sessionStorage.setItem(TITLE_SESSION + id, title);
          else sessionStorage.removeItem(TITLE_SESSION + id);
        } catch (_) { sessionSaved = false; }
      }
      try {
        const drafts = titleDrafts();
        if (title) drafts[titleScope()] = title; else delete drafts[titleScope()];
        const keys = Object.keys(drafts);
        for (const key of keys.slice(0, Math.max(0, keys.length - 8))) delete drafts[key];
        localStorage.setItem(TITLE_DRAFT, JSON.stringify(drafts));
      } catch (_) { saved = false; }
      if (!saved && !titleStoreWarned) {
        titleStoreWarned = true;
        say('会名只保留在当前标签页：浏览器本地存储不可用。');
      }
      return saved || sessionSaved;
    }
    const restoredTitle = readStoredTitle();
    if (restoredTitle) meetingTitle = restoredTitle;
    if (titleInput) {
      if (params.has('desk') && window.parent !== window) titleInput.closest('.plan-title').hidden = true;
      titleInput.addEventListener('input', () => {
        titleTouched = true;
        meetingTitle = String(titleInput.value || '').replace(/[\u0000-\u001f\u007f]/g, '').slice(0, 48);
        paintMeetingTitle(false);
        // 不等失焦/change：刷新常常发生在输入框还有焦点时（#708）。
        clearTimeout(titleTimer);
        titleTimer = setTimeout(() => {
          titleTimer = 0;
          writeStoredTitle();
          if (standalone) storeDraft();
        }, 250);
      });
      titleInput.addEventListener('change', () => {
        titleTouched = true;
        setMeetingTitle(titleInput.value);
        const hadRundown = !!knownRundown();
        persistMeetingTitle(true);
        if (standalone) {
          // 首次改名会给这场会分配 rundown，草稿范围随之变化：先重新绑定再存草稿。
          if (!hadRundown && knownRundown()) boundScope = draftScope();
          storeDraft();
        }
      });
    }
    // 与草稿一起持久化本场「模拟上屏」与彩排记录，刷新后恢复并给提示（#215）。
    // 问答草稿/已批准的答案不进本机存储：刷新后必须重新走一遍放行，避免旧答案被复用。
    function runtimeSnapshot() {
      return {mode:state.mode,programId:state.programId,previewId:state.previewId,editing,
        interruptedIds:[...state.interruptedIds],eventLog:state.eventLog.slice(-30)};
    }
    function restoredRuntime(saved, cues) {
      if(!saved || typeof saved!=='object' || !['idle','program','takeover'].includes(saved.mode))return null;
      const ids=new Set(cues.map(c=>c.id));
      if(saved.mode==='program'&&!ids.has(saved.programId))return null;
      const eventLog=Array.isArray(saved.eventLog)
        ? saved.eventLog.filter(e=>e&&Number.isSafeInteger(e.seq)&&typeof e.message==='string').slice(-30) : [];
      return {mode:saved.mode,programId:ids.has(saved.programId)?saved.programId:null,
        previewId:ids.has(saved.previewId)?saved.previewId:null,editing:typeof saved.editing==='boolean'?saved.editing:true,
        interruptedIds:Array.isArray(saved.interruptedIds)?saved.interruptedIds.filter(id=>ids.has(id)):[],
        eventLog};
    }
    // 只有真的在上屏/有预览项时才算「恢复了彩排状态」；纯编辑草稿仍按草稿文案。
    const stageRestored=runtime=>!!(runtime&&(runtime.mode!=='idle'||runtime.programId||runtime.previewId));
    function storeDraft() {
      clearTimeout(draftTimer); draftTimer=0;
      if(!standalone)return;
      if(!boundScope || draftScope()!==boundScope) {
        text(draftBadge,'本机草稿未保存，请导出备份');return;
      }
      try {
        let entry=history.state?.[draftKey];
        if(!entry) {
          entry=crypto.randomUUID?.() || Date.now().toString(36)+Math.random().toString(36);
          history.replaceState({...history.state,[draftKey]:entry},'');
        }
        const unresolved=[...new Set([...pendingDecks.keys(),...deckNotes.keys()])];
        sessionStorage.setItem(draftKey,JSON.stringify({entry,scope:boundScope,editorId,title:meetingTitle,
          plan:core.exportPlan(state.cues),edits:[...edits],unresolved,filePlan,runtime:runtimeSnapshot()}));
        text(draftBadge,'本机草稿 · 刷新可恢复');
        return true;
      } catch (_) {
        // Never resurrect a superseded draft after a quota failure.
        try {sessionStorage.removeItem(draftKey);} catch (_) {}
        text(draftBadge,'本机草稿未保存，请导出备份');
      }
    }
    function flushDraft() {
      if(titleTimer) {clearTimeout(titleTimer);titleTimer=0;writeStoredTitle();}
      if(draftTimer || pendingDecks.size) storeDraft();
    }
    function restoreDraft() {
      if(!boundScope)return;
      try {
        const entry=history.state?.[draftKey];
        if(!entry)return;
        const cached=JSON.parse(sessionStorage.getItem(draftKey) || 'null');
        if(!cached || cached.entry!==entry || cached.scope!==boundScope)return;
        const next=core.create(core.importPlan(cached.plan)), ids=new Set(next.cues.map(c=>c.id));
        // Uncommitted form values may contain incomplete text or a blank duration.
        // Restore them as edits only, without bypassing the normal handoff checks.
        if(!Array.isArray(cached.edits) || cached.edits.length>ids.size || !Array.isArray(cached.unresolved)
            || cached.unresolved.some(id=>!ids.has(id)))throw Error();
        const restored=new Map();
        for(const [id,row] of cached.edits) {
          if(!Object.hasOwn(row,'titleStyle'))row.titleStyle='';
          if(!Object.hasOwn(core.titleStyles,row.titleStyle))throw Error();
          if(!ids.has(id) || restored.has(id) || !Object.hasOwn(kinds,row.kind) ||
              !fields.every(k=>typeof row[k]==='string' && [...row[k]].length<=
                (fieldLimits[k] ?? (inputs[k].maxLength>0?inputs[k].maxLength:32))))throw Error();
          restored.set(id,Object.fromEntries(fields.map(k=>[k,row[k]])));
        }
        filePlan=cached.filePlan!==false; // Older local drafts carry no reliable origin.
        if (typeof cached.title === 'string') setMeetingTitle(cached.title);
        const runtime=restoredRuntime(cached.runtime,next.cues);
        state=runtime?{...next,...runtime}:next;
        armed=!!(runtime&&runtime.previewId);
        editing=runtime?!!runtime.editing:true; editorId=ids.has(cached.editorId)?cached.editorId:next.cues[0].id;
        for(const [id,row] of restored)edits.set(id,row);
        for(const id of cached.unresolved)deckNotes.set(id,'文稿未确认，请重新选择文件。');
        text(draftBadge,'本机草稿 · 刷新可恢复');
        say(stageRestored(runtime)?'已恢复本场预览状态。'+(cached.unresolved.length?'请重新核对未完成的文稿。':'仅保留在当前标签页。')
          :'已恢复本机草稿。'+(cached.unresolved.length?'请重新核对未完成的文稿。':'仅保留在当前标签页。'));
      } catch (_) {
        say('本机草稿无法读取，请核对节目单或恢复备份。');
      }
    }
    document.addEventListener('visibilitychange',()=>{if(document.hidden)flushDraft();});
    const deckInput = el('cue-deck-file'), deckPick = el('cue-deck-pick'), deckCancel = el('cue-deck-cancel');
    const deckPage = el('cue-deck-page'), deckThumb = el('cue-deck-thumb');
    const deckRoot = new URL('./api/show/decks', location.href);
    function dropUpload(id) {
      const job = pendingDecks.get(id);
      if (job) { pendingDecks.delete(id); job.abort(); }
      deckNotes.delete(id);
    }
    function dropUploads() { cueWord.clear(); for (const id of pendingDecks.keys()) dropUpload(id); deckNotes.clear(); }
    function paintDeck(cue) {
      const deck = cue?.deck, busy = pendingDecks.has(cue?.id);
      el('cue-deck-box').disabled = !canEdit() || !cue;
      text(deckPick, deck ? '更换文稿' : '添加 PPT / PDF'); deckPick.disabled = busy;
      el('cue-deck-remove').hidden = !deck || busy; deckCancel.hidden = !busy;
      text(el('cue-deck-name'),deck ? deck.title + ' · ' + deck.pages + ' 页' : 'PPT、PPTX 或 PDF · 每份最多 32 MB');
      text(el('cue-deck-note'),busy ? '正在上传并转换…' : (deckNotes.get(cue?.id) || ''));
      el('cue-deck-pages').hidden = !deck || deck.pages === 1; deckPage.disabled = busy;
      if (!deck) { deckThumb.hidden=true; deckThumb.removeAttribute('src'); return; }
      if (deckPage.options.length !== deck.pages) {
        deckPage.replaceChildren(...Array.from({length:deck.pages},(_,i)=>new Option(String(i+1),String(i+1))));
      }
      deckPage.value=String(deck.startPage);
      const src=deckRoot.href+'/'+deck.id+'/'+deck.startPage+'.jpg';
      if (deckThumb.src !== src) { deckThumb.hidden=false; deckThumb.src=src; }
    }
    deckThumb.onerror=()=>{
      const d=original(editorId)?.deck;
      if(!d || !deckThumb.src.endsWith('/'+d.id+'/'+d.startPage+'.jpg'))return;
      deckThumb.hidden=true;
      if(!pendingDecks.has(editorId))text(el('cue-deck-note'),'预览未加载，请检查连接或更换文稿。');
    };
    function setCueDeck(id, deck) {
      const next=core.reducer(state,{type:'edit',id,patch:{deck}});
      if(next.problem)throw Error(next.problem);
      state=next;bumpRevision();
    }
    deckPick.onclick=()=>{if(canEdit() && original(editorId) && !pendingDecks.has(editorId))deckInput.click();};
    deckCancel.onclick=()=>{dropUpload(editorId);storeDraft();render();};
    el('cue-deck-remove').onclick=()=>{
      if(!canEdit() || !original(editorId)?.deck)return;
      try{dropUpload(editorId);setCueDeck(editorId,null);storeDraft();render();}catch(err){say(err.message);}
    };
    deckPage.onchange=()=>{
      const d=original(editorId)?.deck;
      if(!canEdit() || !d || pendingDecks.has(editorId))return;
      try{setCueDeck(editorId,{...d,startPage:Number(deckPage.value)});deckNotes.delete(editorId);storeDraft();render();}catch(err){say(err.message);}
    };
    function validateDeckFile(file) {
      if(!/\.(?:pptx?|pdf)$/i.test(file.name))throw Error('请选择 PPT、PPTX 或 PDF。');
      if(!file.size || file.size>32*1024**2)throw Error(file.size?'文稿超过 32 MB，请压缩或拆分。':'文件为空，请重新选择。');
    }
    async function uploadDeck(file,signal) {
      validateDeckFile(file);
      const form=new FormData(),headers={};form.append('file',file);
      try{const token=localStorage.getItem('kunyu_control_token_v1');if(token)headers['X-Control-Token']=token;}catch(_){}
      const res=await fetch(deckRoot,{method:'POST',headers,body:form,signal,redirect:'error'});
      const data=await res.json().catch(()=>null);
      if(!res.ok){
        const preset={401:'没有上传权限，请检查编导控制凭据。',403:'当前入口不允许上传文稿。',413:'文稿过大，请压缩或拆分。',429:'另一份文稿正在转换，请稍后重试。',503:'文稿服务暂不可用。',504:'转换超时，请重试。'};
        throw Error(preset[res.status] || (typeof data?.message==='string' && data.message.slice(0,180)) || '文稿上传失败（'+res.status+'）。');
      }
      if(!/^[0-9a-f]{32}$/.test(data?.id) || typeof data.title!=='string' || !data.title.trim() || !Number.isInteger(data.pages) || data.pages<1 || data.pages>50)
        throw Error('未收到有效文稿，请确认入口和登录状态。');
      return {id:data.id,title:data.title,pages:data.pages,startPage:1};
    }
    deckInput.onchange=async()=>{
      const id=editorId, file=deckInput.files?.[0]; deckInput.value='';
      if(!canEdit() || !file || !original(id) || pendingDecks.has(id))return;
      if(batch)clearBatch('已改为编辑单个环节，请重新核对批量文稿。');
      const job=new AbortController();pendingDecks.set(id,job);
      const stillHere=()=>pendingDecks.get(id)===job && !!original(id);
      deckNotes.delete(id);storeDraft();render();
      try{
        const deck=await uploadDeck(file,job.signal);
        if (stillHere()) setCueDeck(id,deck);
      }catch(err){
        if(stillHere())deckNotes.set(id, (err instanceof TypeError?'网络连接中断，请重新选择文稿。':err.message)+(original(id)?.deck?' 原文稿已保留。':''));
      }finally{
        if(stillHere()){pendingDecks.delete(id);storeDraft();render();}
      }
    };

    function drawList(rows) {
      // Keep existing row buttons in place unless their order actually changed.
      const focused = document.activeElement, wanted = new Set(rows.map(r => r.id));
      for (const [id,n] of nodes) if (!wanted.has(id)) { n.li.remove(); nodes.delete(id); }
      rows.forEach((row, i) => {
        let n = nodes.get(row.id);
        if (!n) {
          const button = make('button','cue-row'); button.type = 'button'; button.dataset.cueId = row.id;
          const number = make('span','cue-number'), name = make('span','cue-name');
          const time = make('span','cue-time'), status = make('span','cue-status');
          button.append(number,name,time,status);
          const li = make('li'); li.append(button);
          n = {li,button,number,name,time,status}; nodes.set(row.id,n);
        }
        if (list.children[i] !== n.li) list.insertBefore(n.li,list.children[i] || null);
        const noPlay = locked(row), selected = editing ? row.id === editorId : armed && row.id === state.previewId;
        const on = row.id === state.programId;
        text(n.number,String(i+1).padStart(2,'0')); text(n.name,row.title);
        text(n.time,clock(row.start) + '–' + clock(row.end) + ' · ' + row.minutes + ' 分钟');
        const label = editing ? [materialStatus({...row,...edits.get(row.id)}),dirty(row.id)?'未保存':''].filter(Boolean).join(' · ')
          : noPlay || (on ? '模拟上屏' : selected ? '待播' : '');
        text(n.status,label); n.button.disabled = !editing && !!noPlay;
        n.button.setAttribute('aria-pressed',String(!!selected));
        n.button.setAttribute('aria-label',[String(i+1),row.title,n.time.textContent,label,editing?'选择编辑':(noPlay?'不可预览':'点选预览')].filter(Boolean).join('，'));
        n.button.dataset.program = String(on);
      });
      if (focused?.matches('button[data-cue-id]') && focused.isConnected && !focused.disabled && document.activeElement !== focused)
        focused.focus({preventScroll:true});
    }

    function controls() {
      const canAnswer = !editing && state.mode === 'program' && original(state.programId)?.kind === 'qa' && !state.qaUsed;
      const saved = !answerEdited && !!answer.value.trim() && answer.value === state.stagedAnswer;
      const verified = saved && answer.value === state.approvedAnswer;
      take.disabled = editing || !armed || !original(state.previewId);
      takeover.disabled = editing || (state.mode !== 'program' && !armed);
      answer.disabled = !canAnswer;
      draft.disabled = !canAnswer || !answer.value.trim() || saved;
      approve.disabled = !canAnswer || !saved || verified; release.disabled = !canAnswer || !verified;
      let status = '先将受控问答环节模拟上屏，才可准备回答。';
      if (state.qaUsed) status = '本场回答名额已使用；不能再次发布。';
      else if (canAnswer) status = verified ? '回答已审核，等待导播手动发布。' : saved ? '草稿已保存，尚未审核。' :
        answer.value ? '有未保存的回答；当前文字不能发布。' : '等待输入回答。';
      text(qaState,status);

      const i = state.cues.findIndex(c => c.id === editorId), selected = canEdit() && i >= 0;
      save.disabled = !selected || !dirty(editorId);
      add.disabled = !canEdit(); remove.disabled = !selected || state.cues.length === 1;
      up.disabled = !selected || i === 0; down.disabled = !selected || i === state.cues.length - 1;
      const removeReason = !selected ? '请先选择要删除的环节。' : state.cues.length === 1 ? '节目单至少保留 1 个环节' : '';
      remove.title = removeReason; remove.setAttribute('aria-description', removeReason);
      editMode.disabled = state.mode === 'program'; editMode.title = editMode.disabled ? '先停止模拟，再修改节目单。' : '';
      importButton.disabled = state.mode === 'program'; useTemplate.disabled = !canEdit();
      exportButton.disabled = !canEdit();
      playMode.setAttribute('aria-pressed',String(!editing)); editMode.setAttribute('aria-pressed',String(editing));
      el('edit-qa-fields').hidden = !selected || inputs.kind.value !== 'qa';
      cards?.edit(inputs.titleStyle,selected && inputs.kind.value!=='fixed' && !original(editorId).deck,inputs.title.value);
    }

    function render() {
      const {rows,total} = core.layout(state.cues), cue = original(editorId);
      const pre = armed && rows.find(c => c.id === state.previewId), on = original(state.programId);
      const questionCue = rows.find(c => c.kind === 'qa' && c.minutes > 0);
      document.body.classList.toggle('is-preparing', editing && standalone);
      operations.hidden = !editing;
      el('plan-tools').hidden = !editing; form.closest('section').hidden = !editing;
      take.closest('section').hidden = editing; log.closest('section').hidden = editing;
      qa.hidden = editing || !questionCue;
      text(el('qa-question-text'),questionCue?.question || '未填写主问题。');
      text(el('qa-backup-text'),questionCue?.backupQuestion || '未填写备用问题。');
      text(document.querySelector('.rundown-hint'),editing?'点选要编辑的环节。时间从开场起算。':'时间从开场起算。点选只预览，不上屏。');
      drawList(rows); text(el('total-duration'),total+' 分钟');
      if (!identity.hidden) text(identity,'本场节目单 · ' + rows.length + ' 个环节');
      if (pre) previewScreen(kinds[pre.kind] + ' · ' + clock(pre.start)+'–'+clock(pre.end),pre.title,
        [pre.topic && '议题：' + pre.topic, pre.content || '此环节没有预设主持词。'].filter(Boolean).join('\n'),pre);
      else previewScreen('待播预览','尚未选定环节','在节目单中点选环节，核对台本后再确认上屏。');
      el('program-panel').dataset.mode = state.mode;
      el('preview-panel').dataset.mode = state.mode;
      if (state.mode === 'takeover') programScreen('模拟已停止','真人接管','要恢复预览，请重新选择一个环节预览，再确认上屏。');
      else if (state.mode !== 'program' || !on) programScreen('尚未上屏','等待开场','预览和编辑台本都不会影响这里。');
      else if (on.kind === 'qa') programScreen('模拟上屏 · 受控问答',on.title,state.releasedAnswer || (state.qaUsed ? '本场问答已结束。':'等待导演放行回答。'),on);
      else programScreen('模拟上屏 · '+kinds[on.kind],on.title,on.content || '此环节无主持词。',on);
      for (const k of fields) {
        inputs[k].disabled = !canEdit() || !cue;
        if (shownId !== editorId) inputs[k].value = cue ? (edits.get(editorId)?.[k] ?? String(cue[k] ?? '')) : '';
      }
      if (shownId !== editorId) resetValidation();
      paintDeck(cue); cueWord.sync(canEdit() && cue ? cue.id : null); shownId = editorId; inputs.minutes.max = '180'; controls();
      if (lastLog !== state.eventLog) {
        lastLog = state.eventLog;
        const lines = lastLog.slice(-30).reverse().map(e => make('li','',String(e.seq).padStart(2,'0')+' · '+e.message));
        log.replaceChildren(...(lines.length ? lines : [make('li','','暂无记录。')]));
      }
    }
    function act(action, after, message) {
      const next = core.reducer(state,action);
      if (next.problem) { say(next.problem); return false; }
      const changed=state.cues!==next.cues && (action.type!=='reset' || edits.size);
      state = next; bumpRevision();
      if (after) after();
      const failed=standalone && !storeDraft();
      render(); say(failed?'修改仅在当前页面生效，刷新前请导出备份。':message || state.eventLog.at(-1)?.message || '已重置预览。');
      return true;
    }
    async function askForPlan(title, detail, action) {
      const ticket=revision;
      if (!await KunyuDialog.ask(title,detail,action)) return false;
      if (ticket!==revision) { say('节目单已更新，请核对后再操作。'); return false; }
      return true;
    }
    async function setMode(toEdit) {
      if (!toEdit && batch) { say('请先完成或取消文稿归属核对。'); revealBatch(); return; }
      if (!toEdit && cueWord.firstPending()) { say('请先采用或取消导入的 Word 台词。'); return; }
      if (!toEdit && pendingDecks.size) { say('文稿正在转换，请稍候或取消上传。'); return; }
      if (toEdit === editing || state.mode === 'program') return;
      if (!toEdit && edits.size && !await askForPlan('放弃修改并进入播出？','还有未保存的环节修改。','放弃并进入')) return;
      const pre = armed ? state.previewId : null;
      editing = toEdit; armed = false; bumpRevision(); edits.clear(); editorId = editing ? (pre || state.cues[0]?.id) : null; shownId = null;
      if(standalone)storeDraft();
      render(); say(editing?'编排模式。选择一个环节修改，或使用模板开始。':'模拟播出。请重新点选环节预览，再确认上屏。');
    }
    playMode.addEventListener('click',()=>setMode(false)); editMode.addEventListener('click',()=>setMode(true));
    list.addEventListener('click',e => {
      const button = e.target.closest('button[data-cue-id]'); if (!button || button.disabled || !list.contains(button)) return;
      const id = button.dataset.cueId;
      if (canEdit()) {
        editorId=id;bumpRevision();render();
        say(dirty(id)?'已恢复此环节尚未保存的修改。':'已选择：'+original(id).title);
        if(embeddedDesk&&matchMedia('(max-width:700px)').matches)
          form.scrollIntoView({block:'start',behavior:'auto'});
      }
      else act({type:'preview',id},()=>{armed=true;});
    });
    form.addEventListener('input',e => {
      if (!Object.values(inputs).includes(e.target)) return;
      const cue = original(editorId); if (!canEdit() || !cue) return;
      if (e.target === inputs.title) { inputs.title.removeAttribute('aria-invalid'); syncTitleValidity(); }
      else if (e.target === inputs.minutes) { inputs.minutes.removeAttribute('aria-invalid'); syncMinutesValidity(); }
      const current = values(); bumpRevision();
      if (fields.some(k => current[k] !== String(cue[k] ?? ''))) edits.set(editorId,current);
      else edits.delete(editorId);
      if(standalone) {
        // Establish the history marker now. During pagehide a reload already has
        // the old entry, even if the very first keystroke was less than 300ms ago.
        if(!history.state?.[draftKey]) storeDraft();
        else {clearTimeout(draftTimer);draftTimer=setTimeout(storeDraft,300);}
      }
      drawList(core.layout(state.cues).rows); controls();
      if(compactDesk&&!firstCompactChange){firstCompactChange=true;parent.postMessage({type:'agenda:changed'},location.origin);}
      say(dirty(editorId)?'当前环节有未保存的修改。':'编辑内容与已保存的节目单一致。');
    });
    form.addEventListener('submit',e => {
      e.preventDefault(); if(compactDesk)return;
      if (save.disabled || !canEdit()) return;
      syncTitleValidity(); syncMinutesValidity();
      if (!inputs.title.reportValidity()) { inputs.title.focus(); return; }
      if (!inputs.minutes.reportValidity()) { inputs.minutes.focus(); return; }
      const patch = values(); patch.minutes = inputs.minutes.valueAsNumber;
      act({type:'edit',id:editorId,patch},()=>{edits.delete(editorId); shownId=null;armed=false;},
        patch.minutes === 0 ? '已保存为 0 分钟，播出时会跳过。':'已保存修改，节目单和时间已更新。');
      // Mirror the actual result, including quota errors. The existing live region announces it once.
      if (saveFeedback) saveFeedback.textContent = notice.textContent;
    });
    add.addEventListener('click',() => {
      if (!canEdit()) return;
      const before = new Set(state.cues.map(c => c.id));
      act({type:'add',...(editorId?{afterId:editorId}:{})},()=>{
        editorId=state.cues.find(c=>!before.has(c.id)).id; armed=false;
      },'已新增环节。填写名称、时长和主持词后保存。');
      if (!save.disabled || original(editorId)) inputs.title.focus();
    });
    function move(direction) {
      if (canEdit() && editorId) act({type:'move',id:editorId,direction},()=>{armed=false;},'已调整环节顺序和时间。');
    }
    up.addEventListener('click',()=>move(-1)); down.addEventListener('click',()=>move(1));
    remove.addEventListener('click',async () => {
      if (!canEdit() || remove.disabled || !await askForPlan('删除环节？','「'+original(editorId).title+'」及其未保存的修改都会移除。','删除环节')) return;
      act({type:'remove',id:editorId},()=>{dropUpload(editorId);cueWord.remove(editorId);edits.delete(editorId);editorId=null;armed=false;},'已移除这个环节。');
    });

    // Validate the proposed state in memory before prompting. Cancel/errors cannot reset the old session.
    function proposedPlan(cues) {
      const candidate = core.reducer(core.reducer(state,{type:'reset'}),{type:'loadPlan',cues});
      if (candidate.problem) throw Error(candidate.problem);
      return candidate;
    }
    const confirmReplace = (source, uploads=0) => askForPlan('使用'+source+'开始新的编排？',
      (uploads?'将上传 '+uploads+' 份文稿。':'')+'将替换当前节目单，并清空未保存修改、问答和操作记录。','替换节目单');
    function installPlan(candidate, source, imported=false) {
      filePlan = imported;
      dropUploads(); state=candidate; replacedPlan=true; bumpRevision(); edits.clear();
      editorId=editing ? state.cues[0]?.id : null; shownId=undefined; armed=false; clearAnswer();
      storeDraft(); render(); say('已打开'+source+'。'+(editing?'可直接编辑首个环节。':'先点选预览，再确认上屏。'));
      if (editing && standalone) {
        list.scrollTop=0;
        inputs.title.scrollIntoView({block:'nearest'});
      }
    }
    async function replacePlan(cues, source, imported=false) {
      if (state.mode === 'program') { say('请先停止模拟，再替换节目单。'); return; }
      try {
        const candidate = proposedPlan(cues);
        if (await confirmReplace(source || '服务端节目单')) installPlan(candidate,source || '服务端节目单',imported || !source);
      } catch (error) { say('未替换节目单：'+error.message); }
    }
    const source=el('source-lines'), parseAI=el('source-ai'), build=el('source-build');
    const sourceStatus=el('source-status'), review=el('source-review'), parser=window.KunyuRundownSource;
    const fileBatch=el('source-decks'), panel=el('material-review'), assignments=el('material-assignments'),
      applyBatch=el('material-apply'), batchHint=el('material-hint');
    let aiRequest=null, aiDraft=null;
    function buildLabel() {
      build.textContent=fileBatch?.files?.length ? '预览环节与文稿' : aiDraft ? '使用核对后的 AI 草稿' : '按原文生成环节';
    }
    function clearBatch(message) {
      if (!batch) return;
      const previous=batch; batch=null; previous.job?.abort();
      assignments.replaceChildren(); panel.hidden=true; build.hidden=false;
      if (!aiDraft) review.replaceChildren();
      if (message) sourceStatus.textContent=message;
    }
    function revealBatch() {
      for(let node=panel.parentElement;node;node=node.parentElement) {
        if(node.tagName==='DETAILS') node.open=true;
      }
      panel.scrollIntoView({block:'nearest'});
    }
    el('cue-word-file')?.addEventListener('change',()=>{
      if(batch)clearBatch('正在编辑单个环节台词，请重新核对批量文稿。');
    });
    const normalizedTitle = value => value.normalize('NFKC').trim().replace(/\s+/gu,' ').toLowerCase();
    function validateAssignments(b) {
      const values=b.selects.map(select=>select.value), chosen=values.filter(v=>v!=='' && v!=='skip');
      const valid=values.every(v=>v==='skip' || (/^\d+$/.test(v) && Number(v)<b.cues.length))
        && new Set(chosen).size===chosen.length;
      applyBatch.disabled=!!b.job || !valid;
      batchHint.textContent=!valid ? '每份文稿请选择不同的环节，或选「本次不用」。' :
        chosen.length ? '将上传 '+chosen.length+' 份文稿。全部成功后才替换当前节目单。' : '本次不上传文稿。';
      return valid;
    }
    function reviewBatch(files,cues,label) {
      if (pendingDecks.size || cueWord.firstPending()) throw Error('请先完成或取消当前环节的资料导入。');
      if (files.length>8 || files.reduce((n,f)=>n+f.size,0)>128*1024**2)
        throw Error('每次最多 8 份演示文稿，总计不超过 128 MB。');
      files.forEach(validateDeckFile); proposedPlan(cues);
      clearBatch();
      const b=batch={cues,files,label,revision,raw:source.value,selects:[],uploaded:new Map(),job:null};
      const names=files.map(f=>normalizedTitle(f.name.replace(/\.(pptx?|pdf)$/i,''))),
        titles=cues.map(c=>normalizedTitle(c.title));
      review.replaceChildren(...cues.map(c=>{
        const row=make('li','',c.title+' · '+(c.minutes?c.minutes+' 分钟':'0 分钟，不上屏')+(c.owner?' · '+c.owner:''));
        if(c.content) row.append(make('p','',c.content)); return row;
      }));
      files.forEach((file,i)=>{
        const row=make('label'), select=make('select'), key=names[i];
        row.append(make('span','',file.name),select); assignments.append(row);
        select.add(new Option('选择环节…','')); select.add(new Option('本次不用','skip'));
        cues.forEach((c,k)=>select.add(new Option((k+1)+'. '+c.title,String(k))));
        const k=titles.indexOf(key);
        if(key && k!==-1 && titles.lastIndexOf(key)===k && names.indexOf(key)===names.lastIndexOf(key)) select.value=String(k);
        b.selects.push(select); select.onchange=()=>{if(batch===b)validateAssignments(b);};
      });
      sourceStatus.textContent='已预览 '+cues.length+' 个环节，尚未上传或替换。';
      panel.hidden=false; build.hidden=true; validateAssignments(b); b.selects[0]?.focus();
    }
    fileBatch?.addEventListener('change',()=>{clearBatch('文稿已更改，请重新核对。');buildLabel();});
    el('material-cancel')?.addEventListener('click',()=>clearBatch('已取消，原节目单未改变。'));
    applyBatch?.addEventListener('click',async()=>{
      const b=batch;
      if(!b || b.job || !canEdit() || source.readOnly || b.revision!==revision || b.raw!==source.value
        || pendingDecks.size || cueWord.firstPending() || !validateAssignments(b) || !await confirmReplace(b.label,b.selects.filter(s=>s.value!=='skip').length)) return;
      if(batch!==b || b.job || !canEdit() || b.raw!==source.value || !validateAssignments(b))return;
      const job=b.job=new AbortController(), active=()=>batch===b && !job.signal.aborted && canEdit() && revision===b.revision && source.value===b.raw;
      const targets=b.selects.map(s=>s.value), result=b.cues.map(c=>({...c}));
      applyBatch.disabled=true; b.selects.forEach(s=>{s.disabled=true;});
      try {
        for(let i=0;i<b.files.length;i++) {
          if(!active())return;
          if(targets[i]==='skip') continue;
          const f=b.files[i]; sourceStatus.textContent='正在准备：'+f.name;
          let deck=b.uploaded.get(f);
          if(!deck) {
            deck=await uploadDeck(f,job.signal); if(!active())return;
            core.updateCue(result[Number(targets[i])],{deck}); // Validate metadata before caching it for retries.
            b.uploaded.set(f,deck);
          }
          result[Number(targets[i])].deck=deck;
        }
        const candidate=proposedPlan(result);
        if(!active()) return;
        b.job=null; clearBatch(); installPlan(candidate,b.label);
        fileBatch.value=''; clearAi();
        sourceStatus.textContent='已生成可编辑的节目单。选择环节可调整文稿起始页、时长和台词。';
        say(sourceStatus.textContent);
      } catch(error) {
        if(active()) {sourceStatus.textContent=(error.message || '文稿转换失败。')+' 原节目单未变；核对后可重试。';say(sourceStatus.textContent);}
      } finally {
        if(batch===b) {b.job=null; b.selects.forEach(s=>{s.disabled=false;});validateAssignments(b);}
      }
    });
    function clearAi() {
      clearBatch('资料已变更，原节目单未变，请重新核对。'); aiRequest?.abort(); aiRequest=null; aiDraft=null; parseAI.disabled=false; review.replaceChildren();
      buildLabel();
    }
    source.addEventListener('input',clearAi);
    parseAI.addEventListener('click',async()=>{
      if(!canEdit() || source.readOnly) return;
      const raw=source.value, ticket=revision;
      clearAi();
      if(!raw.trim() || [...raw].length>6000) {sourceStatus.textContent='每次可解析 1–6000 字，请先核对原文。';return;}
      const current=aiRequest=new AbortController(); parseAI.disabled=true;
      sourceStatus.textContent='正在用本机 AI 整理，原节目单不变。';
      const deadline=setTimeout(()=>current.abort(),35000);
      let message='本机 AI 暂不可用，可重试或按原文生成。';
      try {
        const headers={'Content-Type':'application/json'};
        try {const token=localStorage.getItem('kunyu_control_token_v1');if(token)headers['X-Control-Token']=token;} catch {}
        const res=await fetch(new URL('api/programme/rundown-draft',location.href),{method:'POST',
          headers,credentials:'same-origin',mode:'same-origin',redirect:'error',signal:current.signal,body:JSON.stringify({source:raw})});
        if(current!==aiRequest || source.value!==raw || revision!==ticket || !canEdit()) return;
        if(res.status!==200) {
          sourceStatus.textContent=({
            401:'请先在编导台授权，或按原文生成。',403:'请从已授权的编导台入口重试，或按原文生成。',
            422:'AI 未能核对环节，请检查原文或按原文生成。',429:'AI 正忙，请稍后重试或按原文生成。'
          })[res.status]||message;
          return;
        }
        message='未收到有效的环节草稿，请重试或按原文生成。';
        if(res.headers.get('content-type')?.split(';')[0].trim().toLowerCase()!=='application/json') {
          sourceStatus.textContent=message;return;
        }
        const body=await res.json();
        if(current!==aiRequest || source.value!==raw || revision!==ticket || !canEdit()) return;
        if(current.signal.aborted) throw Error();
        if(!Array.isArray(body?.rows) || Object.keys(body).length!==1 || !body.rows.length || body.rows.length>64 ||
            !body.rows.every(row=>row && Object.keys(row).length===4 &&
              ['title','time','owner','script'].every(k=>typeof row[k]==='string') && row.title.trim())) {
          sourceStatus.textContent=message;return;
        }
        const cues=parser.toCues(body.rows,core);
        aiDraft={cues,raw,ticket};
        for(let i=0;i<cues.length;i++){
          const c=cues[i], row=make('li','',c.title+' · '+(body.rows[i].time ? c.minutes+' 分钟':'待填时长')+(c.owner?' · '+c.owner:''));
          if(c.content)row.append(make('p','',c.content));review.append(row);
        }
        sourceStatus.textContent='已整理 '+cues.length+' 个环节。核对后再使用，当前节目单未变。';
        buildLabel();
      } catch {
        if(current===aiRequest) sourceStatus.textContent=current.signal.aborted?'解析超时，请重试或按原文生成。':message;
      } finally {
        clearTimeout(deadline);
        if(current===aiRequest) {aiRequest=null;parseAI.disabled=false;
          if(revision!==ticket)sourceStatus.textContent='编辑状态已改变，请重新解析。';}
      }
    });
    build.addEventListener('click',async()=>{
      if(!canEdit() || source.readOnly) return;
      if(aiRequest) {sourceStatus.textContent='AI 正在解析，原节目单未变。';return;}
      try {
        if(aiDraft && (aiDraft.raw!==source.value || aiDraft.ticket!==revision)) {
          clearAi();sourceStatus.textContent='原文或编辑状态已改变，请重新核对。';return;
        }
        const rows=aiDraft?null:parser.parse(source.value);
        const cues=aiDraft?aiDraft.cues:parser.toCues(rows,core);
        const selected=Array.from(fileBatch?.files || []);
        if(selected.length) {reviewBatch(selected,cues,aiDraft?'核对后的 AI 草稿':'已核对的环节草稿');return;}
        const prior=state;
        await replacePlan(cues,aiDraft?'核对后的 AI 草稿':'已核对的环节草稿');
        if(state!==prior) {
          clearAi(); const empty=cues.filter(c=>!c.minutes).length;
          sourceStatus.textContent='已生成可编辑的节目单。'+(empty?empty+' 个环节为 0 分钟，未补时长会跳过。':'');
          say(sourceStatus.textContent);
        }
      } catch(error) {sourceStatus.textContent=error.message;say('未替换节目单：'+error.message);}
    });
    useTemplate.addEventListener('click',() => {
      if (!canEdit()) return;
      const picked=deskPrograms.find(t=>t.id===pickTemplate.value);
      if (picked) {
        const fromLabel = String(picked.label || '').split('·')[0].trim();
        if (fromLabel && fromLabel !== '从空白开始' && (!meetingTitle || meetingTitle === DEFAULT_MEETING_TITLE))
          setMeetingTitle(fromLabel);
        replacePlan(picked.cues,'「'+picked.label+'」模板');
      }
    });
    importButton.addEventListener('click',()=>{if (state.mode!=='program') fileInput.click();});
    fileInput.addEventListener('change',async() => {
      const file=fileInput.files[0]; fileInput.value='';
      if (!file || state.mode==='program') return;
      const ticket=bumpRevision();
      if (file.size>65536) {say('未打开节目单：文件超过 64 KB。原节目单未改变。');return;}
      try {
        const cues=core.importPlan(await file.text());
        if (ticket!==revision || state.mode==='program') {say('操作状态已改变，本次未打开节目单。');return;}
        replacePlan(cues,'所选节目单',true);
      } catch (error) { if (ticket===revision) say('未打开节目单，原节目单保留：'+error.message); }
    });
    const deskParam = new URLSearchParams(location.search).has('desk');
    const embeddedDesk = window.parent !== window && deskParam;
    const compactDesk=embeddedDesk&&new URLSearchParams(location.search).get('compact')==='1';
    const handoff = el('plan-handoff');
    const toAgenda = el('plan-to-agenda');
    if ((embeddedDesk || deskParam) && toAgenda) toAgenda.hidden = true;
    // Validate the complete outgoing snapshot, including edits on rows the operator has left.
    // Do not mutate the desk: an invalid field or a cancelled handoff leaves all drafts intact.
    function outgoingPlan(forRehearsal=false) {
      if(batch){revealBatch();throw Error('请先完成或取消文稿归属核对。');}
      const pendingWord=cueWord.firstPending();
      if(pendingWord){
        editorId=pendingWord;shownId=null;render();
        throw Error('请先采用或取消「'+original(pendingWord).title+'」的 Word 台词。');
      }
      if(pendingDecks.size)throw Error('文稿正在转换，请稍候或取消上传。');
      const cues = state.cues.map(cue => {
        const draft = edits.get(cue.id);
        if (!draft) return cue;
        const minutes = draft.minutes.trim() ? Number(draft.minutes) : NaN;
        const changed = {...cue, ...draft, minutes};
        try { core.exportPlan([changed]); }
        catch (error) {
          editorId = cue.id; shownId = null; render();
          const invalid = !draft.title.trim() ? inputs.title :
            (!Number.isSafeInteger(minutes) || minutes < 0 || minutes > 180) ? inputs.minutes : inputs.title;
          invalid.focus(); throw new Error('请检查「' + cue.title + '」的' +
            (invalid === inputs.minutes ? '时长（0–180 的整数）。' : '环节名称或内容。'));
        }
        return changed;
      });
      // A draft can be saved even if incomplete. Rehearsal must never silently skip a scripted item.
      if(forRehearsal){
        const enabled=cues.filter(c=>c.minutes>0);
        const missing=enabled.find(c=>['fixed','qa'].includes(c.kind) && !c.deck && !c.content.trim());
        if(!enabled.length || missing){
          const row=missing||cues[0];
          if(state.mode!=='program'){
            editing=true;editorId=row.id;shownId=null;armed=false;render();
            (missing?inputs.content:inputs.minutes).focus();
          }
          throw Error(missing?'请为「'+row.title+'」填写台词或添加演示文稿。':'尚无启用的环节，请先填写时长。');
        }
      }
      return core.exportPlan(cues);
    }
    // A failed upload may belong to a different row. Explain the actual fallback
    // in the existing confirmation, without adding a step to a clean handoff.
    function confirmHandoff(plan, question) {
      const failed=deckNotes.size ? JSON.parse(plan).cues.filter(c=>deckNotes.has(c.id)) : [];
      if(!failed.length) return !question || askForPlan('确认交接节目单？',question,'继续');
      const rows=failed.slice(0,3).map(c=>'「'+c.title+'」'+(c.deck?'沿用原文稿':'无文稿'));
      if(failed.length>3) rows.push('另有 '+(failed.length-3)+' 个环节');
      return askForPlan('部分文稿上传失败，仍要继续？','文稿上传失败：'+rows.join('；')+'。\n'+(question || '仍要保存并返回编导台吗？'),'继续交接');
    }
    async function toAgendaHandoff() {
      try {
        const plan = outgoingPlan(true);
        const risk = titleHandoffRisk();
        if (!await confirmHandoff(plan,'将当前 ' + state.cues.length + ' 个环节及修改带去编辑议程？不会上屏或开播。'
            + (risk ? '\n' + risk : ''))) return false;
        const id = saveRehearsalPlan(plan);
        try { sessionStorage.setItem('kunyu.meeting-agenda.rundown', id); sessionStorage.setItem('kunyu.rehearsal.rundown.v1', id); } catch (_) { /* ignore */ }
        rememberHandoffTitle(plan,['kunyu.meeting-agenda.incoming']);
        if (risk) say(risk);
        if (window.KunyuMeetingFlow) { window.KunyuMeetingFlow.clearHandoff?.(); window.KunyuMeetingFlow.markPlan('kickoff'); }
        // 交接跳转前把挂起的保存发出去；服务端不可达时最多等 700ms，不阻塞进入议程页。
        leaving = true;
        flushThen(() => location.assign('./meeting-agenda.html#handoff'));
        return true;
      } catch (error) {
        say('未进入会议议程：' + error.message);
        return false;
      }
    }
    // The flow header already provides this exact action. Keep the toolbar fallback
    // if the optional flow script is missing; keep the old ID on the active control.
    const flowNext = !deskParam && document.querySelector('.kt-flow-next[data-next-key="agenda"]');
    if (toAgenda && flowNext && window.KunyuMeetingFlow) {
      toAgenda.remove();
      flowNext.id = 'plan-to-agenda';
    } else toAgenda?.addEventListener('click', toAgendaHandoff);
    if (window.KunyuMeetingFlow) window.KunyuMeetingFlow.onNext = toAgendaHandoff;
    const operations = document.querySelector('.cue-tools');
    if (standalone || embeddedDesk) {
      if (embeddedDesk) list.after(operations); else list.before(operations);
      el('tool-cue-title').closest('section').hidden = true;
    }
    let receivedPlan = false, deskBaseline = '', savePending=false,firstCompactChange=false;
    if (embeddedDesk) {
      handoff.textContent = '保存并返回编导台';
      handoff.className = 'take';
      handoff.disabled = true;
      document.body.classList.add('embedded-desk');
      if(compactDesk){handoff.hidden=true;el('edit-form').querySelector('.cue-save').hidden=true;}
      const drawer = el('desk-tools-disclosure');
      drawer.append(el('plan-tools'));
      // In the modal the parent already has a title, close button and the real monitors.
      for (const node of document.querySelectorAll('.mast, .hero, .mode-actions, footer')) node.hidden = true;
      const grid = document.querySelector('.desk-grid');
      grid.hidden = true;
      say('正在读取本场节目单…');
      window.addEventListener('message', function receive(event) {
        if (event.origin !== location.origin || event.source !== parent || event.data?.type !== 'agenda:init') return;
        let incoming;
        try { incoming = core.create(core.importPlan(event.data.plan)); }
        catch (_) { say('本场节目单未载入。请关闭后重新打开。'); return; }
        window.removeEventListener('message', receive);
        state = incoming; receivedPlan = true; deskBaseline = core.exportPlan(state.cues); grid.hidden = false; drawer.hidden = false;
        identity.hidden = false; handoff.disabled = false;
        editorId = state.cues.find(c=>c.id===event.data.selected)?.id || state.cues[0].id; editing = true;
        render(); say('修改不会上屏。');
        if(compactDesk)parent.postMessage({type:'agenda:initialized'},location.origin);
      });
      window.addEventListener('message', event => {
        if(event.origin!==location.origin||event.source!==parent)return;
        if(compactDesk&&event.data?.type==='agenda:request-save'){void finishHandoff();return;}
        if(event.data?.type!=='agenda:query-dirty')return;
        let dirty = true;
        try { dirty = !receivedPlan || edits.size > 0 || core.exportPlan(state.cues) !== deskBaseline; } catch (_) { dirty = true; }
        parent.postMessage({ type: 'agenda:dirty', id: event.data.id, dirty }, location.origin);
      });
      parent.postMessage({type:'agenda:ready'}, location.origin);
    }
    async function finishHandoff(){
      if (embeddedDesk && !receivedPlan || savePending) return;
      savePending=true;
      let sent=false,problem='';
      try {
        const plan = outgoingPlan();
        if (!await confirmHandoff(plan,embeddedDesk ? '' : '将 '+state.cues.length+' 个环节及修改载入编导台？不会接管或开播。')) return;
        sent=true; leaving = !compactDesk;
        if (embeddedDesk) parent.postMessage({type:'agenda:done', plan, replacedPlan, filePlan, selected:editorId}, location.origin);
        else {
          const id = saveRehearsalPlan(plan);
          try { sessionStorage.setItem('kunyu.meeting-agenda.rundown', id); sessionStorage.setItem('kunyu.rehearsal.rundown.v1', id); } catch (_) { /* ignore */ }
          rememberHandoffTitle(plan,['kunyu.console.agenda']);
          if (window.KunyuMeetingFlow) { window.KunyuMeetingFlow.clearHandoff?.(); window.KunyuMeetingFlow.markPlan('kickoff'); }
          flushThen(() => location.assign('./console.html?agenda=loaded#meetingAgenda'));
        }
      } catch (error) { problem=error.message||'请核对节目单。';say('交接未完成，可导出节目单：'+problem); }
      finally{
        savePending=false;
        if(compactDesk&&!sent)parent.postMessage({type:'agenda:save-stopped',problem},location.origin);
      }
    }
    handoff.addEventListener('click',finishHandoff);
    exportButton.addEventListener('click',() => {
      if (!canEdit()) return;
      if(batch){say('请先完成或取消文稿归属核对。');revealBatch();return;}
      if(pendingDecks.size){say('文稿正在转换，请稍候或取消上传。');return;}
      if (edits.size&&!compactDesk) {say('还有未保存的环节。请先保存标有“未保存”的环节，再导出节目单。');return;}
      try {
        const text = compactDesk?outgoingPlan():core.exportPlan(state.cues);
        if(!compactDesk){
          const sameScope=boundScope && draftScope()===boundScope;
          saveRehearsalPlan(text);
          // The first explicit backup can assign a rundown id to this editor.
          if(sameScope)boundScope=draftScope();
          storeDraft();
        }
        const blob=new Blob([text],{type:'application/json;charset=utf-8'});
        if (exportURL) URL.revokeObjectURL(exportURL);
        exportURL=URL.createObjectURL(blob);
        const link=make('a');link.href=exportURL;link.download='鲲语-节目单.json';
        document.body.append(link);link.click();link.remove();
        say(compactDesk?'已导出本机节目单，不会替换已同步版本。':'已生成节目单文件，只含已保存的安排，不含本场问答或操作记录。');
      } catch(error) {say('未能导出节目单：'+error.message);}
    });
    window.addEventListener('pagehide',()=>{flushDraft();clearBatch();aiRequest?.abort();dropUploads();if(exportURL) URL.revokeObjectURL(exportURL);exportURL=null;});
    /* 409 只在本页提示，不自动覆盖：用服务端 = 重新载入服务端当前一份；
       保留本地 = 先 GET 最新 version 再 PUT 一次（用户点击后才做）。 */
    window.addEventListener('kunyu:rehearsal-plan-conflict', event => {
      const detail = event.detail || {};
      const id = clientId(detail.rundownId) ? detail.rundownId : planRundown();
      if (!id || !globalThis.KunyuRehearsalPlan) return;
      globalThis.KunyuRehearsalPlan.showConflict(detail, {
        useServer: async () => {
          const record = await globalThis.KunyuRehearsalPlan.load(id, '');
          if (!record || !record.plan) throw Error('服务端没有可恢复的节目单');
          await replacePlan(core.importPlan(JSON.stringify(record.plan)));
        },
        keepLocal: async () => {
          const result = await globalThis.KunyuRehearsalPlan.overwrite(id, '', JSON.parse(core.exportPlan(state.cues)));
          say('已覆盖服务端（v' + (result.version || '?') + '）');
        },
      });
    });

    take.addEventListener('click',()=>{if (!take.disabled) act({type:'take'},()=>{armed=false;clearAnswer();});});
    takeover.addEventListener('click',()=>{if (!takeover.disabled) act({type:'takeover'},()=>{armed=false;clearAnswer();});});
    answer.addEventListener('input',()=>{answerEdited=true;bumpRevision();controls();});
    draft.addEventListener('click',()=>{if (!draft.disabled) act({type:'draft',answer:answer.value},()=>{answerEdited=false;});});
    approve.addEventListener('click',()=>{if (!approve.disabled) act({type:'approve'});});
    release.addEventListener('click',()=>{if (!release.disabled) act({type:'release'},clearAnswer);});
    reset.addEventListener('click',async()=>{
      if ((state.eventLog.length || edits.size) && !await askForPlan('重新开始这场编排？','保留已保存的节目单，清空本场记录、问答和未保存的修改。','重新开始')) return;
      act({type:'reset'},()=>{editorId=null;edits.clear();armed=false;clearAnswer();},'已重新开始编排，已保存的节目单仍然保留。');
    });
    if(!embeddedDesk && (params.get('edit')==='1' || params.has('from'))){
      editing=true;editorId=state.cues[0].id;say('点选环节，准备文稿和台词。编辑不会上屏。');
    }
    if (resumedFromBack) say('已从会议议程返回，载入上次交接的 ' + state.cues.length + ' 个环节。');
    restoreDraft();
    // 会话草稿里的标题可能比本机会名旧：恢复后以本机存储为准（rundown 键 > 标题草稿）。
    if (!titleTouched) {
      const keptTitle = readStoredTitle();
      if (keptTitle && keptTitle !== meetingTitle) setMeetingTitle(keptTitle);
    }
    paintMeetingTitle();
    // 节目单客户端可能晚于本页启动加载完成：晚到后再补一次，但不覆盖用户正在输入的值。
    planClientReady.then(client => {
      if (!client || titleTouched) return;
      const keptTitle = readStoredTitle();
      if (keptTitle && keptTitle !== meetingTitle) setMeetingTitle(keptTitle);
    });
    render();
    if (standalone && !params.get('meeting_key')) {
      const current = () => JSON.parse(sessionStorage.getItem('kunyu.demo.workspace') || 'null');
      const existing = () => current()?.rundownId || params.get('rundown') || sessionStorage.getItem('kunyu.rehearsal.rundown.v1') || '';
      const hostButton = el('planHostEdit');
      try {
        if (!current()?.meetingWorkspaceKey) window.KunyuRehearsalHost?.mount(hostButton, {
          context(save) {
            if (current()?.meetingWorkspaceKey || state.mode === 'program') throw Error('请先结束模拟播出。');
            if (!save) return {id:existing()};
            const plan = JSON.parse(outgoingPlan());
            const id = planRundown();
            boundScope = draftScope();
            storeDraft();
            return {id, plan};
          },
          saved(name, voice) { hostButton.textContent = name+' · '+voice; say('本场主持人已保存，可带去会议议程。'); }
        });
      } catch { /* Limited storage: keep the original local-only editor. */ }
    }
  }
  if(document.readyState==='loading') document.addEventListener('DOMContentLoaded',start,{once:true});
  else start();
})();
