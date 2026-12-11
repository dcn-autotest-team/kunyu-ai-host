"""Isolated aiohttp handler pilot. No arbitrary URL; loopback peer restricted to own ephemeral TestServer.
No outside host, no model, no production runner, no external auth proxy; writes only to generated temp data.
"""
import argparse, asyncio, base64, io, json, math, os, resource, secrets, socket, statistics, sys, tempfile, time, warnings
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from aiohttp import web
from aiohttp.test_utils import TestServer,TestClient
from PIL import Image
def quant(v,p):return round(sorted(v)[max(0,math.ceil(len(v)*p)-1)],3)
async def wait_monitor(bridge):
    while not bridge.monitors: await asyncio.sleep(0)
async def go(tmp,n):
    root=Path(tmp); token=secrets.token_hex(12); os.chdir(root)
    os.environ.update(KUNYU_LOG_DIR=str(root/"logs"), EVENT_PACK_DIR=str(root/"packs"), EVENT_QA_DIR=str(root/"questions"), KUNYU_PROGRAMME_PATH=str(root/"programme.json"), KUNYU_STAGE_COVERS_DIR=str(root/"covers"), MEETING_DB=str(root/"meet.db"), KUNYU_CONTROL_TOKEN=token, EVENT_CONTROL_TOKEN=token, TTS_SERVER="")
    permitted=[None]
    def audit(name,args):
        if name in {"socket.connect","socket.bind"}:
            addr=args[1]
            ok=isinstance(addr,tuple) and addr[0]=="127.0.0.1" and (addr[1]==0 if name=="socket.bind" else addr[1]==permitted[0])
            if not ok:raise RuntimeError("benchmark forbids other network endpoints")
        if name in {"socket.getaddrinfo","socket.gethostbyname","socket.sendto","subprocess.Popen","os.system"}:raise RuntimeError("benchmark forbids external services and processes")
    sys.addaudithook(audit)
    from event_host import routes as ev,store as packs
    from host.minutes import store as db
    from server import show_routes as show,control_routes as ctrl,stage_cover_routes as covers,programme_routes as prog,deck_routes as decks,history_routes as history,voiceprint_routes as vp
    from server.meeting_registry import MeetingRegistry
    from server import meeting_routes as meet
    registry=MeetingRegistry(root/"registry")
    for i in range(12): registry.create(instance_id="fixture-%04d"%i,state="closed",host="测试主持")
    pp=packs.default_pack(); pp["id"]="bench-pack";packs.save_pack(pp)
    app=web.Application();ev.setup_event_routes(app);covers.setup_stage_cover_routes(app);prog.setup_programme_routes(app)
    meet.setup_meeting_routes(app,registry,auto_live=False)
    history.setup_history_routes(app,db_path=str(root/"meet.db"));vp.setup_voiceprint_routes(app)
    conn=db.connect(root/"meet.db"); conn.execute("INSERT INTO meetings(meeting_key,meeting_id,title,status) VALUES(?,?,?,?)",("fixture-0000","fixture-0000","基准会议","closed"))
    conn.execute("INSERT INTO minutes_docs(meeting_key,markdown) VALUES(?,?)",("fixture-0000","合成会议纪要"));conn.close()
    ctrl.setup_control_routes(app)
    decks.ROOT=root/"decks"; deck="1"*32; folder=decks.ROOT/deck; folder.mkdir(parents=True)
    (folder/"meta.json").write_text(json.dumps({"title":"合成 PPT","pages":1,"created_at":"2026-12-01"}))
    out=io.BytesIO();Image.new("RGB",(640,360),(145,28,30)).save(out,format="JPEG");jpg=out.getvalue();(folder/"1.jpg").write_bytes(jpg)
    cover="2"*32+".webp";(root/"covers").mkdir();Image.new("RGB",(640,360),(145,28,30)).save(root/"covers"/cover,format="WEBP")
    (root/"covers"/"manifest.json").write_text(json.dumps({"version":1,"slides":[cover]}))
    st=show.setup_show_routes(app,state_path=str(root/"state.json"),audit_path=str(root/"audit.jsonl"))
    frame={"jpeg":base64.b64encode(jpg).decode(),"w":640,"h":360};assert st.set_frame(frame)
    await app[ctrl.CONTROL_HUB].set_frame(frame)
    # No host/renderer/AI middleware started. Actual route handlers share local filesystem/db.
    A="http_handler";W="ws_initial_message"; H={"X-Control-Token":token,"X-Event-Token":token}
    cases=[
      ("GET","/api/stage/covers","/api/stage/covers",None,"data",A),
      ("GET","/api/stage/covers/file/{name}","/api/stage/covers/file/"+cover,None,b"RIFF",A),
      ("POST","/api/stage/covers","/api/stage/covers",{"slides":[cover]},"data",A),
      ("GET","/api/programme","/api/programme",None,"data",A),
      ("POST","/api/programme","/api/programme",{"voice":"","actor":"fixture"},"data",A),
      ("GET","/api/event/packs","/api/event/packs",None,"data",A),
      ("GET","/api/event/pack","/api/event/pack?name=bench-pack",None,"data",A),
      ("POST","/api/event/pack","/api/event/pack",{"pack":pp},"data",A),
      ("GET","/api/meeting/list","/api/meeting/list",None,"data",A),
      ("GET","/api/history/meetings","/api/history/meetings",None,"meetings",A),
      ("GET","/api/history/meetings/{instance_id}","/api/history/meetings/fixture-0000",None,"minutes",A),
      ("GET","/api/host/voiceprints","/api/host/voiceprints",None,"data",A),
      ("GET","/api/host/speaker-labels","/api/host/speaker-labels?meeting_key=fixture-0000",None,"data",A),
      ("GET","/api/show/decks","/api/show/decks",None,"decks",A),
      ("GET","/api/show/decks/{deck}/{page}.jpg","/api/show/decks/"+deck+"/1.jpg",None,b"\xff\xd8",A),
      ("GET","/api/show/state","/api/show/state",None,"data",A),
      ("GET","/api/show/preflight","/api/show/preflight",None,"data",A),
      ("GET","/api/show/audit","/api/show/audit?limit=3",None,"data",A),
      ("GET","/api/show/frame","/api/show/frame",None,b"\xff\xd8",A),
      ("GET","/api/control/frame","/api/control/frame",None,b"\xff\xd8",A),
      ("GET","/api/show/monitor","/api/show/monitor",None,None,W),
      ("GET","/api/show/ws","/api/show/ws?role=viewer",None,None,W)]
    obs=[]
    async with TestClient(TestServer(app,host="127.0.0.1")) as cli:
      permitted[0]=cli.server.port
      for method,template,path,payload,expect,kind in cases:
        row=dict(method=method,path=template,metric=kind);samples=[];err=None; bytes_n=None
        for i in range(n+2):
          t=time.perf_counter()
          try:
            if kind==W:
              async with cli.ws_connect(path,headers=H) as ws:
                if template=="/api/show/monitor":
                  bridge=app[show.SHOW_STAGE]
                  await asyncio.wait_for(wait_monitor(bridge),1)
                  await bridge.broadcast_audio({"pcm":base64.b64encode(bytes(640)).decode(),"sample_rate":16000})
                  row["metric"]="ws_handshake_and_injected_first_pcm_message"
                msg=await ws.receive_json(timeout=2);duration=(time.perf_counter()-t)*1000
                assert isinstance(msg,dict) and msg.get("type") and msg["type"]!="error",msg
                row["first_event"]=msg["type"]
            else:
              async with cli.request(method,path,json=payload,headers=H) as resp:
                body=await resp.read(); duration=(time.perf_counter()-t)*1000;bytes_n=len(body)
                assert resp.status==200,resp.status
                if isinstance(expect,bytes): assert body.startswith(expect)
                else:
                  decoded=json.loads(body);assert expect in decoded and decoded.get("code",0)==0
            if i>=2:samples.append(duration)
          except Exception as exc:
            err=f"{type(exc).__name__}: {str(exc)[:100]}";break
        row.update(samples=len(samples),warmups=2,response_bytes=bytes_n)
        if err: row.update(status="fixture_failed",reason=err)
        else:row.update(status="benchmarked_local",ms={k:quant(samples,p) for k,p in [("p50",.50),("p95",.95),("p99",.99),("max",1.)]})
        obs.append(row)
    return dict(samples=n,fixture="single process, generated files and SQLite, explicit local token; HTTP to own socket; no public host/runner/render/auth proxy",routes=obs,peak_process_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024)
def main():
    p=argparse.ArgumentParser();p.add_argument("--samples",type=int,default=30);a=p.parse_args()
    if not 5<=a.samples<=200:p.error("samples must be 5..200")
    with tempfile.TemporaryDirectory(prefix="kunyu-api-fixture-") as t:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore");result=asyncio.run(go(t,a.samples))
        print(json.dumps(result,ensure_ascii=False))
if __name__=="__main__":main()
