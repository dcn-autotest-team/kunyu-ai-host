"""Director preflight against isolated ShowState, event packs and a real SQLite KB."""
import asyncio
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from host.kb import pack_db
from host.kb.local_pack import LocalPackProvider
from server import show_materials, show_routes
from server.meeting_registry import MeetingRegistry
from tests.test_show_materials import HEADERS, QUESTION, MaterialsFixture

try:
    from playwright.async_api import async_playwright, expect
except ImportError:
    async_playwright = None

PATH = "/api/show/preflight"


def stage_ready(state):
    state.update_stage_hello({"sessionid": "stage-a", "page": "index.html"})
    state.update_stage_status({"sessionid": "stage-a", "conn": "connected", "video": {
        "width": 1080, "height": 1920, "presented": True, "decoded_frames": 12,
        "last_frame_age_ms": 40, "stalled": False}})


class PreflightTests(MaterialsFixture):
    async def check(self, expected, *, headers=HEADERS, **params):
        response = await self.client.get(PATH, params=params, headers=headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        data = (await response.json())["data"]
        item, = [check for check in data["checks"] if check["id"] == "kb"]
        self.assertEqual(item["state"], expected, item)
        self.assertEqual(item["ok"], expected == "ready")
        self.assertFalse(item["critical"])
        return data

    async def test_ordinary_meeting_never_depends_on_kb_or_shared_default(self):
        stage_ready(self.state)
        self.host = None
        self.assertEqual((await self.check("unselected"))["status"], "GO")
        self.assertFalse((self.root / "events").exists())
        self.add_pack("foo", "default", "测试")
        self.assertEqual((await self.check("unbound", pack="foo"))["status"], "GO")
        with patch.dict(os.environ, KB_ENABLED="0"):
            self.assertEqual((await self.check("disabled"))["status"], "GO")
        self.state.set_stage_online(False)
        self.assertEqual((await self.check("unselected"))["status"], "NO-GO")
        self.assertFalse(self.state.audit_items())

    async def test_selected_pack_without_index_turns_status_no_go(self):
        stage_ready(self.state)
        self.host = None
        self.add_pack("demo", "no-index", "生态大会")
        data = await self.check("missing", pack="demo")
        self.assertEqual(data["status"], "NO-GO")

    async def test_pack_resolves_meeting_not_pack_name_or_query_and_never_initializes(self):
        self.host = None
        self.add_pack("morning", "afternoon", "秘密会议名称")
        await self.check("ready", pack="morning")
        self.add_pack("morning", "missing", "秘密会议名称")
        db = self.root / "no-db" / "empty.db"
        legacy = self.root / "kb" / "missing"
        legacy.mkdir(parents=True, exist_ok=True)
        (legacy / "brief.md").write_text("资料正文")
        (legacy / "meta.json").write_text('{"status":"ready","chunk_count":3}')
        with patch.dict(os.environ, MEETING_DB=str(db)), \
                patch.object(LocalPackProvider, "_import_legacy", side_effect=AssertionError):
            data = await self.check("missing", pack="morning", meeting_id="afternoon")
        self.assertIn("资料索引未建立", str(data))
        self.assertNotIn("秘密会议名称", str(data))
        self.assertNotIn("资料正文", str(data))
        self.assertFalse(db.parent.exists())
        await self.check("changed", pack="../morning")
        await self.check("unselected", meeting_id="morning")

    async def test_status_matrix_including_empty_corpus_stale_build_and_old_index(self):
        for status, count, error, expected in [
                ("", 2, "", "missing"), ("ready", 0, "", "empty"),
                ("queued", 1, "", "building"), ("building", 1, "", "building"),
                ("failed", 1, "", "failed"), ("failed", 0, "PRIVATE_FAILURE", "failed"),
                ("ready", 0, "PRIVATE_FAILURE", "failed"),
                ("ready", 2, "PRIVATE_FAILURE", "stale"), ("ready", 1, "", "ready")]:
            with self.subTest(status=status, count=count, error=error):
                pack_db.upsert_pack("morning", status=status, error=error, chunk_count=count)
                self.assertNotIn("PRIVATE_FAILURE", str(await self.check(expected)))
        pack_db.save_chunks("morning", [])
        await self.check("empty")
        pack_db.save_chunks("morning", [{"text": "\t  　\n", "chunk_id": "blank"}])
        await self.check("empty")
        pack_db.upsert_pack("morning", status="building", started_at=time.time() - 605)
        await self.check("failed")

    async def test_only_scoped_material_hides_its_content_from_audit(self):
        lease = await self.state.execute({"command_id": "claim", "action": "lease_acquire"})
        expected = {"instance_id": None, "event_id": None, "started_at": None, "running": False}
        guard = {"expected_material_meeting": expected}
        for n, args in enumerate([
                {"kind": "material", "text": "手写稿"},
                {"kind": "deck", "text": "文稿", **guard},
                {"graphic": {"kind": "deck", "text": "内嵌文稿"}, **guard},
                {"kind": "material", "text": "仅本场引用", **guard}]):
            output = await self.state.execute({
                "command_id": f"preview-{n}", "action": "graphic_preview",
                "args": args, "lease_id": lease["lease_id"], "expected_revision": n})
            self.assertNotIn("expected_material_meeting", output["state"]["graphic"]["preview"])
            self.assertEqual(self.state.audit_items()[0]["args"], args if n < 3 else {"kind": "material"})

    async def test_provider_health_is_not_evidence_of_an_index(self):
        provider = SimpleNamespace(name="remote", status=lambda mid: {
            "meeting_id": mid, "ready": True, "chunk_count": 0})
        with patch("host.kb.get_provider", return_value=provider):
            await self.check("unverified")

    async def test_no_authority_no_disclosure_and_no_status_over_ws(self):
        with patch.object(LocalPackProvider, "probe_status") as probe:
            await self.check("private", headers={}, token="desk-test")
            resp = await self.client.get(PATH, params={"pack": "morning"})
            self.assertEqual(resp.status, 401)
            probe.assert_not_called()
        self.assertNotIn("kb", {c["id"] for c in self.state.snapshot()["preflight"]["checks"]})
        self.host.meeting_id = ""
        await self.check("unbound")
        self.host.meeting_id = "default"
        await self.check("unbound")
        self.host.kb = None
        await self.check("unavailable")

    async def test_live_pack_override_and_inflight_change_never_report_ready(self):
        await self.check("changed", pack="morning")
        real = LocalPackProvider.probe_status

        def swap(provider, meeting_id):
            self.host.started_at += 1
            return real(provider, meeting_id)

        with patch.object(LocalPackProvider, "probe_status", swap):
            await self.check("changed")
        with patch.object(LocalPackProvider, "probe_status", return_value={
                "meeting_id": "afternoon", "ready": True, "chunk_count": 1}):
            await self.check("changed")

    async def test_prepared_source_is_registry_bound_and_live_never_uses_source(self):
        host, self.host = self.host, None
        registry = MeetingRegistry(self.root / "registry")
        record = registry.prepare(event_id="morning")
        instance = record["instance_id"]
        self.state.update_meeting({"instance_id": instance, "event_id": "missing"})
        self.add_pack("other", "afternoon", "下午场")
        current = show_routes._material_meeting({
            show_routes.SHOW_STATE: self.state, "meeting_registry": registry})
        with patch.object(registry, "active", side_effect=AssertionError("no history scan")):
            self.assertEqual(show_materials.probe_index("", current)["status"], "ready")
            self.assertEqual(show_materials.probe_index("other", current)["status"], "changed")
            answer = show_materials.lookup(QUESTION, current_meeting=current)
            self.assertEqual(answer["status"], "found")
            self.assertIn("周三", answer["text"])
            registry.prepare(instance_id=instance, event_id="afternoon")
            prior = show_materials.lookup(QUESTION, expected_scope=answer["scope"], current_meeting=current)
            self.assertEqual(prior, {"status": "changed"})
            registry.prepare(instance_id=instance, event_id="morning")
            registry.activate(instance)
            self.assertEqual(show_materials.probe_index("", current)["status"], "changed")
            self.host = host
            self.assertEqual(show_materials.probe_index("", current)["status"], "changed")
            self.host.meeting_id = instance
            self.assertEqual(show_materials.probe_index("", current)["status"], "missing")
            self.assertGreater(pack_db.clone_pack("morning", instance), 0)
            self.assertEqual(show_materials.probe_index("", current)["status"], "ready")
            self.assertIn("周三", show_materials.lookup(QUESTION, current_meeting=current)["text"])

    async def test_concurrent_preflight_does_not_queue_or_block_interactive_questions(self):
        entered, release = threading.Event(), threading.Event()
        real = LocalPackProvider.probe_status

        def block(provider, meeting_id):
            entered.set()
            release.wait(5)
            return real(provider, meeting_id)

        with patch.object(LocalPackProvider, "probe_status", block):
            first = asyncio.create_task(self.check("ready"))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                await self.check("busy")
                self.assertEqual((await self.query())["status"], "found")
            finally:
                release.set()
            await first


@unittest.skipUnless(async_playwright, "Playwright required for console checks")
class PreflightBrowser(MaterialsFixture):
    async def test_normal_entry_chooses_pack_rechecks_and_asks_without_live_effects(self):
        self.host = None
        self.add_pack("demo", "no-index", "生态大会")
        self.add_pack("other", "afternoon", "下午场")
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=os.getenv("KUNYU_TEST_CHROMIUM") or None)
            try:
                for width in (320, 390, 1366):
                    with self.subTest(width=width):
                        stage_ready(self.state)
                        await self.exercise(browser, width)
            finally:
                await browser.close()

    async def exercise(self, browser, width):
        page = await browser.new_page(viewport={"width": width, "height": 844})
        page.set_default_timeout(5000)
        posts, errors = [], []
        page.on("request", lambda r: posts.append(urlsplit(r.url).path) if r.method == "POST" else None)
        page.on("pageerror", lambda error: errors.append(str(error)))
        url = str(self.client.make_url("/console.html?event_pack=demo&token=desk-test"))
        origin = urlsplit(url).netloc
        await page.route("**/*", lambda route: route.continue_()
                         if urlsplit(route.request.url).netloc == origin else route.abort())
        try:
            await page.goto(url)
            await page.get_by_role("button", name="仅查看", exact=True).click()
            await page.get_by_role("button", name="工具与诊断").click()
            warning = page.locator('[data-check="kb"]')
            await expect(warning).to_contain_text("资料索引未建立")
            await expect(warning).to_be_visible()
            await expect(page.locator(".diag-head .kb-warning")).to_have_text("舞台 NO-GO · 资料问答待处理")
            bounds = await warning.bounding_box()
            self.assertLessEqual(bounds["x"] + bounds["width"], width + 1)
            await page.get_by_role("button", name="查看本场资料").click()
            box = page.locator(".kb-search")
            await expect(box).to_contain_text("资料索引未建立")
            picker = page.get_by_role("combobox", name="选择资料包")
            await expect(picker).to_have_value("demo")
            await picker.select_option("other")
            await expect(box).to_contain_text("资料索引已就绪")
            await box.get_by_role("button", name="复查").click()
            await expect(box).to_contain_text("资料索引已就绪")
            self.assertEqual(posts, [])
            await box.get_by_role("textbox").fill(QUESTION)
            await box.get_by_role("button", name="检索", exact=True).click()
            await expect(box).to_contain_text("周五")
            if width == 1366:
                # The open panel must retire its prior hit when the meeting changes
                # in another window, even if the operator never touches the picker.
                self.state.update_meeting({"instance_id": "new-run"})
                await expect(box).not_to_contain_text("周五", timeout=7000)
                await expect(picker).to_have_value("")
                await expect(box).to_contain_text("未选资料包")
            else:
                await picker.select_option("demo")
                await expect(box).not_to_contain_text("周五")
                await expect(box).to_contain_text("资料索引未建立")
            self.assertEqual(posts, ["/api/show/materials"])
            self.assertFalse(self.state.audit_items())
            self.assertEqual(errors, [])
        finally:
            await page.close()
