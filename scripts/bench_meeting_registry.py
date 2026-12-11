"""Local-only (Linux RSS) regression benchmark; no URL/credentials accepted.
Run from checkout: python scripts/bench_meeting_registry.py --mode tick
Repeat against base/head in fresh processes, same files, same interpreter.
No external service/model, GPU, browser or public meeting is used.
"""
import argparse, asyncio, contextlib, gc, hashlib, json, math, os, resource, statistics, sys, tempfile, time, warnings
from pathlib import Path
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from server.meeting_registry import MeetingRegistry
from server import meeting_routes as routes

def current_rss():
    if sys.platform != "linux": raise RuntimeError("RSS units require Linux")
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"): return int(line.split()[1]) * 1024
    raise RuntimeError("No VmRSS")
def q(vals,p): return round(sorted(vals)[max(0, math.ceil(len(vals)*p)-1)],3)
def summary(vals): return {k:q(vals,p) for k,p in [("p50",.5),("p95",.95),("p99",.99),("max",1)]}
def generate(root,n,lines):
    for i in range(n):
        key="record-%08d"%i
        rec={"instance_id":key, "state":"closed" if i < n-1 else "live","started_at":i+1,
             "agenda":[{"title":f"环节{j}","duration_min":5,"script":("今天将报告会议进度。" * 24)} for j in range(lines)]}
        (root/(key+".json")).write_text(json.dumps(rec,ensure_ascii=False),encoding="utf-8")

async def run(a,root):
    generate(root,a.meetings,a.cues)
    reg=MeetingRegistry(root); app=web.Application(); starter=routes.MeetingAutoStarter(app,reg)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore");routes.setup_meeting_routes(app,reg,auto_live=False)
    # Auth is a synthetic fixture checking a local constant; not a benchmark of real auth middleware.
    fixture_auth=lambda req: req.headers.get("X-Bench-Key")=="fixture"
    async with TestClient(TestServer(app,host="127.0.0.1")) as client:
      with patch.object(routes,"_authorized",fixture_auth):
        digest=None; wire=[]
        async def op():
            nonlocal digest
            if a.mode=="tick":
                out=await starter.tick(); assert out=={"action":"idle"},out
            else:
                sent=time.perf_counter()
                async with client.get("/api/meeting/list",headers={"X-Bench-Key":"fixture"}) as response:
                    assert response.status==200,response.status
                    body=await response.read(); wire.append((time.perf_counter()-sent)*1000); out=json.loads(body)
                    data=out["data"]; rows=data["meetings"]
                    assert data["count"]==min(50,a.meetings) and rows[0]["instance_id"]=="record-%08d"%(a.meetings-1)
            d=hashlib.sha256(json.dumps(out,sort_keys=True).encode()).hexdigest();assert digest is None or digest==d;digest=d
        gc.collect(); rss_idle=current_rss()
        # Warm caches before collecting latency. VmHWM covers fixture setup through steady state.
        await op()
        lat=[];gaps=[];times=[]; peak_gaps=[]
        for _ in range(a.runs):
            started=asyncio.Event();done=False; run_gaps=[]
            async def heartbeat():
                last=time.perf_counter(); started.set()
                while not done:
                    await asyncio.sleep(.001)
                    now=time.perf_counter(); run_gaps.append((now-last)*1000); last=now
            beat=asyncio.create_task(heartbeat());await started.wait()
            t=time.perf_counter()
            await op()
            lat.append((time.perf_counter()-t)*1000)
            done=True; await beat
            peak_gaps.append(max(run_gaps));gaps.extend(run_gaps)
        return {"fixture":"synthetic registry JSON; loopback TestServer; generated once", "mode":a.mode,"meetings":a.meetings,"cues_per_meeting":a.cues,
                "samples":a.runs,"warmups":1,"auth":"explicit fixture" if a.mode=="list" else "internal scheduler",
                "wall_ms_including_response_decode_and_hash":summary(lat),"max_1ms_heartbeat_gap_per_operation_ms":summary(peak_gaps),
                "rss_before_warmup_bytes":rss_idle,"process_peak_rss_bytes":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024,
                "loopback_http_body_complete_ms":summary(wire[1:]) if wire else None,"response_sha256":digest,"python":sys.version.split()[0],"method_path": "GET /api/meeting/list" if a.mode=="list" else None,
                "latency_samples_ms":lat,"operation_worst_gaps_ms":peak_gaps}
def main():
    p=argparse.ArgumentParser();p.add_argument("--mode",choices=["list","tick"],required=True)
    p.add_argument("--meetings",type=int,default=600);p.add_argument("--cues",type=int,default=12);p.add_argument("--runs",type=int,default=25)
    a=p.parse_args()
    if not(1<=a.meetings<=3000 and 0<=a.cues<=40 and 2<=a.runs<=200):p.error("fixture too large")
    with tempfile.TemporaryDirectory(prefix="kunyu-reg-bench-") as d:print(json.dumps(asyncio.run(run(a,Path(d)))))
if __name__=="__main__":main()
