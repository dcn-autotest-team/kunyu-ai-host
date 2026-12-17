"""会后客户查看（公开单场只读 + 分享 token + 单场媒体）回归。

覆盖：
- server.share_token：HMAC roundtrip / 过期 / 篡改 id、exp、tag / 密钥缺失 /
  TTL 环境变量 / token 长度；
- GET /api/public/minutes/{token}：配置 KUNYU_CONTROL_TOKEN 时仍无需令牌
  （/api/public/* 不在鉴权前缀），只返回 token 指定的一场 Markdown，无列表/
  目录/文件路径/其它 meeting id；无效/过期/无纪要不泄露原因；
- GET /api/public/minutes/{token}/recording：registry→program_session_id→
  data/record/<pid>.mp4 只读挂载；HEAD/Range 206；无文件/无 registry/非法
  pid 均 404，不回显路径或其它 id；
- GET /api/public/minutes/{token}/deck[/<n>.jpg]：meeting_id→最近出纪要运行→
  meeting_director.program_json.deck_id→presentations/<deck>/{meta.json,N.jpg}；
  无映射/无 deck 404；页图只接受 1..pages，路径不穿越、不泄露 deck id/路径；
- GET /api/public/bgm：KUNYU_BGM_PATH 优先、默认占位曲、缺失/非法扩展 404；
  Range/HEAD；错误体不回显路径；
- GET /api/host/minutes/share：走既有 host 鉴权（无令牌 401、带令牌 200），
  签出的 share_url 可 parse，密钥缺失 503，非法 id 400，无纪要 404。

用临时 MEETING_DB/record/meetings/presentations + aiohttp TestServer，不碰
生产 8010 与 meeting_host/、data/record/。
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.minutes.store import connect, init_db
from server import deck_routes, host_routes, share_token
from server.auth_middleware import control_auth_middleware

MEET_A = "meet-aaaaaaaa-0001"
MEET_B = "meet-bbbbbbbb-0002"
MEET_EMPTY = "meet-cccccccc-0003"
MEET_MEDIA = "meet-mediaaaa-0101"
MEET_NODECK = "meet-nodeckaa-0102"
MEET_DIRECTOR = "meet-director-0103"
MEET_NOREG = "meet-noregist-0104"
MEET_PLAN = "meet-planckaaa-0105"
MEET_NOMIN = "meet-nominutea-0004"
MEET_NOTITLE = "meet-notitleaa-0005"
PROGRAM_ID = "3f7c2a10-6b4d-4e5f-9012-3456789abcde"
PROGRAM_ID_NOFILE = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
DECK_ID = "0123456789abcdef0123456789abcdef"
PLAN_DECK_ID = "fedcba9876543210fedcba9876543210"
SHARE_KEY = "unit-test-share-key-not-production"
CONTROL_KEY = "unit-test-control-key"
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 24
PNG_1PX = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in (
        "KUNYU_CONTROL_TOKEN", "EVENT_CONTROL_TOKEN",
        "KUNYU_MINUTES_SHARE_KEY", "KUNYU_MINUTES_SHARE_TTL_SEC",
        "KUNYU_PUBLIC_BASE_URL", "KUNYU_BGM_PATH",
    )}
    env.update(extra)
    return env


def _seed(db, meeting_key, meeting_id, title, markdown, ended_at, generated_at):
    conn = connect(db)
    try:
        conn.execute(
            "INSERT INTO meetings (meeting_key, meeting_id, title, status, "
            "started_at, ended_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (meeting_key, meeting_id, title, "closed",
             "2026-12-10T09:00:00", ended_at, ended_at),
        )
        conn.execute(
            "INSERT INTO minutes_docs (meeting_key, doc_json, markdown, md_name, "
            "generated_at) VALUES (?,?,?,?,?)",
            (meeting_key, json.dumps({"meeting_id": meeting_id}), markdown,
             f"{meeting_key}.md", generated_at),
        )
    finally:
        conn.close()


def _seed_meeting(db, meeting_key, meeting_id, title, started_at, ended_at):
    """只写 meetings 元信息、不写 minutes_docs：用于 minutes_not_found 回显。"""
    conn = connect(db)
    try:
        conn.execute(
            "INSERT INTO meetings (meeting_key, meeting_id, title, status, "
            "started_at, ended_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (meeting_key, meeting_id, title, "closed",
             started_at, ended_at, ended_at),
        )
    finally:
        conn.close()


class ShareTokenTest(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(
            os.environ, _clean_env(KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True,
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_roundtrip(self):
        now = 1_767_000_000.0
        token = share_token.mint_share_token(MEET_A, now=now, ttl_sec=3600)
        self.assertIsNotNone(token)
        self.assertTrue(token.startswith("v1."))
        parsed = share_token.parse_share_token(token, now=now + 10)
        self.assertEqual(parsed, {"meeting_id": MEET_A, "exp_ms": int(now) * 1000 + 3600_000})

    def test_token_short_enough_for_qr(self):
        token = share_token.mint_share_token(MEET_A)
        self.assertLess(len(token), 120, token)

    def test_expiry_boundary(self):
        now = 1_767_000_000.0
        token = share_token.mint_share_token(MEET_A, now=now, ttl_sec=10)
        self.assertIsNotNone(share_token.parse_share_token(token, now=now + 9))
        # 到期时刻及之后都失效（不允许临界多一秒）
        self.assertIsNone(share_token.parse_share_token(token, now=now + 10))
        self.assertIsNone(share_token.parse_share_token(token, now=now + 11))


    def test_ttl_defaults_to_24h_and_caps_at_seven_days(self):
        now = 1_767_000_000.0
        default = share_token.mint_share_token(MEET_A, now=now)
        parsed = share_token.parse_share_token(default, now=now + 60)
        self.assertEqual(parsed["exp_ms"] - int(now) * 1000,
                         share_token.DEFAULT_TTL_SEC * 1000)
        capped = share_token.mint_share_token(MEET_A, now=now, ttl_sec=90 * 24 * 3600)
        parsed = share_token.parse_share_token(capped, now=now + 60)
        self.assertEqual(parsed["exp_ms"] - int(now) * 1000,
                         share_token.MAX_TTL_SEC * 1000)

    def test_ttl_env_override(self):
        self._env.stop()
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY,
                KUNYU_MINUTES_SHARE_TTL_SEC="120"), clear=True):
            now = 1_767_000_000.0
            token = share_token.mint_share_token(MEET_A, now=now)
            parsed = share_token.parse_share_token(token, now=now)
            self.assertEqual(parsed["exp_ms"] - int(now) * 1000, 120_000)
        self._env.start()

    def test_missing_key_never_falls_back(self):
        self._env.stop()
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_CONTROL_TOKEN=CONTROL_KEY,
                EVENT_CONTROL_TOKEN="event-key"), clear=True):
            self.assertFalse(share_token.configured())
            self.assertIsNone(share_token.mint_share_token(MEET_A))
            # 用控制令牌签名的 token（这里用一个任意串）也不被接受
            self.assertIsNone(share_token.parse_share_token("v1.abc.def"))
        self._env.start()

    def test_rejects_malformed_meeting_id(self):
        for bad in ("", "short", "../../etc/passwd", "A" * 65, "meet id with space"):
            self.assertIsNone(share_token.mint_share_token(bad), bad)

    def test_tampered_payload_and_tag(self):
        token = share_token.mint_share_token(MEET_A)
        parts = token.split(".")
        # 篡改 meeting_id：重编码 payload，保留旧 tag
        payload = share_token._b64d(parts[1]).decode("utf-8")
        forged_body = share_token._b64e(payload.replace(MEET_A, MEET_B).encode())
        self.assertIsNone(share_token.parse_share_token(
            f"v1.{forged_body}.{parts[2]}"))
        # 篡改 exp：延长一年
        forged_body2 = share_token._b64e(
            payload.replace(payload.rsplit("|", 1)[1], "9999999999999").encode())
        self.assertIsNone(share_token.parse_share_token(
            f"v1.{forged_body2}.{parts[2]}"))
        # 篡改 tag 首字符
        tag = parts[2]
        forged_tag = ("A" if tag[0] != "A" else "B") + tag[1:]
        self.assertIsNone(share_token.parse_share_token(
            f"v1.{parts[1]}.{forged_tag}"))
        # 结构/版本错误
        for bad in ("", "v1", "v2.%s.%s" % (parts[1], parts[2]),
                    "v1.%s" % parts[1], "not-a-token"):
            self.assertIsNone(share_token.parse_share_token(bad), bad)

    def test_noncanonical_tag_encoding_is_rejected(self):
        """#248：tag 末字符低 4 位是填充位；非规范写法一律拒绝。"""
        import string
        token = share_token.mint_share_token(MEET_A)
        version, body, tag = token.split(".")
        alphabet = string.ascii_uppercase + string.ascii_lowercase + string.digits + "-_"
        self.assertEqual(len(tag), 22)
        last = alphabet.index(tag[-1])
        variants = [alphabet[(last & 0x30) | pad] for pad in range(16)
                    if ((last & 0x30) | pad) != last]
        self.assertEqual(len(variants), 15)
        for ch in variants:
            with self.subTest(pad_char=ch):
                self.assertIsNone(share_token.parse_share_token(
                    f"{version}.{body}.{tag[:-1]}{ch}"))
        self.assertIsNotNone(share_token.parse_share_token(token))
        # 标准字母表的等价写法（urlsafe 解码也接受 +/）同样不是规范编码。
        for old, new in (("-", "+"), ("_", "/"), ("-", "/"), ("_", "+")):
            if old in tag:
                self.assertIsNone(share_token.parse_share_token(
                    f"{version}.{body}.{tag.replace(old, new)}"))
        # 多余 "=" 填充不是本格式（读得懂也必须拒）。
        self.assertIsNone(share_token.parse_share_token(f"{version}.{body}.{tag}="))


class PublicMinutesShareRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="shareB1-")
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "meetings.db"
        init_db(self.db)
        self._prev_db = os.environ.get("MEETING_DB")
        os.environ["MEETING_DB"] = str(self.db)
        self.addCleanup(self._restore_db)
        self._prev_registry = os.environ.get("KUNYU_SHARE_REGISTRY_DB")
        os.environ["KUNYU_SHARE_REGISTRY_DB"] = str(
            Path(self._tmp.name) / "share_links.db")
        self.addCleanup(self._restore_registry)
        _seed(self.db, "sess-A", MEET_A, "客户 A 会议",
              "# A 纪要\n\n客户 A 的决议正文", "2026-12-10T10:00:00",
              "2026-12-10T10:05:00")
        _seed(self.db, "sess-B", MEET_B, "客户 B 会议",
              "# B 纪要\n\n客户 B 机密正文", "2026-12-11T11:00:00",
              "2026-12-11T11:05:00")
        _seed(self.db, "sess-notitle", MEET_NOTITLE, "",
              "# 无标题纪要\n\n正文", "2026-12-12T10:20:00",
              "2026-12-12T10:25:00")
        # 只有 meetings 行、没有 minutes_docs：有效 token 的 minutes_not_found 回显。
        _seed_meeting(self.db, "sess-nomin", MEET_NOMIN,
                      "未生成纪要的客户会议", "2026-12-12T09:00:00",
                      "2026-12-12T09:30:00")
        self.app = web.Application(middlewares=[control_auth_middleware])
        host_routes.setup_host_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    def _restore_db(self):
        if self._prev_db is None:
            os.environ.pop("MEETING_DB", None)
        else:
            os.environ["MEETING_DB"] = self._prev_db

    def _restore_registry(self):
        if self._prev_registry is None:
            os.environ.pop("KUNYU_SHARE_REGISTRY_DB", None)
        else:
            os.environ["KUNYU_SHARE_REGISTRY_DB"] = self._prev_registry

    async def asyncTearDown(self):
        await self.client.close()

    def _token(self, meeting_id=MEET_A, **kw):
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            return share_token.mint_share_token(meeting_id, **kw)

    async def test_public_open_without_token_even_when_control_token_set(self):
        token = self._token()
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_CONTROL_TOKEN=CONTROL_KEY,
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            resp = await self.client.get(f"/api/public/minutes/{token}")
            self.assertEqual(resp.status, 200)
            self.assertIn("private", resp.headers.get("Cache-Control", ""))
            self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")
            self.assertEqual(resp.headers.get("X-Robots-Tag"), "noindex, nofollow")
            # 对照：受保护前缀仍要求令牌
            bare = await self.client.get("/api/host/minutes/list")
            self.assertEqual(bare.status, 401)

    async def test_public_returns_only_the_token_meeting(self):
        token = self._token(MEET_A)
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            resp = await self.client.get(f"/api/public/minutes/{token}")
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
            self.assertIs(payload["ok"], True)
            self.assertEqual(payload["code"], 0)
            data = payload["data"]
            self.assertEqual(data["meeting"]["id"], MEET_A)
            self.assertEqual(data["meeting"]["title"], "客户 A 会议")
            self.assertIsNone(data["meeting"]["host"], "无 registry host 时不得冒充")
            self.assertEqual(data["closed_at"], "2026-12-10T10:00:00")
            self.assertEqual(data["generated_at"], "2026-12-10T10:05:00")
            self.assertIn("客户 A 的决议正文", data["markdown"])
            # 单场：不得出现另一场的 id/标题/正文，也不得出现列表/目录/路径
            body = await resp.text()
            self.assertNotIn(MEET_B, body)
            self.assertNotIn("客户 B 机密正文", body)
            for forbidden in ('"items"', '"dir"', "meetings.db", "md_name",
                              "meeting_key", "/root/"):
                self.assertNotIn(forbidden, body, forbidden)

    async def test_public_host_is_single_meeting_and_optional(self):
        base = Path(self._tmp.name) / "host-meetings"
        base.mkdir()
        (base / f"{MEET_A}.json").write_text(json.dumps({
            "instance_id": MEET_A, "host": "李雷", "state": "closed",
        }), encoding="utf-8")
        (base / f"{MEET_B}.json").write_text(json.dumps({
            "instance_id": MEET_B, "host": "韩梅梅", "state": "closed",
        }), encoding="utf-8")
        with mock.patch.object(host_routes, "MEETINGS_ROOT", base):
            token = self._token(MEET_A)
            with mock.patch.dict(os.environ, _clean_env(
                    KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
                resp = await self.client.get(f"/api/public/minutes/{token}")
                self.assertEqual(resp.status, 200)
                payload = await resp.json()
                self.assertEqual(payload["data"]["meeting"]["host"], "李雷")
                body = await resp.text()
                self.assertNotIn(MEET_B, body)
                self.assertNotIn("韩梅梅", body)

    async def test_public_empty_title_is_empty_not_fabricated(self):
        # 无标题时不编造「会议纪要」：200 的 meeting.title 就是空串。
        token = self._token(MEET_NOTITLE)
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            resp = await self.client.get(f"/api/public/minutes/{token}")
            self.assertEqual(resp.status, 200)
            data = (await resp.json())["data"]
            self.assertEqual(data["meeting"]["title"], "")
            self.assertEqual(data["meeting"]["id"], MEET_NOTITLE)
            self.assertIn("正文", data["markdown"])

    async def test_public_not_found_echoes_only_readonly_meeting(self):
        # R36：有效 token + meetings 行存在但无纪要 → 404 只回显只读会议元信息。
        base = Path(self._tmp.name) / "host-nomin"
        base.mkdir()
        (base / f"{MEET_NOMIN}.json").write_text(json.dumps({
            "instance_id": MEET_NOMIN, "host": "李雷", "state": "closed",
        }), encoding="utf-8")
        with mock.patch.object(host_routes, "MEETINGS_ROOT", base):
            token = self._token(MEET_NOMIN)
            with mock.patch.dict(os.environ, _clean_env(
                    KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
                resp = await self.client.get(f"/api/public/minutes/{token}")
                self.assertEqual(resp.status, 404)
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
                self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")
                self.assertEqual(resp.headers.get("X-Robots-Tag"),
                                 "noindex, nofollow")
                payload = await resp.json()
                self.assertIs(payload["ok"], False)
                self.assertEqual(payload["message"], "纪要不存在或尚未生成")
                self.assertEqual(payload["error"]["code"], "minutes_not_found")
                self.assertEqual(payload["meeting"], {
                    "id": MEET_NOMIN,
                    "title": "未生成纪要的客户会议",
                    "started_at": "2026-12-12T09:00:00",
                    "ended_at": "2026-12-12T09:30:00",
                    "host": "李雷",
                })
                # 只读元信息：不带正文/转写/路径/其它场，也不多给目录或列表。
                body = await resp.text()
                self.assertNotIn("markdown", payload)
                self.assertNotIn("minutes_turns", body)
                self.assertNotIn("minutes_items", body)
                self.assertNotIn("session_dir", body)
                self.assertNotIn("meeting_key", body)
                self.assertNotIn("/root/", body)
                self.assertNotIn(MEET_A, body)
                self.assertNotIn("客户 A 的决议正文", body)

    async def test_public_not_found_echo_requires_valid_token(self):
        # 无效/过期 token 仍是 invalid_token，不带任何 meeting 回显。
        expired = self._token(MEET_NOMIN, now=1_000_000_000.0, ttl_sec=1)
        unknown = self._token(MEET_EMPTY)
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            for path, expected_code in (
                    ("/api/public/minutes/garbage", "invalid_token"),
                    (f"/api/public/minutes/{expired}", "invalid_token"),
                    # 签名有效但 DB 无 meetings 行：空态 404，但不伪造会议。
                    (f"/api/public/minutes/{unknown}", "minutes_not_found")):
                resp = await self.client.get(path)
                self.assertEqual(resp.status, 404, path)
                data = await resp.json()
                self.assertEqual(data["error"]["code"], expected_code, path)
                self.assertNotIn("meeting", data, path)
                body = await resp.text()
                self.assertNotIn(MEET_NOMIN, body)
                self.assertNotIn("未生成纪要的客户会议", body)
                self.assertNotIn("2026-12-12T09:00:00", body)

    async def test_public_invalid_expired_and_empty_do_not_leak(self):
        expired = self._token(MEET_A, now=1_000_000_000.0, ttl_sec=1)
        empty = self._token(MEET_EMPTY)
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            for path, expected_msg, expected_code in (
                    ("/api/public/minutes/garbage", "链接无效或已过期", "invalid_token"),
                    (f"/api/public/minutes/{expired}", "链接无效或已过期", "invalid_token"),
                    # 签名有效但该场没有纪要：仍 404，仅提示未生成
                    (f"/api/public/minutes/{empty}", "纪要不存在或尚未生成", "minutes_not_found")):
                resp = await self.client.get(path)
                self.assertEqual(resp.status, 404, path)
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
                data = await resp.json()
                self.assertIs(data["ok"], False)
                # 无 meetings 行时 minutes_not_found 也不带 meeting（不伪造）。
                self.assertNotIn("meeting", data, path)
                self.assertEqual(data["message"], expected_msg)
                self.assertEqual(data["error"]["code"], expected_code)
                body = await resp.text()
                self.assertNotIn(MEET_A, body)
                self.assertNotIn("客户 A", body)

    async def test_public_unconfigured_key_503(self):
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_CONTROL_TOKEN=CONTROL_KEY), clear=True):
            resp = await self.client.get("/api/public/minutes/whatever")
            self.assertEqual(resp.status, 503)
            data = await resp.json()
            self.assertIs(data["ok"], False)
            self.assertEqual(data["error"]["code"], "share_unavailable")
            self.assertEqual(data["message"], "分享链接未配置")
            self.assertNotIn("KUNYU_MINUTES_SHARE_KEY", data["message"])

    async def test_operator_share_requires_control_token(self):
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_CONTROL_TOKEN=CONTROL_KEY,
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY,
                KUNYU_PUBLIC_BASE_URL="https://meet.example.com"), clear=True):
            self.assertEqual(
                (await self.client.get(
                    f"/api/host/minutes/share?meeting_id={MEET_A}")).status, 401)
            resp = await self.client.get(
                f"/api/host/minutes/share?meeting_id={MEET_A}",
                headers={"X-Control-Token": CONTROL_KEY})
            self.assertEqual(resp.status, 200)
            data = (await resp.json())["data"]
            self.assertTrue(data["expires_at"].endswith("Z"))
            share_url = data["share_url"]
            self.assertIn("/after-meeting.html?t=v1.", share_url)
            self.assertTrue(
                share_url.startswith(
                    "https://meet.example.com/after-meeting.html?t=v1."), share_url)
            self.assertNotIn("127.0.0.1", share_url)
            self.assertNotIn("/api/public/minutes/", share_url)
            token = share_url.rsplit("?t=", 1)[-1]
            parsed = share_token.parse_share_token(token)
            self.assertEqual(parsed["meeting_id"], MEET_A)
            expected = int(time.time() * 1000)
            # #182：默认 24 小时，最长 7 天。
            self.assertTrue(
                23 * 3600 * 1000 < parsed["exp_ms"] - expected <= 24 * 3600 * 1000,
                parsed,
            )


    async def test_operator_share_without_public_base_is_refused(self):
        """#253/#378：未配置公网入口时拒绝签发；错误体不暴露任何环境变量名。"""
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_CONTROL_TOKEN=CONTROL_KEY,
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            resp = await self.client.get(
                f"/api/host/minutes/share?meeting_id={MEET_A}",
                headers={"X-Control-Token": CONTROL_KEY})
            body = await resp.text()
            self.assertEqual(resp.status, 503)
            data = await resp.json()
            self.assertIs(data["ok"], False)
            self.assertEqual(data["code"], "share_base_unconfigured")
            self.assertEqual(data["error"]["code"], "share_base_unconfigured")
            self.assertEqual(data["message"],
                             "分享链接未开通：管理员需先配置公网入口")
            self.assertIs(data["share_base_configured"], False)
            # #378：终端用户看不到任何 KUNYU_* 配置名（变量名只进服务端日志）。
            self.assertNotIn("KUNYU_", body)
            self.assertNotIn("share_url", body)
            self.assertNotIn("127.0.0.1", body)


    async def test_operator_share_invalid_public_base_keeps_stable_code(self):
        """#378：非法公网入口（非 http(s)/用户信息/查询/片段）同样稳定拒绝。"""
        for bad in ("kunyu.example.com/kunyu", "127.0.0.1:8010",
                    "ftp://meet.example.com",
                    "https://user:pass@meet.example.com",
                    "https://meet.example.com/kunyu?x=1",
                    "https://meet.example.com/kunyu#top"):
            with mock.patch.dict(os.environ, _clean_env(
                    KUNYU_CONTROL_TOKEN=CONTROL_KEY,
                    KUNYU_MINUTES_SHARE_KEY=SHARE_KEY,
                    KUNYU_PUBLIC_BASE_URL=bad), clear=True):
                resp = await self.client.get(
                    f"/api/host/minutes/share?meeting_id={MEET_A}",
                    headers={"X-Control-Token": CONTROL_KEY})
                body = await resp.text()
                self.assertEqual(resp.status, 503, bad)
                data = await resp.json()
                self.assertEqual(data["code"], "share_base_unconfigured", bad)
                self.assertEqual(data["error"]["code"],
                                 "share_base_unconfigured", bad)
                self.assertEqual(data["message"],
                                 "分享链接未开通：管理员需先配置公网入口", bad)
                self.assertIs(data["share_base_configured"], False, bad)
                self.assertNotIn("KUNYU_", body, bad)
                self.assertNotIn("share_url", body, bad)


    async def test_operator_share_accepts_internal_http_base_as_configured(self):
        """现有规则只校验“http(s) 绝对地址”，不判断是否公网：内网地址照发。"""
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_CONTROL_TOKEN=CONTROL_KEY,
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY,
                KUNYU_PUBLIC_BASE_URL="http://192.168.1.10:8010"), clear=True):
            resp = await self.client.get(
                f"/api/host/minutes/share?meeting_id={MEET_A}",
                headers={"X-Control-Token": CONTROL_KEY})
            self.assertEqual(resp.status, 200)
            url = (await resp.json())["data"]["share_url"]
            self.assertTrue(url.startswith(
                "http://192.168.1.10:8010/after-meeting.html?t=v1."), url)


    async def test_host_status_exposes_share_base_configured(self):
        """#378：管理面只读状态位，页面/管理员不用猜是不是没配公网入口。"""
        for base_env, expected in (("", False),
                                   ("https://meet.example.com/kunyu", True)):
            env = _clean_env(
                KUNYU_CONTROL_TOKEN=CONTROL_KEY,
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY)
            if base_env:
                env["KUNYU_PUBLIC_BASE_URL"] = base_env
            with mock.patch.dict(os.environ, env, clear=True):
                resp = await self.client.get(
                    "/api/host/status",
                    headers={"X-Control-Token": CONTROL_KEY})
                self.assertEqual(resp.status, 200, base_env)
                data = (await resp.json())["data"]
                self.assertIs(data["share_base_configured"], expected, base_env)

    async def test_operator_share_base_url_and_status_codes(self):
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_CONTROL_TOKEN=CONTROL_KEY,
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY,
                KUNYU_PUBLIC_BASE_URL="https://meet.example.com/"), clear=True):
            resp = await self.client.get(
                f"/api/host/minutes/share?meeting_id={MEET_A}",
                headers={"X-Control-Token": CONTROL_KEY})
            self.assertEqual(resp.status, 200)
            url = (await resp.json())["data"]["share_url"]
            self.assertTrue(url.startswith("https://meet.example.com/after-meeting.html?t=v1."))
            self.assertNotIn("/api/public/minutes/", url)
            # 非法 id -> 400；无纪要 -> 404
            bad = await self.client.get(
                "/api/host/minutes/share?meeting_id=../x",
                headers={"X-Control-Token": CONTROL_KEY})
            self.assertEqual(bad.status, 400)
            empty = await self.client.get(
                f"/api/host/minutes/share?meeting_id={MEET_EMPTY}",
                headers={"X-Control-Token": CONTROL_KEY})
            self.assertEqual(empty.status, 404)

    async def test_operator_share_unconfigured_key_503(self):
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_CONTROL_TOKEN=CONTROL_KEY), clear=True):
            resp = await self.client.get(
                f"/api/host/minutes/share?meeting_id={MEET_A}",
                headers={"X-Control-Token": CONTROL_KEY})
            self.assertEqual(resp.status, 503)
            self.assertEqual((await resp.json())["message"], "分享链接未配置")


