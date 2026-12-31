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
import secrets
import time
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from server.home_chat_entry import ENTRY_COOKIE, entry_allowed, entry_origins, http_origin
from utils.logger import logger
from utils.presenter_identity import PRESENTER_NAME


_REPLY_LIMIT = 1000
_LONG_LIMIT = 2000
_MAX_PIECES = 48
_LONG_REQUEST = re.compile(
    r"详细|展开|讲透|长篇|故事|不少于|至少|太短|继续|具体讲|完整.{0,6}(?:讲|说|介绍)|"
    r"[零一二两三四五六七八九十百千万\d]+\s*(?:个)?字|in detail|\d+\s*words", re.I)
_VOICE_PROMPT = (
    f"你是语音助手{PRESENTER_NAME}。自然口语，不用标题和表格。问候、简单问题或要求简答时一两句即可。"
    "解释、比较或建议先给结论，再讲清理由、做法或例子；多个问题逐项答全。"
    "用有标点的短句，说完整再收尾。用户说继续时接着讲，不重复。你不能控制会议。"
)

# Upstream model timeouts (seconds). A slow but continuous stream may outlive
# the old 30s total without being interrupted; only real silence or the overall
# budget stops it. Keep every value bounded because a stream holds one of the
# two model slots.
_MODEL_CONNECT_TIMEOUT = 5.0
_MODEL_FIRST_PACKET_TIMEOUT = 30.0
_MODEL_READ_IDLE_TIMEOUT = 20.0
_MODEL_STREAM_TOTAL_TIMEOUT = 120.0
_MODEL_JSON_TIMEOUT = 30.0


class _IncompleteReply(ValueError):
    """The provider or reply budget cut the answer short, not a normal stop."""


def _finish_reason(choice):
    if not isinstance(choice, dict):
        raise ValueError
    reason = choice.get("finish_reason")
    if reason not in (None, "", "stop", "length"):
        raise ValueError  # never read a tool or filtered output as an answer
    return reason


async def _json_choice(res):
    raw = bytearray()
    async for chunk in res.content.iter_chunked(4096):
        raw.extend(chunk)
        if len(raw) > 65536:
            raise ValueError
    choice = json.loads(raw)["choices"][0]
    reason = _finish_reason(choice)
    content = choice["message"]["content"]
    if not isinstance(content, str):
        raise ValueError
    content = content.split("</think>")[-1].strip()
    if not content or "<think>" in content:
        raise ValueError
    return _plain_text(content), reason


async def _json_answer(res):
    text, reason = await _json_choice(res)
    if reason == "length" or len(text) > _REPLY_LIMIT:
        raise _IncompleteReply
    return text


async def _model_deltas(res, *, byte_limit=512 * 1024, first_timeout=None, idle_timeout=None):
    """OpenAI-compatible streaming chat; never read reasoning/tool deltas aloud."""
    if res.content_type == "application/json":  # provider ignored stream=True
        text, reason = await _json_choice(res)
        yield text
        if reason == "length":
            raise _IncompleteReply
        return
    if res.content_type != "text/event-stream":
        raise ValueError
    total = 0
    lines = res.content.__aiter__()
    timeout = first_timeout
    while True:
        try:
            if timeout is None:
                raw = await anext(lines)
            else:
                raw = await asyncio.wait_for(anext(lines), timeout)
        except StopAsyncIteration:
            break
        if idle_timeout is not None:
            timeout = idle_timeout
        total += len(raw)
        if total > byte_limit or len(raw) > 65536:
            raise ValueError
        if not raw.startswith(b"data:"):
            continue
        value = raw[5:].strip()
        if value == b"[DONE]":
            return
        # readline returns a non-terminated final line on EOF. It can end
        # halfway through JSON or even a UTF-8 character. Never parse or say it.
        if not raw.endswith((b"\n", b"\r")):
            raise _IncompleteReply
        item = json.loads(value)
        choices = item["choices"]
        if choices == []:  # optional usage event
            continue
        choice = choices[0]
        reason = _finish_reason(choice)
        # Some compatible engines send a separate finish-only event.
        delta = choice.get("delta") if reason else choice["delta"]
        text = delta.get("content") if isinstance(delta, dict) else None
        if text is not None and not isinstance(text, str):
            raise ValueError
        if text:
            yield text
        if reason == "length":
            raise _IncompleteReply
    # A dropped stream is not a successful completion, even at the text cap.
    raise _IncompleteReply


