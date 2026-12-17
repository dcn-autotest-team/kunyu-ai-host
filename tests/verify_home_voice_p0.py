import asyncio, base64, hashlib, json, os, unittest
from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import BrowserType
from unittest.mock import patch
from . import verify_home_voice_opening as op

TAP = '''() => {
 const source = `registerProcessor('p0-probe',class extends AudioWorkletProcessor {
   constructor(){super();this.on=-1;this.hi=-1;this.low=0;this.count=0;this.n=0;}
   process(ins){const a=ins[0]?.[0]||[];
    for(let i=0;i<a.length;i++) if(Math.abs(a[i])>0.0001){
      const n=currentFrame+i;
      if(this.on<0)this.on=n;else this.low=Math.max(this.low,n-this.hi-1);
      this.hi=n;this.count++;
    }
    if((this.n++%12)===0)this.port.postMessage([this.on,this.hi,this.low,this.count,sampleRate]);
    return true;
   }
 });`;
 const ctx=contexts[0];
 return ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([source],{type:'text/javascript'}))).then(()=>{
   const micPort=window.mic;
   const probe=new P0NativeWorklet(ctx,'p0-probe');
   window.mic=micPort;
   probe.port.onmessage=(e)=>{window.p0meter=e.data;};
   const mute=ctx.createGain();mute.gain.value=0;probe.connect(mute).connect(ctx.destination);
   const connect=AudioNode.prototype.connect;
   AudioNode.prototype.connect=function(dst,...args){
     const ret=connect.call(this,dst,...args);
     if(this.context===ctx && dst===ctx.destination && this!==mute)connect.call(this,probe);
     return ret;
   };
   document.querySelector('#homeVoiceChat').addEventListener('kunyu-home-voice-timing',e=>p0timing.push(e.detail));
   window.p0send=(kind,n)=>{
      for(let chunk=0;chunk<n;chunk++){
       const samples=Float32Array.from({length:1024},(_,i)=>{
        const j=chunk*1024+i;
        if(kind==='noise')return .035*(Math.sin(j*2.399963)+Math.sin(j*1.7331));
        if(kind==='speech')return .038*Math.sin(j*.17)+.022*Math.sin(j*.106);
        return 0;
       });
       mic.onmessage({data:{samples,output:new Float32Array(1024)}});
      }
   };
 } );
}'''

