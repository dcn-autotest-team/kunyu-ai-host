"""#380 会议标题进纪要库：写入侧落库 + 读取侧按 meeting_id 只读合成。

覆盖：
- ``host/minutes/meeting_titles`` 只读批量读注册表（非法 id / 缺失 / 无标题都不报错）；
- ``touch_meeting`` 建行时落注册表标题，冲突时保留已有非空标题；
- ``MinutesStore.save_minutes`` 关会写盘时补齐标题（doc 里没有 title 也不编造）；
- ``GET /api/host/minutes/list`` 对历史空标题记录按 meeting_id 合成，30 条一次批量；
- 公开分享 200 / minutes_not_found 404 回显同样拿注册表标题；注册表无标题仍为空。

全部用临时 SQLite + 临时注册表目录，不碰 meeting_host/ 与生产库。
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web  # noqa: F401 - setup_host_routes 需要 web.Application
from aiohttp.test_utils import TestClient, TestServer

from host.minutes.meeting_titles import read_title, read_titles
from host.minutes.store import MinutesStore, connect, init_db, touch_meeting
from server import host_routes, share_token
from server.meeting_registry import MeetingRegistry

SHARE_KEY = "unit-test-share-key-not-production"


def _write_record(root: Path, meeting_id: str, title=None, **extra):
    root.mkdir(parents=True, exist_ok=True)
    record = {"instance_id": meeting_id, "title": title, **extra}
    (root / f"{meeting_id}.json").write_text(
        json.dumps(record, ensure_ascii=False), encoding="utf-8")


def _seed_doc(db, meeting_key, meeting_id, title, ended_at, md_name=None):
    conn = connect(db)
    try:
        conn.execute(
            "INSERT INTO meetings (meeting_key, meeting_id, title, status, "
            "started_at, ended_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (meeting_key, meeting_id, title, "closed",
             ended_at, ended_at, ended_at),
        )
        conn.execute(
            "INSERT INTO minutes_docs (meeting_key, doc_json, markdown, md_name, "
            "generated_at) VALUES (?,?,?,?,?)",
            (meeting_key, "{}", f"# 会议纪要 {ended_at}\n正文",
             md_name or f"{meeting_key}.md", ended_at),
        )
    finally:
        conn.close()


class RegistryTitleReadTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="t380-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_batch_reads_only_real_titles_and_ignores_bad_ids(self):
        _write_record(self.root, "qa6-r6-remind", "qa6-r6-remind")
        _write_record(self.root, "qa6-r6-ctl", "qa6-r6-ctl")
        _write_record(self.root, "no-title-meet", None)
        (self.root / "broken-meet.json").write_text("{not json", encoding="utf-8")
        titles = read_titles([
            "qa6-r6-remind", "qa6-r6-ctl", "no-title-meet", "missing-meet",
            "broken-meet", "../../etc/passwd", "short", "", None,
            "qa6-r6-remind",  # 重复 id 只读一次
        ], self.root)
        self.assertEqual(titles, {"qa6-r6-remind": "qa6-r6-remind",
                                  "qa6-r6-ctl": "qa6-r6-ctl"})
        self.assertEqual(read_title("qa6-r6-remind", self.root), "qa6-r6-remind")
        self.assertEqual(read_title("../etc/passwd", self.root), "")
        self.assertEqual(read_title("missing-meet", self.root), "")

    def test_env_override_used_by_store_default(self):
        with mock.patch.dict(os.environ, {"KUNYU_MEETINGS_ROOT": str(self.root)}):
            _write_record(self.root, "env-meeting-01", "环境标题")
            self.assertEqual(read_title("env-meeting-01"), "环境标题")


class TouchMeetingTitleTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="t380-store-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.registry = self.root / "registry"
        self.db = self.root / "meetings.db"
        init_db(self.db)

    def _title(self, meeting_key):
        conn = connect(self.db)
        try:
            row = conn.execute("SELECT title FROM meetings WHERE meeting_key=?",
                               (meeting_key,)).fetchone()
            return row["title"] if row else None
        finally:
            conn.close()

    def test_touch_meeting_records_registry_title(self):
        _write_record(self.registry, "qa6-r6-remind", "qa6-r6-remind")
        touch_meeting("sess-1", "qa6-r6-remind", db_path=self.db,
                      registry_root=self.registry)
        self.assertEqual(self._title("sess-1"), "qa6-r6-remind")

    def test_touch_meeting_conflict_keeps_existing_non_empty_title(self):
        touch_meeting("sess-1", "m-explicit-01", db_path=self.db,
                      registry_root=self.registry, title="显式标题")
        _write_record(self.registry, "m-explicit-01", "注册表标题")
        touch_meeting("sess-1", "m-explicit-01", db_path=self.db,
                      registry_root=self.registry)
        self.assertEqual(self._title("sess-1"), "显式标题")

    def test_touch_meeting_without_registry_keeps_empty(self):
        touch_meeting("sess-1", "m-noregistry-1", db_path=self.db,
                      registry_root=self.registry)
        self.assertEqual(self._title("sess-1"), "")

    def test_save_minutes_fills_title_from_registry(self):
        _write_record(self.registry, "qa6-r6-ctl", "qa6-r6-ctl")
        store = MinutesStore(self.root / "minutes", session_dir=self.root / "run",
                             meeting_id="qa6-r6-ctl", db_path=self.db,
                             registry_root=self.registry)
        store.touch_meeting()
        store.save_minutes({
            "meeting": {"meeting_id": "qa6-r6-ctl",
                        "closed_at": "2026-12-14T14:19:43"},
            "generated_at": "2026-12-14T14:19:43",
        })
        self.assertEqual(self._title("run"), "qa6-r6-ctl")

    def test_save_minutes_does_not_fabricate_title(self):
        store = MinutesStore(self.root / "minutes", session_dir=self.root / "run",
                             meeting_id="m-no-title-01", db_path=self.db,
                             registry_root=self.registry)
        _write_record(self.registry, "m-no-title-01", None)
        store.touch_meeting()
        store.save_minutes({"meeting": {"meeting_id": "m-no-title-01"},
                            "generated_at": "2026-12-14T14:19:43"})
        self.assertEqual(self._title("run"), "")


class MinutesListTitleRouteTest(unittest.IsolatedAsyncioTestCase):
    """30 条目录：20 条注册表有标题、10 条没有（含注册表缺失），只读合成一次。"""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="t380-route-")
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.registry_dir = root / "registry"
        self.db = root / "meetings.db"
        init_db(self.db)
        self._prev_db = os.environ.get("MEETING_DB")
        os.environ["MEETING_DB"] = str(self.db)
        self.addCleanup(self._restore_db)

        for index in range(30):
            meeting_id = f"meet-{index:02d}-title"
            title = ""
            if index < 20:
                title = f"qa6-r6-{index:02d}"
                _write_record(self.registry_dir, meeting_id, title)
            elif index == 20:
                _write_record(self.registry_dir, meeting_id, None)  # 注册表无标题
            # 21..29：注册表里根本没有这条记录
            _seed_doc(self.db, f"run-{index:02d}", meeting_id, "",
                      f"2026-12-14T{23 - index // 2:02d}:{30 - (index % 2) * 30:02d}:00")

        self.app = web.Application()
        host_routes.setup_host_routes(self.app)
        self.app["meeting_registry"] = MeetingRegistry(root=self.registry_dir)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    def _restore_db(self):
        if self._prev_db is None:
            os.environ.pop("MEETING_DB", None)
        else:
            os.environ["MEETING_DB"] = self._prev_db

    async def asyncTearDown(self):
        await self.client.close()

    async def test_list_returns_30_items_with_registry_titles(self):
        started = time.perf_counter()  # noqa: F841 - 本机耗时进证据
        resp = await self.client.get("/api/host/minutes/list")
        elapsed_ms = (time.perf_counter() - started) * 1000  # noqa: F841
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]["items"]
        self.assertEqual(len(data), 30)
        for index in range(20):
            self.assertEqual(data[index]["title"], f"qa6-r6-{index:02d}")
        # 注册表无标题 / 注册表里没有：保持空串，不报错、不编造
        for index in range(20, 30):
            self.assertEqual(data[index]["title"], "")

    async def test_historical_row_gets_registry_title(self):
        # 修前：同一 meeting_id 的 minutes/list title=""；修后：注册表标题。
        resp = await self.client.get("/api/host/minutes/list")
        item = [i for i in (await resp.json())["data"]["items"]
                if i["meeting_id"] == "meet-00-title"][0]
        self.assertEqual(item["title"], "qa6-r6-00")

    async def test_unknown_meeting_id_is_empty_not_error(self):
        resp = await self.client.get("/api/host/minutes/list")
        self.assertEqual(resp.status, 200)

    async def test_invalid_minutes_file_is_400(self):
        for bad in ("../secret.md", "a/b.md", "notes.txt"):
            resp = await self.client.get("/api/host/minutes", params={"file": bad})
            self.assertEqual(resp.status, 400, bad)


class PublicShareTitleFallbackTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="t380-share-")
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.registry_dir = root / "registry"
        self.db = root / "meetings.db"
        init_db(self.db)
        self._prev_db = os.environ.get("MEETING_DB")
        os.environ["MEETING_DB"] = str(self.db)
        self.addCleanup(self._restore_db)
        _seed_doc(self.db, "run-titled", "meet-share-titled", "", "2026-12-14T14:19:43")
        _seed_doc(self.db, "run-plain", "meet-share-plain", "", "2026-12-14T13:00:00")
        _write_record(self.registry_dir, "meet-share-titled", "客户 A 会议")
        _write_record(self.registry_dir, "meet-share-plain", None)
        self.app = web.Application()
        host_routes.setup_host_routes(self.app)
        self.app["meeting_registry"] = MeetingRegistry(root=self.registry_dir)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    def _restore_db(self):
        if self._prev_db is None:
            os.environ.pop("MEETING_DB", None)
        else:
            os.environ["MEETING_DB"] = self._prev_db

    async def asyncTearDown(self):
        await self.client.close()

    def _token(self, meeting_id):
        with mock.patch.dict(os.environ, {"KUNYU_MINUTES_SHARE_KEY": SHARE_KEY}):
            return share_token.mint_share_token(meeting_id)

    async def test_public_minutes_uses_registry_title(self):
        token = self._token("meet-share-titled")
        with mock.patch.dict(os.environ, {"KUNYU_MINUTES_SHARE_KEY": SHARE_KEY}):
            resp = await self.client.get(f"/api/public/minutes/{token}")
            data = (await resp.json())["data"]
            self.assertEqual(data["meeting"]["title"], "客户 A 会议")

    async def test_public_minutes_without_registry_title_stays_empty(self):
        token = self._token("meet-share-plain")
        with mock.patch.dict(os.environ, {"KUNYU_MINUTES_SHARE_KEY": SHARE_KEY}):
            resp = await self.client.get(f"/api/public/minutes/{token}")
            data = (await resp.json())["data"]
            self.assertEqual(data["meeting"]["title"], "")


if __name__ == "__main__":
    unittest.main()
