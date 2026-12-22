/*
 * T·AI | Xiaotai host signature. Canvas only: no DOM, I/O, audio handles or
 * timers. Two themes follow the effective host voice:
 *   female — iridescent teal→blue→violet→magenta→gold with a colorful bow
 *   male   — black-gold palette with a gold necktie (award cue)
 * The original KUTAI logo pixels stay the brand anchor; wings and halo are
 * drawn as soft vector gradients so the theme works at every canvas size.
 */
(function(scope){
 'use strict';
 if(scope.KunyuA924Geometry) return;
 const {abs,max,min,pow,sqrt,exp,sin,cos,PI}=Math;
 const cap=(x)=>max(0,min(1,Number(x)||0));
 const center={x:960,y:546};
 const MALE_VOICE=/(^|[_.-])(m\d+|male|man|yunyang)([_.-]|$)/i;
 const FEMALE_HALO=[[0,102,124,255],[.15,57,184,255],[.25,53,224,208],[.40,79,227,176],
   [.55,122,124,255],[.70,192,92,255],[.82,240,100,184],[.92,255,177,92],[1,102,124,255]];
 const MALE_HALO=[[0,246,215,122],[.25,255,230,160],[.52,212,160,23],[.75,241,199,91],[1,246,215,122]];
 const MALE_TOKENS=['#fff2c0','#f4cf6a','#d9a62a','#9d6d10'];
 const FEMALE_WING_L=['#2fe0c8','#38b6ff','#5b7cff','#8064ff'];
 const FEMALE_WING_R=['#8064ff','#c05cff','#f064b8','#ffb15c'];

 function themeFor(o={}){
   const t=String(o.theme||'').toLowerCase();
   if(t==='male'||t==='female')return t;
   const v=String(o.voice||'').trim().toLowerCase();
   if(v==='zh_xt_m_yunyang'||MALE_VOICE.test(v))return 'male';
   return 'female';
 }
 function hex(value){
   const n=parseInt(String(value).replace('#',''),16);
   return [(n>>16)&255,(n>>8)&255,n&255];
 }
 function rgba(rgb,a){
   return 'rgba('+rgb[0]+','+rgb[1]+','+rgb[2]+','+cap(a).toFixed(3)+')';
 }
 function mix(a,b,t){
   return [Math.round(a[0]+(b[0]-a[0])*t),Math.round(a[1]+(b[1]-a[1])*t),Math.round(a[2]+(b[2]-a[2])*t)];
 }
 function paletteAt(palette,t){
   const u=((t%1)+1)%1;
   for(let i=1;i<palette.length;i++){
     if(u<=palette[i][0]){
       const a=palette[i-1],b=palette[i];
       const f=(u-a[0])/max(1e-6,b[0]-a[0]);
       return mix([a[1],a[2],a[3]],[b[1],b[2],b[3]],cap(f));
     }
   }
   const last=palette[palette.length-1];
   return [last[1],last[2],last[3]];
 }
 function gradient(c,x0,y0,x1,y1,colors){
   const g=c.createLinearGradient(x0,y0,x1,y1);
   colors.forEach((col,i)=>g.addColorStop(i/(colors.length-1),col));
   return g;
 }
const readyImage=img=>!!img&&img.complete!==false&&(img.naturalWidth||img.width)>0&&(img.naturalHeight||img.height)>0;
function assetLayer(theme,assets){
 if(!assets||!readyImage(assets.wordmark))return null;
 const wings=assets[theme+'-wings'],accent=assets[theme==='male'?'male-tie':'female-bow'];
 return readyImage(wings)&&readyImage(accent)?{wings,accent,wordmark:assets.wordmark}:null;
}
function drawAssetBackground(c,theme,time,still,warm){
 const male=theme==='male';
 c.fillStyle=male?'#080605':'#06050e';
 c.fillRect(0,0,1920,1080);
 const pulse=still?0:.05*sin((time||0)*1.8)*warm;
 const base=male?[168,120,44]:[112,72,190];
 const g=c.createRadialGradient(960,430,0,960,470,980);
 g.addColorStop(0,rgba(base,male?.34+pulse:.58+pulse));
 g.addColorStop(.32,rgba(male?[104,72,26]:[62,44,126],male?.24:.46));
 g.addColorStop(.62,rgba(male?[44,30,12]:[28,22,62],male?.14:.28));
 g.addColorStop(1,'rgba(0,0,0,0)');
 c.fillStyle=g;c.fillRect(0,0,1920,1080);
 c.save();
 c.globalCompositeOperation='lighter';
 const halo=c.createRadialGradient(960,540,0,960,540,820);
 const tint=male?[240,190,90]:[120,120,255];
 halo.addColorStop(0,rgba(tint,.05+.09*warm));
 halo.addColorStop(.55,rgba(tint,.03+.04*warm));
 halo.addColorStop(1,'rgba(0,0,0,0)');
 c.fillStyle=halo;c.fillRect(0,0,1920,1080);
 c.restore();
}
function drawAssetWings(c,theme,assets,a,warm,still,time){
 const img=assets[theme+'-wings'];
 const w=1920*.86,h=w*img.naturalHeight/img.naturalWidth;
 const bob=still?0:sin((time||0)*1.15)*4*(.35+warm);
 c.save();
 c.globalAlpha=.9+.1*max(a,warm*.8);
 c.shadowColor=theme==='male'?'rgba(245,198,96,.72)':'rgba(140,120,255,.72)';
 c.shadowBlur=still?30:34+28*warm;
 c.drawImage(img,960-w/2,540-h/2+bob,w,h);
 c.restore();
 if(!still&&warm>.02){
   c.save();c.globalCompositeOperation='lighter';
   const p=(time*.35)%1;
   for(const dir of [-1,1]){
     const x=960+dir*(160+560*p),y=520+60*p;
     const g=c.createRadialGradient(x,y,0,x,y,100);
     g.addColorStop(0,theme==='male'?'rgba(255,236,170,.10)':'rgba(200,240,255,.10)');
     g.addColorStop(1,'rgba(0,0,0,0)');
     c.fillStyle=g;c.fillRect(x-100,y-100,200,200);
   }
   c.restore();
 }
}
function drawAssetWordmark(c,assets,theme,still,warm){
 const img=assets.wordmark;
 const w=1920*.135,h=w*img.naturalHeight/img.naturalWidth;
 c.save();
 c.shadowColor=theme==='male'?'rgba(255,214,120,.5)':'rgba(170,150,255,.45)';
 c.shadowBlur=still?10:12+8*warm;
 c.drawImage(img,960-w/2,540-h/2,w,h);
 c.restore();
}
function drawAssetBow(c,assets,time,still,rms){
 const img=assets['female-bow'];
 const h=1080*.12,w=h*img.naturalWidth/img.naturalHeight;
 const cx=960+1920*.072,cy=540-1080*.16;
 const bob=still?0:sin((time||0)*1.5)*3;
 c.save();
 c.translate(cx,cy+bob);
 c.rotate(-.06+(still?0:sin((time||0)*1.2)*.02));
 c.shadowColor='rgba(240,150,230,.75)';
 c.shadowBlur=still?24:28+20*rms;
 c.drawImage(img,-w/2,-h/2,w,h);
 c.restore();
}
function drawAssetTie(c,assets,time,still,rms){
 const img=assets['male-tie'];
 const h=1080*.14,w=h*img.naturalWidth/img.naturalHeight;
 const cx=960,cy=540+1080*.05+h/2;
 const bob=still?0:sin((time||0)*1.4)*1.5;
 c.save();
 c.translate(cx,cy+bob);
 c.rotate(still?0:sin((time||0)*1.1)*.012);
 c.shadowColor='rgba(245,196,88,.7)';
 c.shadowBlur=still?20:24+18*rms;
 c.drawImage(img,-w/2,-h/2,w,h);
 c.restore();
}
function drawBackground(c,theme,time,still,warm){
  const glows=theme==='male'
    ? [[960,520,720,'rgba(212,160,46,0.008)'],[960,560,420,'rgba(255,220,130,0.005)']]
    : [[640,540,780,'rgba(53,224,208,0.006)'],[1300,540,820,'rgba(192,92,255,0.006)'],[960,470,620,'rgba(255,177,92,0.004)']];
  c.fillStyle=theme==='male'?'#050302':'#04060c';
  c.fillRect(0,0,1920,1080);
  c.save();
  c.globalCompositeOperation='screen';
  for(const [x,y,r,col] of glows){
    const g=c.createRadialGradient(x,y,0,x,y,r);
    g.addColorStop(0,col);g.addColorStop(.55,col.replace(/[\d.]+\)$/,'0.005)'));g.addColorStop(1,'rgba(0,0,0,0)');
    c.fillStyle=g;c.fillRect(x-r,y-r,r*2,r*2);
  }
  c.restore();
}
function drawHalo(c,theme,r,gain,a,warm,still,time){
  const palette=theme==='male'?MALE_HALO:FEMALE_HALO;
  c.save();
  c.globalCompositeOperation='lighter';
  const segments=96;
  const rotation=still?0:(time||0)*0.22;
   // Wide soft spill, then the crisp annulus. Alpha matches the approved
   // silver halo envelope so speech energy stays measurable.
   for(const pass of [{w:.30,alpha:.08},{w:.085,alpha:.43}]){
     c.lineWidth=max(.6,r*pass.w);
     if(c.createConicGradient){
       const grad=c.createConicGradient(-PI/2+rotation,center.x,center.y);
       for(const stop of palette){
         grad.addColorStop(stop[0],rgba([stop[1],stop[2],stop[3]],1));
       }
       c.globalAlpha=pass.alpha*gain;
       c.strokeStyle=grad;
       c.beginPath();c.arc(center.x,center.y,r,0,PI*2);c.stroke();
       continue;
     }
     c.globalAlpha=1;
     for(let i=0;i<segments;i++){
       const t0=i/segments,t1=(i+1)/segments;
       const ang=t0*PI*2-PI/2+rotation;
       const col=paletteAt(palette,t0);
       c.strokeStyle=rgba(col,pass.alpha*gain);
       c.beginPath();c.arc(center.x,center.y,r,ang,ang+(t1-t0)*PI*2);c.stroke();
     }
   }
   c.globalAlpha=1;
   const shimmer=still?0:.03*sin((time||0)*2.2)*pow(a,.6);
   const g=c.createRadialGradient(center.x,center.y,0,center.x,center.y,r*1.32);
   const glowCol=theme==='male'?[255,210,110]:[90,200,255];
   g.addColorStop(0,rgba(glowCol,(.021+.06*warm+shimmer)*gain));
   g.addColorStop(.62,rgba(glowCol,(.014+.03*warm)*gain));
   g.addColorStop(1,'rgba(0,0,0,0)');
   c.fillStyle=g;c.fillRect(center.x-r*1.32,center.y-r*1.32,r*2.64,r*2.64);
   c.restore();
 }
 function wingPath(c,dir){
   c.beginPath();
   c.moveTo(center.x+dir*18,526);
   c.bezierCurveTo(center.x+dir*170,486,center.x+dir*420,432,center.x+dir*690,416);
   c.bezierCurveTo(center.x+dir*560,486,center.x+dir*430,536,center.x+dir*250,552);
   c.bezierCurveTo(center.x+dir*150,560,center.x+dir*65,545,center.x+dir*18,526);
   c.closePath();
 }
 function drawWings(c,theme,a,warm,still,time){
   const left=theme==='male'?MALE_TOKENS.slice().reverse():FEMALE_WING_L;
   const right=theme==='male'?MALE_TOKENS:FEMALE_WING_R;
   const glow=theme==='male'?'rgba(240,190,80,.55)':'rgba(120,190,255,.45)';
   const alpha=.82+.18*max(a,warm*.8);
   c.save();
   c.globalCompositeOperation='lighter';
   c.shadowColor=glow;
   c.shadowBlur=still?16:18+26*warm;
   for(const dir of [-1,1]){
     wingPath(c,dir);
     const grad=dir<0
       ? gradient(c,center.x-690,430,center.x-18,526,left)
       : gradient(c,center.x+18,526,center.x+690,430,right);
     c.fillStyle=grad;
     c.globalAlpha=alpha;
     c.fill();
     c.globalAlpha=alpha*.55;
     c.strokeStyle=theme==='male'?'rgba(255,245,205,.75)':'rgba(255,255,255,.7)';
     c.lineWidth=1.6;
     c.beginPath();
     c.moveTo(center.x+dir*60,518);
     c.bezierCurveTo(center.x+dir*240,476,center.x+dir*450,434,center.x+dir*660,422);
     c.stroke();
   }
   c.restore();
   // Fine moving highlight along the wings while speaking.
   if(!still&&warm>.02){
     c.save();c.globalCompositeOperation='lighter';
     const p=(time*.35)%1;
     for(const dir of [-1,1]){
       const x=center.x+dir*(140+520*p), y=455+70*p;
       const g=c.createRadialGradient(x,y,0,x,y,90);
       g.addColorStop(0,theme==='male'?'rgba(255,236,170,.12)':'rgba(200,240,255,.12)');
       g.addColorStop(1,'rgba(0,0,0,0)');
       c.fillStyle=g;c.fillRect(x-90,y-90,180,180);
     }
     c.restore();
   }
 }
 function drawLogo(c,art){
   // Preserve exactly the approved KUTAI centre mark (no wings) from the art.
   c.save();
   c.globalCompositeOperation='screen';
   c.drawImage(art,950,560,210,100,886,475,210,100);
   c.restore();
 }
function drawWave(c,theme,a,warm,still,time){
  const palette=theme==='male'?['#fff0b8','#e6bf5a','#d4a017','#f4cf6a']
    :['#35e0d0','#38b6ff','#8064ff','#e45fc8','#ffb15c'];
  const span=420, baseY=1080*.745;
  const amp=still?(3+3*warm):(3+12*warm+17*a);
  c.save();
  c.globalCompositeOperation='lighter';
  c.globalAlpha=still?.35:(.25+.75*min(1,max(a,warm*.8)*1.5));
  c.lineWidth=3.2;
  c.shadowColor=theme==='male'?'rgba(240,190,80,.65)':'rgba(130,200,255,.6)';
  c.shadowBlur=still?8:10+10*warm;
  c.strokeStyle=gradient(c,center.x-span,0,center.x+span,0,palette);
  c.beginPath();
  for(let x=-span;x<=span;x+=6){
    const u=x/span, env=pow(max(0,1-u*u),1.35);
    const ph=still?0:(time||0)*6.4;
    const w=sin(x*.047+ph)*cos(x*.019-ph*.55);
    const y=baseY+w*env*amp;
    if(x===-span)c.moveTo(center.x+x,y);else c.lineTo(center.x+x,y);
  }
  c.stroke();
  c.restore();
}
 function drawBow(c,time,still,rms){
   // A refined multi-color hair bow on Xiaotai's right side.
  const cx=1150, cy=446, s=1;
   c.save();
   c.translate(cx,cy);
   c.rotate(-.16+ (still?0:sin((time||0)*1.3)*.025));
   c.scale(s,s);
   c.shadowColor='rgba(230,120,220,.55)';
   c.shadowBlur=still?12:14+10*rms;
   const grad=gradient(c,-70,-45,76,48,['#35e0d0','#38b6ff','#8064ff','#e45fc8','#ffb15c']);
   c.fillStyle=grad;
   c.strokeStyle='rgba(255,255,255,.55)';
   c.lineWidth=1.5;
  // Ribbon tails.
  for(const dir of [-1,1]){
    c.beginPath();
    c.moveTo(dir*6,16);
     c.bezierCurveTo(dir*18,42,dir*30,54,dir*42+dir*8,62);
     c.bezierCurveTo(dir*42,48,dir*28,30,dir*14,14);
     c.closePath();c.fill();c.stroke();
   }
   // Two loops.
   for(const dir of [-1,1]){
     c.beginPath();
     c.moveTo(dir*4,0);
     c.bezierCurveTo(dir*30,-42,dir*78,-38,dir*72,-4);
     c.bezierCurveTo(dir*68,26,dir*28,26,dir*4,0);
     c.closePath();c.fill();c.stroke();
     // Inner fold highlight.
     c.beginPath();
     c.moveTo(dir*14,-4);
     c.bezierCurveTo(dir*34,-22,dir*54,-20,dir*58,-6);
     c.bezierCurveTo(dir*52,10,dir*30,10,dir*14,-4);
     c.fillStyle='rgba(255,255,255,.22)';c.fill();
   }
   // Centre knot.
   c.beginPath();c.ellipse(0,0,14,18,0,0,PI*2);
   c.fillStyle=gradient(c,-14,-18,14,18,['#4fe3d0','#8064ff','#f064b8','#ffca6b']);
   c.fill();c.stroke();
   c.restore();
 }
 function drawTie(c,time,still,rms){
   // Formal gold necktie below the centre mark.
   const x=center.x;
   c.save();
   c.shadowColor='rgba(232,176,62,.55)';
   c.shadowBlur=still?10:12+8*rms;
  c.fillStyle=gradient(c,x-26,562,x+26,682,['#fff3c4','#f0c85c','#c99323','#8b5d0b']);
  c.strokeStyle='rgba(255,244,202,.65)';
  c.lineWidth=1.4;
  // Knot.
  c.beginPath();
  c.moveTo(x-17,574);c.lineTo(x+17,574);c.lineTo(x+12,598);c.lineTo(x-12,598);
  c.closePath();c.fill();c.stroke();
  // Blade.
  c.beginPath();
  c.moveTo(x-12,596);c.lineTo(x+12,596);c.lineTo(x+23,650);c.lineTo(x,678);c.lineTo(x-23,650);
  c.closePath();c.fill();c.stroke();
  // Fold shade and sheen.
  c.fillStyle='rgba(110,70,8,.30)';
  c.beginPath();c.moveTo(x,598);c.lineTo(x+12,596);c.lineTo(x+23,650);c.lineTo(x,678);c.closePath();c.fill();
  c.strokeStyle='rgba(255,248,214,.5)';c.lineWidth=1.2;
  c.beginPath();c.moveTo(x-7,606);c.lineTo(x-15,648);c.stroke();
   c.restore();
 }
function draw(c,art,o={}){
  const w=Number(o.width)||c.canvas.width,h=Number(o.height)||c.canvas.height;
  const scale=min(w/1920,h/1080),still=!!o.reducedMotion,theme=themeFor(o);
  if(!(scale>0))return false;
  const a=still?0:cap(o.rms),l=still?0:cap(o.low==null?a:o.low);
  const warm=still?0:cap(o.presence==null?l*.62+a*.38:o.presence);
  const time=still?0:(Number(o.time)||0);
  const r=115+32*warm+32*pow(a,.75);
  const assets=assetLayer(theme,o.assets),artReady=readyImage(art);
  if(!assets&&!artReady)return false;
  c.save();
  c.imageSmoothingEnabled=true;c.imageSmoothingQuality='high';
  c.translate(w/2,h/2);c.scale(scale,scale);c.translate(-960,-540);
  if(o.background!==false){
    if(assets)drawAssetBackground(c,theme,time,still,warm);
    else drawBackground(c,theme,time,still,warm);
  }
  if(assets){
    drawAssetWings(c,theme,o.assets,a,warm,still,time);
    drawAssetWordmark(c,o.assets,theme,still,warm);
    if(theme==='male') drawAssetTie(c,o.assets,time,still,a); else drawAssetBow(c,o.assets,time,still,a);
    drawWave(c,theme,a,warm,still,time);
  }else{
    drawHalo(c,theme,r,.15+.85*max(a,warm*.82),a,warm,still,time);
    drawWings(c,theme,a,warm,still,time);
    drawLogo(c,art);
    if(theme==='male') drawTie(c,time,still,a); else drawBow(c,time,still,a);
    drawWave(c,theme,a,warm,still,time);
  }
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
 function poster(c,img,w,h,o={}){
   if(!img?.naturalWidth)return false;
   const k=min(w/img.naturalWidth,h/img.naturalHeight);
   const sw=img.naturalWidth*k,sh=img.naturalHeight*k;
   const theme=themeFor(o);
   c.fillStyle=theme==='male'?'#050302':'#04060c';c.fillRect(0,0,w,h);
   c.drawImage(img,(w-sw)/2,(h-sh)/2,sw,sh);
   // Light themed overlay/accessory so the static fallback still reads as the
   // current voice theme when the main art cannot load.
   const scale=min(w/1920,h/1080);
   if(scale>0){
     c.save();
     c.translate(w/2,h/2);c.scale(scale,scale);c.translate(-960,-540);
     c.save();c.globalCompositeOperation='soft-light';
     c.fillStyle=theme==='male'
       ? gradient(c,250,430,1670,470,['rgba(255,220,130,.5)','rgba(180,120,20,.25)','rgba(255,220,130,.5)'])
       : gradient(c,250,430,1670,470,['rgba(53,224,208,.42)','rgba(128,100,255,.35)','rgba(240,100,184,.4)','rgba(255,177,92,.45)']);
     c.fillRect(240,395,1440,320);c.restore();
     if(theme==='male') drawTie(c,0,true,0); else drawBow(c,0,true,0);
     c.restore();
   }
   return true;
 }
function layer(o={}){
  return assetLayer(themeFor(o),o.assets)?'assets':'vector';
}
scope.KunyuA924Geometry=Object.freeze({draw,layer,motion,normalize,poster,themeFor});
})(typeof window==='object'?window:globalThis);
