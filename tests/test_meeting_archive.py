"""#340 会议归档包：一包下载 + README 缺件语义 + 文件名安全。

全部用临时 SQLite / 临时文稿/录屏目录与 aiohttp TestServer；不连 150、
不读生产库。真实库拷贝的验收在报告里单独给出。
"""
import csv
import io
import json
import os
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.minutes.store import close_meeting, connect, touch_meeting
from server import archive_routes
from server.archive_routes import (
    assert_safe_arcname, sanitize_component, setup_archive_routes, unique_component,
)
from server.auth_middleware import control_auth_middleware

KEY = "20261215-090000-000001-structured"
MID = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"
KEY2 = "20261215-110000-000002-structured"
MID2 = "b7c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7"
DECK = "0123456789abcdef0123456789abcdef"
PID = "abcdef01-2345-6789-abcd-ef0123456789"
DECK2 = "fedcba9876543210fedcba9876543210"


def _item(item_id, text, owner="待确认", due="周三", status="open", kind="action"):
    return {
        "id": item_id, "type": kind, "text": text, "owner": owner, "due": due,
        "due_iso": "2026-12-20" if due != "周三" else "", "due_unparsed": False,
        "status": status, "agenda_index": 0, "agenda_title": "项目进展", "evidence": [],
    }


def _doc(items, title="周会"):
    return {
        "version": 1, "meeting_id": MID, "meeting": {"title": title},
        "agenda": [{"index": 0, "title": "项目进展"}], "items": items,
        "generated_at": "2026-12-15T10:00:05",
    }


def _seed(db, *, mid=MID, key=KEY, title="年度启动会", items=None,
          markdown="# 年度启动会\n\n## 结论（decision）\n- 通过\n",
          write_doc=True, plan_decks=(), program_deck=None, started="2026-12-14T14:00:00",
          ended="2026-12-14T15:00:00"):
    touch_meeting(key, mid, [{"title": "项目进展"}], "live", started, str(db),
                  f"/tmp/{key}")
    close_meeting(key, ended, title=title, db_path=str(db))
    if write_doc:
        conn = connect(db)
        try:
            conn.execute(
                "INSERT INTO minutes_docs (meeting_key, doc_json, markdown, md_name, "
                "generated_at) VALUES (?,?,?,?,?) ON CONFLICT(meeting_key) DO UPDATE SET "
                "doc_json=excluded.doc_json, markdown=excluded.markdown, "
                "md_name=excluded.md_name, generated_at=excluded.generated_at",
                (key, json.dumps(_doc(items or [], title), ensure_ascii=False), markdown,
                 f"{key}.md", "2026-12-15T10:00:05"),
            )
        finally:
            conn.close()
    if plan_decks or program_deck:
        conn = connect(db)
        try:
            plan = {"cues": [{"deck": {"id": deck_id}} for deck_id in plan_decks]}
            program = {"deck_id": program_deck} if program_deck else None
            conn.execute(
                "INSERT INTO meeting_director (meeting_key, version, rundown_id, plan_json, "
                "program_json) VALUES (?,?,?,?,?) ON CONFLICT(meeting_key) DO UPDATE SET "
                "plan_json=excluded.plan_json, program_json=excluded.program_json",
                (key, 1, "rd-1", json.dumps(plan), json.dumps(program) if program else None),
            )
        finally:
            conn.close()


def _zip_names(body):
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        return zf.namelist()


def _safe_arcname(name):
    assert_safe_arcname(name)
    assert not name.startswith("/") and ".." not in name.split("/")
    return True


