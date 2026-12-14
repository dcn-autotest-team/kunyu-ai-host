"""#159 regression: KB 未建时必须把合并预检判成 NO-GO。

服务端 #159 起在“本场选了资料但索引不可用”时把 `status` 压成 NO-GO；CLI
对未升级的 8010 按同一规则重算。本组用例钉住两处口径与阻断集合，防止再次漂移。
"""
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from host.kb import pack_db
from host.kb.local_pack import LocalPackProvider
from scripts import preflight_kb as pk
from server.show_materials import index_blocks


def ready_row(**overrides):
    base = {"id": "kb", "label": "资料问答", "critical": False, "ok": True,
            "state": "ready", "detail": "资料索引可用"}
    base.update(overrides)
    return base


class MergeRules(unittest.TestCase):
    def test_kb_rows_outside_the_console_whitelist_block_go(self):
        for state in ("missing", "empty", "failed", "stale", "building", "changed",
                      "unbound", "unverified", "unavailable"):
            with self.subTest(state=state):
                self.assertTrue(pk.kb_blocking(ready_row(state=state, ok=False)))

    def test_unselected_disabled_private_do_not_block(self):
        for state in ("unselected", "disabled", "private"):
            with self.subTest(state=state):
                self.assertFalse(pk.kb_blocking(ready_row(state=state, ok=False)))

    def test_merge_is_go_only_when_critical_items_and_kb_pass(self):
        stage = {"id": "stage", "ok": True, "critical": True, "state": None}
        self.assertEqual(pk.merge_status([stage, ready_row()]), "GO")
        self.assertEqual(pk.merge_status([stage, ready_row(state="missing", ok=False)],
                                         ), "NO-GO")
        self.assertEqual(pk.merge_status([dict(stage, ok=False), ready_row()]), "NO-GO")
        # A server without the kb row cannot prove the index exists.
        self.assertEqual(pk.merge_status([stage]), "NO-GO")
        self.assertEqual(pk.merge_status([]), "NO-GO")


class StateMatrix(unittest.TestCase):
    """Same table as tests/test_show_kb_preflight.py, pinned to the raw status."""

    def test_states_match_probe_index_matrix(self):
        cases = [
            ({"ready": False}, "missing"),
            ({"ready": True, "chunk_count": 0}, "empty"),
            ({"ready": True, "chunk_count": 2, "has_text": False}, "empty"),
            ({"ready": True, "chunk_count": 2}, "ready"),
            ({"ready": "yes", "chunk_count": 2}, "missing"),
            ({"ready": True, "chunk_count": 2, "building": True}, "building"),
            ({"ready": False, "error": "boom", "failed": True}, "failed"),
            ({"ready": True, "chunk_count": 2, "error": "boom"}, "stale"),
        ]
        for status, expected in cases:
            with self.subTest(status=status):
                self.assertEqual(pk.state_from_status(status, "local"), expected)
        self.assertEqual(pk.state_from_status({"ready": True, "chunk_count": 0}, "remote"),
                         "unverified")

    def test_local_probe_uses_read_only_pack_and_never_creates_a_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "missing" / "meetings.db"
            provider = LocalPackProvider(db_path=db)
            self.assertEqual(pk.state_from_status(provider.probe_status("demo")), "missing")
            self.assertFalse(db.parent.exists())
            # Same fixture the server's own regression uses.
            pack_db.upsert_pack("demo", db_path=db, status="ready", chunk_count=0)
            self.assertEqual(pk.state_from_status(provider.probe_status("demo")), "empty")
            pack_db.upsert_pack("demo", db_path=db, status="ready", chunk_count=1)
            pack_db.save_chunks("demo", [{"chunk_id": "c1", "text": "生态大会 2026-12-05"}],
                                db_path=db)
            self.assertEqual(pk.state_from_status(provider.probe_status("demo")), "ready")


class LocalCli(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "meetings.db"

    def run_cli(self, *extra):
        with patch("builtins.print"):
            return pk.main(["--meeting-id", "demo", "--db", str(self.db), *extra])

    def test_missing_index_exits_2(self):
        self.assertEqual(self.run_cli(), 2)

    def test_ready_index_exits_0(self):
        pack_db.upsert_pack("demo", db_path=self.db, status="ready", chunk_count=1)
        pack_db.save_chunks("demo", [{"chunk_id": "c1", "text": "生态大会 2026-12-05"}],
                            db_path=self.db)
        self.assertEqual(self.run_cli(), 0)

    def test_empty_corpus_exits_2_even_when_ready_flag_is_true(self):
        pack_db.upsert_pack("demo", db_path=self.db, status="ready", chunk_count=0)
        self.assertEqual(self.run_cli(), 2)

    def test_json_payload_names_the_blocking_state(self):
        out = []
        with patch.object(pk, "_emit", lambda data, as_json: out.append(data)):
            pk.main(["--meeting-id", "demo", "--db", str(self.db)])
        self.assertEqual(out[0]["kb"]["state"], "missing")
        self.assertTrue(out[0]["blocking"])
        self.assertFalse(out[0]["ok"])


class _Handler(BaseHTTPRequestHandler):
    payload = {}

    def do_GET(self):
        body = json.dumps(self.payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RemoteCli(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%d" % self.server.server_port

    def serve(self, checks, status="GO"):
        _Handler.payload = {"code": 0, "data": {"status": status, "checks": checks}}

    def run_cli(self, *extra):
        with redirect_stdout(io.StringIO()):
            return pk.main(["--url", self.base, *extra])

    def test_kb_missing_turns_server_go_into_no_go(self):
        self.serve([{"id": "stage", "ok": True, "critical": True},
                    ready_row(state="missing", ok=False)])
        self.assertEqual(self.run_cli(), 2)
        data = pk.run_remote(self.base)
        self.assertEqual((data["server_status"], data["status"]), ("GO", "NO-GO"))

    def test_unselected_pack_still_go_and_ready_go(self):
        self.serve([{"id": "stage", "ok": True, "critical": True},
                    ready_row(state="unselected", ok=False)])
        self.assertEqual(self.run_cli(), 0)
        self.serve([{"id": "stage", "ok": True, "critical": True}, ready_row()])
        self.assertEqual(self.run_cli(), 0)

    def test_missing_kb_row_or_anonymous_private_state_fails_closed(self):
        self.serve([{"id": "stage", "ok": True, "critical": True}])
        self.assertEqual(self.run_cli(), 2)
        self.serve([{"id": "stage", "ok": True, "critical": True},
                    ready_row(state="private", ok=False)])
        self.assertEqual(self.run_cli(), 1)

    def test_stage_down_is_still_no_go(self):
        self.serve([{"id": "stage", "ok": False, "critical": True}, ready_row()],
                   status="NO-GO")
        self.assertEqual(self.run_cli(), 2)


class ServerStatusGate(unittest.TestCase):
    def test_blocking_set_matches_console_and_keeps_ordinary_meetings_go(self):
        for state in ("missing", "empty", "failed", "stale", "building",
                      "changed", "unverified", "unavailable"):
            self.assertTrue(index_blocks(state), state)
        for state in ("ready", "unselected", "disabled", "private", "unbound"):
            self.assertFalse(index_blocks(state), state)


if __name__ == "__main__":
    unittest.main()
