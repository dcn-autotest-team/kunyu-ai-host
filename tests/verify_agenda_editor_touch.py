
import argparse, json, threading, os
from collections import defaultdict
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect

class Quiet(SimpleHTTPRequestHandler):
 def log_message(self, *args): pass

def run(browser, get_url, width, height):
 ctx=browser.new_context(viewport={'width':width,'height':height},has_touch=width<=660)
 mutations=[]
 def handle(route):
  u=urlsplit(route.request.url)
  if u.hostname!='127.0.0.1': return route.abort()
  if '/api/' in u.path:
   if route.request.method not in ('GET','HEAD'): mutations.append(u.path)
   return route.fulfill(json={},status=404)
  return route.continue_()
 ctx.route('**/*',handle)
 page=ctx.new_page()
 page.goto(get_url, wait_until='domcontentloaded')
 editor=page.locator('button[data-a=editor]')
 editor.click(); d=page.get_by_role('dialog',name='编排会议议程',exact=True); expect(d).to_be_visible()
 d.locator('summary').click()
 d.locator('input[data-v=name]').fill('A/B 尺寸验证')
 controls=d.locator('button, input, select, textarea')
 rows=[]
 for el in controls.all():
  if not el.is_visible(): continue
  el.scroll_into_view_if_needed()
  rows.append(el.evaluate("""e=>{
   const r=e.getBoundingClientRect(),d=e.closest('dialog').getBoundingClientRect();
   const round=x=>Math.round(x*100)/100;
   const centers=[[.5,.5],[.1,.5],[.9,.5],[.5,.15],[.5,.85]];
   const matches=(x,y)=>{const at=document.elementFromPoint(x,y);return at===e||e.contains(at)||at?.closest('label')?.control===e};
   return {id:e.dataset.a||e.dataset.v,w:round(r.width),h:round(r.height),
     hit:centers.every(([u,v])=>matches(r.left+r.width*u,r.top+r.height*v)),
     center:matches(r.left+r.width*.5,r.top+r.height*.5),
     within:r.left>=d.left&&r.right<=d.right+.25,disabled:!!e.disabled};
  }"""))
 save=d.locator('button[data-a=save]')
 save.click(); expect(d.locator('[data-v=editorNote]')).to_have_text('本环节已更新。')
 expect(d.locator('input[data-v=name]')).to_have_value('A/B 尺寸验证')
 expect(save).to_be_disabled()
 previous=d.locator('select[data-v=choose] option').count()
 add=d.locator('[data-a=add]'); add.click()
 expect(d.locator('select[data-v=choose] option')).to_have_count(previous+1)
 d.locator('select[data-v=choose]').focus()
 page.keyboard.press('Tab')
 assert d.evaluate("(d)=>d.contains(document.activeElement)"), 'focus escaped modal'
 add_id=d.locator('select[data-v=choose]').input_value()
 d.locator('[data-a=up]').click()
 assert d.locator('select[data-v=choose]').input_value()==add_id
 d.locator('[data-a=down]').click()
 assert d.locator('select[data-v=choose]').input_value()==add_id
 page.keyboard.press('Escape'); expect(d).not_to_be_visible(); expect(editor).to_be_focused()
 editor.click(); expect(d).to_be_visible()
 d.locator('[data-a=close]').click(); expect(d).not_to_be_visible(); expect(editor).to_be_focused()
 assert not mutations, mutations
 ctx.close()
 return {'viewport':[width,height],'small':sum(min(x['h'],x['w'])<44 for x in rows),'rows':rows,'actions':'save/add/up/down/Escape/close; focus restored','writes':len(mutations)}

def main():
 p=argparse.ArgumentParser();p.add_argument('--fixture',required=True);p.add_argument('--chromium');p.add_argument('--firefox');p.add_argument('--out');a=p.parse_args()
 servers={v:ThreadingHTTPServer(('127.0.0.1',0),partial(Quiet,directory=str(Path(a.fixture)/v/'web'))) for v in ('base','candidate')}
 for server in servers.values():threading.Thread(target=server.serve_forever,daemon=True).start()
 results={}
 try:
  with sync_playwright() as pw:
   for engine,binary in [('chromium',a.chromium),('firefox',a.firefox)]:
    if not binary: continue
    browser=getattr(pw,engine).launch(executable_path=binary,headless=True,args=['--no-sandbox'] if engine=='chromium' else [])
    view_results=defaultdict(dict)
    for variant in ['base','candidate']:
     for w,height in [(320,640),(390,844),(1440,900)]:
      port=servers[variant].server_port
      v=run(browser,f'http://127.0.0.1:{port}/meeting-agenda.html',w,height)
      view_results[w][variant]=v
      print(engine,variant,w,'targets',len(v['rows']),'small',v['small'],'hits',sum(x['hit'] for x in v['rows']),flush=True)
      assert len(v['rows'])>=18
      print('geom',[(r['id'],r['w'],r['h'],r['hit'],r['center'],r['within']) for r in v['rows']],flush=True)
      if variant=='candidate' and w!=1440:
       assert v['small']==0 and all(x['hit'] for x in v['rows']),v
      if variant=='base' and w!=1440: assert v['small']>0,v
    assert view_results[1440]['base']['rows']==view_results[1440]['candidate']['rows']
    results[engine]=view_results
    browser.close()
 finally:
  for server in servers.values():server.shutdown()
 if a.out:Path(a.out).write_text(json.dumps(results,ensure_ascii=False,indent=2)+'\n')

if __name__=='__main__':main()
