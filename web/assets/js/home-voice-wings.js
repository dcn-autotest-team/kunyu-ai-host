// A924: lofted alloy rails and spaced grille fins. Orthogonal logo stays in the DOM.
// No event on the mic, no audio graph. The existing RMS meter is the only input.
(() => {
  'use strict';
  const dialog = document.querySelector('#homeVoiceChat');
  const stage = dialog?.querySelector('.hv-rig');
  if (!stage) return;
  let ctx; // Allocate a backing store only while the local call is visible.
  const {sin,cos,PI,abs,min,max,pow} = Math;
  const d2r = PI / 180;
  const width = 720, height = 344;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const soft = t => t*t*(3-2*t);
  const stripes = {
    brushed:['#475668','#b6c6d4','#faffff','#919faf','#424958','#657181','#f5faff','#c8d1db','#566576'],
    bright:['#b5c5d3','#faffff','#f6faff','#d5dfec','#8a99ad','#dbe4ef','#fff','#f6fcff','#d5dde4'],
    black:['#0b0f14','#1c2630','#425363','#111822','#070a10','#232937','#52606e','#151922','#080b11'],
    charcoal:['#222935','#384351','#758596','#222b36','#0d111a','#39414d','#7d8799','#293541','#151922'],
    red:['#641020','#b0001c','#f41b31','#ff6b74','#990012','#d7001b','#ff223b','#a90016','#640717'],
    rim:['#838c96','#fff','#fff','#dedee3','#747d8e','#fafcfd','#fff','#fff','#727f95']
  };
  function fill(poly,style,stroke) {
    ctx.beginPath();
    ctx.moveTo(poly[0][0],poly[0][1]);
    for(let i=1;i<poly.length;i++) ctx.lineTo(poly[i][0],poly[i][1]);
    ctx.closePath();
    ctx.fillStyle=style;
    ctx.fill();
    if(stroke){ctx.lineWidth=.8;ctx.strokeStyle=stroke;ctx.stroke()}
  }
  function grade(p,q,stops) {
    const g=ctx.createLinearGradient(p[0],p[1],q[0],q[1]);
    stops.forEach((c,i)=>g.addColorStop(i/(stops.length-1),c));
    return g;
  }
  function draw(yaw,pitch,lift,beam,intensity,flex=0) {
    ctx.clearRect(0,0,width,height);
    const a=yaw*d2r, b=pitch*d2r;
    const cy=cos(a),sy=sin(a),cx=cos(b),sx=sin(b);
    const scale=.995-.26*(Math.sqrt(sy*sy+.005)-.07);
    for(const dir of (yaw>0?[1,-1]:[-1,1])){
      // +z points towards the camera. Each rail revolves around the root of the badge.
      function section(u){
        const w=pow(max(0,sin(PI*u)),.68);
        const x=dir*(289*u), y=-12-32*(1-pow(1-u,3.7))-51*pow(u,7)-lift*u-flex*sin(PI*u);
        const z=20*w+9*pow(u,1.5);
        const h=33*w+9*(1-u), d=55*w+13*(1-u);
        return (dy=0,dz=0,offset=0) => {
          const xx=x+dir*offset, yy=y+dy*h, zz=z+d*dz;
          const depth=zz*cy-xx*sy;
          const k=scale*1020/(1020-depth*cx-yy*sx);
          return [360+dir*51+(xx*cy+zz*sy)*k,181+(yy*cx-depth*sx*.7)*k];
        };
      }
      const sweep=-.32*cos(2*PI*beam)*intensity + sy*dir*.28;
      const sections=Array.from({length:24},(_,i)=>section(i/23));
      let previousEdge;
      function rail(y1,z1,y2,z2,type){
        const edge=previousEdge?.y===y1 && previousEdge.z===z1
          ?previousEdge.points:sections.map(f=>f(y1,z1));
        const nextEdge=sections.map(f=>f(y2,z2));
        previousEdge={y:y2,z:z2,points:nextEdge};
        const points=edge.concat(nextEdge.slice().reverse());
        const g=ctx.createLinearGradient(edge[0][0],edge[0][1],edge[23][0],edge[23][1]);
        stripes[type].forEach((c,i)=>{
          const t=i/8;
          g.addColorStop(t+.9*sweep*t*(1-t),c);
        });
        fill(points,g);
      }
      // Front edge, inner wall and bevel on each blade are real projected planes.
      for(let i=0;i<16;i++){
        const n=(dir*sy>0?15-i:i),u=.046+.0589*n;
        const top=section(u);
        const bottom=section(u-(.047+.044*u)*sin(PI*u));
        const length=1.46+1.84*sin(PI*(u*.83));
        const spread=5.5, back=-.66,front=.25;
        const t=top(.78,front),l=top(.78,front,-spread),r=top(.78,front,spread);
        const bl=bottom(length,-.08,-spread),br=bottom(length,-.08,spread);
        const vl=top(.75,back,-spread),vr=top(.75,back,spread);
        const dl=bottom(length,-.63,-spread),dr=bottom(length,-.63,spread);
        const inner=dir*(vl[0]-l[0])<0;
        fill(inner?[l,vl,dl,bl]:[r,vr,dr,br],'#202a37');
        fill([dl,dr,br,bl],'#262c39','#717b88');
        const s=.5+.5*cos((u*1.9-sweep+sy*dir)*PI);
        const light=Math.round(81+88*s);
        fill([l,r,br,bl],grade(t,br,['#06090e','#303847','rgb('+light+','+(light+10)+','+(light+21)+')','#414c5a','#161c29','#818d9e']));
        fill([l,top(.78,front,-2.5),bottom(length,-.08,-2.75),bl],'#b2c0cf');
      }
      // Distinct joined faces avoid gaps even when the far wing turns away.
      rail(1.2,-.73,1.17,.34,'black');
      rail(-.16,-.74,1.2,-.73,'charcoal');
      rail(-.16,-.74,-.23,-.64,'rim');
      rail(-.23,-.64,-.22,.1,'charcoal');
      rail(-.22,.1,-.08,.42,'brushed');
      rail(-.08,.42,.01,.51,'rim');
      rail(.01,.51,.49,.56,'bright');
      rail(.49,.56,.61,.45,'brushed');
      rail(.61,.45,.82,.27,'black');
      rail(.69,.37,.87,.44,'red');
      rail(.86,.44,1.03,.48,'charcoal');
      rail(1.03,.48,1.15,.39,'brushed');
      rail(1.15,.39,1.17,.34,'rim');
      if(intensity>.001 && beam>0 && beam<1) {
        const f=section(beam), edge=f(.1,.45);
        const upper=sections.map(f=>f(-.22,-.6));
        const lower=sections.map(f=>f(1.15,.39)).reverse();
        const light=grade([edge[0]-54,edge[1]-22],[edge[0]+54,edge[1]+22],
                         ['#fff0','#fff3','#ffffffe8','#fff4','#fff0']);
        ctx.globalAlpha=min(1,beam*6,(1-beam)*7)*.85*min(1,intensity);
        fill(upper.concat(lower),light);
        const p=f(.77,.45);
        const halo=ctx.createRadialGradient(...p,0,...p,23);
        halo.addColorStop(0,'#fff');halo.addColorStop(.13,'#ffe4ce');
        halo.addColorStop(.34,'#ff675c80');halo.addColorStop(1,'#ff001000');
        ctx.globalAlpha=min(1,beam*5,(1-beam)*5)*min(1,intensity);
        ctx.fillStyle=halo;ctx.fillRect(p[0]-23,p[1]-23,46,46);
        ctx.globalAlpha=1;
      }
    }
  }
  // A target change never resets the lens, light, or velocity. This is the closed
  // form of a critically damped spring; the same timing works at 60 or 120 Hz.
  function spring() {
    let position=0, speed=0;
    return {
      step(target, rate, dt){
        const dx=position-target, c=speed+rate*dx, decay=Math.exp(-rate*dt);
        position=target+(dx+c*dt)*decay;
        speed=(speed-c*rate*dt)*decay;
        if(abs(position-target)<.00045 && abs(speed)<.004){
          position=target; speed=0;
        }
        return position;
      },
      get moving(){return speed!==0;}
    };
  }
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
        ctx=null;
      }
      return;
    }
    if (!ctx) {
      ctx=stage.getContext('2d');
      if (!ctx) return;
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
