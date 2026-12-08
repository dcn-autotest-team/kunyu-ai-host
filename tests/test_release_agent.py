"""发布代理纯逻辑单元测试（不联网、不动生产 git、不起服务）。"""
import json
import logging
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import release_agent as ra


class VersionBumpTest(unittest.TestCase):
    def test_feature_bumps_minor(self):
        self.assertEqual(ra.bump_version("v0.2.0", ["feat(web): console"]), "v0.3.0")

    def test_fix_bumps_patch(self):
        self.assertEqual(ra.bump_version("v0.2.0", ["fix(asr): timeout"]), "v0.2.1")

    def test_docs_only_is_patch(self):
        self.assertEqual(ra.bump_version("v0.2.0", ["chore: docs"]), "v0.2.1")

    def test_breaking_bumps_major(self):
        self.assertEqual(ra.bump_version("v0.2.0", ["feat(api)!: drop v0"]), "v1.0.0")
        self.assertEqual(
            ra.bump_version("v0.2.0", ["feat(api): x"], ["body\n\nBREAKING CHANGE: yep"]),
            "v1.0.0")

    def test_no_commits_returns_none(self):
        self.assertIsNone(ra.bump_version("v0.2.0", []))

    def test_non_conventional_commit_is_patch(self):
        self.assertEqual(ra.bump_version("v0.2.0", ["random subject"]), "v0.2.1")

    def test_parse_semver(self):
        self.assertEqual(ra.parse_semver("v1.2.3"), (1, 2, 3))
        self.assertEqual(ra.parse_semver("0.2.0"), (0, 2, 0))
        self.assertIsNone(ra.parse_semver("nightly"))


class CommitClassifyTest(unittest.TestCase):
    def test_types(self):
        cases = {
            "feat(web): x": "feat",
            "fix: y": "fix",
            "perf(tts): z": "perf",
            "test(gates): w": "test",
            "Merge branch 'main'": "other",
            "": "other",
        }
        for subject, kind in cases.items():
            self.assertEqual(ra.classify_commit(subject), kind, subject)

    def test_breaking_marker(self):
        self.assertTrue(ra.is_breaking("feat(api)!: drop v0"))
        self.assertFalse(ra.is_breaking("feat(api): add v0"))


class BranchFilterTest(unittest.TestCase):
    def test_blacklist_patterns(self):
        for name in ("release-v0.1.0-main", "deploy-150-20261205", "pre-merge-x",
                     "sync-150-main", "product/v1-hardening", "wip-foo", "backup-x"):
            self.assertTrue(ra.is_blocked_branch(name), name)
        for name in ("pr/console-s1", "feature/foo", "chore/cleanup"):
            self.assertFalse(ra.is_blocked_branch(name), name)

    def test_extra_blacklist_from_env(self):
        self.assertTrue(ra.is_blocked_branch("experiment/x", "experiment/*"))
        self.assertFalse(ra.is_blocked_branch("experiment/y", "other/*"))


class ManagedPathTest(unittest.TestCase):
    def test_managed_surfaces(self):
        self.assertTrue(ra.touches_managed(["tts/omnitts.py"]))
        self.assertTrue(ra.touches_managed(["host/kb/answer.py"]))
        self.assertTrue(ra.touches_managed(["server/host_routes.py"]))
        self.assertTrue(ra.touches_managed(["deploy/docker/render/musetalk_api.py"]))
        self.assertFalse(ra.touches_managed(["web/host.html", "docs/x.md"]))
        self.assertFalse(ra.touches_managed([]))


class SystemdReleaseConfigTest(unittest.TestCase):
    def test_release_service_uses_current_agent_baseline(self):
        service = (REPO_ROOT / "deploy/systemd/kunyu-release-agent.service").read_text()
        active = (line for line in service.splitlines() if line.strip().startswith("Environment="))
        self.assertFalse(
            any("KUNYU_RELEASE_BASELINE=" in line for line in active),
            "The tracked systemd unit must inherit the release agent baseline; "
            "use a site-specific drop-in for intentional overrides.",
        )


class WindowTest(unittest.TestCase):
    def test_parse_hhmm(self):
        self.assertEqual(ra.parse_hhmm("22:00"), 1320)
        self.assertEqual(ra.parse_hhmm("9:05"), 545)
        with self.assertRaises(ValueError):
            ra.parse_hhmm("25:00")

    def test_window_boundary(self):
        day = datetime(2026, 12, 7, tzinfo=timezone(timedelta(hours=8)))
        self.assertFalse(ra.in_release_window(day.replace(hour=21, minute=59)))
        self.assertTrue(ra.in_release_window(day.replace(hour=22, minute=0)))
        self.assertTrue(ra.in_release_window(day.replace(hour=23, minute=59)))

    def test_quiet_period(self):
        now = datetime(2026, 12, 7, 22, 0, tzinfo=timezone(timedelta(hours=8)))
        self.assertFalse(ra.quiet_enough(now, (now - timedelta(minutes=44)).timestamp(), 45))
        self.assertTrue(ra.quiet_enough(now, (now - timedelta(minutes=45)).timestamp(), 45))


