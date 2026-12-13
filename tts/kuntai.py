"""KunTai 150 TTS with cloud SenseTime fallback.

Primary: 150 sherpa-onnx vits-melo-tts-zh_en (POST /tts/wav, 44.1 kHz).
Fallback: SenseTime seed-tts-2.0 via tts.sensetime when the 150 service is
unreachable, unhealthy, or a synthesis request fails. A 60 s circuit breaker
prevents every sentence from paying the failed-primary timeout.
"""
import io
import os
import re
import time
from collections import deque
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from urllib.parse import urlsplit

import numpy as np
import requests
import resampy
import soundfile as sf

from registry import register
from tts import status as tts_status
from tts import voice_switch
from tts.base_tts import BaseTTS, State, caption_text, has_pronounceable_text
from utils.logger import logger

TTS_URL = os.getenv("KUNTAI_TTS_URL", "http://127.0.0.1:18802").rstrip("/")
DEFAULT_SID = int(os.getenv("KUNTAI_TTS_SID", "0") or 0)
DEFAULT_SPEED = float(os.getenv("KUNTAI_TTS_SPEED", "1.0") or 1.0)
MAX_PIECE_CHARS = int(os.getenv("KUNTAI_TTS_PIECE_CHARS", "28") or 28)
FALLBACK_COOLDOWN = float(os.getenv("KUNTAI_TTS_FAILOVER_SEC", "60") or 60)
EDGE_VOICE = os.getenv("KUNTAI_EDGE_VOICE", "zh-CN-YunxiaNeural")
# 健康检查正缓存：以前每句都打一次 /healthz（本地隧道约 50–130ms），
# 每句首包都白等一次往返；成功后短时间内直接按可用处理。
HEALTH_TTL = float(os.getenv("KUNTAI_TTS_HEALTH_TTL", "30") or 30)
# 只对读超时重试；连接失败/5xx 仍立即熔断，避免单次抖动把整场切到商汤。
SYNTH_RETRY = max(0, int(os.getenv("KUNTAI_TTS_SYNTH_RETRY", "1") or 1))

BACKEND = "kuntai"

# 商汤云端层是否真的可用：150 上没有 SenseTime key，旧实现在每次降级时都会
# 建插件、发请求、抛异常，每句白付一次失败。这里做一次性判定并把结论缓存，
# 让生效的降级链诚实反映在日志与 BACKEND 上。
_SENSE_AVAILABLE = None


def sense_available() -> bool:
    """True when the SenseTime layer can actually synthesize (key resolvable)."""
    global _SENSE_AVAILABLE
    if _SENSE_AVAILABLE is not None:
        return _SENSE_AVAILABLE
    try:
        from utils.sensetime import get_api_key
        get_api_key()
        _SENSE_AVAILABLE = True
    except Exception as e:  # noqa: BLE001 - missing key is an expected state
        logger.info("[TTS] SenseTime layer disabled (%s); chain is 150 -> Edge", e)
        _SENSE_AVAILABLE = False
    return _SENSE_AVAILABLE


def reset_sense_available(value=None) -> None:
    """Testing hook: forget the cached SenseTime availability."""
    global _SENSE_AVAILABLE
    _SENSE_AVAILABLE = value

# 首片流式：先并行合成前 HEAD 片再开始喂，其余分片用有界 lookahead 并行合成、按序喂。
# 默认 HEAD=1 + 短首片合并：2026-12-04 真 150 测量（tests/baseline/tts_gap_20261204*.json）
# 里只等第 1 片会在 4/11 条多片文本出现 0.17–0.97s 段间欠载；把 <8 字的开头并进首片后
# 同一批文本 0 空档，首声仍明显早于旧“全部合成完再喂”。设 KUNTAI_FIRST_PIECE_FAST=0
# 可回到旧路径；KUNTAI_FIRST_PIECE_HEAD=2 可作为更保守的备选。
FIRST_PIECE_FAST = os.getenv("KUNTAI_FIRST_PIECE_FAST", "1").strip().lower() not in (
    "", "0", "false", "off", "no",
)
FIRST_PIECE_HEAD = max(1, int(os.getenv("KUNTAI_FIRST_PIECE_HEAD", "1") or 1))
LOOKAHEAD_WORKERS = max(1, int(os.getenv("KUNTAI_TTS_LOOKAHEAD", "3") or 3))
# 首片过短（如“各位好，”“欢迎各位，”）时音频只有 0.3–1.1s，追不上第二片的
# 合成时间，HEAD=1 会出现段间欠载。默认把 <8 字的开头并进下一片，再按 HEAD 合成；
# 设 KUNTAI_MERGE_SHORT_HEAD=0 恢复按标点切开的第一片。
MERGE_SHORT_FIRST = os.getenv("KUNTAI_MERGE_SHORT_HEAD", "1").strip().lower() not in (
    "", "0", "false", "off", "no",
)
MIN_FIRST_PIECE_CHARS = max(1, int(os.getenv("KUNTAI_TTS_MIN_FIRST_CHARS", "8") or 8))
# 下一句太长、整句并进来会超过分片上限时，只借到约 14 字（≈2.4s 音频），
# 保证首片自身长度足以覆盖下一片的合成时间，而不是硬塞一个超长首片。
FIRST_PIECE_TARGET = max(
    MIN_FIRST_PIECE_CHARS,
    int(os.getenv("KUNTAI_TTS_FIRST_TARGET", "14") or 14),
)


