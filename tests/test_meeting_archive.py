"""#340 会议归档包：一包下载 + README 缺件语义 + 文件名安全。

全部用临时 SQLite / 临时文稿/录屏目录与 aiohttp TestServer；不连 150、
不读生产库。真实库拷贝的验收在报告里单独给出。
"""
import asyncio
import csv
import io
import json
import os
import shutil
import subprocess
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

# #426：客户可见文本（README.txt / meta.json）不得出现的内部字样。
FORBIDDEN_INTERNAL = ("ffprobe", "ffmpeg", "pandoc", "pdflatex", "xelatex", "wkhtmltopdf",
                      "weasyprint", "/usr/share", "plan_json", "program_json")
MINIMAL_PDF = (b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
               b"trailer\n<< /Root 1 0 R >>\n%%EOF\n")
CAPABILITY = ("/usr/bin/pandoc", "pdflatex", "/usr/bin/pdflatex")

from utils.recording import (
    RECORDING_MIN_BYTES, probe_mp4, recording_problem,
)


def _box(kind, payload):
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def _full_box(kind, version, body, pad=0):
    return _box(kind, bytes([version, 0, 0, 0]) + body + b"\0" * pad)


def _mp4(duration=30.0, streams=("video", "audio"), pad=64 * 1024,
         fragmented=False):
    """合成 MP4：ftyp + moov(mvhd + trak/hdlr) + [moof] + mdat(pad)。

    默认时长 30s、音视频流各一、65 KiB 数据，超过字节下限（#478）。
    """
    ftyp = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42isom")
    mvhd = _full_box(
        b"mvhd", 0,
        (0).to_bytes(4, "big") * 2 + (1000).to_bytes(4, "big")
        + int(round(duration * 1000)).to_bytes(4, "big"), pad=12)
    handler = {"video": b"vide", "audio": b"soun"}
    traks = b"".join(
        _box(b"trak", _box(b"mdia", _full_box(
            b"hdlr", 0, b"\0\0\0\0" + handler[stream] + b"\0" * 12, pad=8)))
        for stream in streams)
    moov = _box(b"moov", mvhd + traks)
    moof = _box(b"moof", b"\0" * 8) if fragmented else b""
    return ftyp + moov + moof + _box(b"mdat", b"\0" * pad)


def _empty_shell():
    """线上 262B 样例的等价物：ftyp/free/mdat/moov 头，0 秒、无流。"""
    ftyp = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42isom")
    free = _box(b"free", b"")
    mdat = _box(b"mdat", b"")
    mvhd = _full_box(b"mvhd", 0, (0).to_bytes(4, "big") * 2
                     + (1000).to_bytes(4, "big") + (0).to_bytes(4, "big"), pad=186)
    raw = ftyp + free + mdat + _box(b"moov", mvhd)
    assert len(raw) == 262, len(raw)
    return raw


