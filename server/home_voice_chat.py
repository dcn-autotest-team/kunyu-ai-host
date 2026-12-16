"""Stateless, operator-initiated voice conversation. Never dispatch to meeting outputs."""
import asyncio
from difflib import SequenceMatcher
import base64
import struct
from collections import deque
import hashlib
import hmac
import ipaddress
import json
import os
import re
import time
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from server.home_chat_entry import ENTRY_COOKIE, entry_allowed, entry_origins, http_origin
from utils.logger import logger
from utils.presenter_identity import PRESENTER_NAME


async def _json_answer(res):
    raw = bytearray()
    async for chunk in res.content.iter_chunked(4096):
        raw.extend(chunk)
        if len(raw) > 65536:
            raise ValueError
    content = json.loads(raw)["choices"][0]["message"]["content"]
    if not isinstance(content, str):
        raise ValueError
    content = content.split("</think>")[-1].strip()
    if not content or "<think>" in content:
        raise ValueError
    return _plain_text(content)[:1000]


async def _model_deltas(res):
    """OpenAI-compatible streaming chat; never read reasoning/tool deltas aloud."""
    if res.content_type == "application/json":  # provider ignored stream=True
        yield await _json_answer(res)
        return
    if res.content_type != "text/event-stream":
        raise ValueError
    total = 0
    async for raw in res.content:
        total += len(raw)
        if total > 512 * 1024 or len(raw) > 65536:
            raise ValueError
        if not raw.startswith(b"data:"):
            continue
        value = raw[5:].strip()
        if value == b"[DONE]":
            return
        item = json.loads(value)
        choices = item["choices"]
        if choices == []:  # optional usage event
            continue
        delta = choices[0]["delta"]
        text = delta.get("content") if isinstance(delta, dict) else None
        if text is not None and not isinstance(text, str):
            raise ValueError
        if text:
            yield text
    # Do not convert a dropped upstream into a successful completed turn.
    raise ValueError


# ASR may add a question mark to a fragment such as “请问今天的会议？”.
# Require a question cue as well. This is a pacing hint, not a VAD decision.
_EXPLICIT_QUESTION = re.compile(
    r"(?:[吗呢]|(?:几点|何时|多久|哪里|哪天|多少|什么|怎么|如何)[^，。！？?]{1,14})[？?]$"
)
# Use a real pause after plain Han text; never slice through a name for speed.
_SHORT_OPENING = re.compile(r"[\u3400-\u9fff]{5,8}，")
# A delta can end at the colon in 14:30 or the comma in 1,500.
_OPENING_PAUSE = re.compile(r"(?<!\d)[，,：:](?!\d)")


async def _sentences(res, *, early_question=False):
    """Emit a short first clause, then complete sentences. Bound TTS fan-out."""
    pending, hidden, count, sent = "", False, 0, 0
    async for delta in _model_deltas(res):
        pending += delta
        while True:
            if hidden:
                _, end, suffix = pending.partition("</think>")
                if not end:
                    pending = pending[-7:]  # enough for a split closing tag
                    break
                hidden, pending = False, suffix
            if "<think>" in pending:
                before, _, pending = pending.partition("<think>")
                if before.strip():  # never voice an ambiguous mixed reasoning block
                    raise ValueError
                hidden = True
                continue
            if "</think>" in pending:
                raise ValueError
            if not sent:
                pending = pending.lstrip()
            # Hold split tags. An explicit reasoning block may span many chunks.
            pending = pending[:1000 - count]
            if pending.rfind("<") > pending.rfind(">"):
                break
            if sent >= 11:
                break
            end = re.search(r"[。！？!?；;\n]|\.(?=\s)", pending)
            first = None
            if not sent:
                if early_question:
                    first = _SHORT_OPENING.match(pending)
                first = first or _OPENING_PAUSE.search(pending, 9)
            candidates = [end.end()] if end else []
            if first:
                candidates.append(first.end())
            if not sent and len(pending) >= 40:
                # Long unpunctuated replies: prefer whitespace or a CJK boundary.
                boundary = re.search(r"\s|[\u3400-\u9fff](?=[\u3400-\u9fff])", pending[23:40])
                if boundary:
                    candidates.append(23 + boundary.end())
            if not candidates:
                break
            n = min(candidates)
            piece, pending = pending[:n], pending[n:]
            if piece.strip("。！？!?；;，,：: \t\r\n"):
                yield piece
                count += len(piece)
                sent += 1
        if not hidden and count + len(pending) >= 1000:
            break
    if hidden or "<think>" in pending or "</think>" in pending:
        raise ValueError
    if pending.strip():
        yield pending[:1000 - count].rstrip()
    elif not sent:
        raise ValueError


