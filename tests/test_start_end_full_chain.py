"""C1：开始→观众→自动 live→结束→客户页 的单条页面链路证据。

隔离 aiohttp（静态 web + 可变 show state + prepare + 公开媒体）+ Playwright：
  host.html 设操作员名/5 分钟后开始 → 发 prepare（starts_at+host）
  index.html 显示标题/开始时间/倒计时/BGM → 切 live 撤层 → closed 结束卡
  after-meeting.html 打开结束卡链接 → 纪要 + 主持人 + PPT + 录屏（同源 token 路由）
不连 8010、不启停 host、不读写生产 meeting_host/ 或 data/record/。
"""
import io
import json
import os
import sys
import time
import unittest
import wave
from pathlib import Path

from aiohttp import web

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

WEB = REPO_ROOT / "web"
SHOTS = REPO_ROOT / "test-artifacts" / "product" / "shots"
TOKEN = "flow-token-20261211"
HOST_NAME = "李雷"
TITLE = "产品联调周会"

try:
    from playwright.async_api import async_playwright, expect
except Exception:  # pragma: no cover
    async_playwright = None
    expect = None

MINUTES_MD = """# 产品联调周会

## 会议摘要
- 后端接口完成度约 80%，剩余权限与审计。
- 确认由张伟跟进权限，周三完成验收。

## 待办事项
- 权限与审计接口｜负责人：张伟｜截止：周三
- 预算负责人确认｜负责人：待确认

## 对话记录
- 13:04:23 后端接口已经完成了百分之八十，剩下的是权限和审计。
- 13:06:31 我们确认由张伟跟进权限，周三完成验收。
"""

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000d49444154789c6360000000020001e221bc330000000049454e44"
    "ae426082"
)
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 32


def _state(_avatar=None, **meeting):
    base = {
        "running": False, "state": None, "phase": None,
        "item_title": None, "remaining_sec": None,
        "instance_id": None, "event_id": None, "program_session_id": None,
        "started_at": None, "starts_at": None, "ended_at": None,
        "title": None, "share_url": None,
    }
    base.update(meeting)
    return {
        "revision": 1, "mode": "live",
        "program": {"scene": "avatar_live", "data": {}, "since": 1, "prev": []},
        "meeting": base,
        "stage": {"online": True, "connected": True, "stale": False},
        "lease": None, "graphic": {"program": None}, "preview": {},
        "captions": {"visible": False, "mode": "all", "recent": []},
        "audio": {}, "avatar": _avatar or {}, "display": {},
    }


