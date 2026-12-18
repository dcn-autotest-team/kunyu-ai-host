"""Offline director page QA with controlled show-control HTTP responses.

Run KUNYU_TEST_CHROMIUM=/path/to/chromium python tests/verify_director_take_reason.py
from the repository checkout. Optional KUNYU_TAKE_REASON_BASELINE=/path/to/old.html
runs the known red page alongside the installed candidate. No real session or audience I/O.
"""
from copy import deepcopy
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json, os, threading, time
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect
ROOT=Path(__file__).resolve().parents[1]
BASELINE=os.getenv('KUNYU_TAKE_REASON_BASELINE')
class H(SimpleHTTPRequestHandler):
 def log_message(self,*args): pass
 def do_GET(self):
  p=urlsplit(self.path).path
  if BASELINE and p=='/baseline/console-next.html':
   self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers()
   self.wfile.write(Path(BASELINE).read_bytes());return
  if '/assets/' in p:
   self.path='/assets/'+p.split('/assets/',1)[-1]
  return super().do_GET()
def grab(p):
 return p.evaluate("""() => {
 const read=id=>document.getElementById(id), take=read('take'), label=read(take.getAttribute('aria-describedby'));
 const box=e=>{const r=e?.getBoundingClientRect();return r?{x:r.x,y:r.y,r:r.right,b:r.bottom,w:r.width,h:r.height}:null};
 const overlap=(a,b)=>a&&b?Math.max(0,Math.min(a.r,b.r)-Math.max(a.x,b.x))*Math.max(0,Math.min(a.b,b.b)-Math.max(a.y,b.y)):0;
 const x=box(take), y=box(read('back')), black=box(read('black')), panic=box(read('panic')), l=box(label);
 const tray=box(read('phoneCueBar')),toast=box(read('message'));
 return {disabled:take.disabled, text:take.textContent, desc:label?.textContent??'',
  described:label?.id??'', visible:!!label&&!label.hidden&&l.h>0, role:label?.getAttribute('role')??'',
  target:[x.h,y.h,black.h,panic.h], labelCut:overlap(l,x)+overlap(l,y),
  safetyCut:overlap(x,black)+overlap(x,panic)+overlap(y,black)+overlap(y,panic),
  toastTray:overlap(toast,tray), overflow:document.documentElement.scrollWidth-innerWidth,
  footer:tray.h, footerGap:tray.b?innerHeight-tray.b:0}
 }""")
def require(p,v):
 expect(p.locator('#take')).to_be_disabled()
 b=grab(p)
 assert b['visible'] and b['role']=='status' and b['desc']==v,b
 assert not b['labelCut'] and not b['toastTray'] and not b['safetyCut'] and not b['overflow'] and min(b['target'])>=44,b
 return b