class P0(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  init="window.P0NativeWorklet=window.AudioWorkletNode;\n"+op.base.INIT+"\nwindow.contexts=[];window.p0timing=[];const P0Context=AudioContext;window.AudioContext=class extends P0Context{constructor(...a){super(...a);contexts.push(this);}};"
  self.start_third=asyncio.Event();self.more_third=asyncio.Event();self.end_third=asyncio.Event()
  @web.middleware
  async def preview(request,handler):
   if not getattr(self,'stall_profile',False) or request.path!='/kunyu/api/tts/preview':return await handler(request)
   name=(await request.json())['text'];self.synth.append(name)
   stream=web.StreamResponse(headers={'Content-Type':'text/event-stream'});await stream.prepare(request)
   data=op.base.tone(14)[44:]
   await stream.write((op.frame('synthesizing')+op.frame('opening',text=name,channels=1,seconds=14)).encode())
   async def write(i):
    await stream.write(op.frame('audio',pace=3,samples=base64.b64encode(data[i:i+4800]).decode()).encode())
   await self.start_third.wait()
   try:
    for i in range(0,19200,4800): await write(i);await asyncio.sleep(.025)
    await self.more_third.wait()
    for i in range(19200,48000,4800):await write(i)
    await self.end_third.wait()
    for i in range(48000,len(data),4800):await write(i)
    await stream.write((op.frame('audio-end')+op.frame('done')).encode())
   except ConnectionResetError:
    pass
   return stream
  def server(app):app.middlewares.append(preview);return TestServer(app)
  self.addCleanup(self.end_third.set);self.addCleanup(self.more_third.set);self.addCleanup(self.start_third.set)
  launch=BrowserType.launch
  async def selected(browser,*a,**k):
   if os.getenv('ENGINE')=='firefox':
    return await launch(self.pw.firefox,*a,executable_path=os.environ['FIREFOX_EXECUTABLE'])
   return await launch(browser,*a,**k)
  with patch.object(op.base,'INIT',init),patch.object(op.base,'TestServer',server),patch.object(BrowserType,'launch',selected):
   await op.OpeningBrowser.asyncSetUp(self)
  self.addAsyncCleanup(op.OpeningBrowser.asyncTearDown,self)
  await self.page.evaluate(TAP)
 phase=op.OpeningBrowser.phase
 settled=op.OpeningBrowser.settled
 def report(self,case,**raw):print('P0_METRIC '+json.dumps(dict(case=case,**raw),ensure_ascii=False),flush=True)
 async def send(self,kind,count):await self.page.evaluate('([k,n])=>p0send(k,n)',[kind,count])

 async def test_idle_and_short(self):
  await self.send('zero',35)
  await self.page.wait_for_timeout(350)
  zero=len(self.packets)
  await self.send('noise',3)
  await self.send('zero',15)
  await self.page.wait_for_timeout(260)
  if self.packets:
   self.release.set()
   await self.settled()
  noise=len(self.packets)
  noise_posts=len(self.prompts)
  await self.send('speech',3)
  await self.send('zero',15)
  await self.page.wait_for_timeout(450)
  self.report('idle_short',engine=os.getenv('ENGINE','chromium'),zero_segments=zero,noise_segments=noise,noise_posts=noise_posts,short_segments=len(self.packets)-noise,short_posts=len(self.prompts)-noise_posts)
  self.assertEqual(zero,0)
  self.assertEqual(noise_posts,0)
  self.assertEqual(len(self.prompts)-noise_posts,1)

 async def test_output_steady_42s(self):
  labels=['开场。','过渡。']+[f'第{i}段。' for i in range(3,13)]
  lengths=[4.,4.]+[3.4]*10
  async def preview(route):
   name=route.request.post_data_json['text']
   self.synth.append(name)
   await asyncio.sleep(.16)
   await route.fulfill(body=op.base.tone(lengths[labels.index(name)]),content_type='audio/wav')
  await self.page.route('**/api/tts/preview',preview)
  body=''.join(op.clause(t,k,pace=0) for t,k in zip(labels[:2],lengths[:2]))+''.join(op.frame('sentence',text=t) for t in labels[2:])+op.frame('done')
  await self.page.evaluate('window.p0start=performance.now();window.p0startFrame=contexts[0].currentTime*contexts[0].sampleRate')
  await op.OpeningBrowser.speak(self,body)
  await self.page.wait_for_function("['listen','error'].includes(document.querySelector('#homeVoiceChat').dataset.callPhase)&&framesOut.length>0",timeout=62000)
  await self.page.wait_for_timeout(140)
  raw=await self.page.evaluate('''() => ({meter:p0meter,inputFrame:p0startFrame,timing:p0timing, scheduled:framesOut.map(x=>x.source.buffer.length), played:document.querySelector('[role=log]').textContent, phase:document.querySelector('#homeVoiceChat').dataset.callPhase})''')
  on,hi,low,nonzero,rate=raw['meter']
  raw['sha256']=hashlib.sha256((op.base.ROOT/'web/assets/js/home-voice-chat.js').read_bytes()).hexdigest()
  raw.update(first_audio_ms=round((on-raw['inputFrame'])*1000/rate,2),max_internal_zero_ms=low*1000/rate,actual_span_ms=(hi-on+1)*1000/rate,expected_sample_count=round(sum(lengths)*rate),scheduled_sample_count=sum(raw['scheduled']))
  self.report('steady_42s',engine=os.getenv('ENGINE','chromium'),**raw)
  self.assertEqual(raw['phase'],'listen')
  self.assertIn(''.join(labels),raw['played'])
  self.assertEqual(raw['played'].count(''.join(labels)),1)
  self.assertEqual(self.synth,labels[2:])
  self.assertEqual(raw['scheduled_sample_count'],raw['expected_sample_count'])
  self.assertLessEqual(raw['max_internal_zero_ms'],25)
  self.assertLess(abs(raw['actual_span_ms']-42000),30)

 async def test_output_44s_with_main_thread_stall(self):
  self.stall_profile=True
  await self.page.evaluate('''()=>{
   window.p0schedule=[];const orig=AudioBufferSourceNode.prototype.start;
   AudioBufferSourceNode.prototype.start=function(at){p0schedule.push({at,length:this.buffer.length,end:at+this.buffer.duration});return orig.call(this,at);};
  }''')
  labels=['第一段。','第二段。','第三段。']
  body=op.clause(labels[0],15,pace=0)+op.clause(labels[1],15,pace=0)+op.frame('sentence',text=labels[2])+op.frame('done')
  await self.page.evaluate('window.p0startFrame=contexts[0].currentTime*contexts[0].sampleRate')
  await op.OpeningBrowser.speak(self,body)
  await self.page.wait_for_function('p0schedule.length>=2&&contexts[0].currentTime>=p0schedule[1].end-2.1',timeout=40000)
  self.start_third.set()
  await self.page.wait_for_function('p0schedule.length>=3',timeout=3000)
  await self.page.evaluate('window.p0prefixEnd=p0schedule.at(-1).end')
  self.more_third.set()
  try:
   block=await self.page.evaluate('''async()=>{
    const ctx=contexts[0],target=p0prefixEnd-.76;
    while(ctx.currentTime<target)await new Promise(r=>requestAnimationFrame(r));
    const from=ctx.currentTime;const end=performance.now()+880;while(performance.now()<end){}
    return {from,to:ctx.currentTime,prefixEnd:p0prefixEnd};
   }''')
  finally:self.end_third.set()
  await self.page.wait_for_function("['listen','error'].includes(document.querySelector('#homeVoiceChat').dataset.callPhase)&&framesOut.length>0",timeout=30000)
  await self.page.wait_for_timeout(140)
  raw=await self.page.evaluate("""()=>({meter:p0meter,inputFrame:p0startFrame,timing:p0timing,scheduled:p0schedule,played:document.querySelector('[role=log]').textContent,phase:document.querySelector('#homeVoiceChat').dataset.callPhase})""")
  on,hi,low,nonzero,rate=raw['meter']
  samples=sum(x['length'] for x in raw['scheduled'])
  gap=low*1000/rate
  self.report('stall_44s',engine=os.getenv('ENGINE','chromium'),block=block,first_audio_ms=(on-raw['inputFrame'])*1000/rate,max_internal_zero_ms=gap,actual_span_ms=(hi-on+1)*1000/rate,total=samples,**raw)
  self.assertEqual(raw['phase'],'listen')
  self.assertEqual(raw['played'].count(''.join(labels)),1)
  self.assertEqual(self.synth,[labels[2]])
  self.assertEqual(samples,44*rate)
  self.assertLessEqual(gap,55)
