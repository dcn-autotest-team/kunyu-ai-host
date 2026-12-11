"""Word 文稿能否复用 deck 的 LibreOffice 沙箱：现状判据 + 接线后的验收。

背景（2026-12-11 实测，证据 test-artifacts/product/word-20261211.log）：
生产 overlay `~/.local/share/kunyu-impress-7.3` 只含 Impress 模块（无
`program/swriter`、`libswlo.so`、`etc/libreoffice/registry/writer.xcd`）。
.doc/.docx 在 `--convert-to pdf:impress_pdf_Export` 下 soffice 退出 0 但不产 PDF，
`convert()` 抛「未生成 PDF，请检查演示文稿。」→ 上传接口 422。
把 libreoffice-writer 7.3.7 解包进 overlay 后同一命令 1.1s 出 1 页 PDF。

本模块不安装/不启动 LibreOffice：没有 bwrap 或没有完整 Office bundle 时 skip，
GitHub 层与无服务的 CI 不会因此变慢或失败。
"""
import io
import os
import platform
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import deck_routes

NO_PDF = "未生成 PDF，请检查演示文稿。"
WHITELIST = "请选择 PPT、PPTX 或 PDF。"

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""
RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""
DOCUMENT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:body><w:p><w:r><w:t>probe</w:t></w:r></w:p></w:body></w:document>"""


def minimal_docx_bytes():
    """Smallest well-formed OOXML wordprocessing document (zip, stdlib only)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", CONTENT_TYPES)
        archive.writestr("_rels/.rels", RELS)
        archive.writestr("word/document.xml", DOCUMENT)
    return buffer.getvalue()


def office_bundle():
    """The bundle `_run` would actually bind, or None when the sandbox is incomplete."""
    overlay = Path(os.getenv("KUNYU_IMPRESS_ROOT")
                   or (Path.home()/".local/share/kunyu-impress-7.3"))
    arch = platform.machine() + "-linux-gnu"
    entrypoints = [overlay/"usr/lib/libreoffice/program"/name for name in ("soffice", "soffice.bin")]
    complete = (all(p.is_file() and os.access(p, os.X_OK) for p in entrypoints)
                and (overlay/"etc/libreoffice").is_dir()
                and (overlay/"usr/lib"/arch).is_dir())
    bundle = overlay/"usr/lib/libreoffice" if complete else Path("/usr/lib/libreoffice")
    return bundle if (bundle/"program/soffice").is_file() else None


def writer_installed(bundle):
    # libswlo.so is the Writer module itself; program/swriter is only a wrapper.
    return bool(bundle) and (bundle/"program/libswlo.so").is_file()


BUNDLE = office_bundle()
SANDBOX = bool(shutil.which("bwrap")) and BUNDLE is not None


class WordUploadContract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)/"decks"
        app = web.Application()
        deck_routes.setup_deck_routes(app, lambda req: True, self.root)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def upload(self, name, payload):
        form = FormData()
        form.add_field("file", payload, filename=name,
                       content_type="application/octet-stream")
        return await self.client.post("/api/show/decks", data=form)

    async def test_word_upload_is_422_and_leaves_no_deck(self):
        # Before wiring, the whitelist rejects; after wiring, convert() rejects
        # without Writer. Both must surface 422 and publish nothing.
        for name in ("会议纪要.docx", "旧版协议.doc"):
            resp = await self.upload(name, minimal_docx_bytes())
            self.assertEqual(resp.status, 422)
            self.assertIn((await resp.json())["message"], (WHITELIST, NO_PDF))
        self.assertEqual(list(self.root.glob("*")), [])

    async def test_converter_no_pdf_maps_to_the_operator_422_message(self):
        # The 422 text operators see must stay the exact convert() message.
        with patch.object(deck_routes, "convert", AsyncMock(side_effect=ValueError(NO_PDF))):
            resp = await self.upload("可上屏.pdf", b"%PDF-1.4\n")
        self.assertEqual(resp.status, 422)
        self.assertEqual(await resp.json(), {"message": NO_PDF})
        self.assertEqual(list(self.root.glob("*")), [])


@unittest.skipUnless(SANDBOX, "no bwrap / no complete LibreOffice bundle on this host")
class WordSandboxReality(unittest.IsolatedAsyncioTestCase):
    def job_with(self, ext):
        job = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, job, True)
        (job/("input"+ext)).write_bytes(minimal_docx_bytes())
        return job

    async def test_docx_without_writer_reports_no_pdf_instead_of_crashing(self):
        if writer_installed(BUNDLE):
            self.skipTest("Writer module installed; covered by the conversion case")
        job = self.job_with(".docx")
        with self.assertRaises(ValueError) as caught:
            await deck_routes.convert(job, ".docx")
        message = str(caught.exception)
        if "沙箱" in message or "环境未就绪" in message:
            self.skipTest("sandbox unusable here: "+message)
        self.assertEqual(message, NO_PDF)
        self.assertFalse((job/"input.pdf").exists())

    async def test_docx_converts_after_writer_is_added_to_the_bundle(self):
        if not writer_installed(BUNDLE):
            self.skipTest("Writer module absent from the private overlay")
        job = self.job_with(".docx")
        images = await deck_routes.convert(job, ".docx")
        self.assertEqual([p.name for p in images], ["slide-1.jpg"])
        self.assertTrue((job/"input.pdf").is_file())
        self.assertTrue(all(p.is_file() and p.stat().st_size > 0 for p in images))


if __name__ == "__main__":
    unittest.main()