def _video_probe(cmd):
    data = {"streams": [{"nb_read_frames": "4"}], "format": {"duration": "30.97"}}
    return subprocess.CompletedProcess(cmd, 0, json.dumps(data))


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
        # 工具链能力由用例显式控制；默认「无 PDF 引擎」（#426）。
        capability_patch = mock.patch.object(archive_routes, "pdf_capability",
                                             return_value=None)
        capability_patch.start()
        self.addCleanup(capability_patch.stop)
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

    def _record(self, pid=PID, payload=None):
        (self.records / f"{pid}.mp4").write_bytes(
            _mp4() if payload is None else payload)

    def _fake_run(self, record=None, returncode=0, stderr=""):
        """subprocess.run 桩：成功时把最小合法 PDF 写进 `-o` 目标。"""
        def run(cmd, **kwargs):
            if cmd[0] == "ffprobe":
                return _video_probe(cmd)
            if record is not None:
                record.append(list(cmd))
            out = cmd[cmd.index("-o") + 1] if "-o" in cmd else None
            if out and returncode == 0:
                Path(out).write_bytes(MINIMAL_PDF)
            return subprocess.CompletedProcess(cmd, returncode, "", stderr)
        return run

    def _forbid(self, *texts):
        for text in texts:
            for word in FORBIDDEN_INTERNAL:
                self.assertNotIn(word, text, f"客户可见文本泄漏内部字样 {word!r}")

    async def _get(self, mid):
        return await self.client.get(f"/api/host/minutes/archive?meeting_id={mid}")

    async def test_full_package_contents_and_headers(self):
        self._seed_full()
        with mock.patch.object(archive_routes, "pdf_capability",
                               return_value=CAPABILITY), \
                mock.patch.object(archive_routes.subprocess, "run",
                                  new=self._fake_run()):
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
        source = self.records / f"{PID}.mp4"
        self.assertEqual(zf.read("recording.mp4"), source.read_bytes())
        self.assertIn(f"30.97 秒 · {source.stat().st_size:,} bytes",
                      zf.read("README.txt").decode())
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

    async def test_engine_missing_omits_pdf_and_stays_customer_facing(self):
        _seed(self.db, mid=MID, title="缺件会", items=[_item("it_a", "联调排期")])
        response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        # 只有 materials/ 与 recording.mp4 是真缺件；PDF 是能力不支持，不计。
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "2")
        zf = zipfile.ZipFile(io.BytesIO(body))
        names = zf.namelist()
        self.assertNotIn("minutes.pdf", names)
        self.assertNotIn("recording.mp4", names)
        readme = zf.read("README.txt").decode("utf-8")
        meta_raw = zf.read("meta.json").decode("utf-8")
        self.assertNotIn("minutes.pdf", [i["path"] for i in json.loads(meta_raw)["manifest"]])
        self.assertEqual(readme.count("[缺失]"), 2)
        self.assertEqual(readme.count("[缺失]"),
                         int(response.headers["X-Archive-Missing-Items"]))
        self.assertIn("Markdown 格式的会议纪要", readme)
        self.assertIn("[缺失] materials/", readme)
        self.assertIn("本场未附演示文稿", readme)
        self.assertIn("[缺失] recording.mp4", readme)
        self.assertIn("[存在] meta.json", readme)
        self.assertIn("[存在] minutes.md", readme)
        self.assertIn("[存在] todos.csv", readme)
        self._forbid(readme, meta_raw, str(dict(response.headers)))

    async def test_render_failure_is_customer_facing_and_only_logged(self):
        _seed(self.db, mid=MID, title="渲染失败会")
        calls = []
        stderr = ("pandoc: pdflatex not found. Please select a different "
                  "--pdf-engine or install pdflatex -- see also "
                  "/usr/share/doc/pandoc/README.Debian")
        with mock.patch.object(archive_routes, "pdf_capability",
                               return_value=CAPABILITY), \
                mock.patch.object(archive_routes.subprocess, "run",
                                  new=self._fake_run(calls, returncode=1,
                                                     stderr=stderr)), \
                mock.patch.object(archive_routes, "logger") as log:
            response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        # 引擎在、渲染失败：这是「本应存在但缺失」，计一项。
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "3")
        zf = zipfile.ZipFile(io.BytesIO(body))
        names = zf.namelist()
        self.assertNotIn("minutes.pdf", names)
        readme = zf.read("README.txt").decode("utf-8")
        meta_raw = zf.read("meta.json").decode("utf-8")
        self.assertIn("[缺失] minutes.pdf", readme)
        self.assertIn("PDF 版纪要本次未能生成", readme)
        self._forbid(readme, meta_raw, str(dict(response.headers)))
        self.assertEqual(calls[0][-1], "--pdf-engine=pdflatex")
        self.assertTrue(log.warning.called)
        args = log.warning.call_args.args
        self.assertIn("archive_pdf_render_failed", args[0])
        self.assertEqual(args[1], MID[:8])         # 请求标识
        self.assertIn("pdflatex not found", args[2])  # 内部原因只在日志

    async def test_engine_present_renders_minutes_pdf(self):
        self._seed_full()
        calls = []
        with mock.patch.object(archive_routes, "pdf_capability",
                               return_value=CAPABILITY), \
                mock.patch.object(archive_routes.subprocess, "run",
                                  new=self._fake_run(calls)):
            response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "0")
        zf = zipfile.ZipFile(io.BytesIO(body))
        self.assertIn("minutes.pdf", zf.namelist())
        self.assertEqual(zf.read("minutes.pdf"), MINIMAL_PDF)
        self.assertIn("--pdf-engine=pdflatex", calls[0])
        entry = next(i for i in json.loads(zf.read("meta.json"))["manifest"]
                     if i["path"] == "minutes.pdf")
        self.assertEqual(entry["status"], "present")
        self.assertEqual(entry["bytes"], len(MINIMAL_PDF))

    async def test_probe_reenables_pdf_after_engine_install(self):
        # 不是写死「永不出 PDF」：同一场会，探测结果变「有」就产出 PDF。
        _seed(self.db, mid=MID, title="自动恢复会")
        first = await self._get(MID)
        self.assertNotIn("minutes.pdf", _zip_names(await first.read()))
        with mock.patch.object(archive_routes, "pdf_capability",
                               return_value=CAPABILITY), \
                mock.patch.object(archive_routes.subprocess, "run",
                                  new=self._fake_run()):
            second = await self._get(MID)
        self.assertEqual(second.status, 200)
        self.assertIn("minutes.pdf", _zip_names(await second.read()))

    async def test_chromium_engine_goes_html_then_print(self):
        self._seed_full()
        calls = []

        def run(cmd, **kwargs):
            if cmd[0] == "ffprobe":
                return _video_probe(cmd)
            calls.append(list(cmd))
            if "html5" in cmd:
                Path(cmd[cmd.index("-o") + 1]).write_text("<html></html>",
                                                          encoding="utf-8")
            else:
                target = next(arg for arg in cmd if arg.startswith("--print-to-pdf="))
                Path(target.split("=", 1)[1]).write_bytes(MINIMAL_PDF)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(
                archive_routes, "pdf_capability",
                return_value=("/usr/bin/pandoc", "chromium", "/usr/bin/chromium")), \
                mock.patch.object(archive_routes.subprocess, "run", new=run):
            response = await self._get(MID)
        self.assertEqual(response.status, 200)
        self.assertIn("minutes.pdf", _zip_names(await response.read()))
        self.assertIn("html5", calls[0])
        self.assertTrue(any(arg.startswith("--print-to-pdf=") for arg in calls[1]))

    async def test_no_minutes_is_200_not_404(self):
        _seed(self.db, mid=MID, title="只有会议记录", write_doc=False)
        response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        names = _zip_names(body)
        self.assertNotIn("minutes.md", names)
        self.assertNotIn("todos.csv", names)
        self.assertNotIn("minutes.pdf", names)  # 没有纪要就不谈 PDF（#426）
        self.assertIn("meta.json", names)
        readme = zipfile.ZipFile(io.BytesIO(body)).read("README.txt").decode("utf-8")
        self.assertIn("[缺失] minutes.md", readme)
        self.assertIn("本场尚未生成会议纪要", readme)
        self.assertIn("[缺失] todos.csv", readme)
        self.assertIn("[缺失] recording.mp4", readme)
        self._forbid(readme, zipfile.ZipFile(io.BytesIO(body)).read("meta.json").decode("utf-8"))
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
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "4")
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

    async def _check_recording(self, present, note):
        source = self.records / f"{PID}.mp4"
        original = source.read_bytes()
        response = await self._get(MID)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "0" if present else "1")
        with zipfile.ZipFile(io.BytesIO(await response.read())) as zf:
            self.assertIsNone(zf.testzip())
            self.assertTrue({"minutes.md", "todos.csv", "materials/方案 _ 介绍-p01.jpg"}
                            .issubset(zf.namelist()))
            self.assertEqual("recording.mp4" in zf.namelist(), present)
            readme = zf.read("README.txt").decode()
            meta = zf.read("meta.json").decode()
            self._forbid(readme, meta, str(dict(response.headers)))
            line = next(s for s in readme.splitlines() if "recording.mp4" in s)
            entry = next(i for i in json.loads(meta)["manifest"] if i["path"] == "recording.mp4")
            self.assertIn(note, line)
            self.assertEqual(entry["status"], "present" if present else "missing")
            if present:
                self.assertIn("[存在]", line)
                self.assertIn(f"{len(original):,} bytes", line)
                self.assertEqual(entry["bytes"], len(original))
                self.assertEqual(zf.read("recording.mp4"), original)
            else:
                self.assertIn("[缺失]", line)
                self.assertIn(entry["reason"], line)
                self.assertIsNone(entry["bytes"])
        self.assertEqual(source.read_bytes(), original)
        return line

    async def test_recording_probe_is_bounded_and_failure_does_not_mean_zero_seconds(self):
        self._seed_full()
        for outcome in (FileNotFoundError("/usr/share/ffprobe"), subprocess.TimeoutExpired("ffprobe", 5),
                        subprocess.CompletedProcess([], 0, b"bad-json"),
                        subprocess.CompletedProcess([], 0, b"{}")):
            with self.subTest(outcome=outcome), mock.patch.object(
                    archive_routes.subprocess, "run", side_effect=[outcome]) as run:
                await self._check_recording(False, "本次无法核验录屏")
                run.assert_called_once()
                cmd = run.call_args.args[0]
                self.assertIsInstance(cmd, list)
                self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "file")
                self.assertIn("-read_intervals", cmd)
                self.assertFalse(run.call_args.kwargs.get("shell"))
                self.assertLessEqual(run.call_args.kwargs["timeout"], 5)

    async def test_decoded_frame_not_duration_or_file_size_decides(self):
        self._seed_full()
        for stream, duration, present, note in (
            (None, "0", False, "录制未产生有效内容（0 秒）"),
            (None, "8", False, "没有视频画面"),
            (None, "N/A", False, "没有视频画面"),
            ({"duration": "12"}, "12", False, "未能读取有效画面"),
            ({"nb_read_frames": "1"}, "0", True, "8 bytes"),
            ({"nb_read_frames": "1", "duration": "0.04"}, "N/A", True, "0.04 秒"),
        ):
            data = {"streams": [stream] if stream else [], "format": {"duration": duration}}
            with self.subTest(data=data), mock.patch.object(
                    archive_routes.subprocess, "run",
                    side_effect=[subprocess.CompletedProcess([], 0, json.dumps(data)),
                                 subprocess.CompletedProcess([], 0, b"# no frames\n")]):
                line = await self._check_recording(present, note)
                if duration == "N/A":
                    self.assertNotIn("（0 秒）", line)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "需要本地媒体工具")
    async def test_real_mp4_shell_audio_only_corrupt_and_one_frame(self):
        self._seed_full()
        await self._check_recording(False, "未能读取")  # 未伪造探测结果的 fake-mp4
        for source, duration, expected, message in (
            ("color=s=32x32:r=25", "0", False, "没有视频画面"),
            ("anullsrc=r=8000:cl=mono", "1", False, "没有视频画面"),
            ("color=s=32x32:r=25", "0.04", True, "0.04 秒"),
        ):
            with self.subTest(source=source, duration=duration):
                await asyncio.to_thread(
                    subprocess.run, ["ffmpeg", "-nostdin", "-v", "error", "-y",
                                     "-f", "lavfi", "-i", source, "-t", duration,
                                     "-c:v", "mpeg4", "-c:a", "aac", str(self.records / f"{PID}.mp4")],
                    check=True, timeout=10)
                await self._check_recording(expected, message)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "需要本地媒体工具")
    async def test_copy_trim_near_gop_end_keeps_decodable_video(self):
        self._seed_full()
        source = self.records / "long-gop.mp4"
        output = self.records / f"{PID}.mp4"
        await asyncio.to_thread(
            subprocess.run,
            ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
             "testsrc2=size=320x180:rate=25:duration=4.2", "-c:v", "libx264",
             "-x264-params", "keyint=125:min-keyint=125:scenecut=0:bframes=5", str(source)],
            check=True, timeout=10)
        await asyncio.to_thread(
            subprocess.run,
            ["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", "3.66", "-i", str(source),
             "-c", "copy", str(output)],
            check=True, timeout=10)
        for interval, has_frame in ((["-read_intervals", "%+#4"], False), ([], True)):
            result = await asyncio.to_thread(
                subprocess.run,
                ["ffprobe", "-v", "error", "-select_streams", "V:0", *interval,
                 "-count_frames", "-show_entries", "stream=nb_read_frames", "-of", "json",
                 str(output)],
                capture_output=True, check=True, timeout=10)
            stream, = json.loads(result.stdout)["streams"]
            self.assertEqual(int(stream.get("nb_read_frames", "0")) > 0, has_frame)
        await self._check_recording(True, "秒")

    async def test_large_recording_streams_through(self):
        self._seed_full()
        big = _mp4(pad=2 * 1024 * 1024)
        (self.records / f"{PID}.mp4").write_bytes(big)
        with mock.patch.object(archive_routes, "pdf_capability",
                               return_value=CAPABILITY), \
                mock.patch.object(archive_routes.subprocess, "run",
                                  new=self._fake_run()):
            response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(int(response.headers["Content-Length"]), len(body))
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            self.assertEqual(zf.read("recording.mp4"), big)

    async def _broken_recording_archive(self, payload, code):
        """种子齐全 + 指定坏录屏 → 断言「缺件 + 客户向原因 + 细节只进日志」。

        主闸（#482）无法核验时结构闸（#478）才兜底；这里模拟工具缺失/超时。
        """
        self._seed_full()
        self._record(payload=payload)
        with mock.patch.object(
                archive_routes, "_probe_recording",
                return_value=(None, archive_routes._RECORDING_UNAVAILABLE)), \
                mock.patch.object(archive_routes, "logger") as log:
            response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "1")
        names = _zip_names(body)
        self.assertNotIn("recording.mp4", names)
        zf = zipfile.ZipFile(io.BytesIO(body))
        readme = zf.read("README.txt").decode("utf-8")
        meta_raw = zf.read("meta.json").decode("utf-8")
        entry = next(item for item in json.loads(meta_raw)["manifest"]
                     if item["path"] == "recording.mp4")
        self.assertEqual(entry["status"], "missing")
        self.assertIsNone(entry["bytes"])
        self.assertEqual(entry["reason"], "本场录屏未正常生成")
        line = next(text for text in readme.splitlines()
                    if text.startswith("[缺失] recording.mp4"))
        self.assertIn(entry["reason"], line)
        self.assertEqual(readme.count("[缺失]"),
                         int(response.headers["X-Archive-Missing-Items"]))
        self._forbid(readme, meta_raw, str(dict(response.headers)))
        self.assertTrue(log.warning.called)
        args = log.warning.call_args.args
        self.assertEqual(
            args[0],
            "[ARCHIVE] archive_recording_invalid meeting_id=%s code=%s detail=%s")
        self.assertEqual(args[1], MID[:8])
        self.assertEqual(args[2], code)
        return args[3]

    async def test_zero_duration_recording_is_missing(self):
        detail = await self._broken_recording_archive(_mp4(duration=0),
                                                      "zero_duration")
        self.assertIn("duration=0.000000s", detail)

    async def test_no_stream_recording_is_missing(self):
        detail = await self._broken_recording_archive(_mp4(streams=()),
                                                      "no_stream")
        self.assertIn("no video/audio", detail)

    async def test_unparseable_small_recording_is_missing(self):
        payload = b"\x89PNG\r\n\x1a\n" + b"\0" * 1024  # 结构不可解析且 < 64 KiB
        self.assertLess(len(payload), RECORDING_MIN_BYTES)
        detail = await self._broken_recording_archive(payload, "too_small")
        self.assertIn(str(len(payload)), detail)

    async def test_short_valid_recording_is_packaged(self):
        # 1.5s、单流、约 1 KiB：结构能解析时字节下限不参与，照常进包。
        payload = _mp4(duration=1.5, streams=("video",), pad=1024)
        self.assertLess(len(payload), RECORDING_MIN_BYTES)
        self._seed_full()
        self._record(payload=payload)
        with mock.patch.object(archive_routes, "_probe_recording",
                               return_value=(1.5, "")):
            response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "0")
        zf = zipfile.ZipFile(io.BytesIO(body))
        self.assertIn("recording.mp4", zf.namelist())
        self.assertEqual(zf.read("recording.mp4"), payload)
        entry = next(item for item in json.loads(zf.read("meta.json"))["manifest"]
                     if item["path"] == "recording.mp4")
        self.assertEqual(entry["status"], "present")
        self.assertEqual(entry["bytes"], len(payload))

    async def test_decodable_zero_duration_passes_main_gate(self):
        # #482 口径：mvhd 时长=0 但能解出帧的剪辑仍是有效录制，主闸通过即放行，
        # 结构闸不得把它改成缺件。
        payload = _mp4(duration=0, streams=("video",), pad=RECORDING_MIN_BYTES)
        self._seed_full()
        self._record(payload=payload)
        with mock.patch.object(archive_routes, "_probe_recording",
                               return_value=(0.0, "")):
            response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "0")
        zf = zipfile.ZipFile(io.BytesIO(body))
        self.assertIn("recording.mp4", zf.namelist())
        self.assertEqual(zf.read("recording.mp4"), payload)
        entry = next(item for item in json.loads(zf.read("meta.json"))["manifest"]
                     if item["path"] == "recording.mp4")
        self.assertEqual(entry["status"], "present")
        self.assertEqual(entry["bytes"], len(payload))
        self.assertIn("0 秒 ·", zf.read("README.txt").decode("utf-8"))

    async def test_absent_recording_file_is_missing(self):
        self._seed_full()
        (self.records / f"{PID}.mp4").unlink()
        response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "1")
        self.assertNotIn("recording.mp4", _zip_names(body))
        zf = zipfile.ZipFile(io.BytesIO(body))
        readme = zf.read("README.txt").decode("utf-8")
        meta_raw = zf.read("meta.json").decode("utf-8")
        self.assertIn("[缺失] recording.mp4", readme)
        self.assertIn("录屏未完成、失败或已被清理", readme)
        entry = next(item for item in json.loads(meta_raw)["manifest"]
                     if item["path"] == "recording.mp4")
        self.assertEqual(entry["status"], "missing")
        self.assertEqual(readme.count("[缺失]"),
                         int(response.headers["X-Archive-Missing-Items"]))
        self._forbid(readme, meta_raw)

    async def test_valid_recording_is_packaged_with_size(self):
        self._seed_full()
        with mock.patch.object(archive_routes, "_probe_recording",
                               return_value=(30.0, "")):
            response = await self._get(MID)
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Archive-Missing-Items"], "0")
        zf = zipfile.ZipFile(io.BytesIO(body))
        self.assertIn("recording.mp4", zf.namelist())
        size = (self.records / f"{PID}.mp4").stat().st_size
        self.assertEqual(len(zf.read("recording.mp4")), size)
        entry = next(item for item in json.loads(zf.read("meta.json"))["manifest"]
                     if item["path"] == "recording.mp4")
        self.assertEqual(entry["status"], "present")
        self.assertEqual(entry["bytes"], size)
        line = next(text for text in zf.read("README.txt").decode("utf-8").splitlines()
                    if text.startswith("[存在] recording.mp4"))
        self.assertIn(f"{size:,} bytes", line)


