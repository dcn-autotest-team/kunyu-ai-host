/* A document selection is private. Only the host's explicit stage() can publish it. */
(() => {
  const storageKey='kunyu.presentation-library.v1', positions=new Map();
  let decks=[], prepared=[], selected='', cueId='', speaker='', busy=false, report='', view=null, refreshAction=null, query='';
  const el=(tag,text='')=>{const n=document.createElement(tag);n.textContent=text;return n};
  const btn=(label,fn)=>{const b=el('button',label);b.type='button';b.onclick=fn;return b};
  const url=(id,page)=>'./api/show/decks/'+id+'/'+page+'.jpg';
  const valid=d=>d && typeof d.id==='string' && /^[0-9a-f]{32}$/.test(d.id) && Number.isInteger(d.pages) && d.pages>=1 && d.pages<=50;
  try{decks=JSON.parse(sessionStorage.getItem(storageKey)||'[]').filter(valid)}catch{}
  function getCues(){
    try{return JSON.parse(sessionStorage.getItem('kunyu.console.agenda')||'{}').cues||[]}catch{return []}
  }
  function inRundown(d,id=view?.rundownId||''){return (d.rundownId||'')===id}
  const itemKey=d=>[d.rundownId||'',d.cueId,d.id].join(':');
  /* Session documents belong to the current rundown; legacy uploads without a
     rundown stay visible so the operator can link them from the hub. */
  function owned(){
    const id=view?.rundownId||'';
    return decks.filter(d=>!id||!d.rundownId||inRundown(d));
  }
  function compact(){return !!(view?.inline&&view?.compact)}
  function available(){
    const keep=prepared.filter(d=>!view?.rundownId||!d.rundownId||inRundown(d));
    const ownedDocs=owned().filter(d=>!prepared.some(a=>itemKey(a)===itemKey(d)));
    // A locked programme's attachment is immutable. A scoped alternate may still
    // be previewed and staged for this run without changing the programme itself.
    if(view?.lockedMaterial)return keep.filter(d=>d.cueId===cueId);
    if(compact())return [...keep,...ownedDocs].filter(d=>d.cueId===cueId&&inRundown(d));
    return view?.preparedOnly?keep:[...keep,...ownedDocs];
  }
  function active(){return available().find(d=>itemKey(d)===selected)}
  // Display metadata only. The full rundown / cue / deck key still owns selection
  // and page history; neither the visible title nor library order is an identity.
  const clock=new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  function uploaded(value){
    if(typeof value!=='string'||!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(value))return '';
    const ms=Date.parse(value);
    return Number.isFinite(ms)?'上传 '+clock.format(ms):'';
  }
  let labels=new Map();
  function describe(docs){
    // Programme snapshots omit the timestamp. Match only an in-scope library
    // entry by id; never copy its other fields over the locked material.
    const times=new Map(owned().map(d=>[d.id,d.created_at]));
    const names=new Map(), result=new Map();
    const name=d=>String(d.title||'未命名文稿').trim().replace(/\s+/g,' ').toLowerCase();
    for(const d of docs){
      const key=name(d);
      if(!names.has(key))names.set(key,[]);
      names.get(key).push(d);
    }
    const cues=new Map(view.cues.map((cue,i)=>[cue.id,(i+1)+' · '+cue.title]));
    for(const copies of names.values()){
      const same=copies.length>1, ids=[...new Set(copies.map(d=>d.id))];
      let length=6;
      while(length<32&&new Set(ids.map(id=>id.slice(0,length))).size<ids.length)length++;
      for(const d of copies){
        const title=d.title||'未命名文稿', base=title+' · '+d.pages+' 页';
        const time=uploaded(times.get(d.id)||d.created_at);
        const code=same?'#'+d.id.slice(0,length):'', meta=[code,time].filter(Boolean).join(' · ');
        const summary=same?base+' · '+meta:base;
        const ref=[d.prepared?'节目单':'',cues.get(d.cueId)||'未关联本场环节',d.speaker].filter(Boolean).join(' · ');
        // Put the version first for native pickers that truncate long titles.
        const option=[same?meta:'',d.prepared?'节目单':'',base,same?'':time].filter(Boolean).join(' · ');
        result.set(d,{meta,code,time,summary,option,title:same?summary:title,
          accessible:same?summary+' · '+ref:base,description:same?'':[time,ref].filter(Boolean).join(' · ')});
      }
    }
    return result;
  }
  function pageOf(d){return positions.get(itemKey(d))||d.startPage||1}
  function persist(){
    try{sessionStorage.setItem(storageKey,JSON.stringify(decks))}catch{}
  }
  /* The server library survives refresh/reboot; local cue linkage stays with the
     operator's session. Server fields (including speaker when set) win; local
     link fields fill the rest, and a local speaker survives when the server
     metadata omits it (legacy uploads). */
  const linkKeys=['cueId','cueTitle','rundownId','prepared','startPage'];
  function mergeLibrary(items){
    const list=Array.isArray(items)?items:null;
    if(list){
      for(const remote of list){
        if(!valid(remote))continue;
        const local=decks.find(d=>d.id===remote.id);
        if(!local){decks.push({...remote});continue}
        const keep={};
        for(const k of linkKeys)if(local[k]!==undefined)keep[k]=local[k];
        Object.assign(local,remote,keep);
      }
      // Authoritative library response: purge local copies deleted elsewhere.
      const remoteIds=new Set(list.filter(valid).map(d=>d.id));
      const removed=decks.some(d=>!remoteIds.has(d.id));
      if(removed){
        decks=decks.filter(d=>remoteIds.has(d.id));
        const alive=new Set(decks.map(d=>d.id));
        for(const key of [...positions.keys()]){
          if(!alive.has(key.split(':').pop()))positions.delete(key);
        }
        if(selected&&!decks.some(d=>itemKey(d)===selected))selected='';
      }
    }
    const seen=new Set();
    decks=decks.filter(d=>!seen.has(d.id)&&seen.add(d.id));
    persist();
  }
  let loadingLibrary=null,libraryLoaded=false,libraryPhase='loading',libraryError='';
  async function loadLibrary(){
    if(loadingLibrary)return loadingLibrary;
    if(!libraryLoaded){
      libraryPhase='loading';libraryError='';
      if(view&&!busy){renderList();renderEditor()}
    }
    loadingLibrary=(async()=>{
      try{
        const headers={};
        try{const token=localStorage.getItem('kunyu_control_token_v1');if(token)headers['X-Control-Token']=token}catch{}
        const opts={cache:'no-store',headers};
        if(typeof AbortSignal!=='undefined'&&AbortSignal.timeout)opts.signal=AbortSignal.timeout(8000);
        const res=await fetch('./api/show/decks',opts);
        if(!res.ok){
          libraryPhase='error';
          libraryError=res.status===404?'未能加载文稿列表：文稿服务尚未启用':
            res.status===503?'文稿服务暂不可用，未能加载文稿列表':'未能加载文稿列表（HTTP '+res.status+'）';
          if(view&&!busy){renderList();renderEditor()}
          return;
        }
        const data=await res.json();
        mergeLibrary(data&&data.decks);
        libraryLoaded=true;libraryPhase='ready';libraryError='';
        if(view&&!busy){renderList();renderEditor()}
      }catch(err){
        libraryPhase='error';
        libraryError=err?.name==='TimeoutError'||err?.name==='AbortError'
          ?'加载文稿列表超时，请重试':'网络连接异常，未能加载文稿列表';
        if(view&&!busy){renderList();renderEditor()}
      }finally{loadingLibrary=null}
    })();
    return loadingLibrary;
  }
  function renderEditor(){
    if(!view)return;
    refreshAction=null;
    const {editor,apply,title,hint,actions}=view, d=active();
    const stripKey=d&&view.inline&&!compact()?itemKey(d):'';
    const existingStrip=stripKey&&editor.__stripKey===stripKey&&editor.__stripPages===d.pages?editor.querySelector('.slide-strip'):null;
    editor.replaceChildren();if(actions)actions.hidden=!d;apply.hidden=false;apply.disabled=true;
    if(hint)hint.textContent=compact()?'':d?'将这一页送入待播，再确认上屏':'先添加或选择一份演示文稿';
    title.textContent=d?labels.get(d)?.title||d.title:'文稿预览';
    if(!d){editor.__stripKey='';editor.__stripPages=0;apply.onclick=null;if(!compact())editor.append(el('small','按节目单查看或检索资料，选中文档后在这里预览。'));return}
    const page=pageOf(d), img=el('img');
    view.changed?.(d,page);img.className='deck-page-image';img.alt=d.title+' · 第 '+page+' 页';
    let loaded=false;
    const owner=view;
    const current=()=>view===owner&&img.isConnected&&active()===d&&pageOf(d)===page;
    const ready=()=>{
      if(!current())return;
      const staged=view.isStaged?.(d,page), permitted=!view.canStage||view.canStage();
      apply.disabled=!loaded||staged||!permitted;
      if(view.isStaged)apply.textContent=staged?'已在待播':'应用到待播';
    };
    refreshAction=ready;
    img.onload=()=>{loaded=true;ready()};
    img.onerror=()=>{
      if(!current())return;
      loaded=false;ready();img.hidden=true;
      const fault=el('div');fault.className='deck-page-error';fault.setAttribute('role','status');
      fault.append(el('span','第 '+page+' 页未能加载。'),btn('重试',renderEditor));img.after(fault);
      if(view.hint)view.hint.textContent=d.prepared?'重试仍不可用时，请在节目单中替换文稿。':'确认网络连接；若重试仍失败，请重新添加文稿。';
    };
    img.src=url(d.id,page);
    const nav=el('div');nav.className='deck-pages';
    const turn=n=>{if(!current()||!Number.isInteger(n)||n<1||n>d.pages)return;positions.set(itemKey(d),n);renderEditor()};
    const prev=btn('‹',()=>turn(page-1)), next=btn('›',()=>turn(page+1));
    prev.disabled=page===1;next.disabled=page===d.pages;prev.setAttribute('aria-label','草稿上一页');next.setAttribute('aria-label','草稿下一页');
    const select=el('select');select.setAttribute('aria-label','预览页码');
    for(let i=1;i<=d.pages;i++)select.add(new Option(i+' / '+d.pages,i,false,i===page));
    select.onchange=()=>turn(Number(select.value));
    if(compact()){
      // A draft page is private even when this file is currently on air. The
      // independent programme monitor owns the only live-page controls.
      prev.title=prev.getAttribute('aria-label');next.title=next.getAttribute('aria-label');
      const move=(n,focus)=>{turn(n);editor.querySelector(focus)?.focus()};
      prev.onclick=()=>move(page-1,'[aria-label="草稿上一页"]:not(:disabled),select');
      next.onclick=()=>move(page+1,'[aria-label="草稿下一页"]:not(:disabled),select');
      select.onchange=()=>move(Number(select.value),'select');
      nav.append(el('small','预览'),prev,select,next);editor.append(img);
      if(d.pages>1)editor.append(nav);
    }else if(view.inline){
      let strip=existingStrip;
      if(!strip){
        strip=el('div');strip.className='slide-strip';
        for(let i=1;i<=d.pages;i++){
          const pick=el('button',String(i));pick.type='button';pick.dataset.slidePage=String(i);
          pick.setAttribute('aria-label','预览第 '+i+' 页');pick.setAttribute('aria-pressed',String(i===page));
          const thumb=el('img');thumb.loading='lazy';thumb.alt='';thumb.dataset.page=String(i);
          thumb.onload=()=>{delete thumb.dataset.failed};
          thumb.onerror=()=>{if(thumb.isConnected)thumb.dataset.failed='1'};
          thumb.src=url(d.id,i);pick.prepend(thumb);strip.append(pick);
        }
        editor.__stripKey=stripKey;editor.__stripPages=d.pages;
      }else{
        for(const pick of strip.querySelectorAll('button[data-slide-page]')){
          const pickPage=Number(pick.dataset.slidePage);
          const activePage=String(pickPage===page);
          if(pick.getAttribute('aria-pressed')!==activePage)pick.setAttribute('aria-pressed',activePage);
          // 只有曾失败的缩略图在当前页按需重试，成功缓存与未翻到的页不重复请求。
          const thumb=pick.querySelector('img');
          if(!thumb)continue;
          if(pickPage!==page){delete thumb.dataset.retryVisit;continue}
          if(thumb.dataset.failed==='1'&&thumb.dataset.retryVisit!==String(page)){
            thumb.dataset.retryVisit=String(page);
            const tried=Number(thumb.dataset.retries||0);
            if(tried<2){
              thumb.dataset.retries=String(tried+1);
              delete thumb.dataset.failed;
              thumb.src=url(d.id,pickPage)+'?retry='+thumb.dataset.retries;
            }
          }
        }
      }
      strip.onclick=e=>{const b=e.target.closest?.('button[data-slide-page]');if(!b)return;turn(Number(b.dataset.slidePage));editor.querySelector('[aria-pressed="true"]')?.focus()};
      editor.append(img,strip);
    }else{
      const metaText=document.body.dataset.guide?[d.speaker].filter(Boolean).join(' · '):([d.cueTitle,d.speaker].filter(Boolean).join(' / ')||'未关联环节');
      const metaEl=el('small',metaText);if(!metaText)metaEl.hidden=true;
      nav.append(prev,select,next);editor.append(img,nav,metaEl);
    }
    apply.onclick=()=>{if(!current())return;ready();if(!apply.disabled)owner.stage({...d,page,url:url(d.id,page)})};
  }
  async function upload(files, cue, who){
    if(busy||!cue)return;
    busy=true;const failed=[],owner=view,ownerRundown=owner?.rundownId||'';
    for(const [i,file] of files.entries()){
      report='转换中 '+(i+1)+' / '+files.length+' · '+file.name;renderList();
      try{
        if(!file.size)throw Error('文件为空，请重新选择');
        if(file.size>32*1024**2)throw Error('超过 32 MB，请压缩或拆分后再添加');
        const form=new FormData();form.append('file',file);const headers={};
        try{const token=localStorage.getItem('kunyu_control_token_v1');if(token)headers['X-Control-Token']=token}catch{}
        const opts={method:'POST',headers,body:form};
        if(typeof AbortSignal!=='undefined'&&AbortSignal.timeout)opts.signal=AbortSignal.timeout(120000);
        const res=await fetch('./api/show/decks',opts);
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
        const d={...item,cueId:cue.id||'',cueTitle:cue.title||'',speaker:who.trim(),...(!cue.id?{}:ownerRundown?{rundownId:ownerRundown}:{})};
        decks.push(d);if(view===owner&&(!view.preparedOnly||compact())&&(!view.inline||cueId===cue.id))selected=itemKey(d);
        persist();
      }catch(err){failed.push(file.name+'：'+(err?.name==='TimeoutError'?'上传转换超时，请稍后重试':err instanceof TypeError?'网络连接中断，请重新添加':err.message))}
    }
    busy=false;report=view===owner?(failed.length?failed.join('；'):'文档已添加，尚未上屏。'):'';renderList();renderEditor();
  }

  async function deleteDeck(d){
    if(busy)return;
    const title=String((labels.get(d)&&labels.get(d).title)||d.title||'未命名文稿');
    if(typeof window.confirm==='function'&&!window.confirm('删除《'+title+'》？删除后无法恢复。'))return;
    const token=(()=>{try{return localStorage.getItem('kunyu_control_token_v1')||''}catch{return ''}})();
    const headers={};if(token)headers['X-Control-Token']=token;
    busy=true;report='正在删除《'+title+'》…';renderList();
    const drop=()=>{
      decks=decks.filter(x=>x.id!==d.id);
      prepared=prepared.filter(x=>x.id!==d.id);
      if(selected===itemKey(d))selected='';
      persist();
    };
    try{
      const opts={method:'DELETE',headers};
      if(typeof AbortSignal!=='undefined'&&AbortSignal.timeout)opts.signal=AbortSignal.timeout(15000);
      const res=await fetch('./api/show/decks/'+encodeURIComponent(d.id),opts);
      let body=null;try{body=await res.json()}catch{}
      if(res.status===200){drop();report='已删除《'+title+'》'}
      else if(res.status===404){drop();report='这份文稿已被删除，列表已刷新'}
      else if(res.status===409){report=String(body?.message||'该文稿仍在使用，请先撤下或切换后再删除。')}
      else if(res.status===503){report='暂时无法确认该文稿是否正在使用，请稍后重试。'}
      else if(res.status===401){report='请设置编导控制令牌后再删除'}
      else {report=String(body?.message||('删除失败（HTTP '+res.status+'）'))}
    }catch(err){report=err?.name==='TimeoutError'?'删除请求超时，请稍后重试':'网络连接中断，未能删除，请重试'}
    busy=false;renderList();renderEditor();
  }

  let editDlg=null;
  function editDeck(d){
    if(busy||!d)return;
    const owner=view,info=labels.get(d)||{},origTitle=String(d.title||''),origSpeaker=String(d.speaker||'');
    if(!editDlg){
      editDlg=document.createElement('dialog');
      editDlg.className='dg-deck-edit-dialog';
      editDlg.setAttribute('aria-labelledby','dgDeckEditTitle');
      document.body.append(editDlg);
    }
    editDlg.replaceChildren();
    const h=el('h3','编辑文档');h.id='dgDeckEditTitle';
    const form=el('form');form.method='dialog';form.className='dg-deck-edit-form';
    const tLabel=el('label','标题');const tInput=el('input');tInput.type='text';tInput.maxLength=120;tInput.required=true;tInput.value=origTitle;tLabel.append(tInput);
    const sLabel=el('label','讲者（可选）');const sInput=el('input');sInput.type='text';sInput.maxLength=80;sInput.value=String(d.speaker||'');sLabel.append(sInput);
    const standaloneEdit=!!(document.body.dataset.guide&&!owner?.inline);
    const cLabel=el('label','归属环节');const cSel=el('select');
    const cues=owner?.cues||[];
    cSel.add(new Option('未关联环节',''));
    for(const c of cues)cSel.add(new Option(c.title,c.id,false,c.id===d.cueId));
    if(d.cueId&&!cues.some(c=>c.id===d.cueId))cSel.add(new Option(d.cueTitle||'其他环节',d.cueId,false,true));
    cLabel.append(cSel);
    if(standaloneEdit)cLabel.hidden=true;
    const msg=el('p','');msg.className='dg-deck-edit-msg';msg.setAttribute('role','status');
    const acts=el('div');acts.className='dg-deck-edit-actions';
    const cancel=btn('取消',()=>editDlg.close());cancel.type='button';
    const save=el('button','保存');save.type='submit';save.className='is-primary';
    acts.append(cancel,save);
    form.append(tLabel,sLabel,cLabel,msg,acts);
    editDlg.append(h,form);
    form.onsubmit=async e=>{
      e.preventDefault();
      const nextTitle=tInput.value.trim().replace(/\s+/g,' ').slice(0,120);
      const nextSpeaker=sInput.value.trim().replace(/\s+/g,' ').slice(0,80);
      if(!nextTitle){msg.textContent='标题不能为空';tInput.focus();return;}
      save.disabled=cancel.disabled=true;msg.textContent='保存中…';
      try{
        const titleChanged=nextTitle!==origTitle, speakerChanged=nextSpeaker!==origSpeaker;
        if(!d.prepared&&(titleChanged||speakerChanged)){
          const patch={};
          if(titleChanged)patch.title=nextTitle;
          if(speakerChanged)patch.speaker=nextSpeaker;
          const token=(()=>{try{return localStorage.getItem('kunyu_control_token_v1')||''}catch{return ''}})();
          const headers={'Content-Type':'application/json'};if(token)headers['X-Control-Token']=token;
          const opts={method:'PATCH',headers,body:JSON.stringify(patch)};
          if(typeof AbortSignal!=='undefined'&&AbortSignal.timeout)opts.signal=AbortSignal.timeout(15000);
          const res=await fetch('./api/show/decks/'+encodeURIComponent(d.id),opts);
          let body=null;try{body=await res.json()}catch{}
          if(!res.ok)throw Error(String(body?.message||('保存失败（HTTP '+res.status+'）')));
          if(titleChanged)d.title=body?.deck?.title||nextTitle;
          d.speaker=typeof body?.deck?.speaker==='string'?body.deck.speaker:nextSpeaker;
        }else if(d.prepared){
          d.title=nextTitle;
          d.speaker=nextSpeaker;
        }else{
          d.speaker=nextSpeaker;
        }
        if(!standaloneEdit){
          const cueId=cSel.value;
          if(cueId){
            const Cue=cues.find(c=>c.id===cueId);
            if(Cue){
              d.cueId=Cue.id;d.cueTitle=Cue.title;
              if(owner?.rundownId)d.rundownId=owner.rundownId;
            }
          }else{
            d.cueId='';d.cueTitle='';
          }
        }
        persist();
        report='已更新《'+d.title+'》';
        editDlg.close();
        renderList();renderEditor();
      }catch(err){
        msg.textContent=err?.message||'保存失败，请重试';
      }finally{
        save.disabled=cancel.disabled=false;
      }
    };
    editDlg.showModal();
    tInput.focus();tInput.select();
  }

  function relink(key, Cue){
    const d=decks.find(x=>itemKey(x)===key);
    if(!d||!Cue)return;
    const before=itemKey(d);
    if(view?.rundownId)d.rundownId=view.rundownId;
    else if(view?.grouped)d.rundownId='';
    d.cueId=Cue.id;d.cueTitle=Cue.title;
    if(selected===before)selected=itemKey(d);
    persist();renderList();renderEditor();
  }
  function docMatches(d){
    if(!query)return true;
    const q=query.toLowerCase();
    return [d.title,d.speaker,d.cueTitle,labels.get(d)?.meta].some(value=>String(value||'').toLowerCase().includes(q));
  }
  function applyFilter(){
    if(!view||view.inline)return;
    let visible=0;
    for(const row of view.list.querySelectorAll('[data-doc-row]')){
      const d=row.__doc;if(!d)continue;
      row.hidden=!docMatches(d);if(!row.hidden)visible++;
    }
    for(const group of view.list.querySelectorAll('.doc-group')){
      const rows=group.querySelectorAll('[data-doc-row]');
      group.hidden=!!query&&(rows.length?[...rows].every(row=>row.hidden):true);
    }
    const empty=view.list.querySelector('.doc-filter-empty');
    if(empty)empty.hidden=!query||visible>0;
  }
  function syncSelection(){
    if(!view||!view.list)return;
    for(const row of view.list.querySelectorAll('[data-doc-row]')){
      const d=row.__doc;if(!d)continue;
      const file=row.querySelector('.deck-file');
      if(!file)continue;
      const next=String(selected===itemKey(d));
      if(file.getAttribute('aria-pressed')!==next)file.setAttribute('aria-pressed',next);
    }
  }
  function paintStates(){
    if(!view||view.inline)return;
    for(const row of view.list.querySelectorAll('[data-doc-row]')){
      const d=row.__doc;if(!d)continue;
      const state=view.docState?.(d)||'';
      if(row.dataset.state===state)continue;
      row.dataset.state=state;
      const chip=row.querySelector('.doc-state');
      if(chip){chip.hidden=!state;chip.textContent=state==='program'?'播出':state==='preview'?'待播':'';chip.dataset.state=state}
    }
  }
  function docRow(d){
    const row=el('div','');row.className='doc-row';row.dataset.docRow='1';row.__doc=d;
    const file=btn('',()=>{const key=itemKey(d);if(selected===key)return;selected=key;syncSelection();renderEditor()});
    file.className='deck-file';file.setAttribute('aria-pressed',String(selected===itemKey(d)));
    const info=labels.get(d);
    file.setAttribute('aria-label',info.accessible);
    if(info.description)file.setAttribute('aria-description',info.description);
    const thumb=el('img');thumb.className='doc-thumb';thumb.loading='lazy';thumb.alt='';thumb.setAttribute('aria-hidden','true');
    thumb.onerror=()=>{
      if(!thumb.isConnected)return;
      const fallback=el('span','DOC');fallback.className='doc-thumb-fallback';fallback.setAttribute('aria-hidden','true');
      thumb.replaceWith(fallback);
    };
    thumb.src=url(d.id,1);
    const main=el('span','');main.className='doc-main';
    main.append(el('strong',d.title||'未命名文稿'),el('small',[d.speaker,d.pages+' 页',info.code].filter(Boolean).join(' · ')));
    if(info.time)main.append(el('small',info.time));
    const badges=el('span','');badges.className='doc-badges';
    if(d.prepared){const plan=el('span','节目单');plan.className='doc-chip';plan.dataset.kind='plan';badges.append(plan)}
    const state=el('span','');state.className='doc-state';state.hidden=true;badges.append(state);
    file.append(thumb,main,badges);
    row.append(file);
    const side=el('span','');side.className='doc-side';
    if(view.grouped&&!d.prepared&&view.cues.length){
      const sel=el('select');sel.className='deck-relink';sel.setAttribute('aria-label','关联到环节：'+info.title);sel.title='归属环节';
      for(const c of view.cues)sel.add(new Option(c.title,c.id,false,c.id===d.cueId));
      if(!view.cues.some(c=>c.id===d.cueId))sel.add(new Option(d.cueTitle||'其他环节','',false,true));
      sel.onchange=()=>{const Cue=view.cues.find(c=>c.id===sel.value);if(Cue)relink(itemKey(d),Cue)};
      side.append(sel);
    }
    const edt=btn('编辑',()=>editDeck(d));edt.className='doc-edit';
    edt.setAttribute('aria-label','编辑 '+info.title);
    const del=btn('删除',()=>deleteDeck(d));del.className='doc-delete';
    del.setAttribute('aria-label','删除 '+info.title);
    side.append(edt,del);
    row.append(side);
    return row;
  }
  function groupHead(title,meta,count,index){
    const head=el('div','');head.className='doc-group-head';
    if(index){const idx=el('span',index);idx.className='doc-index';head.append(idx)}
    const name=el('h3',title),note=el('small',meta||''),total=el('span',String(count)+' 份');
    total.className='doc-count';head.append(name,note,total);
    return head;
  }
  function renderHub(){
    const {list,cues}=view, choices=cues.length?cues:[{id:'general',title:'本场会议',owner:''}];
    list.replaceChildren();
    if(!choices.some(c=>c.id===cueId))cueId=choices[0].id;
    const docs=available();
    const byCue=new Map();
    for(const d of docs){if(!byCue.has(d.cueId))byCue.set(d.cueId,[]);byCue.get(d.cueId).push(d)}
    const summary=el('div','');summary.className='doc-summary';
    const covered=choices.filter(c=>byCue.has(c.id)).length;
    if(document.body.dataset.guide&&!view.inline){
      summary.append(el('span','共 '+docs.length+' 份文档'));
    }else{
      summary.append(el('span',(view.rundownId?'本场':'演示')+' · '+choices.length+' 个环节'),
        el('span',docs.length+' 份文档'),el('span',covered+' 个环节已关联'));
    }
    list.append(summary);
    if(libraryPhase==='error'){
      const fault=el('div','');fault.className='doc-empty doc-load-error';fault.setAttribute('role','status');
      fault.append(el('span',libraryError||'未能加载文稿列表'),btn('重试',()=>loadLibrary()));list.append(fault);
    }else if(libraryPhase==='loading'&&!libraryLoaded&&!docs.length){
      const waiting=el('p','正在加载文稿…');waiting.className='doc-empty doc-loading';waiting.setAttribute('role','status');list.append(waiting);
    }
    const tools=el('div','');tools.className='deck-add';
    const filter=el('input','');filter.type='search';filter.className='doc-filter';
    filter.placeholder='搜索标题、讲者、环节或编号';filter.setAttribute('aria-label','过滤文档');filter.value=query;
    filter.oninput=()=>{query=filter.value.trim();applyFilter()};
    tools.append(filter);
    const cue=el('select');cue.setAttribute('aria-label','所属环节');
    for(const c of choices)cue.add(new Option(c.title,c.id,false,c.id===cueId));
    cue.onchange=()=>{cueId=cue.value};
    const who=el('input');who.placeholder='讲者姓名';who.maxLength=80;who.setAttribute('aria-label','讲者姓名');who.value=speaker;
    const file=el('input');file.type='file';file.accept='.ppt,.pptx,.pdf';file.multiple=true;file.hidden=true;
    const standalone=!!(document.body.dataset.guide&&!view.inline);
    const add=btn(standalone?'上传文档':'添加文稿',()=>file.click());
    add.classList.add('doc-upload-btn');
    who.placeholder=standalone?'讲者（可选）':'讲者姓名';
    who.oninput=()=>{speaker=who.value;add.disabled=standalone?busy:(busy||!speaker.trim())};
    const known=el('datalist');known.id='deck-speakers';
    for(const name of new Set(docs.map(d=>d.speaker)))if(name)known.append(new Option(name));
    who.setAttribute('list',known.id);add.disabled=standalone?busy:(busy||!speaker.trim());who.disabled=cue.disabled=busy;
    const targetCue=()=>standalone?{id:'',title:''}:(choices.find(c=>c.id===cueId)||choices[0]);
    file.onchange=()=>{const files=Array.from(file.files);if(files.length)upload(files,targetCue(),speaker);file.value='';};
    tools.addEventListener('dragover',e=>{if(!busy){e.preventDefault();tools.classList.add('is-dragover');}});
    tools.addEventListener('dragleave',()=>tools.classList.remove('is-dragover'));
    tools.addEventListener('drop',e=>{tools.classList.remove('is-dragover');if(busy)return;e.preventDefault();const files=Array.from(e.dataTransfer?.files||[]).filter(f=>/\.(ppt|pptx|pdf)$/i.test(f.name));if(files.length)upload(files,targetCue(),speaker);});
    tools.append(cue,who,known,add,file);
    const hint=el('small',standalone?'支持点击或拖拽上传 PPT、PPTX、PDF · 每份最多 32 MB、50 页':'PPT、PPTX 或 PDF · 每份最多 32 MB、50 页');tools.append(hint);
    list.append(tools);
    for(const [i,Cue] of choices.entries()){
      const group=el('section','');group.className='doc-group';
      const items=byCue.get(Cue.id)||[];
      group.append(groupHead(Cue.title,Cue.owner||'',items.length,String(i+1).padStart(2,'0')));
      if(!items.length){
        // 空环节只保留计数；只有当前选中的环节给一句空态，避免整页重复。
        if(Cue.id===cueId){const empty=el('p','本环节暂无文档');empty.className='doc-empty';group.append(empty)}
      }
      else for(const d of items)group.append(docRow(d));
      list.append(group);
    }
    const knownIds=new Set(choices.map(c=>c.id)),other=docs.filter(d=>!knownIds.has(d.cueId));
    if(other.length){
      const group=el('section','');group.className='doc-group';
      group.append(groupHead('其他文档','未关联本场环节',other.length,''));
      for(const d of other)group.append(docRow(d));
      list.append(group);
    }
    const noMatch=el('p','没有匹配的文档。');noMatch.className='doc-filter-empty';noMatch.hidden=true;list.append(noMatch);
    if(!docs.length&&libraryPhase==='ready'){const empty=el('p',view.rundownId?'本场还没有文档。添加 PPT / PDF，或在节目单里为环节配文稿。':'还没有文档。添加 PPT / PDF 后可在这里按环节查阅。');empty.className='doc-empty';list.append(empty)}
    if(report){const status=el('small',report);status.setAttribute('role','status');list.append(status)}
    applyFilter();paintStates();
  }
  function renderList(){
    if(!view)return;
    const {list,cues}=view;list.replaceChildren();
    const choices=cues.length?cues:[{id:'general',title:'本场会议',owner:''}];
    if(!choices.some(c=>c.id===cueId))cueId=choices[0].id;
    labels=describe(available());
    if(compact()){
      const docs=available(),d=active(),target=cues.find(c=>c.id===cueId);
      if(!target)return;
      if(view.lockedMaterial){
        list.append(el('span',d?labels.get(d).summary:'节目单文稿不可用'));
        return;
      }
      const file=el('input');file.type='file';file.accept='.ppt,.pptx,.pdf';file.hidden=true;
      const add=btn(d?'上传替换稿':'添加文稿',()=>file.click());add.disabled=busy;
      file.onchange=()=>{if(file.files?.length)upload([file.files[0]],target,target.owner||'')};
      if(!d){list.append(add,file)}
      else{
        const detail=el('details'),summary=el('summary',labels.get(d).summary);
        summary.className='deck-file';summary.title='选择或更换本环节预览文稿';
        detail.append(summary);
        if(docs.length>1){
          const picker=el('select');picker.setAttribute('aria-label','本环节文稿');
          picker.style.maxWidth='100%';
          for(const doc of docs)picker.add(new Option(labels.get(doc).option,itemKey(doc),false,itemKey(doc)===selected));
          picker.onchange=()=>{if(!picker.isConnected||!available().some(x=>itemKey(x)===picker.value))return;
            selected=picker.value;renderList();renderEditor();list.querySelector('summary')?.focus()};
          detail.append(picker);
        }
        detail.append(add,file);list.append(detail);
      }
      if(report){const status=el('small',report);status.setAttribute('role','status');list.append(status)}
      return;
    }
    if(view.inline){
      const docs=available().filter(d=>d.cueId===cueId);
      for(const d of docs){
        const pick=btn(labels.get(d).summary,()=>{selected=itemKey(d);renderList();renderEditor()});
        pick.className='deck-file';pick.setAttribute('aria-pressed',String(selected===itemKey(d)));pick.setAttribute('aria-label',labels.get(d).accessible);list.append(pick);
      }
      if(view.preparedOnly)return;
      const file=el('input');file.type='file';file.accept='.ppt,.pptx,.pdf';file.multiple=true;file.hidden=true;
      const add=btn('添加文稿',()=>file.click());add.disabled=busy;
      const target=choices.find(c=>c.id===cueId)||choices[0];
      file.onchange=()=>upload(Array.from(file.files),target,target.owner||'');
      const tools=el('div');tools.className='deck-add';tools.append(add,file,el('small','PPT、PPTX 或 PDF · 每份最多 32 MB、50 页'));
      list.append(tools);
      if(report){const status=el('small',report);status.setAttribute('role','status');list.append(status)}
      return;
    }
    renderHub();
  }
  function adoptLegacy(cues,rundownId){
    if(!rundownId)return;
    let changed=false;
    for(const d of decks){
      if(d.rundownId||!cues.some(c=>c.id===d.cueId&&c.title===d.cueTitle))continue;
      d.rundownId=rundownId;changed=true;
    }
    if(changed)persist();
  }
  loadLibrary();
  window.KunyuDecks={url,getCues,adoptLegacy,countForCue:(id,rundownId='')=>decks.filter(d=>d.cueId===id&&inRundown(d,rundownId)).length,libraryCues(rundownId=''){
    const cues=[...getCues()];
    for(const d of decks)if(inRundown(d,rundownId)&&!cues.some(c=>c.id===d.cueId))cues.push({id:d.cueId,title:d.cueTitle});
    return cues.length?cues:[{id:'general',title:'本场会议'}];
  },stats(rundownId=''){
    const docs=decks.filter(d=>!rundownId||!d.rundownId||inRundown(d,rundownId));
    return {docs:docs.length};
  },mount(options){
    view=options;query='';report='';
    prepared=options.cues.filter(c=>valid(c.deck)).map(c=>({...c.deck,prepared:true,
      cueId:c.id,cueTitle:c.title,speaker:c.owner||'',rundownId:options.rundownId||''}));
    if(options.cueId)cueId=options.cueId;
    if(options.inline){
      const d=available().find(d=>d.cueId===cueId);
      if(active()?.cueId!==cueId||(options.preparedOnly&&!compact()))selected=d?itemKey(d):'';
      // 取消临时修改或返回定稿时，不能沿用替换稿或上次的预览页。
      if(options.lockedMaterial&&d)positions.delete(itemKey(d));
    }else if(!active()){
      const d=available()[0];selected=d?itemKey(d):'';
    }
    renderList();renderEditor();
    if(libraryPhase==='error')loadLibrary();
  },refreshAction(){refreshAction?.()},refreshStates:paintStates,setFilter(value){query=String(value||'').trim();applyFilter()},relink,
  unmount(){view=null;prepared=[];labels.clear();refreshAction=null;query=''}};
})();
