/* One local cursor. Never synthesize a stage command, change the saved plan or
 * infer attendance from an HTTP 200. The existing board alone advances a live cue. */
(() => {
  'use strict';
  if (!guidedEntry) return;
  const desk = document.createElement('section');
  desk.id = 'directorGuide';
  desk.setAttribute('aria-label', '会议助手');
  desk.innerHTML = `
    <div class="dg-head">
      <strong id="guideMode"></strong>
      <button type="button" id="guideAdvanced" aria-controls="studioLayout">专业台</button>
    </div>
    <ol class="dg-steps" aria-label="主持步骤">
      <li>本机彩排</li><li>开会准备</li><li>正式主持</li><li>会议纪要</li>
    </ol>
    <div class="dg-card">
      <div class="dg-summary"><span id="guidePlan"></span><button type="button" id="guideEdit">编辑节目单</button></div>
      <div class="dg-cue">
        <div id="guidePicture">
          <img id="guideWings" src="assets/a924-stage-poster.webp" alt="小泰双翼示意图">
          <div class="kt-title-card" id="guideCard" hidden><b></b></div>
          <span id="guideMaterial"></span>
        </div>
        <div class="dg-copy">
          <div id="guidePosition"></div>
          <h2 tabindex="-1" id="guideTitle" aria-live="polite"></h2>
          <p id="guideScript"></p>
          <div id="guideFollowing"></div>
        </div>
      </div>
      <div class="dg-listen">
        <button type="button" id="guideAudio">试听样音</button>
        <span role="status" id="guideAudioState"></span>
      </div>
      <p id="guideStatus" role="status"></p>
      <div class="dg-actions">
        <button type="button" id="guideBack">上一步</button>
        <button type="button" id="guideNext" class="primary"></button>
        <a id="guideHost" class="primary" target="_blank" rel="noopener" hidden>去开会准备</a>
      </div>
      <button type="button" id="guideFinish">结束彩排，准备开会</button>
    </div>`;
  $('studioHead').before(desk);
  const steps = [...desk.querySelectorAll('.dg-steps li')];
  const show = (id,value) => { $(id).hidden=!value; };
  function text(id,value) {
    const node=$(id);
    if (node.textContent!==value) node.textContent=value;
  }
  let full=false, phase='unknown', plan=cues, cursor=0, step='intro', busy=false, pending='';
  let sample=null, sampleTimer=0, sampleFailed=false, voice='', failedImage=false, activeAction='', drawnCard=null;
  const status = () => KunyuRehearsal.status();
  const onAir = () => phase==='discussing'||phase==='closing'||phase==='uncertain';
  const selectedPlan = () => !!rundownId&&acceptedCues===cues&&!rundownProblem;
  const playable = () => cues.filter(c=>Number(c.minutes)>0);
  function stopSample() {
    const clip=sample;
    sample=null;sampleFailed=false;
    clearTimeout(sampleTimer);sampleTimer=0;
    if(clip){clip.onended=clip.onerror=clip.ontimeupdate=null;clip.pause();clip.removeAttribute('src');clip.load();}
    text('guideAudio','试听样音');
    text('guideAudioState','');
  }
  $('guideAudio').onclick=async()=>{
    if(sample){stopSample();return}
    if(document.body.dataset.guide!=='local'||!Object.hasOwn(voiceSamples,voice))return;
    const clip=sample=new Audio('./assets/demo-voice-samples/'+voice+'.wav');
    let progressed=0;
    const failed=message=>{
      if(sample!==clip)return;
      stopSample();sampleFailed=true;
      text('guideAudio','重新试听');
      text('guideAudioState',message);
    };
    const deviceError=()=>failed('样音未能播放。请检查本机声音设置后重试。');
    const watch=()=>{
      clearTimeout(sampleTimer);
      sampleTimer=setTimeout(()=>failed('样音没有播放进度。请检查本机声音设置后重试。'),5000);
    };
    clip.onerror=deviceError;
    clip.onended=()=>{if(sample===clip)stopSample();};
    clip.ontimeupdate=()=>{
      if(sample!==clip||clip.paused||clip.error||clip.currentTime<=progressed)return;
      progressed=clip.currentTime;
      watch();
      // Some sinks resolve play() and emit playing just before they fail.
      if(progressed>=0.15)text('guideAudioState','仅本机播放 · '+voiceSamples[voice]);
    };
    text('guideAudio','停止试听');
    text('guideAudioState','正在加载样音…');
    watch();
    try{await clip.play();}catch(_){deviceError();}
  };
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stopSample();});
  window.addEventListener('pagehide',stopSample);
  $('guideWings').onerror=()=>{failedImage=true;show('guideWings',false);};
  function drawCue(list){
    const i=step==='ready'?0:cursor, cue=list[i], next=list[i+1];
    const chosen=preparedHost();
    const example=!selectedPlan();
    const name=example?'示例节目单':'本场节目单';
    text('guidePlan',name+' · '+list.length+' 项 · '+list.reduce((sum,c)=>sum+Number(c.minutes),0)+' 分钟');
    const position=step==='ready'?'开场预览':step==='intro'?'首项预览':'彩排 '+(i+1)+' / '+list.length;
    text('guidePosition',cue?position+' · '+cue.minutes+' 分钟':'暂无可彩排环节');
    text('guideTitle',cue?.title||'请先编辑节目单');
    text('guideScript',cue?.content?.trim()||(cue?'未填串词，按现场安排推进。':''));
    text('guideFollowing',next?'下一项：'+next.title:cue?'最后一项':'');
    const card=cue&&!cue.deck&&cue.kind!=='fixed';
    const wings=cue&&!cue.deck&&!card&&(example||chosen?.avatar_id==='a924-glide-b'||presenterDraft()==='a924-glide-b');
    show('guideWings',wings&&!failedImage);
    show('guideCard',card);
    if(card&&drawnCard!==cue)window.KunyuTitleCard?.paint($('guideCard'),cue.title,cue.titleStyle);
    drawnCard=card?cue:null;
    text('guideMaterial',cue?.deck?'演示文稿 · '+cue.deck.title+' · 第 '+cue.deck.startPage+' 页':
      !cue?'请先添加环节':card?'标题卡'+(cue.owner?' · '+cue.owner:''):wings&&!failedImage?'小泰 · 形象示意':'数字人 · 以节目设置为准');
    const sound=chosen?.voice||'zh_meet_f01';
    if(voice!==sound){stopSample();voice=sound;}
    show('guideAudio',Object.hasOwn(voiceSamples,voice));
    if(!sample&&!sampleFailed)
      text('guideAudioState',!Object.hasOwn(voiceSamples,voice)?'此音色暂无本机样音':
        chosen?.voice?'仅本机 · '+voiceSamples[voice]:'仅测试本机声音，不更改音色');
  }
  function recommend(st,live){
    if(step==='intro')return ['begin','开始本机彩排','仅在这台设备预览，不会收音或上屏。'];
    if(step==='preview'){
      return cursor+1<playable().length?['next','预览下一项','本机彩排，不影响观众。']:
        ['finish','结束彩排，准备开会','最后一步仍在本机，不会自动开会。'];
    }
    if(!st.connected||st.continuityPending||st.lastError||phase==='unknown'||live.meeting?.running||
       window.KunyuDirectorMeetingReturn?.initialSettled===false)
      return ['check','重新检查','尚未确认会议和播控状态，请稍后重试。'];
    if(meetingWorkspaceKey||rundownProblem||window.KunyuRehearsalPlan?.unsynced())
      return ['more','核对本场节目单','请在专业台核对本场节目单，暂不操作大屏。'];
    if(!selectedPlan())
      return ['edit','确认本场节目单','示例不能直接开会。请在编辑器中保存本场节目单。'];
    if(KunyuRehearsal.authRequired)
      return ['check','重新检查授权','还没有播控权限。请从已授权的编导台进入。'];
    if(!st.writable){
      if(st.lease)return ['check','重新检查控制权','另一位编导正在控制，请先联系对方交还播控。'];
      return ['rbAcquire','申请接管播控','接管需要确认。不会自动开始会议或收音。'];
    }
    if(rehearsalSafe()||live.audio?.muted||live.program?.scene==='blackout')
      return ['more','检查现场输出','画面或声音已关闭。请先核对现场，勿直接开会。'];
    const entry=directorStageEntry(st,live);
    if(entry.open)return $('rbStageOpen').hidden?['check','重新检查大屏','大屏未就绪，请将投屏页切回前台。']:
      ['rbStageOpen','打开大屏','请在投屏设备打开大屏，或在本机打开。'];
    if(needsPreparedFace())return ['more','核对待播主持人','已沿用彩排人选，请核对后手动确认上屏。'];
    if(entry.prepare)return ['rbConnect','连接数字人','本场还未开始，先连接画面。'];
    if(entry.reconnect)return ['rbReconnect','重连画面','尚未确认出画，请检查大屏。'];
    if(live.stage?.output_local_muted===true)
      return ['check','重新检查声音','请先在大屏设备上取消静音。'];
    if(directorSurfaceHint(live)||!directorFrameFresh(live))
      return ['check','重新检查画面','还没有收到大屏画面确认，请核对后再开会。'];
    const link=document.querySelector('#list [data-v="hostlink"]');
    if(!link||link.hidden||!link.hasAttribute('href')||link.getAttribute('aria-disabled')==='true')
      return ['check','重新检查节目单','本场节目单尚未就绪。'];
    return ['host','去确认开会方式','在新页面确认收音和开会方式。开会后回到这里推进下一项。',link.href];
  }
  function sync(current){
    if(current)phase=current;
    if(cues!==plan){
      plan=cues;cursor=0;pending='';step='intro';stopSample();
    }
    const st=status(), live=KunyuRehearsal.state||{};
    const mode=phase==='ended'?'ended':onAir()?'live':step==='ready'?'ready':'local';
    if(sample&&(full||mode!=='local'))stopSample();
    const body=document.body, previous=body.dataset.guide;
    if(full)delete body.dataset.guide;
    else if(previous!==mode){
      body.dataset.guide=mode;
      if(mode==='local')document.dispatchEvent(new Event('kunyu:director-local-preview'));
    }
    body.classList.toggle('dg-control',!full&&st.writable);
    desk.classList.toggle('dg-full',full);
    text('guideAdvanced',full?'返回简洁版':'专业台');
    if(full)return;
    const pos=['local','ready','live','ended'].indexOf(mode);
    steps.forEach((node,i)=>{
      if(i===pos)node.setAttribute('aria-current','step');else node.removeAttribute('aria-current');
    });
    text('guideMode',mode==='ended'?'本场已结束':mode==='live'?
      (phase==='uncertain'?'会议状态待核对':phase==='closing'?'会议收尾中':st.writable?'正式主持 · 操作影响观众':'正式主持 · 只读查看'):
      mode==='ready'?(st.writable?'开会准备 · 已接管播控':'开会准备 · 未接管'):st.writable?'本机彩排 · 已持有播控':'本机彩排 · 不影响观众');
    if(mode==='live'||mode==='ended')return;
    const list=playable();
    drawCue(list);
    show('guideEdit',!meetingWorkspaceKey&&!live.meeting?.running);
    const [action,label,hint,href]=list.length?recommend(st,live):
      [meetingWorkspaceKey||live.meeting?.running?'more':'edit','编辑节目单','需要至少一个有时长的环节。'];
    if(action!==activeAction)pending='';
    activeAction=action;
    text('guideStatus',busy?'正在核对，请稍候…':pending||hint);
    text('guideNext',label);
    show('guideBack',step!=='intro');
    show('guideFinish',step==='preview'&&cursor+1<list.length);
    show('guideNext',action!=='host');
    show('guideHost',action==='host'&&!busy);
    if(href){if($('guideHost').href!==href)$('guideHost').href=href;text('guideHost',label);}
    else $('guideHost').removeAttribute('href');
    const target=action.startsWith('rb')&&$(action);
    $('guideNext').disabled=busy||!!(target&&(target.disabled||target.hidden));
    if(busy)$('guideNext').setAttribute('aria-busy','true');else $('guideNext').removeAttribute('aria-busy');
    for(const id of ['guideBack','guideFinish','guideEdit','guideAdvanced'])$(id).disabled=busy;
  }
  function focusStep(){
    const title=$('guideTitle');
    title.focus({preventScroll:true});
    $('guideScript').scrollTop=0;
    if(desk.getBoundingClientRect().top<0)desk.scrollIntoView({block:'start'});
  }
  function setStep(value,index=cursor){
    stopSample();step=value;cursor=index;pending='';sync();focusStep();
  }
  function toggleFull(){
    if(busy)return;
    if(full){
      if(!$('diagView').hidden)closeDiag();
      if(tab!=='agenda'||side!=='edit')document.querySelector('[data-tab="agenda"]').click();
    }
    full=!full;sync();agendaBoard?.render();
    $('guideAdvanced').focus({preventScroll:true});window.scrollTo({top:0});
  }
  $('guideAdvanced').onclick=toggleFull;
  $('guideBack').onclick=()=>{
    if(step==='ready')setStep('preview');
    else if(cursor>0)setStep('preview',cursor-1);
    else setStep('intro',0);
  };
  $('guideEdit').onclick=()=>{if(!onAir()&&!meetingWorkspaceKey&&!KunyuRehearsal.state?.meeting?.running){stopSample();openDesk();}};
  async function finish(){
    if(busy||step!=='preview'||onAir())return;
    const before=cues;
    stopSample();
    if(!await KunyuDialog.ask('转到开会准备？','保留本场节目单。接管播控、上屏和开始会议都需另行确认。','准备开会',{cancelLabel:'继续彩排'}))return;
    if(before!==cues||onAir()||phase==='ended')return;
    setStep('ready');
  }
  $('guideFinish').onclick=finish;
  $('guideHost').onclick=event=>{
    const target=$('guideHost').href;
    sync();
    if(activeAction!=='host'||onAir()||full||busy||phase==='ended'||target!==$('guideHost').href)
      event.preventDefault();
  };
  $('guideNext').onclick=async event=>{
    const action=activeAction;
    if(busy||full||onAir()||phase==='ended'||document.querySelector('dialog[open]'))return;
    sync();
    if(action!==activeAction||$('guideNext').disabled)return;
    if(action==='begin')return setStep('preview',0);
    if(action==='next')return setStep('preview',cursor+1);
    if(action==='finish')return finish();
    if(action==='edit')return $('guideEdit').click();
    if(action==='more')return toggleFull();
    if(action==='check'){
      busy=true;pending='';sync();
      try{await Promise.all([KunyuRehearsal.freshState(),agendaBoard?.refresh()]);}
      catch(_){pending='暂时无法核对，请检查连接后重试。';}
      finally{busy=false;sync();}
      return;
    }
    if(action==='rbStageOpen')return $('rbStageOpen').onclick(event);
    if(['rbAcquire','rbConnect','rbReconnect'].includes(action))$(action).click();
  };
  window.KunyuDirectorGuide={sync};
  sync();
  agendaBoard?.render();
})();
