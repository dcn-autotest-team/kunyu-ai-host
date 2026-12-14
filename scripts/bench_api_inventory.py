"""Static inventory of explicitly registered product APIs (not implicit HEAD/CORS or static files).
No imports of app.py, sockets, service credentials or mutation. Optional integrations may not be mounted.
Run at a pinned full repo root. Escalates unknown registrations to errors instead of silently omitting.
"""
import argparse, ast, collections, hashlib, json, pathlib
MODULES=["app.py","event_host/qa_routes.py","event_host/recap_routes.py","event_host/routes.py","server/avatar_routes.py","server/control_routes.py","server/copy_assist.py","server/deck_routes.py","server/director_resume_routes.py","server/history_routes.py","server/host_routes.py","server/kb_routes.py","server/meeting_routes.py","server/meeting_session.py","server/monitor_routes.py","server/profile_routes.py","server/programme_routes.py","server/rehearsal_plan.py","server/routes.py","server/sensetime_routes.py","server/show_routes.py","server/stage_audio.py","server/stage_cover_routes.py","server/voiceprint_routes.py"]
def val(n):
    return n.value if isinstance(n,ast.Constant) and isinstance(n.value,str) else None
def emit(src,lin,m,path,handler):
    route=(m,path)
    layer={"GET": "http"}.get(m,"http")
    if path in {"/api/show/ws","/api/control/ws"}:layer="ws_control"
    elif path in {"/api/host/audio","/api/asr","/api/show/monitor","/api/show/media"}:layer="ws_media"
    elif path=="/sse":layer="sse"
    elif path in {"/offer","/whep","/api/rtc/stage-resume","/api/rtc/viewer-leave"}:layer="rtc_signaling"
    elif path.startswith(("/record/","/api/tts/ab/{","/api/show/stage-audio/{")) or "file/{" in path or "}.jpg" in path or path.endswith("/recording"):layer="binary_http"
    if handler in {"method_not_allowed","_method_not_allowed","_history_not_found","unsupported_voice"} or m=="OPTIONS" or path=="/":
        status="not_business_operation"
    elif layer in {"ws_media","ws_control","sse","rtc_signaling"}:status="protocol_fixture_required"
    elif any(x in path for x in ["/tts/","/asr","/v1/audio/","/avatar","/ask","/kb/","/agenda/video","/copy-assist","/home-chat/turn","/rundown-draft","/speech","/transcribe","/cache-coverage","/profiles","/health/ready"]):status="specialized_dependency_or_fixture_needed"
    elif m not in {"GET","HEAD"}:status="stateful_do_not_replay_without_isolated_fixture"
    else:status="not_measured"
    return dict(method=m,path=path,family="/".join(path.split("/")[:3]) if path.startswith("/api/") else path.split("/{")[0],handler=handler,file=src,line=lin,layer=layer,status=status)
def extra_registrars(root):
    """Keep the historic list reproducible; discover newer nested registrars too."""
    extra = []
    for folder in ("server", "event_host"):
        for source in sorted((root / folder).rglob("*.py")):
            name = source.relative_to(root).as_posix()
            if name in MODULES:
                continue
            tree = ast.parse(source.read_bytes(), filename=name)
            for call in ast.walk(tree):
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                        and call.func.attr.startswith("add_")
                        and isinstance(call.func.value, ast.Attribute)
                        and call.func.value.attr == "router"):
                    extra.append(name)
                    break
    return extra


