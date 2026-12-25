"""舞台位看护（StageBridge watchdog）回归：不可呈现的现役页主动让位。

生产现象（2026-12-10，150）：``/api/show/state`` 里
``stage.online=true, page=index.html, viewport={width:0,height:0,visible:true}``，
真正投屏的页面（192.168.101.130，owner=pg-b8818fd0）只能反复 4008 待命
（app.log 里 ``stage rejected`` 累计 12 万行）。原因是两条规则都不覆盖这个
组合：

- ``StageBridge.attach`` 只在**新页 attach 那一刻**判断现役页 stale/零尺寸/
  后台；现役页 WS 只要还活着就永久占住唯一舞台位；
- ``_promote_viewers`` 只在 ``stage_ws`` 为 None/closed 之后才发 promote。

所以“零尺寸页占位 + 可见页是 viewer”永远解不开，编导台也就没有可呈现的
舞台（连上数字人却看不到画面）。这里覆盖新增的看护器：宽限期内抖动不踢人、
超过宽限期且有人接班才 4009 收回舞台位、并复用 ``_schedule_promote``。

不连 8010/8001/8002/18830/18010，也不起真实模型；只用 aiohttp TestServer。
"""
import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.show_routes import (
    SHOW_STAGE,
    STAGE_UNPRESENTABLE_GRACE_SEC,
    StageBridge,
    setup_show_routes,
)

ZERO = {"width": 0, "height": 0, "dpr": 1, "visible": True}
HIDDEN = {"width": 1595, "height": 736, "dpr": 1, "visible": False}
HEALTHY = {"width": 1920, "height": 1080, "dpr": 1, "visible": True}
# 测试用宽限期：比 5s 巡检间隔短很多，避免慢测；生产常量见模块注释。
FAST_GRACE = 0.05


class StagePresenceWatchdogTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmp.name)
        self.app = web.Application()
        self.state = setup_show_routes(
            self.app,
            state_path=str(self.tmpdir / "state.json"),
            audit_path=str(self.tmpdir / "audit.jsonl"),
        )
        self.bridge: StageBridge = self.app[SHOW_STAGE]
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()
        self._websockets = []

    async def asyncTearDown(self):
        for ws in self._websockets:
            try:
                if not ws.closed:
                    await ws.close()
            except Exception:  # noqa: BLE001
                pass
        await self.client.close()
        self._tmp.cleanup()

    # ─── helpers ───────────────────────────────────────────────────
    async def _wait(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.01)
        self.fail("timed out waiting for server state")

    def _viewport(self):
        return self.state.snapshot()["stage"].get("viewport") or {}

    async def _stage(self, owner="pg-a", viewport=None):
        url = "/api/show/ws?role=stage&page=index"
        if owner:
            url += "&owner=" + owner
        ws = await self.client.ws_connect(url, headers={"X-Kunyu-Stage": "1"})
        self._websockets.append(ws)
        hello = await ws.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        want = dict(viewport or HEALTHY)
        await ws.send_json({"type": "hello", "data": {
            "page": "index.html", "sessionid": "sid-stage",
            "conn": "connected", "viewport": want}})
        await self._wait(lambda: self._viewport() == want)
        return ws

    async def _status(self, ws, viewport):
        await ws.send_json({"type": "status", "data": {
            "page": "index.html", "sessionid": "sid-stage",
            "conn": "connected", "viewport": viewport}})
        await self._wait(lambda: self._viewport() == viewport)

    async def _viewer(self, query="&standby=1"):
        viewer = await self.client.ws_connect("/api/show/ws?role=viewer&page=index" + query,
                                              headers={"X-Kunyu-Stage": "1"})
        self._websockets.append(viewer)
        hello = await viewer.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        self.assertTrue(hello["data"].get("viewer"))
        return viewer

    async def _fire(self):
        """把宽限期调小并推进一次看护（两次检查之间过掉宽限期）。"""
        with patch("server.show_routes.STAGE_UNPRESENTABLE_GRACE_SEC", FAST_GRACE):
            first = await self.bridge.check_stage_presence()
            await asyncio.sleep(FAST_GRACE * 1.4)
            second = await self.bridge.check_stage_presence()
        return first, second

    # ─── 用例 ─────────────────────────────────────────────────────
    async def test_zero_sized_incumbent_yields_to_viewer(self):
        # 零尺寸现役页 + 一个可见观众屏：超过宽限期后必须 4009 让位，并且
        # promote 仍走 _schedule_promote（VIEWER_PROMOTE_DELAY_SEC 不变）。
        ws = await self._stage(owner="pg-a")
        viewer = await self._viewer()
        await self._status(ws, ZERO)
        self.assertTrue(self.state.stage_viewport_zero())
        self.assertTrue(self.bridge.stage_unpresentable())
        with patch.object(self.bridge, "_schedule_promote") as promote:
            first, second = await self._fire()
            self.assertFalse(first)      # 第一拍只记起点，不踢人
            self.assertTrue(second)      # 超过宽限期 → 收回舞台位
            self.assertTrue(promote.called)
        close = await ws.receive()
        self.assertEqual(close.type, web.WSMsgType.CLOSE)
        self.assertEqual(close.data, 4009)
        self.assertIsNone(self.bridge.stage_ws)
        self.assertIsNone(self.bridge.stage_owner)
        self.assertFalse(self.state.stage_online())
        self.assertIsNone(self.bridge._unpresentable_since)
        self.assertFalse(viewer.closed)

    async def test_recovered_viewport_clears_grace_and_keeps_stage(self):
        # 现役页把视口恢复成非零（切窗口/最小化回来）→ 计时清零，不再关闭。
        ws = await self._stage(owner="pg-a")
        viewer = await self._viewer()
        await self._status(ws, ZERO)
        await self._wait(lambda: self.bridge._unpresentable_since is not None)
        await self._status(ws, HEALTHY)
        self.assertIsNone(self.bridge._unpresentable_since)
        self.assertFalse(self.bridge.stage_unpresentable())
        with patch.object(self.bridge, "_schedule_promote") as promote:
            first, second = await self._fire()
            self.assertFalse(first)
            self.assertFalse(second)
            self.assertFalse(promote.called)
        self.assertFalse(ws.closed)
        self.assertEqual(self.bridge.stage_owner, "pg-a")
        self.assertTrue(self.state.stage_online())

    async def test_no_viewer_keeps_unpresentable_stage(self):
        # 没有接班页时不赶人：赶走零尺寸页只会让舞台彻底黑屏。等观众屏
        # 连上之后才按宽限期收回。
        ws = await self._stage(owner="pg-a")
        await self._status(ws, ZERO)
        with patch.object(self.bridge, "_schedule_promote") as promote:
            first, second = await self._fire()
            self.assertFalse(first)
            self.assertFalse(second)
            self.assertFalse(promote.called)
        self.assertFalse(ws.closed)
        self.assertEqual(self.bridge.stage_owner, "pg-a")
        self.assertIsNotNone(self.bridge._unpresentable_since)

        await self._viewer()
        with patch("server.show_routes.STAGE_UNPRESENTABLE_GRACE_SEC", FAST_GRACE):
            with patch.object(self.bridge, "_schedule_promote") as promote:
                await asyncio.sleep(FAST_GRACE * 1.4)
                self.assertTrue(await self.bridge.check_stage_presence())
                self.assertTrue(promote.called)
        close = await ws.receive()
        self.assertEqual(close.data, 4009)

    async def test_hidden_incumbent_also_yields(self):
        # visible=false（切到后台/最小化）与零尺寸同属“上不了任何屏幕”。
        ws = await self._stage(owner="pg-a")
        await self._viewer()
        await self._status(ws, HIDDEN)
        self.assertTrue(self.state.stage_viewport_hidden())
        self.assertTrue(self.bridge.stage_unpresentable())
        with patch.object(self.bridge, "_schedule_promote") as promote:
            first, second = await self._fire()
            self.assertFalse(first)
            self.assertTrue(second)
            self.assertTrue(promote.called)
        close = await ws.receive()
        self.assertEqual(close.data, 4009)
        self.assertFalse(self.state.stage_online())

    async def test_legacy_viewer_without_standby_flag_does_not_evict_hidden_stage(self):
        # 旧缓存页不会声明 standby/monitor；不能仅凭“有个可见 viewer”就
        # 推断它能接班并把正在出画/出声的舞台页 4009 踢掉。
        ws = await self._stage(owner="pg-a")
        await self._viewer("")
        await self._status(ws, HIDDEN)
        self.assertTrue(self.bridge.stage_unpresentable())
        with patch.object(self.bridge, "_schedule_promote") as promote:
            with patch("server.show_routes.STAGE_UNPRESENTABLE_GRACE_SEC", FAST_GRACE):
                self.assertFalse(await self.bridge.check_stage_presence())
                await asyncio.sleep(FAST_GRACE * 1.4)
                self.assertFalse(await self.bridge.check_stage_presence())
            self.assertFalse(promote.called)
        self.assertFalse(ws.closed)
        self.assertTrue(self.state.stage_online())
        self.assertEqual(self.bridge.stage_owner, "pg-a")

    async def test_monitor_viewer_does_not_evict_hidden_stage(self):
        # 2026-12-25 生产：编导台内嵌的只读监视器 iframe（director_monitor）
        # 作为可见 viewer 连上后，被隐藏/遮挡的大屏舞台每 12s 被看护器当成
        # “有人接班”4009 踢掉，RTC 随之关闭、声音断、编导台反复要求打开大屏。
        # 永久只读监视器/观众页不能触发让位。
        ws = await self._stage(owner="pg-a")
        await self._viewer("&standby=0&monitor=1")
        await self._status(ws, HIDDEN)
        self.assertTrue(self.bridge.stage_unpresentable())
        with patch.object(self.bridge, "_schedule_promote") as promote:
            with patch("server.show_routes.STAGE_UNPRESENTABLE_GRACE_SEC", FAST_GRACE):
                self.assertFalse(await self.bridge.check_stage_presence())
                await asyncio.sleep(FAST_GRACE * 1.4)
                self.assertFalse(await self.bridge.check_stage_presence())
            self.assertFalse(promote.called)
        self.assertFalse(ws.closed)
        self.assertTrue(self.state.stage_online())
        self.assertEqual(self.bridge.stage_owner, "pg-a")

    async def test_explicit_display_viewer_does_not_evict_hidden_stage(self):
        # 显式观众页同样是永久只读，不会接舞台位。
        ws = await self._stage(owner="pg-a")
        await self._viewer("&standby=0")
        await self._status(ws, HIDDEN)
        with patch.object(self.bridge, "_schedule_promote") as promote:
            with patch("server.show_routes.STAGE_UNPRESENTABLE_GRACE_SEC", FAST_GRACE):
                self.assertFalse(await self.bridge.check_stage_presence())
                await asyncio.sleep(FAST_GRACE * 1.4)
                self.assertFalse(await self.bridge.check_stage_presence())
            self.assertFalse(promote.called)
        self.assertFalse(ws.closed)
        self.assertTrue(self.state.stage_online())

    async def test_standby_stage_viewer_still_takes_hidden_stage(self):
        # 因 4008/4009 待命并可接班的舞台页仍能在宽限期后接位。
        ws = await self._stage(owner="pg-a")
        await self._viewer("&standby=1")
        await self._status(ws, HIDDEN)
        with patch.object(self.bridge, "_schedule_promote") as promote:
            first, second = await self._fire()
            self.assertFalse(first)
            self.assertTrue(second)
            self.assertTrue(promote.called)
        close = await ws.receive()
        self.assertEqual(close.data, 4009)
        self.assertFalse(self.state.stage_online())

    async def test_promote_skips_readonly_monitor_viewers(self):
        # 舞台离场时只通知待命舞台页，不向永久只读监视器发 promote。
        ws = await self._stage(owner="pg-a")
        monitor = await self._viewer("&standby=0&monitor=1")
        standby = await self._viewer("&standby=1")
        with patch("server.show_routes.VIEWER_PROMOTE_DELAY_SEC", 0.05):
            await ws.close()
            state_msg = await standby.receive_json(timeout=2)
            self.assertEqual(state_msg["type"], "state")
            promote = await standby.receive_json(timeout=2)
            self.assertEqual(promote["type"], "promote")
            # 监视器只收到状态广播（state），不会收到 promote。
            seen = []
            while True:
                try:
                    msg = await monitor.receive_json(timeout=0.15)
                except asyncio.TimeoutError:
                    break
                seen.append(msg["type"])
            self.assertNotIn("promote", seen)

    async def test_presentable_stage_survives_many_cycles(self):
        # 正常大屏页跨多个巡检周期不被关闭：宽限期只对“不可呈现”计时。
        ws = await self._stage(owner="pg-a")
        await self._viewer()
        with patch.object(self.bridge, "_schedule_promote") as promote:
            with patch("server.show_routes.STAGE_UNPRESENTABLE_GRACE_SEC", FAST_GRACE):
                for _ in range(6):
                    self.assertFalse(await self.bridge.check_stage_presence())
                    await asyncio.sleep(FAST_GRACE)
            self.assertFalse(promote.called)
        self.assertFalse(ws.closed)
        self.assertEqual(self.bridge.stage_owner, "pg-a")
        self.assertIsNone(self.bridge._unpresentable_since)

    async def test_new_attach_clears_stale_grace(self):
        # attach 换了现役页：旧页的不可呈现计时不能留给新页（否则新页一上来
        # 就继承超时，会被误踢）。
        ws1 = await self._stage(owner="pg-a")
        await self._viewer()
        await self._status(ws1, ZERO)
        await self._wait(lambda: self.bridge._unpresentable_since is not None)
        url = "/api/show/ws?role=stage&page=index&owner=pg-b&visible=1"
        ws2 = await self.client.ws_connect(url, headers={"X-Kunyu-Stage": "1"})
        self._websockets.append(ws2)
        hello = await ws2.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        close = await ws1.receive()
        self.assertEqual(close.data, 4009)          # 零尺寸现役页被接管
        await ws2.send_json({"type": "hello", "data": {
            "page": "index.html", "sessionid": "sid-stage",
            "conn": "connected", "viewport": HEALTHY}})
        await self._wait(lambda: self._viewport() == HEALTHY)
        self.assertIsNone(self.bridge._unpresentable_since)
        self.assertEqual(self.bridge.stage_owner, "pg-b")
        with patch.object(self.bridge, "_schedule_promote") as promote:
            first, second = await self._fire()
            self.assertFalse(first)
            self.assertFalse(second)
            self.assertFalse(promote.called)
        self.assertFalse(ws2.closed)
        self.assertEqual(self.bridge.stage_owner, "pg-b")

    def test_constants_keep_grace_below_heartbeat_stale(self):
        # 宽限期必须短于 ShowState 的心跳过期阈值：页面切后台后心跳被浏览器
        # 降频到 ~1/min，只有“宽限期内、心跳仍新鲜”时看护器才被允许收回
        # 舞台位；超过 STAGE_STALE_SEC 就是 attach 的 stale 接管路径。
        from server.show_state import STAGE_STALE_SEC
        self.assertGreater(STAGE_UNPRESENTABLE_GRACE_SEC, 0)
        self.assertLess(STAGE_UNPRESENTABLE_GRACE_SEC, STAGE_STALE_SEC)
