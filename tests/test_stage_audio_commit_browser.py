"""Chromium regression: stage_audio_commit must not dead-wait on a `playing` event.

`stage_audio_prepare` already starts the clip silent/looped. Per the media spec,
flipping `muted=false` on an element that is already playing does not emit
`playing`; a same-position seek (or a seek that does not stall) need not emit
`seeked` either. The old commit path waited for both and timed the reminder out
after the clip deadline even though audio was actually playing.
"""
import asyncio
import io
import json
import math
import mimetypes
import os
import struct
import time
import unittest
import wave
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover - 只在没有 Playwright 的环境跳过
    async_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"
CLIP_ID = "a" * 32


def wav_bytes(duration=0.2):
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", "none"))
        frames = int(16000 * duration)
        writer.writeframes(
            b"".join(struct.pack("<h", int(8192 * math.sin(2 * math.pi * 440 * i / 16000)))
                     for i in range(frames)))
    return out.getvalue()


AUDIO_SHIM = r"""
(() => {
  window.__audios = [];
  window.__playCalls = 0;
  window.__audioEvents = [];
  let seq = 0;

  // Models the two spec behaviours that break the unconditional wait:
  // unmuting an already-playing clip emits no `playing`, and a seek to the
  // current position emits no `seeked`. `window.__advanceOnPlay` simulates a
  // clip that has already advanced while looping silently.
  class FixtureAudio extends EventTarget {
    constructor(src) {
      super();
      this.src = src;
      this.muted = false;
      this.loop = false;
      this.paused = true;
      this.readyState = 4;
      this.volume = 0.5;
      this._currentTime = 0;
      this.id = ++seq;
      window.__audios.push(this);
    }
    get currentTime() { return this._currentTime; }
    set currentTime(value) {
      const before = this._currentTime;
      this._currentTime = value;
      window.__audioEvents.push(['set-currentTime', value, before]);
      if (value === before) return;
      setTimeout(() => {
        if (window.__pauseAfterSeek) this.paused = true;
        this.dispatchEvent(new Event('seeked'));
      }, 5);
    }
    async play() {
      window.__playCalls += 1;
      if (window.__failPlay) {
        const error = new DOMException('autoplay blocked', window.__failPlay);
        throw error;
      }
      this.paused = false;
      if (window.__advanceOnPlay) {
        this._currentTime = Number(window.__advanceOnPlay);
        window.__advanceOnPlay = 0;
      }
      return undefined;
    }
    pause() { this.paused = true; }
    removeAttribute(name) {
      if (String(name).toLowerCase() === 'src') this.src = '';
    }
    load() { this.readyState = 0; }
  }
  window.Audio = FixtureAudio;
})();
"""


def state_snapshot(lease_expires):
    return {
        "revision": 1,
        "program": {"scene": "avatar_live", "data": {}},
        "preview": {"scene": "avatar_live", "data": {}},
        "graphic": {
            "preview": None,
            "program": {
                "kind": "deck", "id": "b" * 32, "rundown_id": "annual",
                "cue_id": "cue-1", "taken_at": 123, "layout": "full",
                "title": "报告", "page": 1, "pages": 1,
            },
        },
        "captions": {"visible": True, "mode": "all"},
        "audio": {"muted": False},
        "display": {"bigscreen": False},
        "avatar": {"desired": "disconnected", "conn": "idle", "sessionid": None},
        "meeting": {
            "instance_id": "meet-1", "program_session_id": "prog-1",
            "running": True, "state": "live",
        },
        "stage": {"online": True, "page": "index.html"},
        "lease": {"id": "lease-1", "expires_at": lease_expires, "control_run": "run-1"},
    }


