/* Rehearsal only: no network, audio, stage controls or automatic transitions. */
(() => {
  'use strict';
  function start() {
    const el = id => document.getElementById(id);
    const core = globalThis.KunyuKickoffCore;
    const notice = el('notice'), say = text => { notice.textContent = text; };
    if (!core?.templates) { say('彩排台未加载成功，不能上屏。请重新打开本页。'); return; }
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
    const fields = ['title','minutes','owner','topic','kind','question','backupQuestion','content','backup'];
    const inputs = Object.fromEntries(fields.map(k => [k, el('edit-' + (k === 'backupQuestion' ? 'backup-question' : k))]));
    const identity = el('desk-plan-identity');
    const save = form.querySelector('button[type="submit"]'), edits = new Map(), nodes = new Map();
    for (const [k, max] of Object.entries({title:120,owner:80,topic:500,question:500,backupQuestion:500,content:4000,backup:4000}))
      inputs[k].maxLength = max;
    const deskPrograms = globalThis.KunyuKickoffDeskPrograms?.(core) || core.templates;
    for (const template of deskPrograms) {
      const option = make('option', '', template.label); option.value = template.id; pickTemplate.append(option);
    }
    let state = core.create(), editing = false, editorId = null, shownId = null;
    let replacedPlan = false;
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
    const original = id => state.cues.find(c => c.id === id);
    const values = () => Object.fromEntries(fields.map(k => [k, inputs[k].value]));
    const clearAnswer = () => { answer.value = ''; answerEdited = false; };
    const canEdit = () => editing && state.mode !== 'program';
    const locked = cue => cue.minutes === 0 ? '已跳过' : state.interruptedIds.includes(cue.id) ? '已中断' : '';
    const dirty = id => edits.has(id);
    const board = id => {
      const kicker = make('p','panel-kicker'), title = make('h4','panel-title'), copy = make('p','panel-copy');
      el(id).replaceChildren(kicker,title,copy);
      return (label, name, body) => { text(kicker,label); text(title,name); text(copy,body); };
    };
    const previewScreen = board('preview-panel'), programScreen = board('program-panel');
    const qaState = make('p','qa-state'); answer.closest('label').before(qaState);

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
        const label = (editing && dirty(row.id) ? '未保存' : '') || noPlay || (on ? '模拟上屏' : selected ? (editing ? '选中' : '待播') : '');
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
      editMode.disabled = state.mode === 'program'; editMode.title = editMode.disabled ? '先停止模拟，再修改节目单。' : '';
      importButton.disabled = state.mode === 'program'; useTemplate.disabled = !canEdit();
      exportButton.disabled = !canEdit();
      playMode.setAttribute('aria-pressed',String(!editing)); editMode.setAttribute('aria-pressed',String(editing));
      el('edit-qa-fields').hidden = !selected || inputs.kind.value !== 'qa';
    }

    function render() {
      const {rows,total} = core.layout(state.cues), cue = original(editorId);
      const pre = armed && rows.find(c => c.id === state.previewId), on = original(state.programId);
      const questionCue = rows.find(c => c.kind === 'qa' && c.minutes > 0);
      el('plan-tools').hidden = !editing; form.closest('section').hidden = !editing;
      take.closest('section').hidden = editing; log.closest('section').hidden = editing;
      qa.hidden = editing || !questionCue;
      text(el('qa-question-text'),questionCue?.question || '未填写主问题。');
      text(el('qa-backup-text'),questionCue?.backupQuestion || '未填写备用问题。');
      text(document.querySelector('.rundown-hint'),editing?'点选要编辑的环节。时间从开场起算。':'时间从开场起算。点选只预览，不上屏。');
      drawList(rows); text(el('total-duration'),total+' 分钟');
      if (!identity.hidden) text(identity,'本场节目单 · ' + rows.length + ' 个环节');
      if (pre) previewScreen(kinds[pre.kind] + ' · ' + clock(pre.start)+'–'+clock(pre.end),pre.title,
        [pre.topic && '议题：' + pre.topic, pre.content || '此环节没有预设主持词。'].filter(Boolean).join('\n'));
      else previewScreen('待播预览','尚未选定环节','在节目单中点选环节，核对台本后再确认上屏。');
      el('program-panel').dataset.mode = state.mode;
      if (state.mode === 'takeover') programScreen('模拟已停止','真人接管','要恢复彩排，请重新选择一个环节预览，再确认上屏。');
      else if (state.mode !== 'program' || !on) programScreen('尚未上屏','等待开场','预览和编辑台本都不会影响这里。');
      else if (on.kind === 'qa') programScreen('模拟上屏 · 受控问答',on.title,state.releasedAnswer || (state.qaUsed ? '本场问答已结束。':'等待导演放行回答。'));
      else programScreen('模拟上屏 · '+kinds[on.kind],on.title,on.content || '此环节无主持词。');
      for (const k of fields) {
        inputs[k].disabled = !canEdit() || !cue;
        if (shownId !== editorId) inputs[k].value = cue ? (edits.get(editorId)?.[k] ?? String(cue[k] ?? '')) : '';
      }
      shownId = editorId; inputs.minutes.max = '180'; controls();
      if (lastLog !== state.eventLog) {
        lastLog = state.eventLog;
        const lines = lastLog.slice(-30).reverse().map(e => make('li','',String(e.seq).padStart(2,'0')+' · '+e.message));
        log.replaceChildren(...(lines.length ? lines : [make('li','','暂无记录。')]));
      }
    }
    function act(action, after, message) {
      const next = core.reducer(state,action);
      if (next.problem) { say(next.problem); return false; }
      state = next; revision++;
      if (after) after();
      render(); say(message || state.eventLog.at(-1)?.message || '已重置彩排。');
      return true;
    }
    function setMode(toEdit) {
      if (toEdit === editing || state.mode === 'program') return;
      if (!toEdit && edits.size && !window.confirm('还有未保存的环节修改。要放弃这些修改并进入播出吗？')) return;
      const pre = armed ? state.previewId : null;
      editing = toEdit; armed = false; revision++; edits.clear(); editorId = editing ? pre : null; shownId = null;
      render(); say(editing?'编排模式。选择一个环节修改，或使用模板开始。':'导播播出模式。请重新点选环节预览，再确认上屏。');
    }
    playMode.addEventListener('click',()=>setMode(false)); editMode.addEventListener('click',()=>setMode(true));
    list.addEventListener('click',e => {
      const button = e.target.closest('button[data-cue-id]'); if (!button || button.disabled || !list.contains(button)) return;
      const id = button.dataset.cueId;
      if (canEdit()) { editorId = id; revision++; render(); say(dirty(id)?'已恢复此环节尚未保存的修改。':'已选择：'+original(id).title); }
      else act({type:'preview',id},()=>{armed=true;});
    });
    form.addEventListener('input',() => {
      const cue = original(editorId); if (!canEdit() || !cue) return;
      const current = values(); revision++;
      if (fields.some(k => current[k] !== String(cue[k] ?? ''))) edits.set(editorId,current);
      else edits.delete(editorId);
      drawList(core.layout(state.cues).rows); controls();
      say(dirty(editorId)?'当前环节有未保存的修改。':'编辑内容与已保存的节目单一致。');
    });
    form.addEventListener('submit',e => {
      e.preventDefault(); if (save.disabled || !canEdit() || !form.reportValidity()) return;
      const patch = values(); patch.minutes = inputs.minutes.valueAsNumber;
      if (!act({type:'edit',id:editorId,patch},()=>{edits.delete(editorId); shownId=null;armed=false;},
        patch.minutes === 0 ? '已保存为 0 分钟，播出时会跳过。':'已保存修改，节目单和时间已更新。')) return;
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
    remove.addEventListener('click',() => {
      if (!canEdit() || remove.disabled || !window.confirm('删除「'+original(editorId).title+'」吗？此环节及其未保存的修改都会移除。')) return;
      act({type:'remove',id:editorId},()=>{edits.delete(editorId);editorId=null;armed=false;},'已移除这个环节。');
    });

    // Validate the proposed state in memory before prompting. Cancel/errors cannot reset the old session.
    function replacePlan(cues, source) {
      if (state.mode === 'program') { say('请先停止模拟，再替换节目单。'); return; }
      let candidate;
      try { candidate = core.reducer(core.reducer(state,{type:'reset'}),{type:'loadPlan',cues}); }
      catch (error) { say('未替换节目单：'+error.message); return; }
      if (candidate.problem) { say('未替换节目单：'+candidate.problem); return; }
      if (!window.confirm('使用'+source+'开始新彩排？将替换当前节目单，并清空未保存修改、问答和操作记录。')) return;
      state=candidate; replacedPlan=true; revision++; edits.clear(); editorId=null; shownId=null; armed=false; clearAnswer();
      render(); say('已打开'+source+'。'+(editing?'选择一个环节开始编排。':'先点选预览，再确认上屏。'));
    }
    el('source-build').addEventListener('click', () => {
      if (!canEdit()) return;
      const titles = el('source-lines').value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
      if (!titles.length || titles.length>64 || titles.some(t=>t.length>120)) {
        say('请填写 1–64 个环节，每行一个名称，最多 120 字。'); return;
      }
      const blank=core.templates.find(t=>t.id==='blank').cues[0];
      const batch=Date.now().toString(36);
      replacePlan(titles.map((title,i)=>({...blank,id:'item-'+batch+'-'+i,title,minutes:0})), '已核对的环节草稿');
    });
    useTemplate.addEventListener('click',() => {
      if (!canEdit()) return;
      const picked=deskPrograms.find(t=>t.id===pickTemplate.value);
      if (picked) replacePlan(picked.cues,'「'+picked.label+'」模板');
    });
    importButton.addEventListener('click',()=>{if (state.mode!=='program') fileInput.click();});
    fileInput.addEventListener('change',async() => {
      const file=fileInput.files[0]; fileInput.value='';
      if (!file || state.mode==='program') return;
      const ticket=++revision;
      if (file.size>65536) {say('未打开节目单：文件超过 64 KB。原节目单未改变。');return;}
      try {
        const cues=core.importPlan(await file.text());
        if (ticket!==revision || state.mode==='program') {say('操作状态已改变，本次未打开节目单。');return;}
        replacePlan(cues,'所选节目单');
      } catch (error) { if (ticket===revision) say('未打开节目单，原节目单保留：'+error.message); }
    });
    const deskParam = new URLSearchParams(location.search).has('desk');
    const embeddedDesk = window.parent !== window && deskParam;
    const handoff = el('plan-handoff');
    const toAgenda = el('plan-to-agenda');
    if ((embeddedDesk || deskParam) && toAgenda) toAgenda.hidden = true;
    // Validate the complete outgoing snapshot, including edits on rows the operator has left.
    // Do not mutate the desk: an invalid field or a cancelled handoff leaves all drafts intact.
    function outgoingPlan() {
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
      return core.exportPlan(cues);
    }
    function toAgendaHandoff() {
      try {
        const plan = outgoingPlan();
        if (!confirm('将当前 ' + state.cues.length + ' 个环节及修改带去彩排？不会上屏或开播。')) return false;
        sessionStorage.setItem('kunyu.meeting-agenda.incoming', plan);
        if (window.KunyuMeetingFlow) window.KunyuMeetingFlow.markPlan('kickoff');
        location.assign('./meeting-agenda.html#handoff');
        return true;
      } catch (error) {
        say('交接未完成，可导出节目单：' + error.message);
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
    let receivedPlan = false;
    if (embeddedDesk) {
      handoff.textContent = '保存并返回编导台';
      handoff.className = 'take';
      handoff.disabled = true;
      document.body.classList.add('embedded-desk');
      const drawer = el('desk-tools-disclosure');
      drawer.append(el('plan-tools'));
      const operations = document.querySelector('.cue-tools');
      list.after(operations);
      el('tool-cue-title').closest('section').hidden = true;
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
        state = incoming; receivedPlan = true; grid.hidden = false; drawer.hidden = false;
        identity.hidden = false; handoff.disabled = false;
        editorId = state.cues.find(c=>c.id===event.data.selected)?.id || state.cues[0].id; editing = true;
        render(); say('修改不会上屏。');
      });
      parent.postMessage({type:'agenda:ready'}, location.origin);
    }
    handoff.addEventListener('click', () => {
      if (embeddedDesk && !receivedPlan) return;
      try {
        const plan = outgoingPlan();
        if (embeddedDesk) parent.postMessage({type:'agenda:done', plan, replacedPlan, selected:editorId}, location.origin);
        else {
          if (!confirm('将 '+state.cues.length+' 个环节及修改载入编导台？不会接管或开播。')) return;
          sessionStorage.setItem('kunyu.console.agenda', plan);
          if (window.KunyuMeetingFlow) window.KunyuMeetingFlow.markPlan('kickoff');
          location.assign('./console.html?agenda=loaded#meetingAgenda');
        }
      } catch (error) { say('交接未完成，可导出节目单：'+error.message); }
    });
    exportButton.addEventListener('click',() => {
      if (!canEdit()) return;
      if (edits.size) {say('还有未保存的环节。请先保存标有“未保存”的环节，再导出节目单。');return;}
      try {
        const blob=new Blob([core.exportPlan(state.cues)],{type:'application/json;charset=utf-8'});
        if (exportURL) URL.revokeObjectURL(exportURL);
        exportURL=URL.createObjectURL(blob);
        const link=make('a');link.href=exportURL;link.download='鲲语-节目单.json';
        document.body.append(link);link.click();link.remove();
        say('已生成节目单文件，只含已保存的安排，不含本场问答或操作记录。');
      } catch(error) {say('未能导出节目单：'+error.message);}
    });
    window.addEventListener('pagehide',()=>{if(exportURL) URL.revokeObjectURL(exportURL);exportURL=null;});

    take.addEventListener('click',()=>{if (!take.disabled) act({type:'take'},()=>{armed=false;clearAnswer();});});
    takeover.addEventListener('click',()=>{if (!takeover.disabled) act({type:'takeover'},()=>{armed=false;clearAnswer();});});
    answer.addEventListener('input',()=>{answerEdited=true;revision++;controls();});
    draft.addEventListener('click',()=>{if (!draft.disabled) act({type:'draft',answer:answer.value},()=>{answerEdited=false;});});
    approve.addEventListener('click',()=>{if (!approve.disabled) act({type:'approve'});});
    release.addEventListener('click',()=>{if (!release.disabled) act({type:'release'},clearAnswer);});
    reset.addEventListener('click',()=>{
      if ((state.eventLog.length || edits.size) && !window.confirm('重新开始这场彩排？保留已保存的节目单，清空本场记录、问答和未保存的修改。')) return;
      act({type:'reset'},()=>{editorId=null;edits.clear();armed=false;clearAnswer();},'已重新开始彩排，已保存的节目单仍然保留。');
    });
    render();
    if (resumedFromBack) say('已从议程彩排返回，载入上次交接的 ' + state.cues.length + ' 个环节。');
  }
  if(document.readyState==='loading') document.addEventListener('DOMContentLoaded',start,{once:true});
  else start();
})();