# ── 播放期门控：播报中不采纳 ASR 转写（#395） ──────────────────────────
# 会议主持侧在播报时向 ASR 送静音帧（host/runner.py:_gated_frame，判据
# brain.is_speaking()）。首页对话的 ASR 在服务端 /api/asr，但播放发生在
# 浏览器里（web/ 归另一条线），服务端没有播放回调，所以这里维护同等语义的
# 服务端播报状态：
#   1. 本对话下发改朗读的句子时登记播放窗口：opening 子句用服务端已知的
#      WAV 时长，其余句子按字数估算，并按客户端“一句播完再播下一句”的次序
#      顺延（估算口径见 docs/HOME-VOICE-SELF-INTERRUPT.md）；
#   2. 窗口外再留 echo_ttl 秒做内容兜底：ASR 常在播报结束后才返回转写；
#   3. 新对话轮开始、ASR 连接断开、命中中断词或单句窗口到上限时复位，
#      不会卡在“播放中”导致永远不识别。
BARGE_IN_WORDS = ("停下", "停一下", "停下来", "停止", "打断", "住口", "别说了", "停")
BARGE_IN = re.compile("^(?:%s)$" % "|".join(BARGE_IN_WORDS))
_JSON_TEXT_HEAD = re.compile(r'\{\s*"text"\s*:\s*"')
_NON_SPEECH = re.compile(r"[^0-9A-Za-z\u3400-\u9fff]+")


def _env_float(name, default):
    """One positive float override; unset/invalid keeps the shipped default."""
    try:
        value = float(os.getenv(name, "") or default)
    except ValueError:
        return float(default)
    return value if value > 0 else float(default)


def _plain_text(value):
    """Strip a leaked JSON envelope from one line (``{"text":"…"}``, #393)."""
    text = str(value or "").strip()
    for _ in range(2):
        if not text.startswith("{"):
            break
        try:
            item = json.loads(text)
        except (ValueError, RecursionError):
            break
        inner = item.get("text") if isinstance(item, dict) else None
        if not isinstance(inner, str) or not inner.strip():
            break
        text = inner.strip()
    if _JSON_TEXT_HEAD.match(text):
        # Truncated payloads cannot be parsed; drop only the envelope itself.
        text = _JSON_TEXT_HEAD.sub("", text).rstrip('"} \t\r\n')
    return text


def _compact(text):
    """Spoken characters only: what an echo repeats, without its punctuation."""
    return _NON_SPEECH.sub("", text)


def _same_speech(a, b, similarity):
    if not a or not b:
        return False
    if a == b:
        return True
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) >= 5 and short in long:  # a recognizer may return one fragment
        return True
    return SequenceMatcher(None, a, b).ratio() >= similarity


