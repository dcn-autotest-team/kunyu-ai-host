"""#190: branch-watch only enqueues; it never restarts the service itself."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from scripts import branch_watch
from scripts import restart_gate


LS_REMOTE = """\
abc\trefs/heads/main
def\trefs/heads/pr/ops-readiness
ghi\trefs/heads/pr/host-pages
"""


class BranchWatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.queue = self.root / "queue"
        self.state = self.root / "branches.json"

    def run_watch(self, dry_run=False):
        return branch_watch.watch(
            state=self.state, queue_dir=self.queue, dry_run=dry_run,
            run=lambda _cmd: SimpleNamespace(returncode=0, stdout=LS_REMOTE,
                                             stderr=""))

    def test_new_branches_are_queued_once_and_main_is_ignored(self):
        result = self.run_watch()
        self.assertEqual(result["new"], ["pr/host-pages", "pr/ops-readiness"])
        self.assertEqual(len(restart_gate.pending(queue_dir=self.queue)), 2)
        again = self.run_watch()
        self.assertEqual(again["new"], [])
        self.assertEqual(again["queued"], [])
        self.assertEqual(len(restart_gate.pending(queue_dir=self.queue)), 2)

    def test_dry_run_never_writes_queue_or_state(self):
        result = self.run_watch(dry_run=True)
        self.assertEqual(len(result["new"]), 2)
        self.assertFalse(self.queue.exists())
        self.assertFalse(self.state.exists())

    def test_ls_remote_failure_is_a_skip_not_a_crash(self):
        def run(_cmd):
            return SimpleNamespace(returncode=128, stdout="", stderr="fatal: no remote")

        with self.assertRaises(RuntimeError):
            branch_watch.watch(state=self.state, queue_dir=self.queue, run=run)


if __name__ == "__main__":
    unittest.main()
