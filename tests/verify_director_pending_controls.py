"""#718: pending receipt text must not cover other director controls.

Run KUNYU_TEST_CHROMIUM=/path/to/chromium python tests/verify_director_pending_controls.py.
The two HTTP endpoints are mocked and no production connection is made.
"""
import json
import os
import time
import unittest
from copy import deepcopy
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(os.environ.get("KUNYU_TEST_WEB_ROOT", Path(__file__).resolve().parents[1] / "web"))
ORIGIN = "http://127.0.0.1:7180"
CONTROLS = """() => {
  const box = e => e.getBoundingClientRect();
  const keys = ['take','back','black','panic'];
  const points = [[.5,.5],[.1,.5],[.9,.5],[.5,.1],[.5,.9]];
  const overlap = (a,b) => Math.max(0,Math.min(a.right,b.right)-Math.max(a.left,b.left))
                          * Math.max(0,Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top));
  const rects = Object.fromEntries(keys.map(id=>[id,box(document.getElementById(id))]));
  const warning = box(document.getElementById('takeOutcome'));
  return {
    hits: Object.fromEntries(keys.map(id=>{
      const r=rects[id];
      return [id,points.map(([x,y])=>document.elementFromPoint(r.x+x*r.width,r.y+y*r.height)
                                           ?.closest('button')?.id??null)];
    })),
    sizes: keys.map(id=>[rects[id].width,rects[id].height]),
    warningHeight: warning.height,
    warningOverlap: keys.reduce((n,id)=>n+overlap(warning,rects[id]),0),
    actionOverlap: keys.reduce((n,id,i)=>n+keys.slice(i+1).reduce((m,j)=>m+overlap(rects[id],rects[j]),0),0),
    groupGap: rects.black.left-rects.take.right,
    overflow: document.documentElement.scrollWidth-innerWidth
  };
}"""


