/*
 * T·AI | Silver-wing signature. Uses the original user-supplied JPEG, not
 * the motion reference. One halo; no floor, louvers, lens flares or labels.
 * Canvas only: no DOM, I/O, audio handles or timers.
 */
(function(scope){
 'use strict';
 if(scope.KunyuA924Geometry) return;
 const {abs,max,min,pow,sqrt,exp}=Math;
 const cap=(x)=>max(0,min(1,Number(x)||0));
 const center={x:960,y:546};
 function draw(c,art,o={}){
   if(!c||!art||art.complete===false||!(art.naturalWidth||art.width)||!(art.naturalHeight||art.height))return false;
   const w=Number(o.width)||c.canvas.width,h=Number(o.height)||c.canvas.height;
   const scale=min(w/1920,h/1080), still=!!o.reducedMotion;
   if(!(scale>0))return false;
   const a=still?0:cap(o.rms),l=still?0:cap(o.low==null?a:o.low);
   const warm=still?0:cap(o.presence==null?l*.62+a*.38:o.presence);
   const r=115+32*warm+32*pow(a,.75), y=center.y;
   c.save();c.translate(w/2,h/2);c.scale(scale,scale);
   c.translate(-960,-540);
   if(o.background!==false){
     c.fillStyle='#030304';c.fillRect(960-w/(scale*2),540-h/(scale*2),w/scale,h/scale);
   }
   // One soft annular gradient plus its faint spill, driven by real input only.
   // Counts as one ring in both the film and the browser asset.
   const g=c.createRadialGradient(center.x,y,0,center.x,y,r*1.86);
   const s=(q)=>'rgba(217,224,238,'+(q*(.15+.85*max(a,warm*.82)))+')';
   const crest=1/1.86;
   g.addColorStop(0,s(.085));
   g.addColorStop(.20,s(.032));
   g.addColorStop(crest-.084,s(.004));
   g.addColorStop(crest-.027,s(.080));
   g.addColorStop(crest,s(.43));
   g.addColorStop(crest+.015,s(.18));
   g.addColorStop(crest+.058,s(.058));
   g.addColorStop(.81,s(.013));
   g.addColorStop(1,s(0));
   c.fillStyle=g;c.fillRect(center.x-r*1.86,y-r*1.86,r*3.72,r*3.72);
   // The approved original has a black matte. Screen preserves the fine silver
   // edges and fresh brand pixels without re-creating the text or importing
   // a single pixel from the new video reference.
   c.globalCompositeOperation='screen';
   c.drawImage(art,317,493,1414,171,253,y-138,1414,171);
   c.restore();
   return true;
 }
 // Per-surface envelope; no red accents, geometric animation or phantom
 // speech. Render the same halo as the approved film and stop when at rest.
 function motion(){
   let level=0;
   return function step(phase, input, dt){
     const target=phase==='reply'?cap(input):0;
     if(phase==='still')level=0;
     else {
       level+=(target-level)*(1-exp(-max(.012,min(.25,dt))*(target>level?22:13)));
       if(abs(level-target)<.002)level=target;
     }
     const moving=level!==target;
     return {level,moving,kind:phase==='reply'?'speaking':phase==='think'?'thinking':moving?'settling':'still'};
   };
 }
 const normalize=rms=>cap(sqrt(max(0,rms-.003)*3.2));
 function poster(c,img,w,h){
   if(!img?.naturalWidth)return false;
   const k=min(w/img.naturalWidth,h/img.naturalHeight);
   const sw=img.naturalWidth*k,sh=img.naturalHeight*k;
   c.fillStyle='#030304';c.fillRect(0,0,w,h);
   c.drawImage(img,(w-sw)/2,(h-sh)/2,sw,sh);
   return true;
 }
 scope.KunyuA924Geometry=Object.freeze({draw,motion,normalize,poster});
})(typeof window==='object'?window:globalThis);