def current_backend():
    return BACKEND


# 最近一次播报的音频状态：主链+兜底全失败/只吐静音时置错误，成功时清空。
# 状态放在 tts.status 共享模块，omnitts 主链也会写同一份，避免假红条。
# 保留 last_error/_mark_error/_mark_ok 旧名，兼容既有调用与测试。
_LAST_ERROR = None


def last_error():
    return tts_status.last_error()


def _mark_error(msg):
    tts_status.mark_error(msg)


def _mark_ok():
    tts_status.mark_ok()


class TTSConfigError(ValueError):
    """部署错误不能触发主音色熔断或换音色。"""


_URL_ERRORS = (requests.exceptions.MissingSchema, requests.exceptions.InvalidSchema,
               requests.exceptions.InvalidURL)


def _invalid_tts_url():
    # 地址与 requests 异常都可能含凭据，不写进日志、播控状态或异常链。
    message = "KUNTAI_TTS_URL 配置错误：请填写 http:// 或 https:// 开头的服务地址（含主机，不含查询参数或片段）"
    logger.error("[TTS] %s", message)
    _mark_error(message)
    raise TTSConfigError(message) from None


@lru_cache(maxsize=1)
def _tts_base_url(url: str) -> str:
    # 仅预检，不联网。用实际客户端再校验主机格式；允许认证信息、IPv6 和代理路径。
    try:
        parts = urlsplit(url)
        if (parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
                and "?" not in url and "#" not in url and not re.search(r"[\s\\]", url)):
            requests.Request("GET", f"{url}/healthz").prepare()
            return url
    except (ValueError, requests.RequestException):
        pass
    _invalid_tts_url()