# ASR may add a question mark to a fragment such as “请问今天的会议？”.
# Require a question cue as well. This is a pacing hint, not a VAD decision.
_EXPLICIT_QUESTION = re.compile(
    r"(?:[吗呢]|(?:几点|何时|多久|哪里|哪天|多少|什么|怎么|如何)[^，。！？?]{1,14})[？?]$"
)
# Use a real pause after plain Han text; never slice through a name for speed.
_SHORT_OPENING = re.compile(r"[\u3400-\u9fff]{5,8}，")
# A delta can end at the colon in 14:30 or the comma in 1,500.
_OPENING_PAUSE = re.compile(r"(?<!\d)[，,：:](?!\d)")
_SENTENCE_END = re.compile(r"[。！？!?；;\n]|\.(?=\s)")
_WORD_BREAK = re.compile(r"\s|[\u3400-\u9fff](?=[\u3400-\u9fff])")
_THINK_TAGS = ("<think>", "</think>")


def _incomplete_think_tag(text):
    """Only a trailing prefix of an actual think tag is an unfinished tag."""
    for tag in _THINK_TAGS:
        for n in range(1, len(tag)):
            if text.endswith(tag[:n]):
                return True
    return False



def _piece_end(text, sent, count, early_question, limit_chars, continuous):
    """Choose the next TTS boundary, regardless of the model's delta sizes."""
    remaining = (_MAX_PIECES if continuous else 12) - sent - 1
    if not remaining:
        return None  # the last packet is flushed only on a confirmed end
    # Don't use up the entire request budget on tiny early list items, leaving
    # hundreds of characters in the last WAV. Reserve 64 per continuous
    # packet (the streamable preview limit), 128 for legacy replies.
    floor = max(1, limit_chars - count - remaining * (64 if continuous else 128))
    if continuous and sent >= 2:
        # The first follow-up has the least headroom. Prefer an earlier
        # natural pause there, then group short list items for prosody.
        floor = max(floor, 12 if sent == 2 else 24)
    limit = 40 if sent < 2 else max(56, floor + 12)
    if continuous and sent >= 2:
        limit = min(64, max(48, floor + 12))
    end = _SENTENCE_END.search(text, floor - 1)
    if not sent or (continuous and sent == 1):
        pause = (_SHORT_OPENING.match(text) if early_question else None)
        pause = pause or _OPENING_PAUSE.search(text, 9)
        if pause and (not end or pause.end() < end.end()):
            end = pause
    elif continuous and sent == 2:
        pause = _OPENING_PAUSE.search(text, floor - 1)
        if pause and (not end or pause.end() < end.end()):
            end = pause
    if len(text) >= limit and (not end or end.end() > limit):
        # A short second piece can still take the inline playback path. Prefer
        # an actual pause over splitting CJK, never cut through a number/word.
        start = max(floor - 1, 23 if sent < 2 else 36)
        pause = _OPENING_PAUSE.search(text, max(floor - 1, 9), limit)
        word = pause or _WORD_BREAK.search(text, start, limit)
        if word:
            return word.end()
    return end.end() if end else None


