const fs=require('node:fs'), assert=require('node:assert/strict');
async function run(script, stallMs=0){
 const text=script.slice(script.indexOf('  function pairedPlayer'),script.indexOf('  async function answer')).trim();
 assert.ok(text.startsWith('function pairedPlayer'));
 let ms=10,id=0;const timers=new Map(), timeline=[], timing=[], captions=[];
 const timer=(fn,delay)=>(timers.set(++id,{fn,at:ms+delay}),id);
 async function tick(to,block=false){while(true){const x=[...timers].filter(([,v])=>v.at<=to).sort((a,b)=>a[1].at-b[1].at)[0];if(!x){ms=to;await Promise.resolve();return;}timers.delete(x[0]);ms=block?to:x[1].at;x[1].fn();await Promise.resolve();}}
 const createBuffer=(c,n,hz)=>{const channels=Array.from({length:c},()=>new Float32Array(n));return {length:n,duration:n/hz,getChannelData:k=>channels[k]};};
 const ctx={sampleRate:16000,get currentTime(){return ms/1000;},createBuffer,createBufferSource(){return {disconnect(){},start(at){const end=at+this.buffer.duration;timeline.push({at,end,n:this.buffer.length,zeros:this.buffer.getChannelData(0).reduce((n,x)=>n+(x===0),0)});timer(()=>this.onended(),1000*end-ms);}};}};
 const turn={startedAt:10,heard:''},s={turn,ctx,room:true};
 const player=Function('session','eligible','setTimeout','clearTimeout','performance','atob','clauseGain','connectAnswer','audioTiming','endOfPlayout','phase','turnDemo','presenterName','say','fail',text+'\nreturn pairedPlayer')(s,()=>true,timer,i=>timers.delete(i),{now:()=>ms},n=>'\x00 '.repeat(n),()=>1,()=>{},(_,kind,v)=>timing.push({kind,...v}),()=>{},()=>{},false,'AI',(_,t)=>captions.push(t),(_,err)=>{throw Error(err);});
 const wav=()=>{const a=createBuffer(1,224000,16000);a.getChannelData(0).fill(.25,0,222720);return a;};
 const a=player(s,turn,'前段。',1,14,Promise.resolve()).wave(wav());
 const b=player(s,turn,'中段。',1,14,a).wave(wav());
 await tick(26010);
 const c=player(s,turn,'后段。',1,14,b);
 for(let i=0;i<16;i++)c.append(2400,3);
 const end=timeline.at(-1).end;
 await tick(1000*(end-.78));
 if(stallMs)await tick(1000*(end-.78)+stallMs,true);
 for(let remaining=224000-16*2400;remaining>0;){const n=Math.min(remaining,2400);c.append(n,3);remaining-=n;}
 const done=c.end();await tick(60000);await done;
 return {firstMs:Math.round((timeline[0].at-.01)*1000),gapMs:Math.round(1000*Math.max(...timeline.slice(1).map((x,i)=>x.at-timeline[i].end))),nodes:timeline.length,frames:timeline.reduce((p,x)=>p+x.n,0),naturalSilence:timeline.reduce((p,x)=>p+x.zeros,0),heard:turn.heard,captions,timing};
}
(async()=>{const code=process.argv.slice(2).map(p=>fs.readFileSync(p,'utf8'));assert.equal(code.length,2);const results=[];for(const stallMs of [0,510,700,800,900,1030,1250,1450]){const [base,next]=await Promise.all(code.map(x=>run(x,stallMs)));for(const a of [base,next]){assert.equal(a.frames,672000);assert.equal(a.naturalSilence,2560);assert.equal(a.firstMs,32);assert.equal(a.heard,'前段。中段。后段。');assert.deepEqual(a.captions,['前段。','中段。','后段。']);}assert.ok(next.gapMs<=base.gapMs);if(!stallMs)assert.equal(base.gapMs,0);if(stallMs===900){assert.ok(base.gapMs>=120);assert.ok(next.gapMs<=1);assert.ok(next.nodes<=base.nodes+1);}results.push({stallMs,base,next});}console.log(JSON.stringify(results,null,2));})().catch(e=>{console.error(e);process.exitCode=1;});