@unittest.skipIf(async_playwright is None, "Playwright is required for full-chain checks")
class StartEndFullChainTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        SHOTS.mkdir(parents=True, exist_ok=True)
        self.state = _state()
        self.prepare_bodies = []
        self.actor = HOST_NAME
        # A clean checkout has no deployment-only MP3. Serve decodable local PCM;
        # a media error is different from a browser autoplay permission prompt.
        audio = io.BytesIO()
        with wave.open(audio, "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x00\x00" * 8000)
        self.bgm_bytes = audio.getvalue()

        self.app = web.Application()
        self.app.router.add_get("/api/show/state", self._show_state)
        self.app.router.add_post("/api/meeting/prepare", self._prepare)
        self.app.router.add_get("/api/meeting/list", self._meeting_list)
        self.app.router.add_get("/api/host/status", self._host_status)
        self.app.router.add_get("/api/public/bgm", self._bgm)
        self.app.router.add_get("/api/public/minutes/{token}", self._public_minutes)
        self.app.router.add_get("/api/public/minutes/{token}/deck", self._public_deck)
        self.app.router.add_get(
            "/api/public/minutes/{token}/deck/{page}", self._public_deck_page)
        self.app.router.add_get(
            "/api/public/minutes/{token}/recording", self._public_recording)
        self.app.router.add_get("/{path:.*}", self._static)

        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"

        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(headless=True, **options)
        self.context = await self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.page = await self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))

    async def asyncTearDown(self):
        await self.context.close()
        await self.browser.close()
        await self.pw.stop()
        await self.runner.cleanup()

    # ── fixtures ─────────────────────────────────────────────────────
    async def _show_state(self, _request):
        return web.json_response({"code": 0, "data": self.state})

    async def _prepare(self, request):
        body = json.loads(await request.text() or "{}")
        self.prepare_bodies.append(body)
        starts_at = int(body.get("starts_at") or 0)
        self.state = _state(
            state="starting", phase="starting", title=TITLE,
            instance_id="meet-flow-0001", starts_at=starts_at,
        )
        return web.json_response({"ok": True, "code": 0, "data": {
            "instance_id": "meet-flow-0001", "phase": "starting",
            "starts_at": starts_at, "host": body.get("host"),
        }})

    async def _meeting_list(self, _request):
        return web.json_response({"code": 0, "data": {"meetings": [{
            "instance_id": "meet-flow-0001", "state": "starting",
            "starts_at": self.state["meeting"].get("starts_at"),
            "host": HOST_NAME,
        }], "count": 1}})

    async def _host_status(self, _request):
        return web.json_response({"code": 0, "data": {
            "running": False, "brain": None, "capture": "none",
            "sessionid": None, "last_minutes_path": None,
        }})

    async def _bgm(self, _request):
        return web.Response(body=self.bgm_bytes, content_type="audio/wav")

    async def _public_minutes(self, request):
        token = request.match_info["token"]
        if token != TOKEN:
            return web.json_response({"ok": False, "code": "invalid_token"}, status=404)
        return web.json_response({"ok": True, "code": 0, "data": {
            "meeting": {
                "id": "hidden-id", "title": TITLE, "status": "closed",
                "started_at": "2026-12-11T13:04:00+08:00",
                "ended_at": "2026-12-11T13:07:00+08:00",
                "host": HOST_NAME,
            },
            "markdown": MINUTES_MD,
            "closed_at": "2026-12-11T13:07:00+08:00",
            "generated_at": "2026-12-11T13:10:00+08:00",
        }})

    async def _public_deck(self, request):
        token = request.match_info["token"]
        if token != TOKEN:
            return web.json_response({"ok": False, "code": "invalid_token"}, status=404)
        prefix = f"/api/public/minutes/{token}/deck/"
        return web.json_response({"ok": True, "code": 0, "data": {
            "deck": {"title": "产品联调周会演示稿", "pages": 1},
            "pages": [prefix + "1.jpg"],
        }})

    async def _public_deck_page(self, request):
        if request.match_info["token"] != TOKEN:
            return web.Response(status=404)
        return web.Response(body=PNG_1PX, content_type="image/jpeg")

    async def _public_recording(self, request):
        if request.match_info["token"] != TOKEN:
            return web.Response(status=404)
        length = len(MP4_BYTES)
        headers = {
            "Content-Type": "video/mp4",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
            "Content-Disposition": 'inline; filename="recording.mp4"',
        }
        rng = request.headers.get("Range", "")
        if rng.startswith("bytes="):
            start = int(rng.split("=", 1)[1].split("-", 1)[0] or 0)
            end = min(start + 3, length - 1)
            return web.Response(
                body=MP4_BYTES[start:end + 1], status=206,
                headers={**headers, "Content-Range": f"bytes {start}-{end}/{length}"})
        if request.method == "HEAD":
            return web.Response(body=b"", headers=headers)
        return web.Response(body=MP4_BYTES, headers=headers)

    async def _static(self, request):
        rel = request.match_info["path"]
        target = (WEB / rel).resolve()
        if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
            return web.Response(status=404)
        return web.FileResponse(target)

    async def _prepare_from_host(self):
        await self.page.goto(self.base + "/host.html", wait_until="domcontentloaded")
        await self.page.wait_for_function("booted && !statusUnavailable")
        await self.page.locator("#hostStartOptions > summary").click()
        await expect(self.page.locator("#btnPrepareStart")).to_be_enabled()
        await expect(self.page.locator("#btnStart")).to_be_disabled()
        await self.page.evaluate(
            "name => sessionStorage.setItem('kunyu_show_actor_v1', name)", self.actor)
        await self.page.click("#startsIn5")
        await expect(self.page.locator("#prepareScheduleValue")).to_contain_text("将于")
        async with self.page.expect_response("**/api/meeting/prepare"):
            await self.page.click("#btnPrepareStart")
        self.assertEqual(len(self.prepare_bodies), 1)
        body = self.prepare_bodies[0]
        self.assertEqual(body.get("host"), HOST_NAME)
        self.assertIsInstance(body.get("starts_at"), int)
        self.assertGreater(body["starts_at"], int(time.time() * 1000))
        await expect(self.page.locator("#startHint")).to_contain_text("已准备 · 将于")
        return body

    async def test_full_chain_host_audience_client(self):
        body = await self._prepare_from_host()
        starts_at = body["starts_at"]

        # 观众屏：starting 层标题/开始时间/倒计时/BGM；流程条状态同步。
        await self.page.goto(self.base + "/index.html?show_control=0",
                             wait_until="domcontentloaded")
        await expect(self.page.locator("#meetingPhaseOverlay")).to_be_visible()
        await expect(self.page.locator("#meetingPhaseKicker")).to_have_text("会议即将开始")
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text(TITLE)
        await expect(self.page.locator("#meetingPhaseStarts")).to_contain_text("开始时间")
        await expect(self.page.locator("#meetingPhaseCount")).to_contain_text("距开始")
        await expect(self.page.locator(".bigscreen-live")).to_contain_text("连接中")
        await expect(self.page.locator("#meetingPhaseBgm")).to_be_visible()
        await expect(self.page.locator("#meetingPhaseBgmAudio")).to_have_attribute("src", "/api/public/bgm")
        await self.page.wait_for_function("document.getElementById('meetingPhaseBgmAudio').readyState >= 2")
        await self.page.screenshot(path=str(SHOTS / "C1-flow-starting.png"),
                                   full_page=True)

        # 自动 live（服务端 ticker 的页面效果）：撤开始层、BGM 停止、恢复大屏徽标。
        # 徽标四态按事实派生：running + 舞台在线 + 画面已 presented 才是「直播中」。
        self.state = _state(
            _avatar={"conn": "connected", "video": {"presented": True}},
            state="discussing", running=True, phase=None, title=TITLE,
            instance_id="meet-flow-0001", started_at=starts_at - 5 * 60 * 1000)
        await expect(self.page.locator("#meetingPhaseOverlay")).to_be_hidden()
        await expect(self.page.locator(".bigscreen-live")).to_contain_text("直播中")
        await expect(self.page.locator("#meetingPhaseBgm")).to_be_hidden()
        self.assertTrue(await self.page.locator("#meetingPhaseBgmAudio").evaluate("el => el.paused"))
        await self.page.screenshot(path=str(SHOTS / "C1-flow-live.png"), full_page=True)

        # 结束：结束卡标题 + 客户页链接（无二维码依赖）。
        share = self.base + "/after-meeting.html?t=" + TOKEN
        self.state = _state(
            state="closed", phase=None, title=TITLE, instance_id="meet-flow-0001",
            started_at=starts_at - 5 * 60 * 1000,
            ended_at=starts_at + 3 * 60 * 1000, share_url=share)
        await expect(self.page.locator("#meetingPhaseOverlay")).to_be_visible()
        await expect(self.page.locator("#meetingPhaseKicker")).to_have_text("会议已结束")
        await expect(self.page.locator("#meetingPhaseLink")).to_have_attribute("href", share)
        await self.page.screenshot(path=str(SHOTS / "C1-flow-closed.png"), full_page=True)

        # 客户页：纪要 + 主持人 + PPT 页图 + 录屏（同一 token 作用域）。
        async with self.context.expect_page() as opened:
            await self.page.locator("#meetingPhaseLink").click()
        self.page = await opened.value
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        await expect(self.page).to_have_url(share)
        await expect(self.page.locator("#amTitle")).to_have_text(TITLE)
        await expect(self.page.locator("#amHost")).to_have_text("主持人 · " + HOST_NAME)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amViewSummary")).to_contain_text("权限与审计接口")
        await expect(self.page.locator("#amDeckSection")).to_be_visible()
        await expect(self.page.locator("#amDeckGrid img")).to_have_count(1)
        await expect(self.page.locator("#amRecSection")).to_be_visible()
        await expect(self.page.locator("#amRecDownload")).to_have_attribute(
            "href", "/api/public/minutes/" + TOKEN + "/recording")
        await self.page.screenshot(path=str(SHOTS / "C1-flow-client.png"), full_page=True)

        self.assertEqual(self.errors, [])
        # 隐私：客户页不得出现内部 meeting id。
        self.assertNotIn("hidden-id", await self.page.content())


if __name__ == "__main__":
    unittest.main()