async def _sentences(res, *, early_question=False, limit_chars=_REPLY_LIMIT, continuous=False,
                     first_timeout=None, idle_timeout=None):
    """Prefer natural sentences, bounding long follow-ups as well as the opener."""
    pending, hidden, count, sent = "", False, 0, 0
    interrupted = None
    # SSE repeats the provider's envelope for each token.
    deltas = _model_deltas(
        res, byte_limit=1024 * 1024 if limit_chars > _REPLY_LIMIT else 512 * 1024,
        first_timeout=first_timeout, idle_timeout=idle_timeout)
    while True:
        try:
            delta = await anext(deltas)
        except StopAsyncIteration:
            break
        except (_IncompleteReply, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            interrupted = exc
            break
        pending += delta
        overflow = False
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
            # Keep reading through the provider's terminal marker at exactly
            # the cap. Never treat a clipped response as a completed turn.
            if count + len(pending) > limit_chars:
                pending = pending[:limit_chars - count]
                overflow = True
            if _incomplete_think_tag(pending):
                break
            n = _piece_end(pending, sent, count, early_question, limit_chars, continuous)
            if not n:
                break
            piece, pending = pending[:n], pending[n:]
            if piece.strip("。！？!?；;，,：: \t\r\n"):
                yield piece
                count += len(piece)
                sent += 1
        if overflow:
            interrupted = _IncompleteReply()
            break
    if interrupted is not None:
        # The fan-out budget may have batched several complete sentences.
        # Spend the reserved last slot on those, never on an unfinished tail.
        if not hidden and not _incomplete_think_tag(pending) and not any(tag in pending for tag in _THINK_TAGS):
            end = max((m.end() for m in _SENTENCE_END.finditer(pending)), default=0)
            if pending[:end].strip("。！？!?；;，,：: \t\r\n"):
                yield pending[:end]
        raise interrupted
    if hidden or "<think>" in pending or "</think>" in pending:
        raise ValueError
    if pending.strip():
        yield pending.rstrip()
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
_PLAYBACK_HEADER = "X-Kunyu-Playback-Id"
_BACKCHANNEL = re.compile(r"(?:[嗯呃唔噢哦啊呀哈诶哎欸嘿哇]|好的?|是的?|对的?|没错|知道了|明白了|ok|yeah|mhm)+", re.I)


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


def _reply_echo(compact, recent, similarity, *, candidate):
    """Also match a partially transcribed fragment, including across clauses."""
    if not compact or not recent:
        return False
    if any(_same_speech(compact, s, similarity) for s in recent):
        return True
    if not candidate and len(compact) < 5:
        # After playback a short answer ("不", "继续") is not speaker echo
        # simply because those characters occur *inside* a long sentence.
        return False
    spoken = "".join(recent)
    if compact in spoken:
        return True
    if not 5 <= len(compact) <= 160:
        return False
    # Anchor one same-sized window, rather than aligning with the whole reply.
    # One common ASR substitution in an excerpt otherwise evades the ratio test.
    match = SequenceMatcher(None, compact, spoken, autojunk=False).find_longest_match()
    if match.size < 2:
        return False
    start = max(0, match.b - match.a)
    window = spoken[start:start + len(compact)]
    return SequenceMatcher(None, compact, window, autojunk=False).ratio() >= similarity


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
        self._turns = {}  # (peer, random reply id) -> cleanup timer, never an access grant

    def open_reply(self, peer):
        """Called only AFTER the normal authorized, rate-limited turn checks."""
        if len(self._turns) >= 512:
            return None
        key = (peer, secrets.token_hex(16))
        self._expire_later(key, 75)
        return key

    def _expire_later(self, key, seconds):
        old = self._turns.pop(key, None)
        if old is not None:
            old.cancel()
        self._turns[key] = asyncio.get_running_loop().call_later(seconds, self.clear, key)

    def resolve_reply(self, peer, reply_id):
        if isinstance(reply_id, str) and len(reply_id) == 32 and (peer, reply_id) in self._turns:
            return (peer, reply_id)
        return None

    def candidate_fields(self, peer, config):
        """Correlate an ASR final, including empty/error finals, with the exact probe."""
        key = self.resolve_reply(peer, config.get("playback_id"))
        if not key or config.get("barge_candidate") is not True:
            return {}
        fields = {"playback_id": key[1]}
        seq = config.get("candidate_id")
        if type(seq) is int and 0 < seq < 2**31:
            fields["candidate_id"] = seq
        return fields

    def decide_home(self, peer, text, config):
        """No change to old clients. A v1 probe never resets another reply."""
        key = self.resolve_reply(peer, config.get("playback_id"))
        candidate = config.get("barge_candidate") is True
        finished = config.get("playback_finished") is True
        if not candidate and "playback_id" not in config:
            return self.decide(peer, text)
        text = _plain_text(text)
        compact = _compact(text).casefold()
        if key is None or (candidate and finished):
            # An old *finished* marker may follow long silence. Do not reuse or
            # reset a legacy tab's IP-scoped state; stale probes always fail shut.
            if (finished and not candidate and compact and not self.speaking(peer)
                    and not self._echo(peer, _compact(text), self._clock())):
                self._counts["passed"] += 1
                return "pass", text
            self._counts["self_playback"] += 1
            return "self_playback", ""
        if BARGE_IN.fullmatch(compact):
            # Keep recent content for late speaker returns after the stop.
            self._until.pop(key, None)
            self._counts["barge_in"] += 1
            return "barge_in", text
        # Timing alone cannot establish the source. Compare *all* emitted phrases
        # for this reply: a recognition result may straddle a TTS sentence break
        # or arrive after the estimated playout window on a slow device.
        recent = [s.casefold() for s, _ in self._recent.get(key, ())]
        echo = _reply_echo(compact, recent, self.similarity, candidate=candidate)
        weak = len(compact) < 2 or _BACKCHANNEL.fullmatch(compact)
        if (echo or not compact or (candidate and weak) or
                (self.speaking(key) and not (candidate or finished))):
            self._counts["self_playback"] += 1
            return "self_playback", ""
        self._counts["passed"] += 1
        return "pass", text

    # A new turn proves the previous playback ended or was interrupted.
    def start_turn(self, key):
        self._cursor.pop(key, None)
        self._until.pop(key, None)
        self._recent.pop(key, None)

    def clear(self, key):
        timer = self._turns.pop(key, None)
        if timer is not None:
            timer.cancel()
        self.start_turn(key)

    def cancel_stream(self, key):
        """After a browser tap keep the echo tail of already emitted phrases."""
        if key in self._turns and self._recent.get(key):
            self._until.pop(key, None)
            self._expire_later(key, self.echo_ttl + 30)
        else:
            self.clear(key)

    def note_sentence(self, key, text, seconds=None):
        """Queue one sentence the assistant is about to read aloud."""
        if isinstance(key, tuple) and key not in self._turns:
            return  # its socket already closed; late synthesis must not re-arm it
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
        recent = self._recent.setdefault(key, deque(maxlen=_MAX_PIECES))
        recent.append((compact, end + self.echo_ttl))
        if key in self._turns:
            self._expire_later(key, max(75, min(450, end - now + 45)))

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


async def _opening_audio(request, client, text, event, *, speak=None, previous=None, preview_voice=None):
    """Stream one clause on an authorized turn or a voice-checked preview.

    No extra round trip or cross-request audio cache. The programme chooses the
    voice, never the browser. Older deployments continue to use WAV preview.
    """
    opt = request.app.get("opt")
    if (getattr(opt, "tts", "") != "omnitts" or len(text) > (64 if preview_voice else 40) or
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
    voice = preview_voice
    if voice is None:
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
    if previous is None:
        await event("synthesizing")
    async with client.post(base + "/v1/audio/speech", json=payload, timeout=timeout,
                           allow_redirects=False) as res:
        if previous is not None:
            # Let aiohttp apply backpressure to the next WAV. Only the current
            # clause may write to SSE or register speech for echo suppression.
            await previous
            await event("synthesizing")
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
        if known and size > maximum and preview_voice and not size % width:
            return False  # keep the existing long-WAV path before any PCM is sent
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


def _sse_response():
    return web.StreamResponse(headers={
        "Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-store, no-transform",
        "X-Accel-Buffering": "no",
    })


async def _write_event(response, name, data, *, then_done=False):
    packet = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    wire = f"event: {name}\ndata: {packet}\n\n".encode()
    if then_done:
        wire += b"event: done\ndata: {}\n\n"
    await response.write(wire)


async def stream_preview(request, text, voice):
    """Negotiate a single bounded follow-up without holding the model slot.

    Return None only for an unsupported stream, before committing any SSE.
    A dropped stream must never cause the browser to replay a partial clause.
    """
    response = _sse_response()
    started = time.monotonic()
    declared_duration = sent_done = False

    async def event(name, **data):
        nonlocal declared_duration, sent_done
        if name == "synthesizing":
            return
        if name == "opening":
            declared_duration = data.get("seconds", 0) > 0
            await response.prepare(request)
        if name == "audio-end":
            data["synthesis_ms"] = round((time.monotonic() - started) * 1000)
            if declared_duration:
                # _opening_audio only emits audio-end after the declared WAV
                # byte count is verified and conversion has finished. Older
                # clients still get done in the very same response write.
                data["final_pcm"] = "verified-v1"
                await _write_event(response, name, data, then_done=True)
                sent_done = True
                return
        await _write_event(response, name, data)

    async with aiohttp.ClientSession() as client:
        task = asyncio.create_task(_opening_audio(request, client, text, event, preview_voice=voice))
        try:
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=.25)
                if done:
                    break
                if not request.transport or request.transport.is_closing():
                    return response
                if response.prepared:
                    await response.write(b": keepalive\n\n")
            if not await task:
                return None
            if not sent_done:
                await event("done")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
            if not response.prepared:
                raise web.HTTPBadGateway(text="语音暂时不可用。")
            if request.transport and not request.transport.is_closing():
                await event("error", stage="voice")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    return response


async def _stream_turn(request, client, url, headers, payload, *, audio=False, gate=None, key="",
                       continuous=False, prefetch=False, limit_chars=_REPLY_LIMIT):
    response = _sse_response()
    if isinstance(key, tuple):
        response.headers[_PLAYBACK_HEADER] = key[1]
    await response.prepare(request)

    async def event(name, **data):
        await _write_event(response, name, data)

    delivered = False

    def speak(text, seconds=None):
        nonlocal delivered
        text = _plain_text(text)
        delivered = delivered or bool(text)
        if gate is not None and text:
            gate.note_sentence(key, text, seconds=seconds)
        return text

    class VoiceFailure(Exception):
        pass

    async def synthesize(text, send, previous=None):
        try:
            return await _opening_audio(request, client, text, send, speak=speak, previous=previous)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            raise VoiceFailure from exc

    async def send_opening(pieces):
        first = await anext(pieces)
        started = asyncio.Event()

        async def first_event(name, **data):
            await event(name, **data)
            if continuous and name == "audio":
                started.set()

        opening = asyncio.create_task(synthesize(first, first_event))
        opening.add_done_callback(lambda _: started.set())
        try:
            await started.wait()
            if opening.done() and not await opening:
                await event("sentence", text=speak(first))
                return
            # Only one speculative request. Neither a model error nor an
            # unavailable second WAV should truncate a healthy first WAV.
            second = await anext(pieces, None)
            if not second:
                return
            third_job = asyncio.create_task(anext(pieces, None)) if prefetch else None
            hinted = False

            async def second_event(name, **data):
                nonlocal hinted
                if not hinted and third_job is not None and third_job.done() and not third_job.cancelled() and name == "audio":
                    if third_job.exception() is None and third_job.result():
                        text = _plain_text(third_job.result())
                        proposed = {"prefetch_text": text, **data}
                        packet = json.dumps(proposed, ensure_ascii=False, separators=(",", ":"))
                        # Do not expand a legal pre-existing frame past the client's cap.
                        if 0 < len(text) <= 64 and len(f"event: {name}\ndata: {packet}".encode("utf-8")) <= 13000:
                            data = proposed
                            hinted = True
                await event(name, **data)

            try:
                if not await synthesize(second, second_event, previous=opening):
                    await opening
                    await event("sentence", text=speak(second))
                third = await third_job if third_job is not None else None
                if third:
                    await event("sentence", text=speak(third))
            finally:
                if third_job is not None:
                    if not third_job.done():
                        third_job.cancel()
                    await asyncio.gather(third_job, return_exceptions=True)
        except asyncio.CancelledError:
            opening.cancel()
            raise
        finally:
            await opening

    async def generate():
        started = time.monotonic()
        async with client.post(url, json={**payload, "stream": True}, allow_redirects=False,
                               headers=headers) as res:
            if res.status != 200:
                raise ValueError
            # Only the opening turn (system + user), never a continuation
            # after an interruption or a provider that returned a full JSON reply.
            messages = payload["messages"]
            early = (res.content_type == "text/event-stream" and len(messages) == 2
                     and bool(_EXPLICIT_QUESTION.search(messages[-1]["content"])))
            first = max(0.001, _MODEL_FIRST_PACKET_TIMEOUT - (time.monotonic() - started))
            pieces = _sentences(res, early_question=early, continuous=continuous,
                                limit_chars=limit_chars, first_timeout=first,
                                idle_timeout=_MODEL_READ_IDLE_TIMEOUT)
            if audio:
                try:
                    await send_opening(pieces)
                except VoiceFailure:
                    await event("error", stage="voice", error="语音暂时不可用。")
                    return
            async for text in pieces:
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
                if gate is not None and isinstance(key, tuple):
                    gate.cancel_stream(key)
                return response
            await response.write(b": keepalive\n\n")
        try:
            await task
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError,
                KeyError, IndexError, RecursionError) as exc:
            if isinstance(exc, _IncompleteReply) or (
                    delivered and isinstance(exc, (aiohttp.ClientError, asyncio.TimeoutError))):
                # Let already-sent audio drain. Its echo window still matters.
                await event("error", stage="incomplete", error="这段回答没有说完。")
            else:
                if gate is not None:
                    gate.cancel_stream(key)
                await event("error", error="对话模型暂时没有回应。")
    except ConnectionError:
        if gate is not None:
            gate.cancel_stream(key)
        pass  # interrupted by the local user
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return response


