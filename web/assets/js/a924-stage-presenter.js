// Xiaotai stage composition. The original media elements and broadcaster stay attached.
(() => {
  'use strict';
  if (window.KunyuStagePresenter) return;
  const id='a924-glide-b',src=document.currentScript.src;
  const geometry=window.KunyuA924Geometry;if(!geometry?.draw)return;
  const reduce=matchMedia('(prefers-reduced-motion: reduce)');
  const artURL=new URL('../a924-kuntai.jpg?v=20261216-tai-silver',src);
  const stillURL=new URL('../a924-stage-poster.webp?v=20261216-tai-silver',src);
  let ctx,canvas,video,art,poster,lastState=null,spoken=null,frame=0,last=0,preparing=false;
  let assetsSettled=0,assetsExpected=0,posterReady=false;
  let activeSurface=false,painted=false,force=true,watch=null,expiry=0,observer=null;
  let step=geometry.motion(),paintLevel=-1,paintTheme='',paintVoice='',previewTheme='',previewVoice='';
  let assets=null,animatable=null,lastMoving=false,idleTimer=0,paintSeq=0,lastPhase='listen';
  const FRAME_MS=33,IDLE_FRAME_MS=250;
  const voiceOf=state=>String(state?.voice||state?.display?.voice||'').trim();
  const themeOf=state=>{
    const given=String(state?.voice_theme||state?.display?.voice_theme||'').toLowerCase();
    if(given==='male'||given==='female')return given;
    return geometry.themeFor?geometry.themeFor({voice:voiceOf(state)}):'female';
  };
  // Load only when this composition is visible, never while the home page is idle.
  const assetFiles={'female-wings':'female-wings.png','female-bow':'female-bow.png',
    'male-wings':'male-wings.png','male-tie':'male-tie.png','wordmark':'kuntai-wordmark.png'};
  function prepareArt(){
    if(!assets){
      assets={};
      assetsExpected=Object.keys(assetFiles).length+1;
      assetsSettled=0;
      for(const key of Object.keys(assetFiles)){
        const img=new Image();
        const done=()=>{assetsSettled++;force=true;request()};
        img.onload=done;
        img.onerror=done;
        img.src=new URL('../a924-theme/'+assetFiles[key]+'?asset_theme=20261222&motion_fx=20261222&theme_v10=20261222',src).href;
        assets[key]=img;
      }
    }
    if(!poster){
      poster=new Image();
      poster.onload=()=>{posterReady=true;force=true;request()};
      poster.onerror=()=>{posterReady=false};
      poster.src=stillURL.href;
    }
    if(art)return;
    art=new Image();
    art.onload=()=>{assetsSettled++;force=true;request()};
    art.onerror=()=>{assetsSettled++;force=true;request()};
    art.src=artURL.href;
  }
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
      clearSpeech();step=geometry.motion();painted=false;
    }
    sourceTrack=track;sourceStream=stream;
    if(!stream)return;
    sourceWatch=new AbortController();
    const options={signal:sourceWatch.signal};
    for(const event of ['inactive','addtrack','removetrack'])stream.addEventListener(event,align,options);
    for(const event of ['ended','mute','unmute'])track?.addEventListener(event,align,options);
  }
  function liveProgramme(v){
    if(typeof stageHasProgrammePixels==='function')return stageHasProgrammePixels(v);
    const track=videoTrack(v);
    return !!v&&v.readyState>=2&&!v.paused&&!v.ended&&v.videoWidth>=16&&v.videoHeight>=16
      &&!!track&&track.readyState==='live'&&!track.muted&&track.enabled;
  }
  function measured(v){if(!v||document.hidden||v.paused||v.ended)return false;
    if(typeof stageHasProgrammePixels==='function'&&!stageHasProgrammePixels(v))return false;
    const track=videoTrack(v);
    if(!track||track.muted||!track.enabled)return false;
    if(typeof stageSurfaceCanPresent==='function'&&!stageSurfaceCanPresent(v))return false;
    const cover=document.getElementById(v.id==='bigscreenVideo'?'bigscreenEmpty':'videoEmpty');
    if(cover&&!cover.hidden&&!cover.classList.contains('hide')&&getComputedStyle(cover).display!=='none')return false;
    const b=v.getBoundingClientRect(),s=getComputedStyle(v),frame=v.closest('.kt-video-frame, #videoFrame');
    // 舞台 #video 用 .5s opacity 淡入；等 opacity>.97 才挂画布会让底层真人
    // 模板在淡入期间露半秒。容器已标 is-live 就允许立即覆盖，由不透明的小泰顶上。
    const liveFrame=!!frame&&frame.classList.contains('is-live');
    return b.width>0&&b.height>0&&s.display!=='none'&&s.visibility==='visible'&&(+s.opacity>.97||liveFrame)&&
      v.readyState>=2&&v.videoWidth>=16&&v.videoHeight>=16;
  }
  function sleep(){cancelAnimationFrame(frame);frame=0;clearTimeout(idleTimer);idleTimer=0;last=0}
  function detach(){
    sleep();releaseMeter();observer?.disconnect();observer=null;
    if(canvas){canvas.remove();canvas.width=canvas.height=1;}
    ctx=canvas=video=null;painted=activeSurface=false;paintLevel=-1;
  }
  function request(delay){
    if(!activeSurface)return;
    if(delay>20&&!force){
      if(frame||idleTimer)return;
      idleTimer=setTimeout(()=>{idleTimer=0;if(activeSurface&&!frame)frame=requestAnimationFrame(paint)},delay);
      return;
    }
    if(idleTimer){clearTimeout(idleTimer);idleTimer=0}
    if(!frame)frame=requestAnimationFrame(paint);
  }
  // Read existing programme audio only. No microphone, AudioContext, media rerouting,
  // or extra playback. Missing/suspended sources leave the halo at its neutral height.
  let meter=null, rehearsalAudio=null, rehearsalClip=null;
  const BAND_FREQS=[450,250,800,120,1400,2400,3800];
  function bandsFromWindow(data,offset,count,rate){
    const n=Math.min(count,512);
    if(!data||n<128||!rate)return null;
    const step=Math.max(1,Math.floor(count/n));
    let sumW=0;
    for(let i=0;i<n;i++)sumW+=0.5-0.5*Math.cos(2*Math.PI*i/(n-1));
    if(!(sumW>0))return null;
    const out=[];
    for(const f of BAND_FREQS){
      if(f>=rate*.46){out.push(0);continue}
      const coeff=2*Math.cos(2*Math.PI*f/rate);
      let s1=0,s2=0;
      for(let i=0;i<n;i++){
        const w=0.5-0.5*Math.cos(2*Math.PI*i/(n-1));
        const s0=(data[offset+i*step]||0)*w+s1*coeff-s2;
        s2=s1;s1=s0;
      }
      const power=Math.max(0,s1*s1+s2*s2-s1*s2*coeff);
      const amp=2*Math.sqrt(power)/sumW;
      out.push(Math.min(1,Math.pow(amp*40,.5)));
    }
    return out;
  }
  function smoothBands(prev,next){
    const out=new Array(next.length);
    for(let i=0;i<next.length;i++){
      const p=prev&&prev.length===next.length?prev[i]:0, v=next[i];
      out[i]=v>p?p+(v-p)*.6:p+(v-p)*.18;
    }
    return out;
  }
  // Firefox may have neither an audio TrackProcessor nor a safe captureStream.
  // Read a short RMS window from the WAV already returned for this rehearsal,
  // timed to actual playback. No second fetch, decoder graph, device or play().
  // Unsupported formats and malformed chunks degrade to a neutral meter.
  function waveMeter(bytes){
    const view=new DataView(bytes), size=view.byteLength;
    if(size<44 || view.getUint32(0)!==0x52494646 || view.getUint32(8)!==0x57415645)return;
    let rate=0,channels=0;
    for(let p=12;p+8<=size;){
      const tag=view.getUint32(p),length=view.getUint32(p+4,true);
      p+=8;
      if(p+length>size)return;
      if(tag===0x666d7420){
        if(length<16 || view.getUint16(p,true)!==1 || view.getUint16(p+14,true)!==16)return;
        channels=view.getUint16(p+2,true);
        rate=view.getUint32(p+4,true);
        if(![1,2].includes(channels) || rate<8000 || rate>96000 ||
           view.getUint16(p+12,true)!==channels*2)return;
      }else if(tag===0x64617461 && rate){
        const start=p,end=p+length, stride=channels*2;
        const readLevelAt=time=>{
          const at=start+Math.floor(time*rate)*stride;
          const until=Math.min(end,at+Math.ceil(.025*rate)*stride);
          if(!Number.isFinite(at)||at<start||at>=end)return 0;
          let sum=0,n=0;
          for(let i=at;i+2<=until;i+=2){
            const x=view.getInt16(i,true)/32768;
            sum+=x*x;n++;
          }
          return n?Math.sqrt(sum/n):0;
        };
        readLevelAt.bands=time=>{
          const n=Math.min(512,Math.ceil(.032*rate));
          const at0=start+Math.floor(time*rate)*stride;
          if(!Number.isFinite(at0)||at0<start||at0>=end)return null;
          const samples=new Float32Array(n);
          let got=0;
          for(let i=0;i<n;i++){
            const pos=at0+i*stride;
            if(pos+2>end)break;
            samples[i]=view.getInt16(pos,true)/32768;got++;
          }
          return got>=128?bandsFromWindow(samples,0,got,rate):null;
        };
        return readLevelAt;
      }
      p+=length+(length&1);
    }
  }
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
    // A muted local monitor can still show the programme's level. A real
    // programme mute or silent local rehearsal must not show speech energy.
    if(rehearsalAudio ? element.muted||element.volume===0 :
        typeof programAudioMuted==='function' && programAudioMuted()){
      releaseMeter();return 0;
    }
    const owner=rehearsalAudio||element.srcObject;
    if(!owner){releaseMeter();return 0}
    if(meter?.owner!==owner||(!rehearsalAudio&&meter.track!==owner.getAudioTracks?.()[0])){
      releaseMeter();
      meter={owner,level:0,at:0};
      if(rehearsalAudio && rehearsalClip && (!window.MediaStreamTrackProcessor||!element.captureStream)){
        const m=meter;
        if(rehearsalClip.size<=12*1024*1024 && rehearsalClip.arrayBuffer)
          rehearsalClip.arrayBuffer().then(bytes=>{
            if(meter===m){const wm=waveMeter(bytes);if(wm){m.atTime=wm;m.atBands=wm.bands;}}
          }).catch(()=>{ /* Audio playback remains independent of the visual meter. */ });
        return 0;
      }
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
    if(m.atTime){
      const lvl=m.atTime(element.currentTime)*element.volume;
      const raw=m.atBands?m.atBands(element.currentTime):null;
      m.bandsNow=raw?smoothBands(m.bandsNow,raw):null;
      m.bandsAt=raw?performance.now():0;
      return lvl;
    }
    if(!m.track||m.track.readyState!=='live'||!m.track.enabled||m.track.muted)return 0;
    if(!m.reader){
      m.bandsAt=0;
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
          m.rate=audio.sampleRate||m.rate||16000;
          const rawBands=bandsFromWindow(m.data,0,count,m.rate);
          if(rawBands){m.bandsNow=smoothBands(m.bandsNow,rawBands);m.bandsAt=m.at;}
        }finally{audio?.close()}
      }).catch(()=>{m.reader?.cancel().catch(()=>{});m.reader=null;m.level=0}).finally(()=>{m.pending=false});
    }
    return now-m.at<180?m.level:0;
  }
  function paint(now){
    frame=0;
    if(!activeSurface||!ctx||document.hidden)return;
    if(video&&(sourceTrack?.readyState!=='live'||video.srcObject!==sourceStream)){align();return}
    const phase=reduce.matches?'still':spoken!==null?'reply':preparing?'think':'listen';
    lastPhase=phase;
    const ambient=!reduce.matches;
    const interval=ambient?(phase==='listen'&&!lastMoving?IDLE_FRAME_MS:FRAME_MS):15;
    if(!force&&last&&now-last<interval){request(interval-(now-last));return}
    const dt=last?(now-last)/1000:0;last=now;
    const rms=phase==='reply'?readLevel(now):0;
    const bands=(phase==='reply'&&meter?.bandsNow&&now-(meter.bandsAt||0)<180)?meter.bandsNow:null;
    const shot=step(phase,geometry.normalize(rms),dt);
    const level=Math.round(shot.level*256)/256;
    const theme=previewTheme||themeOf(lastState),voice=previewVoice||voiceOf(lastState);
    // Live canvas scenes animate their light effects at ~30fps while visible;
    // reduced motion holds a single static frame. Poster fallbacks stay static.
    const liveFx=ambient&&animatable!==false;
    if(force||liveFx||paintLevel!==level||paintTheme!==theme||paintVoice!==voice){
      force=false;paintLevel=level;paintTheme=theme;paintVoice=voice;
      const width=canvas.width,height=canvas.height;
      const opts={width,height,rms:level,bands,reducedMotion:reduce.matches,voice,theme,time:now/1000,assets};
      // 等背景图与主题配件全部解码后再首绘，避免先显示半成品再换最终小泰。
      // 等待期间用不透明小泰海报/底色盖住底层视频：否则首次进入大屏时会先露出
      // 服务端渲染的真人女主播模板，几十到几百毫秒后才被小泰覆盖。
      const waiting=assetsExpected>0&&assetsSettled<assetsExpected;
      let ready=false,fallback=false,cover=false;
      if(waiting){
        cover=true;
        ctx.fillStyle=theme==='male'?'#050302':'#04060c';
        ctx.fillRect(0,0,width,height);
        if(posterReady&&poster){try{geometry.poster(ctx,poster,width,height,{voice,theme})}catch(_){}}
      }else{
        ready=geometry.draw(ctx,art,opts);
        fallback=!ready&&posterReady&&!!poster&&geometry.poster(ctx,poster,width,height,{voice,theme});
      }
      animatable=ready;
      painted=ready||fallback;
      paintSeq+=1;
      const visibleNow=painted||cover;
      canvas.style.visibility=visibleNow?'visible':'hidden';
      canvas.toggleAttribute('data-tai',painted);
      canvas.toggleAttribute('data-still-fallback',fallback);
      if(canvas.dataset.theme!==theme)canvas.dataset.theme=theme;
      if((canvas.dataset.voice||'')!==voice)canvas.dataset.voice=voice;
      const layer=!ready?'poster':(geometry.layer?geometry.layer(opts):'vector');
      if(canvas.dataset.layer!==layer)canvas.dataset.layer=layer;
      canvas.dataset.paints=String(paintSeq);
    }
    lastMoving=!!shot.moving;
    if(canvas.dataset.phase!==phase)canvas.dataset.phase=phase;
    if(canvas.dataset.motion!==shot.kind)canvas.dataset.motion=shot.kind;
    // Keep sampling for actual programme speech and ambient effects. Pause on
    // the background tab, on reduced motion and when a static poster is shown.
    if(shot.moving||phase==='reply'||(ambient&&animatable!==false)){
      request(ambient&&phase==='listen'&&!lastMoving&&!force?IDLE_FRAME_MS:0);
    }else last=0;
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
      const scale=Math.min(2,devicePixelRatio||1,1920/Math.max(1,b.width),1080/Math.max(1,b.height));
      const w=Math.max(1,Math.round(b.width*scale)),h=Math.max(1,Math.round(b.height*scale));
      if(canvas.width===w&&canvas.height===h)return;
      canvas.width=w;canvas.height=h;force=true;request();
    }
    function show(visible){
      if(!visible){spoken=rehearsalAudio=rehearsalClip=null;preparing=false;detach();return}
      if(canvas)return;
      const plane=document.createElement('canvas');
      ctx=plane.getContext('2d',{alpha:false});if(!ctx)return;
      canvas=plane;canvas.width=800;canvas.height=450;
      canvas.setAttribute('aria-hidden','true');
      Object.assign(canvas.style,{position:'absolute',visibility:'hidden',inset:'0',width:'100%',height:'100%',pointerEvents:'none'});
      prepareArt();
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
      theme(info){
        const given=String(info?.theme||'').toLowerCase();
        const voice=String(info?.voice||'').trim();
        const theme=given==='male'||given==='female'?given:
          (geometry.themeFor?geometry.themeFor({voice}):'female');
        if(previewTheme===theme&&previewVoice===voice)return;
        previewTheme=theme;previewVoice=voice;force=true;request();
      },
      phase(state,element=null,clip=null){
        if(!canvas)return;
        if(element!==rehearsalAudio||clip!==rehearsalClip)releaseMeter();
        rehearsalAudio=element;rehearsalClip=clip;
        // 直播只读预览没有本机试听音轨：仍按 state/avatar.speaking 进入说话态。
        spoken=state==='reply'?(element?'rehearsal':'live'):null;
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
    // 默认主持人 T·AI·小泰（a924-glide-b）始终以主题画面覆盖直播视频；
    // 仅当切到 native 形象或安全场景时才露出原始视频（2026-12-22 老板裁决）。
    watchSource(v);
    if(!measured(v)){detach();return}
    const b=v.getBoundingClientRect(),parent=v.parentElement.getBoundingClientRect();
    if(video!==v||!canvas){
      detach();video=v;canvas=document.createElement('canvas');canvas.className='a924-programme-plane';
      canvas.setAttribute('aria-label','T·AI·小泰，鲲泰双翼主持');canvas.setAttribute('role','img');
      Object.assign(canvas.style,{position:'absolute',visibility:'hidden',pointerEvents:'none',display:'block',borderRadius:getComputedStyle(v).borderRadius,zIndex:'1'});
      v.insertAdjacentElement('afterend',canvas);ctx=canvas.getContext('2d',{alpha:false});
      if(!ctx){detach();return}
      prepareArt();
      if(window.ResizeObserver){observer=new ResizeObserver(align);observer.observe(v);}
      activeSurface=true;force=true;
    }
    const css=canvas.style;css.left=(b.left-parent.left)+'px';css.top=(b.top-parent.top)+'px';css.width=b.width+'px';css.height=b.height+'px';
    // Canvas 按物理像素渲染（最高 2560×1440），避免大屏/高分屏把 1080p 画布放大发虚，
    // 同时控制 2D 每帧填充成本；4K 屏由浏览器等比放大到 1.5×，比原先 1080p 清晰。
    const dpr=Math.max(1,Math.min(Number(devicePixelRatio)||1,2));
    const ratio=Math.min(dpr,2560/Math.max(1,b.width),1440/Math.max(1,b.height));
    const w=Math.max(1,Math.round(b.width*ratio)),h=Math.max(1,Math.round(b.height*ratio));
    if(w!==canvas.width||h!==canvas.height){canvas.width=w;canvas.height=h;force=true;painted=false;}
    // 重连撤掉待机封面后先在当前任务内画出小泰，不能等下一帧 rAF：
    // 中间那一帧会露出底层真人视频（当前为女主持人模板）。
    if(force||!painted){cancelAnimationFrame(frame);frame=0;paint(performance.now());}
    else if(!reduce.matches)request();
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
    addEventListener('resize',align);
    document.addEventListener('visibilitychange',()=>{
      if(document.hidden){align()}
      else{force=true;align();request()}
    });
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
      if(themeOf(state)!==paintTheme||voiceOf(state)!==paintVoice)force=true;
      if(!selected()||!hostScene()){watchSource(null);clearSpeech();detach();return}
      bind();if(!prev)step=geometry.motion();align();},
    ready(want){
      const v=currentVideo();
      if(!hostScene()||document.hidden||!measured(v))return false;
      // Match the programme watchdog rather than treating a cached last frame as proof.
      if(typeof stagePresentedFrameAgeMs==='function'){
        const age=stagePresentedFrameAgeMs();
        if(!Number.isFinite(age)||age<0||age>6000||typeof drivingState==='undefined'||drivingState!=='live'||
            typeof connState==='undefined'||connState!=='connected'||
            typeof _remoteVideoStream==='undefined'||v.srcObject!==_remoteVideoStream)return false;
      }
      if(want==='native')return !selected()&&!canvas;
      if(videoTrack(v)!==sourceTrack||v.srcObject!==sourceStream)return false;
      // align() removes the opaque plane once the programme video is live.
      // Only the stage's current, presented frame can stand in for that plane.
      if(!canvas)return want===id&&selected()&&typeof stagePresentedFrameAgeMs==='function'&&liveProgramme(v);
      if(want!==id||!selected()||!painted||!canvas?.isConnected||!activeSurface||video!==currentVideo())return false;
      const b=canvas.getBoundingClientRect(); return b.width>0&&b.height>0;},
    phase(){return lastPhase},
    paintSeq(){return paintSeq},
    copyFrame(c,w,h){if(!api.ready(id))return false;c.drawImage(canvas||currentVideo(),0,0,w,h);return true;}
  };
  window.KunyuStagePresenter=Object.freeze(api);
})();
