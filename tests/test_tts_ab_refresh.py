"""POST /api/tts/ab/refresh（#446，承接 #372 页面修复）契约回归。

覆盖：同步 200 落盘并可从页面路径读回；超时 202 + 轮询完成与同步同一 ``result``；
非法/超长/同音色 400 且不触发合成；同音色对并发合并同一 task_id 且只跑一次；
manifest 写失败时旧 manifest/旧音频不变；控制令牌中间件姿态（未配令牌放行、配了必带）。

免服务：只起本机假 8002（/v1/audio/voices + /v1/audio/speech），不连 150。
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import tts_ab_routes
from server.auth_middleware import control_auth_middleware

try:  # 裸 venv（只有 aiohttp）import 不到 numpy 等运行依赖；150/本机全量跑真 handler。
    from server import host_routes
except Exception as _HOST_ROUTES_EXC:  # noqa: BLE001
    host_routes = None

STAMP = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")


def wav_bytes() -> bytes:
    """0.1 秒 16k 单声道静音 WAV：>1000 字节，可被 wave 读出时长，字节确定。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes(b"\x00\x00" * 1600)
    return buf.getvalue()


class FakeTts:
    """可控慢/可控失败的 8002：记录每次合成，按需延迟或返回 500。"""

    def __init__(self):
        self.voices = ["zh_meet_m01", "zh_fleurs_f02", "zh_spark_yanglan"]
        self.calls: list[tuple[str, str]] = []
        self.per_call_delay = 0.0
        self.fail_after: int | None = None

    async def list_voices(self, request):
        return web.json_response({"voices": self.voices, "uploaded_voices": []})

    async def speech(self, request):
        body = await request.json()
        self.calls.append((body.get("voice"), body.get("input")))
        if self.per_call_delay:
            await asyncio.sleep(self.per_call_delay)
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            return web.json_response({"message": "engine down"}, status=500)
        return web.Response(body=wav_bytes(), content_type="audio/wav")


class TtsAbRefreshTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name) / "voice_ab"
        self.dir.mkdir(parents=True)
        self.env = mock.patch.dict(os.environ, {
            "VOICE_AB_DIR": str(self.dir),
            "KUNYU_CONTROL_TOKEN": "",
            "EVENT_CONTROL_TOKEN": "",
            # 单测里默认阈值不重要；需要 202 的用例按用例调小。
            "TTS_AB_REFRESH_SYNC_SECONDS": "3",
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self._tmp.cleanup)

        self.tts = FakeTts()
        catalogue = web.Application()
        catalogue.router.add_get("/v1/audio/voices", self.tts.list_voices)
        catalogue.router.add_post("/v1/audio/speech", self.tts.speech)
        self.tts_server = TestServer(catalogue)
        await self.tts_server.start_server()
        self.addAsyncCleanup(self.tts_server.close)

        self.app = web.Application()
        self.app.middlewares.append(control_auth_middleware)
        self.app["opt"] = SimpleNamespace(
            TTS_SERVER=str(self.tts_server.make_url("/")), REF_FILE="zh_meet_m01")
        tts_ab_routes.setup_tts_ab_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    # ── 夹具 ─────────────────────────────────────────────────────────────
    def seed_old_samples(self, voices=("zh_meet_f03", "zh_meet_m02"),
                         sentences=None) -> dict:
        sentences = sentences or [{
            "id": "opening", "label": "旧开场", "text": "旧样本第一句",
            "files": {"A": "opening-A-old.wav", "B": "opening-B-old.wav"},
            "durations": {"A": 0.1, "B": 0.1},
        }]
        manifest = {
            "generated_at": "2026-12-05 15:20:38",
            "config": {"format": "wav", "speed": 1.0, "language": "Chinese",
                       "task_type": "Base"},
            "voices": {"A": voices[0], "B": voices[1]},
            "sentences": sentences,
        }
        (self.dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        for name in {n for s in sentences for n in s["files"].values()}:
            (self.dir / name).write_bytes(b"OLD-AUDIO-" + name.encode())
        return manifest

    def manifest_sha(self) -> str:
        return hashlib.sha256((self.dir / "manifest.json").read_bytes()).hexdigest()

    async def post(self, body):
        return await self.client.post("/api/tts/ab/refresh", json=body)

    async def poll_until_done(self, task_id, timeout=10.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            resp = await self.client.get(f"/api/tts/ab/refresh/{task_id}")
            self.assertEqual(resp.status, 200)
            data = (await resp.json())["data"]
            if data["status"] != "running":
                return data
            await asyncio.sleep(0.02)
        self.fail(f"task {task_id} 未在 {timeout}s 内完成")

    # ── 同步路径 ─────────────────────────────────────────────────────────
    async def test_sync_200_persists_manifest_the_page_reads(self):
        self.seed_old_samples()
        resp = await self.post({
            "voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
            "sentences": ["第一句。", "第二句。"],
        })
        self.assertEqual(resp.status, 200)
        payload = await resp.json()
        self.assertEqual(payload["code"], 0)
        data = payload["data"]
        self.assertEqual(data["status"], "completed")
        result = data["result"]
        self.assertEqual(set(result), {"voice_a", "voice_b", "generated_at", "manifest"})
        self.assertEqual((result["voice_a"], result["voice_b"]),
                         ("zh_meet_m01", "zh_fleurs_f02"))
        self.assertRegex(result["generated_at"], STAMP)
        manifest = result["manifest"]
        self.assertEqual(manifest["generated_at"], result["generated_at"])
        self.assertEqual(manifest["voices"], {"A": "zh_meet_m01", "B": "zh_fleurs_f02"})
        self.assertEqual(manifest["config"], {"format": "wav", "speed": 1.0,
                                              "language": "Chinese", "task_type": "Base"})
        self.assertEqual([s["text"] for s in manifest["sentences"]], ["第一句。", "第二句。"])
        self.assertEqual(len(self.tts.calls), 4)

        # manifest 逐字节就是落盘内容（GET /api/tts/ab 的 data 原样返回它）。
        self.assertEqual(
            json.loads((self.dir / "manifest.json").read_text(encoding="utf-8")), manifest)
        for sentence in manifest["sentences"]:
            for side in ("A", "B"):
                name = sentence["files"][side]
                path = self.dir / name
                self.assertTrue(path.is_file(), name)
                self.assertGreaterEqual(path.stat().st_size, 1000)
                self.assertAlmostEqual(sentence["durations"][side], 0.1, places=1)
                if os.name != "nt":  # Windows 不支持 POSIX mode 位
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE((self.dir / "manifest.json").stat().st_mode), 0o600)
        # 旧样本音频在成功切换后清走；manifest 已不再引用它们。
        self.assertFalse((self.dir / "opening-A-old.wav").exists())
        self.assertFalse((self.dir / "opening-B-old.wav").exists())

        if host_routes is None:  # 裸 venv：页面 handler 的依赖不在
            return
        page_app = web.Application()
        page_app.router.add_get("/api/tts/ab", host_routes.voice_ab_manifest)
        page_app.router.add_get("/api/tts/ab/{name}", host_routes.voice_ab_file)
        with mock.patch.object(host_routes, "VOICE_AB_DIR", self.dir):
            client = TestClient(TestServer(page_app))
            await client.start_server()
            try:
                async with client.get("/api/tts/ab") as page_resp:
                    self.assertEqual(page_resp.status, 200)
                    page_data = (await page_resp.json())["data"]
                self.assertEqual(page_data, manifest)
                name = manifest["sentences"][0]["files"]["A"]
                async with client.get(f"/api/tts/ab/{name}") as audio_resp:
                    self.assertEqual(audio_resp.status, 200)
                    self.assertEqual(await audio_resp.read(),
                                     (self.dir / name).read_bytes())
            finally:
                await client.close()

    # ── 异步路径 ─────────────────────────────────────────────────────────
    async def test_202_then_poll_returns_same_result_as_sync(self):
        body = {"voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
                "sentences": ["第一句。", "第二句。"]}
        sync_resp = await self.post(body)
        self.assertEqual(sync_resp.status, 200)
        sync_result = (await sync_resp.json())["data"]["result"]

        self.tts.calls.clear()
        self.tts.per_call_delay = 0.15  # 4 次合成 0.6s，超过下面的 0.2s 阈值
        with mock.patch.object(tts_ab_routes, "SYNC_DEADLINE_SEC", 0.2):
            async_resp = await self.post(body)
        self.assertEqual(async_resp.status, 202)
        data = (await async_resp.json())["data"]
        self.assertEqual(data["status"], "running")
        self.assertIsNone(data["result"])
        self.assertTrue(data["task_id"])

        done = await self.poll_until_done(data["task_id"])
        self.assertEqual(done["task_id"], data["task_id"])
        self.assertEqual(done["status"], "completed")
        self.assertIn("elapsed_ms", done)

        # 同一个 result：去掉生成时间戳后逐字段（含文件名）完全一致。
        def normalized(result):
            value = copy.deepcopy(result)
            value.pop("generated_at")
            value["manifest"].pop("generated_at")
            return value

        self.assertEqual(normalized(done["result"]), normalized(sync_result))
        self.assertRegex(done["result"]["generated_at"], STAMP)

    async def test_poll_unknown_task_is_404(self):
        resp = await self.client.get("/api/tts/ab/refresh/does-not-exist")
        self.assertEqual(resp.status, 404)
        self.assertEqual((await resp.json())["code"], "not_found")

    async def test_default_sentences_reuse_existing_manifest(self):
        self.seed_old_samples(sentences=[{
            "id": "custom", "label": "自定义", "text": "沿用旧样本句子",
            "files": {"A": "a.wav", "B": "b.wav"}, "durations": {"A": 0.1, "B": 0.1},
        }])
        resp = await self.post({"voice_a": "zh_meet_m01", "voice_b": "zh_spark_yanglan"})
        self.assertEqual(resp.status, 200)
        manifest = (await resp.json())["data"]["result"]["manifest"]
        self.assertEqual(manifest["sentences"][0]["text"], "沿用旧样本句子")
        self.assertEqual(manifest["sentences"][0]["id"], "custom")
        self.assertEqual(len(self.tts.calls), 2)

    # ── 校验 ─────────────────────────────────────────────────────────────
    async def test_validation_400_and_never_synthesizes(self):
        cases = [
            ({"voice_a": "zh_meet_m01", "voice_b": "zh_meet_m01",
              "sentences": ["一句"]}, "same_voice", "voice_b"),
            ({"voice_a": "zh_meet_m01", "voice_b": "default",
              "sentences": ["一句"]}, "invalid_voice", "voice_b"),
            ({"voice_a": "zh_meet_m01", "voice_b": "zh_retired_nope",
              "sentences": ["一句"]}, "unknown_voice", "voice_b"),
            ({"voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
              "sentences": ["一", "二", "三", "四", "五", "六", "七"]},
             "too_many_sentences", "sentences"),
            ({"voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
              "sentences": ["一", "二", "字" * 201]}, "sentence_too_long", "sentences[2]"),
            ({"voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
              "sentences": []}, "invalid_sentences", "sentences"),
            ({"voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
              "sentences": ["正常", 5]}, "invalid_sentences", "sentences[1]"),
            ({"voice_a": 7, "voice_b": "zh_fleurs_f02", "sentences": ["一句"]},
             "invalid_voice", "voice_a"),
        ]
        for body, code, field in cases:
            with self.subTest(code=code, field=field):
                resp = await self.post(body)
                self.assertEqual(resp.status, 400)
                payload = await resp.json()
                self.assertEqual(payload["code"], code)
                self.assertEqual(payload["field"], field)
                self.assertNotIn("result", payload)
                self.assertEqual(self.tts.calls, [])

        resp = await self.post({"voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
                                "sentences": ["x"], "extra": True})
        self.assertEqual(resp.status, 200)  # 未定义字段忽略；契约只认三个入参
        self.assertEqual(len(self.tts.calls), 2)

    # ── 并发去重 ─────────────────────────────────────────────────────────
    async def test_concurrent_same_pair_merges_one_task(self):
        body = {"voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
                "sentences": ["一。", "二。", "三。", "四。"]}
        self.tts.per_call_delay = 0.1  # 8 次合成 0.8s
        with mock.patch.object(tts_ab_routes, "SYNC_DEADLINE_SEC", 0.1):
            first, second = await asyncio.gather(self.post(body), self.post(body))
        self.assertEqual(first.status, 202)
        self.assertEqual(second.status, 202)
        ids = [(await r.json())["data"]["task_id"] for r in (first, second)]
        self.assertEqual(ids[0], ids[1])

        done = await self.poll_until_done(ids[0])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(len(self.tts.calls), 8)  # 2 音色 × 4 句，只跑一次
        self.assertEqual([text for _, text in self.tts.calls],
                         [s for s in ("一。", "二。", "三。", "四。") for _ in ("A", "B")])

    # ── 失败不覆盖旧样本 ─────────────────────────────────────────────────
    async def test_manifest_write_failure_keeps_old_samples(self):
        old = self.seed_old_samples()
        old_sha = self.manifest_sha()
        old_audio = {n: (self.dir / n).read_bytes()
                     for s in old["sentences"] for n in s["files"].values()}

        with mock.patch.object(tts_ab_routes, "_write_manifest_atomic",
                               side_effect=OSError("injected disk failure")):
            resp = await self.post({"voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
                                    "sentences": ["新一句"]})
        self.assertEqual(resp.status, 500)
        self.assertEqual((await resp.json())["code"], "refresh_failed")
        self.assertEqual(self.manifest_sha(), old_sha)
        for name, audio in old_audio.items():
            self.assertEqual((self.dir / name).read_bytes(), audio)
        self.assertEqual({p.name for p in self.dir.glob("*.wav")}, set(old_audio))
        self.assertEqual([p for p in self.dir.glob(".refresh-*")], [])

        # 合成失败（引擎 500）同样不动旧样本。
        self.tts.fail_after = 0
        resp = await self.post({"voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
                                "sentences": ["新一句"]})
        self.assertEqual(resp.status, 502)
        self.assertEqual((await resp.json())["code"], "tts_error")
        self.assertEqual(self.manifest_sha(), old_sha)
        for name, audio in old_audio.items():
            self.assertEqual((self.dir / name).read_bytes(), audio)

    async def test_identical_rerun_failure_keeps_previous_manifest_audio(self):
        """内容相同 → 文件名相同；第二次写 manifest 失败时不能删掉旧 manifest 引用的音频。"""
        body = {"voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
                "sentences": ["同一句"]}
        first = await self.post(body)
        self.assertEqual(first.status, 200)
        manifest = (await first.json())["data"]["result"]["manifest"]
        old_sha = self.manifest_sha()
        names = {n for s in manifest["sentences"] for n in s["files"].values()}
        bytes_before = {n: (self.dir / n).read_bytes() for n in names}

        with mock.patch.object(tts_ab_routes, "_write_manifest_atomic",
                               side_effect=OSError("injected disk failure")):
            again = await self.post(body)
        self.assertEqual(again.status, 500)
        self.assertEqual(self.manifest_sha(), old_sha)
        for name, audio in bytes_before.items():
            self.assertTrue((self.dir / name).is_file(), name)
            self.assertEqual((self.dir / name).read_bytes(), audio)
        self.assertEqual({p.name for p in self.dir.glob("*.wav")}, names)

    # ── 鉴权姿态 ─────────────────────────────────────────────────────────
    async def test_control_token_posture(self):
        body = {"voice_a": "zh_meet_m01", "voice_b": "zh_fleurs_f02",
                "sentences": ["一句"]}
        # 未配令牌：保持现状，匿名可用（上面的用例已经覆盖一次；这里再断言状态码）。
        resp = await self.post(body)
        self.assertEqual(resp.status, 200)

        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "secret"}, clear=False):
            denied = await self.post(body)
            self.assertEqual(denied.status, 401)
            self.assertEqual((await denied.json())["code"], "unauthorized")
            allowed = await self.client.post("/api/tts/ab/refresh", json=body,
                                             headers={"X-Control-Token": "secret"})
            self.assertEqual(allowed.status, 200)


if __name__ == "__main__":
    unittest.main()
