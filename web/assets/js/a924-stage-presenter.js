// A924 Glide B. Browser stage composition only; the original media element stays attached.
// Same lofted rail/grille geometry as the A924 home-voice design. No new media source.
(() => {
  'use strict';
  if (window.KunyuStagePresenter) return;
  const id='a924-glide-b', logoURL=new URL('../kutai-logo-white.png',document.currentScript.src);
  let ctx,canvas,video,logo,lastState=null,spoken=null,frame=0,last=0,preparing=false;
  let activeSurface=false,painted=false,force=true,watch=null,expiry=0,observer=null;
  const geometry=window.KunyuA924Geometry; if(!geometry?.motion||typeof Path2D!=='function')return;
  const wave=new Path2D(geometry.wavePath);
  let step=geometry.motion();
  const reduce=matchMedia('(prefers-reduced-motion: reduce)');
  let draw,fill,grade;
  function selected(){return lastState?.display?.presenter===id}
  function hostScene(){return ['avatar_live','lower_third'].includes(lastState?.program?.scene) &&
    lastState?.program?.data?.note!=='kunyu:title-card' && lastState?.graphic?.program?.kind!=='deck' && lastState?.graphic?.program?.layout!=='full'}
  function currentVideo(){const big=document.getElementById('bigscreen');
    return document.getElementById(big&&!big.hidden?'bigscreenVideo':'video')}
  let sourceTrack=null,sourceStream=null,sourceWatch=null;
  const videoTrack=v=>v?.srcObject?.getVideoTracks?.().find(t=>t.readyState==='live');
  function watchSource(v){
    const track=videoTrack(v)||null,stream=v?.srcObject||null;
    if(track===sourceTrack&&stream===sourceStream)return;
    sourceWatch?.abort();sourceWatch=null;
    if(sourceTrack&&sourceTrack!==track){
      // A new receiver must not replay a retired cue. A fullscreen transition reuses the track.
      clearSpeech();step=geometry.motion(true);painted=false;
    }
    sourceTrack=track;sourceStream=stream;
    if(!stream)return;
    sourceWatch=new AbortController();
    const options={signal:sourceWatch.signal};
    for(const event of ['inactive','addtrack','removetrack'])stream.addEventListener(event,align,options);
    for(const event of ['ended','mute','unmute'])track?.addEventListener(event,align,options);
  }
  function measured(v){if(!v||document.hidden||v.paused||v.ended)return false;
    if(typeof stageHasProgrammePixels==='function'&&!stageHasProgrammePixels(v))return false;
    const track=videoTrack(v);
    if(!track||track.muted||!track.enabled)return false;
    if(typeof stageSurfaceCanPresent==='function'&&!stageSurfaceCanPresent(v))return false;
    const cover=document.getElementById(v.id==='bigscreenVideo'?'bigscreenEmpty':'videoEmpty');
    if(cover&&!cover.hidden&&!cover.classList.contains('hide')&&getComputedStyle(cover).display!=='none')return false;
    const b=v.getBoundingClientRect(),s=getComputedStyle(v);
    return b.width>0&&b.height>0&&s.display!=='none'&&s.visibility==='visible'&&+s.opacity>.97&&
      v.readyState>=2&&v.videoWidth>=16&&v.videoHeight>=16;
  }
  function sleep(){cancelAnimationFrame(frame);frame=0;last=0}
  function detach(){
    sleep();releaseMeter();observer?.disconnect();observer=null;
    if(canvas){canvas.remove();canvas.width=canvas.height=1;}
    draw=fill=grade=ctx=canvas=video=null;painted=activeSurface=false;
  }
  function request(){if(activeSurface&&!frame)frame=requestAnimationFrame(paint)}
  function board(c,w,h){const g=c.createRadialGradient(w*.5,h*.47,0,w*.5,h*.48,w*.62);
    g.addColorStop(0,'#242933');g.addColorStop(.65,'#171a20');g.addColorStop(1,'#14161b');c.fillStyle=g;c.fillRect(0,0,w,h);}
  // Read existing programme audio only. No microphone, AudioContext, media rerouting,
  // or extra playback. Missing/suspended sources leave the crest at its neutral height.
  let meter=null, rehearsalAudio=null;
  function releaseMeter(){
    const old=meter;meter=null;
    if(!old)return;
    old.reader?.cancel().catch(()=>{});
    // Only the rehearsal creates a local capture of its own <audio>. Never stop an RTC track.
    old.localStream?.getTracks().forEach(track=>track.stop());
  }
  function readLevel(now){
    const element=rehearsalAudio||document.getElementById('audio');
    if(!element||element.ended||element.paused||element.readyState<2){releaseMeter();return 0}
    const owner=rehearsalAudio||element.srcObject;
    if(!owner){releaseMeter();return 0}
    if(meter?.owner!==owner||(!rehearsalAudio&&meter.track!==owner.getAudioTracks?.()[0])){
      releaseMeter();
      meter={owner,level:0,at:0};
      try{
        if(rehearsalAudio)meter.localStream=element.captureStream?.();
        const track=(meter.localStream||element.srcObject)?.getAudioTracks?.()[0];
        if(!track)return 0;
        meter.track=track;
        if(window.MediaStreamTrackProcessor)
          meter.reader=new MediaStreamTrackProcessor({track,maxBufferSize:1}).readable.getReader();
      }catch(_){/* Firefox/Safari or a restricted browser: use RTC levels if available. */}
    }
    const m=meter;
    if(!m.track||m.track.readyState!=='live'||!m.track.enabled||m.track.muted)return 0;
    if(!m.reader){
      if(rehearsalAudio)return 0;
      try{
        const peer=(typeof pc!=='undefined'&&pc)||(typeof displayPc!=='undefined'&&displayPc);
        const receiver=peer?.getReceivers?.().find(r=>r.track===m.track);
        const info=receiver?.getSynchronizationSources?.()[0];
        return info&&now-info.timestamp<180?Number(info.audioLevel)||0:0;
      }catch(_){return 0}
    }
    if(!m.pending){
      m.pending=true;
      m.reader.read().then(({value:audio,done})=>{
        if(done){m.reader=null;m.level=0;return}
        try{
          if(meter!==m||!audio||!audio.numberOfFrames||audio.numberOfFrames>16384)return;
          const count=audio.numberOfFrames;
          if(m.data?.length!==count)m.data=new Float32Array(count);
          const channels=Math.min(2,audio.numberOfChannels);
          if(!channels)return;
          let sum=0;
          for(let ch=0;ch<channels;ch++){
            audio.copyTo(m.data,{planeIndex:ch,format:'f32-planar'});
            for(const sample of m.data)sum+=sample*sample;
          }
          m.level=Math.sqrt(sum/(count*channels));m.at=performance.now();
        }finally{audio?.close()}
      }).catch(()=>{m.reader?.cancel().catch(()=>{});m.reader=null;m.level=0}).finally(()=>{m.pending=false});
    }
    return now-m.at<180?m.level:0;
  }
  function badge([x,y,opacity]){

    fill([[305,147],[360,144],[415,147],[410,185],[360,189],[310,185]],grade([305,144],[313,189],['#e9edf3','#7f8c9f','#242d3a','#a6b3bb']));
    fill([[307,149],[360,146],[413,149],[409,181],[360,185],[311,181]],grade([307,147],[310,185],['#495460','#161b23','#070b14','#252b35']));
    if(logo?.naturalWidth)
      ctx.drawImage(logo,0,0,Math.min(1188,logo.naturalWidth),logo.naturalHeight,315,156,90,17);
    ctx.translate(360,224);ctx.scale(x,y);ctx.translate(-360,-224);
    ctx.globalAlpha=opacity;ctx.lineCap='round';ctx.lineWidth=6;ctx.strokeStyle='#ff6879';ctx.stroke(wave);
  }
  function paint(now){
    frame=0;
    if(!activeSurface||!ctx||document.hidden)return;
    if(video&&(sourceTrack?.readyState!=='live'||video.srcObject!==sourceStream)){align();return}
    if(!force&&last&&now-last<15){request();return}
    const dt=last?(now-last)/1000:0;last=now;force=false;
    const phase=reduce.matches?'still':spoken!==null?'reply':preparing?'think':'listen';
    const rms=phase==='reply'?readLevel(now):0;
    const level=Math.min(1,rms*8);
    const shot=step(phase,level<.075?0:level,dt);
    const w=canvas.width,h=canvas.height,k=Math.min(w/752,h/368);
    ctx.setTransform(1,0,0,1,0,0);board(ctx,w,h);
    ctx.save();ctx.translate((w-720*k)/2,(h-344*k)/2);ctx.scale(k,k);
    draw(...shot.pose);
    badge(shot.crest);ctx.restore();painted=!!logo?.naturalWidth;
    if(canvas.dataset.motion!==shot.kind)canvas.dataset.motion=shot.kind;
    if(shot.moving)request();else last=0;
  }
  // Preview-only surfaces have no stage API, no ACK path and never read stage audio.
  const director=document.currentScript.hasAttribute('data-director-preview');
  if (director || document.currentScript.hasAttribute('data-rehearsal-preview')) {
    const surface=document.getElementById(director?'preview':'agendaProgrammeStage');
    if (!surface) return;
    function resizePreview(){
      if(!canvas)return;
      const b=surface.getBoundingClientRect();
      if(!b.width||!b.height)return;
      const scale=Math.min(2,devicePixelRatio||1,1280/b.width,720/b.height);
      const w=Math.max(1,Math.round(b.width*scale)),h=Math.max(1,Math.round(b.height*scale));
      if(canvas.width===w&&canvas.height===h)return;
      canvas.width=w;canvas.height=h;force=true;request();
    }
    function show(visible){
      if(!visible){spoken=rehearsalAudio=null;preparing=false;detach();return}
      if(canvas)return;
      const plane=document.createElement('canvas');
      ctx=plane.getContext('2d',{alpha:false});if(!ctx)return;
      canvas=plane;canvas.width=800;canvas.height=450;
      canvas.setAttribute('aria-hidden','true');
      Object.assign(canvas.style,{position:'absolute',inset:'0',width:'100%',height:'100%',pointerEvents:'none'});
      ({draw,fill,grade}=geometry.painter(ctx));
      if(!logo){logo=new Image();logo.onload=()=>{force=true;request()};logo.src=logoURL.href}
      surface.append(canvas);activeSurface=true;force=true;step=geometry.motion();
      if(window.ResizeObserver){observer=new ResizeObserver(resizePreview);observer.observe(surface)}
      resizePreview();request();
    }
    if(director){
      // The first draft may arrive before this deferred script or after a slow restore.
      const sync=()=>show(surface.hasAttribute('data-a924-preview'));
      new MutationObserver(sync).observe(surface,{attributes:true,attributeFilter:['data-a924-preview']});
      sync();
    }
    else window.KunyuRehearsalWings=Object.freeze({
      show,
      phase(state,element=null){
        if(!canvas)return;
        if(element!==rehearsalAudio)releaseMeter();
        rehearsalAudio=element;
        spoken=state==='reply'&&element?'rehearsal':null;
        preparing=state==='prepare';
        force=true;request();
      }
    });
    document.addEventListener('visibilitychange',()=>{
      if(document.hidden){sleep();releaseMeter()}else{force=true;request()}
    });
    reduce.addEventListener?.('change',()=>{releaseMeter();force=true;request()});
    return;
  }
  function align(){
    const v=currentVideo();
    if(!selected()||!hostScene()){watchSource(null);detach();return}
    watchSource(v);
    if(!measured(v)){detach();return}
    const b=v.getBoundingClientRect(),parent=v.parentElement.getBoundingClientRect();
    if(video!==v||!canvas){
      detach();video=v;canvas=document.createElement('canvas');canvas.className='a924-programme-plane';
      canvas.setAttribute('aria-label','鲲泰双翼主持');canvas.setAttribute('role','img');
      Object.assign(canvas.style,{position:'absolute',pointerEvents:'none',display:'block',borderRadius:getComputedStyle(v).borderRadius,zIndex:'1'});
      v.insertAdjacentElement('afterend',canvas);ctx=canvas.getContext('2d',{alpha:false});
      if(!ctx){detach();return}
      ({draw,fill,grade}=geometry.painter(ctx));
      if(!logo){logo=new Image();logo.onload=()=>{force=true;request()};logo.src=logoURL.href;}
      if(window.ResizeObserver){observer=new ResizeObserver(align);observer.observe(v);}
      activeSurface=true;force=true;
    }
    const css=canvas.style;css.left=(b.left-parent.left)+'px';css.top=(b.top-parent.top)+'px';css.width=b.width+'px';css.height=b.height+'px';
    const ratio=Math.min(devicePixelRatio||1,1.5,1920/b.width,1080/b.height);
    const w=Math.max(1,Math.round(b.width*ratio)),h=Math.max(1,Math.round(b.height*ratio));
    if(w!==canvas.width||h!==canvas.height){canvas.width=w;canvas.height=h;force=true;painted=false;}
    if(force||!painted)request();
  }
  function bind(){
    if(watch)return;
    watch=new MutationObserver(align);
    ['videoFrame','bigscreen','bigscreenVideo','video','videoEmpty','bigscreenEmpty','stageDeckPage','showLowerThird'].forEach(key=>{const el=document.getElementById(key);if(el)
      watch.observe(el,{attributes:true,attributeFilter:['class','style','hidden']});});
    const big=document.getElementById('bigscreenVideo')?.parentElement;
    if(big&&big.id!=='bigscreen')watch.observe(big,{attributes:true,attributeFilter:['class']});
    ['video','bigscreenVideo'].forEach(key=>{const v=document.getElementById(key);
      ['playing','loadeddata','resize','emptied','ended','transitionend'].forEach(type=>v?.addEventListener(type,align));});
    addEventListener('resize',align);document.addEventListener('visibilitychange',align);
    reduce.addEventListener?.('change',()=>{releaseMeter();force=true;request()});
  }
  function clearSpeech(){clearTimeout(expiry);releaseMeter();spoken=null;preparing=false;force=true;request()}
  window.addEventListener('kunyu-stage-caption',ev=>{
    if(!selected()||!hostScene())return;
    const {data={},speaker='',text=''}=ev.detail||{};
    if(data.cancelled===true){
      // A global transport cancel has no ID; a late cancellation of a retired cue must not stop its successor.
      if(data._remote_speech_id==null||spoken==='id:'+String(data._remote_speech_id))clearSpeech();
      return;
    }
    if((typeof KunyuCaption!=='undefined'&&KunyuCaption.isAudience(data))||
        ['你','会场','会场发言人'].includes(speaker)||data.source==='user'||data.partial)return;
    const key=data._remote_speech_id==null?'text:'+String(text):'id:'+String(data._remote_speech_id);
    if(data.status==='start'&&sourceTrack?.readyState==='live'&&String(text).trim()&&key!==spoken){
      clearTimeout(expiry);spoken=key;force=true;request();
      // Media stop normally sends end/cancel; bound orphan intervals if the channel disappears.
      expiry=setTimeout(clearSpeech,Math.max(15000,Math.min(180000,String(text).length*900)));
    }else if(data.status==='end'&&(key===spoken||(data._remote_speech_id==null&&spoken?.startsWith('text:'))))clearSpeech();
  });
  // Standalone monitors have their own video, without the directed stage's WebSocket.
  function standalone(){
    const video=document.getElementById('video');
    const show=presenter=>api.apply({program:{scene:'avatar_live'},display:{presenter}});
    show(id);
    async function refresh(){
      if(document.hidden||video.paused)return;
      try{
        const response=await fetch('/api/show/state',{cache:'no-store'});
        if(response.ok)show((await response.json()).data?.display?.presenter==='native'?'native':id);
      }catch{/* Keep the last known composition during reconnects. */}
    }
    video.addEventListener('playing',refresh);
    document.addEventListener('visibilitychange',refresh);
    refresh();
  }
  const api={
    standalone,
    apply(state){const prev=selected()&&hostScene();lastState=state;
      if(!selected()||!hostScene()){watchSource(null);clearSpeech();detach();return}
      bind();if(!prev)step=geometry.motion();align();},
    ready(want){
      const v=currentVideo();
      if(!hostScene()||document.hidden||!measured(v))return false;
      // Match the programme watchdog rather than treating a cached last frame as proof.
      if(typeof stagePresentedFrameAgeMs==='function'){
        const age=stagePresentedFrameAgeMs();
        if(age==null||age>6000||typeof drivingState==='undefined'||drivingState!=='live'||
            typeof connState==='undefined'||connState!=='connected'||
            typeof _remoteVideoStream==='undefined'||v.srcObject!==_remoteVideoStream)return false;
      }
      if(want==='native')return !selected()&&!canvas;
      if(videoTrack(v)!==sourceTrack||v.srcObject!==sourceStream)return false;
      if(want!==id||!selected()||!painted||!canvas?.isConnected||!logo?.naturalWidth||!activeSurface||video!==currentVideo())return false;
      const b=canvas.getBoundingClientRect(); return b.width>0&&b.height>0;},
    copyFrame(c,w,h){if(!api.ready(id))return false;c.drawImage(canvas,0,0,w,h);return true;}
  };
  window.KunyuStagePresenter=Object.freeze(api);
})();
