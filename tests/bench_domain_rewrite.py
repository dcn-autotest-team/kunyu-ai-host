"""Local domain-relay A/B. No outgoing requests; exact public web assets, isolated fixture, no user-specific content."""
import argparse, base64, csv, gzip, hashlib, http.client, itertools, json, math, random, runpy, statistics, tempfile, threading, time
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

def q(v): return [round(statistics.median(v),3),round(sorted(v)[math.ceil(.95*len(v))-1],3)]
@contextmanager
def serve(cls):
 with ThreadingHTTPServer(("127.0.0.1",0),cls) as s:
  t=threading.Thread(target=s.serve_forever,daemon=True);t.start()
  try:yield s.server_port
  finally:s.shutdown();t.join()
def main():
 p=argparse.ArgumentParser();p.add_argument('before',type=Path);p.add_argument('after',type=Path);p.add_argument('web',type=Path);p.add_argument('--samples',type=int,default=30);p.add_argument('--result',type=Path);args=p.parse_args()
 before,after=[runpy.run_path(str(path)) for path in [args.before,args.after]]
 # Exact byte comparison; no HTML/JS execution.
 files=sorted(f for f in args.web.rglob('*') if f.suffix.lower() in ('.css','.js','.html'))
 for f in files:
  ct={'.html':'text/html','.css':'text/css','.js':'application/javascript'}[f.suffix.lower()]
  data=f.read_bytes()
  for extra in (b'',b'<script>window.KUNYU_ICE_SERVERS=[];</script>') if ct=='text/html' else (b'',):
   assert before['rewrite_text'](data,'/kunyu',ct,'https://fixture.invalid/kunyu',extra)==after['rewrite_text'](data,'/kunyu',ct,'https://fixture.invalid/kunyu',extra),f
 # Compare representative paths, punctuation, word boundaries, URL suffixes and ordinary text.
 tokens=list(before['_PATH_TOKENS'])+[b'/consoleXhtml',b'/console.html',b'/event/',b'/tts/',b'/kickoff.html',b'/console-next.html',b'/history.html',b'/meeting-agenda.html',b'/console-legacy.html',b'/',b'/./',b'//',b'/x']
 left=[b'',b'.',b'./',b'../',b'kunyu',b'api',b'event',b'href="',b'src="',b'action="',b'"',b"'",b'\x60',b'<!--',b'//example.invalid',b'/kunyu',b'=',b'(',b'. ',b'prefixhref="',b'false/']
 right=[b'',b'"',b"'",b'\x60',b'.',b'.bak',b'?p=1#x',b'#section',b'/',b'>',b'x',b'-->']
 ncase=len(tokens)*len(left)*len(right)
 form=b'|'.join(l+t+r for l,t,r in itertools.product(left,tokens,right))
 rng=random.Random(624); fragments=tokens+left+right; joined=b''.join(rng.choice(fragments) for i in range(25000))
 for prefix in ('/kunyu','/different','/nested/kunyu','/'):
  for raw in [form,joined]:
   x=before['rewrite_text'](raw,prefix,'text/plain','https://fixture.invalid'+prefix)
   y=after['rewrite_text'](raw,prefix,'text/plain','https://fixture.invalid'+prefix)
   assert x==y,(prefix,len(raw))
 pages={('/'+n):(args.web/n).read_bytes() for n in ('index.html','console-next.html','host.html','meeting-agenda.html')}
 pages['/api/probe']=b'{"fixture":"ok"}'
 class Origin(BaseHTTPRequestHandler):
  protocol_version="HTTP/1.1";disable_nagle_algorithm=True
  def log_message(self,*args):pass
  def do_GET(self):
   d=pages.get(self.path);self.send_response(200 if d is not None else 404);d=d or b'missing'
   self.send_header('Content-Type','application/json' if self.path.startswith('/api') else 'text/html');self.send_header('Content-Length',str(len(d)));self.end_headers();self.wfile.write(d)
 headers={'Authorization':'Basic '+base64.b64encode(b'fixture:local').decode(),'Accept-Encoding':'gzip','Host':'fixture.invalid'}
 times=defaultdict(lambda:defaultdict(list)); sizes={}; checks=0; debug={}
 with ExitStack() as st:
  op=st.enter_context(serve(Origin));ports={'direct':op}; gs={'old':before,'new':after}
  for tag,g in gs.items():
   class Relay(g['Handler']):
    config=g['ProxyConfig']('/kunyu',('127.0.0.1',op),('127.0.0.1',1),'fixture','local','http')
    def log_message(self,*args):pass
   ports[tag]=st.enter_context(serve(Relay))
  clients={k:http.client.HTTPConnection('127.0.0.1',port,timeout=7) for k,port in ports.items()}
  for c in clients.values():st.callback(c.close)
  def req(tag,path,reqhdr=None):
   c=clients[tag];t=time.perf_counter_ns();c.request('GET',('' if tag=='direct' else '/kunyu')+path,headers=headers if reqhdr is None else reqhdr)
   r=c.getresponse();h=time.perf_counter_ns();d=r.read();end=time.perf_counter_ns()
   return r.status, dict(r.getheaders()),d,[(h-t)/1e6,(end-t)/1e6]
  def reset(g):
   gl=g['_cache_put'].__globals__
   with gl['_TEXT_CACHE_LOCK']:gl['_TEXT_CACHE'].clear();gl['_TEXT_CACHE_BYTES']=0
  for tag in gs:
   s,h,_,_=req(tag,'/index.html',{});assert s==401 and 'WWW-Authenticate' in h
   s,h,raw,_=req(tag,'/api/probe');assert s==200 and raw==pages['/api/probe'] and 'no-store' in h['Cache-Control']
   s,h,raw,_=req(tag,'/index.html');assert s==200 and 'no-cache' in h['Cache-Control']
   s,h,raw,_=req(tag,'/index.html',{**headers,'If-None-Match':h['ETag']});assert s==304 and not raw
   checks+=4
  for path in [key for key in pages if key.endswith('.html')]:
   expect={};et={}
   for tag in gs:
    _,h,d,_=req(tag,path);expect[tag]=gzip.decompress(d);et[tag]=h['ETag'];sizes[path]=len(d)
   assert expect['old']==expect['new'] and et['old']==et['new'];checks+=1
   for i in range(args.samples):
    order=['old','new'] if i%2==0 else ['new','old']
    for mode in ('cold','warm','revalidate'):
     for tag in order:
      if mode=='cold':reset(gs[tag])
      hdr=headers if mode!='revalidate' else {**headers,'If-None-Match':et[tag]}
      s,h,d,ts=req(tag,path,hdr);assert s==(304 if mode=='revalidate' else 200)
      key=f'{path} {mode} {tag}';times[key]['ttfb_ms'].append(ts[0]);times[key]['complete_ms'].append(ts[1])
    s,h,d,ts=req('direct',path);assert s==200 and d==pages[path];key=f'{path} direct';times[key]['ttfb_ms'].append(ts[0]);times[key]['complete_ms'].append(ts[1])
 o={'files_checked':len(files),'edge_cases':ncase,'random_fragments':25000,'behavior_checks':checks,'samples_per_cell':args.samples,'measurements':{k:{j:q(v) for j,v in row.items()} for k,row in times.items()},'gz_body_bytes':sizes}
 print(json.dumps(o,sort_keys=True)); 
 if args.result:args.result.write_text(json.dumps(o,sort_keys=True,indent=2)+'\n')
if __name__=="__main__":main()

