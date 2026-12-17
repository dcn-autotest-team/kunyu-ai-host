"""An incomplete private Impress overlay must not mask a working distro converter.

Exercise the production command builder through _run, with no customer input,
namespace changes or installation on the test machine.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock

from server import deck_routes as deck


class ConverterMounts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.job = Path(self.temp.name) / "job"
        self.job.mkdir()
        self.overlay = Path(self.temp.name) / "private"
        self.overlay.mkdir()

    def install_overlay(self):
        arch = deck._linux_arch()
        for path in ("etc/libreoffice", "usr/lib/libreoffice/program", "usr/lib/" + arch):
            (self.overlay / path).mkdir(parents=True)
        for name in ("soffice", "soffice.bin"):
            executable = self.overlay / "usr/lib/libreoffice/program" / name
            executable.touch()
            executable.chmod(0o755)

    async def command(self, program):
        stdout = AsyncMock(); stdout.read.return_value = b"ok"
        stderr = AsyncMock(); stderr.read.return_value = b""
        proc = AsyncMock()
        proc.stdout, proc.stderr, proc.returncode = stdout, stderr, 0
        with patch.dict(os.environ, KUNYU_IMPRESS_ROOT=str(self.overlay)), patch.object(
                deck.asyncio, "create_subprocess_exec", new_callable=AsyncMock, return_value=proc) as run:
            self.assertEqual(await deck._run(self.job, [program], 1), b"ok")
            args = list(run.await_args.args)
        # All supported cases must remain under the original isolation and caps.
        self.assertIn("--unshare-all", args)
        self.assertIn("--clearenv", args)
        self.assertIn("--as=2147483648", args)
        self.assertEqual(args[args.index("--cap-drop")+1], "ALL")
        self.assertEqual(args[-1], program)
        return args

    async def test_poppler_ignores_even_incomplete_impress_install(self):
        for program in ("pdfinfo", "pdftoppm"):
            with self.subTest(program=program):
                args = await self.command(program)
                self.assertFalse(any(a.startswith(str(self.overlay)) for a in args))
                self.assertNotIn("LD_LIBRARY_PATH", args)

    async def test_partial_overlay_does_not_mask_system_impress(self):
        # A package unpack interrupted before its config or deps is not usable.
        (self.overlay / "usr/lib/libreoffice").mkdir(parents=True)
        args = await self.command("/usr/lib/libreoffice/program/soffice")
        self.assertFalse(any(a.startswith(str(self.overlay)) for a in args))
        self.assertIn("/usr/lib/libreoffice", args)

    async def test_wrapper_without_executable_core_does_not_mask_system_impress(self):
        self.install_overlay()
        (self.overlay / "usr/lib/libreoffice/program/soffice.bin").unlink()
        args = await self.command("/usr/lib/libreoffice/program/soffice")
        self.assertFalse(any(a.startswith(str(self.overlay)) for a in args))
        self.assertIn("/usr/lib/libreoffice", args)

    async def test_complete_private_overlay_serves_only_impress(self):
        self.install_overlay()
        sw = await self.command("/usr/lib/libreoffice/program/soffice")
        self.assertIn(str(self.overlay / "usr/lib/libreoffice"), sw)
        self.assertIn("LD_LIBRARY_PATH", sw)
        self.assertNotIn("LD_LIBRARY_PATH", await self.command("pdftoppm"))

    async def test_phase_failure_is_useful_without_emitting_stderr_or_document_data(self):
        for program, phase, diagnostic, reason in (
            ("pdfinfo", "pdfinfo", b"bwrap: loopback: Failed to create NETLINK_ROUTE socket", "sandbox_namespace"),
            ("pdftoppm", "raster", b"bwrap: Can't stat source /some/path", "sandbox_mount"),
            ("/usr/lib/libreoffice/program/soffice", "impress", b"prlimit: failed to execute: No such file", "tool_missing"),
        ):
            with self.subTest(program=program):
                proc = AsyncMock()
                proc.returncode = 1
                proc.stdout.read.return_value = b""
                proc.stderr.read.side_effect = [diagnostic + b" leak-me-not-XYZ", b""]
                with patch.dict(os.environ, KUNYU_IMPRESS_ROOT=str(self.overlay / "missing")), patch.object(
                        deck.asyncio, "create_subprocess_exec", new_callable=AsyncMock, return_value=proc), self.assertLogs(
                        deck.logger, level="WARNING") as captured:
                    with self.assertRaisesRegex(ValueError, "服务器的文稿转换环境未就绪") as error:
                        await deck._run(self.job, [program], 1)
                self.assertEqual(len(captured.output), 1)
                self.assertIn("phase=" + phase + " reason=" + reason, captured.output[0])
                self.assertNotIn("leak-me-not", captured.output[0] + str(error.exception))

    def test_overlay_arch_matches_platform_uname_without_os_uname(self):
        """#440: 测试算架构与生产同源；桌面没有 os.uname 时也必须建出依赖目录。"""
        self.install_overlay()
        arch = deck._linux_arch()
        self.assertTrue((self.overlay / "usr/lib" / arch).is_dir(), arch)
        self.assertEqual(arch, (deck.platform.uname().machine or "unknown") + "-linux-gnu")