class PlaybackGate:
    """``is the assistant talking aloud now`` as this conversation can observe it.

    ``clock`` is injectable so tests advance time instead of sleeping. One
    asyncio loop per app: no lock, no threads, no network.
    """

    def __init__(self, clock=time.monotonic, *, chars_per_second=None, tail=None,
                 echo_ttl=None, max_seconds=None, similarity=None):
        self._clock = clock
        self.chars_per_second = chars_per_second or _env_float("KUNYU_HOME_CHAT_SPEECH_CPS", 4.6)
        self.tail = tail if tail is not None else _env_float("KUNYU_HOME_CHAT_PLAYBACK_TAIL", .35)
        self.echo_ttl = echo_ttl if echo_ttl is not None else _env_float("KUNYU_HOME_CHAT_ECHO_TTL", 6.0)
        self.max_seconds = max_seconds or _env_float("KUNYU_HOME_CHAT_PLAYBACK_CAP", 30.0)
        self.similarity = similarity if similarity is not None else _env_float(
            "KUNYU_HOME_CHAT_ECHO_SIMILARITY", .72)
        self._until = {}   # key -> playback end (monotonic seconds)
        self._cursor = {}  # key -> end of the last queued sentence
        self._recent = {}  # key -> deque[(spoken text, echo deadline)]
        self._counts = {"self_playback": 0, "barge_in": 0, "passed": 0}

    # A new turn proves the previous playback ended or was interrupted.
    def start_turn(self, key):
        self._cursor.pop(key, None)
        self._until.pop(key, None)
        self._recent.pop(key, None)

    def clear(self, key):
        self.start_turn(key)

    def note_sentence(self, key, text, seconds=None):
        """Queue one sentence the assistant is about to read aloud."""
        compact = _compact(_plain_text(text))
        if not compact:
            return
        now = self._clock()
        start = max(now, self._cursor.get(key, now))
        if isinstance(seconds, (int, float)) and seconds > 0:
            length = float(seconds)
        else:
            length = len(compact) / self.chars_per_second
        end = start + min(length, self.max_seconds) + self.tail
        self._cursor[key] = end
        self._until[key] = end
        recent = self._recent.setdefault(key, deque(maxlen=12))
        recent.append((compact, end + self.echo_ttl))

    def speaking(self, key):
        return self._clock() < self._until.get(key, 0.0)

    def stats(self):
        return dict(self._counts)

    def _echo(self, key, compact, now):
        recent = self._recent.get(key)
        if not recent or not compact:
            return False
        while recent and recent[0][1] <= now:
            recent.popleft()
        return any(_same_speech(compact, text, self.similarity) for text, _ in recent)

    def decide(self, key, text):
        """Return ``(action, text)``: pass | barge_in | self_playback.

        An explicit stop word still interrupts; everything else received while
        the assistant is speaking (or echoing what it just said) is dropped.
        """
        text = _plain_text(text)
        compact = _compact(text)
        if compact and BARGE_IN.fullmatch(compact):
            self.clear(key)
            self._counts["barge_in"] += 1
            return "barge_in", text
        now = self._clock()
        if now < self._until.get(key, 0.0) or self._echo(key, compact, now):
            self._counts["self_playback"] += 1
            return "self_playback", ""
        self._counts["passed"] += 1
        return "pass", text


async def _opening_wav_header(reader):
    """Read to the first PCM sample; never look for 'data' inside metadata."""
    riff = await reader.readexactly(12)
    if riff[:4] != b"RIFF" or riff[8:] != b"WAVE":
        raise ValueError
    fmt = None
    # FFmpeg commonly writes LIST/INFO between fmt and data. Treating that
    # as an unsupported codec would synthesize the same clause a second time.
    # Bound both reads and iteration, including empty chunks and odd padding.
    budget = 16 * 1024
    for _ in range(18):  # fmt, data and at most 16 metadata chunks
        kind, size = struct.unpack("<4sI", await reader.readexactly(8))
        if kind == b"data":
            if fmt is None:
                raise ValueError
            return (*fmt, size)
        if kind == b"fmt ":
            if fmt is not None:
                raise ValueError
            if size != 16:
                return None
            fmt = struct.unpack("<HHIIHH", await reader.readexactly(size))
        elif kind in (b"LIST", b"JUNK"):
            padded = size + size % 2
            budget -= padded + 8
            if budget < 0:
                raise ValueError
            await reader.readexactly(padded)
        else:
            return None  # preserve preview for other WAV layouts
    raise ValueError