class MeetingStateTest(unittest.TestCase):
    def test_meeting_active_variants(self):
        self.assertFalse(ra.meeting_active(None))
        self.assertFalse(ra.meeting_active({"data": {"running": False, "brain": None}}))
        # 空闲时 meeting_id 也可能是 "default"（历史残留），不能当会议中。
        self.assertFalse(ra.meeting_active(
            {"data": {"running": False, "meeting_id": "default",
                      "brain": {"state": "closed"}}}))
        self.assertTrue(ra.meeting_active({"data": {"running": True}}))
        self.assertTrue(ra.meeting_active({"data": {"brain": {"state": "discussing"}}}))
        self.assertTrue(ra.meeting_active({"data": {"brain": {"state": "closing"}}}))


class ReleaseSafetyRecheckTest(unittest.TestCase):
    IDLE = {"code": 0, "data": {"running": False, "brain": None}}

    def run_release(self, statuses, hold_after_gates=False):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            report = SimpleNamespace(data={}, finish=Mock())
            def verify():
                if hold_after_gates:
                    (state / "HOLD").touch()
                return True
            agent = SimpleNamespace(
                release_reason=lambda: None, report=report, dry_run=False,
                integ=SimpleNamespace(out=lambda *args: "fix(av): repair stage"),
                _last_tag=lambda: "v0.2.0",
                gates=SimpleNamespace(release_verify=Mock(side_effect=verify)),
                _deploy=Mock(),
            )
            with (patch.object(ra, "STATE_DIR", state),
                  patch.object(ra, "host_status", side_effect=statuses),
                  patch.object(ra, "git", return_value=SimpleNamespace(stdout="")),
                  patch.object(ra, "git_out", return_value="test-head")):
                ra.Agent.maybe_release(agent)
            return agent

    def test_unreachable_before_gates_never_reaches_release(self):
        agent = self.run_release([None, self.IDLE])
        agent.gates.release_verify.assert_not_called()
        agent._deploy.assert_not_called()

    def test_unreachable_or_malformed_after_gates_does_not_deploy(self):
        for status in (None, {"code": 1, "data": {}}, {"code": 0, "data": {}}):
            with self.subTest(status=status):
                agent = self.run_release([self.IDLE, status])
                agent.gates.release_verify.assert_called_once()
                agent._deploy.assert_not_called()

    def test_hold_added_during_gates_does_not_deploy(self):
        agent = self.run_release([self.IDLE, self.IDLE], hold_after_gates=True)
        agent.gates.release_verify.assert_called_once()
        agent._deploy.assert_not_called()

    def test_verified_idle_still_allows_deploy(self):
        self.run_release([self.IDLE, self.IDLE])._deploy.assert_called_once()


class GateOutcomeTest(unittest.TestCase):
    def test_failing_modules_are_deduped(self):
        text = (
            "FAIL: test_a (tests.test_remote_m150.PrefetchTest)\n"
            "FAIL: test_b (tests.test_remote_m150.FetchLoopTest)\n"
            "ERROR: test_c (tests.kb.test_prefetch.KBTest)\n"
            "FAIL: bare_line_without_module\n"
        )
        self.assertEqual(ra.failing_test_modules(text),
                         ["tests.kb.test_prefetch", "tests.test_remote_m150"])

    def test_pass_and_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            ts = "t1"
            (out / f"{ts}.json").write_text(json.dumps({"status": "PASS", "failures": []}),
                                            encoding="utf-8")
            self.assertEqual(ra.gate_outcome(out, ts, 0)[0], "PASS")
            (out / f"{ts}.json").write_text(
                json.dumps({"status": "FAIL", "failures": [{"check": "x"}]}), encoding="utf-8")
            status, note = ra.gate_outcome(out, ts, 1)
            self.assertEqual(status, "FAIL")
            self.assertIn("failures=1", note)

    def test_missing_json_is_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ra.gate_outcome(Path(tmp), "nope", 1)[0], "FAIL")

    def test_dry_run_log_is_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "dry.log"
            log.write_text("self-check PASS\nDRY RUN: OK\n", encoding="utf-8")
            status, note = ra.gate_outcome(Path(tmp), "dry", 0, log)
            self.assertEqual(status, "PASS")
            self.assertIn("dry-run", note)

    def test_dry_run_failed_log_is_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "dry.log"
            log.write_text("DRY RUN: FAILED\n", encoding="utf-8")
            self.assertEqual(ra.gate_outcome(Path(tmp), "dry", 2, log)[0], "FAIL")


class CacheClipTest(unittest.TestCase):
    def test_remove_miss_clip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            keep = root / "clips" / "avatar" / "k1"
            drop = root / "clips" / "avatar" / "k2"
            for directory, text in ((keep, "开场白"), (drop, "联调验收定在周三。")):
                directory.mkdir(parents=True)
                (directory / "meta.json").write_text(
                    json.dumps({"text": text}, ensure_ascii=False), encoding="utf-8")
            removed = ra._remove_miss_clips(root, "联调验收定在周三")
            self.assertEqual(removed, 1)
            self.assertTrue(keep.is_dir())
            self.assertFalse(drop.exists())


