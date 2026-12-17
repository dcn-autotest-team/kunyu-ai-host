'use strict';
const {readFileSync} = require('node:fs');
const assert = require('node:assert/strict');
const path = require('node:path');
const {test} = require('node:test');

const root = path.join(__dirname, '..');
const js = dir => readFileSync(path.join(dir, 'web/assets/js/home-voice-chat.js'), 'utf8');
function runFrame(source) {
  const section = (a, b) => {
    const i = source.indexOf(a), j = source.indexOf(b, i + 1);
    assert(i >= 0 && j > i, a);
    return source.slice(i, j);
  };
  // Exercise the shipped microphone frame path, replacing only its transport and environment.
  return new Function(`
    let session, tick, open, final, samples;
    const document={hidden:false}, turnDemo=false, dlg={};
    const eligible=()=>true, sync=()=>{}, speaker=()=>0, rememberOutput=()=>0;
    const speakerMatch=()=>false, newSpeaker=()=>false;
    const sendPcm=(s,pcm)=>{samples.push(...pcm);return true;};
    const phase=(s,p)=>{s.phase=p;};
    ${section('  function remember(s, pcm, limit)', '  function connectAnswer(s, node)')}
    ${section('  function frame(s, data, output, at)', '  // The relay,')}
    return frames => {
      tick=0; open=[]; final=[]; samples=[];
      const s=session={ctx:{sampleRate:16000}, phase:'listen', listenAfter:0, pre:[],
        room:{left:0}, rendered:[], interruptSamples:0, quiet:0, frames:0,
        ws:{readyState:1,send(json){(JSON.parse(json).is_speaking?open:final).push(tick);}}};
      for(const block of frames) {tick+=64; frame(s,block,undefined,tick/1000);}
      return {open,final,samples};
    };
  `)();
}

const candidate = runFrame(js(root));
const baseline = process.env.KUNYU_HOME_IDLE_BASELINE ? runFrame(js(process.env.KUNYU_HOME_IDLE_BASELINE)) : null;
const make = (n, f) => Array.from({length:n}, (_,i)=>f(i));
const silence = n => make(n,()=>0);
const chunks = pcm => make(Math.ceil(pcm.length/1024), i => {
  const frame = new Float32Array(1024);
  frame.set(pcm.slice(i*1024,(i+1)*1024));
  return frame;
});
const signal = pcm => chunks([...pcm, ...silence(16000)]);
const sin = (freq, i) => Math.sin(2*Math.PI*freq*i/16000);
let seed = 157;
const negatives = {
  silence:silence(16000),
  dc:make(1024,()=>.10),
  hum:make(12000,i=>.050*sin(85,i)),
  burst:make(1024,i=>.04*Math.sin(i*.09)),
  broadband:make(3072,()=>{
    seed=(Math.imul(1664525,seed)+1013904223)>>>0;
    return .11*(seed/2147483648-1);
  }),
};

test('idle ambient inputs never send ASR data', () => {
  for(const [name,pcm] of Object.entries(negatives)) {
    const frames=signal(pcm);
    assert.deepEqual(candidate(frames),{open:[],final:[],samples:[]},name);
    if(baseline) assert.equal(baseline(frames).final.length,name==='silence'?0:1,name);
  }
});

function voiceContract(pcm, onset=0) {
  const frames=signal([...silence(onset), ...pcm]), result=candidate(frames);
  assert.equal(result.open.length,1);
  assert.equal(result.final.length,1);
  if(!baseline) return;
  const old=baseline(frames), extra=result.samples.length-old.samples.length;
  assert.equal(old.open.length,1);
  assert.deepEqual(result.final,old.final);
  assert(result.open[0]-old.open[0]<=128);
  assert(extra>=0 && extra<=2048);
  assert.deepEqual(result.samples.slice(extra),old.samples);
}
test('120 ms quiet voicing survives every 4 ms worklet alignment', () => {
  const voiced=make(1920,i=>Math.min(1,i/120,(1919-i)/120)*
    (.030*sin(132,i)+.016*sin(264,i)+.012*sin(396,i)+.008*sin(660,i))*(.9+.1*sin(7,i)));
  for(let onset=0;onset<1024;onset+=64) voiceContract(voiced,onset);
});

function readPcm(name) {
  const r=readFileSync(path.join(root,'web/assets/demo-voice-samples',name+'.wav'));
  const fmt=r.indexOf(Buffer.from('fmt '),12), d=r.indexOf(Buffer.from('data'),20);
  assert.equal(r.readUInt16LE(fmt+8),1);
  assert.equal(r.readUInt16LE(fmt+10),1);
  assert.equal(r.readUInt16LE(fmt+22),16);
  const sourceRate=r.readUInt32LE(fmt+12), sourceCount=r.readUInt32LE(d+4)/2;
  return make(Math.floor(sourceCount*16000/sourceRate), i=>{
    const p=i*sourceRate/16000,k=Math.floor(p),x=r.readInt16LE(d+8+2*k);
    const y=k+1<sourceCount?r.readInt16LE(d+10+2*k):x;
    return (x+(p-k)*(y-x))/32768;
  });
}

test('seven speech recordings at four gains preserve the baseline PCM and endpoint', () => {
  for(const name of ['zh_fleurs_f01','zh_fleurs_m01','zh_fleurs_f02','zh_fleurs_m02','zh_meet_f01','zh_meet_m01','zh_f5_basic']) {
    const pcm=readPcm(name);
    for(const gain of [1,.5,.25,.125]) voiceContract(pcm.map(x=>x*gain),6400);
  }
});
