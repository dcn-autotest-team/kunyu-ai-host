"""分享链接注册表（#323）：签发登记 / 列表 / 撤销 / 访问统计 / 到期预设。

覆盖：
- GET /api/host/minutes/share：签发即登记（只存 sha256，不存明文），
  expires_days 预设 1/7（上限 7 天），缺省仍是 24h，非法值 400；
- GET /api/host/minutes/share/list：本场链接的创建/到期/访问/最近访问/状态；
- POST /api/host/minutes/share/revoke：撤销后公开页与单场媒体都 410，
  重复撤销幂等（保留第一次 revoked_at），跨会议/未知 id 404；
- GET /api/public/minutes/{token}：成功 200 才计数 +1 并更新 last_visit_at；
  撤销/过期/未知/无纪要不计数；未登记的老链接“未撤销、首次成功访问补登记”；
- 并发：同一 token 20 次并发访问计数精确；撤销与访问并发只可能出现
  “先访问（200，计数 1）后被撤销”或“先撤销（410，计数 0）”；
- 注册表损坏/不可读时管理接口与公开访问显式 503，不静默空表。
"""
import asyncio
import hashlib
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.minutes.store import connect, init_db
from server import host_routes, share_registry, share_token
from server.auth_middleware import control_auth_middleware

MEET_A = "meet-shareA-0001"
MEET_B = "meet-shareB-0002"
MEET_EMPTY = "meet-emptyC-0003"
SHARE_KEY = "unit-test-share-key-323"
CONTROL_KEY = "unit-test-control-key-323"
BASE = "https://meet.example.com"


def _iso(ms: int) -> str:
    from datetime import datetime, timezone
    return (datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
            .isoformat(timespec="seconds").replace("+00:00", "Z"))


def _env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in (
        "KUNYU_CONTROL_TOKEN", "EVENT_CONTROL_TOKEN",
        "KUNYU_MINUTES_SHARE_KEY", "KUNYU_MINUTES_SHARE_TTL_SEC",
        "KUNYU_PUBLIC_BASE_URL", "KUNYU_SHARE_REGISTRY_DB",
        "MEETING_DB", "HOST_MINUTES_DIR",
    )}
    env.update(extra)
    return env


def _seed(db, meeting_key, meeting_id, title, markdown):
    conn = connect(db)
    try:
        conn.execute(
            "INSERT INTO meetings (meeting_key, meeting_id, title, status, "
            "started_at, ended_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (meeting_key, meeting_id, title, "closed",
             "2026-12-14T09:00:00", "2026-12-14T09:30:00",
             "2026-12-14T09:30:00"),
        )
        conn.execute(
            "INSERT INTO minutes_docs (meeting_key, doc_json, markdown, md_name, "
            "generated_at) VALUES (?,?,?,?,?)",
            (meeting_key, json.dumps({"meeting_id": meeting_id}), markdown,
             f"{meeting_key}.md", "2026-12-14T09:35:00"),
        )
    finally:
        conn.close()


def _token_of(share_url: str) -> str:
    return share_url.rsplit("?t=", 1)[-1]


class ShareRegistryUnitTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="share-reg-")
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "share_links.db"
        self._env = mock.patch.dict(os.environ, _env(
            KUNYU_SHARE_REGISTRY_DB=str(self.path)), clear=True)
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_register_is_idempotent_and_never_stores_plaintext(self):
        token = "v1.payload.tag-value"
        first = share_registry.register(token, MEET_A, 1234567890123,
                                        created_by="token-header")
        second = share_registry.register(token, MEET_A, 1234567890123,
                                         created_by="token-header")
        self.assertEqual(first["share_id"], second["share_id"])
        self.assertEqual(second["visits"], 0)
        self.assertEqual(first["token_hash"],
                         hashlib.sha256(token.encode("utf-8")).hexdigest())
        self.assertNotIn(token.encode("utf-8"), self.path.read_bytes())

    def test_visit_increments_and_revoke_is_idempotent(self):
        token = "v1.visit.payload"
        row = share_registry.register(token, MEET_A, 4102444800000)
        share_id = row["share_id"]
        for expected in (1, 2, 3):
            visit = share_registry.record_visit(token, MEET_A, 4102444800000)
            self.assertTrue(visit["allowed"])
            self.assertEqual(visit["record"]["visits"], expected)
        first = share_registry.revoke(share_id, MEET_A)
        self.assertTrue(first["revoked_now"])
        second = share_registry.revoke(share_id, MEET_A)
        self.assertFalse(second["revoked_now"])
        self.assertTrue(second["already_revoked"])
        self.assertEqual(first["record"]["revoked_at_ms"],
                         second["record"]["revoked_at_ms"])
        denied = share_registry.record_visit(token, MEET_A, 4102444800000)
        self.assertFalse(denied["allowed"])
        self.assertTrue(denied["revoked"])
        self.assertEqual(denied["record"]["visits"], 3)

    def test_unknown_token_is_not_revoked_and_adopts_on_visit(self):
        self.assertFalse(share_registry.is_revoked("v1.unknown.payload"))
        visit = share_registry.record_visit(
            "v1.unknown.payload", MEET_B, 4102444800000)
        self.assertTrue(visit["allowed"])
        self.assertEqual(visit["record"]["origin"], "adopted")
        self.assertEqual(visit["record"]["visits"], 1)

    def test_registry_default_path_follows_meeting_db(self):
        self._env.stop()
        try:
            meeting_db = Path(self._tmp.name) / "custom" / "meetings.db"
            with mock.patch.dict(os.environ, _env(
                    MEETING_DB=str(meeting_db)), clear=True):
                self.assertEqual(share_registry.db_path(),
                                 meeting_db.parent / "share_links.db")
        finally:
            self._env.start()


class ShareManagerRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="share-manager-")
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.db = base / "meetings.db"
        init_db(self.db)
        self.registry_path = base / "share_links.db"
        _seed(self.db, "sess-share-a", MEET_A, "客户 A 会议",
              "# A 纪要\n\n客户 A 的正文")
        _seed(self.db, "sess-share-b", MEET_B, "客户 B 会议",
              "# B 纪要\n\n客户 B 的正文")
        self.meetings_root = base / "meetings"
        self.meetings_root.mkdir()
        patcher = mock.patch.object(host_routes, "MEETINGS_ROOT",
                                    self.meetings_root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self._env = mock.patch.dict(os.environ, _env(
            MEETING_DB=str(self.db),
            KUNYU_SHARE_REGISTRY_DB=str(self.registry_path),
            KUNYU_MINUTES_SHARE_KEY=SHARE_KEY,
            KUNYU_CONTROL_TOKEN=CONTROL_KEY,
            KUNYU_PUBLIC_BASE_URL=BASE,
        ), clear=True)
        self._env.start()
        self.addCleanup(self._env.stop)
        self.app = web.Application(middlewares=[control_auth_middleware])
        host_routes.setup_host_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    # ── helpers ───────────────────────────────────────────────────────
    async def _issue(self, meeting_id=MEET_A, expires_days=None):
        query = f"?meeting_id={meeting_id}"
        if expires_days is not None:
            query += f"&expires_days={quote(str(expires_days), safe='')}"
        return await self.client.get(
            "/api/host/minutes/share" + query,
            headers={"X-Control-Token": CONTROL_KEY})

    async def _list(self, meeting_id=MEET_A):
        return await self.client.get(
            f"/api/host/minutes/share/list?meeting_id={meeting_id}",
            headers={"X-Control-Token": CONTROL_KEY})

    async def _revoke(self, meeting_id, share_id):
        return await self.client.post(
            "/api/host/minutes/share/revoke",
            json={"meeting_id": meeting_id, "id": share_id},
            headers={"X-Control-Token": CONTROL_KEY})

    async def _public(self, token, suffix=""):
        return await self.client.get(
            f"/api/public/minutes/{token}{suffix}")

    async def _items(self, meeting_id=MEET_A):
        resp = await self._list(meeting_id)
        self.assertEqual(resp.status, 200)
        return (await resp.json())["data"]["items"]

    # ── 主链路 ───────────────────────────────────────────────────────
    async def test_issue_list_visit_revoke_deny_flow(self):
        issued = await self._issue(MEET_A)
        self.assertEqual(issued.status, 200, await issued.text())
        data = (await issued.json())["data"]
        token = _token_of(data["share_url"])
        self.assertTrue(data["share_url"].startswith(
            BASE + "/after-meeting.html?t=v1."))
        self.assertRegex(data["id"], r"^[0-9a-f]{16}$")

        items = await self._items()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["id"], data["id"])
        self.assertEqual(item["meeting_id"], MEET_A)
        self.assertEqual(item["visits"], 0)
        self.assertEqual(item["status"], "active")
        self.assertEqual(item["created_by"], "token-header")
        self.assertEqual(item["origin"], "issued")
        self.assertEqual(item["expires_at"], data["expires_at"])
        self.assertIsNone(item["last_visit_at"])
        self.assertIsNone(item["revoked_at"])
        self.assertNotIn("token_hash", json.dumps(item))
        self.assertNotIn(token, json.dumps(item))

        first = await self._public(token)
        self.assertEqual(first.status, 200, await first.text())
        items = await self._items()
        self.assertEqual(items[0]["visits"], 1)
        self.assertIsNotNone(items[0]["last_visit_at"])

        revoked = await self._revoke(MEET_A, data["id"])
        self.assertEqual(revoked.status, 200, await revoked.text())
        revoked_data = (await revoked.json())["data"]
        self.assertFalse(revoked_data["already_revoked"])
        self.assertTrue(revoked_data["revoked_at"].endswith("Z"))

        items = await self._items()
        self.assertEqual(items[0]["status"], "revoked")
        self.assertEqual(items[0]["visits"], 1)
        self.assertEqual(items[0]["revoked_at"], revoked_data["revoked_at"])

        denied = await self._public(token)
        self.assertEqual(denied.status, 410)
        denied_body = await denied.json()
        self.assertIs(denied_body["ok"], False)
        self.assertEqual(denied_body["code"], "share_revoked")
        self.assertEqual(denied_body["message"],
                         "链接已失效，请联系主持人重新获取")
        self.assertNotIn("markdown", denied_body)

        # 单场媒体共用同一撤销状态：录屏地址也不能再拿到内容。
        media = await self._public(token, "/recording")
        self.assertEqual(media.status, 410)
        self.assertEqual((await media.json())["code"], "share_revoked")

        # 落盘证据：只存 sha256，明文 token 不出现。
        conn = sqlite3.connect(self.registry_path)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT * FROM share_links WHERE share_id=?",
                (data["id"],)).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["token_hash"],
                         hashlib.sha256(token.encode("utf-8")).hexdigest())
        self.assertEqual(row["visits"], 1)
        self.assertIsNotNone(row["revoked_at_ms"])
        blob = b"".join(
            path.read_bytes()
            for path in self.registry_path.parent.glob("share_links.db*")
            if path.is_file())
        self.assertNotIn(token.encode("utf-8"), blob)

    async def test_revoke_idempotent_and_scoped(self):
        first = await self._issue(MEET_A, expires_days=1)
        self.assertEqual(first.status, 200)
        first_data = (await first.json())["data"]
        second = await self._issue(MEET_A, expires_days=7)
        self.assertEqual(second.status, 200)
        second_data = (await second.json())["data"]
        self.assertNotEqual(first_data["id"], second_data["id"])

        one = await self._revoke(MEET_A, first_data["id"])
        self.assertEqual(one.status, 200)
        revoked_at = (await one.json())["data"]["revoked_at"]
        two = await self._revoke(MEET_A, first_data["id"])
        self.assertEqual(two.status, 200)
        two_data = (await two.json())["data"]
        self.assertTrue(two_data["already_revoked"])
        self.assertEqual(two_data["revoked_at"], revoked_at)

        # 跨会议撤销：id 属于 MEET_A，用 MEET_B 提交视为不存在。
        wrong = await self._revoke(MEET_B, first_data["id"])
        self.assertEqual(wrong.status, 404)
        self.assertEqual((await wrong.json())["code"], "share_not_found")
        unknown = await self._revoke(MEET_A, "0123456789abcdef")
        self.assertEqual(unknown.status, 404)
        bad_id = await self._revoke(MEET_A, "NOT-A-SHARE-ID")
        self.assertEqual(bad_id.status, 400)
        bad_body = await self.client.post(
            "/api/host/minutes/share/revoke", data="{oops",
            headers={"X-Control-Token": CONTROL_KEY})
        self.assertEqual(bad_body.status, 400)

        items = await self._items()
        states = {item["id"]: item["status"] for item in items}
        self.assertEqual(states[first_data["id"]], "revoked")
        self.assertEqual(states[second_data["id"]], "active")

    async def test_expires_days_presets_default_and_invalid(self):
        now = time.time()
        for days in (1, 7):
            resp = await self._issue(MEET_A, expires_days=days)
            self.assertEqual(resp.status, 200, f"days={days}")
            data = (await resp.json())["data"]
            parsed = share_token.parse_share_token(_token_of(data["share_url"]))
            delta = parsed["exp_ms"] / 1000 - now
            self.assertLessEqual(delta, days * 24 * 3600 + 5)
            self.assertGreater(delta, days * 24 * 3600 - 10)
            items = await self._items()
            row = next(item for item in items if item["id"] == data["id"])
            self.assertEqual(row["expires_at"], data["expires_at"])

        default = await self._issue(MEET_A)
        self.assertEqual(default.status, 200)
        parsed = share_token.parse_share_token(
            _token_of((await default.json())["data"]["share_url"]))
        delta = parsed["exp_ms"] / 1000 - now
        self.assertLessEqual(delta, share_token.DEFAULT_TTL_SEC + 5)
        self.assertGreater(delta, share_token.DEFAULT_TTL_SEC - 10)

        for raw in ("0", "2", "30", "31", "abc", "1.0", "-1"):
            bad = await self._issue(MEET_A, expires_days=raw)
            self.assertEqual(bad.status, 400, raw)
            body = await bad.json()
            self.assertEqual(body["code"], "invalid_expiry")
            self.assertNotIn("share_url", json.dumps(body))

    async def test_legacy_unregistered_link_is_adopted(self):
        token = share_token.mint_share_token(MEET_B, ttl_sec=3600)
        self.assertIsNotNone(token)
        self.assertEqual(await self._items(MEET_B), [])
        first = await self._public(token)
        self.assertEqual(first.status, 200, await first.text())
        items = await self._items(MEET_B)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["origin"], "adopted")
        self.assertEqual(item["created_by"], "")
        self.assertEqual(item["visits"], 1)
        parsed = share_token.parse_share_token(token)
        self.assertEqual(item["expires_at"], _iso(parsed["exp_ms"]))
        second = await self._public(token)
        self.assertEqual(second.status, 200)
        self.assertEqual((await self._items(MEET_B))[0]["visits"], 2)

    async def test_unknown_expired_and_empty_do_not_count(self):
        garbage = await self._public("garbage")
        self.assertEqual(garbage.status, 404)
        self.assertEqual((await garbage.json())["code"], "invalid_token")
        expired = share_token.mint_share_token(
            MEET_A, now=time.time() - 3600, ttl_sec=60)
        resp = await self._public(expired)
        self.assertEqual(resp.status, 404)
        self.assertEqual((await resp.json())["code"], "invalid_token")
        missing = share_token.mint_share_token(MEET_EMPTY, ttl_sec=3600)
        resp = await self._public(missing)
        self.assertEqual(resp.status, 404)
        self.assertEqual((await resp.json())["code"], "minutes_not_found")
        # 无效/过期/无纪要都不登记、不计数。
        self.assertEqual(share_registry.list_links(MEET_A), [])
        self.assertEqual(share_registry.list_links(MEET_EMPTY), [])

    async def test_management_requires_control_token(self):
        no_token = await self.client.get(
            f"/api/host/minutes/share/list?meeting_id={MEET_A}")
        self.assertEqual(no_token.status, 401)
        wrong = await self.client.get(
            f"/api/host/minutes/share/list?meeting_id={MEET_A}",
            headers={"X-Control-Token": "wrong"})
        self.assertEqual(wrong.status, 401)
        revoke = await self.client.post(
            "/api/host/minutes/share/revoke",
            json={"meeting_id": MEET_A, "id": "0123456789abcdef"})
        self.assertEqual(revoke.status, 401)
        ok = await self._list()
        self.assertEqual(ok.status, 200)
        bad_meeting = await self.client.get(
            "/api/host/minutes/share/list?meeting_id=../x",
            headers={"X-Control-Token": CONTROL_KEY})
        self.assertEqual(bad_meeting.status, 400)

    async def test_success_access_counts_exactly_twenty(self):
        issued = await self._issue(MEET_A)
        self.assertEqual(issued.status, 200)
        token = _token_of((await issued.json())["data"]["share_url"])
        responses = await asyncio.gather(
            *[self._public(token) for _ in range(20)])
        self.assertEqual([resp.status for resp in responses], [200] * 20)
        item = (await self._items())[0]
        self.assertEqual(item["visits"], 20)
        self.assertIsNotNone(item["last_visit_at"])

    async def test_revoke_and_visit_race_is_deterministic(self):
        for round_no in range(5):
            token = share_token.mint_share_token(
                MEET_A, now=time.time() + round_no, ttl_sec=3600)
            parsed = share_token.parse_share_token(token)
            share_registry.register(token, MEET_A, parsed["exp_ms"])
            row = next(item for item in await self._items()
                       if item["meeting_id"] == MEET_A
                       and item["expires_at"] == _iso(parsed["exp_ms"]))
            access, revoke = await asyncio.gather(
                self._public(token), self._revoke(MEET_A, row["id"]))
            status = access.status
            self.assertIn(status, (200, 410), f"round {round_no}")
            record = share_registry.get_link(row["id"])
            expected_visits = 1 if status == 200 else 0
            self.assertEqual(record["visits"], expected_visits,
                             f"round {round_no} status={status}")
            self.assertIsNotNone(record["revoked_at_ms"])
            if status == 410:
                body = await access.json()
                self.assertEqual(body["code"], "share_revoked")

    async def test_registry_failure_is_explicit_503(self):
        self.registry_path.write_bytes(b"not a sqlite database")
        listed = await self._list()
        self.assertEqual(listed.status, 503)
        body = await listed.json()
        self.assertEqual(body["code"], "share_registry_unavailable")
        self.assertNotIn("items", body)
        token = share_token.mint_share_token(MEET_A, ttl_sec=3600)
        public = await self._public(token)
        self.assertEqual(public.status, 503)
        self.assertEqual((await public.json())["code"],
                         "share_registry_unavailable")
        # 恢复后是真实空表，不是“出错也返回空列表”。
        self.registry_path.unlink()
        recovered = await self._list()
        self.assertEqual(recovered.status, 200)
        self.assertEqual((await recovered.json())["data"]["items"], [])