async def _opening_audio(request, client, text, event, *, speak=None):
    """Stream a short opening clause on the existing authorized turn.

    No extra round trip or cross-request audio cache. The programme chooses the
    voice, never the browser. Older deployments continue to use WAV preview.
    """
    opt = request.app.get("opt")
    if (getattr(opt, "tts", "") != "omnitts" or len(text) > 40 or
            os.getenv("KUNYU_HOME_CHAT_STREAM_AUDIO", "1") != "1"):
        return False
    try:
        from av import AudioFrame, AudioResampler
    except ImportError:  # reduced deployments can still preview a complete WAV
        return False
    from server.programme_routes import _tts_base
    from server import programme_state
    from tts.voice_guard import require_voice

    base = _tts_base(request)
    if not base:
        return False
    saved = await asyncio.to_thread(programme_state.load)
    voice = require_voice(saved.get("voice") or getattr(opt, "REF_FILE", ""))
    # Never ask the Omni engine for response_format=pcm. Only unpack the
    # service's validated WAV response; do not change the meeting's settings.
    payload = {"input": text.strip(), "voice": voice, "response_format": "wav",
               "stream": True, "stream_format": "audio"}
    initial = getattr(opt, "omni_tts_initial_codec_chunk_frames", 0)
    if isinstance(initial, int) and initial > 0:
        payload["initial_codec_chunk_frames"] = initial
    # The public deployment can take >10 s before the first byte of a
    # 40-character answer. Stay within the UI budget, not an 8 s read cap.
    timeout = aiohttp.ClientTimeout(total=25, sock_connect=3)
    await event("synthesizing")
    async with client.post(base + "/v1/audio/speech", json=payload, timeout=timeout,
                           allow_redirects=False) as res:
        if res.status in (400, 415, 422, 501):
            return False  # a non-streaming provider rejected the extra fields
        if res.status != 200:
            raise ValueError
        reader = res.content
        try:
            header = await _opening_wav_header(reader)
        except asyncio.IncompleteReadError as exc:
            raise ValueError from exc
        if header is None:
            return False
        # Only mono/stereo PCM16 WAV can use this fast path. Do not play
        # arbitrary data as PCM. Inline frames always contain whole samples.
        encoding, channels, rate, bps, align, bits, size = header
        width = 2 * channels
        if (rate not in (16000, 24000, 48000) or channels not in (1, 2)
                or (encoding, bps, align, bits) != (1, rate * width, width, 16)):
            return False
        maximum = min(1024 * 1024, rate * width * 20)
        # Streamed WAV may have no final length until EOF.
        known = size not in (0, 0xFFFFFFFF)
        if known and (size > maximum or size % width):
            raise ValueError
        # Match the worklet's 16 kHz clock. A single filter spans packet
        # boundaries and preserves anti-phase stereo. Even with SSE/base64,
        # a 24 kHz WAV now costs less bandwidth than a full preview.
        layout = "mono" if channels == 1 else "stereo"
        converter = AudioResampler(format="s16", layout=layout, rate=16000)
        if speak is not None:
            text = speak(text, size / (rate * width) if known else None)
        await event("opening", text=text, channels=channels,
                    seconds=size / (rate * width) if known else 0)
        total = initial = 0
        first = None
        pending = bytearray()
        packet = 2400 * width  # 150 ms; never encode plane padding
        while True:
            try:
                block = await reader.readexactly(rate * width * 4 // 25)
                eof = False
            except asyncio.IncompleteReadError as exc:
                block, eof = exc.partial, True
            total += len(block)
            if total > maximum or total % width or (known and total > size):
                raise ValueError
            if block:
                frame = AudioFrame(format="s16", layout=layout, samples=len(block) // width)
                frame.sample_rate = rate
                frame.planes[0].update(block)
                for out in converter.resample(frame):
                    pending.extend(bytes(out.planes[0])[:out.samples * width])
            if eof:
                if not total or (known and size != total):
                    raise ValueError
                for out in converter.resample(None):
                    pending.extend(bytes(out.planes[0])[:out.samples * width])
            # A codec can emit ~1 s immediately, then run below real time.
            # Don't let the browser mistake one burst split into SSE packets
            # for sustained speed. Once EOF is received only the link matters.
            now = time.monotonic()
            if first is None:
                first = now
            elapsed = now - first
            if elapsed < .06:
                initial = total
            pace = None if reader.is_eof() else round((total - initial) / (rate * width * max(.06, elapsed)), 3)
            while len(pending) >= packet or (eof and pending):
                await event("audio", samples=base64.b64encode(pending[:packet]).decode("ascii"), pace=pace)
                del pending[:packet]
            if eof:
                break
        await event("audio-end")
        return True


async def _stream_turn(request, client, url, headers, payload, *, audio=False, gate=None, key=""):
    response = web.StreamResponse(headers={
        "Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-store, no-transform",
        "X-Accel-Buffering": "no",
    })
    await response.prepare(request)

    async def event(name, **data):
        packet = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        await response.write(f"event: {name}\ndata: {packet}\n\n".encode())

    def speak(text, seconds=None):
        text = _plain_text(text)
        if gate is not None and text:
            gate.note_sentence(key, text, seconds=seconds)
        return text

    async def generate():
        async with client.post(url, json={**payload, "stream": True}, allow_redirects=False,
                               headers=headers) as res:
            if res.status != 200:
                raise ValueError
            # Only the opening turn (system + user), never a continuation
            # after an interruption or a provider that returned a full JSON reply.
            messages = payload["messages"]
            early = (res.content_type == "text/event-stream" and len(messages) == 2
                     and bool(_EXPLICIT_QUESTION.search(messages[-1]["content"])))
            # Also pipeline the immediately following clause: otherwise a
            # short opening followed by a longer sentence can create dead air.
            # Sequential, at most one speculative synth, never a whole queue.
            inline = 2 if audio else 0
            async for text in _sentences(res, early_question=early):
                if inline:
                    try:
                        if await _opening_audio(request, client, text, event, speak=speak):
                            inline -= 1
                            continue
                    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
                        await event("error", stage="voice", error="语音暂时不可用。")
                        return
                    inline = 0
                await event("sentence", text=speak(text))
        await event("done")

    # aiohttp doesn't cancel handlers by default when a browser goes away.
    # Heartbeats also wake a blocking HTTP relay while the model is silent.
    task = asyncio.create_task(generate())
    try:
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=.25)
            if done:
                break
            if not request.transport or request.transport.is_closing():
                return response
            await response.write(b": keepalive\n\n")
        try:
            await task
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError,
                KeyError, IndexError, RecursionError):
            if gate is not None:
                gate.clear(key)
            await event("error", error="对话模型暂时没有回应。")
    except ConnectionError:
        if gate is not None:
            gate.clear(key)
        pass  # interrupted by the local user
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return response


