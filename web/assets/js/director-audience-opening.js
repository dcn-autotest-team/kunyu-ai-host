/* Formal opening: keep sound and the playback receipt on the audience tab. */
(() => {
  'use strict';
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const validView=v=>Number.isFinite(v?.width)&&v.width>0&&Number.isFinite(v?.height)&&v.height>0;
  function isStagePath(pathname){
    return pathname==='/'||pathname.endsWith('/index.html');
  }
  function samePlan(win,target,plan){
    try{return matches(win,target,plan)}catch(_){return false}
  }
  function freshName(base,plan){
    const key=String(plan||'stage').replace(/[^A-Za-z0-9_-]/g,'').slice(-24);
    return base+'-'+key;
  }
  function take(href,plan,existing=null,features='',name='kunyu-flow-stage'){
    const target=new URL(href,location.href);
    if(target.origin!==location.origin||!isStagePath(target.pathname))throw Error('大屏入口不正确，未开会。');
    let win=existing;
    if(win && !samePlan(win,target,plan)){
      // Never navigate a window that belongs to another plan; open a fresh
      // window for this session instead of dead-ending the operator.
      win=null;
      name=freshName(name,plan);
    }
    if(!win){
      // 同一标签从首页/观众页跳进编导台时，window.name 可能仍是 kunyu-flow-stage；
      // 此时按名字 window.open 会命中当前编导台窗口本身，先把名字让出来再开大屏。
      if(window.name==='kunyu-flow-stage'||window.name===name){try{window.name=''}catch(_){}}
      win=features?window.open('',name,features):window.open('',name);
      if(win===window){
        try{window.name=''}catch(_){}
        win=features?window.open('',name,features):window.open('',name);
      }
      if(win===window)throw Error('大屏窗口名冲突，请刷新编导台后再点一次。');
      let occupied=false;
      try{
        const at=win.location.href;
        occupied=!!at&&at!=='about:blank'&&!matches(win,target,plan);
      }catch(_){/* cross-origin cannot be safely reused */}
      if(occupied){
        const alt=freshName(name,plan);
        win=features?window.open('',alt,features):window.open('',alt);
        if(!win||win.closed)throw Error('浏览器拦住了大屏。允许本站弹窗后再点开始。');
      }
    }
    if(!win||win.closed)throw Error('浏览器拦住了大屏。允许本站弹窗后再点开始。');
    try{
      if(win.location.href==='about:blank'&&win.opener===window&&!win.document.body?.childElementCount){
        // window.open 会复制 opener 的 sessionStorage；清掉从编导台继承的
        // 观众 ID，否则大屏与编导台预览 iframe 共用 viewer_id，预览刷新会
        // 把大屏的 RTC 连接当成旧观众连接关掉（画面冻结、播报无声）。
        try{win.sessionStorage.removeItem('kunyu_viewer_id_v1');}catch(_){}
        target.searchParams.set('show_control','1');if(plan)target.searchParams.set('rundown_id',plan);
        win.location.replace(target.href);
      }else if(!matches(win,target,plan)){
        throw Error('已有其他窗口使用大屏位置。请先确认该窗口；未覆盖、未开会。');
      }else{
        const url=new URL(win.location.href);
        const boundPlan=url.searchParams.get('rundown_id')||url.searchParams.get('rundown')||'';
        // Older big screens may have been opened without the v1 parameter, or
        // without this session's rundown binding. Reusing them as-is leaves a
        // tab that the server rejects as plan-less standby on every click.
        // This click authorizes one reload into the current control plane; an
        // explicit legacy (show_control=0) tab is still never overwritten.
        if(!url.searchParams.has('show_control')
            ||(plan&&boundPlan!==plan&&url.searchParams.get('show_control')!=='0')){
          url.searchParams.set('show_control','1');
          if(plan){url.searchParams.set('rundown_id',plan);}
          url.searchParams.delete('rundown');
          const from=win.document;
          win.location.replace(url.href);
          return {win,target,plan,clock:null,document:null,reloading:from};
        }
      }
    }catch(error){throw Error(error.name==='SecurityError'?'已有其他站点使用大屏窗口，未覆盖、未开会。':error.message);}
    return {win,target,plan,clock:null,document:null};
  }
  function matches(win,target,plan){
    const url=new URL(win.location.href);
    return url.origin===target.origin&&isStagePath(url.pathname)&&isStagePath(target.pathname)&&
      ['rundown_id','rundown'].every(k=>!url.searchParams.has(k)||url.searchParams.get(k)===plan)&&
      !url.searchParams.has('meeting_key')&&!url.searchParams.has('director_screen');
  }
  let stageFindMissingUntil=0;
  function stageHere(){
    try{
      const ts=Number(localStorage.getItem('kunyu_stage_here_v1')||0);
      return Number.isFinite(ts)&&ts>0&&Date.now()-ts<180000;
    }catch(_){return false}
  }
  function isReusableStageWin(win,plan){
    if(!win||win===window)return false;
    try{
      if(win.closed)return false;
      const href=String(win.location.href||'');
      if(!href||href==='about:blank')return false;
      const url=new URL(href);
      if(url.origin!==location.origin||!isStagePath(url.pathname))return false;
      if(plan&&['rundown_id','rundown'].some(k=>url.searchParams.has(k)&&url.searchParams.get(k)!==plan))return false;
      if(url.searchParams.has('meeting_key')||url.searchParams.has('director_screen'))return false;
      return true;
    }catch(_){return false;}
  }
  // Locate an already-open stage window in this browser without navigating it.
  // First reuse window.opener if the console was launched from the audience
  // homepage (/ or /index.html), then probe the named window only while that
  // page reports itself in this browser (another device's stage must not cause
  // a blank popup on every advance).
  function find(plan,name='kunyu-flow-stage'){
    try{
      if(isReusableStageWin(window.opener,plan))return window.opener;
    }catch(_){}
    if(Date.now()<stageFindMissingUntil||!stageHere())return null;
    let win;
    try{win=window.open('',name);}catch(_){return null;}
    if(!win||win===window)return null;
    try{
      if(win.closed)return null;
      const href=String(win.location.href||'');
      if(href==='about:blank'){
        try{if(win.opener===window&&!win.document.body?.childElementCount)win.close();}catch(_){}
        stageFindMissingUntil=Date.now()+60000;
        return null;
      }
      return isReusableStageWin(win,plan)?win:null;
    }catch(_){return null;}
  }
  function loadState(win){
    try{const v=win.__kunyuShowAgentLoad;return v&&typeof v==='object'?v:null;}catch(_){return null;}
  }
  function controlIssue(r){
    const text=String(r?.control_error||'').slice(0,160);
    if(Number(r?.control_error_code)===4403||/same-origin Origin|4403|origin/i.test(text))
      return '服务器的来源校验拒绝了播控连接（4403）。请从这个公网入口打开大屏，不要换成内网地址；仍失败请让运维核对公网入口。';
    return text?'服务器拒绝了播控连接：'+text+'。':'请检查网络，或在大屏标签刷新。';
  }
  function read(target,s){
    const {win}=target;
    let background=false;
    const reject=(reason,fatal=false,extra=null)=>{target.clock=null;return {reason,fatal,background,...(extra||{})};};
    try{
      if(win.closed)return reject('大屏已关闭，未开会。',true);
      if(win.location.href==='about:blank'&&!target.document)return reject('观众标签还没打开，请检查浏览器弹窗或页面加载。');
      if(!matches(win,target.target,target.plan))return reject('大屏已切换，未开会。',true);
      const doc=win.document;
      if(target.reloading){
        if(doc===target.reloading)return reject('观众大屏正在切换到本场新版播控…请保持大屏打开。');
        target.reloading=null;
      }
      if(target.document&&target.document!==doc)return reject('大屏已刷新，请重新开始。',true);
      if(!win.ShowAgent?.status){
        let forced='';
        try{forced=new URL(win.location.href).searchParams.get('show_control')||'';}catch(_){/* keep the last reason */}
        const load=loadState(win);
        if(forced==='0'||load?.state==='legacy'||win.StageControl){
          const older=load?.reason==='show_agent_load_failed'?
            '大屏打开的是旧版播控（新版脚本加载失败后已回退），本次未开会。请关闭这个观众标签，再点「重试大屏开场」。':
            '大屏打开的是旧版播控，本次未开会。请关闭这个观众标签，再点「重试大屏开场」。';
          return reject(older,true);
        }
        if(load?.state==='retrying')
          return reject('观众页的新版播控加载失败，正在自动重试…请保持大屏打开。');
        if(load?.state==='loading')
          return reject('观众页正在加载新版播控（网络较慢）…请保持大屏打开。');
        if(load?.state==='executed')
          return reject('观众页的新版播控脚本没有接管本页（可能是旧缓存）。请在大屏刷新后重试。');
        return reject('观众页未加载播控。请在大屏刷新；仍不行就关闭这个观众标签，再点「重试大屏开场」。');
      }
      target.document=doc;
      const r=win.ShowAgent.status();
      if(r.viewer||r.role==='viewer')return reject('这个窗口是旁观屏，未接管其他正在使用的大屏。',true);
      if(!r.accepted||r.role!=='stage'||r.page!=='index.html'||r.transport!=='ws')
        return reject('观众页已打开，但播控没连上。'+controlIssue(r));
      if(!validView(r.viewport))return reject('观众大屏画面不可见。请还原或放大大屏窗口。');
      if(!s.stage?.online||s.stage.stale||!validView(s.stage.viewport))
        return reject('服务器还没收到观众大屏确认。请检查大屏连接或网络。');
      if(!Number.isSafeInteger(s.revision)||r.applied_revision!==s.revision||s.stage.applied_revision!==s.revision)
        return reject('观众大屏还没同步本场节目。请保持大屏打开，等画面更新。');
      // Live page truth decides background/foreground. A stale server
      // viewport.visible=false must never force the impossible background
      // proof (doc.hidden===true) on a visible page and dead-end the desk.
      background=doc.hidden===true||r.viewport?.visible===false;
      const avatar=s.avatar||{};
      if(r.conn==='idle'&&!r.sessionid&&avatar.desired==='disconnected'&&avatar.conn==='idle'&&!avatar.sessionid){
        target.clock=null;return {prepare:true,doc,background,reason:'大屏的主持人画面还未连接。'};
      }
      // A fallback image or an in-progress handshake cannot license a restart.
      // Both sides must report a lost connection for the exact primary receiver.
      const down=conn=>['idle','disconnected','failed','closed'].includes(conn);
      if(avatar.desired==='connected'&&down(r.conn)&&down(avatar.conn)&&
        (r.sessionid||null)===(avatar.sessionid||null)&&!r.speaking&&!avatar.speaking&&
        r.video?.presented!==true&&avatar.video?.presented!==true){
        target.clock=null;return {reconnect:true,doc,background,reason:'大屏的实时连接已断开，请在观众大屏核对连接。'};
      }
      // Choose the channel by actual evidence, not the server's mode label.
      // A stale "lowband" mode must not hide a working WebRTC receiver, and
      // an active low-band fallback must not be mistaken for real time.
      const low=r.lowband||{};
      if(low.active){
        const now=Date.now();
        const fresh=at=>Number.isFinite(at)&&at<=now&&now-at<=1800;
        const frameFresh=fresh(low.frame_at)&&
          ['live','render','stage'].includes(low.frame_source);
        const audioFresh=fresh(low.audio_at)&&
          Number(low.audio_packets)>0;
        if(!frameFresh)return reject('低带宽大屏没有新画面，未开会。请恢复舞台帧或实时连接。');
        if(!audioFresh)return reject('低带宽大屏音频断流，未开会。请检查大屏声音。');
        if(!low.audio_connected||!low.audio_running||r.server_muted!==false||r.output_local_muted!==false)
          return reject('低带宽大屏声音尚未播放，请在大屏检查声音。');
        target.lowbandClock??={};
        target.waitingBackgroundAt=null;target.waitingBackgroundKey=null;
        return {ok:true,clock:target.lowbandClock,doc,receiver:'',background,foreground:!background,lowband:true};
      }
      const v=r.video,a=doc.getElementById('audio');
      const picture=doc.getElementById(r.bigscreen?'bigscreenVideo':'video');
      if(r.conn!=='connected'||!picture||
         picture.paused||picture.ended||picture.readyState<2||!(picture.videoWidth>2&&picture.videoHeight>2))
        return reject('大屏画面通道未确认：既没有低带宽新鲜帧/音频，也没有实时回执。请检查大屏画面和声音。');
      if(r.sessionid&&avatar.sessionid&&r.sessionid!==avatar.sessionid){
        // The stage page is still attached to a previous programme session (for
        // example after a meeting ended/restarted). Reconnect its media in
        // place first: reloading the document drops the user's autoplay
        // permission and leaves #audio paused on the new page, so the next
        // 「开始会议」 fails with “大屏声音尚未播放”.
        if(!s.meeting?.running){
          const now=Date.now();
          if(!target.sessionSyncAt||now-target.sessionSyncAt>=1500){
            const reconnect=win.kunyuReconnectStageMedia||win.start;
            if(typeof reconnect==='function'){
              try{
                target.sessionSyncAt=now;target.clock=null;target.preMeeting=null;
                target.lowbandClock=null;target.waitingBackgroundAt=null;target.waitingBackgroundKey=null;
                reconnect.call(win);
                return {reason:'大屏正在切换到本场节目会话…',background};
              }catch(_){/* fall back to one reload below */}
            }
            if(typeof reconnect!=='function'&&!target.sessionReloaded){
              target.sessionReloaded=true;
              try{
                target.reloading=doc;target.document=null;target.clock=null;target.preMeeting=null;
                target.lowbandClock=null;target.waitingBackgroundAt=null;target.waitingBackgroundKey=null;
                win.location.reload();
                return {reason:'大屏仍连接上一场节目，正在刷新大屏并重连…',background};
              }catch(_){/* cross-origin or closed; report below */}
            }
          }
          return {reason:'大屏正在切换到本场节目会话…',background};
        }
        return reject('大屏已连接到别的节目会话，未开会。请刷新大屏。',true);
      }
      const b=r.opening_background;
      const fresh=(age,limit)=>Number.isFinite(age)&&age>=0&&age<=limit;
      const backgroundOK=background&&doc.hidden===true&&r.viewport?.visible===false&&
        /^[0-9a-f]{32}$/.test(b?.receiver||'')&&b.width===picture.videoWidth&&b.height===picture.videoHeight&&
        Number.isSafeInteger(b.frames)&&b.frames>0&&fresh(b.frame_age_ms,1800)&&fresh(b.audio_age_ms,1600);
      const foregroundOK=!background&&(v?.presented===true||Number(v?.frames)>0)&&v.width>2&&v.height>2&&
        (!Number.isFinite(v?.last_frame_age_ms)||fresh(v.last_frame_age_ms,5999));
      const who=win.__kunyuViewerAudio,stream=a?.srcObject,track=stream?.getAudioTracks?.().find(t=>t.readyState==='live'&&t.enabled&&!t.muted);
      if(!a||a.paused||a.ended||a.muted||a.volume<=0||a.readyState<2||!Number.isFinite(a.currentTime)||
          r.muted!==false||r.server_muted!==false||r.output_local_muted!==false||who?.avatarOwnerMuted||who?.localMuted||who?.owner===false&&!who.override)
        return reject('大屏声音尚未播放。若浏览器拦截，请在大屏点「开启声音」。');
      if(!background)target.waitingBackgroundAt=null;
      const then=performance.now();
      const now=then,time=a.currentTime;
      let c=target.clock;
      if(!c||c.stream!==stream||c.track!==track||c.audio!==a||c.sid!==r.sessionid||time<c.time){
        c=target.clock={stream,track,audio:a,sid:r.sessionid,time,at:now,start:now,progress:0};
      }
      if(time>c.time){c.progress+=time-c.time;c.time=time;c.at=now;}
      const audioLive=now-c.at<=1600;
      const audioProgress=audioLive&&c.progress>=.12&&now-c.start>=160;
      // Pre-meeting only: a leftover non-live overlay (e.g. title card) may
      // cover the stage while the receiver still decodes fresh frames and the
      // audio clock advances. Prove both before opening; never accept a paused
      // audio element, a stalled counter, or a disconnected/mismatched session.
      let backgroundProgress=false;
      if(background&&!backgroundOK){
        const frames=Number.isFinite(v?.frames)?v.frames:null;
        const dimsOk=Number(v?.width)>2&&Number(v?.height)>2;
        const frameAgeOk=!Number.isFinite(v?.last_frame_age_ms)||fresh(v.last_frame_age_ms,2500);
        const eligible=s.meeting?.running!==true&&r.conn==='connected'&&
          avatar.conn==='connected'&&!!r.sessionid&&r.sessionid===avatar.sessionid&&
          frames!==null&&frames>0&&dimsOk&&v?.stalled!==true&&frameAgeOk;
        const key=(r.sessionid||'')+'|'+(s.meeting?.instance_id||'');
        if(!eligible){
          target.preMeeting=null;
        }else{
          let mark=target.preMeeting;
          if(!mark||mark.key!==key||frames<mark.frames0||frames<mark.last){
            mark=target.preMeeting={key,frames0:frames,at:then,last:frames,verified:false,verifiedAt:0};
          }
          mark.last=frames;
          if(!mark.verified&&frames>mark.frames0&&then-mark.at>=1200){
            mark.verified=true;mark.verifiedAt=then;
          }
          if(mark.verified&&then-mark.verifiedAt<=5000&&frames>mark.frames0)backgroundProgress=true;
        }
      }else target.preMeeting=null;
      // A hidden/minimized browser tab throttles timers/compositing and can
      // freeze decoder counters or an idle audio element's clock. During a live
      // meeting, audio element readiness + a bound live RTC/media element are
      // the durable proof; the picture resumes when the window returns to the
      // foreground. Paused, muted or disconnected media still refuses above.
      const liveMedia=s.meeting?.running===true&&r.conn==='connected'&&
        r.video?.paused!==true&&Number(r.video?.ready_state)>=2&&
        Number(r.video?.width)>2&&Number(r.video?.height)>2&&
        avatar.desired==='connected'&&avatar.conn==='connected'&&
        !!r.sessionid&&r.sessionid===avatar.sessionid&&
        !!picture?.srcObject?.getVideoTracks?.().some(t=>t.readyState==='live'&&t.enabled);
      const liveBackground=background&&liveMedia;
      if(background&&!backgroundOK&&!backgroundProgress&&!liveBackground){
        const key=(r.sessionid||'')+'|'+(b?.receiver||'');
        if(target.waitingBackgroundKey!==key){
          target.waitingBackgroundKey=key;target.waitingBackgroundAt=then;
        }
        target.waitingBackgroundAt??=then;
        // Keep the audio clock sample across polls; a hidden tab may need a
        // few ticks before it can prove audible progress.
        target.clock=c;
        return {reason:then-target.waitingBackgroundAt<1900?'正在核对观众大屏的实际播放…':
          '浏览器未确认大屏继续出画或发声。请切到大屏检查播放，再重试。',fatal:false,background,background_stalled:true};
      }
      if(!background&&!foregroundOK)return reject('尚未收到大屏的新画面，请检查播放。');
      target.waitingBackgroundAt=null;target.waitingBackgroundKey=null;
      if(!background)target.preMeeting=null;
      if(liveBackground)return {ok:true,clock:c,doc,receiver:'',background,foreground:false,webrtc:true};
      if(!audioLive){target.clock=null;return {reason:'正在等待大屏声音恢复…',background,foreground:!background};}
      return audioProgress?{ok:true,clock:c,doc,receiver:backgroundOK?b.receiver:'',background,foreground:!background,webrtc:true}:
        {reason:'正在等待大屏播放…',background,foreground:!background};
    }catch(_){return reject('无法确认这个大屏窗口，未开会。',true);}
  }
  // The full console's #rbStageOpen anchor (target=kunyu-flow-stage rel=noopener)
  // used to navigate/reload a playing stage or spawn a second one. Reuse it only
  // when it already matches, focus it, and never navigate it again.
  function openStageLink(event){
    const link=document.getElementById('rbStageOpen');
    if(!link)return;
    if(event&&(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey))return;
    if(typeof window.directorStageEntry==='function'&&
       !window.directorStageEntry(window.KunyuRehearsal?.status?.()||{},window.KunyuRehearsal?.state||{}).open){
      if(event)event.preventDefault();
      return;
    }
    try{
      const url=new URL(link.href,location.href);
      url.searchParams.set('show_control','1');
      const plan=window.__kunyuStageTarget?.()||window.KunyuRehearsalPlan?.lastRundown?.()||'';
      if(plan)url.searchParams.set('rundown_id',plan);
      else{url.searchParams.delete('rundown_id');url.searchParams.delete('rundown')}
      link.href=url.href;
      if(event)event.preventDefault();
      const target=take(url.href,plan||'');
      try{target.win.focus?.();}catch(_){}
    }catch(err){
      if(event)event.preventDefault();
      try{window.note?.(err?.message||'大屏窗口未打开。请允许弹窗后再试。','error');}catch(_){}
    }
  }
  function wireStageLink(){
    const link=document.getElementById('rbStageOpen');
    if(link&&link.onclick!==openStageLink)link.onclick=openStageLink;
  }
  wireStageLink();
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',wireStageLink,{once:true});
  window.KunyuAudienceOpening={take,read,wait,find};
})();