class NotesTest(unittest.TestCase):
    def test_notes_have_required_sections(self):
        md = ra.render_release_notes(
            version="v0.3.0", date="2026-12-07", base="tests/baseline/20261206_m01",
            head="a" * 40,
            prs=[{"ref": "pr/console", "sha": "b" * 40, "gate": "PASS"}],
            commits=[("1234567", "feat(web): console"), ("89abcde", "fix(asr): fallback")],
            evidence=[{"name": "dry-run", "status": "PASS",
                       "artifact": "tests/baseline/gates/x.GATE.md"}],
            config={"avatar_id": "tpl_stage_man_illustrated", "REF_FILE": "zh_meet_m01",
                    "tts": "omnitts", "llm_model": "qwen4-35b"},
            previous_version="v0.2.0")
        for needle in ("v0.3.0", "本版变更", "新功能", "修复", "发布前验证",
                       "systemctl restart kunyu-app", "v0.2.0", "tpl_stage_man_illustrated"):
            self.assertIn(needle, md)

    def test_slugify(self):
        self.assertEqual(ra.slugify("chore/cleanup-stale-20261205"),
                         "chore-cleanup-stale-20261205")
        self.assertEqual(ra.slugify("///"), "run")
        self.assertLessEqual(len(ra.slugify("x" * 200)), 48)


class ReportTest(unittest.TestCase):
    def test_report_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = ra.STATE_DIR
            ra.STATE_DIR = Path(tmp)
            try:
                report = ra.Report("20261207_220000")
                report.gate("dry-run", "PASS", "a.GATE.md")
                report.finish("OK", "no release", "before window")
                out = report.write()
                data = json.loads((out / "report.json").read_text(encoding="utf-8"))
                self.assertEqual(data["result"], "OK")
                self.assertEqual(data["gates"][0]["name"], "dry-run")
                latest = (Path(tmp) / "latest.md").read_text(encoding="utf-8")
                self.assertIn("dry-run", latest)
            finally:
                ra.STATE_DIR = old


class IntegrationGitTest(unittest.TestCase):
    """在临时仓库里验证“扫描 → 合并”的 git 机制（不跑门禁）。"""

    def _git(self, repo: Path, *args: str) -> str:
        p = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                           text=True, check=True)
        return p.stdout.strip()

    def test_scan_and_merge_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            state = Path(tmp) / "state"
            repo.mkdir()
            self._git(repo, "init", "-b", "main")
            self._git(repo, "config", "user.name", "test")
            self._git(repo, "config", "user.email", "test@example.com")
            (repo / "README.md").write_text("base\n", encoding="utf-8")
            self._git(repo, "add", "README.md")
            self._git(repo, "commit", "-m", "chore: base")
            self._git(repo, "checkout", "-b", "feature/x")
            (repo / "feature.txt").write_text("feature\n", encoding="utf-8")
            self._git(repo, "add", "feature.txt")
            self._git(repo, "commit", "-m", "feat: new feature")
            self._git(repo, "checkout", "main")
            self._git(repo, "remote", "add", "backup", str(repo))

            saved = (ra.ROOT, ra.STATE_DIR, ra.BRANCH, ra.INTEGRATION_BRANCH, ra.REMOTE)
            ra.ROOT, ra.STATE_DIR = repo, state
            ra.BRANCH, ra.INTEGRATION_BRANCH, ra.REMOTE = (
                "main", "release/integration", "backup")
            try:
                integ = ra.Integration(logging.getLogger("test-release-agent"))
                integ.ensure()
                integ.sync_from_main()
                # 被其它 worktree checkout 的本地分支视为活跃工作，不进队列。
                wt = Path(tmp) / "wt"
                self._git(repo, "worktree", "add", str(wt), "feature/x")
                try:
                    refs0 = [c["ref"] for c in integ.scan()[0]]
                    self.assertNotIn("feature/x", refs0)
                finally:
                    self._git(repo, "worktree", "remove", "--force", str(wt))
                candidates, skipped = integ.scan()
                refs = [c["ref"] for c in candidates]
                self.assertIn("feature/x", refs)
                cand = next(c for c in candidates if c["ref"] == "feature/x")
                ok, note, changed = integ.merge_candidate(cand)
                self.assertTrue(ok, note)
                self.assertIn("feature.txt", changed)
                self.assertEqual(integ.out("log", "-1", "--format=%s"),
                                 "merge(pr): feature/x")
                self.assertEqual(
                    integ.git("merge-base", "--is-ancestor", cand["sha"], "HEAD").returncode, 0)
                # 已合入的分支不应再次出现在队列里
                refs2 = [c["ref"] for c in integ.scan()[0]]
                self.assertNotIn("feature/x", refs2)
            finally:
                ra.ROOT, ra.STATE_DIR, ra.BRANCH, ra.INTEGRATION_BRANCH, ra.REMOTE = saved


if __name__ == "__main__":
    unittest.main()
