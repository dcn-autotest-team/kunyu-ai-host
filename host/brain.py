"""Agenda-driven meeting host brain: transcript in, host lines out."""
import copy
import hashlib
import json
import os
import queue
import re
import tempfile
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
from pathlib import Path

import requests
import warnings
from urllib3.exceptions import InsecureRequestWarning

from host import llm_pool
from host.closing_lines import closing_line
from utils.presenter_identity import (KUNYU_WAKE_ALIASES, PRESENTER_ALIASES,
                                      PRESENTER_NAME, WAKE_WORD_FOLLOWERS)
from host import vocab
from utils.logger import logger
from utils import trace
from utils.llm_compat import qa_context_limit, thinking_off_extra_body, truncate_context

try:
    from host.kb import get_provider
    from host.kb.answer import answer_with_kb
except Exception:  # KB is optional; a broken pack must not stop the host
    get_provider = None
    answer_with_kb = None

try:
    from host.floor import FloorState
except Exception:  # floor is experimental; a broken module must not stop the host
    FloorState = None

from host.speech_first import speech_first_text

try:
    from host.minutes.engine import MinutesEngine
except Exception:  # structured minutes are optional; legacy minutes still work
    MinutesEngine = None

SERVER = os.getenv("HOST_SERVER_URL", "http://127.0.0.1:8010")

# 回环 HTTPS 用自签证书且只在本机，verify=False 的告警每轮询一次会刷满日志
warnings.filterwarnings("ignore", category=InsecureRequestWarning)


def local_post(path, payload, timeout=10):
    """POST 到本服务自己的回环 API。

    服务启用 HTTPS（config.yaml ssl_cert/ssl_key）时基地址必须是 https://：
    明文 HTTP 打到 TLS 端口会被直接断开，之前会误报成
    "sessionid not found; connect the web page first"。自签证书只在本机回环，
    关掉证书校验。
    """
    base = SERVER.rstrip("/")
    return requests.post(base + path, json=payload, timeout=timeout,
                         verify=not base.startswith("https"))


# Snapshot the environment once: app.py calls load_dotenv() after importing
# modules, and tests need to verify module constants against what brain saw.
_ENV_AT_IMPORT = dict(os.environ)

LLM_BASE = os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:3425/v1")
LLM_MODEL = os.getenv("HOST_LLM_MODEL", "npu/deepseek-v41-flash-1214-w4a8")
# 主持音色：默认交给 TTS 插件自己的 REF_FILE（config.yaml），只有显式设
# HOST_TTS_VOICE 时才逐句覆盖。这样换克隆音色只改 config.yaml，不会被旧默认覆盖。
TTS_VOICE = os.getenv("HOST_TTS_VOICE", "").strip()
# Only send the line kind to /human when the fixed-line cache is enabled;
# with the flag unset the payload is byte-for-byte the legacy one.
FIXED_CACHE_HINT = _ENV_AT_IMPORT.get("HOST_FIXED_CACHE", "0").strip().lower() not in (
    "", "0", "false", "off", "no",
)
MINUTES_DIR = Path(os.getenv("HOST_MINUTES_DIR", "meeting_host/minutes"))

DEFAULT_AGENDA = [
    {"title": "开场与议程说明", "minutes": 2},
    {"title": "项目进展同步", "minutes": 5},
    {"title": "风险确认", "minutes": 5},
    {"title": "下一步排期", "minutes": 3},
    {"title": "收尾", "minutes": 2},
]

HOST_NAMES = (*PRESENTER_ALIASES, *KUNYU_WAKE_ALIASES,
              "小鲲", "小克", "小氪", "小客", "小柯", "晓克", "主持人")

# 口令按独立分句识别；讨论中提到“下一项”或“散会”仍属于会议内容。
ADDRESS = re.compile(r"^(?:好[的]?|那么|那个)?[，,、 ]*(?:" + "|".join(HOST_NAMES) +
                     r")(?=[，,、：: ]|" + "|".join(WAKE_WORD_FOLLOWERS) + r"|$)")
COMMAND_PREFIX = r"(?:(?:好[的]?|然后|那么|那|我们|咱们|请你|请|现在|就)[、，, ]*)*"
ADVANCE_COMMAND = re.compile(COMMAND_PREFIX + r"(?:进入|转到|切到|开始)?(?:下一项|下一个议题)(?:吧|了)?")
CLOSE_COMMAND = re.compile(COMMAND_PREFIX + r"(?:散会|结束会议|今天就到这里)(?:吧|了)?")
STOP_COMMAND = re.compile(COMMAND_PREFIX + r"(?:我)?(?:先停一下|停一下|先停|等一下|打断一下|打断)")
_HANDOFF_NAMES = "|".join(map(re.escape, ("主持人", *PRESENTER_ALIASES)))
HANDOFF = re.compile(COMMAND_PREFIX + r"(?:我的发言结束了|我的发言完毕|我[讲说]完了|我就[讲说]到这里|"
                     rf"以上是我的(?:汇报|发言)|交给(?:{_HANDOFF_NAMES})(?:了)?|请(?:{_HANDOFF_NAMES})(?:接着|继续)主持)")
AGENDA_REQUEST = re.compile(r"(?:请你|麻烦你|请|你)?(?:先)?(?:介绍|说说|讲讲|过|梳理|列)(?:一下)?(?:今天的?|本次会议的?)?(?:会议)?议程"
                            r"|(?:今天的?|本次会议的?)?(?:会议)?议程(?:是什么|有哪些|怎么安排的?)")
ANSWER_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="host-answer")


