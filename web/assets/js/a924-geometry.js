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
// --- Light ring, wing packet and spectrum effects (ported from the motion demos).
// All geometry is in the 1920x1080 design space and scaled by the draw() matrix.
const K=1920/1080, WING_WIDTH=1920*.80, WORDMARK_W=1920*.135, WORDMARK_Y=540-22;
const FX_PAL={
 female:[[107,232,255],[183,140,255],[255,134,208],[255,255,255]],
 male:[[246,220,160],[222,184,110],[255,245,220],[200,154,82]]
};
const FX_CORE={
 female:{wide:[55,68,140],tight:[190,170,200]},
 male:{wide:[70,52,24],tight:[200,178,130]}
};
function hasCanvas(){return typeof document!=='undefined'&&typeof document.createElement==='function'}
function palCol(pal,t){
 // Mirrors paletteAt but returns an [r,g,b] tuple for additive effects.
 const u=((t%1)+1)%1, n=pal.length-1, f=cap(u)*n, i=min(n-1,Math.floor(f));
 return mix(pal[i],pal[i+1],f-i);
}
function rotEllipse(c,x,y,rx,ry,ang,n){
 if(c.ellipse){c.beginPath();c.ellipse(x,y,rx,ry,ang,0,PI*2);c.fill();return}
 // Fallback polygon where ctx.ellipse is unavailable.
 n=n||16;const ca=cos(ang),sa=sin(ang);
 c.beginPath();
 for(let k=0;k<n;k++){
   const th=2*PI*k/n, ex=rx*cos(th), ey=ry*sin(th);
   const px=x+ex*ca-ey*sa, py=y+ex*sa+ey*ca;
   if(k===0)c.moveTo(px,py);else c.lineTo(px,py);
 }
 c.closePath();c.fill();
}
// Sample a polyline at u in [0,1]. Points are [x,y] pairs in any consistent space.
function sampleCurve(points,u){
 if(!points||!points.length)return null;
 const t=cap(u), f=t*(points.length-1), i0=Math.floor(f), i1=min(points.length-1,i0+1), a=f-i0;
 return [points[i0][0]+(points[i1][0]-points[i0][0])*a, points[i0][1]+(points[i1][1]-points[i0][1])*a];
}
function curveFrame(points,u){
 const p=sampleCurve(points,u);if(!p)return null;
 const p0=sampleCurve(points,max(0,u-.025))||p, p1=sampleCurve(points,min(1,u+.025))||p;
 const dx=p1[0]-p0[0],dy=p1[1]-p0[1],L=sqrt(dx*dx+dy*dy)||1;
 return {x:p[0],y:p[1],tx:dx/L,ty:dy/L,angle:Math.atan2(dy,dx)};
}
function polyfit(xs,ys,deg){
 const n=Math.min(deg,xs.length-1)+1;
 const a=Array.from({length:n},()=>new Array(n+1).fill(0));
 for(let i=0;i<xs.length;i++){
   const powers=[1];for(let j=1;j<2*n-1;j++)powers.push(powers[j-1]*xs[i]);
   for(let r=0;r<n;r++){
     for(let c=0;c<n;c++)a[r][c]+=powers[r+c];
     a[r][n]+=powers[r]*ys[i];
   }
 }
 for(let c=0;c<n;c++){
   let p=c;for(let r=c+1;r<n;r++)if(abs(a[r][c])>abs(a[p][c]))p=r;
   if(abs(a[p][c])<1e-12)return null;
   const tmp=a[c];a[c]=a[p];a[p]=tmp;
   for(let r=0;r<n;r++){
     if(r===c)continue;
     const f=a[r][c]/a[c][c];
     for(let k=c;k<=n;k++)a[r][k]-=f*a[c][k];
   }
 }
 return a.map((row,i)=>row[n]/row[i]);
}
const wingGeometryCache=new WeakMap();
// Derive wing centreline (alpha-weighted centroid per column) and upper contour
// (first opaque y per column) from the PNG alpha channel. Normalised image coords.
function wingGeometry(img){
 if(!readyImage(img))return null;
 if(wingGeometryCache.has(img))return wingGeometryCache.get(img);
 let result=null;
 if(hasCanvas()){
   try{
     const aw=384, ah=max(8,Math.round(aw*(img.naturalHeight||img.height)/(img.naturalWidth||img.width)));
     const cv=document.createElement('canvas');cv.width=aw;cv.height=ah;
     const x=cv.getContext('2d',{willReadFrequently:true});
     if(x&&x.getImageData){
       x.drawImage(img,0,0,aw,ah);
       const data=x.getImageData(0,0,aw,ah).data;
       const alpha=(px,py)=>data[(py*aw+px)*4+3]/255;
       const minWeight=1.4*(ah/256), mid=aw/2;
       const sides={};
       for(const side of ['L','R']){
         const xs=[];
         if(side==='L')for(let px=Math.floor(mid*.97);px>2;px--)xs.push(px);
         else for(let px=Math.ceil(mid*1.03);px<aw-3;px++)xs.push(px);
         const linePts=[],edgePts=[];
         for(const px of xs){
           let weight=0,wy=0,opaque=0,firstY=-1;
           for(let py=0;py<ah;py++){
             const v=alpha(px,py);
             if(v>.02){weight+=v*v;wy+=py*v*v;}
             if(v>60/255){opaque++;if(firstY<0)firstY=py;}
           }
           if(weight>=minWeight&&firstY>=0)linePts.push([px/aw,wy/weight/ah]);
           if(opaque>=2&&firstY>=0)edgePts.push([px/aw,firstY/ah]);
         }
        const fit=(pts)=>{
          if(pts.length<8)return null;
          // Fit in a normalised [-1,1] x-domain: raw x in [0,1] makes the
          // degree-5 normal equations ill-conditioned and flattens the curve.
          const x0=pts[0][0],x1=pts[pts.length-1][0],span=x1-x0||1;
          const us=pts.map(p=>((p[0]-x0)/span)*2-1);
          const coef=polyfit(us,pts.map(p=>p[1]),5);
          if(!coef)return null;
          const out=[];
          for(let i=0;i<64;i++){
            const u=-1+2*i/63;
            let y=0;
            for(let j=coef.length-1;j>=0;j--)y=y*u+coef[j];
            out.push([cap(x0+span*(u+1)/2),cap(y)]);
          }
          return out;
        };
         sides[side]={centerline:fit(linePts),edge:fit(edgePts)};
       }
       result=sides;
     }
   }catch(_){result=null}
 }
 wingGeometryCache.set(img,result);
 return result;
}
const glowSprites={};
function coreSprite(theme){
 if(theme in glowSprites)return glowSprites[theme];
 if(!hasCanvas()){glowSprites[theme]=null;return null}
 try{
   const w=220,h=100,cv=document.createElement('canvas');cv.width=w;cv.height=h;
   const x=cv.getContext('2d');
   if(!x||!x.createImageData||!x.putImageData){glowSprites[theme]=null;return null}
   const im=x.createImageData(w,h),d=im.data,core=FX_CORE[theme];
   for(let j=0;j<h;j++)for(let i=0;i<w;i++){
     const nx=(i/(w-1))*2-1, ny=(j/(h-1))*2-1, dd=nx*nx+ny*ny;
     const wide=exp(-dd*1.7), tight=exp(-dd*6.5), k=(j*w+i)*4;
     d[k]=min(255,wide*core.wide[0]+tight*core.tight[0]*.8);
     d[k+1]=min(255,wide*core.wide[1]+tight*core.tight[1]*.8);
     d[k+2]=min(255,wide*core.wide[2]+tight*core.tight[2]*.8);
     d[k+3]=255;
   }
   x.putImageData(im,0,0);glowSprites[theme]=cv;return cv;
 }catch(_){glowSprites[theme]=null;return null}
}
function drawCoreGlow(c,theme,time,still,energy){
 const sprite=coreSprite(theme);if(!sprite)return;
 const breath=still?.35:.5+.5*sin(time*2*PI/4.2);
 const alpha=(.10+.14*breath)*(.85+.30*min(1.2,energy));
 const rx=330*K*.80, ry=105*K*.80;
 c.save();c.globalCompositeOperation='lighter';c.globalAlpha=alpha;
 c.drawImage(sprite,960-rx,540-ry,rx*2,ry*2);
 c.restore();
}
function drawRings(c,theme,time,still,energy){
 if(still)return;
 const pal=FX_PAL[theme], period=6.8;
 const resp=.55+.65*min(1.2,max(0,energy));
 c.save();c.globalCompositeOperation='lighter';
 for(let k=0;k<3;k++){
   const p=((time/period)+k/3)%1;
   const r=140+(500-140)*p;
   const op=min(.20,.22*min(1,p*4)*pow(1-p,.55))*resp;
   const col=palCol(pal,(.55+.25*p)%.999);
   c.strokeStyle=rgba(col,op*.36);
   c.lineWidth=6;
   c.beginPath();c.arc(960,540,r,0,PI*2);c.stroke();
   c.strokeStyle=rgba(col,op);
   c.lineWidth=2;
   c.beginPath();c.arc(960,540,r,0,PI*2);c.stroke();
 }
 c.restore();
}
function drawWingFx(c,theme,assets,time,still,energy,warm){
 if(still)return;
 const pal=FX_PAL[theme],img=assets[theme+'-wings'];
 const geo=wingGeometry(img);if(!geo)return;
 const w=WING_WIDTH, h=w*(img.naturalHeight||img.height)/(img.naturalWidth||img.width);
 const bob=sin((time||0)*1.15)*2*(.35+warm), wx=960-w/2, wy=540-h/2+bob;
 const toCanvas=pts=>pts?pts.map(p=>[wx+p[0]*w,wy+p[1]*h]):null;
 c.save();c.globalCompositeOperation='lighter';
 for(const side of ['L','R']){
   const seg=geo[side];if(!seg)continue;
   const line=toCanvas(seg.centerline), edge=toCanvas(seg.edge);
   if(line&&line.length>1){
     for(let pk=0;pk<2;pk++){
       const per=5.0, ub=((time+pk*per*.5)%per)/per;
       if(ub<=.015||ub>=.995)continue;
       const fade=ub<.92?pow(sin(PI*min(1,ub/.92)),.7):max(0,(1-ub)/.08);
       const boost=(.55+.28*min(1.3,energy))*.62;
       const steps=18;
       for(let s=0;s<steps;s++){
         const u=ub-s*.010;if(u<=0)break;
         const fh=curveFrame(line,u);if(!fh)continue;
         const age=s/(steps-1), rx=(15-11.5*age)*K*.62, ry=max(1,rx*.26);
         const alpha=pow(1-age,2.2)*fade*boost;
         if(alpha<.025)continue;
         c.fillStyle=rgba(palCol(pal,.42+.45*(1-age)),min(.45,alpha));
         rotEllipse(c,fh.x,fh.y,rx,ry,fh.angle);
       }
       const fh=curveFrame(line,ub);if(!fh)continue;
       const core=min(.45,.42*fade*boost*1.6);
       c.fillStyle='rgba(255,250,255,'+cap(core).toFixed(3)+')';
       rotEllipse(c,fh.x,fh.y,11*K*.50,3.0*K*.50,fh.angle);
       const us=ub-.10;
       if(us>.02&&us<.95){
         const sp=curveFrame(line,us);if(sp){
           const sf=pow(sin(PI*min(1,max(0,us))),.6);
           c.fillStyle=rgba([255,250,240],.42*sf);
           c.beginPath();c.arc(sp.x,sp.y,2.2,0,PI*2);c.fill();
         }
       }
       if(ub>.87){
         const u2=min(1,(ub-.87)/.09), tw=pow(sin(PI*u2),1.2)*boost*.55;
         const tip=line[line.length-1], cw=cap(min(.45,tw));
         c.strokeStyle=rgba([255,252,240],cw);c.fillStyle=rgba([255,252,240],cw);
         c.beginPath();c.arc(tip[0],tip[1],3,0,PI*2);c.fill();
         c.lineWidth=1;c.beginPath();
         for(const [dx,dy] of [[1,0],[-1,0],[0,1],[0,-1]]){
           c.moveTo(tip[0],tip[1]);c.lineTo(tip[0]+dx*14*tw,tip[1]+dy*14*tw);
         }
         c.stroke();
       }
     }
   }
   if(edge&&edge.length>1){
     const per=5.0, prog=(time%per)/per, u0=max(0,prog-.42), u1=min(1,prog+.02);
     const op=.32*pow(sin(PI*cap(prog)),.55);
     if(u1-u0>.02&&op>.03){
       const mm=14;c.lineCap='round';
       for(let s=0;s<mm-1;s++){
         const tt=s/(mm-1), ua=u0+(u1-u0)*tt, ub2=u0+(u1-u0)*(tt+1/mm);
         const p0=sampleCurve(edge,ua), p1=sampleCurve(edge,ub2);if(!p0||!p1)continue;
         const aT=op*(.25+.75*tt), baseC=palCol(pal,.1+.65*tt);
         c.strokeStyle=rgba(baseC,.35*aT);c.lineWidth=max(1,1.8*K*.55);
         c.beginPath();c.moveTo(p0[0],p0[1]);c.lineTo(p1[0],p1[1]);c.stroke();
         c.strokeStyle=rgba([255,255,255],.75*aT);c.lineWidth=1;
         c.beginPath();c.moveTo(p0[0],p0[1]);c.lineTo(p1[0],p1[1]);c.stroke();
       }
     }
   }
 }
 c.restore();
}
function accessoryLayout(theme,img){
 if(theme==='male'){
  const h=186, top=540+78, w=h*(img?img.naturalWidth/img.naturalHeight:244/1457)*1.38;
   return {cx:960,cy:top+h/2,w,h,top};
 }
 // Final 2026-12-25 female layout: centred directly above the wordmark.
 const h=76, cy=482, w=h*(img?img.naturalWidth/img.naturalHeight:1335/506);
 return {cx:960,cy,w,h,top:cy-h/2};
}
function spectrumY(theme,img){
 // Sit clear below the accessory (bow bottom ~520 / tie bottom ~804).
 return theme==='male'?540+296:540+206;
}
const SPECTRUM={n:41,span:(41-1)*12/2,bw:5};
const BAND_GRID=7;
function bandAt(bands,p){
 const x=max(0,min(1,p))*(bands.length-1), i=Math.floor(x), f=x-i;
 return (bands[i]||0)+( (bands[min(bands.length-1,i+1)]||0) - (bands[i]||0))*f;
}
function spectrumBars(time,energy,still,bands){
 const lvl=still?.18:max(.18,min(1.0,energy)), out=[];
 const live=!still&&Array.isArray(bands)&&bands.length>=3&&energy>.02;
 for(let k=0;k<SPECTRUM.n;k++){
   const t=k/(SPECTRUM.n-1), edge=pow(sin(PI*t),1.1);
   let h;
   if(live){
     const p=Math.abs(t*2-1);
     const bv=bandAt(bands,p);
     const shimmer=.92+.08*sin(time*9.5+k*.9);
     h=2+edge*(2+24*min(1,bv)*shimmer)*max(.45,min(1,lvl*2.4));
   }else{
     const wv=.55+.45*sin(time*5.2+k*.38)+.25*sin(time*8.8+k*.38*1.7);
     h=2+max(0,wv)*lvl*edge*(18*(1920/1080)*.74);
   }
   if(edge<.16)h=min(h,2+8*edge/.16);
   out.push({x:960-SPECTRUM.span+2*SPECTRUM.span*t,h,edge,opacity:(.30+.65*edge)*max(.36,min(1,lvl))});
 }
 return out;
}
// 41 rounded bars under the accessory: real 7-band speech energy when
// available (low bands centred, high bands tapering to dots at the ends),
// multi-phase fallback when only a scalar level exists.
function drawSpectrum(c,theme,time,still,energy,y0,bands){
 y0=y0||746;
 const bw=SPECTRUM.bw, bars=spectrumBars(time,energy,still,bands);
 const palF=[[125,240,255],[201,162,255],[255,150,216],[255,242,251]];
 c.save();c.globalCompositeOperation='lighter';c.lineCap='round';c.lineWidth=bw;
 for(let k=0;k<bars.length;k++){
   const bar=bars[k], t=k/(bars.length-1);
   let col;
   if(theme==='male'){
     const g=1-Math.abs(t*2-1);
     col=[Math.round(255-7*g),Math.round(246-32*g),Math.round(224-84*g)];
   }else col=palF[Math.floor(k/3)%palF.length];
   c.strokeStyle=rgba(col,bar.opacity);
   if(bar.h<=bw+1){
     c.fillStyle=rgba(col,bar.opacity);
     c.beginPath();c.arc(bar.x,y0,bw/2,0,PI*2);c.fill();
   }else{
     const half=(bar.h-bw)/2;
     c.beginPath();c.moveTo(bar.x,y0-half);c.lineTo(bar.x,y0+half);c.stroke();
   }
 }
 c.restore();
}
const overlayCache=new WeakMap();
// Clipped accessory highlight: barely-there breath tint plus a very faint
// diagonal glint masked by the accessory PNG alpha.
function accessoryOverlay(img,theme,time,still,rms){
 if(still||!hasCanvas()||!readyImage(img))return null;
 try{
   const ar=(img.naturalWidth||img.width)/(img.naturalHeight||img.height);
   const maxDim=200, w=ar>=1?maxDim:max(12,Math.round(maxDim*ar));
   const h=ar>=1?max(12,Math.round(maxDim/ar)):maxDim;
   let cv=overlayCache.get(img);
   if(!cv||cv.width!==w||cv.height!==h){
     cv=document.createElement('canvas');cv.width=w;cv.height=h;overlayCache.set(img,cv);
   }
   const x=cv.getContext('2d');if(!x)return null;
   x.setTransform(1,0,0,1,0,0);x.globalCompositeOperation='source-over';x.clearRect(0,0,w,h);
   const breath=.5+.5*sin(time*2*PI/4.8);
   x.fillStyle=rgba(theme==='male'?[255,240,205]:[255,225,246],.02+.025*breath*(.5+.5*cap(rms)));
   x.fillRect(0,0,w,h);
   const p=(time%4.8)/4.8;
   if(p>.50&&p<.88){
     const prog=(p-.50)/.38, band=max(10,w*.14), cx=-40+(w+80)*prog;
     const grad=x.createLinearGradient(cx-band,0,cx+band,0);
     grad.addColorStop(0,'rgba(255,252,240,0)');
     grad.addColorStop(.5,'rgba(255,252,240,.32)');
     grad.addColorStop(1,'rgba(255,252,240,0)');
     x.fillStyle=grad;
     x.beginPath();
     x.moveTo(cx-band,0);x.lineTo(cx+band*.2,0);
     x.lineTo(cx+band*.2+w*.35,h);x.lineTo(cx-band+w*.35,h);
     x.closePath();x.fill();
   }
   x.globalCompositeOperation='destination-in';
   x.drawImage(img,0,0,w,h);
   x.globalCompositeOperation='source-over';
   return cv;
 }catch(_){return null}
}
const assetBgCache={};
function drawAssetBackground(c,theme,time,still,warm){
 if(hasCanvas()){
   let bg=assetBgCache[theme];
   if(!bg){
     bg=document.createElement('canvas');bg.width=960;bg.height=540;
     const x=bg.getContext('2d',{alpha:false});
     if(x){
       const male=theme==='male';
       x.fillStyle='#050608';x.fillRect(0,0,960,540);
       x.save();x.globalCompositeOperation='lighter';
       x.translate(480,270);x.scale(1,.5);
       const g=x.createRadialGradient(0,0,0,0,0,360);
       g.addColorStop(0,rgba(male?[16,10,5]:[16,10,26],1));
       g.addColorStop(.45,rgba(male?[8,5,3]:[7,5,11],1));
       g.addColorStop(1,'rgba(0,0,0,0)');
       x.fillStyle=g;x.fillRect(-360,-360,720,720);
       x.restore();
       assetBgCache[theme]=bg;
     }
   }
   if(assetBgCache[theme]){c.drawImage(assetBgCache[theme],0,0,1920,1080);return}
 }
 const male=theme==='male';
 c.fillStyle='#050608';
 c.fillRect(0,0,1920,1080);
 c.save();
 c.globalCompositeOperation='lighter';
 c.translate(960,540);c.scale(1,.5);
 const g=c.createRadialGradient(0,0,0,0,0,720);
 g.addColorStop(0,rgba(male?[16,10,5]:[16,10,26],1));
 g.addColorStop(.45,rgba(male?[8,5,3]:[7,5,11],1));
 g.addColorStop(1,'rgba(0,0,0,0)');
 c.fillStyle=g;c.fillRect(-720,-720,1440,1440);
 c.restore();
}
const flowCache=new WeakMap();
function drawAssetFlow(c,theme,img,time,still,energy,warm){
 if(still||!hasCanvas()||!readyImage(img))return;
 try{
   const bx=300,by=465,bw=1320,bh=145,cw=660,ch=73;
   let entry=flowCache.get(img);
   if(!entry){
     const cv=document.createElement('canvas');cv.width=cw;cv.height=ch;
     entry={cv,x:cv.getContext('2d')};flowCache.set(img,entry);
   }
   const x=entry.x;if(!x)return;
   x.setTransform(1,0,0,1,0,0);x.globalCompositeOperation='source-over';x.clearRect(0,0,cw,ch);
   x.setTransform(cw/bw,0,0,ch/bh,0,0);
   const lx=960-bx,cy=538-by,gain=.78+.26*min(1.2,max(0,energy));
   const stream=(dir,phase,amp,spread)=>{
     const prog=(time/4.4+phase)%1, envp=pow(sin(PI*min(1,prog)),.5);
     if(envp<.02)return;
     const cx2=lx+dir*(60+prog*590);
     const g=x.createRadialGradient(cx2,cy,0,cx2,cy,spread);
     const a=min(.95,amp*envp*gain);
     g.addColorStop(0,rgba([255,255,255],a));
     g.addColorStop(.42,rgba(theme==='male'?[255,242,214]:[235,242,255],a*.55));
     g.addColorStop(1,rgba([255,255,255],0));
     x.save();x.translate(cx2,cy);x.scale(1,.42);x.translate(-cx2,-cy);
     x.fillStyle=g;x.fillRect(cx2-spread,cy-spread*2.6,spread*2,spread*5.2);
     x.restore();
   };
   stream(-1,0,.50,150);stream(1,.06,.50,150);
   stream(-1,.52,.26,190);stream(1,.58,.26,190);
   x.setTransform(1,0,0,1,0,0);
   x.globalCompositeOperation='destination-in';
   const sx=(img.naturalWidth||img.width)/1920, sy=(img.naturalHeight||img.height)/1080;
   x.drawImage(img,bx*sx,by*sy,bw*sx,bh*sy,0,0,cw,ch);
   x.globalCompositeOperation='source-over';
   const bob=sin((time||0)*1.15)*2*(.35+warm);
   c.save();c.globalCompositeOperation='lighter';c.globalAlpha=.9;
   c.drawImage(entry.cv,bx,by+bob,bw,bh);
   c.restore();
 }catch(_){}
}
function drawAssetWings(c,theme,assets,a,warm,still,time){
 const img=assets[theme+'-wings'];
 const bob=still?0:sin((time||0)*1.15)*2*(.35+warm);
 c.save();
 c.globalAlpha=.96+.04*max(a,warm*.8);
 c.drawImage(img,0,bob,1920,1080);
 c.restore();
 drawAssetFlow(c,theme,img,time,still,a,warm);
}
function drawAssetWordmark(c,assets,theme,still,warm){
 const img=assets.wordmark;
 c.save();c.globalAlpha=1;c.drawImage(img,0,0,1920,1080);c.restore();
}
function drawAssetBow(c,assets,time,still,rms){
 const img=assets['female-bow'],box=accessoryLayout('female',img),w=box.w,h=box.h;
 const bob=still?0:sin((time||0)*1.5)*.8;
 c.save();
 c.translate(box.cx,box.cy+bob);
 c.rotate(still?0:sin((time||0)*1.2)*.008);
 c.shadowColor='rgba(230,210,245,.22)';
 c.shadowBlur=still?6:7+3*rms;
 c.drawImage(img,-w/2,-h/2,w,h);
 const ov=accessoryOverlay(img,'female',time,still,rms);
 if(ov){c.save();c.globalCompositeOperation='lighter';c.globalAlpha=.5;c.drawImage(ov,-w/2,-h/2,w,h);c.restore();}
 c.restore();
}
function drawAssetTie(c,assets,time,still,rms){
 const img=assets['male-tie'],box=accessoryLayout('male',img),w=box.w,h=box.h;
 const bob=still?0:sin((time||0)*1.4)*.6;
 c.save();
 c.translate(box.cx,box.cy+bob);
 c.rotate(still?0:sin((time||0)*1.1)*.006);
 c.shadowColor='rgba(230,210,170,.20)';
 c.shadowBlur=still?6:6+3*rms;
 c.drawImage(img,-w/2,-h/2,w,h);
 const ov=accessoryOverlay(img,'male',time,still,rms);
 if(ov){c.save();c.globalCompositeOperation='lighter';c.globalAlpha=.5;c.drawImage(ov,-w/2,-h/2,w,h);c.restore();}
 c.restore();
}
function drawBackground(c,theme,time,still,warm){
 const glows=theme==='male'
   ? [[960,520,720,'rgba(212,160,46,0.008)'],[960,560,420,'rgba(255,220,130,0.005)']]
   : [[640,540,780,'rgba(53,224,208,0.006)'],[1300,540,820,'rgba(192,92,255,0.006)'],[960,470,620,'rgba(255,177,92,0.004)']];
 c.fillStyle='#050608';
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
   // Fallback multi-color hair bow, matching the final centred layout above the mark.
  const cx=960, cy=482, s=.74;
   c.save();
   c.translate(cx,cy);
   c.rotate(still?0:sin((time||0)*1.3)*.025);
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
  // Speech energy drives the effects; with no audio (preview/rehearsal) fall
  // back to a gentle time-based pulse so the light feels alive but soft.
  const energy=still?0:max(min(1.5,a*1.4),.10+.05*sin(time*.9+1.1));
  const r=115+32*warm+32*pow(a,.75);
  const assets=assetLayer(theme,o.assets),artReady=readyImage(art);
  if(!assets&&!artReady)return false;
  c.save();
  c.imageSmoothingEnabled=true;c.imageSmoothingQuality='medium';
  c.translate(w/2,h/2);c.scale(scale,scale);c.translate(-960,-540);
  if(o.background!==false){
    if(assets)drawAssetBackground(c,theme,time,still,warm);
    else drawBackground(c,theme,time,still,warm);
  }
  if(assets){
    drawCoreGlow(c,theme,time,still,energy);
    drawRings(c,theme,time,still,energy);
    drawAssetWings(c,theme,o.assets,a,warm,still,time);
    drawAssetWordmark(c,o.assets,theme,still,warm);
    if(theme==='male') drawAssetTie(c,o.assets,time,still,a); else drawAssetBow(c,o.assets,time,still,a);
    const accImg=o.assets[theme==='male'?'male-tie':'female-bow'];
    drawSpectrum(c,theme,time,still,energy,spectrumY(theme,accImg),o.bands);
    // Asset themes use only the restrained spectrum row (no bottom waveform).
  }else{
    drawHalo(c,theme,r,.15+.85*max(a,warm*.82),a,warm,still,time);
    drawWings(c,theme,a,warm,still,time);
    drawLogo(c,art);
    if(theme==='male') drawTie(c,time,still,a); else drawBow(c,time,still,a);
    drawRings(c,theme,time,still,energy);
    drawSpectrum(c,theme,time,still,energy,590,o.bands);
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
scope.KunyuA924Geometry=Object.freeze({draw,layer,motion,normalize,poster,themeFor,wingGeometry,sampleCurve,curveFrame,accessoryLayout,spectrumY,spectrumBars});
})(typeof window==='object'?window:globalThis);