class FilenameSafetyTest(unittest.TestCase):
    def test_traversal_and_separators_are_sanitized(self):
        self.assertEqual(sanitize_component("../x"), "_x")
        self.assertNotIn("..", sanitize_component("../../etc/passwd"))
        self.assertNotIn("/", sanitize_component("../../etc/passwd"))
        self.assertEqual(sanitize_component("a/b"), "a_b")
        self.assertEqual(sanitize_component("a\\b"), "a_b")

    def test_windows_illegal_and_reserved(self):
        self.assertEqual(sanitize_component('a<b>c:d"e|f?g*h'), "a_b_c_d_e_f_g_h")
        self.assertEqual(sanitize_component("CON"), "_CON")
        self.assertEqual(sanitize_component("lpt1.txt"), "_lpt1.txt")
        self.assertEqual(sanitize_component("name. . "), "name")

    def test_chinese_is_kept_and_long_names_are_cut(self):
        self.assertEqual(sanitize_component("中文 名字"), "中文 名字")
        long = sanitize_component("超长" * 200)
        self.assertLessEqual(len(long.encode("utf-8")), archive_routes.COMPONENT_BYTES)
        self.assertLessEqual(len(long), archive_routes.COMPONENT_MAX)

    def test_duplicates_get_sequence_before_extension(self):
        used = set()
        self.assertEqual(unique_component("同名.jpg", used), "同名.jpg")
        self.assertEqual(unique_component("同名.jpg", used), "同名-2.jpg")
        self.assertEqual(unique_component("同名.JPG", used), "同名-3.JPG")

    def test_arcname_assertion(self):
        for name in ("../x", "/abs/x", "a\\b", "a//b", "a/./b"):
            with self.assertRaises(ValueError):
                assert_safe_arcname(name)
        self.assertEqual(assert_safe_arcname("materials/中文.jpg"), "materials/中文.jpg")


class ArchiveApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="archive-340-")
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.db = root / "meetings.db"
        self.decks = root / "presentations"
        self.records = root / "record"
        self.meetings = root / "meetings"
        for path in (self.decks, self.records, self.meetings):
            path.mkdir()
        self.app = web.Application()
        setup_archive_routes(self.app, db_path=str(self.db), decks_root=str(self.decks),
                             records_root=str(self.records), registry_root=str(self.meetings))
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def _registry(self, mid=MID, title="注册表标题", pid=PID):
        (self.meetings / f"{mid}.json").write_text(json.dumps({
            "instance_id": mid, "title": title, "state": "closed",
            "program_session_id": pid,
        }, ensure_ascii=False), encoding="utf-8")

    def _deck(self, deck=DECK, title="方案 / 介绍", pages=2):
        folder = self.decks / deck
        folder.mkdir()
        (folder / "meta.json").write_text(json.dumps(
            {"id": deck, "title": title, "pages": pages}, ensure_ascii=False),
            encoding="utf-8")
        for number in range(1, pages + 1):
            (folder / f"{number}.jpg").write_bytes(b"\xff\xd8fake-jpeg-" + str(number).encode())

    def _record(self, pid=PID, payload=b"fake-mp4"):
        (self.records / f"{pid}.mp4").write_bytes(payload)

    def _fake_pdf(self, md_path, out_path):
        out_path.write_bytes(b"%PDF-1.4\n")
        return True, ""

    async def _get(self, mid):
        return await self.client.get(f"/api/host/minutes/archive?meeting_id={mid}")

    async def test_full_package_contents_and_headers(self):
        self._seed_full()
        with mock.patch.object(archive_routes, "_render_pdf", side_effect=self._fake_pdf):
            response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "application/zip")
        self.assertEqual(response.headers["Content-Length"], str(len(body)))
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "0")
        disposition = response.headers["Content-Disposition"]
        self.assertIn("attachment;", disposition)
        self.assertIn("filename*=UTF-8''", disposition)
        self.assertIn("%E5%B9%B4%E5%BA%A6%E5%90%AF%E5%8A%A8%E4%BC%9A", disposition)

        names = _zip_names(body)
        zf = zipfile.ZipFile(io.BytesIO(body))
        self.addCleanup(zf.close)
        for name in names:
            _safe_arcname(name)
        self.assertIn("meta.json", names)
        self.assertIn("minutes.md", names)
        self.assertIn("minutes.pdf", names)
        self.assertIn("todos.csv", names)
        self.assertIn("README.txt", names)
        self.assertIn("recording.mp4", names)
        self.assertIn("materials/方案 _ 介绍-p01.jpg", names)
        self.assertIn("materials/方案 _ 介绍-p02.jpg", names)

        minutes = zf.read("minutes.md").decode("utf-8")
        self.assertEqual(minutes, "# 年度启动会\n\n## 结论（decision）\n- 通过\n")
        rows = list(csv.reader(io.StringIO(zf.read("todos.csv").decode("utf-8").lstrip("\ufeff"))))
        self.assertEqual(rows[0], ["序号", "待办", "负责人", "截止", "状态"])
        self.assertEqual(rows[1][:2], ["1", "联调排期"])
        self.assertEqual(rows[2][2], "李四")
        self.assertEqual(zf.read("recording.mp4"), b"fake-mp4")
        meta = json.loads(zf.read("meta.json").decode("utf-8"))
        self.assertEqual(meta["meeting_id"], MID)
        self.assertEqual(meta["title"], "年度启动会")
        self.assertEqual(meta["status"], "closed")
        self.assertEqual(meta["started_at"], "2026-12-14T14:00:00")
        self.assertEqual(meta["ended_at"], "2026-12-14T15:00:00")
        self.assertTrue(meta["exported_at"])
        self.assertEqual([item["path"] for item in meta["manifest"]],
                         ["meta.json", "minutes.md", "minutes.pdf", "todos.csv",
                          "materials/方案 _ 介绍-p01.jpg",
                          "materials/方案 _ 介绍-p02.jpg",
                          "recording.mp4", "README.txt"])

    def _seed_full(self):
        _seed(
            self.db, mid=MID, title="年度启动会",
            items=[_item("it_a", "联调排期"), _item("it_b", "验收材料", owner="李四")],
            plan_decks=[DECK], program_deck=DECK,
        )
        self._registry()
        self._deck()
        self._record()

    async def test_missing_items_still_200_with_readme_reasons(self):
        _seed(self.db, mid=MID, title="缺件会", items=[_item("it_a", "联调排期")])
        with mock.patch.object(archive_routes, "_render_pdf",
                               return_value=(False, "本机未安装 pandoc")):
            response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "3")
        names = _zip_names(body)
        self.assertNotIn("minutes.pdf", names)
        self.assertNotIn("recording.mp4", names)
        readme = zipfile.ZipFile(io.BytesIO(body)).read("README.txt").decode("utf-8")
        self.assertIn("[缺失] minutes.pdf", readme)
        self.assertIn("本机未安装 pandoc", readme)
        self.assertIn("[缺失] materials/", readme)
        self.assertIn("plan_json/program_json 无 deck", readme)
        self.assertIn("[缺失] recording.mp4", readme)
        self.assertIn("program_session_id", readme)
        self.assertIn("[存在] meta.json", readme)
        self.assertIn("[存在] minutes.md", readme)
        self.assertIn("[存在] todos.csv", readme)

    async def test_no_minutes_is_200_not_404(self):
        _seed(self.db, mid=MID, title="只有会议记录", write_doc=False)
        response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        names = _zip_names(body)
        self.assertNotIn("minutes.md", names)
        self.assertNotIn("todos.csv", names)
        self.assertIn("meta.json", names)
        readme = zipfile.ZipFile(io.BytesIO(body)).read("README.txt").decode("utf-8")
        self.assertIn("[缺失] minutes.md", readme)
        self.assertIn("本场没有已生成的纪要", readme)
        self.assertIn("[缺失] todos.csv", readme)
        self.assertIn("[缺失] recording.mp4", readme)
        meta = json.loads(zipfile.ZipFile(io.BytesIO(body)).read("meta.json"))
        self.assertEqual(meta["meeting_id"], MID)
        self.assertEqual(meta["minutes_file"], "")


    async def test_registry_only_meeting_is_200_with_meta(self):
        mid = "6108e0957965433fae5c660978870dd6"
        started = int(datetime(2026, 12, 14, 14, 0).timestamp() * 1000)
        ended = int(datetime(2026, 12, 14, 15, 0).timestamp() * 1000)
        (self.meetings / f"{mid}.json").write_text(json.dumps({
            "instance_id": mid, "title": "只有注册表", "state": "closed",
            "started_at": started, "ended_at": ended,
        }, ensure_ascii=False), encoding="utf-8")
        response = await self._get(mid)
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "5")
        meta = json.loads(zipfile.ZipFile(io.BytesIO(body)).read("meta.json"))
        self.assertEqual(meta["meeting_id"], mid)
        self.assertEqual(meta["title"], "只有注册表")
        self.assertEqual(meta["status"], "closed")
        self.assertEqual(meta["started_at"],
                         datetime.fromtimestamp(started / 1000).isoformat(timespec="seconds"))
        self.assertEqual(meta["ended_at"],
                         datetime.fromtimestamp(ended / 1000).isoformat(timespec="seconds"))
        readme = zipfile.ZipFile(io.BytesIO(body)).read("README.txt").decode("utf-8")
        self.assertIn("[缺失] minutes.md", readme)
        self.assertIn("[缺失] recording.mp4", readme)

    async def test_empty_actions_is_header_only(self):
        _seed(self.db, mid=MID, items=[_item("it_d", "上线评审", kind="decision")])
        response = await self._get(MID)
        self.assertEqual(response.status, 200)
        text = zipfile.ZipFile(io.BytesIO(await response.read())).read(
            "todos.csv").decode("utf-8")
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
        self.assertEqual(rows, [["序号", "待办", "负责人", "截止", "状态"]])

    async def test_reverse_cases(self):
        _seed(self.db, mid=MID, items=[_item("it_a", "联调排期")])
        cases = [
            ("/api/host/minutes/archive", 400, "invalid"),
            ("/api/host/minutes/archive?meeting_id=%20%20", 400, "invalid"),
            ("/api/host/minutes/archive?meeting_id=..%2Fx", 400, "invalid"),
            ("/api/host/minutes/archive?meeting_id=a%2Fb", 400, "invalid"),
            ("/api/host/minutes/archive?meeting_id=" + "x" * 201, 400, "invalid"),
            ("/api/host/minutes/archive?meeting_id=" + "z" * 64, 404, "not_found"),
            ("/api/host/minutes/archive?meeting_id=default", 400, "meeting_id_default"),
            ("/api/host/minutes/archive?meeting_id=%20default%20", 400,
             "meeting_id_default"),
        ]
        for path, status, code in cases:
            response = await self.client.get(path)
            self.assertEqual(response.status, status, path)
            payload = await response.json()
            self.assertEqual(payload["code"], code, path)

    async def test_shared_default_key_is_rejected(self):
        # #427：default 被线上 8278 场会共用，归档接口不能静默挑其中一场。
        _seed(self.db, mid="default", items=[_item("it_d", "别的会的待办")])
        for query in ("default", "%20default%20", "default%20"):
            response = await self.client.get(
                f"/api/host/minutes/archive?meeting_id={query}")
            self.assertEqual(response.status, 400, query)
            self.assertEqual(response.content_type, "application/json", query)
            payload = await response.json()
            self.assertEqual(payload["code"], "meeting_id_default", query)
            self.assertIn("meeting_id", payload["message"], query)
            # 定位不到一场会就不该有 zip 的响应头/包体。
            self.assertNotIn("X-Archive-Meeting-Id", response.headers, query)
            self.assertNotIn("X-Archive-Missing-Items", response.headers, query)
        # 语法层的空值仍归 invalid，同样不生成 zip。
        for query in ("", "%20%20"):
            response = await self.client.get(
                f"/api/host/minutes/archive?meeting_id={query}")
            self.assertEqual(response.status, 400, query)
            self.assertEqual(response.content_type, "application/json", query)
            self.assertEqual((await response.json())["code"], "invalid", query)

    async def test_each_meeting_serves_only_its_own_content(self):
        # 两场会各请求一次：包内 meta/README/minutes 只能是自己的（#427）。
        _seed(self.db, mid=MID, key=KEY, title="第一场会",
              markdown="# 第一场会\n\n## 结论（decision）\n- 只属于第一场\n")
        _seed(self.db, mid=MID2, key=KEY2, title="第二场会",
              markdown="# 第二场会\n\n## 结论（decision）\n- 只属于第二场\n")
        for mid, title, own, other in (
            (MID, "第一场会", "只属于第一场", "只属于第二场"),
            (MID2, "第二场会", "只属于第二场", "只属于第一场"),
        ):
            response = await self._get(mid)
            self.assertEqual(response.status, 200, mid)
            self.assertEqual(response.headers["X-Archive-Meeting-Id"], mid)
            zf = zipfile.ZipFile(io.BytesIO(await response.read()))
            meta = json.loads(zf.read("meta.json"))
            self.assertEqual(meta["meeting_id"], mid)
            self.assertEqual(meta["title"], title)
            minutes = zf.read("minutes.md").decode("utf-8")
            self.assertIn(own, minutes)
            self.assertNotIn(other, minutes)
            readme = zf.read("README.txt").decode("utf-8")
            self.assertIn(f"meeting_id: {mid}", readme)
            self.assertIn(title, readme)

    async def test_unauthorized_uses_existing_middleware(self):
        app = web.Application(middlewares=[control_auth_middleware])
        setup_archive_routes(app, db_path=str(self.db), decks_root=str(self.decks),
                             records_root=str(self.records), registry_root=str(self.meetings))
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        _seed(self.db, mid=MID, items=[_item("it_a", "联调排期")])
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "secret"}):
            response = await client.get(f"/api/host/minutes/archive?meeting_id={MID}")
            self.assertEqual(response.status, 401)
            self.assertEqual((await response.json())["code"], "unauthorized")
            response = await client.get(
                f"/api/host/minutes/archive?meeting_id={MID}",
                headers={"X-Control-Token": "secret"})
            self.assertEqual(response.status, 200)
            await response.read()

    async def test_malicious_deck_and_meeting_names_are_sanitized(self):
        _seed(self.db, mid=MID, title="../../evil", items=[_item("it_a", "联调排期")],
              plan_decks=[DECK])
        self._deck(title="../../etc/passwd")
        response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        names = _zip_names(body)
        for name in names:
            _safe_arcname(name)
        materials = [name for name in names if name.startswith("materials/")]
        self.assertEqual(len(materials), 2)
        self.assertFalse(any(".." in name or name.startswith("/") for name in materials))
        disposition = response.headers["Content-Disposition"]
        self.assertNotIn('filename="../', disposition)


    async def test_duplicate_and_long_material_names(self):
        _seed(self.db, mid=MID, items=[_item("it_a", "联调排期")],
              plan_decks=[DECK, DECK2])
        self._deck(deck=DECK, title="同名", pages=1)
        self._deck(deck=DECK2, title="同名", pages=1)
        response = await self._get(MID)
        names = _zip_names(await response.read())
        materials = sorted(name for name in names if name.startswith("materials/"))
        self.assertEqual(materials,
                         ["materials/同名-p01-2.jpg", "materials/同名-p01.jpg"])

        (self.decks / DECK / "meta.json").write_text(json.dumps(
            {"id": DECK, "title": "超长" * 200, "pages": 1}, ensure_ascii=False),
            encoding="utf-8")
        response = await self._get(MID)
        names = _zip_names(await response.read())
        material = next(name for name in names if name.startswith("materials/"))
        self.assertIn("-p01.jpg", material)
        self.assertLessEqual(len(material.encode("utf-8")), 200)

    async def test_large_recording_streams_through(self):
        self._seed_full()
        big = b"R" * (2 * 1024 * 1024)
        (self.records / f"{PID}.mp4").write_bytes(big)
        with mock.patch.object(archive_routes, "_render_pdf", side_effect=self._fake_pdf):
            response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(int(response.headers["Content-Length"]), len(body))
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            self.assertEqual(zf.read("recording.mp4"), big)