def _setting_float(env, name, default):
    """Parse one float env override; unset/invalid keeps the shipped default.

    Called at import time, so a typo in the deployment env must not stop the
    host from starting: invalid values are logged and ignored.
    """
    raw = env.get(name)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return float(default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        logger.warning("[HOST] invalid %s=%r; using %s", name, raw, default)
        return float(default)


def _setting_int(env, name, default):
    raw = env.get(name)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return int(default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        logger.warning("[HOST] invalid %s=%r; using %s", name, raw, default)
        return int(default)


# ── meeting state snapshot / restart resume (feature-gated, default off) ──
# HOST_STATE_RESUME=0 (unset) keeps exactly the legacy behavior: no directory
# is created, no snapshot is read or written, and no worker thread is started.
STATE_VERSION = 1
STATE_MAX_TRANSCRIPT = 200
STATE_MAX_HOST_LOG = 100
STATE_MAX_TEXT = 1200
STATE_MIN_WRITE_GAP = 2.0


def host_state_resume_enabled():
    return os.getenv("HOST_STATE_RESUME", "0").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _state_setting_float(name, default):
    return _setting_float(os.environ, name, default)


def _state_setting_int(name, default):
    return _setting_int(os.environ, name, default)


def _state_text(value):
    """Cap one transcript/host-log line so a single giant final cannot fill the file."""
    text = str(value or "")
    return text if len(text) <= STATE_MAX_TEXT else text[:STATE_MAX_TEXT]


def _state_snapshot_name(meeting_id):
    """File stem for one meeting id; simple ids keep the literal <meeting_id>.json.

    Meeting ids may come from operator input. Path separators / '..' are not
    allowed through; such ids get a readable prefix plus a hash suffix so two
    different ids cannot collide.
    """
    mid = str(meeting_id or "default").strip() or "default"
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", mid) and mid not in (".", ".."):
        return mid
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", mid).strip("._-")[:48] or "meeting"
    return safe + "-" + hashlib.sha1(mid.encode("utf-8")).hexdigest()[:8]


def _atomic_write_bytes(path, data):
    """tmp file + fsync + rename: a reader never sees a half-written snapshot."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                    dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        # Best effort: make the rename durable across a machine power loss.
        try:
            dir_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class HostStateStore:
    """Lightweight per-meeting snapshots under data/host_state/<meeting_id>.json."""

    def __init__(self, directory=None, max_bytes=None, max_age=None):
        self.directory = Path(directory or os.getenv("HOST_STATE_DIR", "data/host_state"))
        self.max_bytes = int(
            max_bytes if max_bytes is not None
            else _state_setting_int("HOST_STATE_MAX_BYTES", 256 * 1024)
        )
        self.max_age = float(
            max_age if max_age is not None
            else _state_setting_float("HOST_STATE_MAX_AGE", 6 * 3600)
        )
        self.last_error = ""

    def path_for(self, meeting_id):
        return self.directory / (_state_snapshot_name(meeting_id) + ".json")

    @staticmethod
    def _encode(payload):
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def _fit(self, payload):
        """Trim oldest transcript/log entries until the JSON fits the byte cap."""
        if self.max_bytes <= 0:
            return None
        data = self._encode(payload)
        while len(data) > self.max_bytes:
            lists = [(key, payload.get(key)) for key in
                     ("transcript", "host_log", "unresolved")
                     if isinstance(payload.get(key), list) and payload.get(key)]
            if not lists:
                return None
            key, items = max(lists, key=lambda kv: len(kv[1]))
            payload[key] = items[:len(items) // 2]
            data = self._encode(payload)
        return data

    def save(self, snapshot):
        """Write one snapshot atomically. Never raises into the meeting path."""
        try:
            payload = dict(snapshot or {})
            payload["version"] = STATE_VERSION
            payload["meeting_id"] = str(payload.get("meeting_id") or "default")
            payload.setdefault("saved_at", time.time())
            payload.setdefault("saved_at_iso", datetime.now().isoformat(timespec="seconds"))
            data = self._fit(payload)
            if data is None:
                logger.warning("[HOST] state snapshot skipped: size limit %d bytes",
                               self.max_bytes)
                return False
            _atomic_write_bytes(self.path_for(payload["meeting_id"]), data)
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = str(exc)
            logger.warning("[HOST] state snapshot write failed: %s", exc)
            return False

    def load(self, meeting_id):
        """Return a resumable snapshot or None; corrupt/stale/ended files are ignored."""
        path = self.path_for(meeting_id)
        try:
            stat = path.stat()
            if not path.is_file():
                return None
            if self.max_bytes > 0 and stat.st_size > self.max_bytes:
                logger.warning("[HOST] state snapshot ignored (too large): %s", path)
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                logger.warning("[HOST] state snapshot ignored (not an object): %s", path)
                return None
            if int(data.get("version") or 0) != STATE_VERSION:
                logger.warning("[HOST] state snapshot ignored (unsupported version): %s", path)
                return None
            if str(data.get("meeting_id") or "") != str(meeting_id or "default"):
                logger.warning("[HOST] state snapshot ignored (meeting_id mismatch): %s", path)
                return None
            if str(data.get("state") or "") not in ("discussing", "closing"):
                logger.info("[HOST] state snapshot not resumable (state=%s): %s",
                            data.get("state"), path)
                return None
            if not isinstance(data.get("agenda"), list) or not data["agenda"]:
                logger.warning("[HOST] state snapshot ignored (empty agenda): %s", path)
                return None
            saved_at = float(data.get("saved_at") or stat.st_mtime)
            if self.max_age > 0 and time.time() - saved_at > self.max_age:
                logger.warning("[HOST] state snapshot ignored (stale %.0fs): %s",
                               time.time() - saved_at, path)
                return None
            return data
        except FileNotFoundError:
            return None
        except Exception as exc:
            logger.warning("[HOST] state snapshot ignored (%s): %s", path, exc)
            return None


def phase1a_constants(env=None):
    """Phase 1a latency knobs with the pre-Phase-1a defaults.

    Production sets 0.2/0.5/0.2/1 in .env; with the variables unset the values
    are exactly today's constants, so a restart is behavior-neutral.
    """
    env = os.environ if env is None else env
    return {
        "TURN_GAP": _setting_float(env, "HOST_TURN_GAP", 1.2),
        "SETTLE_SECONDS": _setting_float(env, "HOST_SETTLE_SECONDS", 2.5),
        "POLL_INTERVAL_SECONDS": _setting_float(env, "HOST_POLL_INTERVAL", 0.5),
        "END_CONFIRM_POLLS": _setting_int(env, "HOST_END_CONFIRM_POLLS", 2),
    }


_PHASE1A = phase1a_constants(_ENV_AT_IMPORT)
TURN_GAP = _PHASE1A["TURN_GAP"]  # 交棒后给下一位自然接话的时间（秒）

# 回放录音或门控漏音里会出现主持人自己的声音；不能当成会议发言，
# 否则旧录音里的“进入下一项”会被当成新指令，主持人越说越乱
HOST_ECHO_MARKERS = (
    "各位好，我是本次会议",
    "这一项还有什么补充",
    # 「没有的话，我们进入下一项」是用户最常见的推进口令，不能当回声丢弃：
    # 主持人自己不说这句话（见 on_final 的 ADVANCE_COMMAND）。
    "要推进到下一项就说一声",
    "接下来进入第",
    "今天的会议到这里",
    "已经把结论和待办整理到纪要",
    # #251 起收尾话术按本次实际产出分支，这几句也必须当回声挡住（WAV 试跑
    # 会把送别词重新转写回来，“散会”会再触发一次 close，虽幂等但白跑一轮）。
    "整理到纪要里",
    "没有识别到结论或待办",
    "没有识别到明确的结论或待办",
    "本项已经进行",
    "本项刚开始",
)

# 页面刷新/断线时旧 session 会被回收：这句主持词先等页面把新画面接回来再播，
# 超时还没有新 session 才放弃（避免"以为说了、现场其实没声"）。
SAY_RETRY_SECONDS = 30.0

# 收尾语播完之后才写纪要并置 closed；等队列/说话落定的上限（秒）。
CLOSE_SETTLE_TIMEOUT = 30.0

# 纪要落账确认失败（超时/异常/引擎未确认）时的中性收尾词：不宣称“没有识别到”，
# 也不宣称已整理出具体条数，只把听众指回最终纪要。
CLOSING_NEUTRAL = (
    f"今天的会议到这里，我是{PRESENTER_NAME}，具体结论与待办请以纪要为准。散会。"
)

# Floor v2（HOST_FLOOR_V2=1）的话权优先级，只传给 FloorState.may_speak，
# 不改变 say 队列的 FIFO 语义：收尾/换项/报时是 P0，回答 P1，追问提示 P2。
# /is_speaking 轮询节奏。默认值即线上行为；抽成常量只为基线压测能改一个参数重跑。
SETTLE_SECONDS = _PHASE1A["SETTLE_SECONDS"]          # 首次轮询前先等 TTS 起播
POLL_INTERVAL_SECONDS = _PHASE1A["POLL_INTERVAL_SECONDS"]
END_CONFIRM_POLLS = _PHASE1A["END_CONFIRM_POLLS"]     # 连续几次 false 才算播完（抗 TTS 欠载空档）
NO_START_GIVE_UP_SECONDS = 4.0
# ASR final 常在播报收尾后才到（固定回放里只晚 0.6–0.7s，会随 TTS 时长抖动
# 让 yield/interrupt 消失）。播报自然结束后保留一小段宽限，仍按“刚刚还在说”处理。
SPEECH_END_GRACE_SECONDS = 2.0
FLOOR_PRIORITIES = {
    "closing": 0,
    "advance": 0,
    "time_check": 0,
    "answer": 1,
    "prompt": 2,
}
DEFAULT_FLOOR_PRIORITY = 1
KB_PREFETCH_TTL_S = 300
KB_PREFETCH_MAX_QUERIES = 3


def _env_on(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def floor_priority(kind) -> int:
    return FLOOR_PRIORITIES.get(kind, DEFAULT_FLOOR_PRIORITY)


def _citation_text(citations):
    parts = []
    for item in citations or []:
        loc = item.get("title") or "资料"
        if item.get("section"):
            loc += " › " + item["section"]
        parts.append(f"[资料{item.get('n')}] {loc}")
    return "；".join(parts)


class SessionUnavailable(RuntimeError):
    """LiveTalking 会话已不在（典型场景：页面刷新或关闭了 WebRTC 连接）。"""


def _done_when(value):
    """Accept a list, or a '；'/newline/| separated string, as done criteria."""
    if isinstance(value, (list, tuple)):
        parts = [str(x).strip() for x in value]
    else:
        parts = re.split(r"[；;\n|]", str(value or ""))
    return [p for p in parts if p]


def _agenda_item(title, minutes, raw=None):
    raw = raw if isinstance(raw, dict) else {}
    item = {"title": title, "minutes": max(1, minutes), "status": "pending"}
    goal = str(raw.get("goal") or "").strip()
    if goal:
        item["goal"] = goal
    done = _done_when(raw.get("done_when"))
    if done:
        item["done_when"] = done
    owner = str(raw.get("owner") or "").strip()
    if owner:
        item["owner"] = owner
    try:
        timebox = int(raw.get("timebox_min") or 0)
    except Exception:
        timebox = 0
    if timebox > 0:
        item["timebox_min"] = timebox
    # Optional conference fields. They are only used when present, so an
    # agenda without them keeps the exact legacy behavior.
    for key in ("id", "speaker", "speaker_title", "script", "cue", "notes",
                "type", "start_at", "voice"):
        value = str(raw.get(key) or "").strip()
        if value:
            item[key] = value
    return item


def _previous_agenda_indices(old, new):
    """Reserve explicit cue IDs first; old editors send only titles."""
    by_id = defaultdict(deque)
    for idx, item in enumerate(old):
        if item.get("id"):
            by_id[item["id"]].append(idx)
    matched = [None] * len(new)
    used = set()
    for idx, item in enumerate(new):
        choices = by_id.get(item.get("id"))
        if choices:
            matched[idx] = choices.popleft()
            used.add(matched[idx])
    by_title = defaultdict(deque)
    for idx, item in enumerate(old):
        if idx not in used:
            by_title[item["title"]].append(idx)
    for idx, item in enumerate(new):
        if not item.get("id") and by_title[item["title"]]:
            matched[idx] = by_title[item["title"]].popleft()
    return matched


def _agenda_from(value, default=True):
    if isinstance(value, list) and value:
        items = []
        for item in value:
            if isinstance(item, dict):
                title = str(item.get("title") or "").strip()
                minutes = int(item.get("minutes") or 5)
            else:
                title = str(item).strip()
                minutes = 5
            if title:
                items.append(_agenda_item(title, minutes, item))
        if items:
            return items
    if isinstance(value, str) and value.strip():
        items = []
        for line in value.splitlines():
            if not line.strip():
                continue
            parts = line.split("|")
            title = parts[0].strip()
            minutes = int(parts[1]) if len(parts) > 1 and parts[1].strip().isdigit() else 5
            items.append({"title": title, "minutes": max(1, minutes), "status": "pending"})
        if items:
            return items
    if not default:
        return []
    return [dict(item, status="pending") for item in DEFAULT_AGENDA]


_SPEECH_ORIGIN = ContextVar("meeting_host_speech_origin", default=None)


def _origin_generation(host):
    origin = _SPEECH_ORIGIN.get()
    return origin[1] if origin is not None and origin[0] is host else host._speech_generation


def _speech_producer(method):
    """Keep the generation in which synchronous work started, including nested calls."""
    @wraps(method)
    def guarded(self, *args, **kwargs):
        origin = _SPEECH_ORIGIN.get()
        if origin is not None and origin[0] is self:
            return method(self, *args, **kwargs)
        token = _SPEECH_ORIGIN.set((self, self._speech_generation))
        try:
            return method(self, *args, **kwargs)
        finally:
            _SPEECH_ORIGIN.reset(token)
    return guarded


class _SpeechEntry(tuple):
    """Preserve the legacy seven tuple fields for trace and queue observers."""
    def __new__(cls, values, generation, cue_dispatch=None, voice=""):
        entry = super().__new__(cls, values)
        entry.generation = generation
        entry.cue_dispatch = cue_dispatch
        entry.voice = voice or ""
        return entry


class MeetingHost:
    # Immutable initial values; each real meeting owns its generation from construction.
    _speech_generation = 0
    # Operator intent only. Normal ASR partials change _turn_id but do not cancel a cue.
    _cue_epoch = 0
    _standby = False

    def __init__(self, sessionid, agenda=None, meeting_id=None, event=None, start_at=0,
                 *, defer_registration=False):
        self.sessionid = sessionid
        self.meeting_id = str(meeting_id or os.getenv("KB_DEFAULT_MEETING", "default"))
        # ASR 客户端在每次转写时读本进程术语表（全局 + 本会）；brain 构造是
        # "这一场会是谁"唯一确定的地方，所以在这里登记当前会议（#324）。
        if not defer_registration:
            vocab.set_active_meeting(self.meeting_id)
        # Conference pack (optional). Empty dict means the legacy behavior.
        self.event = dict(event) if isinstance(event, dict) else {}
        # Explicit agenda wins; event.agenda is only a fallback for API
        # callers that send a pack without a separate agenda list.
        raw_agenda = agenda
        if (not raw_agenda) and isinstance(self.event.get("agenda"), list) \
                and self.event["agenda"]:
            raw_agenda = self.event["agenda"]
        self.agenda = _agenda_from(raw_agenda)
        self._refresh_host_scripts()
        try:
            self.start_at = max(0, int(start_at or 0))
        except (TypeError, ValueError):
            self.start_at = 0
        self.state = "idle"
        self.current = 0
        if self.start_at and self.agenda:
            self.current = min(self.start_at, len(self.agenda) - 1)
            for index, item in enumerate(self.agenda):
                item["status"] = ("skipped" if index < self.current
                                  else "active" if index == self.current
                                  else "pending")
        self.transcript = []
        self.host_log = []
        self._speech_rewrite_cache = {}
        self.unresolved = []
        self.last_citations = []
        self.partial = ""
        self.last_voice_at = time.time()
        self._turn_id = 0
        # #244：最近一次被接受的 final（turn_id, agenda_index）；partial 不动它，
        # 打断/新的一句 final 会让它失效，`_has_floor` 用它判定答案还能不能播。
        self._last_final_turn = None
        self.prompt_count = 0   # 本轮议程已提示次数
        self.item_started_at = None
        self._last_advance_at = 0.0   # 防抖：一次误听连喊两句“下一项”会跳项
        # State snapshot worker state. Kept in every host so feature-off hosts
        # have no extra threads and no file I/O.
        self._state_thread = None
        self._state_stop = threading.Event()
        self._state_wake = threading.Event()
        self._state_write_lock = threading.Lock()
        self._last_state_write_at = 0.0
        self._state_snapshot_enabled = True
        self.started_at = None
        self.run_id = None
        self.closed_at = None
        self.minutes_path = ""
        self.error = None
        self.kb = None
        self.kb_error = ""
        self.minutes_engine = None
        if MinutesEngine and os.getenv("HOST_MINUTES_DISABLED", "0").strip().lower() not in (
            "1", "true", "yes", "on"
        ):
            try:
                self.minutes_engine = MinutesEngine(
                    meeting_id=self.meeting_id,
                    agenda=self.agenda,
                    root=MINUTES_DIR,
                    **({"defer_registration": True} if defer_registration else {}),
                    llm=llm_pool.get_pool(),  # 提取器要的是 openai-like（.chat.completions），不是 _Chat 门面
                )
            except Exception as exc:
                logger.warning("[HOST] structured minutes disabled: %s", exc)
        if get_provider and os.getenv("KB_ENABLED", "1") not in ("0", "false", "off"):
            try:
                self.kb = get_provider()
            except Exception as exc:
                self.kb_error = str(exc)[:200]
                logger.warning("[HOST] KB disabled: %s", exc)
        # HOST_FLOOR_V2 未设置时只建对象、不启用任何新逻辑，行为与旧版完全一致。
        self.floor_v2 = bool(FloorState) and _env_on("HOST_FLOOR_V2")
        self.floor = FloorState() if FloorState else None
        self._speaking = False
        self._speaking_until = 0.0
        self._speaking_ended_at = 0.0
        # Set when the current line is preempted (interrupt/yield). _wait_speaking_done
        # waits on it, so an interrupt before the first /is_speaking poll cannot
        # leave the say-worker blocked for the full 10s empty-poll window.
        self._speech_stop = threading.Event()
        # Conference console flags (default off -> legacy behavior).
        self._muted = False
        self._standby = False
        self._speech_generation = 0
        self._standby_transition = threading.Lock()
        self._floor_owner = None
        self._floor_voice = ""
        self.base_voice = ""
        self._floor_cue_dispatch = None
        self._closing = False
        self._minutes_written = False
        self._close_finalized = False
        self._close_settled = threading.Event()
        # 可重入：_finalize_close 持锁调 write_minutes，后者也要用同一守卫。
        # 整个收尾期间只在“落定之后”短暂持有，不含秒级等待。
        self._finalize_lock = threading.RLock()
        self._lock = threading.Lock()
        self._say_queue = queue.Queue()
        self._speech_worker_closed = False
        self._worker = threading.Thread(target=self._say_worker, name="host-say", daemon=True)
        self._worker.start()

    def _refresh_host_scripts(self):
        """Keep custom opening/closing/scripts available to the echo guard."""
        lines = []
        for key in ("opening", "closing"):
            value = str(self.event.get(key) or "").strip()
            if value:
                lines.append(value)
        for item in self.agenda:
            value = str(item.get("script") or "").strip()
            if value:
                lines.append(value)
        self._host_scripts = lines

    def _looks_like_host_script(self, text):
        """A scripted host line must not be treated as a new voice command.

        The runner already feeds silence to ASR while the host speaks, but
        that gate is bypassed in WAV rehearsal mode. This guard is only active
        when the event pack contains scripts, so legacy meetings are unchanged.
        """
        if not getattr(self, "_host_scripts", None):
            return False

        def norm(value):
            return re.sub(r"[^\w一-鿿]", "", str(value or "").lower())

        heard = norm(text)
        if len(heard) < 6:
            return False
        for line in self._host_scripts:
            script = norm(line)
            if len(script) >= 6 and script in heard:
                return True
        return False

    # ── lifecycle ─────────────────────────────────────────────
    @_speech_producer
    def start(self, *, opening_guard=None):
        if opening_guard is not None:
            vocab.set_active_meeting(self.meeting_id)
        self.started_at = time.time()
        self.run_id = f"{self.meeting_id}:{int(self.started_at)}"
        trace.begin_meeting(self.run_id, meeting_id=self.meeting_id,
                            sessionid=self.sessionid, started_at=self.started_at)
        self.item_started_at = self.started_at
        self.state = "discussing"
        if not (0 <= self.current < len(self.agenda)):
            self.current = 0
        self.agenda[self.current]["status"] = "active"
        cue_voice = str(self.agenda[self.current].get("voice") or "").strip()
        # 后台预热 KB 索引，不阻塞开场白；失败只记日志。
        self._kb_warm_async()
        opening = str(self.event.get("opening") or "").strip()
        # host-rundown maps the first enabled cue's approved narration to script.
        # Keep explicit event openings, legacy starts and mid-agenda resumes unchanged.
        if (not opening and self.current == 0 and self.event.get("rundown_id")
                and self.event.get("plan_sha256") and self.agenda[0].get("id")):
            opening = str(self.agenda[0].get("script") or "").strip()
        if not opening:
            if self.current == 0:
                titles = "、".join(a["title"] for a in self.agenda)
                opening = (
                    f"各位好，我是本次会议的 AI 主持{PRESENTER_NAME}。今天有{len(self.agenda)}项议程：{titles}。"
                    f"现在开始第一项：{self.agenda[0]['title']}，预计{self.agenda[0]['minutes']}分钟。"
                )
            else:
                titles = "、".join(a["title"] for a in self.agenda[self.current:])
                item = self.agenda[self.current]
                opening = (
                    f"各位好，我是本次会议的 AI 主持{PRESENTER_NAME}。接下来从第{self.current + 1}项继续："
                    f"{titles}。现在开始第{self.current + 1}项：{item['title']}，"
                    f"预计{item['minutes']}分钟。"
                )
        if opening_guard is None:
            if cue_voice:
                self.speak(opening, kind="opening", voice=cue_voice)
            else:
                self.speak(opening, kind="opening")
        else:
            if cue_voice:
                self.speak(opening, kind="opening", cue_dispatch=opening_guard, voice=cue_voice)
            else:
                self.speak(opening, kind="opening", cue_dispatch=opening_guard)
        self._start_state_worker()

    def stop(self):
        if self.state != "closed":
            # 阻塞等收尾语播完再写纪要并置 closed；若另一调用者已在收尾，
            # close_meeting 内部会等待它落定（_minutes_written 守卫防双写）。
            self.close_meeting(wait=True)
        trace.end_meeting(self.run_id)
        # 等写纪要真的落定后才释放 say worker；等待超时时不能把仍在写纪要的
        # 收尾流程甩掉（否则 finalize 还会用到已关闭的 worker/状态线程）。
        with self._lock:
            finalized = self._close_finalized or self.state == "closed"
        if finalized:
            self.release_speech_worker()
        else:
            threading.Thread(
                target=self._release_after_close,
                name="host-stop-release",
                daemon=True,
            ).start()

    def _release_after_close(self):
        while not self._await_close_settled(0.05):
            if self._speech_worker_closed:
                return
            with self._lock:
                if self.state == "closed":
                    break
        self.release_speech_worker()

    def release_speech_worker(self):
        with self._lock:
            if not self._speech_worker_closed:
                self._speech_worker_closed = True
                self._say_queue.put(None)
        self._stop_state_worker()

    # ── state snapshot / restart resume ──────────────────────
    def _meeting_key(self):
        """The per-run key (session dir), not the reusable client meeting_id."""
        engine = getattr(self, "minutes_engine", None)
        store = getattr(engine, "store", None)
        return str(getattr(store, "meeting_key", "") or "")

    def _state_payload(self):
        now = time.time()
        with self._lock:
            host_log = []
            for item in self.host_log[-STATE_MAX_HOST_LOG:]:
                if not isinstance(item, dict):
                    continue
                entry = {key: copy.deepcopy(item[key]) for key in
                         ("t", "kind", "citations") if key in item}
                entry["text"] = _state_text(item.get("text"))
                host_log.append(entry)
            meeting_key = self._meeting_key()
            return {
                "version": STATE_VERSION,
                "meeting_id": self.meeting_id,
                "meeting_key": meeting_key,
                "sessionid": self.sessionid,
                "state": self.state,
                "current": self.current,
                "agenda": copy.deepcopy(self.agenda),
                "transcript": [
                    {"t": item.get("t"), "text": _state_text(item.get("text")),
                     "turn_id": item.get("turn_id")}
                    for item in self.transcript[-STATE_MAX_TRANSCRIPT:]
                    if isinstance(item, dict)
                ],
                "host_log": host_log,
                "unresolved": copy.deepcopy(self.unresolved[-20:]),
                "last_citations": copy.deepcopy(self.last_citations[-10:]),
                "turn_id": self._turn_id,
                "prompt_count": self.prompt_count,
                "item_started_at": self.item_started_at,
                "started_at": self.started_at,
                "closed_at": self.closed_at,
                "muted": self._muted,
                "standby": self._standby,
                "closing": self._closing,
                "saved_at": now,
                "saved_at_iso": datetime.now().isoformat(timespec="seconds"),
            }

    def snapshot_state(self):
        """Persist one atomic snapshot. Never raises into the meeting flow."""
        if not self._state_snapshot_enabled or not host_state_resume_enabled():
            return False
        try:
            # Capture and write under the same lock: a later closed snapshot
            # can never be overwritten by an older payload captured earlier.
            with self._state_write_lock:
                payload = self._state_payload()
                ok = HostStateStore().save(payload)
            self._last_state_write_at = time.time()
            return ok
        except Exception as exc:
            logger.warning("[HOST] state snapshot failed: %s", exc)
            return False

    def snapshot_state_soon(self):
        """Coalesced key-event snapshot; a no-op when the feature is off."""
        if (self._state_snapshot_enabled and host_state_resume_enabled()
                and self._state_thread is not None):
            self._state_wake.set()

    def _start_state_worker(self):
        if (not self._state_snapshot_enabled or not host_state_resume_enabled()
                or self._state_thread is not None):
            return
        try:
            # Default 45s is within the 30-60s requirement. The floor of 1s
            # avoids a misconfigured 0 turning into a tight write loop.
            interval = max(1.0, _state_setting_float("HOST_STATE_INTERVAL", 45.0))
            self._state_stop.clear()
            self._state_wake.set()      # first snapshot right after start
            self._state_thread = threading.Thread(
                target=self._state_worker, args=(interval,),
                name="host-state", daemon=True,
            )
            self._state_thread.start()
        except Exception as exc:
            # A snapshot helper must never stop the meeting from starting.
            self._state_thread = None
            logger.warning("[HOST] state snapshot worker failed: %s", exc)

    def _state_worker(self, interval):
        while not self._state_stop.is_set():
            if not host_state_resume_enabled():
                break
            woken = self._state_wake.wait(timeout=interval)
            self._state_wake.clear()
            if self._state_stop.is_set():
                break
            if woken:
                # Coalesce a burst of finals/actions into one write.
                gap = STATE_MIN_WRITE_GAP - (time.time() - self._last_state_write_at)
                if gap > 0 and self._state_stop.wait(gap):
                    break
                self._state_wake.clear()
            self.snapshot_state()

    def _stop_state_worker(self):
        thread = self._state_thread
        if thread is None:
            return
        self._state_stop.set()
        self._state_wake.set()
        if thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._state_thread = None

    def restore_from_snapshot(self):
        """Apply the last same-meeting snapshot; False if none/stale/ended.

        Validation happens before any field is assigned. The runner catches
        exceptions and rebuilds a brand-new MeetingHost, so a corrupt file can
        never leave a half-restored meeting behind.
        """
        if not self._state_snapshot_enabled or not host_state_resume_enabled():
            return False
        data = HostStateStore().load(self.meeting_id)
        if not data:
            return False

        now = time.time()
        try:
            current = int(data.get("current"))
        except (TypeError, ValueError):
            raise ValueError("snapshot current is invalid")
        items = []
        for raw in data.get("agenda") or []:
            if not isinstance(raw, dict) or not str(raw.get("title") or "").strip():
                raise ValueError("snapshot agenda item is invalid")
            try:
                minutes = int(raw.get("minutes") or 5)
            except (TypeError, ValueError):
                raise ValueError("snapshot agenda minutes is invalid")
            item = _agenda_item(str(raw["title"]).strip(), minutes, raw)
            status = str(raw.get("status") or "")
            if status in ("pending", "active", "done", "skipped"):
                item["status"] = status
            items.append(item)
        if not items or not (0 <= current < len(items)):
            raise ValueError("snapshot agenda/current is out of range")
        for index, item in enumerate(items):
            if index == current:
                item["status"] = "active"
            elif item.get("status") == "active":
                item["status"] = "pending"

        transcript = []
        for raw in data.get("transcript") or []:
            if not isinstance(raw, dict):
                continue
            text = _state_text(raw.get("text"))
            if not text.strip():
                continue
            try:
                t = round(float(raw.get("t")), 1)
            except (TypeError, ValueError):
                t = round(now, 1)
            transcript.append({"t": t, "text": text})
        transcript = transcript[-STATE_MAX_TRANSCRIPT:]

        host_log = []
        for raw in data.get("host_log") or []:
            if not isinstance(raw, dict):
                continue
            entry = {"t": raw.get("t"), "kind": str(raw.get("kind") or "host")}
            entry["text"] = _state_text(raw.get("text"))
            if isinstance(raw.get("citations"), list):
                entry["citations"] = copy.deepcopy(raw["citations"][-10:])
            host_log.append(entry)
        host_log = host_log[-STATE_MAX_HOST_LOG:]

        unresolved = data.get("unresolved") if isinstance(data.get("unresolved"), list) else []
        unresolved = copy.deepcopy([x for x in unresolved
                                    if isinstance(x, (str, dict))][-20:])
        citations = data.get("last_citations") if isinstance(data.get("last_citations"), list) else []

        try:
            started_at = float(data.get("started_at") or 0)
        except (TypeError, ValueError):
            started_at = 0.0
        if not (0 < started_at <= now + 60):
            started_at = now
        try:
            item_started_at = float(data.get("item_started_at") or 0)
        except (TypeError, ValueError):
            item_started_at = 0.0
        if not (0 < item_started_at <= now + 60):
            item_started_at = now
        try:
            turn_id = max(len(transcript), int(data.get("turn_id") or 0))
        except (TypeError, ValueError):
            turn_id = len(transcript)
        try:
            prompt_count = max(0, int(data.get("prompt_count") or 0))
        except (TypeError, ValueError):
            prompt_count = 0

        with self._lock:
            self.agenda = items
            self.current = current
            self.transcript = transcript
            self.host_log = host_log
            self.unresolved = unresolved
            self.last_citations = copy.deepcopy(citations[-10:])
            self.state = "discussing"
            self.started_at = started_at
            self.item_started_at = item_started_at
            self.closed_at = None
            self._turn_id = turn_id
            self.prompt_count = prompt_count
            self._last_advance_at = now
            self.last_voice_at = now
            self.partial = ""
            self._speaking = False
            self._speaking_until = 0.0
            self._speaking_ended_at = 0.0
            self._closing = False
            self._muted = bool(data.get("muted"))
            self._standby = bool(data.get("standby"))
            self.host_log.append({
                "t": round(now, 1),
                "kind": "restore",
                "text": "（服务重启：已从状态快照恢复本场会议）",
            })
        self._refresh_host_scripts()
        self.run_id = f"{self.meeting_id}:{int(self.started_at or time.time())}"
        trace.begin_meeting(self.run_id, meeting_id=self.meeting_id,
                            sessionid=self.sessionid, started_at=self.started_at)
        self._kb_warm_async()
        self._start_state_worker()
        self.snapshot_state_soon()
        logger.info("[HOST] state restored from snapshot: meeting_id=%s session=%s "
                    "state=%s current=%d transcript=%d host_log=%d saved_at=%s",
                    self.meeting_id, self.sessionid, self.state, self.current,
                    len(transcript), len(host_log), data.get("saved_at_iso"))
        return True

    # ── inputs ────────────────────────────────────────────────
    def on_delta(self, text):
        with self._lock:
            self.partial = text
            # 有人正在说话（哪怕还没 final），也算“有声音”，避免把 VAD 延迟当成冷场
            if (text or "").strip():
                self._turn_id += 1
                self.last_voice_at = time.time()

    def note_audio_activity(self):
        """输入链路只要收到有声帧就记一次，弥补 VAD 迟迟不给 final 的盲区。"""
        with self._lock:
            # 只记活动时间，不改 turn：逐帧自增会让任何底噪/主持人自己的回放
            # 把正在生成的答案永久作废（_has_floor 只认原 turn），答案静默不播。
            self.last_voice_at = time.time()

    @_speech_producer
    def on_final(self, text):
        text = (text or "").strip()
        if not text:
            return
        # 回放录音/门控漏进来的主持人原话：不记入会议转写，也不触发任何动作
        if any(marker in text for marker in HOST_ECHO_MARKERS):
            logger.info("[HOST] ignore host voice (echo/recording): %s", text)
            return
        # 收音先于 brain.start() 启动：开场前到达的 final 不属于本场会议，
        # 不能提前把 idle 会议“散会”或回答，必须等 state 进入 discussing。
        if self.state != "discussing":
            logger.info("[HOST] ignore final while state=%s: %s", self.state, text[:60])
            return
        now = time.time()
        address = ADDRESS.match(text)
        command_text = text[address.end():] if address else text
        request = command_text.strip(" ，,、：:。！？?!") if address else ""
        parts = [part.strip() for part in re.split(r"[，,。.!！；;：:]", command_text) if part.strip()]
        last = parts[-1] if parts else ""
        with self._lock:
            if self.state in ("closing", "closed"):
                return
            # turn_id 随转写一起下发：前端做声纹识别后可用它回写数据库里的
            # minutes_turns.speaker_*，而不是靠时间戳/文本猜测对应哪一句。
            self._turn_id += 1
            turn = (self._turn_id, self.current)
            self._last_final_turn = turn
            self.transcript.append({"t": round(now, 1), "text": text,
                                    "turn_id": str(self._turn_id)})
            self.partial = ""
            self.last_voice_at = now
            was_speaking = self._speaking
            speaking_ended_at = self._speaking_ended_at
            recently_speaking = (
                not was_speaking
                and speaking_ended_at > 0
                and now - speaking_ended_at <= SPEECH_END_GRACE_SECONDS
            )
            agenda_index = self.current
            agenda_item = (dict(self.agenda[self.current])
                           if 0 <= self.current < len(self.agenda) else {})
            # Persist the accepted final before closing can seal the minutes.
            self._minutes_ingest(turn[0], text, self.transcript[-1]["t"], agenda_index, agenda_item)
        logger.info("[HOST] transcript: %s", text)
        trace.event("asr_final", turn_id=turn[0], t=now, text=text)
        trace.set_current_line(None, turn[0])
        self.snapshot_state_soon()

        # Standby: keep recording the room, but do not auto-answer or act on
        # voice commands. The operator console still drives advance/close.
        with self._lock:
            can_act = self._permits_generation(_origin_generation(self), "host")
        if not can_act:
            logger.info("[HOST] standby: record only")
            return

        operator = self.event.get("operator") or {}
        wake_required = bool(operator.get("wake_word_required"))
        allow_voice_advance = bool(operator.get("allow_voice_advance", True))
        allow_voice_close = bool(operator.get("allow_voice_close", True))

        # A scripted host line that leaks back through ASR (WAV rehearsal) must
        # not trigger a command. Only active when an event pack has scripts.
        if (CLOSE_COMMAND.fullmatch(last) or ADVANCE_COMMAND.fullmatch(last)
                or (parts and STOP_COMMAND.fullmatch(parts[0]))
                or HANDOFF.fullmatch(last)) and self._looks_like_host_script(text):
            logger.info("[HOST] ignore scripted host line: %s", text[:60])
            return

        if CLOSE_COMMAND.fullmatch(last):
            if wake_required and not address:
                return
            if not allow_voice_close:
                return
            self.close_meeting(wait=False)
            return
        if ADVANCE_COMMAND.fullmatch(last):
            if wake_required and not address:
                return
            if not allow_voice_advance:
                return
            # 重复/误听的口令会直接跳掉一整项：2.5s 内只认第一次。
            if time.time() - self._last_advance_at < 2.5:
                return
            self._last_advance_at = time.time()
            self.advance(reason="user")
            return
        if parts and STOP_COMMAND.fullmatch(parts[0]):
            if was_speaking or address or recently_speaking:
                self.interrupt()
            return
        if HANDOFF.fullmatch(last) and self.state == "discussing" and self.prompt_count < 2:
            item = self.agenda[self.current]
            elapsed = now - (self.item_started_at or now)
            if elapsed >= item["minutes"] * 60:
                following = self.agenda[self.current + 1:self.current + 2]
                next_step = f"转到{following[0]['title']}" if following else "收尾"
                line = f"谢谢。这项讨论已经到预定时间了，建议{next_step}。"
            else:
                line = f"谢谢。关于{item['title']}，哪位还有补充？"
            self.prompt_count += 1
            self.speak(line, kind="prompt", turn=turn)
            return
        if self.floor_v2 and self.floor:
            # 附和不动作；只有播报/暂停中的实质句才让出话权（floor 内部幂等）。
            if (self.floor.on_final(text, event_id=(turn[0], text))
                    or (recently_speaking and self.floor.is_substantive(text))):
                self._yield_floor(text)
        elif (was_speaking or recently_speaking) and self._is_substantive(text):
            self._yield_floor(text)
        if request and ("时间" in request or "分钟" in request or "多久" in request) and any(
            word in request for word in ("还剩", "剩多少", "几分钟", "多久", "多长时间", "时间够", "时间到")
        ):
            self.time_check()
        elif AGENDA_REQUEST.fullmatch(request):
            titles = "、".join(item["title"] for item in self.agenda)
            self.speak(f"今天依次讨论{titles}。现在是第{self.current + 1}项，{self.agenda[self.current]['title']}。", kind="answer")
        elif request and (text.endswith(("?", "？")) or any(
            word in request for word in ("吗", "怎么", "为什么", "多少", "是不是", "能不能", "请", "介绍", "建议", "总结")
        )):
            # ThreadPoolExecutor does not carry ContextVars. Capture this line's
            # generation at submit time so a queued job can never execute as a
            # new command after standby/handback or a meeting replacement.
            generation = _origin_generation(self)

            def run_answer():
                token = _SPEECH_ORIGIN.set((self, generation))
                try:
                    if self._permits_generation(generation, "host"):
                        self.answer_question(text, turn)
                finally:
                    _SPEECH_ORIGIN.reset(token)

            ANSWER_WORKER.submit(run_answer)

    def _minutes_ingest(self, turn_id, text, t, agenda_index, agenda_item):
        engine = getattr(self, "minutes_engine", None)
        if not engine:
            return
        try:
            engine.ingest_final(
                turn_id=turn_id, text=text, t=t,
                agenda_index=agenda_index, agenda_item=agenda_item,
            )
        except Exception:
            logger.exception("[HOST] minutes ingest failed:")

    def _minutes_flush(self, reason, agenda_index=None, agenda_title=None, wait=False,
                       timeout=None):
        engine = getattr(self, "minutes_engine", None)
        if not engine:
            return
        try:
            kwargs = {"reason": reason, "agenda_index": agenda_index,
                      "agenda_title": agenda_title, "wait": wait}
            if timeout is not None:
                kwargs["timeout"] = timeout
            return engine.flush_item(**kwargs)
        except Exception:
            logger.exception("[HOST] minutes flush failed:")

    # ── host actions ──────────────────────────────────────────
    BACKCHANNEL = {"嗯", "对", "好", "是", "是的", "没错", "可以", "行", "好的", "嗯嗯", "对对",
                   "继续", "收到", "明白", "好好", "是是", "行行", "可以可以", "好的好的",
                   "明白了", "知道了", "ok", "okay"}
    # These are short questions, not acknowledgements; they should keep the floor.
    FOLLOW_UPS = {"然后呢", "所以呢", "后来呢", "接着呢", "还有呢"}

    def _is_backchannel(self, text):
        t = re.sub(r"[^\w一-鿿]", "", (text or "").lower())
        if not t:
            return True
        if t in self.FOLLOW_UPS:
            return False
        return t in self.BACKCHANNEL or (len(t) <= 3 and t[0] in "嗯对好是行可以没错收到明白")

    def _is_substantive(self, text):
        """有实际内容的插话：至少 4 个实词/汉字，且不是“嗯/对”附和。"""
        t = re.sub(r"[^\w一-鿿]", "", (text or "").lower())
        if t in self.FOLLOW_UPS:
            return True
        return len(t) >= 4 and not self._is_backchannel(text)

    def _yield_floor(self, text):
        """让出话权：停掉当前播报，不接话、不抢话。"""
        if self.floor_v2 and self.floor:
            # 先取消暂停续播再放 _speech_stop，避免 say-worker 先 finish 把状态冲掉。
            self.floor.cancel_resume()
        self._speech_stop.set()
        try:
            self._post("/interrupt_talk", {"sessionid": self.sessionid})
        except Exception as e:
            logger.warning("[HOST] yield interrupt failed: %s", e)
        now = time.time()
        with self._lock:
            self._speaking = False
            self._speaking_until = 0.0
            self._speaking_ended_at = 0.0
            self.host_log.append({
                "t": round(now, 1),
                "kind": "yield",
                "text": f"（听到插话，让出话权：{text[:30]}）",
            })
        logger.info("[HOST] yield floor: %s", text)
        self.snapshot_state_soon()

    def _permits_generation(self, generation, kind):
        # Called under _lock. An explicit NEW operator line may use the existing
        # manual override; no queued line, including a manual one, crosses a hold.
        return generation == self._speech_generation and (not self._standby or kind == "manual")

    def _state_allows(self, kind):
        """Called under _lock: which line kinds may be dispatched in this state."""
        state = getattr(self, "state", "idle")
        if state == "discussing":
            return True
        if state == "idle":
            # Never started: only an explicit operator audition may speak.
            return kind == "manual"
        if state == "closing":
            return kind == "closing"
        # closed (or unknown) never dispatches.
        return False

    def _can_dispatch(self, generation, kind):
        with self._lock:
            return (self._state_allows(kind) and
                    self._permits_generation(generation, kind) and
                    (not self._muted or kind in ("manual", "closing")))

    def _post_speech(self, payload, generation, kind, cue_dispatch=None):
        # Do not block a human interrupt behind a slow HTTP request. If a post
        # overlaps takeover, flush its original session even after rebind/resume.
        if not self._can_dispatch(generation, kind):
            return False
        if cue_dispatch is not None and not cue_dispatch():
            return False
        if kind == "opening" and cue_dispatch is not None:
            # Only a guarded rehearsal take promises the selected opening voice.
            payload = {**payload, "tts": {**payload.get("tts", {}), "hold_opening_voice": True}}
        try:
            self._post("/human", payload)
        finally:
            current = self._can_dispatch(generation, kind)
            if not current:
                try:
                    self._post("/interrupt_talk", {"sessionid": payload["sessionid"]})
                except Exception as exc:
                    logger.warning("[HOST] stale speech interrupt unconfirmed: %s", exc)
        return current

    def _has_floor(self, turn, kind=None):
        """这句“替谁说的”是否仍然有效（可以播），#244。

        `_turn_id` 会被 **partial** 顶上（同一句的迟到 partial、采集停止时的收尾
        flush 都会），旧判据 `turn == (_turn_id, current)` 因此把刚接住的终句答案
        静默丢掉。所以 **answer** 另给一条判据：“最近一次被接受的 final 仍是这句”
          - partial churn 不再作废答案；
          - 更新的 final（新的一句话）、操作员打断（清空 _last_final_turn）、
            议程切换（agenda index 变了）、开始收尾/已结束仍然作废。
        其他行（prompt/advance/time_check）保持旧判据：partial 表示真的有人接话，
        待播的“还有补充吗”不能抢着说完（tests/test_brain_rules.py 钉住这一点）。
        """
        if self.state != "discussing":
            return False
        with self._lock:
            if tuple(turn) == (self._turn_id, self.current):
                return True
            if kind != "answer":
                return False
            last = self._last_final_turn
            return (last is not None and tuple(turn) == tuple(last)
                    and self.current == last[1])

    def _cue_voice_locked(self):
        if 0 <= self.current < len(self.agenda):
            return str(self.agenda[self.current].get("voice") or "").strip()
        return ""

    def current_voice(self):
        """Effective voice for the current cue (falls back to global TTS_VOICE)."""
        with self._lock:
            return self._cue_voice_locked() or TTS_VOICE

    def speak(self, text, kind="host", interrupt=False, citations=None, turn=None,
              force=False, display_text=None, cue_dispatch=None, voice=None):
        preempt = False
        with self._lock:
            generation = _origin_generation(self)
            if self._speech_worker_closed or not self._permits_generation(generation, kind):
                return
            if not self._state_allows(kind):
                logger.info("[HOST] state=%s, drop line (%s): %s",
                            getattr(self, "state", "idle"), kind, text[:40])
                return
            # Mute drops automatic lines. Manual lines from the operator
            # console and the closing line are still allowed (the console
            # shows a warning when it uses this override).
            if self._muted and not force and kind not in ("manual", "closing"):
                logger.info("[HOST] muted, drop line (%s): %s", kind, text[:40])
                return
            if turn is None and kind in ("answer", "time_check", "advance"):
                turn = (self._turn_id, self.current)
            # #871: an explicit operator interrupt must preempt the line the
            # single say-worker is currently waiting on, not queue behind it.
            # Advancing the generation fences the old take (late cue/session
            # stays blocked) and _speech_stop wakes _wait_speaking_done. Idle
            # interrupt and automatic/non-interrupt lines keep normal FIFO.
            if interrupt and kind == "manual" and getattr(self, "_speaking", False):
                self._speech_generation += 1
                generation = self._speech_generation
                self._speech_stop.set()
                preempt = True
            trace_id = trace.new_line_id(turn[0] if turn else self._turn_id)
            display = display_text if display_text is not None else text
            line_voice = voice if voice is not None else self._cue_voice_locked()
            line_voice = str(line_voice or "").strip()
            self._say_queue.put(_SpeechEntry(
                (text, display, kind, interrupt, list(citations or []), turn, trace_id),
                generation, cue_dispatch, line_voice))
            trace.event("host_line_queued", trace_id=trace_id,
                        turn_id=turn[0] if turn else self._turn_id,
                        kind=kind, text=text)
        if preempt and self.floor_v2 and self.floor:
            self.floor.cancel_resume()

    def _say_worker(self):
        while True:
            entry = self._say_queue.get()
            if entry is None:
                self._say_queue.task_done()
                return
            if len(entry) >= 7:
                text, display, kind, interrupt, citations, turn, trace_id = entry[:7]
            else:
                # Backward compatibility for tests/tools that queue the old
                # 5/6-tuple form; display text defaults to the spoken line.
                text, kind, interrupt, citations, turn = entry[:5]
                trace_id = entry[5] if len(entry) > 5 else None
                display = text
            # Legacy untagged tuples are accepted only before the first takeover.
            generation = getattr(entry, "generation", 0)
            cue_dispatch = getattr(entry, "cue_dispatch", None)
            line_voice = getattr(entry, "voice", "") or ""
            try:
                with self._lock:
                    if not self._permits_generation(generation, kind):
                        continue
                    self._speech_stop.clear()
                if turn:
                    time.sleep(max(0, min(TURN_GAP, self.last_voice_at + TURN_GAP - time.time())))
                sent = False
                posted_marked = False
                deadline = time.time() + SAY_RETRY_SECONDS
                while True:
                    # A take may wait for the floor or retry after a lost avatar. Recheck
                    # only that take's authority before sending, never a later manual line.
                    if cue_dispatch is not None and not cue_dispatch():
                        break
                    if turn and not self._has_floor(turn, kind):
                        break
                    # Mute may arrive while this entry is between get() and
                    # the HTTP post; never let an automatic line leak out.
                    if not self._can_dispatch(generation, kind):
                        break
                    sid = self.sessionid
                    try:
                        if interrupt:
                            if not self._can_dispatch(generation, kind):
                                break
                            self._post("/interrupt_talk", {"sessionid": sid})
                        payload = {
                            "sessionid": sid,
                            "text": text,
                            "type": "echo",
                            "interrupt": bool(interrupt),
                        }
                        if trace_id:
                            payload["trace_id"] = trace_id
                        if turn:
                            payload["turn_id"] = turn[0]
                        if FIXED_CACHE_HINT:
                            # Inert for older avatars; lets the cache match the
                            # exact opening/closing line. Off by default.
                            payload["kind"] = kind
                        if line_voice:
                            payload["tts"] = {"ref_file": line_voice}
                        elif TTS_VOICE:
                            payload["tts"] = {"ref_file": TTS_VOICE}
                        if not posted_marked:
                            # 记录“请求发出”的时刻：/human 内部是异步 TTS，
                            # 缓存句可能在 HTTP 返回前就已开始出帧，若在返回
                            # 后再记，render/首声会早于 posted，延迟变成负数。
                            trace.event("tts_posted", trace_id=trace_id,
                                        turn_id=turn[0] if turn else None,
                                        kind=kind, text=text)
                            trace.set_current_line(trace_id,
                                                   turn[0] if turn else None)
                            posted_marked = True
                        sent = self._post_speech(payload, generation, kind, cue_dispatch)
                        break
                    except SessionUnavailable:
                        if not self._can_dispatch(generation, kind):
                            break
                        if time.time() >= deadline:
                            raise
                        time.sleep(0.3)
                if not sent:
                    continue
                now = time.time()
                with self._lock:
                    if not self._permits_generation(generation, kind):
                        continue
                    self.host_log.append({
                        "t": round(now, 1),
                        "kind": kind,
                        "text": display,
                        "citations": citations,
                    })
                    if citations:
                        self.last_citations = citations
                    self._speaking = True
                    self._speaking_until = now + 60
                    self._speaking_ended_at = 0.0
                    if self.floor_v2 and self.floor:
                        self._floor_owner = (generation, kind, sid)
                        self._floor_cue_dispatch = cue_dispatch
                        self._floor_voice = line_voice or TTS_VOICE
                        self.floor.begin_speech(text, priority=floor_priority(kind))
                logger.info("[HOST] say(%s): %s", kind, display)
                self.snapshot_state_soon()
                self._wait_speaking_done(sid)
                if self._can_dispatch(generation, kind):
                    trace.event("speech_done", trace_id=trace_id,
                                turn_id=turn[0] if turn else None, kind=kind)
            except SessionUnavailable:
                # 页面一直没接回来：这句不进 host_log，不把没播出的内容记成已说
                self.error = "画面连接已断开，这句没有播出"
                logger.warning("[HOST] drop line (%s), session gone: %s", kind, text)
            except Exception as e:
                self.error = str(e)
                logger.exception("[HOST] speak failed:")
            finally:
                with self._lock:
                    self._floor_owner = None
                    self._floor_cue_dispatch = None
                    self._floor_voice = ""
                    was_speaking = self._speaking
                    self._speaking = False
                    self._speaking_until = 0.0
                    if was_speaking:
                        self._speaking_ended_at = time.time()
                self._say_queue.task_done()
                # Do not retain a completed take's transient stage/session references at idle.
                entry = cue_dispatch = None

    def _wait_speaking_done(self, sessionid, timeout=60):
        """Wait for LiveTalking to finish the queued TTS/avatar speech."""
        try:
            self._wait_speaking_done_inner(sessionid, timeout)
        finally:
            if self.floor_v2 and self.floor:
                # 无论正常播完还是被 interrupt/yield 提前结束，都收掉 floor 状态。
                self.floor.finish()

    def _wait_speaking_done_inner(self, sessionid, timeout=60):
        # SenseTime first chunk is ~1.9s, but an interrupt may arrive before the
        # first /is_speaking poll. Wait on the preemption event so a stop takes
        # effect immediately instead of blocking the single say-worker for 10s.
        if self._speech_stop.wait(SETTLE_SECONDS):
            return
        start = time.time()
        seen_true = False
        false_count = 0
        while time.time() - start < timeout:
            if self._speech_stop.is_set():
                return
            # 2s 暂停定时：到点直接把剩余分句重新 /human（interrupt=False），
            # 不塞回被当前 say 阻塞的队列。
            if self.floor_v2 and self.floor and self._floor_tick():
                seen_true = False
                false_count = 0
            speaking = False
            try:
                r = local_post(
                    "/is_speaking",
                    {"sessionid": sessionid},
                    timeout=3,
                )
                body = r.json()
                if isinstance(body, dict) and body.get("code") not in (0, None):
                    return  # 会话已不在，不必再等
                speaking = bool(body.get("data"))
            except Exception:
                pass
            if speaking:
                seen_true = True
                false_count = 0
            elif seen_true:
                false_count += 1
                if false_count >= END_CONFIRM_POLLS:
                    return
            elif time.time() - start > NO_START_GIVE_UP_SECONDS:
                # No speech detected at all (interrupted before the first poll or
                # the line never started). Don't burn the full 10s.
                return
            if self._speech_stop.wait(POLL_INTERVAL_SECONDS):
                return

    def _floor_tick(self):
        """暂停到点后重新合成剩余分句；返回是否真的重发了 /human。"""
        if not (self.floor_v2 and self.floor):
            return False
        with self._lock:
            generation, kind, sid = self._floor_owner or (self._speech_generation, "host", self.sessionid)
            cue_dispatch = self._floor_cue_dispatch
            resume_voice = self._floor_voice or TTS_VOICE
            if not self._permits_generation(generation, kind):
                return False
        if not self.floor.tick():
            return False
        remaining = self.floor.resume_text()
        if not remaining:
            return False
        payload = {
            "sessionid": sid,
            "text": remaining,
            "type": "echo",
            "interrupt": False,
        }
        if resume_voice:
            payload["tts"] = {"ref_file": resume_voice}
        try:
            if not self._post_speech(payload, generation, kind, cue_dispatch):
                return False
        except Exception as e:
            logger.warning("[HOST] resume speech failed: %s", e)
            return False
        logger.info("[HOST] resume after pause: %s", remaining[:30])
        return True

    def _post(self, path, payload):
        r = local_post(path, payload)
        if r.status_code != 200:
            raise RuntimeError(f"{path}: HTTP {r.status_code} {r.text[:200]}")
        try:
            body = r.json()
        except ValueError:
            return
        if isinstance(body, dict) and body.get("code") not in (0, None):
            msg = str(body.get("msg") or "unknown error")
            if "session not found" in msg:
                raise SessionUnavailable(f"{path}: {msg}")
            raise RuntimeError(f"{path}: {msg}")

    def interrupt(self):
        with self._lock:
            self._cue_epoch += 1
        if self.floor_v2 and self.floor:
            self.floor.cancel_resume()
        self._speech_stop.set()
        try:
            self._post("/interrupt_talk", {"sessionid": self.sessionid})
            with self._lock:
                self._speaking = False
                self._speaking_until = 0.0
                self._speaking_ended_at = 0.0
                self._turn_id += 1
                self.last_voice_at = time.time()
                # 操作员的“打断”同时作废还没播出的答疑（#244）。
                self._last_final_turn = None
                self.host_log.append({"t": round(self.last_voice_at, 1), "kind": "interrupt", "text": "（已停止播报）"})
        except Exception as e:
            logger.exception("[HOST] interrupt failed:")
            self.error = str(e)
        self.snapshot_state_soon()

    def _silence(self, kind):
        """Stop current speech and drain the queued automatic lines.

        Every dequeued item gets exactly one task_done(), keeping
        _finalize_close's unfinished_tasks probe balanced. The None worker
        sentinel is put back so release_speech_worker is never stranded.
        """
        if self.floor_v2 and self.floor:
            self.floor.cancel_resume()
        self._speech_stop.set()
        try:
            self._post("/interrupt_talk", {"sessionid": self.sessionid})
        except Exception as e:
            logger.warning("[HOST] %s interrupt failed: %s", kind, e)
        drained = 0
        # Never touch the shutdown sentinel: once the say worker is released,
        # the queue belongs to the close path, not the live console.
        with self._lock:
            # release_speech_worker puts the shutdown sentinel under this same
            # lock. Never consume it while draining an interrupted meeting.
            while not self._speech_worker_closed:
                try:
                    entry = self._say_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._say_queue.task_done()
                except ValueError:
                    pass
                drained += 1
        with self._lock:
            self._speaking = False
            self._speaking_until = 0.0
            self._speaking_ended_at = 0.0
            self.host_log.append({"t": round(time.time(), 1), "kind": kind,
                                  "text": f"（已停止播报，清掉 {drained} 条排队发言）"})
        self.snapshot_state_soon()
        return drained

    def mute(self):
        """Silence the host: stop the current line and drop queued auto lines.

        Manual lines (kind="manual") and the closing line are still allowed so
        the operator can intentionally speak a correction; the console labels
        this as an override.
        """
        with self._lock:
            self._cue_epoch += 1
            self._muted = True
        drained = self._silence("mute")
        logger.info("[HOST] muted; drained=%d", drained)
        self.snapshot_state_soon()
        return {"muted": True, "drained": drained}

    def unmute(self):
        with self._lock:
            self._muted = False
            self.host_log.append({"t": round(time.time(), 1), "kind": "mute",
                                  "text": "（已恢复播报）"})
        logger.info("[HOST] unmuted")
        self.snapshot_state_soon()
        return {"muted": False}

    def set_standby(self, on=True):
        """Listen-only mode: record the room, but do not answer or act."""
        on = bool(on)
        # Order hold/handback but never hold the ordinary brain lock over HTTP.
        with self._standby_transition:
            with self._lock:
                if on or self._standby:
                    self._cue_epoch += 1
                    self._speech_generation += 1
                if on:
                    # Invalidate answers handed to the executor before the handoff,
                    # including work that will only start after the operator resumes.
                    self._turn_id += 1
                    self._last_final_turn = None
                self._standby = on
            if on:
                self._silence("standby")
            with self._lock:
                self.host_log.append({"t": round(time.time(), 1), "kind": "standby",
                                      "text": "（待命：只听不答）" if on else "（已恢复自动应答）"})
        logger.info("[HOST] standby=%s", on)
        self.snapshot_state_soon()
        return {"standby": on}

    def set_event(self, event):
        with self._lock:
            self.event = dict(event) if isinstance(event, dict) else {}
            self._refresh_host_scripts()
        self.snapshot_state_soon()
        return self.event

    @_speech_producer
    def jump_to(self, index, speak=True, reason="manual"):
        try:
            index = int(index)
        except (TypeError, ValueError):
            raise ValueError("index must be an integer")
        # A long answer must not keep playing after the operator jumps.
        if self._speaking:
            self.interrupt()
        with self._lock:
            if self.state != "discussing":
                raise ValueError("meeting is not running")
            if not (0 <= index < len(self.agenda)):
                raise ValueError("agenda index out of range")
            self._cue_epoch += 1
            if self.agenda and 0 <= self.current < len(self.agenda):
                self._minutes_flush("jump", self.current, self.agenda[self.current]["title"])
            self.current = index
            for i, item in enumerate(self.agenda):
                if i < index:
                    item["status"] = "skipped" if item.get("status") == "skipped" else "done"
                elif i == index:
                    item["status"] = "active"
                else:
                    item["status"] = "pending"
            self.item_started_at = time.time()
            self.prompt_count = 0
            # Block an immediate ASR "next item" right after a manual jump.
            self._last_advance_at = time.time()
            self.host_log.append({"t": round(time.time(), 1), "kind": "jump",
                                  "text": f"（跳到第{index + 1}项：{self.agenda[index]['title']}）"})
        if speak:
            item = self.agenda[index]
            script = str(item.get("script") or "").strip()
            line = script or (
                f"现在进入第{index + 1}项：{item['title']}，预计{item['minutes']}分钟。"
            )
            self.speak(line, kind="advance")
            self._kb_prefetch_async()
        self.snapshot_state_soon()
        return self.status()

    @_speech_producer
    def skip_current(self):
        if not (0 <= self.current < len(self.agenda)):
            raise ValueError("no current agenda item")
        with self._lock:
            self.agenda[self.current]["status"] = "skipped"
        if self.current + 1 >= len(self.agenda):
            self.close_meeting(wait=False)
            return self.status()
        return self.jump_to(self.current + 1, speak=True, reason="skip")

    @_speech_producer
    def time_check(self):
        elapsed = int((time.time() - (self.item_started_at or time.time())) / 60)
        item = self.agenda[self.current] if self.agenda else {"title": "", "minutes": 0}
        remain = max(0, int(item.get("minutes", 0)) - elapsed)
        if elapsed <= 0:
            self.speak(f"本项刚开始，预计需要{remain}分钟。", kind="time_check")
        elif remain <= 0:
            self.speak(f"本项已经进行{elapsed}分钟，时间到了。", kind="time_check")
        else:
            self.speak(f"本项已经进行{elapsed}分钟，预计还剩{remain}分钟。", kind="time_check")

    def _refuse_advance(self, state, reason=""):
        """收尾/已结束时的「推进」：不改状态、不打断送别词，只留一条可见记录（#243）。

        返回 state 本身作为拒绝原因（"closing"/"closed"/"idle"），
        HTTP 层可以把 409 + 人话留给 server/host_routes.py 做映射；
        当前旧调用方不解析返回值，行为不变（200 但不再掐送别词）。
        只 append 一条列表记录，不取 _lock：调用点可能在持锁的临界区里。
        """
        text = ("（会议正在收尾，无需推进）" if state == "closing"
                else "（会议已结束，无需推进）" if state == "closed"
                else "（会议未开始，不能推进）")
        if not self.host_log or self.host_log[-1].get("text") != text:
            self.host_log.append({"t": round(time.time(), 1), "kind": "advance",
                                  "text": text, "reason": str(reason or "")})
        logger.info("[HOST] advance refused: state=%s reason=%s", state, reason)
        return state

    @_speech_producer
    def advance(self, reason="host", *, cue_guard=None, cue_script=None, cue_dispatch=None,
                cue_voice=None):
        # #243：收尾/已结束时的“推进”不是“下一项”，先拦。旧代码在这里无条件
        # interrupt()，把正在播的送别词掐成 interrupt，_finalize_close 随即关会。
        if self.state != "discussing":
            return self._refuse_advance(self.state, reason)
        if self._speaking and cue_guard is None:
            # 长回答还在播时报“下一项”：先停播，否则换项台词要排队到整句播完。
            self.interrupt()
        with self._lock:
            if self.state != "discussing":
                # 与 close_meeting 撞车：interrupt 之后会议已进入收尾，不再推进。
                return self._refuse_advance(self.state, reason)
            if cue_guard is not None and (self._speaking or self._standby or self._muted or
                    self._speech_worker_closed or not cue_guard()):
                return False
            previous = self.agenda[self.current]["title"]
            # Force the pending batch to flush before the agenda pointer moves.
            self._minutes_flush("advance", self.current, previous)
            # Lease, stage and show commands can change while the minutes worker is busy.
            if cue_guard is not None and not cue_guard():
                return False
            self.agenda[self.current]["status"] = "done"
            last = self.current >= len(self.agenda) - 1
            if last:
                # #243：停在最后一项而不是 len(agenda)；后者让 status()/页面把
                # 1 项议程显示成「第 2 / 1 项」，快照恢复时也判 agenda 越界。
                self.current = len(self.agenda) - 1
            else:
                self.current += 1
                self.agenda[self.current]["status"] = "active"
                self.item_started_at = time.time()
                self.prompt_count = 0
                line_voice = str(cue_voice or self.agenda[self.current].get("voice") or "").strip()
                if line_voice:
                    self.agenda[self.current]["voice"] = line_voice
                item = self.agenda[self.current].copy()
                position = self.current
                turn = (self._turn_id, position) if cue_guard is not None else None
        if last:
            self.close_meeting(wait=False)
            return
        script = str((item.get("script") if cue_script is None else cue_script) or "").strip()
        if script:
            line = script
        else:
            speaker = str(item.get("speaker") or "").strip()
            speaker_title = str(item.get("speaker_title") or "").strip()
            if speaker:
                who = (speaker_title + " " if speaker_title else "") + speaker
                line = (f"{previous}先到这里。下面有请{who}，{item['title']}，"
                        f"预计{item['minutes']}分钟。")
            else:
                line = (f"{previous}先到这里。接下来进入第{position + 1}项："
                        f"{item['title']}，预计{item['minutes']}分钟。")
        if cue_guard is None:
            if line_voice:
                self.speak(line, kind="advance", voice=line_voice)
            else:
                self.speak(line, kind="advance")
        else:
            if line_voice:
                self.speak(line, kind="advance", turn=turn, cue_dispatch=cue_dispatch, voice=line_voice)
            else:
                self.speak(line, kind="advance", turn=turn, cue_dispatch=cue_dispatch)
        # 后台预取下一项常见问法，命中 answer_with_kb 的 TTL 缓存；失败只 log。
        self._kb_prefetch_async()
        self.snapshot_state_soon()
        if cue_guard is not None:
            return True

    # ── KB warm / prefetch（后台执行，失败不影响主持） ──────────
    def _kb_warm_async(self):
        kb = self.kb
        if not kb or not hasattr(kb, "warm"):
            return
        meeting_id = self.meeting_id

        def run():
            try:
                kb.warm(meeting_id)
            except Exception:
                logger.exception("[HOST] KB warm failed:")

        threading.Thread(target=run, name="host-kb-warm", daemon=True).start()

    def _kb_prefetch_queries(self):
        if not (0 <= self.current < len(self.agenda)):
            return []
        title = str(self.agenda[self.current].get("title") or "").strip()
        if not title:
            return []
        queries = [title, title + "关键数字 负责人 时间 风险"]
        if self.current + 1 < len(self.agenda):
            nxt = str(self.agenda[self.current + 1].get("title") or "").strip()
            if nxt:
                queries.append(nxt)
        return queries[:KB_PREFETCH_MAX_QUERIES]

    def _kb_prefetch_async(self):
        kb = self.kb
        if not kb or not hasattr(kb, "prefetch"):
            return
        queries = self._kb_prefetch_queries()
        if not queries:
            return
        meeting_id = self.meeting_id

        def run():
            try:
                kb.prefetch(meeting_id, queries, ttl_s=KB_PREFETCH_TTL_S)
            except Exception:
                logger.exception("[HOST] KB prefetch failed:")

        threading.Thread(target=run, name="host-kb-prefetch", daemon=True).start()

    def update_agenda(self, items):
        """会议进行中调整议程：保留已完成/已跳过状态，当前项尽量保持。"""
        with self._lock:
            if self.state not in ("discussing", "closing"):
                raise ValueError("会议未开始或已结束，不能调整议程")
            if self.agenda and 0 <= self.current < len(self.agenda):
                self._minutes_flush("agenda", self.current, self.agenda[self.current]["title"])
            new_items = _agenda_from(items, default=False)
            if not new_items:
                raise ValueError("议程不能为空")
            old = self.agenda
            matched = _previous_agenda_indices(old, new_items)
            for item, prev_index in zip(new_items, matched):
                if prev_index is None:
                    continue
                prev = old[prev_index]
                # Keep fields the editor didn't send (goal/done_when/owner/timebox).
                for key in ("goal", "done_when", "owner", "timebox_min",
                            "id", "speaker", "speaker_title", "script", "cue",
                            "notes", "type", "start_at", "voice"):
                    if key not in item and key in prev:
                        item[key] = prev[key]
                if prev["status"] in ("done", "skipped"):
                    item["status"] = prev["status"]
            active_idx = next((i for i, prev in enumerate(matched) if prev == self.current), None)
            active_changed = active_idx is None
            if active_changed:
                # 当前项被删：顺延到原位置的新项；没有就落在最后一项
                active_idx = min(self.current, len(new_items) - 1)
            for i, item in enumerate(new_items):
                if i == active_idx:
                    item["status"] = "active"
                elif item["status"] == "active":
                    item["status"] = "pending"
                elif i < active_idx and item["status"] == "pending":
                    item["status"] = "done"
            self.agenda = new_items
            self._refresh_host_scripts()
            self.current = active_idx
            if active_changed or not self.item_started_at:
                self.item_started_at = time.time()
            self.prompt_count = 0
            self.last_prompt_at = 0
            self.host_log.append({
                "t": round(time.time(), 1),
                "kind": "agenda",
                "text": f"议程已调整为 {len(new_items)} 项，当前：{new_items[active_idx]['title']}",
            })
            logger.info("[HOST] agenda updated: %d items, current=%d", len(new_items), active_idx)
        self.snapshot_state_soon()
        return self.status()

    def draft_answer(self, question):
        """Generate a Q&A draft without speaking.

        Used by the conference Q&A console: the operator reviews/edits the
        text and only then calls speak(). Never queues audio here.
        """
        question = str(question or "").strip()
        if not question:
            raise ValueError("question is required")
        if self.state != "discussing":
            raise ValueError("meeting is not running")
        text, citations = self._make_answer(question)
        return {"text": text, "citations": citations}

    @_speech_producer
    def answer_question(self, question, turn=None):
        if self._muted or self._standby:
            return
        if turn is not None and not self._has_floor(turn, "answer"):
            return
        text, citations = self._make_answer(question)
        speech, display = speech_first_text(text, self._rewrite_for_speech)
        if turn is None:
            self.speak(speech, kind="answer", citations=citations, display_text=display)
        elif self._has_floor(turn, "answer"):
            self.speak(speech, kind="answer", citations=citations, turn=turn, display_text=display)

    def _rewrite_for_speech(self, text):
        """LLM rewrite for structured display text; only called when needed."""
        key = hashlib.sha1((text or "").encode("utf-8")).hexdigest()
        cached = self._speech_rewrite_cache.get(key)
        if cached is not None:
            return cached
        client = llm_pool.get_pool().chat
        kwargs = {}
        extra = thinking_off_extra_body()
        if extra:
            kwargs["extra_body"] = extra
        resp = client.completions.create(
            model=LLM_MODEL,
            messages=[
                {"role": "system", "content": f"你是会议 AI 主持{PRESENTER_NAME}。把给定的结构化内容改写成可直接朗读的中文口语：保留全部关键信息，用一到两句连贯的话；禁止标题、列表、表格、代码、Markdown、emoji、括号注释和流程图；不超过150字。只输出改写后的口语。"},
                {"role": "user", "content": text},
            ],
            max_tokens=180,
            temperature=0,
            timeout=_setting_float(os.environ, "HOST_SPEECH_REWRITE_TIMEOUT", 3.0),
            **kwargs,
        )
        out = (resp.choices[0].message.content or "").strip()
        if len(self._speech_rewrite_cache) >= 200:
            self._speech_rewrite_cache.pop(next(iter(self._speech_rewrite_cache)))
        self._speech_rewrite_cache[key] = out
        logger.info("[HOST] speech rewrite: %d -> %d chars", len(text or ""), len(out))
        return out

    def _qa_config(self):
        qa = self.event.get("qa") if isinstance(self.event, dict) else {}
        return qa if isinstance(qa, dict) else {}

    def _faq_answer(self, question):
        """Pre-approved FAQ: exact/normalized match, no LLM involved."""
        qa = self._qa_config()
        items = qa.get("faq")
        if not isinstance(items, list):
            return None

        def norm(value):
            return re.sub(r"[^\w一-鿿]", "", str(value or "").lower())

        asked = norm(question)
        if not asked:
            return None
        for item in items:
            if not isinstance(item, dict):
                continue
            q = norm(item.get("q"))
            answer = str(item.get("a") or "").strip()
            if not q or not answer:
                continue
            if asked == q or (len(q) >= 4 and q in asked):
                return answer
        return None

    def _sensitive_question(self, question):
        qa = self._qa_config()
        topics = qa.get("sensitive_topics")
        if not isinstance(topics, list):
            return False
        text = str(question or "")
        return any(str(topic).strip() and str(topic).strip() in text
                   for topic in topics)

    def _make_answer(self, question):
        qa = self._qa_config()
        faq = self._faq_answer(question)
        if faq:
            return faq, []
        if self._sensitive_question(question):
            return "这个问题涉及敏感信息，建议由主持人或相关负责人现场回答。", []
        strict = str(qa.get("mode") or "").strip().lower() == "strict"
        try:
            turns = max(1, min(2000, int(os.getenv("HOST_QA_CONTEXT_TURNS", "10"))))
        except ValueError:
            turns = 10
        context = "\n".join(f"- {x['text']}" for x in self.transcript[-turns:])
        context = truncate_context(context, qa_context_limit())
        if self.kb and answer_with_kb:
            try:
                result = answer_with_kb(
                    self.kb, self.meeting_id, question, transcript=context,
                )
                if result.refused:
                    if result.error == "build_in_progress":
                        # 资料还在解析：直接提示，不退回常识回答，也不记成资料缺口
                        return result.text, []
                    with self._lock:
                        self.unresolved.append({
                            "t": round(time.time(), 1),
                            "question": question,
                            "reason": result.error or "no_evidence",
                        })
                    if strict:
                        # 大会模式：资料里没有就明确说没有，不用常识补答。
                        return result.text, []
                    logger.info("[HOST] KB refused, fallback to common-sense answer")
                else:
                    return result.text, result.citations
            except Exception:
                logger.exception("[HOST] KB answer failed, falling back to transcript:")
                self.kb_error = "知识库回答失败，已退回会议记录模式"
                if strict:
                    return "这个问题我先记下来，会后确认。", []
        if strict:
            # No KB at all / KB path unavailable: never fall back to common
            # sense on a public stage.
            return "这个问题我先记下来，会后确认。", []
        try:
            client = llm_pool.get_pool().chat
            kwargs = {}
            extra = thinking_off_extra_body()
            if extra:
                kwargs["extra_body"] = extra
            resp = client.completions.create(
                model=LLM_MODEL,
                messages=[
                    {"role": "system", "content": f"你是会议 AI 主持{PRESENTER_NAME}。只输出一句不超过30字的中文口语回答，只给结论；禁止markdown、分点、编号、括号、推理、流程图、表格、代码块和ASCII图形；需要讲结构时用一句口语概括。优先依据记录；记录没有的，先说“记录里未提及”，再说“这是常识判断”。不要编造具体事实或数字。"},
                    {"role": "user", "content": f"会议记录：\n{truncate_context(context)}\n\n问题：{question}"},
                ],
                max_tokens=64,
                temperature=0,
                stop=["。", "\n"],
                timeout=20.0,
                **kwargs,
            )
            answer = (resp.choices[0].message.content or "").strip()
            answer = re.sub(r"^\s*\*\*结论[：:]\*\*\s*", "", answer)
            answer = answer.replace("**", "").strip()
            if ("未提及" in answer or "没有" in answer) and "常识" not in answer:
                answer = answer.rstrip("。") + "，这是常识判断"
            if answer and not re.search(r"[。！？!?]$", answer):
                answer += "。"
            if not answer:
                answer = "这个问题我先记下来，会后确认。"
        except Exception as e:
            logger.exception("[HOST] LLM answer failed:")
            self.error = str(e)
            answer = "这个问题我先记下来，会后确认。"
        return answer, []

    def _minutes_item_counts(self):
        """本次纪要账本里按类型统计的条数（#251）。引擎缺失或被替身时返回空。"""
        engine = getattr(self, "minutes_engine", None)
        if engine is None:
            return {}
        try:
            items = list(getattr(engine, "items", None) or [])
        except Exception:
            return {}
        counts = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("type") or "").strip().lower()
            if kind:
                counts[kind] = counts.get(kind, 0) + 1
        return counts

    # 收尾话术的唯一模板源在 host/closing_lines.py（#425）：固定台词缓存种子
    # 由静态门钉住逐字一致，避免文案改了、种子没跟上时只剩 E2E-A 才发现漏配。
    def _closing_line(self):
        """收尾话术按本次实际产出分支，不空口宣称「已整理结论和待办」（#251）。

        条数与纪要共用一个账本（`minutes_engine.items`），所以「说几条」和
        「纪要里写几条」不会脱钩；空会与「有发言但没抽到结论」也分开说，
        避免听众以为纪要里有内容。模板本体在 host/closing_lines.py（#425）。
        """
        return closing_line(self._minutes_item_counts(),
                            bool(getattr(self, "transcript", None)))

    def close_meeting(self, wait=True, timeout=CLOSE_SETTLE_TIMEOUT):
        return self._close_meeting_guarded(wait, timeout)

    @_speech_producer
    def _close_meeting_guarded(self, wait, timeout):
        # 一次性闸门：只有在这里消费 _closing；收尾的写纪要/置 closed 由
        # _finalize_close 在队列落定后完成（同一把 _finalize_lock 兜住并发）。
        with self._lock:
            started = self.state == "discussing"
            if self._closing or self.state == "closed":
                finalize = False
            else:
                self._closing = True
                self.state = "closing"
                finalize = True
                if self.agenda and 0 <= self.current < len(self.agenda):
                    if self.agenda[self.current].get("status") != "skipped":
                        self.agenda[self.current]["status"] = "done"
                    for item in self.agenda[self.current + 1:]:
                        item["status"] = "skipped"
        if finalize:
            self.snapshot_state_soon()
        if not finalize:
            if wait:
                # 另一个调用者正在收尾：等它落定，但绝不在持 _lock 时等待。
                self._await_close_settled(timeout)
            return
        closing = str(self.event.get("closing") or "").strip()
        if closing:
            # A stage closing script can be much longer than the legacy short
            # line; do not write minutes while it is still playing. ~4 chars/s
            # plus 10s headroom, capped at 120s. Default meetings keep 30s.
            timeout = max(timeout, min(120.0, len(closing) / 4.0 + 10.0))
        engine = getattr(self, "minutes_engine", None)
        can_flush = bool(engine is not None and hasattr(engine, "flush_item")
                         and self.agenda)
        if not wait and started and can_flush:
            # ASR final / 最后一次推进触发的 close 不能在调用线程里等 flush
            # barrier（真实长批 flush 可阻塞 ~2s）。整个“等落账→算收尾词→
            # 播报→落定”放后台，调用线程立刻返回。
            threading.Thread(
                target=self._drive_close,
                args=(closing, timeout, started, True),
                name="host-close-finalize",
                daemon=True,
            ).start()
            return
        self._drive_close(closing, timeout, started, wait)

    @_speech_producer
    def _drive_close(self, closing, timeout, started, wait):
        try:
            if started:
                # Long-batch minutes: final extraction must land before the
                # closing line is chosen, otherwise the spoken counts disagree
                # with the minutes written right afterwards. Bounded so a stuck
                # LLM cannot hold the closing line forever.
                flushed = True
                engine = getattr(self, "minutes_engine", None)
                if engine is not None and hasattr(engine, "flush_item") and self.agenda:
                    index = self.current
                    if not 0 <= index < len(self.agenda):
                        index = len(self.agenda) - 1
                    result = self._minutes_flush(
                        "closing", index, self.agenda[index]["title"],
                        wait=not closing,
                        timeout=5.0 if not closing else None,
                    )
                    if not closing:
                        flushed = result is True
                if closing:
                    line = closing
                elif flushed:
                    line = self._closing_line()
                else:
                    # Flush timed out / failed / raised: the ledger may still be
                    # incomplete, so never claim “no conclusions” or a count.
                    line = CLOSING_NEUTRAL
                self.speak(line, kind="closing")
        except Exception:
            logger.exception("[HOST] closing drive failed:")
        finally:
            if wait:
                self._finalize_close(timeout)
            else:
                threading.Thread(
                    target=self._finalize_close,
                    args=(timeout,),
                    name="host-close-finalize",
                    daemon=True,
                ).start()

    def _await_close_settled(self, timeout):
        deadline = None if timeout is None else time.time() + max(0.0, timeout)
        while True:
            with self._lock:
                if self._close_finalized:
                    return True
            if deadline is None:
                self._close_settled.wait(0.05)
            else:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                self._close_settled.wait(min(0.05, remaining))

    def _finalize_close(self, timeout=CLOSE_SETTLE_TIMEOUT):
        # 在收尾语播完（队列空 + 不再说话）后，才写纪要并置 closed。
        # 等待期间不持 _lock；写盘/置状态用 _finalize_lock 串行化，
        # 保证 close_meeting 与 stop() 并发时只写一份纪要。
        deadline = time.time() + timeout
        while time.time() < deadline:
            queue_empty = self._say_queue.unfinished_tasks == 0
            speaking = self.is_speaking()
            if queue_empty and not speaking:
                break
            time.sleep(0.1)
        else:
            logger.warning("[HOST] closing speech not settled within %.1fs; closing anyway", timeout)
            try:
                # Timeout must not leave a residual closing line/queue alive
                # behind a closed meeting.
                self._silence("close")
            except Exception:
                logger.exception("[HOST] closing timeout cleanup failed:")
        with self._finalize_lock:
            if self._close_finalized:
                self._close_settled.set()
                return
            with self._lock:
                self.closed_at = datetime.now().isoformat(timespec="seconds")
            try:
                self.write_minutes()
            except Exception as exc:
                # A write failure must still settle the closing state instead of
                # leaking the exception and leaving closing/awaiters stranded.
                logger.exception("[HOST] write minutes failed during close:")
                self.error = f"纪要写入失败：{exc}"
            with self._lock:
                self.state = "closed"
                self._closing = False
                self._close_finalized = True
            try:
                # A closed snapshot can never be resumed; keep it for audit and
                # stop the writer so no later periodic write can resurrect it.
                self.snapshot_state()
                self._stop_state_worker()
            except Exception:
                logger.exception("[HOST] close snapshot/state stop failed:")
            finally:
                self._close_settled.set()

    def _legacy_minutes_sections(self):
        agenda_lines = []
        for i, item in enumerate(self.agenda, 1):
            line = f"{i}. {item.get('title', '')}（{item.get('minutes', 0)}分钟，{item.get('status', '')}）"
            if item.get("goal"):
                line += f"｜目标：{item['goal']}"
            if item.get("done_when"):
                line += f"｜完成判据：{'；'.join(item['done_when'])}"
            if item.get("owner"):
                line += f"｜负责人：{item['owner']}"
            agenda_lines.append(line)
        conversation_lines = [
            f"- {datetime.fromtimestamp(x['t']).strftime('%H:%M:%S')} {x['text']}"
            for x in self.transcript
        ]
        host_action_lines = []
        for x in self.host_log:
            cite = _citation_text(x.get("citations"))
            suffix = f"（依据：{cite}）" if cite else ""
            host_action_lines.append(
                f"- {datetime.fromtimestamp(x['t']).strftime('%H:%M:%S')} "
                f"[{x['kind']}] {x['text']}{suffix}"
            )
        decisions = [x["text"] for x in self.transcript if any(
            k in x["text"] for k in ("决定", "确认", "结论", "待办", "周三", "周五", "下周一"))]
        decision_lines = [f"- {d}" for d in decisions] or ["- 未识别到明确结论，请人工确认"]
        cited = []
        for x in self.host_log:
            for item in x.get("citations") or []:
                key = (item.get("title"), item.get("section"), item.get("n"))
                if key not in cited:
                    cited.append(key)
        citation_lines = []
        if cited:
            for title, section, number in cited:
                loc = title or "资料"
                if section:
                    loc += " › " + section
                citation_lines.append(f"- [资料{number}] {loc}")
        else:
            citation_lines.append("- 本场没有带资料依据的回答")
        gap_lines = []
        if self.unresolved:
            for item in self.unresolved:
                gap_lines.append(f"- {item['question']}（{item.get('reason', '资料里没有')}）")
        else:
            gap_lines.append("- 无")
        return {
            "agenda_lines": agenda_lines,
            "conversation_lines": conversation_lines,
            "host_action_lines": host_action_lines,
            "decision_lines": decision_lines,
            "citation_lines": citation_lines,
            "gap_lines": gap_lines,
        }

    def write_minutes(self, force=False):
        # 一次性守卫：不依赖文件是否存在，同一场会议只写一份纪要。
        if not force:
            with self._finalize_lock:
                if self._minutes_written:
                    logger.info("[HOST] minutes already written, skip duplicate: %s", self.minutes_path)
                    return
                self._minutes_written = True
        sections = self._legacy_minutes_sections()
        engine = getattr(self, "minutes_engine", None)
        if engine:
            try:
                result = engine.write_minutes(context={
                    "meeting": {
                        "sessionid": getattr(self, "sessionid", ""),
                        "meeting_id": getattr(self, "meeting_id", ""),
                        "started_at": getattr(self, "started_at", None),
                        "closed_at": getattr(self, "closed_at", None),
                        "title_time": datetime.now().strftime("%Y-%m-%d %H:%M"),
                    },
                    "agenda": [dict(x) for x in self.agenda],
                    "sections": sections,
                })
                if result.get("ok"):
                    self.minutes_path = result["path"]
                    logger.info("[HOST] structured minutes written: %s", self.minutes_path)
                    return
                logger.warning("[HOST] structured minutes failed, fallback to legacy: %s",
                               result.get("error"))
                if result.get("path"):
                    self.minutes_path = result["path"]
            except Exception:
                logger.exception("[HOST] structured minutes failed, fallback to legacy:")

        try:
            MINUTES_DIR.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            path = Path(self.minutes_path) if self.minutes_path else None
            if not path and engine is not None:
                path = Path(engine.markdown_path)
            if not path:
                path = MINUTES_DIR / f"{ts}.md"
            lines = [f"# 会议纪要 {datetime.now().strftime('%Y-%m-%d %H:%M')}", "", "## 议程"]
            lines += sections["agenda_lines"]
            lines += ["", "## 对话记录"]
            lines += sections["conversation_lines"]
            lines += ["", "## 主持人动作"]
            lines += sections["host_action_lines"]
            lines += ["", "## 结论与待办（待确认）"]
            lines += sections["decision_lines"]
            lines += ["", "## 资料依据"]
            lines += sections["citation_lines"]
            lines += ["", "## 资料缺口（待补）"]
            lines += sections["gap_lines"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.minutes_path = str(path)
            logger.info("[HOST] minutes written: %s", path)
        except Exception as e:
            logger.exception("[HOST] write minutes failed:")
            self.error = str(e)

    # ── status ────────────────────────────────────────────────
    def is_speaking(self):
        with self._lock:
            return self._speaking

    def set_sessionid(self, sessionid):
        """页面刷新后把进行中的会议绑到新建立的 WebRTC 会话。"""
        with self._lock:
            self.sessionid = sessionid
        self.snapshot_state_soon()

    def status(self):
        kb_status = None
        if self.kb:
            try:
                kb_status = self.kb.status(self.meeting_id)
            except Exception as exc:
                kb_status = {"ready": False, "error": str(exc)[:200]}
        elif self.kb_error:
            kb_status = {"ready": False, "error": self.kb_error}
        now = time.time()
        with self._lock:
            item = (self.agenda[self.current]
                    if 0 <= self.current < len(self.agenda) else None)
            elapsed = 0
            if item and self.item_started_at and self.state in ("discussing", "closing"):
                elapsed = int(now - self.item_started_at)
            remaining = (int(item.get("minutes", 0) * 60 - elapsed) if item else None)
            next_item = (self.agenda[self.current + 1]
                         if 0 <= self.current + 1 < len(self.agenda) else None)
            return {
                "sessionid": self.sessionid,
                "meeting_id": self.meeting_id,
                "meeting_key": self._meeting_key(),
                "run_id": self.run_id,
                "state": self.state,
                "current": self.current,
                "agenda": [dict(x) for x in self.agenda],
                "transcript": self.transcript[-100:],
                "host_log": self.host_log[-60:],
                "partial": self.partial,
                "speaking": self._speaking,
                "voice": (str(item.get("voice") or "").strip() if item else "") or TTS_VOICE,
                "started_at": self.started_at,
                "last_voice_at": self.last_voice_at,
                "minutes_path": self.minutes_path,
                "error": self.error,
                "last_citations": self.last_citations,
                "unresolved": self.unresolved[-20:],
                "kb": kb_status,
                # Conference console fields (additive; legacy callers ignore
                # unknown keys).
                "event_id": str(self.event.get("id") or ""),
                "event_title": str(self.event.get("title") or ""),
                "muted": self._muted,
                "standby": self._standby,
                "item_started_at": self.item_started_at,
                "item_elapsed_sec": elapsed,
                "item_remaining_sec": remaining,
                "next_title": next_item.get("title") if next_item else None,
                "next": ({"index": self.current + 1,
                          "title": next_item.get("title"),
                          "minutes": next_item.get("minutes")}
                         if next_item else None),
            }