def _director(db, meeting_key, program):
    conn = connect(db)
    try:
        conn.execute(
            "INSERT INTO meeting_director (meeting_key, version, program_json) "
            "VALUES (?,?,?)",
            (meeting_key, 1, json.dumps(program, ensure_ascii=False)),
        )
    finally:
        conn.close()


def _director_plan(db, meeting_key, plan):
    conn = connect(db)
    try:
        conn.execute(
            "INSERT INTO meeting_director (meeting_key, version, plan_json) "
            "VALUES (?,?,?)",
            (meeting_key, 1, json.dumps(plan, ensure_ascii=False)),
        )
    finally:
        conn.close()


class PublicMediaRoutesTest(unittest.IsolatedAsyncioTestCase):
    """B1b：单场录屏 / PPT / BGM 的公开只读媒体路由（不依赖生产数据）。"""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="shareB1b-")
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.db = base / "meetings.db"
        init_db(self.db)
        self.record_dir = base / "record"
        self.record_dir.mkdir()
        self.meetings_dir = base / "meetings"
        self.meetings_dir.mkdir()
        self.deck_root = base / "presentations"
        self.deck_root.mkdir()
        self.bgm_default = base / "bgm-default.mp3"
        self.bgm_default.write_bytes(b"ID3\x04\x00\x00" + b"\x00" * 40)
        self.bgm_custom = base / "bgm-custom.wav"
        self.bgm_custom.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 24)
        self.bgm_bad = base / "bgm-notes.txt"
        self.bgm_bad.write_bytes(b"not audio")

        _seed(self.db, "sess-media", MEET_MEDIA, "媒体场",
              "# 媒体纪要\n\n本场正文", "2026-12-11T05:10:00",
              "2026-12-11T05:15:00")
        _seed(self.db, "sess-nodeck", MEET_NODECK, "无 PPT 场",
              "# 无 PPT\n\n正文", "2026-12-11T05:20:00",
              "2026-12-11T05:25:00")
        _seed(self.db, "sess-director", MEET_DIRECTOR, "导演无 deck",
              "# 导演无 deck\n\n正文", "2026-12-11T05:30:00",
              "2026-12-11T05:35:00")
        _seed(self.db, "sess-noreg", MEET_NOREG, "无注册表",
              "# 无注册表\n\n正文", "2026-12-11T05:40:00",
              "2026-12-11T05:45:00")
        _seed(self.db, "sess-plan", MEET_PLAN, "计划带 deck",
              "# 计划带 deck\n\n正文", "2026-12-11T05:50:00",
              "2026-12-11T05:55:00")
        # 只有“最近出纪要那次运行”的 plan cue.deck / program_json 可以决定本场 deck。
        _director(self.db, "sess-media",
                  {"scene": "avatar_live", "deck_id": DECK_ID, "page": 1})
        _director(self.db, "sess-director", {"scene": "avatar_live", "page": 1})
        _director_plan(self.db, "sess-plan", {"cues": [{
            "id": "cue-plan-deck", "kind": "fixed", "minutes": 5,
            "title": "计划带 deck",
            "deck": {"id": PLAN_DECK_ID, "title": "计划演示稿",
                     "pages": 1, "startPage": 1},
        }]})

        # registry → program_session_id；只有 MEET_MEDIA 有真实录屏文件。
        (self.meetings_dir / f"{MEET_MEDIA}.json").write_text(json.dumps({
            "instance_id": MEET_MEDIA, "program_session_id": PROGRAM_ID,
            "state": "closed",
        }), encoding="utf-8")
        (self.record_dir / f"{PROGRAM_ID}.mp4").write_bytes(MP4_BYTES)
        (self.meetings_dir / f"{MEET_DIRECTOR}.json").write_text(json.dumps({
            "instance_id": MEET_DIRECTOR,
            "program_session_id": PROGRAM_ID_NOFILE, "state": "closed",
        }), encoding="utf-8")
        (self.meetings_dir / f"{MEET_NOREG}.json").write_text(json.dumps({
            "instance_id": MEET_NOREG,
            "program_session_id": "../../etc/passwd", "state": "closed",
        }), encoding="utf-8")

        deck_dir = self.deck_root / DECK_ID
        deck_dir.mkdir()
        (deck_dir / "meta.json").write_text(json.dumps({
            "id": DECK_ID, "title": "季度演示", "pages": 2,
            "created_at": "2026-12-11T05:00:00Z",
        }, ensure_ascii=False), encoding="utf-8")
        (deck_dir / "1.jpg").write_bytes(PNG_1PX)
        (deck_dir / "2.jpg").write_bytes(PNG_1PX)
        plan_dir = self.deck_root / PLAN_DECK_ID
        plan_dir.mkdir()
        (plan_dir / "meta.json").write_text(json.dumps({
            "id": PLAN_DECK_ID, "title": "计划演示稿", "pages": 1,
        }, ensure_ascii=False), encoding="utf-8")
        (plan_dir / "1.jpg").write_bytes(PNG_1PX)

        for obj, name, value in (
                (host_routes, "MEETINGS_ROOT", self.meetings_dir),
                (host_routes, "BGM_DEFAULT_PATH", self.bgm_default),
                (deck_routes, "ROOT", self.deck_root)):
            patcher = mock.patch.object(obj, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self._env = mock.patch.dict(os.environ, _clean_env(
            KUNYU_MINUTES_SHARE_KEY=SHARE_KEY, MEETING_DB=str(self.db),
            KUNYU_RECORD_DIR=str(self.record_dir),
            KUNYU_SHARE_REGISTRY_DB=str(
                Path(self._tmp.name) / "share_links.db"),
        ), clear=True)
        self._env.start()
        self.addCleanup(self._env.stop)

        self.app = web.Application(middlewares=[control_auth_middleware])
        host_routes.setup_host_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    def _token(self, meeting_id=MEET_MEDIA):
        token = share_token.mint_share_token(meeting_id)
        self.assertTrue(token)
        return token

    def _assert_no_paths(self, body):
        for forbidden in (self._tmp.name, "presentations", "data/record",
                          str(self.record_dir), "meta.json", "meetings.db",
                          "/root/", PROGRAM_ID, PROGRAM_ID_NOFILE):
            self.assertNotIn(forbidden, body, forbidden)

    async def test_recording_get_head_range_and_headers(self):
        token = self._token(MEET_MEDIA)
        url = f"/api/public/minutes/{token}/recording"
        resp = await self.client.get(url)
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers.get("Content-Type"), "video/mp4")
        self.assertEqual(resp.headers.get("Accept-Ranges"), "bytes")
        self.assertIn("inline", resp.headers.get("Content-Disposition", ""))
        self.assertIn("private", resp.headers.get("Cache-Control", ""))
        self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")
        self.assertEqual(resp.headers.get("X-Robots-Tag"), "noindex, nofollow")
        self.assertEqual(await resp.read(), MP4_BYTES)
        self._assert_no_paths(str(resp.headers))
        self.assertNotIn(MEET_NODECK, str(resp.headers))

        head = await self.client.head(url)
        self.assertEqual(head.status, 200)
        self.assertEqual(int(head.headers.get("Content-Length", "0")), len(MP4_BYTES))
        self.assertEqual(await head.read(), b"")

        rng = await self.client.get(url, headers={"Range": "bytes=0-3"})
        self.assertEqual(rng.status, 206)
        self.assertEqual(rng.headers.get("Content-Range"),
                         f"bytes 0-3/{len(MP4_BYTES)}")
        self.assertEqual(await rng.read(), MP4_BYTES[:4])

    async def test_recording_absent_states_are_404_without_leaks(self):
        for meeting_id, expected in (
                (MEET_NODECK, "recording_not_found"),   # 没有 registry
                (MEET_DIRECTOR, "recording_not_found"),  # 有 registry 但无 mp4
                (MEET_NOREG, "recording_not_found")):   # registry pid 非路径安全
            token = self._token(meeting_id)
            resp = await self.client.get(
                f"/api/public/minutes/{token}/recording")
            self.assertEqual(resp.status, 404, meeting_id)
            data = await resp.json()
            self.assertIs(data["ok"], False)
            self.assertEqual(data["error"]["code"], expected)
            body = await resp.text()
            self._assert_no_paths(body)
            self.assertNotIn(MEET_MEDIA, body)
            self.assertNotIn("passwd", body)

    async def test_deck_metadata_pages_and_token_scope(self):
        token = self._token(MEET_MEDIA)
        resp = await self.client.get(f"/api/public/minutes/{token}/deck")
        self.assertEqual(resp.status, 200)
        self.assertIn("private", resp.headers.get("Cache-Control", ""))
        self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")
        self.assertEqual(resp.headers.get("X-Robots-Tag"), "noindex, nofollow")
        payload = await resp.json()
        self.assertIs(payload["ok"], True)
        self.assertEqual(payload["code"], 0)
        data = payload["data"]
        self.assertEqual(data["deck"], {"title": "季度演示", "pages": 2})
        self.assertEqual(data["pages"], [
            f"/api/public/minutes/{token}/deck/1.jpg",
            f"/api/public/minutes/{token}/deck/2.jpg",
        ])
        body = await resp.text()
        self._assert_no_paths(body)
        self.assertNotIn(DECK_ID, body, "deck id 不外泄")

        for page, expected_status in (("1", 200), ("2", 200),
                                      ("3", 404), ("0", 404), ("01", 404),
                                      ("abc", 404), ("%2e%2e", 404)):
            got = await self.client.get(
                f"/api/public/minutes/{token}/deck/{page}.jpg")
            self.assertEqual(got.status, expected_status, (page, got.status))
            if expected_status == 200:
                self.assertEqual(got.headers.get("Content-Type"), "image/jpeg")
                self.assertEqual(await got.read(), PNG_1PX)
            else:
                body = await got.text()
                self._assert_no_paths(body)
                self.assertNotIn("root:", body)

        head = await self.client.head(
            f"/api/public/minutes/{token}/deck/1.jpg")
        self.assertEqual(head.status, 200)
        self.assertEqual(int(head.headers.get("Content-Length", "0")), len(PNG_1PX))

    async def test_deck_uses_plan_cue_when_program_has_no_deck(self):
        token = self._token(MEET_PLAN)
        resp = await self.client.get(f"/api/public/minutes/{token}/deck")
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertEqual(data["deck"], {"title": "计划演示稿", "pages": 1})
        self.assertEqual(data["pages"], [
            f"/api/public/minutes/{token}/deck/1.jpg",
        ])
        page = await self.client.get(
            f"/api/public/minutes/{token}/deck/1.jpg")
        self.assertEqual(page.status, 200)
        self.assertEqual(await page.read(), PNG_1PX)

    async def test_deck_absent_does_not_block_minutes(self):
        for meeting_id in (MEET_NODECK, MEET_DIRECTOR):
            token = self._token(meeting_id)
            deck = await self.client.get(f"/api/public/minutes/{token}/deck")
            self.assertEqual(deck.status, 404)
            data = await deck.json()
            self.assertEqual(data["error"]["code"], "deck_not_found")
            self._assert_no_paths(await deck.text())
            page = await self.client.get(
                f"/api/public/minutes/{token}/deck/1.jpg")
            self.assertEqual(page.status, 404)
            # 媒体缺失不阻断纪要本身。
            minutes = await self.client.get(f"/api/public/minutes/{token}")
            self.assertEqual(minutes.status, 200)

    async def test_bgm_default_custom_missing_and_range(self):
        default = await self.client.get("/api/public/bgm")
        self.assertEqual(default.status, 200)
        self.assertEqual(default.headers.get("Content-Type"), "audio/mpeg")
        self.assertEqual(await default.read(), self.bgm_default.read_bytes())
        self.assertIn("private", default.headers.get("Cache-Control", ""))
        self.assertEqual(default.headers.get("Referrer-Policy"), "no-referrer")
        self.assertEqual(default.headers.get("X-Robots-Tag"), "noindex, nofollow")

        head = await self.client.head("/api/public/bgm")
        self.assertEqual(head.status, 200)
        self.assertEqual(await head.read(), b"")
        self.assertEqual(int(head.headers.get("Content-Length", "0")),
                         len(self.bgm_default.read_bytes()))

        rng = await self.client.get("/api/public/bgm",
                                    headers={"Range": "bytes=0-5"})
        self.assertEqual(rng.status, 206)
        self.assertEqual(await rng.read(), self.bgm_default.read_bytes()[:6])

        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY, MEETING_DB=str(self.db),
                KUNYU_BGM_PATH=str(self.bgm_custom), ), clear=True):
            custom = await self.client.get("/api/public/bgm")
            self.assertEqual(custom.status, 200)
            self.assertEqual(custom.headers.get("Content-Type"), "audio/wav")
            self.assertEqual(await custom.read(), self.bgm_custom.read_bytes())

        for broken in (os.path.join(self._tmp.name, "missing.mp3"),
                       str(self.bgm_bad)):
            with mock.patch.dict(os.environ, _clean_env(
                    KUNYU_MINUTES_SHARE_KEY=SHARE_KEY,
                    MEETING_DB=str(self.db), KUNYU_BGM_PATH=broken), clear=True):
                resp = await self.client.get("/api/public/bgm")
                self.assertEqual(resp.status, 404)
                data = await resp.json()
                self.assertEqual(data["error"]["code"], "bgm_not_found")
                body = await resp.text()
                self.assertNotIn(self._tmp.name, body)
                self.assertNotIn("bgm-notes", body)

    async def test_media_is_public_and_token_scoped(self):
        media_token = self._token(MEET_MEDIA)
        other_token = self._token(MEET_NODECK)
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_CONTROL_TOKEN=CONTROL_KEY,
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY,
                MEETING_DB=str(self.db)), clear=True):
            # /api/public/* 即使配置了控制令牌也不要求 X-Control-Token。
            self.assertEqual((await self.client.get(
                f"/api/public/minutes/{media_token}/recording")).status, 200)
            self.assertEqual((await self.client.get(
                f"/api/public/minutes/{media_token}/deck")).status, 200)
            self.assertEqual((await self.client.get(
                "/api/public/bgm")).status, 200)
            self.assertEqual((await self.client.get(
                "/api/host/minutes/list")).status, 401)
            # 别的场 token 拿不到本场媒体。
            self.assertEqual((await self.client.get(
                f"/api/public/minutes/{other_token}/recording")).status, 404)
            self.assertEqual((await self.client.get(
                f"/api/public/minutes/{other_token}/deck")).status, 404)
            # 无效 token 统一 404，不泄露会议是否存在。
            for path in ("/api/public/minutes/garbage/recording",
                         "/api/public/minutes/garbage/deck",
                         "/api/public/minutes/garbage/deck/1.jpg"):
                resp = await self.client.get(path)
                self.assertEqual(resp.status, 404, path)
                self.assertEqual((await resp.json())["error"]["code"],
                                 "invalid_token")
            # 密钥未配置：token 媒体 503，BGM 仍可用（观众页不依赖分享密钥）。
        with mock.patch.dict(os.environ, _clean_env(
                MEETING_DB=str(self.db)), clear=True):
            for path in (f"/api/public/minutes/{media_token}/recording",
                         f"/api/public/minutes/{media_token}/deck"):
                resp = await self.client.get(path)
                self.assertEqual(resp.status, 503, path)
                self.assertEqual((await resp.json())["error"]["code"],
                                 "share_unavailable")
            self.assertEqual((await self.client.get(
                "/api/public/bgm")).status, 200)


if __name__ == "__main__":
    unittest.main()