def inventory(root,pilot=None,ref_label=None):
    result=[];mounted_static=[]; seen=set()
    modules = MODULES + extra_registrars(root)
    for f in modules:
      tree=ast.parse((root/f).read_bytes(),filename=f)
      resources={}
      for n in ast.walk(tree):
        if isinstance(n,ast.Assign) and isinstance(n.value,ast.Call) and isinstance(n.value.func,ast.Attribute) and n.value.func.attr=="add_resource":
          resources[ast.unparse(n.targets[0])]=val(n.value.args[0])
      for n in ast.walk(tree):
        if not isinstance(n,ast.Call) or not isinstance(n.func,ast.Attribute): continue
        name=n.func.attr
        if not name.startswith("add_"):continue
        receiver=ast.unparse(n.func.value)
        if not receiver.endswith(".router") and receiver not in resources: continue
        if name=="add_resource":continue
        if name=="add_static":
            mounted_static.append({"path":val(n.args[0]),"file":f,"line":n.lineno});continue
        if name=="add_route":
            m=val(n.args[0]);path=resources[receiver] if receiver in resources else val(n.args[1]); handler=ast.unparse(n.args[1] if receiver in resources else n.args[2])
        elif name in {"add_get","add_post","add_put","add_delete","add_patch","add_options","add_head"}:
            m=name[4:].upper();path=val(n.args[0]);handler=ast.unparse(n.args[1])
        else: raise ValueError((f,n.lineno,name))
        if not path or (m,path) in seen:raise ValueError((f,n.lineno,m,path))
        seen.add((m,path));result.append(emit(f,n.lineno,m,path,handler))
    if pilot:
        # Only count validated observations, not an arbitrary status label.
        if __package__:
            from .perf_result_store import parse_api
        else:
            from perf_result_store import parse_api
        parse_api(pilot)
        indexed={(x["method"],x["path"]):x for x in result}
        for obs in pilot["routes"]:
            key=obs["method"],obs["path"]; r=indexed[key]
            if r["status"]=="not_business_operation":raise ValueError(("not a business route", key))
            r["status"]=obs["status"];r["benchmark"]=obs
    result.sort(key=lambda r:(r["path"],r["method"]))
    signatures={f:hashlib.sha1(b"blob "+str(len(data)).encode()+bytes([0])+data).hexdigest() for f in modules for data in [(root/f).read_bytes()]}
    known={"app.py":"c8c4159e70b06cd8740334480f8ad0ad0c5c1b2c","event_host/qa_routes.py":"337225ec7307f216f5e14c720fbf89a13eaea1c9","event_host/recap_routes.py":"4d9f291ea86c0a33f0106da3d54516c0320f5cfd","event_host/routes.py":"5d8c7337dc4d68034dbc804ef6f00167164fdfef","server/avatar_routes.py":"73ec9bc759e864df39409d10ca40a2c753f18dbf","server/control_routes.py":"60ba98e6e5e258a7bd8921639359c30c58c85007","server/copy_assist.py":"7ef017bfeedac975eb3451f07850d46173288e98","server/deck_routes.py":"9589ed60b81e934db40cf54e208deaf2ef5435f2","server/director_resume_routes.py":"10c1bae91ee0c50adc58e797f34a1390c9ee4483","server/history_routes.py":"f5dd773a3e43d016667f7a2d4d4898f4f1db006c","server/host_routes.py":"2e2149d9e942242b90a5f26315f36f50ab3db3b8","server/kb_routes.py":"1427b04d3478b4391ed5f18d2a08764d112ccf13","server/meeting_routes.py":"2f461ff6509942c9c3c3532815e3b4c4899d0d77","server/meeting_session.py":"4cb619d1a11164a633629e4f5b0bcac930c5d7e0","server/monitor_routes.py":"38b8640401c6f6a65e8e8a82ae9cd3ed6e3cee04","server/profile_routes.py":"b22b0107ceac5771b3a3943a18cb96d581959108","server/programme_routes.py":"d8b552fdbb00d260551e348508c1adc89865f192","server/rehearsal_plan.py":"48824cef0321985f62700ffcba67a18c0b46f9c0","server/routes.py":"a202ab4a8b4ee2910998772acf2ef8435eeceb47","server/sensetime_routes.py":"903f993087fcff6605052fbf4c452bff93a0ee9f","server/show_routes.py":"2a098c54c6e6699ceb22c0e0a120ce4f4ea34c3d","server/stage_audio.py":"856e3a3c415a41274a5942000b140b881669268a","server/stage_cover_routes.py":"55fd9b1b5a54e33bf8754b418b1f3d614f8ad0bf","server/voiceprint_routes.py":"abaf37659e3af1a3dd7390111424a90c58698ebf"}
    return {"registration_sources_match_reference":signatures==known,"reported_ref_label":ref_label,"reference_commit":"73943212d0300f5ac0fc5c61396a768196c92da0","registration_blobs":signatures,"scope":f"static aiohttp app.py + server/event_host registrations ({len(modules)} modules); actual mounting may vary, implicit HEAD/CORS not counted","static_mounts":mounted_static,"registered_method_path_count":len(result),"explicit_business_operations":sum(r["status"]!="not_business_operation" for r in result),"status_counts":dict(collections.Counter(r["status"] for r in result)),"routes":result}
def main():
    p=argparse.ArgumentParser();p.add_argument("--root",type=pathlib.Path,default=pathlib.Path(__file__).resolve().parents[1]);p.add_argument("--pilot",type=pathlib.Path);p.add_argument("--ref-label",help="Optional caller-provided label; not proof of commit");
    p.add_argument("--require-complete", action="store_true",
                   help="Exit 2 unless every business operation has a successful local benchmark. Not an SLA.")
    a = p.parse_args()
    result = inventory(a.root, json.loads(a.pilot.read_text()) if a.pilot else None, a.ref_label)
    measured = result["status_counts"].get("benchmarked_local", 0)
    result["unmeasured_business_operations"] = result["explicit_business_operations"] - measured
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if a.require_complete and (not measured or result["unmeasured_business_operations"]):
        raise SystemExit(2)
if __name__=="__main__":main()
