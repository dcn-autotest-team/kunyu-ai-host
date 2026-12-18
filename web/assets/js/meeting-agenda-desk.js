/* Programme rehearsal: document previews read same-origin page images only; no show commands. */
(function (root) {
  'use strict';
  const kinds = {fixed:'数字人主持', human:'嘉宾发言', break:'茶歇', qa:'受控问答', buffer:'机动'};
  const phaseText = {idle:'未开始',armed:'准备就绪',running:'按议程进行',waiting:'等待人工确认',
    'taken-over':'人工接管',complete:'已结束'};
  const ownKey = 'kunyu.meeting-agenda.saved-plan.v1';
  // One dialog per document. Only this desk may dismiss its own decision on teardown.
  const owner = {};
  function confirmAction(title, detail, label) {
    return root.KunyuDialog?.ask(title, detail, label, {owner}) ?? Promise.resolve(false);
  }

  function mount(host, options = {}) {
    if (!host || !root.KunyuKickoffCore) throw new Error('议程组件未加载。');
    if (host.dataset.meetingAgendaMounted === '1') throw new Error('议程组件已打开。');
    const core = root.KunyuKickoffCore, presets = root.KunyuKickoffDeskPrograms?.(core) || core.templates;
    const def = core.defaultProgramme || presets[0];
    let plan = core.create(options.initialCues || def.cues);
    let chosen = plan.cues[0].id, controller = null, runMode = 'rehearsal', pending = false, serial = 0;
    let snap = {phase:'idle'}, dirty = false, fileVersion = 0, revision = 0, detached = false;
    host.dataset.meetingAgendaMounted = '1'; host.classList.add('meeting-agenda');
    // Only the fixed UI skeleton is HTML. All external strings use textContent or input.value.
    host.innerHTML = `<div class="ma-top"><div><h2>会议议程</h2><span data-v="summary"></span></div>
      <div class="ma-actions"><span class="ma-badge" data-v="mode"></span><button type="button" class="ma-stop" data-a="takeover" hidden>人工接管</button></div></div>
      <div class="ma-grid"><div class="ma-listbox"><h3>环节</h3><ol data-v="list"></ol></div>
      <div class="ma-main" data-v="preview"><div class="ma-preview-head">
        <div class="ma-kicker" data-v="position"></div><h3 class="ma-title" data-v="title" tabindex="-1"></h3>
        <button type="button" data-a="backToCues" hidden>环节列表</button></div>
      <p class="ma-line" data-v="script"></p>
      <div class="kt-title-card" data-v="titleCard" hidden><b></b></div>
      <section class="ma-deck" data-v="deck" aria-label="彩排文稿" hidden>
        <div class="ma-deck-head"><strong data-v="deckTitle"></strong><small>本机预览</small></div>
        <div class="ma-deck-page" data-v="deckPage"></div>
        <div class="ma-deck-nav"><small aria-live="polite" data-v="deckStatus"></small>
          <button type="button" data-a="deckRetry" hidden>重试本页</button>
          <button type="button" data-a="deckPrev" aria-label="文稿上一页">上一页</button>
          <button type="button" data-a="deckNext" aria-label="文稿下一页">下一页</button></div>
      </section><div class="ma-next" data-v="next"></div>
      <div class="ma-actions"><button type="button" class="ma-primary" data-a="start">开始本机彩排</button>
      <button type="button" data-a="auto" hidden>一次播完（不逐项确认）</button>
      <button type="button" data-a="live" hidden>开始正式主持</button>
      <button type="button" class="ma-primary" data-a="continue" hidden>本环节结束，继续</button>
      <button type="button" data-a="stopped" hidden>已核实声音停止</button>
      <button type="button" class="ma-primary" data-a="resume" hidden>交回主持，从下一项继续</button>
      <button type="button" data-a="finish" hidden>结束本轮</button>
      <button type="button" data-a="editor">编排议程</button></div></div></div>
      <p class="ma-note" role="status" aria-live="polite" data-v="notice"></p>
      <dialog class="ma-editor" aria-label="编排会议议程"><form data-v="form">
      <div class="ma-top"><h3>编排议程</h3><button type="button" data-a="close">关闭</button></div>
      <label>当前环节<select data-v="choose"></select></label>
      <div class="ma-actions ma-edit-tools"><button type="button" data-a="add">新增</button><button type="button" data-a="up">上移</button>
      <button type="button" data-a="down">下移</button><button type="button" data-a="remove">删除</button></div>
      <label>环节名称<input data-v="name" maxlength="120" required></label>
      <div class="ma-pair"><label>类型<select data-v="kind"></select></label><label>时长（分钟）<input data-v="minutes" type="number" min="0" max="180" step="1" required></label></div>
      <div class="kt-title-edit" hidden><label>标题卡模板<select data-v="titleStyle"></select></label><div class="kt-title-card" aria-hidden="true"><b></b></div></div>
      <label>负责人<input data-v="owner" maxlength="80"></label>
      <label>主持串词<textarea data-v="content" rows="4" maxlength="4000"></textarea></label>
      <small>文稿请在编导台「编辑节目单」添加。</small><div class="ma-actions"><button type="button" class="ma-primary" data-a="save">保存环节</button></div>
      <details><summary>整场节目单</summary>
      <div class="ma-pair"><label>模板<select data-v="preset"></select></label><button type="button" data-a="template">使用模板</button></div>
      <p data-v="templateNote" role="status" hidden></p>
      <div class="ma-actions"><button type="button" data-a="import">导入节目单</button><button type="button" data-a="export">导出节目单</button>
      <button type="button" data-a="saveLocal">保存到此浏览器</button><button type="button" data-a="loadLocal">读取本机存档</button></div></details>
      <p class="ma-note" role="status" data-v="editorNote"></p></form></dialog>
      <input data-v="file" type="file" accept=".json,application/json" hidden>`;
    const el = (name) => host.querySelector('[data-v="' + name + '"]');
    const bt = (name) => host.querySelector('[data-a="' + name + '"]');
    const why = (name,msg) => {const b=bt(name);b.title=msg;b.setAttribute('aria-description',msg);};
    const editor = host.querySelector('.ma-editor'), form = el('form'), cueName = el('name'), minutes = el('minutes');
    const ask = (...args) => !detached && confirmAction(...args);
    const text = (name, val) => { const e = el(name); if(e.textContent!==val)e.textContent=val; };
    const note = (msg, inEditor=false) => text(inEditor?'editorNote':'notice', msg || '');
    const nameRequired = '环节名称不能为空（不能只有空格）。';
    const nameTooLong = '环节名称不能超过 ' + cueName.maxLength + ' 字符。';
    function syncCueNameValidity() {
      // Check whitespace without normalizing an accepted name.
      const value = cueName.value;
      cueName.setCustomValidity(!value.trim() ? nameRequired : value.length > cueName.maxLength ? nameTooLong : '');
    }
    function clearCueNameError() {
      cueName.removeAttribute('aria-invalid');
      const previous = el('editorNote').textContent;
      if (previous === nameRequired || previous === nameTooLong) note('', true);
    }
    function onCueNameInvalid() {
      cueName.setAttribute('aria-invalid', 'true');
      note(cueName.validationMessage, true);
    }
    const minutesRequired = '时长需在 0–180 分钟之间（整数）。';
    function clearMinutesError() {
      minutes.removeAttribute('aria-invalid');
      if (el('editorNote').textContent === minutesRequired) note('', true);
    }
    function onMinutesInvalid() {
      minutes.setAttribute('aria-invalid', 'true');
      note(minutesRequired, true);
    }
    const cueBy = id => plan.cues.find(c => c.id === id);
    const editable = () => !pending && (!controller || ['idle','complete'].includes(snap.phase));
    const editing = () => editor.open && editable();
    const labelOption = (select,value,label) => { const o=document.createElement('option');o.value=value;o.textContent=label;select.add(o); };
    Object.entries(kinds).forEach(([value,label]) => labelOption(el('kind'),value,label));
    const picker=el('preset'), templates=root.KunyuAgendaTemplates;
    const presetGroup=label=>{const g=document.createElement('optgroup');g.label=label;picker.append(g);return g;};
    const put=(group,id,label)=>{const o=document.createElement('option');o.value=id;o.textContent=label;group.append(o);};
    const builtins=presetGroup('内置示例'), mine=presetGroup('我的模板');
    presets.forEach(p=>put(builtins,p.id,p.label));picker.value=def.id;
    let listEpoch=0, pickEpoch=0;
    function templateNote(message){
      const n=el('templateNote');n.textContent=message;n.hidden=!message;
    }
    async function readSavedTemplates(){
      if(!templates||!options.loadTemplate)return;
      const stamp=++listEpoch, same=()=>!detached&&editing()&&stamp===listEpoch;
      templateNote('正在读取我的模板…');
      try{
        const records=templates.options(await options.loadTemplate());
        if(!same())return;
        const prev=picker.value;mine.replaceChildren();records.forEach(r=>put(mine,r.id,r.label));
        picker.value=Array.from(picker.options).some(o=>o.value===prev)?prev:def.id;
        templateNote(records.length?'':'暂无我的模板，可在编导台另存。');
      }catch(err){
        if(!same())return;
        if(templates.validId(picker.value))picker.value=def.id;
        mine.replaceChildren();templateNote(err.message||'我的模板暂不可用，内置示例仍可使用。');
      }
    }
    async function useSavedTemplate(){
      const id=picker.value, stamp=++pickEpoch, rev=revision, draft=draftEpoch, f=fileVersion, cue=chosen;
      const same=()=>!detached&&editing()&&stamp===pickEpoch&&rev===revision&&draft===draftEpoch&&f===fileVersion&&cue===chosen&&picker.value===id;
      templateNote('正在读取所选模板…');
      try{
        const record=await options.loadTemplate(id);
        if(!same())return;
        const next=templates.toCues(record,id);
        templateNote('');
        await replacePlan(next,same);
      }catch(err){if(same())templateNote(err.message||'未载入模板，原节目单未更改。');}
    }

    const cards = root.KunyuTitleCard;
    cards?.setup(el('titleStyle'));
    function showTitleEdit(){
      cards?.edit(el('titleStyle'),el('kind').value!=='fixed' && !cueBy(chosen)?.deck,el('name').value);
    }
    let deckKey='', deckPage=1, reading=null;
    function showDeck(cue,force=false){
      const d=cue?.deck, panel=el('deck'), surface=el('deckPage');
      if(!d || !/^[0-9a-f]{32}$/.test(d.id)||!Number.isInteger(d.pages)||d.pages<1||d.pages>50){
        deckKey='';reading=null;panel.hidden=true;if(surface.firstChild)surface.replaceChildren();return;
      }
      const start=Number.isInteger(d.startPage)&&d.startPage>=1&&d.startPage<=d.pages?d.startPage:1;
      const key=[cue.id,d.id,d.pages,start].join(':');
      // Existing refresh and playback ticks must not reset a local page turn or refetch the same image.
      if(key!==deckKey){deckKey=key;deckPage=start;force=true;}
      reading=d;panel.hidden=false;text('deckTitle',d.title||'演示文稿');
      if(!force)return;
      const page=deckPage,img=document.createElement('img'),label='第 '+page+' / '+d.pages+' 页';
      img.alt=(d.title||'演示文稿')+' · 第 '+page+' 页';img.hidden=true;
      text('deckStatus',label+' · 加载中');bt('deckRetry').hidden=true;
      bt('deckPrev').disabled=page<=1;bt('deckNext').disabled=page>=d.pages;
      bt('deckPrev').hidden=bt('deckNext').hidden=d.pages===1;
      const stillHere=()=>!detached&&deckKey===key&&deckPage===page&&surface.firstChild===img;
      img.onload=()=>{if(stillHere()){img.hidden=false;text('deckStatus',label);}};
      img.onerror=()=>{if(stillHere()){text('deckStatus',label+' · 未能加载');bt('deckRetry').hidden=false;}};
      surface.replaceChildren(img);
      img.src='./api/show/decks/'+d.id+'/'+page+'.jpg';
    }

    function available() {
      if (!options.createController || !options.liveReady) return false;
      try { const r=options.liveReady(); return r===true || (r && r.ready===true); } catch (_) { return false; }
    }
    // Keep the real row buttons mounted so an incoming status update does not steal keyboard focus.
    const nodes = new Map();
    function render() {
      if(detached)return;
      const phase=snap.phase, locked=!editable(), current=locked?(cueBy(snap.currentId) || plan.cues.find(c=>c.minutes>0)):cueBy(chosen);
      const idx = plan.cues.findIndex(c=>c.id===current?.id);
      const next = plan.cues.slice(Math.max(idx+1,0)).find(c=>c.minutes>0);
      text('summary',plan.cues.length+' 个环节 · '+core.layout(plan.cues).total+' 分钟');
      text('mode',(runMode==='live'&&controller?'正式主持':runMode==='auto'?'一次播完':'本机彩排')+' · '+(phaseText[phase]||'状态未知'));
      text('position',current?(locked?'当前':'预览')+' '+String(idx+1).padStart(2,'0')+' / '+String(plan.cues.length).padStart(2,'0')+' · '+kinds[current.kind]:'无可执行环节');
      text('title',current?.title||'尚无环节');showDeck(current);cards?.cue(el('titleCard'),current);
      text('script',current?.content||'未填写串词，等待人工推进。');
      text('next',next?'下一项：'+next.title:'已到最后一项');
      const list=el('list'),ids=new Set(plan.cues.map(c=>c.id));
      for(const [id,n] of nodes)if(!ids.has(id)){n.remove();nodes.delete(id);}
      plan.cues.forEach((c,j)=>{
        let li=nodes.get(c.id);
        if(!li){li=document.createElement('li');const b=document.createElement('button');b.type='button';b.dataset.cue=c.id;
          const nm=document.createElement('span'), mins=document.createElement('small');b.append(nm,mins);li.append(b);nodes.set(c.id,li);}
        const b=li.firstElementChild;b.firstElementChild.textContent=String(j+1).padStart(2,'0')+'　'+c.title;
        b.lastElementChild.textContent=c.minutes?c.minutes+' 分':'跳过';
        b.disabled=locked; b.setAttribute('aria-pressed',String(c.id===current?.id));
        if(list.children[j]!==li)list.insertBefore(li,list.children[j]||null);
      });
      const display = (name,visible,disabled=false)=>{const b=bt(name);b.hidden=!visible;b.disabled=disabled;};
      const browsing=!locked && host.id==='meetingAgendaDesk' && !document.body.classList.contains('agenda-embedded');
      el('preview').classList.toggle('ma-browsing',browsing);
      display('backToCues',browsing);
      display('start',!locked,!options.createController);display('editor',!locked);
      display('auto',!locked||phase==='waiting',phase!=='waiting'&&!options.createController);
      display('live',!locked && available()); display('takeover',!!controller && ['armed','running','waiting'].includes(phase));
      display('continue',phase==='waiting'); display('stopped',phase==='taken-over'&&['pending','unconfirmed'].includes(snap.stopState));
      display('resume',phase==='taken-over'&&!!snap.canResume); display('finish',phase==='taken-over',snap.stopState==='pending'||snap.stopState==='unconfirmed');
    }
    function chooseEditor(id) {
      chosen=cueBy(id)?id:plan.cues[0].id;
      const c=cueBy(chosen), idx=plan.cues.indexOf(c), picker=el('choose');picker.replaceChildren();
      plan.cues.forEach((x,i)=>labelOption(picker,x.id,(i+1)+'. '+x.title));
      picker.value=c.id;cueName.value=c.title;clearCueNameError();syncCueNameValidity();el('kind').value=c.kind;el('minutes').value=c.minutes;
      el('titleStyle').value=c.titleStyle||'';showTitleEdit();
      el('owner').value=c.owner;el('content').value=c.content;dirty=false;
      bt('up').disabled=idx===0;why('up',idx===0?'已是第一个环节':'');
      bt('down').disabled=idx===plan.cues.length-1;why('down',idx===plan.cues.length-1?'已是最后一个环节':'');
      bt('remove').disabled=plan.cues.length===1;why('remove',plan.cues.length===1?'节目单至少保留 1 个环节':'');
      bt('add').disabled=plan.cues.length>=64;why('add',plan.cues.length>=64?'已达 64 个环节上限，先删再增':'');
      bt('save').disabled=true;why('save','没有改动，无需保存');
      minutes.removeAttribute('aria-invalid');
      render();
    }
    function action(a,id) {
      if(!editing())return false;
      const updated=core.reducer(plan,a);if(updated.problem){note(updated.problem,true);return false;}
      // Keep the authoring model separate from run IDs, acknowledgements and other execution state.
      plan=core.create(updated.cues);revision++;chooseEditor(id || updated.eventLog.at(-1)?.cueId || chosen);
      options.onPlanChange?.();return true;
    }
    const okayToLose=async()=>!dirty||await ask('放弃本环节的修改？','未保存的修改将丢失。','放弃修改');
    async function closeEditor(){if(!await okayToLose())return;dirty=false;fileVersion++;editor.close();}
    async function replacePlan(cues, same=editing){
      if(!same()||!await okayToLose()||!same()||!await ask('替换整场节目单？','当前所有环节都将被替换。','替换节目单')||!same())return;
      if(action({type:'loadPlan',cues},cues[0]?.id))note('已载入节目单，尚未开始。',true);
    }
    async function start(mode){
      if(!editable()||editor.open||!options.createController||(mode==='live'&&!available()))return;
      if(mode==='live'&&(!await ask('开始正式主持？','小泰将从第一项起，按当前节目单向会场播报。','开始主持')||!editable()||!available()))return;
      const id=++serial;pending=true;runMode=mode;
      try{
        controller=options.createController(mode, s=>{
          if(id!==serial||detached)return;
          snap=s;
          if(s.phase==='waiting')note('本环节由人掌控，结束后再继续。');
          else if(s.phase==='taken-over')note((s.reason && s.reason!=='操作者接管'?s.reason+' ':'')+(s.stopState==='pending'?'已暂停后续议程，正在确认当前播报已停止。':s.stopState==='unconfirmed'?'后续议程已停。请在会场核实当前声音是否停止。':'后续议程已暂停。交回后只继续未执行的部分。'));
          else if(s.phase==='complete')note('本轮已结束。');
          else if(s.phase==='running')note(mode==='live'?'按已确认的节目单执行。':mode==='auto'?'一次播完：按议程自动连续播报，不逐项确认。':'仅在本机演练，不控制会场。');
          render();
        });
        if (!controller || !controller.arm(plan.cues))throw new Error('节目单未能就绪。');
        if (!controller.start())throw new Error('无法开始，请确认控制权与节目单。');
        snap=controller.getState();
      } catch(e){
        // Keep any possibly dispatched action under the operator's control instead of abandoning a live runner.
        try{const phase=controller?.getState()?.phase;if(phase==='armed')controller.disarm();else if(['running','waiting'].includes(phase))controller.takeover('启动未确认');snap=controller?.getState()||{phase:'idle'};}catch(_){}
        note(e.message||'启动失败。');
      } finally {pending=false;render();}
    }
    async function operate(a) {
      if(!controller)return;
      try {
        if (a==='takeover')controller.takeover('操作者接管');
        else if (a==='continue' && snap.phase==='waiting'){if(!controller.continue())note('无法继续，请核对控制权。');}
        else if (a==='auto' && snap.phase==='waiting'){
          if(!controller.playThrough || !controller.playThrough())note('无法切换为一次播完，请核对控制权。');
          else {runMode='auto';note('已切换为一次播完，后续环节不再逐项确认。');}
        }
        else if(a==='stopped' && snap.phase==='taken-over' && await ask('现场声音已停止？','请在现场核实声音已停止后再继续。','已核实'))controller.confirmStopped();
        else if(a==='resume' && snap.canResume && await ask('交回主持？','从下一环节继续，当前环节不会重播。','交回主持'))controller.resumeNext();
        else if(a==='finish' && snap.phase==='taken-over')controller.finish();
        snap=controller.getState();render();
      }catch(e){note(e.message||'操作未完成。');}
    }
    function download(){
      const data=core.exportPlan(plan.cues), url=URL.createObjectURL(new Blob([data],{type:'application/json;charset=utf-8'}));
      const a=document.createElement('a');a.href=url;a.download='鲲语会议节目单.json';host.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
    }
    const choose=el('choose'),file=el('file');
    let draftEpoch=0;
    function onInput(e){
      if(['name','kind','minutes','owner','content','titleStyle'].includes(e.target.dataset.v)&&editing()){
        dirty=true;draftEpoch++;bt('save').disabled=false;why('save','');
        if(e.target===cueName){syncCueNameValidity();clearCueNameError();}
        if(e.target===minutes)clearMinutesError();
        if(['name','kind','titleStyle'].includes(e.target.dataset.v))showTitleEdit();
      }
    }
    async function onChange(e){
      if(e.target===picker){pickEpoch++;templateNote('');}
      if(e.target===choose){const value=choose.value;if(!await okayToLose()){choose.value=chosen;return;}chooseEditor(value);note('',true);}
      if(e.target!==file)return;
      const f=file.files?.[0];file.value='';if(!f||!editing())return;
      if(f.size>65536){note('文件不能超过 64 KiB。',true);return;}
      const id=++fileVersion,version=revision,draft=draftEpoch;
      f.text().then(str=>{if(id!==fileVersion||version!==revision||draft!==draftEpoch||!editing())return;replacePlan(core.importPlan(str));})
        .catch(err=>{if(id===fileVersion&&editing())note(err.message||'无法读取节目单。',true);});
    }
    function onSubmit(e){
      e.preventDefault();if(!editing()||!dirty)return;
      note('',true);syncCueNameValidity();if(!form.reportValidity())return;
      const patch={title:cueName.value,kind:el('kind').value,minutes:el('minutes').valueAsNumber,owner:el('owner').value,content:el('content').value};
      if(cards)patch.titleStyle=el('titleStyle').value;
      if(action({type:'edit',id:chosen,patch},chosen))note('本环节已更新。',true);
    }
    // A quick second tap must not hit a different cue or start playback under the finger.
    let jump=null;
    function focusPreview(e,node,anchor=node){
      if(e.detail)jump={at:e.timeStamp,x:e.clientX,y:e.clientY};
      node.focus({preventScroll:true});
      anchor.scrollIntoView({block:anchor===host?'start':'center',behavior:'instant'});
    }
    async function onClick(e){
      const target=e.target.closest('button');if(!target||target.disabled||!host.contains(target))return;
      if(jump && editable() && e.detail && e.timeStamp-jump.at<350 &&
         Math.hypot(e.clientX-jump.x,e.clientY-jump.y)<22)return;
      jump=null;
      if(target.dataset.cue&&editable()){
        chosen=target.dataset.cue;render();
        // Only explicit selection in the stacked layout moves focus; refreshes never scroll.
        if(bt('backToCues').offsetWidth)focusPreview(e,el('title'),host);
        return;
      }
      if(target.dataset.a==='backToCues'&&editable()){
        const row=nodes.get(chosen)?.firstElementChild;
        if(row)focusPreview(e,row);
        return;
      }
      const a=target.dataset.a;
      if(['deckPrev','deckNext','deckRetry'].includes(a)){
        if(!reading)return;
        const c=cueBy(!editable()?snap.currentId:chosen);
        if(c?.deck!==reading)return;
        if(a==='deckPrev')deckPage=Math.max(1,deckPage-1);
        if(a==='deckNext')deckPage=Math.min(reading.pages,deckPage+1);
        showDeck(c,true);return;
      }
      if(a==='editor'&&editable()){chooseEditor(chosen);note('',true);editor.showModal();void readSavedTemplates();return;}
      if(a==='start'||a==='live'){start(a==='live'?'live':'rehearsal');return;}
      if(a==='auto'){if(snap.phase==='waiting'&&controller){operate('auto');return;}start('auto');return;}
      if(['takeover','continue','stopped','resume','finish'].includes(a)){operate(a);return;}
      if(!editing())return;
      try{
        if(a==='save'){onSubmit(e);return;}
        if(a==='close')closeEditor();
        if(a==='template'){const t=presets.find(p=>p.id===picker.value);if(t)replacePlan(t.cues);else if(templates?.validId(picker.value)&&options.loadTemplate)void useSavedTemplate();}
        if(a==='import')file.click();
        if(a==='export'||a==='saveLocal'){
          if(dirty){note('请先保存当前环节。',true);return;}
          if(a==='export')download();
          else{root.localStorage.setItem(ownKey,core.exportPlan(plan.cues));note('已保存到此浏览器。',true);}
        }
        if(a==='loadLocal'){const str=root.localStorage.getItem(ownKey);if(str)replacePlan(core.importPlan(str));else note('此浏览器还没有存档。',true);}
        if(['add','up','down','remove'].includes(a)&&await okayToLose()){
          const i=plan.cues.findIndex(c=>c.id===chosen);
          if(a==='add')action({type:'add',afterId:chosen});
          if(a==='up'||a==='down')action({type:'move',id:chosen,direction:a==='up'?-1:1},chosen);
          if(a==='remove'&&await ask('删除这个环节？','将从节目单中移除「'+cueBy(chosen).title+'」。','删除环节'))action({type:'remove',id:chosen},plan.cues[i+1]?.id||plan.cues[i-1]?.id);
        }
      }catch(err){note(err.name==='SecurityError'?'此浏览器限制本地存储，请导出节目单保存。':err.message||'操作未完成。',true);}
    }
    function onCancel(e){e.preventDefault();closeEditor();}
    function onPageHide(){if(controller&&['running','waiting','armed'].includes(controller.getState().phase))controller.takeover('页面已离开');}
    function destroy(){
      if(detached)return;root.KunyuDialog?.dismiss(owner);onPageHide();detached=true;serial++;fileVersion++;
      root.removeEventListener('pagehide',onPageHide);host.removeEventListener('click',onClick);host.removeEventListener('input',onInput);
      host.removeEventListener('change',onChange);form.removeEventListener('submit',onSubmit);editor.removeEventListener('cancel',onCancel);
      cueName.removeEventListener('invalid',onCueNameInvalid);minutes.removeEventListener('invalid',onMinutesInvalid);
      host.replaceChildren();delete host.dataset.meetingAgendaMounted;host.classList.remove('meeting-agenda');
    }
    root.addEventListener('pagehide',onPageHide);host.addEventListener('click',onClick);host.addEventListener('input',onInput);
    host.addEventListener('change',onChange);form.addEventListener('submit',onSubmit);editor.addEventListener('cancel',onCancel);
    cueName.addEventListener('invalid',onCueNameInvalid);minutes.addEventListener('invalid',onMinutesInvalid);
    render();return {getCues:()=>core.importPlan(core.exportPlan(plan.cues)),getState:()=>controller?.getState()||{phase:'idle'},hasUnsaved:()=>dirty,takeover:onPageHide,refresh:render,destroy};
  }
  root.KunyuMeetingAgendaDesk=Object.freeze({mount,confirmAction});
})(globalThis);