class RecordingValidityTest(unittest.TestCase):
    """#478：打包前的录屏有效性判据（纯 stdlib，ffprobe 只是可选补充）。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="archive-478-")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def _write(self, name, payload):
        path = self.dir / name
        path.write_bytes(payload)
        return path

    def _problem(self, payload):
        return recording_problem(self._write("rec.mp4", payload))

    def test_zero_duration_is_invalid(self):
        self.assertEqual(self._problem(_mp4(duration=0))[0], "zero_duration")
        # 线上 262B 壳文件结构可解析但没有任何 trak：no_stream，同样是缺件。
        self.assertEqual(self._problem(_empty_shell())[0], "no_stream")

    def test_no_streams_is_invalid(self):
        (code, detail) = self._problem(_mp4(streams=()))
        self.assertEqual(code, "no_stream")
        self.assertIn("no video/audio", detail)

    def test_short_valid_recording_passes_without_byte_floor(self):
        payload = _mp4(duration=1.5, streams=("video",), pad=1024)
        self.assertLess(len(payload), RECORDING_MIN_BYTES)
        self.assertIsNone(self._problem(payload))

    def test_unparseable_small_file_is_invalid(self):
        payload = b"\x89PNG\r\n\x1a\n" + b"\0" * 1024
        (code, detail) = self._problem(payload)
        self.assertEqual(code, "too_small")
        self.assertIn(str(len(payload)), detail)
        self.assertIn(str(RECORDING_MIN_BYTES), detail)
        # 结构不可解析时字节下限先于 ffprobe：即便 ffprobe 说有效也判缺件。
        out = json.dumps({"format": {"duration": "1.5"},
                          "streams": [{"codec_type": "video"}]})
        proc = subprocess.CompletedProcess([], 0, out, "")
        with mock.patch("utils.recording.shutil.which",
                        return_value="/usr/bin/ffprobe"), \
                mock.patch("utils.recording.subprocess.run", return_value=proc):
            self.assertEqual(self._problem(payload)[0], "too_small")

    def test_good_recording_passes(self):
        self.assertIsNone(self._problem(_mp4()))
        self.assertIsNone(self._problem(_mp4(streams=("video",))))

    def test_missing_file_is_unreadable(self):
        self.assertEqual(recording_problem(self.dir / "nope.mp4")[0], "unreadable")

    def test_truncated_without_moov_is_invalid(self):
        raw = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42isom")
        raw += _box(b"mdat", b"\0" * (RECORDING_MIN_BYTES + 1024))
        self.assertEqual(self._problem(raw)[0], "no_moov")

    def test_fragmented_zero_mvhd_is_not_rejected_on_duration(self):
        self.assertIsNone(self._problem(
            _mp4(duration=0, fragmented=True)))

    def test_unknown_container_falls_back_without_ffprobe(self):
        raw = b"\x89PNG\r\n\x1a\n" + b"\0" * (RECORDING_MIN_BYTES + 1024)
        with mock.patch("utils.recording.shutil.which", return_value=None):
            self.assertEqual(self._problem(raw)[0], "unknown_container")

    def test_unknown_container_uses_ffprobe_when_available(self):
        raw = b"\x89PNG\r\n\x1a\n" + b"\0" * (RECORDING_MIN_BYTES + 1024)
        out = json.dumps({"format": {"duration": "3.2"},
                          "streams": [{"codec_type": "video"}]})
        proc = subprocess.CompletedProcess([], 0, out, "")
        with mock.patch("utils.recording.shutil.which",
                        return_value="/usr/bin/ffprobe"), \
                mock.patch("utils.recording.subprocess.run", return_value=proc):
            self.assertIsNone(self._problem(raw))
        proc = subprocess.CompletedProcess([], 1, "", "ffprobe: invalid data")
        with mock.patch("utils.recording.shutil.which",
                        return_value="/usr/bin/ffprobe"), \
                mock.patch("utils.recording.subprocess.run",
                           return_value=proc):
            self.assertEqual(self._problem(raw)[0], "unknown_container")

    def test_ffprobe_crash_does_not_raise(self):
        raw = b"\x89PNG\r\n\x1a\n" + b"\0" * (RECORDING_MIN_BYTES + 1024)
        with mock.patch("utils.recording.shutil.which",
                        return_value="/usr/bin/ffprobe"), \
                mock.patch("utils.recording.subprocess.run",
                           side_effect=OSError("missing")):
            self.assertEqual(self._problem(raw)[0], "unknown_container")

    def test_probe_reports_duration_and_streams(self):
        info = probe_mp4(self._write("probe.mp4", _mp4(duration=30.97)))
        self.assertEqual(info["duration"], 30.97)
        self.assertEqual(info["streams"], {"video", "audio"})
        self.assertFalse(info["fragmented"])
        self.assertIsNone(probe_mp4(self._write("x.bin", b"not an mp4")))


class RecordingProbeTest(unittest.TestCase):
    def test_two_passes_share_one_deadline_and_check_one_frame(self):
        prefix = subprocess.CompletedProcess(
            [], 0, b'{"streams":[{}],"format":{"duration":"0.52"}}')
        frame = subprocess.CompletedProcess(
            [], 0, b"#format: frame checksums\n0, 0, 0, 1, 16, " + b"b" * 32 + b"\n")
        diagnostic = subprocess.CompletedProcess([], 0, b"# header\n  some diagnostic text\n")
        unavailable = (None, "本次无法核验录屏，已跳过，请稍后重试")
        for clock, fallback, expected, count in (
            ([10, 10, 14.25], frame, (0.52, ""), 2),
            ([10, 10, 14.25], diagnostic, unavailable, 2),
            ([10, 10, 15], frame, unavailable, 1),
            ([10, 10, 14.25], FileNotFoundError("ffmpeg"), unavailable, 2),
            ([10, 10, 14.25], subprocess.TimeoutExpired("ffmpeg", 0.75), unavailable, 2),
        ):
            with self.subTest(clock=clock, fallback=fallback), \
                    mock.patch.object(archive_routes, "time") as local_clock, \
                    mock.patch.object(archive_routes.subprocess, "run",
                                      side_effect=[prefix, fallback]) as run:
                local_clock.monotonic.side_effect = clock
                self.assertEqual(archive_routes._probe_recording(Path("sample.mp4")), expected)
                self.assertEqual(run.call_count, count)
                self.assertEqual(run.call_args_list[0].kwargs["timeout"], 5)
                if count == 2:
                    args = run.call_args_list[1].args[0]
                    kwargs = run.call_args_list[1].kwargs
                    self.assertEqual(args[0], "ffmpeg")
                    self.assertEqual(args[args.index("-protocol_whitelist") + 1], "file")
                    self.assertEqual(args[args.index("-frames:v") + 1], "1")
                    self.assertTrue(all(args[i + 1] == "1" for i, a in enumerate(args)
                                        if a in ("-threads", "-filter_threads")))
                    self.assertFalse(kwargs.get("shell"))
                    self.assertEqual(kwargs["timeout"], 0.75)


class PdfCapabilityTest(unittest.TestCase):
    """#426：只有 pandoc 不算能力；有 pandoc + 任一引擎才算。"""

    def _probe(self, table):
        with mock.patch.object(archive_routes.shutil, "which",
                               new=lambda name: table.get(name)):
            return archive_routes.pdf_capability()

    def test_nothing_installed(self):
        self.assertIsNone(self._probe({}))

    def test_pandoc_without_engine_is_not_enough(self):
        self.assertIsNone(self._probe({"pandoc": "/usr/bin/pandoc"}))

    def test_pandoc_plus_each_engine_family(self):
        for engine in archive_routes._PDF_ENGINES + archive_routes._CHROMIUM_ENGINES:
            with self.subTest(engine=engine):
                table = {"pandoc": "/usr/bin/pandoc", engine: f"/usr/bin/{engine}"}
                self.assertEqual(self._probe(table),
                                 ("/usr/bin/pandoc", engine, f"/usr/bin/{engine}"))

    def test_engine_without_pandoc_is_not_enough(self):
        self.assertIsNone(self._probe({"pdflatex": "/usr/bin/pdflatex",
                                       "chromium": "/usr/bin/chromium"}))
