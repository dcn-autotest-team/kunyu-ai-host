/* Formal opening: keep sound and the playback receipt on the audience tab. */
(() => {
  'use strict';
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const validView=v=>Number.isFinite(v?.width)&&v.width>0&&Number.isFinite(v?.height)&&v.height>0;
  function take(href,plan){
    const target=new URL(href,location.href);
    if(target.origin!==location.origin||!target.pathname.endsWith('/index.html'))throw Error('大屏入口不正确，未开会。');
    const win=window.open('','kunyu-flow-stage');
    if(!win||win.closed)throw Error('浏览器拦住了大屏。允许本站弹窗后再点开始。');
    try{
      if(win.location.href==='about:blank'&&win.opener===window&&!win.document.body?.childElementCount){
        target.searchParams.set('show_control','1');target.searchParams.set('rundown_id',plan);
        win.location.replace(target.href);
      }else if(!matches(win,target,plan)){
        throw Error('已有其他窗口使用大屏位置。请先确认该窗口；未覆盖、未开会。');
      }
    }catch(error){throw Error(error.name==='SecurityError'?'已有其他站点使用大屏窗口，未覆盖、未开会。':error.message);}
    return {win,target,plan,clock:null,document:null};
  }
  function matches(win,target,plan){
    const url=new URL(win.location.href);
    return url.origin===target.origin&&url.pathname===target.pathname&&
      ['rundown_id','rundown'].every(k=>!url.searchParams.has(k)||url.searchParams.get(k)===plan)&&
      !url.searchParams.has('meeting_key')&&!url.searchParams.has('director_screen');
  }
  function read(target,s){
    const {win}=target;
    const reject=(reason,fatal=false)=>{target.clock=null;return {reason,fatal};};
    try{
      if(win.closed)return reject('大屏已关闭，未开会。',true);
      if(win.location.href==='about:blank'&&!target.document)return reject('观众标签还没打开，请检查浏览器弹窗或页面加载。');
      if(!matches(win,target.target,target.plan))return reject('大屏已切换，未开会。',true);
      const doc=win.document;
      if(target.document&&target.document!==doc)return reject('大屏已刷新，请重新开始。',true);
      if(!win.ShowAgent?.status){
        if(new URL(win.location.href).searchParams.get('show_control')==='0')
          return reject('大屏打开的是旧版播控，本次未开会。请关闭这个观众标签，再点「重试大屏开场」。',true);
        return reject('观众页未加载播控，请在观众标签刷新后重试。');
      }
      target.document=doc;
      const r=win.ShowAgent.status();
      if(r.viewer||r.role==='viewer')return reject('这个窗口是旁观屏，未接管其他正在使用的大屏。',true);
      if(!r.accepted||r.role!=='stage'||r.page!=='index.html'||r.transport!=='ws')
        return reject('观众页已打开，但播控没连上。请检查网络，或在大屏标签刷新。');
      if(!validView(r.viewport))return reject('观众大屏画面不可见。请还原或放大大屏窗口。');
      if(!s.stage?.online||s.stage.stale||!validView(s.stage.viewport))
        return reject('服务器还没收到观众大屏确认。请检查大屏连接或网络。');
      if(!Number.isSafeInteger(s.revision)||r.applied_revision!==s.revision||s.stage.applied_revision!==s.revision)
        return reject('观众大屏还没同步本场节目。请保持大屏打开，等画面更新。');
      const background=doc.hidden===true||r.viewport?.visible===false||s.stage.viewport?.visible===false;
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
      const v=r.video,a=doc.getElementById('audio');
      const picture=doc.getElementById(r.bigscreen?'bigscreenVideo':'video');
      if(r.conn!=='connected'||!r.sessionid||r.sessionid!==avatar.sessionid||!picture||
         picture.paused||picture.ended||picture.readyState<2||!(picture.videoWidth>2&&picture.videoHeight>2))
        return reject(s.stage?.mode==='lowband'?
          '大屏现在只有低带宽预览。请在大屏重新连接，实时画面和声音恢复后才能开会。':
          '观众页已连接，小泰还没有出画。请检查大屏的主持人画面。');
      const b=r.opening_background;
      const fresh=(age,limit)=>Number.isFinite(age)&&age>=0&&age<=limit;
      const backgroundOK=background&&doc.hidden===true&&r.viewport?.visible===false&&
        /^[0-9a-f]{32}$/.test(b?.receiver||'')&&b.width===picture.videoWidth&&b.height===picture.videoHeight&&
        Number.isSafeInteger(b.frames)&&b.frames>0&&fresh(b.frame_age_ms,1800)&&fresh(b.audio_age_ms,1600);
      const foregroundOK=!background&&v?.presented===true&&v.width>2&&v.height>2&&fresh(v.last_frame_age_ms,5999);
      const who=win.__kunyuViewerAudio,stream=a?.srcObject,track=stream?.getAudioTracks?.().find(t=>t.readyState==='live'&&t.enabled&&!t.muted);
      if(!track||!a||a.paused||a.ended||a.muted||a.volume<=0||a.readyState<2||!Number.isFinite(a.currentTime)||
          r.muted!==false||r.server_muted!==false||r.output_local_muted!==false||who?.avatarOwnerMuted||who?.localMuted||who?.owner===false&&!who.override)
        return reject('大屏声音尚未播放。若浏览器拦截，请在大屏点「开启声音」。');
      const then=performance.now();
      if(background&&!backgroundOK){
        target.waitingBackgroundAt??=then;
        return reject(then-target.waitingBackgroundAt<1900?'正在核对观众大屏的实际播放…':
          '浏览器未确认大屏继续出画或发声。请切到大屏检查播放，再重试。');
      }
      if(!background&&!foregroundOK)return reject('尚未收到大屏的新画面，请检查播放。');
      target.waitingBackgroundAt=null;
      const now=then,time=a.currentTime;
      let c=target.clock;
      if(!c||c.stream!==stream||c.track!==track||c.audio!==a||c.sid!==r.sessionid||time<c.time){
        c=target.clock={stream,track,audio:a,sid:r.sessionid,time,at:now,start:now,progress:0};
      }
      if(time>c.time){c.progress+=time-c.time;c.time=time;c.at=now;}
      if(now-c.at>1600){target.clock=null;return {reason:'正在等待大屏声音恢复…'};}
      return c.progress>=.12&&now-c.start>=160?{ok:true,clock:c,doc,receiver:backgroundOK?b.receiver:''}:{reason:'正在等待大屏播放…'};
    }catch(_){return reject('无法确认这个大屏窗口，未开会。',true);}
  }
  window.KunyuAudienceOpening={take,read,wait};
})();
