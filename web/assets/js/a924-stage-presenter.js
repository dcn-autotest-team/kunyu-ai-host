// A924 Glide B. Browser stage composition only; the original media element stays attached.
// Same lofted rail/grille geometry as the A924 home-voice design. No new media source.
(() => {
  'use strict';
  if (window.KunyuStagePresenter) return;
  const id='a924-glide-b', logoURL=new URL('../kutai-logo-white.png',document.currentScript.src);
  let ctx,canvas,video,logo,lastState=null,spoken=null,frame=0,last=0,clock=0;
  let activeSurface=false,painted=false,force=true,watch=null,expiry=0,observer=null;
  const geometry=window.KunyuA924Geometry; if(!geometry)return;
  const {spring}=geometry,{sin,min,max}=Math,soft=t=>t*t*(3-2*t);
  const reduce=matchMedia('(prefers-reduced-motion: reduce)');
  let draw,fill,grade;
  function selected(){return lastState?.display?.presenter===id}
  function hostScene(){return ['avatar_live','lower_third'].includes(lastState?.program?.scene) &&
    lastState?.program?.data?.note!=='kunyu:title-card' && lastState?.graphic?.program?.kind!=='deck' && lastState?.graphic?.program?.layout!=='full'}
  function currentVideo(){const big=document.getElementById('bigscreen');
    return document.getElementById(big&&!big.hidden?'bigscreenVideo':'video')}
  function measured(v){if(!v||document.hidden)return false;
    if(typeof stageSurfaceCanPresent==='function'&&!stageSurfaceCanPresent(v))return false;
    const cover=document.getElementById(v.id==='bigscreenVideo'?'bigscreenEmpty':'videoEmpty');
    if(cover&&!cover.hidden&&!cover.classList.contains('hide')&&getComputedStyle(cover).display!=='none')return false;
    const b=v.getBoundingClientRect(),s=getComputedStyle(v);
    return b.width>0&&b.height>0&&s.display!=='none'&&s.visibility==='visible'&&+s.opacity>.97&&
      v.readyState>=2&&v.videoWidth>=16&&v.videoHeight>=16;
  }
  function sleep(){cancelAnimationFrame(frame);frame=0;last=0}
  function detach(){
    sleep();observer?.disconnect();observer=null;
    if(canvas){canvas.remove();canvas.width=canvas.height=1;}
    draw=fill=grade=ctx=canvas=video=null;painted=activeSurface=false;
  }
  function request(){if(activeSurface&&!frame)frame=requestAnimationFrame(paint)}
  function board(c,w,h){const g=c.createRadialGradient(w*.5,h*.47,0,w*.5,h*.48,w*.62);
    g.addColorStop(0,'#293546');g.addColorStop(.52,'#161d28');g.addColorStop(1,'#090d14');c.fillStyle=g;c.fillRect(0,0,w,h);}
  function badge(){
    fill([[305,147],[360,144],[415,147],[410,185],[360,189],[310,185]],grade([305,144],[313,189],['#e9edf3','#7f8c9f','#242d3a','#a6b3bb']));
    fill([[307,149],[360,146],[413,149],[409,181],[360,185],[311,181]],grade([307,147],[310,185],['#495460','#161b23','#070b14','#252b35']));
    if(logo?.naturalWidth)
      ctx.drawImage(logo,0,0,Math.min(1188,logo.naturalWidth),logo.naturalHeight,315,156,90,17);
  }
  function paint(now){
    frame=0;
    if(!activeSurface||!ctx||document.hidden)return;
    if(!force&&last&&now-last<31){request();return}
    const dt=last?Math.min(.1,(now-last)/1000):.033;last=now;
    clock+=dt;force=false;
    const response=reduce.matches?0:talk.step(spoken===null?0:1,spoken===null?9:7,dt);
    const drift=sin(clock*2.55),opening=reduce.matches?1:soft(min(1,clock/1.45));
    const yaw=-31+26.5*opening+response*(3+drift),pitch=14-5*opening+response*(2+drift*1.6);
    const lift=9+opening*13+response*(19+sin(clock*4.12-.3)*6);
    const w=canvas.width,h=canvas.height,k=Math.min(w/800,h/400);
    ctx.setTransform(1,0,0,1,0,0);board(ctx,w,h);
    ctx.save();ctx.translate((w-720*k)/2,(h-344*k)/2);ctx.scale(k,k);
    draw(yaw,pitch,lift,(clock/2.58)%1,(1-opening)+response*.92,response*4*sin(clock*4.12+1.18));
    badge();ctx.restore();painted=!!logo?.naturalWidth;
    const visibleMotion=reduce.matches?'still':opening<1?'opening':spoken!==null?'speaking':talk.moving?'settling':'still';
    if(canvas.dataset.motion!==visibleMotion)canvas.dataset.motion=visibleMotion;
    if(!reduce.matches&&(opening<1||spoken!==null||talk.moving))request();else last=0;
  }
  let talk=spring();
  // Isolated rehearsal uses the same painter but never creates the stage API,
  // never mounts over a media track and cannot satisfy a programme receipt.
  if (document.currentScript.hasAttribute('data-rehearsal-preview')) {
    const surface=document.getElementById('agendaProgrammeStage');
    if (!surface) return;
    window.KunyuRehearsalWings=Object.freeze({
      show(visible){
        if(!visible){spoken=null;detach();return}
        if(canvas)return;
        const plane=document.createElement('canvas');
        ctx=plane.getContext('2d',{alpha:false});if(!ctx)return;
        canvas=plane;canvas.width=800;canvas.height=450;
        canvas.setAttribute('aria-hidden','true');
        Object.assign(canvas.style,{position:'absolute',inset:'0',width:'100%',height:'100%',pointerEvents:'none'});
        ({draw,fill,grade}=geometry.painter(ctx));
        if(!logo){logo=new Image();logo.onload=()=>{force=true;request()};logo.src=logoURL.href}
        surface.append(canvas);activeSurface=true;force=true;clock=0;talk=spring();request();
      },
      speaking(on){if(!canvas||Boolean(spoken)===on)return;spoken=on?'rehearsal':null;force=true;request()}
    });
    document.addEventListener('visibilitychange',()=>{if(!document.hidden){force=true;request()}});
    return;
  }
  function align(){
    const v=currentVideo();
    if(!selected()||!hostScene()||!measured(v)){detach();return}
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
      ['playing','loadeddata','resize','emptied','transitionend'].forEach(type=>v?.addEventListener(type,align));});
    addEventListener('resize',align);document.addEventListener('visibilitychange',align);
    reduce.addEventListener?.('change',()=>{force=true;request()});
  }
  function clearSpeech(){clearTimeout(expiry);spoken=null;force=true;request()}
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
    if(data.status==='start'&&String(text).trim()&&key!==spoken){
      clearTimeout(expiry);spoken=key;force=true;request();
      // Media stop normally sends end/cancel; bound orphan intervals if the channel disappears.
      expiry=setTimeout(clearSpeech,Math.max(15000,Math.min(180000,String(text).length*900)));
    }else if(data.status==='end'&&(key===spoken||(data._remote_speech_id==null&&spoken?.startsWith('text:'))))clearSpeech();
  });
  const api={
    apply(state){const prev=selected()&&hostScene();lastState=state;
      if(!selected()||!hostScene()){clearSpeech();clock=0;talk=spring();detach();return}
      bind();if(!prev){clock=0;talk=spring()}align();},
    ready(want){if(!hostScene()||document.hidden||!measured(currentVideo()))return false;
      if(want==='native')return !selected()&&!canvas;
      if(want!==id||!selected()||!painted||!canvas?.isConnected||!logo?.naturalWidth||!activeSurface||video!==currentVideo())return false;
      const b=canvas.getBoundingClientRect(); return b.width>0&&b.height>0;},
    copyFrame(c,w,h){if(!api.ready(id))return false;c.drawImage(canvas,0,0,w,h);return true;}
  };
  window.KunyuStagePresenter=Object.freeze(api);
})();
