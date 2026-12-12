// A924: lofted alloy rails and spaced grille fins. Orthogonal logo stays in the DOM.
// No event on the mic, no audio graph. The existing RMS meter is the only input.
(function mount(){
  // The stage loads the shared geometry later in the same page. Keep the static badge
  // if its asset is missing; never block the call or microphone lifecycle for visuals.
  if(!window.KunyuA924Geometry){
    if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',mount,{once:true});
    return;
  }
  'use strict';
  const dialog = document.querySelector('#homeVoiceChat');
  const stage = dialog?.querySelector('.hv-rig');
  if (!stage) return;
  let ctx; // Allocate a backing store only while the local call is visible.
  const {sin,min,max}=Math, {painter,spring}=window.KunyuA924Geometry;
  const width=720,height=344,reduce=matchMedia('(prefers-reduced-motion: reduce)'),soft=t=>t*t*(3-2*t);
  let brush;function draw(...args){ctx.clearRect(0,0,width,height);brush.draw(...args)}
  let frame=0, last=0, phase, meter=0, clock, talk, focus, voice;
  function paint(now){
    frame=0;
    if(!dialog.open || document.hidden) return;
    const dt=last ? min(.042,max(0,(now-last)/1000)) : 0;
    last=now;
    clock+=dt;
    const active=phase==='reply', thinking=phase==='think';
    // One continuous opening shot; subsequent phases only steer the shot by a few degrees.
    const opening=soft(min(1,clock/2.08));
    const response=talk.step(active?1:0,active?6.4:8.6,dt);
    const hold=focus.step(thinking?1:0,7.2,dt);
    const level=voice.step(meter,24,dt);
    const drift=sin(clock*2.55);
    const breathe=sin(clock*4.12-.3);
    const yaw=-45+40.5*opening+response*(2.6+drift)-hold*3.4;
    const pitch=16.5-7.5*opening+hold*4.5+response*(2+drift*1.6);
    const lift=8+opening*12+response*(19+breathe*6)-hold*9+level*11;
    const flex=response*4*sin(clock*4.12+1.18)+hold*3+level*1.6;
    const beam=(clock/2.58)%1;
    const intensity=1-opening+opening*(response*.87+hold*.46+level*.24);
    if(phase==='still')draw(-3,9,22,0,0);
    else draw(yaw,pitch,lift,beam,intensity,flex);
    if(!stage.hasAttribute('data-ready')) stage.setAttribute('data-ready','');
    const moving=opening<1 || active || thinking || talk.moving || focus.moving || voice.moving || level!==meter || response!==Number(active) || hold!==Number(thinking);
    if(phase!=='still' && moving)frame=requestAnimationFrame(paint);
    else last=0;
  }
  function refresh(){
    if(!dialog.open || document.hidden){
      cancelAnimationFrame(frame);
      frame=last=meter=0;phase=null;
      if(ctx) {
        stage.removeAttribute('data-ready');
        stage.width=stage.height=1;
        ctx=brush=null;
      }
      return;
    }
    if (!ctx) {
      ctx=stage.getContext('2d');
      if (!ctx) return;
      brush=painter(ctx);
      const k=window.innerWidth<=440 ? 1 : 1.5;
      stage.width=width*k;
      stage.height=height*k;
      ctx.scale(k,k);
    }
    const state=dialog.dataset.callPhase;
    const speaking=state==='reply' || (state==='prepare' && phase==='reply');
    const next=reduce.matches?'still':speaking?'reply':/^(think|prepare|recognize)$/.test(state)?'think':'listen';
    // Ignore the noise floor; no frame loop while idle, hidden, or on reduced motion.
    const rms=+dialog.style.getPropertyValue('--voice-level')||0;
    const level=rms<.075?0:min(1,rms);
    if(phase===next && (meter===level || reduce.matches))return;
    if(!phase || phase==='still' || next==='still'){
      clock=phase?2.58:0;
      talk=spring();focus=spring();voice=spring();
    }
    phase=next;
    meter=level;
    if(!frame){
      last=performance.now();
      frame=requestAnimationFrame(paint);
    }
  }
  new MutationObserver(refresh).observe(dialog,{attributes:true,attributeFilter:['open','data-call-phase','style']});
  document.addEventListener('visibilitychange',refresh);
  reduce.addEventListener?.('change',refresh);
  refresh();
})();
