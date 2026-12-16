// Xiaotai uses only the level of local playback; no mic, new decoder or stage control.
(() => {
  'use strict';
  const geom=window.KunyuA924Geometry, dialog=document.querySelector('#homeVoiceChat');
  const stage=dialog?.querySelector('.hv-rig');
  if(!stage||!geom?.draw)return;
  const width=720,height=405,reduce=matchMedia('(prefers-reduced-motion: reduce)');
  let art,ctx,frame=0,last=0,phase,step=geom.motion(),meter=0;
  let previous=-1;
  function paint(now){
    frame=0;
    if(!ctx||!dialog.open||document.hidden)return;
    const shot=step(phase,meter,last?(now-last)/1000:0);
    const level=Math.round(shot.level*256)/256;
    if(level!==previous){
      const ready=geom.draw(ctx,art,{rms:level,reducedMotion:reduce.matches});
      if(ready)previous=level;
      stage.toggleAttribute('data-ready',ready);
      stage.toggleAttribute('data-tai',ready);
    }
    last=shot.moving?now:0;
    if(shot.moving)frame=requestAnimationFrame(paint);
  }
  function refresh(){
    if(!dialog.open||document.hidden){
      cancelAnimationFrame(frame);
      frame=last=meter=0;phase=null;previous=-1;step=geom.motion();
      if(ctx){
        stage.removeAttribute('data-ready');stage.removeAttribute('data-tai');
        stage.width=stage.height=1;ctx=null;
      }
      return;
    }
    if(!ctx){
      ctx=stage.getContext('2d',{alpha:false});
      if(!ctx)return;
      if(!art){
        art=new Image();
        art.onload=()=>{previous=-1;if(ctx&&dialog.open&&!document.hidden&&!frame)frame=requestAnimationFrame(paint)};
        art.src=new URL('assets/a924-kuntai.jpg?v=20261216-tai-silver',document.baseURI).href;
      }
      const k=innerWidth<=440?1:1.5;
      stage.width=Math.round(width*k);stage.height=Math.round(height*k);
    }
    const state=dialog.dataset.callPhase;
    const next=reduce.matches?'still':state==='reply'?'reply':'listen';
    const value=next==='reply'?+dialog.style.getPropertyValue('--voice-level')||0:0;
    const level=value<.035?0:Math.min(1,value);
    if(next===phase&&level===meter)return;
    if(next==='still'){step=geom.motion();previous=-1;}
    phase=next;meter=level;
    if(!frame){last=performance.now();frame=requestAnimationFrame(paint);}
  }
  new MutationObserver(refresh).observe(dialog,{attributes:true,attributeFilter:['open','data-call-phase','style']});
  document.addEventListener('visibilitychange',refresh);
  reduce.addEventListener?.('change',refresh);
  refresh();
})();
