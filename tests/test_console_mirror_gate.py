"""Console mirror gate fixture integrity: real default render + state health.

The perf fixture must fail when the first state poll succeeds and every later
poll returns 503, and must only pass after the real dual-wing renderer painted
the known state revision/caption update.
"""
import importlib.util
import os
import unittest
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("console_mirror_gate", ROOT / "scripts/console_mirror_gate.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)


class ConsoleMirrorGateFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        self.browser = await self.pw.chromium.launch(**opts)
        self.addAsyncCleanup(self.browser.close)

    async def run_fixture(self, **kwargs):
        fixture = gate.Fixture(active=True, seconds=1.0, browser=self.browser, **kwargs)
        await fixture.open()
        try:
            base = len(fixture.requests)
            metrics = await fixture.measure(base)
            return metrics, fixture.protocol_issues(), fixture.protocol_summary()
        finally:
            await fixture.context.close()

    async def test_first_200_then_503_fails_gate_protocol(self):
        metrics, issues, summary = await self.run_fixture(fault_after_first=True)
        self.assertGreater(metrics["requests"], 0)
        self.assertEqual(summary["state_ok"], 1)
        self.assertGreater(summary["state_failures"], 0)
        self.assertTrue(any("state poll failures" in issue for issue in issues), issues)
        self.assertTrue(any("known state update not projected" in issue for issue in issues), issues)

    async def test_real_renderer_and_known_update_pass_protocol(self):
        metrics, issues, summary = await self.run_fixture()
        self.assertEqual(issues, [])
        self.assertTrue(summary["renderer"]["ready"], summary["renderer"])
        self.assertEqual(summary["renderer"]["layer"], "assets")
        self.assertGreater(summary["renderer"]["pixels"], 0)
        self.assertGreater(summary["renderer"]["paints"], 0)
        self.assertTrue(summary["update_projected"], summary["projection"])
        self.assertEqual(summary["state_failures"], 0)
        self.assertGreater(summary["state_ok"], 0)
        self.assertGreater(metrics["requests"], 0)


if __name__ == "__main__":
    unittest.main()
