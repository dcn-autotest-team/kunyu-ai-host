/* A document selection is private. Only the host's explicit stage() can publish it. */
(() => {
  const storageKey='kunyu.presentation-library.v1', positions=new Map();
  let decks=[], prepared=[], selected='', cueId='', speaker='', busy=false, report='', view=null, refreshAction=null;
  const el=(tag,text='')=>{const n=document.createElement(tag);n.textContent=text;return n};
  const btn=(label,fn)=>{const b=el('button',label);b.type='button';b.onclick=fn;return b};
  const url=(id,page)=>'./api/show/decks/'+id+'/'+page+'.jpg';
  const valid=d=>d && /^[0-9a-f]{32}$/.test(d.id) && Number.isInteger(d.pages) && d.pages>=1 && d.pages<=50;
  try{decks=JSON.parse(sessionStorage.getItem(storageKey)||'[]').filter(valid)}catch{}
  function getCues(){
    try{return JSON.parse(sessionStorage.getItem('kunyu.console.agenda')||'{}').cues||[]}catch{return []}
  }
  function inRundown(d,id=view?.rundownId||''){return (d.rundownId||'')===id}
  const itemKey=d=>[d.rundownId||'',d.cueId,d.id].join(':');
  function available(){
    const owned=decks.filter(d=>inRundown(d)&&!prepared.some(a=>itemKey(a)===itemKey(d)));
    return view?.preparedOnly?prepared:[...prepared,...owned];
  }
  function active(){return available().find(d=>itemKey(d)===selected)}
  function pageOf(d){return positions.get(itemKey(d))||d.startPage||1}
  function renderEditor(){
    if(!view)return;
    refreshAction=null;
    const {editor,apply,title,hint,actions}=view, d=active();
    editor.replaceChildren();if(actions)actions.hidden=!d;apply.hidden=false;apply.disabled=true;
    if(hint)hint.textContent=d?'将这一页送入待播，再确认上屏':'先添加或选择一份演示文稿';
    title.textContent=d?d.title:'演示文稿';
    if(!d){editor.append(el('small','按环节和讲者添加 PPT，选页后再送待播。'));return}
    const page=pageOf(d), img=el('img');
    view.changed?.(d,page);img.className='deck-page-image';img.alt=d.title+' · 第 '+page+' 页';
    let loaded=false;
    const ready=()=>{
      if(view?.editor!==editor||!img.isConnected||active()!==d||pageOf(d)!==page)return;
      const staged=view.isStaged?.(d,page), permitted=!view.canStage||view.canStage();
      apply.disabled=!loaded||staged||!permitted;
      if(view.isStaged)apply.textContent=staged?'已在待播':'应用到待播';
    };
    refreshAction=ready;
    img.onload=()=>{loaded=true;ready()};
    img.onerror=()=>{
      if(!img.isConnected||view?.editor!==editor||active()!==d||pageOf(d)!==page)return;
      loaded=false;ready();img.hidden=true;
      const fault=el('div');fault.className='deck-page-error';fault.setAttribute('role','status');
      fault.append(el('span','第 '+page+' 页未能加载。'),btn('重试',renderEditor));img.after(fault);
      if(view.hint)view.hint.textContent=d.prepared?'重试仍不可用时，请在节目单中替换文稿。':'确认网络连接；若重试仍失败，请重新添加文稿。';
    };
    img.src=url(d.id,page);
    const nav=el('div');nav.className='deck-pages';
    const turn=n=>{positions.set(itemKey(d),n);renderEditor()};
    const prev=btn('‹',()=>turn(page-1)), next=btn('›',()=>turn(page+1));
    prev.disabled=page===1;next.disabled=page===d.pages;prev.setAttribute('aria-label','草稿上一页');next.setAttribute('aria-label','草稿下一页');
    const select=el('select');select.setAttribute('aria-label','预览页码');
    for(let i=1;i<=d.pages;i++)select.add(new Option(i+' / '+d.pages,i,false,i===page));
    select.onchange=()=>turn(Number(select.value));
    if(view.inline){
      const strip=el('div');strip.className='slide-strip';
      for(let i=1;i<=d.pages;i++){
        const pick=btn(String(i),()=>{turn(i);editor.querySelector('[aria-pressed="true"]')?.focus()});
        pick.setAttribute('aria-label','预览第 '+i+' 页');pick.setAttribute('aria-pressed',String(i===page));
        const thumb=el('img');thumb.loading='lazy';thumb.alt='';thumb.src=url(d.id,i);pick.prepend(thumb);strip.append(pick);
      }
      editor.append(img,strip);
    }else{
      nav.append(prev,select,next);editor.append(img,nav,el('small',d.cueTitle+' / '+d.speaker));
    }
    apply.onclick=()=>{if(!apply.disabled)view?.stage({...d,page,url:url(d.id,page)})};
  }
  async function upload(files, cue, who){
    if(busy||!cue)return;
    busy=true;const failed=[],ownerRundown=view?.rundownId||'';
    for(const [i,file] of files.entries()){
      report='转换中 '+(i+1)+' / '+files.length+' · '+file.name;renderList();
      try{
        if(!file.size)throw Error('文件为空，请重新选择');
        if(file.size>32*1024**2)throw Error('超过 32 MB，请压缩或拆分后再添加');
        const form=new FormData();form.append('file',file);const headers={};
        try{const token=localStorage.getItem('kunyu_control_token_v1');if(token)headers['X-Control-Token']=token}catch{}
        const res=await fetch('./api/show/decks',{method:'POST',headers,body:form});
        if([404,405].includes(res.status))throw Error('文稿服务尚未启用');
        if(res.status===401)throw Error('请设置编导控制令牌');
        let item=null;try{item=await res.json()}catch{/* relay errors may be HTML */}
        if(!res.ok){
          if(typeof item?.message==='string'&&item.message)throw Error(item.message);
          const errors={403:'此访问地址未获文稿上传许可，请检查入口配置',413:'上传入口拒绝了文件大小，请压缩文件或联系管理员',
            429:'另一份文稿正在转换，请稍后再试',502:'文稿服务未响应，请稍后再试',503:'文稿服务暂不可用',504:'文稿转换等待超时，请稍后再试'};
          throw Error(errors[res.status]||'文稿上传失败（HTTP '+res.status+'）');
        }
        if(!valid(item))throw Error('文稿服务未返回页数，请确认已登录编导台后重试');
        const d={...item,cueId:cue.id,cueTitle:cue.title,speaker:who.trim(),...(ownerRundown?{rundownId:ownerRundown}:{})};
        decks.push(d);if(inRundown(d)&&!view?.preparedOnly&&(!view?.inline||cueId===cue.id))selected=itemKey(d);
        sessionStorage.setItem(storageKey,JSON.stringify(decks));
      }catch(err){failed.push(file.name+'：'+(err instanceof TypeError?'网络连接中断，请重新添加':err.message))}
    }
    busy=false;report=failed.length?failed.join('；'):'文稿已添加，尚未上屏。';renderList();renderEditor();
  }
  function renderList(){
    if(!view)return;
    const {list,cues}=view;list.replaceChildren();
    const choices=cues.length?cues:[{id:'general',title:'本场会议'}];
    if(!choices.some(c=>c.id===cueId))cueId=choices[0].id;
    if(view.inline){
      const docs=available().filter(d=>d.cueId===cueId);
      for(const d of docs){
        const pick=btn(d.title+' · '+d.pages+' 页',()=>{selected=itemKey(d);renderList();renderEditor()});
        pick.className='deck-file';pick.setAttribute('aria-pressed',String(selected===itemKey(d)));list.append(pick);
      }
      if(view.preparedOnly)return;
      const file=el('input');file.type='file';file.accept='.ppt,.pptx,.pdf';file.multiple=true;file.hidden=true;
      const add=btn('添加文稿',()=>file.click());add.disabled=busy;
      const target=choices.find(c=>c.id===cueId)||choices[0];
      file.onchange=()=>upload(Array.from(file.files),target,target.speaker||'');
      const tools=el('div');tools.className='deck-add';tools.append(add,file,el('small','PPT、PPTX 或 PDF · 每份最多 32 MB、50 页'));
      list.append(tools);
      if(report){const status=el('small',report);status.setAttribute('role','status');list.append(status)}
      return;
    }
    const cue=el('select');cue.setAttribute('aria-label','所属环节');
    for(const c of choices)cue.add(new Option(c.title,c.id,false,c.id===cueId));
    cue.onchange=()=>{cueId=cue.value};
    const who=el('input');who.placeholder='讲者姓名';who.maxLength=80;who.setAttribute('aria-label','讲者姓名');who.value=speaker;
    const file=el('input');file.type='file';file.multiple=true;file.accept='.ppt,.pptx,.pdf';file.hidden=true;
    const add=btn('添加文稿',()=>file.click());
    who.oninput=()=>{speaker=who.value;add.disabled=busy||!speaker.trim()};
    const visibleDecks=available(),known=el('datalist');known.id='deck-speakers';
    for(const name of new Set(visibleDecks.map(d=>d.speaker)))known.append(new Option(name));
    who.setAttribute('list',known.id);add.disabled=busy||!speaker.trim();who.disabled=cue.disabled=busy;
    file.onchange=()=>{const files=Array.from(file.files);if(files.length)upload(files,choices.find(c=>c.id===cueId),speaker)};
    const tools=el('div');tools.className='deck-add';tools.append(cue,who,known,add,file);
    const status=el('p',report);status.setAttribute('role','status');list.append(tools,status);
    const groups=new Map();
    for(const d of visibleDecks){if(!groups.has(d.cueId))groups.set(d.cueId,new Map());
      const bySpeaker=groups.get(d.cueId);if(!bySpeaker.has(d.speaker))bySpeaker.set(d.speaker,[]);bySpeaker.get(d.speaker).push(d)}
    for(const [id,people] of groups){
      const items=[...people.values()][0];list.append(el('h3',choices.find(c=>c.id===id)?.title||items[0].cueTitle));
      for(const [person,docs] of people){list.append(el('small',person));
        for(const d of docs){const b=btn(d.title+' · '+d.pages+' 页',()=>{selected=itemKey(d);renderList();renderEditor()});
          b.className='deck-file';b.setAttribute('aria-pressed',String(selected===itemKey(d)));list.append(b)}}
    }
  }
  function adoptLegacy(cues,rundownId){
    if(!rundownId)return;
    let changed=false;
    for(const d of decks){
      if(d.rundownId||!cues.some(c=>c.id===d.cueId&&c.title===d.cueTitle))continue;
      d.rundownId=rundownId;changed=true;
    }
    if(changed)try{sessionStorage.setItem(storageKey,JSON.stringify(decks))}catch{}
  }
  window.KunyuDecks={url,getCues,adoptLegacy,countForCue:(id,rundownId='')=>decks.filter(d=>d.cueId===id&&inRundown(d,rundownId)).length,libraryCues(rundownId=''){
    const cues=[...getCues()];
    for(const d of decks)if(inRundown(d,rundownId)&&!cues.some(c=>c.id===d.cueId))cues.push({id:d.cueId,title:d.cueTitle});
    return cues.length?cues:[{id:'general',title:'本场会议'}];
  },mount(options){
    view=options;if(options.cueId)cueId=options.cueId;
    prepared=options.cues.filter(c=>valid(c.deck)).map(c=>({...c.deck,prepared:true,
      cueId:c.id,cueTitle:c.title,speaker:c.owner||'',rundownId:options.rundownId||''}));
    if(options.inline){
      const d=available().find(d=>d.cueId===cueId);
      if(active()?.cueId!==cueId||options.preparedOnly)selected=d?itemKey(d):'';
    }else if(!active()){
      const d=available()[0];selected=d?itemKey(d):'';
    }
    renderList();renderEditor();
  },refreshAction(){refreshAction?.()},unmount(){view=null;prepared=[];refreshAction=null}};
})();