def _log_entry_decision(request, allowed):
    """KUNYU_ENTRY_DEBUG=1: exactly one WARNING per entry check.

    Fixed fields, origin-only Referer: never the full URL, query, token or
    cookie value. Disabled by default (silent unless the env var is ``1``).
    """
    if os.environ.get("KUNYU_ENTRY_DEBUG") != "1":
        return
    raw_origin = (request.headers.get("Origin") or "").strip()
    origin = "null" if raw_origin.lower() == "null" else (http_origin(raw_origin) or "-")
    site = " ".join((request.headers.get("Sec-Fetch-Site") or "").split())[:20] or "-"
    referer = http_origin(request.headers.get("Referer")) or "-"
    ua = " ".join((request.headers.get("User-Agent") or "").split())[:60] or "-"
    logger.warning(
        "home_chat_entry voice=%s site=%s origin=%s referer=%s cookie=%s allowed=%s ua=%s",
        "1" if request.headers.get("X-Kunyu-Voice-Chat") == "1" else "0",
        site,
        origin,
        referer,
        "1" if request.cookies.get(ENTRY_COOKIE) else "0",
        "1" if allowed else "0",
        ua,
    )


def setup_home_voice_chat(app, authorized, configured_token, *, playback_gate=None):
    slot = asyncio.Semaphore(2)
    recent = deque()  # bounded to 50 model requests/minute/process
    trusted = []
    # No-token LAN installations must opt in to specific private socket peers.
    # A reverse-proxy peer is safe to list only behind its own access control.
    private = [ipaddress.ip_network(s) for s in ("127.0.0.0/8", "10.0.0.0/8",
               "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7")]
    for value in os.getenv("KUNYU_HOME_CHAT_TRUSTED_CIDRS", "").split(",")[:32]:
        try:
            network = ipaddress.ip_network(value.strip(), strict=True)
        except ValueError:
            continue
        if any(network.version == p.version and network.subnet_of(p) for p in private):
            trusted.append(network)

    def peer(request):
        sock = request.transport.get_extra_info("peername") if request.transport else None
        try:
            return ipaddress.ip_address(sock[0]) if sock else None
        except (ValueError, TypeError, IndexError):
            return None

    playback = playback_gate if playback_gate is not None else PlaybackGate()
    app["home_chat_gate"] = playback  # /api/asr reads it for wav_name == "home-chat"

    def gate_key(request):
        address = peer(request)
        return str(address) if address else ""

    def result(status, **data):
        return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})

    relay_key = os.environ.get("KUNYU_HOME_CHAT_RELAY_KEY", "")
    relay_key = bytes.fromhex(relay_key) if re.fullmatch(r"[a-f0-9]{64}", relay_key) else None
    relay_started = time.time_ns()
    seen = {}  # loopback private grants only; no keys or content retained
    proof_window = 15_000_000_000
    # Old-browser fallback is opt-in: configured public origins only, never Host.
    allowed_entry_origins = entry_origins()

    async def relay_authorized(request):
        if not relay_key or peer(request) not in (ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1")):
            return False
        proofs = request.headers.getall("X-Kunyu-Voice-Proof", [])
        if len(proofs) != 1 or len(proofs[0]) != 117:
            return False
        match = re.fullmatch(r"([0-9]{19})\.([a-f0-9]{32})\.([a-f0-9]{64})", proofs[0])
        if not match:
            return False
        stamp, nonce, mac = match.groups()
        now = time.time_ns()
        if not max(relay_started, now - proof_window) <= int(stamp) <= now:
            return False
        if (request.method, request.raw_path) == ("GET", "/api/home-chat/access"):
            if request.can_read_body:
                return False
            body = b""
        elif (request.method, request.raw_path) == ("POST", "/api/home-chat/turn"):
            if (request.content_length is None or not 0 <= request.content_length <= 24000
                    or request.headers.get("Content-Encoding", "identity").lower() != "identity"):
                return False
            body = await request.read()
        else:
            return False
        payload = "\n".join(("kunyu-home-voice-v1", request.method, request.raw_path, stamp, nonce,
                              hashlib.sha256(body).hexdigest())).encode("ascii")
        if not hmac.compare_digest(hmac.digest(relay_key, payload, "sha256").hex(), mac):
            return False
        now = time.time_ns()
        if not max(relay_started, now - proof_window) <= int(stamp) <= now:
            return False
        # No await between check & consume. Drop expired entries, never evict unexpired grants.
        for old in [k for k, issued in seen.items() if issued < now - proof_window]:
            del seen[old]
        if nonce in seen or len(seen) >= 256:
            return False
        seen[nonce] = int(stamp)
        return True

    async def access_error(request):
        # Old browsers omit Sec-Fetch-Site; the /kunyu relay rewrites Host, so the
        # fallback must come from configured public origins and a matching Referer.
        allowed = entry_allowed(
                voice_chat=request.headers.get("X-Kunyu-Voice-Chat"),
                site=request.headers.get("Sec-Fetch-Site"),
                origin=request.headers.get("Origin"),
                referer=request.headers.get("Referer"),
                cookie=request.cookies.get(ENTRY_COOKIE),
                allowed_origins=allowed_entry_origins)
        _log_entry_decision(request, allowed)
        if not allowed:
            return result(403, reason="home_entry_required", message="请从本站首页开始对话。")
        if await relay_authorized(request):
            return None
        if configured_token():
            if not authorized(request):
                return result(401, message="请先配置本机的控制令牌。")
        else:
            address = peer(request)
            if not address or not any(address in network for network in trusted):
                return result(403, reason="device_not_enabled", message="管理员尚未为这台设备开放语音对话。")
        return None

    async def access(request):
        denied = await access_error(request)
        return denied if denied is not None else result(200, available=True)

    async def turn(request):
        denied = await access_error(request)
        if denied is not None:
            return denied
        if (request.content_type != "application/json" or request.content_length is None
                or request.content_length > 24000):
            return result(400, message="本轮对话太长或格式不正确。")
        try:
            body = await request.json()
            msgs = body["messages"]
            if not isinstance(msgs, list) or len(msgs) not in (1, 3, 5, 7):
                raise ValueError
            clean = []
            for i, msg in enumerate(msgs):
                role = ("user", "assistant")[i % 2]
                if (not isinstance(msg, dict) or set(msg) != {"role", "content"}
                        or msg["role"] != role or not isinstance(msg["content"], str)
                        or not 1 <= len(msg["content"].strip()) <= 1000):
                    raise ValueError
                clean.append({"role": role, "content": msg["content"].strip()})
        except (ValueError, TypeError, KeyError, RecursionError):
            return result(400, message="本轮对话太长或格式不正确。")
        now = time.monotonic()
        while recent and recent[0][0] <= now - 60:
            recent.popleft()
        client_ip = peer(request)  # do not trust X-Forwarded-For
        if len(recent) >= 50 or sum(addr == client_ip for _, addr in recent) >= 20:
            return result(429, message="对话请求过于频繁，请稍后再试。")
        if slot.locked():
            return result(429, message="对话服务正忙，请稍后再试。")
        try:
            base = os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:18010/v1").rstrip("/")
            parts = urlsplit(base)
            if (parts.hostname not in ("localhost", "127.0.0.1", "::1")
                    or parts.scheme not in ("http", "https") or parts.username or parts.password
                    or parts.query or parts.fragment):
                raise ValueError
        except ValueError:
            return result(503, message="本机对话模型尚未配置。")
        payload = {"model": os.getenv("HOST_LLM_MODEL", "qwen4-35b"), "max_tokens": 450,
                   "chat_template_kwargs": {"enable_thinking": False},
                   "messages": [{"role": "system", "content":
                                 f"你是语音助手{PRESENTER_NAME}。自然简短地回答，适合朗读。你不能控制会议。"}] + clean}
        key = os.getenv("MAGPIE_API_KEY")
        playback_key = gate_key(request)
        playback.start_turn(playback_key)
        recent.append((now, client_ip))
        try:
            async with slot, aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30),
                                                   cookie_jar=aiohttp.DummyCookieJar()) as client:
                url = base + "/chat/completions"
                headers = {"Authorization": "Bearer " + key} if key else {}
                if request.headers.get("Accept", "").strip().lower() == "text/event-stream":
                    return await _stream_turn(request, client, url, headers, payload,
                                              audio=body.get("opening_audio") == "wav-v1",
                                              gate=playback, key=playback_key)
                async with client.post(url, json=payload, allow_redirects=False, headers=headers) as res:
                    if res.status != 200:
                        raise ValueError
                    content = await _json_answer(res)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError, IndexError):
            return result(503, message="对话模型暂时没有回应。")
        return result(200, text=content)

    app.router.add_get("/api/home-chat/access", access)
    app.router.add_post("/api/home-chat/turn", turn)
