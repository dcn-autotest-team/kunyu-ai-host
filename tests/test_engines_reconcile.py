"""#193 regression: container restart policy is corrected, start is explicit."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts import engines_reconcile as rec


class FakeDocker:
    def __init__(self, states, missing=()):
        self.states = states
        self.missing = set(missing)
        self.calls = []

    def __call__(self, cmd):
        self.calls.append(cmd[1])
        args = cmd[1:]
        if args[0] == "inspect":
            name = args[-1]
            if name in self.missing:
                return SimpleNamespace(returncode=1, stdout="", stderr="No such object")
            state = self.states[name]
            return SimpleNamespace(returncode=0,
                                   stdout=f"{state['status']} {state['policy']}\n",
                                   stderr="")
        if args[0] in ("update", "start"):
            name = args[-1]
            if args[0] == "update":
                self.states[name]["policy"] = "unless-stopped"
                self.states[name]["status"] = "running"
            else:
                self.states[name]["status"] = "running"
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(cmd)


class ReconcileTest(unittest.TestCase):
    def test_check_reports_two_gaps_without_mutating(self):
        states = {"prod-asr": {"status": "running", "policy": "no"},
                  "prod-tts": {"status": "exited", "policy": "no"}}
        docker = FakeDocker(states)
        data = rec.reconcile(containers=["prod-asr", "prod-tts"], run=docker)
        self.assertFalse(data["ok"] is False, data)  # check mode has no errors
        # prod-asr: policy gap; prod-tts: policy gap + not running = 3 actions.
        self.assertEqual(len(data["actions"]), 3)
        self.assertEqual(states["prod-asr"]["policy"], "no")
        self.assertNotIn("update", docker.calls)
        self.assertNotIn("start", docker.calls)

    def test_apply_fixes_policy_and_starts_container(self):
        states = {"prod-asr": {"status": "running", "policy": "no"},
                  "prod-tts": {"status": "exited", "policy": "always"}}
        docker = FakeDocker(states)
        data = rec.reconcile(apply=True, containers=["prod-asr", "prod-tts"], run=docker)
        self.assertTrue(data["ok"])
        self.assertEqual(states["prod-asr"]["policy"], "unless-stopped")
        self.assertEqual(states["prod-tts"]["status"], "running")
        self.assertIn("update", docker.calls)
        self.assertIn("start", docker.calls)
        self.assertTrue(any("restart policy" in a for a in data["actions"]))

    def test_missing_container_is_an_error_not_a_start(self):
        docker = FakeDocker({}, missing={"kunyu-render"})
        data = rec.reconcile(apply=True, containers=["kunyu-render"], run=docker)
        self.assertFalse(data["ok"])
        self.assertIn("容器不存在", data["errors"][0])
        self.assertNotIn("start", docker.calls)

    def test_retired_llm_container_is_never_started(self):
        docker = FakeDocker({"llm35b": {"status": "exited", "policy": "no"}})
        data = rec.reconcile(apply=True, containers=["llm35b"], run=docker)
        self.assertFalse(data["ok"])
        self.assertIn("旧容器", data["errors"][0])
        self.assertEqual(docker.calls, [])

    def test_defaults_target_the_live_llm_container(self):
        self.assertEqual(set(rec.DEFAULT_CONTAINERS),
                         {"prod-asr", "prod-tts", "kunyu-qwen4-prod"})
        self.assertNotIn("llm35b", rec.DEFAULT_CONTAINERS)

    def test_probe_errors_are_propagated(self):
        docker = FakeDocker({"prod-asr": {"status": "running", "policy": "unless-stopped"}})
        with patch("host.engine_health.probe_engines",
                   return_value={"ok": False, "errors": ["tts"]}):
            data = rec.reconcile(containers=["prod-asr"], run=docker, probe=True)
        self.assertFalse(data["ok"])
        self.assertIn("engine tts unreachable", data["errors"])


if __name__ == "__main__":
    unittest.main()
