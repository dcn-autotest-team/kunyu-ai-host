"""彩排节目单前端接线的静态回归（2026-12-11）。

页面级验收在隔离实例 18135 做过（见 test-artifacts/product/PERSISTENCE-HISTORY-20261211.md）；
这里只锁住容易在后续重构中丢掉的四个契约点，避免必须每次都起浏览器：
1. 客户端模块先于 console-next 的主脚本加载；
2. 新 rundown 会写入本机 last-rundown 指针；
3. persist 只在 live 前（meetingWorkspaceKey 为空）写 rehearsal-plan，避免与
   /api/show/meeting-session 双写；
4. 启动时无 sessionStorage 草稿会用 last-rundown 调 GET，且 409 只提示不覆盖。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
CLIENT = WEB / "assets" / "js" / "rehearsal-plan-client.js"
CONSOLE = WEB / "console-next.html"


class RehearsalPlanWiringTest(unittest.TestCase):
    def setUp(self):
        self.client = CLIENT.read_text(encoding="utf-8")
        self.console = CONSOLE.read_text(encoding="utf-8")

    def test_client_module_loaded_before_console_boot(self):
        tag = "/assets/js/rehearsal-plan-client.js"
        self.assertIn(tag, self.console)
        self.assertLess(self.console.index(tag), self.console.index("const core=KunyuKickoffCore"))

    def test_client_contract_get_put_and_mirror(self):
        for needle in (
            "api/show/rehearsal-plan",
            "rundown_id",
            "meeting_key",
            "X-Control-Token",
            "kunyu.control.rehearsal-plan.",
            "kunyu.last-rundown.v1",
            "kunyu:rehearsal-plan-conflict",
            "keepalive",
        ):
            self.assertIn(needle, self.client, needle)
        # 409 只广播事件，不自动重试覆盖。
        self.assertIn("error.status === 409", self.client)
        self.assertNotIn("autoRetry", self.client)

    def test_new_rundown_is_remembered_locally(self):
        self.assertIn("window.KunyuRehearsalPlan?.remember?.(id)", self.console)

    def test_persist_saves_only_before_live_and_writes_local_mirror(self):
        persist = self.console.split("function persist(){", 1)[1].split("for(const id of ['copy'", 1)[0]
        self.assertIn("kunyu.demo.workspace.v1", persist)
        self.assertIn("rundownId&&!meetingWorkspaceKey", persist)
        self.assertIn("KunyuRehearsalPlan.save(rundownId", persist)

    def test_boot_uses_last_rundown_for_server_restore(self):
        boot = self.console.split("const handoffRequest=params.get('agenda')==='loaded'", 1)[1].split("const panelParam=", 1)[0]
        self.assertIn("lastRundown", boot)
        self.assertIn("const boot=", boot)
        self.assertIn("KunyuRehearsalPlan.load(boot", boot)
        self.assertIn("serverRestore:true", boot)
        self.assertIn("kunyu:rehearsal-plan-conflict", boot)


@unittest.skipUnless(shutil.which("node"), "the offline rehearsal-plan client suite needs Node")
class RehearsalPlanClientScriptTest(unittest.TestCase):
    """rehearsal-plan-client.js 单飞/冲突索引/广播作用域/失败保留（#911）。"""

    def test_rehearsal_plan_client_suite(self):
        root = Path(__file__).resolve().parents[1]
        subprocess.run(
            ["node", "--test", str(root / "tests" / "rehearsal_plan_client.test.cjs")],
            check=True, cwd=root,
        )


if __name__ == "__main__":
    unittest.main()