@unittest.skipIf(async_playwright is None, "Playwright required for stage audio commit test")
class StageAudioCommitEvents(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.acks = {}
        self.ws = None
        self.wav = wav_bytes()
        self.lease_expires = int(time.time() * 1000) + 60000
        self.state = state_snapshot(self.lease_expires)
        self.errors = []
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        self.browser = await pw.chromium.launch(**opts)
        self.addAsyncCleanup(self.browser.close)

    async def open_page(self, *, advance_on_play=0.05):
        page = await self.browser.new_page(viewport={"width": 1280, "height": 720})
        self.addAsyncCleanup(page.close)
        page.set_default_timeout(4000)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        await page.add_init_script(AUDIO_SHIM)
        await page.add_init_script(f"window.__advanceOnPlay = {advance_on_play};")
        await page.route("**/*", self.route)
        await page.route_web_socket("**/api/show/ws*", self.open_socket)
        await page.goto("http://127.0.0.1:18002/index.html?show_control=1")
        await page.wait_for_function("window.ShowAgent && ShowAgent.status().accepted")
        return page

    async def route(self, route):
        url = urlsplit(route.request.url)
        if url.hostname != "127.0.0.1":
            return await route.abort()
        if url.path == "/api/show/state":
            return await route.fulfill(json={"code": 0, "data": self.state})
        if url.path.startswith("/api/show/stage-audio/"):
            if url.query.find("recheck=1") >= 0:
                return await route.fulfill(status=204, body="")
            return await route.fulfill(body=self.wav, content_type="audio/wav")
        if url.path.startswith("/api/show/decks/"):
            svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="900">'
                   '<rect width="1600" height="900" fill="#e3edff"/></svg>')
            return await route.fulfill(body=svg.encode(), content_type="image/svg+xml")
        path = (WEB / url.path.lstrip("/")).resolve()
        if WEB in path.parents and path.is_file():
            return await route.fulfill(
                body=path.read_bytes(),
                content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        return await route.fulfill(json={"code": 0, "data": {}})

    async def open_socket(self, ws):
        self.ws = ws
        self.acks = {}

        def receive(message):
            if not isinstance(message, str):
                return
            try:
                payload = json.loads(message)
            except ValueError:
                return
            if payload.get("type") == "ack":
                self.acks[str(payload.get("id"))] = payload

        ws.on_message(receive)
        ws.send(json.dumps({
            "type": "hello",
            "data": {
                "state": self.state,
                "viewer": False,
                "stage_audio_key": "fixture-stage-audio",
            },
        }))

    async def command(self, msg_id, action, args):
        self.ws.send(json.dumps({
            "type": "command", "id": msg_id, "action": action, "args": args, "revision": 1,
        }))
        deadline = asyncio.get_running_loop().time() + 3.5
        while msg_id not in self.acks:
            if asyncio.get_running_loop().time() > deadline:
                self.fail(f"no ack for {action} ({msg_id})")
            await asyncio.sleep(0.02)
        return self.acks[msg_id]

    async def prepare(self, page, generation=1, expires_in=1600):
        args = {
            "generation": generation,
            "clip_id": CLIP_ID,
            "lease_id": "lease-1",
            "expires_at": int(time.time() * 1000) + expires_in,
        }
        ack = await self.command("prepare-1", "stage_audio_prepare", args)
        self.assertTrue(ack.get("ok"), ack)
        self.assertEqual(ack.get("result"), {"ready": True}, ack)
        self.assertEqual(await page.evaluate("window.__audios.length"), 1)
        return args

    async def commit(self, args):
        ack = await self.command("commit-1", "stage_audio_commit", dict(args))
        return ack

    async def test_commit_does_not_wait_for_playing_after_seek_completes(self):
        page = await self.open_page(advance_on_play=0.05)
        args = await self.prepare(page)
        ack = await self.commit(args)
        self.assertTrue(ack.get("ok"), ack)
        self.assertEqual(ack.get("result"), {"started": True}, ack)
        state = await page.evaluate("""() => ({
            paused: window.__audios[0].paused,
            muted: window.__audios[0].muted,
            loop: window.__audios[0].loop,
        })""")
        self.assertEqual(state, {"paused": False, "muted": False, "loop": False})
        self.assertEqual(self.errors, [])

    async def test_commit_at_zero_does_not_wait_for_missing_seeked_or_playing(self):
        page = await self.open_page(advance_on_play=0)
        args = await self.prepare(page)
        ack = await self.commit(args)
        self.assertTrue(ack.get("ok"), ack)
        self.assertEqual(ack.get("result"), {"started": True}, ack)
        self.assertEqual(self.errors, [])

    async def test_commit_restarts_paused_audio_and_keeps_play_failure_visible(self):
        page = await self.open_page(advance_on_play=0.05)
        args = await self.prepare(page)
        await page.evaluate("window.__pauseAfterSeek = true")
        ack = await self.commit(args)
        self.assertTrue(ack.get("ok"), ack)
        self.assertEqual(ack.get("result"), {"started": True}, ack)
        self.assertTrue(await page.evaluate("window.__playCalls >= 2"), "paused clip must be re-played")
        self.assertEqual(self.errors, [])

    async def test_commit_surfaces_play_rejection_instead_of_deadline(self):
        page = await self.open_page(advance_on_play=0.05)
        args = await self.prepare(page)
        await page.evaluate("window.__pauseAfterSeek = true; window.__failPlay = 'NotAllowedError'")
        ack = await self.commit(args)
        self.assertFalse(ack.get("ok"), ack)
        self.assertIn("autoplay blocked", str(ack.get("error")), ack)
        self.assertNotIn("舞台未及时开始播放", str(ack.get("error")), ack)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