def run(browser,origin,variant,case,w,h):
 p=browser.new_page(viewport={'width':w,'height':h},has_touch=w<601)
 errors=[]; bad_scripts=[]; writes=[]; actions=[]
 p.on('pageerror',lambda err:errors.append(str(err)))
 p.on('response',lambda r:bad_scripts.append(r.url) if r.status>=400 and r.request.resource_type=='script' else None)
 shot={'scene':'lower_third','data':{'name':'嘉宾对谈','title':'','note':'kunyu:title-card'}}
 state=dict(revision=40,updated_at=int(time.time()*1000),stage={'online':True,'stale':False,'page':'index','viewport':{'visible':True}},
   program={**deepcopy(shot),'prev':[]},preview=deepcopy(shot),graphic={},audio={'muted':False},captions={'visible':True},meeting={'instance_id':'test-live'},display={},avatar={'desired':'disconnected','conn':'idle'})
 if case=='confirmed':state['preview']['data']['name']='换到开场'
 if case=='pending':state['graphic']['preview']={'id':'a'*32,'kind':'material','text':'资料首屏','title':'资料首屏','layout':'full','page':1,'taken_at':None,'cue_id':None,'rundown_id':None}
 def intercept(route):
  q=route.request; path=urlsplit(q.url).path
  if not q.url.startswith(origin+'/'):return route.abort()
  if q.method not in ('GET','HEAD'):writes.append((q.method,path))
  if '/api/' not in path:return route.continue_()
  if path.endswith('/api/show/state'):return route.fulfill(json={'code':0,'data':state})
  if path.endswith('/api/show/command'):
   req=q.post_data_json; action=req['action'];actions.append(action)
   assert req['expected_revision']==state['revision'], req
   if action=='lease_acquire':
    state['lease']={'id':'fixture-lease','control_run':'fixture-run','actor':req['actor'],'expires_at':int(time.time()*1000)+120000}
    return route.fulfill(json={'code':0,'data':{'lease_id':'fixture-lease','state':state}})
   if action in ('take','graphic_take'):
    state['revision']+=1
    if action=='take':
     state['program']=deepcopy(state['preview']);state['program']['prev']=[shot]
    if action=='graphic_take':
     state['graphic']['program']={**state['graphic']['preview'],'taken_at':int(time.time()*1000)}
    return route.fulfill(json={'code':0,'data':{'state':state,'revision':state['revision'],
     'degraded':case=='pending','ack':{'acked':case!='pending','delivered':case!='pending'}}})
   return route.fulfill(status=400,json={'code':'unexpected'})
  if path.endswith('/api/show/verify-graphic-output'):
   actions.append('verify')
   req=q.post_data_json
   assert req['revision']==state['revision'] and req['graphic']['id']==state['graphic']['program']['id']
   # Actual #694 JSON API shape; receipt is simulated, not a physical screen observation.
   return route.fulfill(json={'code':0,'data':{'confirmed':True,'revision':state['revision']}})
  return route.fulfill(json={'code':0,'data':{}})
 p.route('**/*',intercept)
 path='/baseline/console-next.html' if variant=='baseline' else '/console-next.html'
 p.goto(origin+path+('' if case=='demo' else '?rehearsal=1&token=fixture'),wait_until='load')
 out={}; take=p.locator('#take')
 if case=='demo':
  expect(p.locator('.mode-badge')).to_contain_text('操作不会上屏')
  expect(take).to_be_enabled(); take.click()
  expect(p.locator('#message')).to_contain_text('模拟上屏')
  if variant=='baseline':
   expect(take).to_be_disabled()
   out['baseline']=grab(p);assert not out['baseline']['described'],out
  else:
   expect(p.locator('#cutReason')).to_have_text('本机演示已应用 · 不会上屏')
   p.wait_for_timeout(2800) # wait until transient toast is gone
   out['demo']=require(p,'本机演示已应用 · 不会上屏')
   p.locator('#back').click()
   expect(take).to_be_enabled();assert not grab(p)['described']
  assert not writes,writes
 else:
  p.wait_for_function("window.KunyuRehearsal?.status().connected")
  p.evaluate("KunyuRehearsal.stop()")
  if case=='readonly':
   if variant=='baseline':
    expect(take).to_be_disabled()
    out['baseline']=grab(p);assert not out['baseline']['described'],out
   else:
    out['readonly']=require(p,'只读：请先接管播控')
   assert not actions and all(path.endswith('/api/show/prewarm-agenda') for _,path in writes),(actions,writes)
  else:
   p.evaluate("KunyuRehearsal.acquire()")
   p.wait_for_function("KunyuRehearsal.status().writable")
   if case=='disconnected':
    state['stage']['online']=False
    p.evaluate("KunyuRehearsal.freshState()")
    out['disconnected']=require(p,'大屏未连接，无法确认')
    assert actions==['lease_acquire'],actions
   elif case=='confirmed':
    expect(take).to_be_enabled();take.click()
    expect(p.locator('#cutReason')).to_have_text('大屏已确认显示')
    out['confirmed']=require(p,'大屏已确认显示')
    assert actions==['lease_acquire','take'],actions
    state['stage']['viewport']['visible']=False
    p.evaluate("KunyuRehearsal.freshState()")
    out['background']=require(p,'大屏在后台，无法确认当前画面')
    state['stage']['viewport']['visible']=True
    p.evaluate("KunyuRehearsal.freshState()")
    out['foreground-stale']=require(p,'待播没有新画面')
    state['revision']+=1
    p.evaluate("KunyuRehearsal.freshState()")
    out['stale']=require(p,'待播没有新画面')
    assert actions==['lease_acquire','take'],actions
   elif case=='pending':
    expect(take).to_be_enabled();take.click()
    expect(take).to_have_text('核对状态')
    expect(p.locator('#takeOutcome')).to_contain_text('尚未确认上屏')
    b=grab(p);out['pending']=b
    assert b['visible'] and b['described']=='takeOutcome' and b['role']=='status' and not b['labelCut'] and not b['toastTray'] and not b['safetyCut'] and not b['overflow'],b
    assert actions==['lease_acquire','graphic_take'],actions
    take.click()
    expect(p.locator('#cutReason')).to_have_text('大屏已确认显示')
    out['late-proven']=require(p,'大屏已确认显示')
    assert actions==['lease_acquire','graphic_take','verify'],actions
 assert not errors and not bad_scripts,(errors,bad_scripts)
 print(json.dumps(dict(case=case,variant=variant,w=w,h=h,results=out,actions=actions,writes=writes),ensure_ascii=False),flush=True)
 p.close()
with ThreadingHTTPServer(('127.0.0.1',0),partial(H,directory=ROOT/'web')) as server:
 worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
 try:
  with sync_playwright() as x:
   b=x.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM') or None,args=['--no-sandbox','--disable-dev-shm-usage'])
   url=f'http://127.0.0.1:{server.server_port}'
   cases=os.getenv('CASES','demo confirmed pending disconnected readonly').split()
   widths=[(320,640),(390,844),(1440,900)]
   if BASELINE:
    for case in ('demo','readonly'):
     if case in cases:
      for w,h in widths[1:]:run(b,url,'baseline',case,w,h)
   for case in cases:
    for w,h in widths:run(b,url,'candidate',case,w,h)
   b.close()
 finally:server.shutdown();worker.join()
