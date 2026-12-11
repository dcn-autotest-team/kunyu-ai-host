"""Exercise the real director stage-entry policy in an isolated JavaScript VM."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node required for the stage-entry policy")
class StageEntryVisibility(unittest.TestCase):
    def test_zero_size_does_not_veto_connect_or_reconnect(self):
        doc = Path(__file__).resolve().parents[1] / "web" / "console-next.html"
        source = doc.read_text(encoding="utf-8")
        start = source.index("function directorStageEntry(")
        end = source.index("function mountRehearsal(", start)
        program = """
const assert = require('node:assert/strict');
const vm = require('node:vm');
const context = {rundownProblem: false, endingMeeting: false, rehearsalSafe: () => false};
vm.createContext(context);
vm.runInContext(process.argv[1], context);
const decide = context.directorStageEntry;
const owner = {connected: true, writable: true};
const stage = {online: true, stale: false, page: 'index.html',
               viewport: {visible: true, width: 1920, height: 1080}};
const ongoing = {desired: 'connected', conn: 'connected', video: {presented: false}};
function flags(st, stage, avatar = ongoing) {
  const result = decide(st, {stage, avatar});
  return [result.open, result.prepare, result.reconnect];
}
assert.deepEqual(flags(owner, stage), [false, false, true]);
assert.deepEqual(flags(owner, {...stage, viewport: {...stage.viewport, visible: false}}),
  [true, false, false]);
// 舞台尺寸为 0 只是布局事实，不否决连接/重连（2026-12-11 用户要求）。
assert.deepEqual(flags(owner, {...stage, viewport: {...stage.viewport, width: 0}}),
  [false, false, true]);
assert.deepEqual(flags(owner, {...stage, viewport: {...stage.viewport, height: 0}}),
  [false, false, true]);
assert.deepEqual(flags(owner, {...stage, viewport: {...stage.viewport, width: 0, height: 0}},
  {desired: 'disconnected', conn: 'disconnected'}), [false, true, false]);
assert.deepEqual(flags(owner, {...stage, viewport: {...stage.viewport, visible: false}},
  {desired: 'disconnected', conn: 'disconnected'}), [true, true, false]);
assert.deepEqual(flags(owner, {...stage, page: 'host.html'}), [true, false, false]);
assert.deepEqual(flags({...owner, writable: false}, stage), [false, false, false]);
assert.deepEqual(flags(owner, stage, {...ongoing, video: {presented: true}}),
  [false, false, false]);
"""
        subprocess.run(["node", "-e", program, source[start:end]], check=True, timeout=5)