class PendingControls(unittest.TestCase):
    def test_actual_pending_confirmation_controls_never_overlap(self):
        executable = os.environ.get("KUNYU_TEST_CHROMIUM")
        with sync_playwright() as pw, pw.chromium.launch(**({"executable_path": executable} if executable else {})) as browser:
            for width, height in [(320,640), (390,844), (1440,900)]:
                with self.subTest(viewport=f"{width}x{height}"):
                    self.check_viewport(browser, width, height)

    def test_graphic_receipt_recovery_and_holding(self):
        executable = os.environ.get("KUNYU_TEST_CHROMIUM")
        with sync_playwright() as pw, pw.chromium.launch(**({"executable_path": executable} if executable else {})) as browser:
            for outcome in ("disconnected", "wrong-revision", "holding"):
                with self.subTest(outcome=outcome):
                    self.check_viewport(browser, 390, 844, outcome)

    def check_viewport(self, browser, width, height, outcome="confirmed"):
        p = browser.new_page(viewport={"width": width,"height": height}, has_touch=width<=600)
        actions, errors = [], []
        p.on("pageerror", lambda err: errors.append(str(err)))
        p.on("response",lambda r: errors.append(r.url) if r.status>=400 and r.request.resource_type=="script" else None)

        def now():
            return int(time.time()*1000)

        shot = {"scene":"lower_third","data":{"name":"嘉宾对谈","title":"","note":"kunyu:title-card"}}
        material = {"id":"a"*32,"kind":"material","text":"资料首屏","title":"资料首屏","layout":"full",
                    "page":1,"taken_at":None,"cue_id":None,"rundown_id":None}
        state = dict(revision=40,updated_at=now(),stage={"online":True,"stale":False,"page":"index","viewport":{"visible":True}},
                     program={**deepcopy(shot),"prev":[]},preview=deepcopy(shot),graphic={"preview":material},
                     audio={"muted":False},captions={"visible":True},meeting={"instance_id":"test-live"},
                     display={},avatar={"desired":"disconnected","conn":"idle"})

        if outcome == "holding":
            state["program"] = {"scene":"holding","data":{},"prev":[]}
            state["preview"] = {"scene":"holding","data":{}}

        def mock(route):
            req=route.request
            parts=urlsplit(req.url)
            if f"{parts.scheme}://{parts.netloc}"!=ORIGIN:
                return route.abort()
            path=parts.path
            if path=="/api/show/state":
                return route.fulfill(json={"code":0,"data":state})
            if path=="/api/show/command":
                cmd=req.post_data_json
                action=cmd["action"]
                actions.append(action)
                assert cmd["expected_revision"]==state["revision"]
                if action=="lease_acquire":
                    state["lease"]={"id":"fixture-lease","control_run":"fixture-run","actor":cmd["actor"],"expires_at":now()+120000}
                    return route.fulfill(json={"code":0,"data":{"lease_id":"fixture-lease","state":state}})
                if action=="graphic_take":
                    state["revision"]+=1
                    state["graphic"]["program"]={**material,"taken_at":now()}
                    return route.fulfill(json={"code":0,"data":{"state":state,"revision":state["revision"],
                                         "degraded":True,"ack":{"acked":False,"delivered":False}}})
                return route.fulfill(status=400,json={"code":"unexpected"})
            if path=="/api/show/verify-graphic-output":
                req_data=req.post_data_json
                assert req_data["revision"]==state["revision"] and req_data["graphic"]["id"]==material["id"]
                actions.append("verify")
                receipt = {"confirmed":True,"revision":state["revision"]}
                if outcome == "disconnected":
                    receipt.update(confirmed=False, reason="stage_disconnected")
                elif outcome == "wrong-revision":
                    receipt["revision"] -= 1
                return route.fulfill(json={"code":0,"data":receipt})
            if path.startswith("/api/"):
                return route.fulfill(json={"code":0,"data":{}})
            file=WEB/path.lstrip("/")
            if file.is_file():
                return route.fulfill(path=file,content_type=guess_type(file)[0] or "application/octet-stream")
            return route.fulfill(status=404)

        p.route("**/*",mock)
        p.goto(ORIGIN+"/console-next.html?rehearsal=1&token=fixture")
        p.wait_for_function("window.KunyuRehearsal?.status().connected")
        p.evaluate("KunyuRehearsal.stop()")
        # Lease setup is controlled; the two actual UI clicks below send the tested actions.
        p.evaluate("KunyuRehearsal.acquire()")
        take=p.locator("#take")
        if outcome == "holding":
            expect(take).to_be_disabled()
            expect(p.locator("#takeReason")).to_have_text("当前画面不支持资料上屏")
            expect(p.locator("#takeOutcome")).to_be_hidden()
            self.assertEqual(actions, ["lease_acquire"])
            self.assertEqual(errors, [])
            p.close()
            return
        expect(take).to_be_enabled()
        take.click()
        expect(take).to_have_text("核对状态")
        expect(p.locator("#takeOutcome")).to_contain_text("尚未确认上屏")
        pending=p.evaluate(CONTROLS)
        print(json.dumps({"width":width,"pending":pending},ensure_ascii=False),flush=True)
        self.assertGreater(pending["warningHeight"],0,pending)
        self.assertEqual(pending["actionOverlap"],0,pending)
        self.assertEqual(pending["warningOverlap"],0,pending)
        self.assertEqual(pending["overflow"],0,pending)
        for button,hits in pending["hits"].items():
            self.assertEqual(hits,[button]*5,pending)
        self.assertTrue(all(w>=44 and h>=44 for w,h in pending["sizes"]),pending)
        if width<=600:
            self.assertGreaterEqual(pending["groupGap"],16,pending)
        self.assertEqual(actions,["lease_acquire","graphic_take"])
        take.click()
        if outcome != "confirmed":
            hints = {
                "disconnected": "大屏未连接，资料尚未确认。",
                "wrong-revision": "大屏仍未确认显示，请核对现场画面。",
            }
            expect(p.locator("#takeOutcome")).to_contain_text(hints[outcome])
            expect(take).to_be_enabled()
            expect(take).to_have_text("核对状态")
            expect(p.locator("#takeReason")).to_be_hidden()
            self.assertNotEqual(p.locator("#message").text_content(), "资料已确认上屏")
        else:
            expect(p.locator("#message")).to_have_text("资料已确认上屏")
            expect(p.locator("#takeOutcome")).to_be_hidden()
            expect(take).to_be_disabled()
            expect(p.locator("#takeReason")).to_have_text("待播与播出一致，无需再上屏")
        self.assertEqual(actions,["lease_acquire","graphic_take","verify"])
        self.assertEqual(errors,[])
        p.close()


if __name__=="__main__":
    unittest.main()
