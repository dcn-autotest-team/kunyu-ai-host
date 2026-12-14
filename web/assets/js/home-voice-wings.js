// A924: lofted alloy rails and spaced grille fins. Orthogonal logo stays in the DOM.
// No event on the mic, no audio graph. The existing RMS meter is the only input.
(function mount(){
  // The stage loads the shared geometry later in the same page. Keep the static badge
  // if its asset is missing; never block the call or microphone lifecycle for visuals.
  if(!window.KunyuA924Geometry?.motion){
    if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',mount,{once:true});
    return;
  }
  'use strict';
  const dialog = document.querySelector('#homeVoiceChat');
  const stage = dialog?.querySelector('.hv-rig');
  if (!stage) return;
  let ctx; // Allocate a backing store only while the local call is visible.
  const {painter,motion,wavePath}=window.KunyuA924Geometry;
  const width=720,height=344,reduce=matchMedia('(prefers-reduced-motion: reduce)');
  const crest=dialog.querySelector('.hv-voice');
  let brush,frame=0,last=0,phase,meter=0,step;
  function paint(now){
    frame=0;
    if(!dialog.open || document.hidden) return;
    const shot=step(phase,meter,last?(now-last)/1000:0);
    ctx.clearRect(0,0,width,height);
    brush.draw(...shot.pose);
    if(crest){
      const [x,y,opacity]=shot.crest;
      crest.style.transform='scale('+x+','+y+')';
      crest.style.opacity=opacity;
    }
    if(!stage.hasAttribute('data-ready')) stage.setAttribute('data-ready','');
    last=shot.moving?now:0;
    if(shot.moving)frame=requestAnimationFrame(paint);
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
      // The original SVG/CSS remains a usable fallback when this optional script is unavailable.
      if(crest){
        crest.querySelector('path')?.setAttribute('d',wavePath);
        crest.style.animation=crest.style.transition='none';
      }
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
    const level=rms<.075?0:Math.min(1,rms);
    if(phase===next && (meter===level || reduce.matches))return;
    if(!phase || phase==='still' || next==='still'){
      step=motion();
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