@register("tts", "kuntai")
class KuntaiTTS(BaseTTS):
    def __init__(self, opt, parent):
        _tts_base_url(TTS_URL)
        super().__init__(opt, parent)
        self._fallback = None
        self._edge_tts = None
        self._fallback_until = 0.0
        self._primary_ok_until = 0.0
        self._last_primary_error = None
        # 降级换音色只提示一次，避免每句刷日志。
        self._edge_notice_logged = False
        self._cfg_warnings = deque(maxlen=64)

    def flush_talk(self):
        super().flush_talk()
        if self._fallback is not None:
            self._fallback.flush_talk()
        if self._edge_tts is not None:
            self._edge_tts.flush_talk()

    def _warn_cfg(self, field, value, replacement):
        # 按字段和值去重；只记有限个摘要，不保留或打印外部传入的原文。
        kind = type(value).__name__
        if isinstance(value, float):
            value = value.hex()  # 不同 NaN 实例也要去重
        key = (field, kind, hash(value) if isinstance(value, (str, int)) else None)
        if key not in self._cfg_warnings:
            self._cfg_warnings.append(key)
            logger.warning("[TTS] invalid tts.%s (%s); using %s", field, kind, replacement)

    def _cfg(self, textevent):
        cfg = (textevent or {}).get("tts")
        if cfg is None:
            cfg = {}
        elif not isinstance(cfg, Mapping):
            self._warn_cfg("config", cfg, "defaults")
            cfg = {}

        raw_speed = cfg.get("speed", DEFAULT_SPEED)
        try:
            speed = float(raw_speed) if not isinstance(raw_speed, bool) else float("nan")
        except (TypeError, ValueError, OverflowError):
            speed = float("nan")
        if not 0.5 <= speed <= 2.0:
            if not np.isfinite(speed):
                speed = DEFAULT_SPEED if np.isfinite(DEFAULT_SPEED) else 1.0
            speed = min(2.0, max(0.5, speed))
            self._warn_cfg("speed", raw_speed, speed)

        raw_sid = cfg.get("sid", DEFAULT_SID)
        try:
            if isinstance(raw_sid, bool) or (isinstance(raw_sid, float) and not raw_sid.is_integer()):
                raise ValueError("not an integer speaker id")
            sid = int(raw_sid)  # 显式的 0 也是合法音色，不用 or 覆盖
        except (TypeError, ValueError, OverflowError):
            sid = DEFAULT_SID
            self._warn_cfg("sid", raw_sid, sid)
        return speed, sid

    @staticmethod
    def _max_chunks(parts):
        """把单句就超过分片上限的长句按上限切开，避免一片 40+ 字拖慢合成。"""
        for part in parts:
            while len(part) > MAX_PIECE_CHARS:
                yield part[:MAX_PIECE_CHARS]
                part = part[MAX_PIECE_CHARS:]
            if part:
                yield part

    @staticmethod
    def _borrow_prefix(part: str, need: int, room: int) -> int:
        """取 part 的前若干字补足首片，优先在标点后切，不切断 ASCII 词。"""
        limit = min(len(part), room)
        if limit <= 0:
            return 0
        take = min(need, limit)
        for i in range(take, limit):
            if part[i - 1] in "，。；！？、：,.;:!? ":
                return i
        while (
            take < limit
            and part[take - 1].isascii() and part[take - 1].isalnum()
            and part[take].isascii() and part[take].isalnum()
        ):
            take += 1
        return take

    def _split(self, text: str) -> list[str]:
        parts = [p.strip() for p in re.split(r"(?<=[，。；！？,.;!?])", text) if p.strip()]
        if not parts:
            return [text]
        pieces = []
        rest = parts[1:]
        # 太短的开头（“各位好，”“根据目前记录，”）撑不满到下一片合成完成，
        # 默认并进后续首片；下一句太长时只借到 FIRST_PIECE_TARGET 字，留足音频。
        if (
            MERGE_SHORT_FIRST and len(parts) > 1
            and len(parts[0]) < MIN_FIRST_PIECE_CHARS
        ):
            first = parts[0]
            while rest and len(first) < FIRST_PIECE_TARGET:
                nxt = rest[0]
                if len(first) + len(nxt) <= MAX_PIECE_CHARS:
                    first += nxt
                    rest.pop(0)
                    continue
                take = self._borrow_prefix(nxt, FIRST_PIECE_TARGET - len(first), MAX_PIECE_CHARS - len(first))
                first += nxt[:take]
                rest[0] = nxt[take:]
                if not rest[0]:
                    rest.pop(0)
                break
            pieces.append(first)
        else:
            pieces.append(parts[0])
        cur = ""
        for part in self._max_chunks(rest):
            if len(cur) + len(part) <= MAX_PIECE_CHARS:
                cur += part
            else:
                if cur:
                    pieces.append(cur)
                cur = part
        if cur:
            pieces.append(cur)
        # 首片也必须受分片上限约束：无标点/长英文句整段塞进首片会让首包
        # 等一次超长合成（旧 K1 只修了后续分片）。统一在这里硬切。
        return list(self._max_chunks(pieces))

    def _primary_ready(self) -> bool:
        base = _tts_base_url(TTS_URL)
        now = time.time()
        # The fallback window outranks the positive health cache: without this
        # a synth failure is followed by 12 s+12 s timeouts on every sentence.
        if now < self._fallback_until:
            return False
        if now < self._primary_ok_until:
            return True
        try:
            resp = requests.get(f"{base}/healthz", timeout=2)
            data = resp.json()
            if resp.status_code == 200 and bool(data.get("loaded", data.get("ok", True))):
                self._primary_ok_until = now + HEALTH_TTL
                # 主音色回来了：清掉上一轮的换音色授权，下次降级要重新问。
                if voice_switch.get_gate().approved:
                    voice_switch.get_gate().reset()
                return True
        except _URL_ERRORS:
            _invalid_tts_url()
        except Exception as e:
            self._last_primary_error = str(e)
        self._primary_ok_until = 0.0
        self._fallback_until = time.time() + FALLBACK_COOLDOWN
        logger.warning("[TTS] 150 health failed: %s; SenseTime for %.0fs",
                       self._last_primary_error, FALLBACK_COOLDOWN)
        return False

    def _sense(self):
        if not sense_available():
            return None
        if self._fallback is None:
            try:
                from tts.sensetime import SenseTimeTTS
                self._fallback = SenseTimeTTS(self.opt, self.parent)
            except Exception:
                logger.exception("[TTS] cannot init SenseTime fallback:")
        return self._fallback

    def _edge(self):
        if self._edge_tts is None:
            try:
                from tts.edge import EdgeTTS
                self._edge_tts = EdgeTTS(self.opt, self.parent)
            except Exception:
                logger.exception("[TTS] cannot init EdgeTTS fallback:")
        return self._edge_tts

    def _speak_with(self, backend, text, textevent) -> int:
        """Call a fallback plugin and count frames it actually fed."""
        count = [0]
        parent = self.parent
        orig = parent.put_audio_frame

        def put_audio_frame(chunk, ep):
            count[0] += 1
            return orig(chunk, ep)

        parent.put_audio_frame = put_audio_frame
        try:
            # 沿用当前打断状态：用户已 barge-in（self.state=PAUSE）时，
            # 兜底后端不能强制 RUNNING 继续把整句播完。
            backend.state = self.state
            backend.txt_to_audio((text, textevent))
            return count[0]
        except Exception:
            logger.exception("[TTS] %s fallback failed:", type(backend).__name__)
            return count[0]
        finally:
            parent.put_audio_frame = orig

    def _degrade_reason(self) -> str:
        return getattr(self, "_last_primary_error", None) or "150 主音色不可用"

    def _speak_fallback(self, text: str, textevent) -> bool:
        global BACKEND
        if self.state != State.RUNNING:
            return False  # 已被打断：不要再花一次云端/Edge 合成
        # 降级后端必然换音色：是否换由操作者在页面上决定（KUNYU_TTS_VOICE_SWITCH_POLICY）。
        if not voice_switch.get_gate().allow(self._degrade_reason()):
            logger.warning("[TTS] voice switch not allowed; sentence dropped (reason=%s)",
                           self._degrade_reason())
            _mark_error("主音色不可用，按当前策略保持原音色，本句未播")
            return False
        fb = self._sense()
        if fb is not None and self._speak_with(fb, text, textevent) > 0:
            BACKEND = "sensetime"
            _mark_ok()
            return True

        edge = self._edge()
        if edge is not None:
            edge_event = dict(textevent or {})
            edge_tts_cfg = dict(edge_event.get("tts") or {})
            edge_tts_cfg["ref_file"] = EDGE_VOICE
            edge_event["tts"] = edge_tts_cfg
            if self._speak_with(edge, text, edge_event) > 0:
                if not self._edge_notice_logged:
                    logger.warning(
                        "[TTS] degraded to Edge voice %s (主音色 %s) — 音色已改变",
                        EDGE_VOICE, getattr(self.opt, "REF_FILE", "-") or "-",
                    )
                    self._edge_notice_logged = True
                BACKEND = "edge"
                _mark_ok()
                return True
        logger.warning("[TTS] all fallbacks failed; no audio")
        _mark_error("主语音与兜底全部失败，未播出音频")
        return False

    def _synth(self, text, speed, sid):
        base = _tts_base_url(TTS_URL)
        audio = sr = None
        for attempt in range(SYNTH_RETRY + 1):
            try:
                resp = requests.post(
                    f"{base}/tts/wav",
                    json={"text": text, "speed": speed, "sid": sid},
                    timeout=(2, 12),
                )
                if resp.status_code != 200:
                    self._last_primary_error = f"HTTP {resp.status_code}"
                    self._fallback_until = time.time() + FALLBACK_COOLDOWN
                    logger.warning("[TTS] 150 synth HTTP %s; fallback", resp.status_code)
                    return None, None
                audio, sr = sf.read(io.BytesIO(resp.content), dtype="float32")
                if voice_switch.get_gate().approved:
                    voice_switch.get_gate().reset()
                break
            except _URL_ERRORS:
                _invalid_tts_url()
            except requests.Timeout as e:
                # 单次读超时不熔断：150 在排队/抖动时重试一次就能出音频，
                # 立刻熔断会把整场切成商汤音色（旧 K2 回归）。
                if attempt < SYNTH_RETRY:
                    logger.warning("[TTS] 150 synth timeout (%d/%d); retry",
                                   attempt + 1, SYNTH_RETRY + 1)
                    time.sleep(0.2)
                    continue
                self._last_primary_error = str(e)
                self._fallback_until = time.time() + FALLBACK_COOLDOWN
                logger.warning("[TTS] 150 synth timeout; fallback")
                return None, None
            except Exception as e:
                self._last_primary_error = str(e)
                self._fallback_until = time.time() + FALLBACK_COOLDOWN
                logger.warning("[TTS] 150 synth failed: %s; fallback", e)
                return None, None
        if audio is None:
            return None, None
        if audio.ndim > 1:
            audio = audio[:, 0]
        audio = np.clip(audio.astype(np.float32), -1.0, 1.0)
        if sr != self.sample_rate:
            audio = resampy.resample(audio, sr_orig=sr, sr_new=self.sample_rate)
        return audio, sr

    def _send_end(self, text, textevent):
        self.parent.put_audio_frame(
            np.zeros(self.chunk, dtype=np.float32),
            {"status": "end", "text": caption_text(text, textevent), **(textevent or {})},
        )

    def _feed(self, audio, text, textevent, start: bool, end: bool):
        idx = 0
        total = len(audio)
        ended = False
        while idx < total and self.state == State.RUNNING:
            chunk = audio[idx:idx + self.chunk]
            if len(chunk) < self.chunk:
                chunk = np.pad(chunk, (0, self.chunk - len(chunk)))
            ep = {}
            if start and idx == 0:
                ep = {"status": "start", "text": caption_text(text, textevent)}
            elif end and idx + self.chunk >= total:
                ep = {"status": "end", "text": caption_text(text, textevent)}
                ended = True
            ep.update(textevent or {})
            self.parent.put_audio_frame(chunk, ep)
            idx += self.chunk
        return idx, ended

    def _feed_presynth(self, pieces, speed, sid, text, textevent):
        """旧行为：先把整句的所有片段并行合成完，再按顺序喂。

        段间不会因合成产生空档，代价是首声要等全部分片合成完。
        """
        sent_any = False
        ended = False
        total_samples = 0
        src_sr = None
        with ThreadPoolExecutor(max_workers=min(4, len(pieces))) as pool:
            synths = list(pool.map(lambda p: self._synth(p, speed, sid), pieces))
        for ci, (audio, piece_sr) in enumerate(synths):
            if self.state != State.RUNNING:
                break
            src_sr = piece_sr or src_sr
            if audio is None or len(audio) == 0:
                if sent_any:
                    # 前面分片已经播出去了：整句交给兜底会重播一遍，只补 end。
                    logger.warning("[TTS] 150 failed mid-sentence; stop without replay")
                    self._send_end(text, textevent)
                elif self._speak_fallback(text, textevent):
                    logger.warning("[TTS] 150 failed before feed; SenseTime fallback chars=%d", len(text))
                return None
            is_last = ci == len(pieces) - 1
            fed, piece_ended = self._feed(audio, text, textevent, start=not sent_any, end=is_last)
            if fed:
                sent_any = True
                total_samples += fed
            if piece_ended:
                ended = True
        return sent_any, ended, total_samples, src_sr

    def _feed_first_piece_fast(self, pieces, speed, sid, text, textevent):
        """先并行合成前 HEAD 片再开始喂；其余分片有界 lookahead 并行、严格按序喂。

        HEAD=1 时第 1 片可用即喂（首声最快）；HEAD>1 时等前 HEAD 片都合成完再喂，
        首声推迟到 max(前 HEAD 片)，换来段间不因合成等待而欠载。后续分片未就绪时
        阻塞等待，不插入静音或伪造帧；中断（state != RUNNING）时不再喂后续分片。
        合成与喂入都按分片下标顺序，保证不重排、不跳片。
        """
        sent_any = False
        ended = False
        total_samples = 0
        src_sr = None
        head = min(max(1, FIRST_PIECE_HEAD), len(pieces))
        pool = None
        head_pool = None
        pending = deque()
        next_submit = head
        window = max(0, min(LOOKAHEAD_WORKERS, len(pieces) - head))

        def consume(ci, audio, piece_sr):
            nonlocal sent_any, ended, total_samples, src_sr
            src_sr = piece_sr or src_sr
            if audio is None or len(audio) == 0:
                if sent_any:
                    # 前面分片已经播出去了：整句回退会重播一遍，只补 end。
                    logger.warning("[TTS] 150 failed mid-sentence; stop without replay")
                    self._send_end(text, textevent)
                elif self._speak_fallback(text, textevent):
                    logger.warning("[TTS] 150 failed before feed; SenseTime fallback chars=%d", len(text))
                return False
            is_last = ci == len(pieces) - 1
            fed, piece_ended = self._feed(
                audio, text, textevent, start=not sent_any, end=is_last,
            )
            if fed:
                sent_any = True
                total_samples += fed
            if piece_ended:
                ended = True
            return True

        try:
            if window:
                # 先启动后续分片预取，缩短 HEAD 片播完后的等待。
                pool = ThreadPoolExecutor(max_workers=window, thread_name_prefix="kuntai-la")
                while next_submit < len(pieces) and len(pending) < window:
                    pending.append(pool.submit(self._synth, pieces[next_submit], speed, sid))
                    next_submit += 1
            if head > 1:
                head_pool = ThreadPoolExecutor(max_workers=head, thread_name_prefix="kuntai-head")
                head_futs = [head_pool.submit(self._synth, pieces[j], speed, sid) for j in range(head)]
            else:
                head_futs = None

            # 等前 HEAD 片全部就绪后再喂第 1 片，保证这几片之间没有合成空档。
            head_results = []
            for ci in range(head):
                if ci == 0 and head_futs is None:
                    result = self._synth(pieces[0], speed, sid)
                else:
                    try:
                        result = head_futs[ci].result()
                    except TTSConfigError:
                        raise
                    except Exception:
                        logger.exception("[TTS] piece %d synth crashed:", ci)
                        result = (None, None)
                head_results.append(result)
                if self.state != State.RUNNING:
                    break

            for ci, (audio, piece_sr) in enumerate(head_results):
                if self.state != State.RUNNING:
                    break
                if not consume(ci, audio, piece_sr):
                    return None

            for ci in range(head, len(pieces)):
                if self.state != State.RUNNING:
                    break
                fut = pending.popleft()
                try:
                    audio, piece_sr = fut.result()
                except TTSConfigError:
                    if sent_any:
                        self._send_end(text, textevent)
                    raise
                except Exception:
                    logger.exception("[TTS] piece %d synth crashed:", ci)
                    audio, piece_sr = None, None
                while next_submit < len(pieces) and len(pending) < window:
                    pending.append(pool.submit(self._synth, pieces[next_submit], speed, sid))
                    next_submit += 1
                if not consume(ci, audio, piece_sr):
                    return None
        finally:
            for executor in (pool, head_pool):
                if executor is not None:
                    # 中断/回退后立即返回：丢弃在途合成，避免 TTS 线程被超时阻塞。
                    executor.shutdown(wait=False, cancel_futures=True)
        return sent_any, ended, total_samples, src_sr

    def txt_to_audio(self, msg: tuple[str, dict]):
        global BACKEND
        text, textevent = msg
        text = (text or "").strip()
        if not text:
            return
        if not has_pronounceable_text(text):
            logger.info("[TTS] skip non-speech text: %r", text[:20])
            return
        speed, sid = self._cfg(textevent)
        # 降级后端也会读事件里的语速；只改副本，保留未指定字段的后端默认值。
        cfg = (textevent or {}).get("tts")
        if cfg is not None:
            clean = dict(cfg) if isinstance(cfg, Mapping) else {}
            if "speed" in clean:
                clean["speed"] = speed
            if "sid" in clean:
                clean["sid"] = sid
            textevent = {**textevent, "tts": clean}
        pieces = self._split(text)
        t0 = time.time()

        if not self._primary_ready():
            if self._speak_fallback(text, textevent):
                logger.info("[TTS] SenseTime fallback chars=%d", len(text))
            return

        runner = self._feed_first_piece_fast if FIRST_PIECE_FAST else self._feed_presynth
        result = runner(pieces, speed, sid, text, textevent)
        if result is None:
            return  # 已回退到 SenseTime/Edge
        sent_any, ended, total_samples, src_sr = result

        if sent_any and not ended:
            self.parent.put_audio_frame(
                np.zeros(self.chunk, dtype=np.float32),
                {"status": "end", "text": caption_text(text, textevent), **(textevent or {})},
            )
        BACKEND = "kuntai"
        if sent_any and total_samples > 0:
            _mark_ok()
        logger.info(
            "kuntai tts done: %.3fs, audio=%.2fs, pieces=%d, chars=%d, src_sr=%s",
            time.time() - t0, total_samples / self.sample_rate,
            len(pieces), len(text), src_sr,
        )