def _log_entry_decision(request, allowed, reason="ok"):
    """One redacted entry line per check: INFO when allowed, WARNING when denied.

    Allowed lines stay opt-in (``KUNYU_ENTRY_DEBUG=1``); refusals always log so a
    refused entry stays diagnosable without turning debug on. Fixed fields,
    origin-only Referer: never the full URL, query, token or cookie value.
    """
    if allowed and os.environ.get("KUNYU_ENTRY_DEBUG") != "1":
        return
    raw_origin = (request.headers.get("Origin") or "").strip()
    origin = "null" if raw_origin.lower() == "null" else (http_origin(raw_origin) or "-")
    site = " ".join((request.headers.get("Sec-Fetch-Site") or "").split())[:20] or "-"
    referer = http_origin(request.headers.get("Referer")) or "-"
    ua = " ".join((request.headers.get("User-Agent") or "").split())[:60] or "-"
    (logger.info if allowed else logger.warning)(
        "home_chat_entry voice=%s site=%s origin=%s referer=%s cookie=%s allowed=%s reason=%s ua=%s",
        "1" if request.headers.get("X-Kunyu-Voice-Chat") == "1" else "0",
        site,
        origin,
        referer,
        "1" if request.cookies.get(ENTRY_COOKIE) else "0",
        "1" if allowed else "0",
        reason,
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
        if not allowed:
            _log_entry_decision(request, False, "home_entry_required")
            return result(403, reason="home_entry_required", message="请从本站首页开始对话。")
        if await relay_authorized(request):
            _log_entry_decision(request, True, "relay")
            return None
        if configured_token():
            if not authorized(request):
                _log_entry_decision(request, False, "control_token")
                return result(401, message="请先配置本机的控制令牌。")
        else:
            address = peer(request)
            if not address or not any(address in network for network in trusted):
                _log_entry_decision(request, False, "device_not_enabled")
                return result(403, reason="device_not_enabled", message="管理员尚未为这台设备开放语音对话。")
        _log_entry_decision(request, True)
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
            streaming = request.headers.get("Accept", "").strip().lower() == "text/event-stream"
            continuous = body.get("reply_mode") == "continuous" and streaming
            if not isinstance(msgs, list) or len(msgs) not in (1, 3, 5, 7):
                raise ValueError
            clean = []
            for i, msg in enumerate(msgs):
                role = ("user", "assistant")[i % 2]
                if (not isinstance(msg, dict) or set(msg) != {"role", "content"}
                        or msg["role"] != role or not isinstance(msg["content"], str)
                        or not 1 <= len(msg["content"].strip()) <= (
                            _LONG_LIMIT if continuous and role == "assistant" else _REPLY_LIMIT)):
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
        long_reply = continuous and _LONG_REQUEST.search(clean[-1]["content"])
        prompt = _VOICE_PROMPT
        if continuous:
            prompt += "第一句直接切入主题。按用户要求的篇幅展开，故事要有情节和结尾，不用先承诺字数。"
        payload = {"model": os.getenv("HOST_LLM_MODEL", "qwen4-35b"),
                   "max_tokens": 2400 if long_reply else (900 if continuous else 450),
                   "chat_template_kwargs": {"enable_thinking": False},
                   "messages": [{"role": "system", "content": prompt}] + clean}
        key = os.getenv("MAGPIE_API_KEY")
        playback_key = gate_key(request)
        if body.get("playback_gate") == "v1":
            playback_key = playback.open_reply(playback_key)
            if playback_key is None:
                return result(429, message="对话服务正忙，请稍后再试。")
        playback.start_turn(playback_key)
        recent.append((now, client_ip))
        try:
            timeout = aiohttp.ClientTimeout(
                total=_MODEL_STREAM_TOTAL_TIMEOUT if streaming else _MODEL_JSON_TIMEOUT,
                sock_connect=_MODEL_CONNECT_TIMEOUT,
                sock_read=(_MODEL_FIRST_PACKET_TIMEOUT if streaming else _MODEL_JSON_TIMEOUT))
            async with slot, aiohttp.ClientSession(timeout=timeout,
                                                   cookie_jar=aiohttp.DummyCookieJar()) as client:
                url = base + "/chat/completions"
                headers = {"Authorization": "Bearer " + key} if key else {}
                if streaming:
                    return await _stream_turn(request, client, url, headers, payload,
                                              audio=body.get("opening_audio") == "wav-v1",
                                              continuous=continuous, limit_chars=_LONG_LIMIT if long_reply else _REPLY_LIMIT,
                                              gate=playback, key=playback_key,
                                              prefetch=(continuous and body.get("opening_audio") == "wav-v1"
                                                        and body.get("preview_prefetch") == "v1"
                                                        and os.environ.get("KUNYU_HOME_PREVIEW_PREFETCH") == "1"))
                async with client.post(url, json=payload, allow_redirects=False, headers=headers) as res:
                    if res.status != 200:
                        raise ValueError
                    content = await _json_answer(res)
        except _IncompleteReply:
            if isinstance(playback_key, tuple):
                playback.clear(playback_key)
            return result(503, reason="incomplete", message="这段回答没有说完，请重试。")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError, IndexError):
            if isinstance(playback_key, tuple):
                playback.clear(playback_key)
            return result(503, message="对话模型暂时没有回应。")
        reply = result(200, text=content)
        if isinstance(playback_key, tuple):
            playback.note_sentence(playback_key, content)
            reply.headers[_PLAYBACK_HEADER] = playback_key[1]
        return reply

    app.router.add_get("/api/home-chat/access", access)
    app.router.add_post("/api/home-chat/turn", turn)
