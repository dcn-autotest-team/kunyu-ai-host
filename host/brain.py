"""Agenda-driven meeting host brain: transcript in, host lines out."""
import os
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import requests
from openai import OpenAI

from utils.logger import logger
from utils.llm_compat import thinking_off_extra_body, truncate_context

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

try:
    from host.minutes.engine import MinutesEngine
except Exception:  # structured minutes are optional; legacy minutes still work
    MinutesEngine = None

SERVER = os.getenv("HOST_SERVER_URL", "http://127.0.0.1:8010")
LLM_BASE = os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:3425/v1")
LLM_MODEL = os.getenv("HOST_LLM_MODEL", "npu/deepseek-v41-flash-1017-w4a8")
# 主持音色：默认交给 TTS 插件自己的 REF_FILE（config.yaml），只有显式设
# HOST_TTS_VOICE 时才逐句覆盖。这样换克隆音色只改 config.yaml，不会被旧默认覆盖。
TTS_VOICE = os.getenv("HOST_TTS_VOICE", "").strip()
MINUTES_DIR = Path(os.getenv("HOST_MINUTES_DIR", "meeting_host/minutes"))

DEFAULT_AGENDA = [
    {"title": "开场与议程说明", "minutes": 2},
    {"title": "项目进展同步", "minutes": 5},
    {"title": "风险确认", "minutes": 5},
    {"title": "下一步排期", "minutes": 3},
    {"title": "收尾", "minutes": 2},
]

HOST_NAMES = ("鲲语", "昆宇", "坤宇", "鲲宇", "昆语", "会雨", "慧语", "汇语",
              "惠宇", "慧宇", "小鲲", "小克", "小氪", "小客", "小柯", "晓克", "主持人")

# 口令按独立分句识别；讨论中提到“下一项”或“散会”仍属于会议内容。
ADDRESS = re.compile(r"^(?:好[的]?|那么|那个)?[，,、 ]*(?:" + "|".join(HOST_NAMES) +
                     r")(?=[，,、：: ]|你|请|现在|今天|还剩|帮|能不能|怎么|介绍|总结|为什么|目前|麻烦|$)")
COMMAND_PREFIX = r"(?:(?:好[的]?|然后|那么|那|我们|咱们|请你|请|现在|就)[、，, ]*)*"
ADVANCE_COMMAND = re.compile(COMMAND_PREFIX + r"(?:进入|转到|切到|开始)?(?:下一项|下一个议题)(?:吧|了)?")
CLOSE_COMMAND = re.compile(COMMAND_PREFIX + r"(?:散会|结束会议|今天就到这里)(?:吧|了)?")
STOP_COMMAND = re.compile(COMMAND_PREFIX + r"(?:我)?(?:先停一下|停一下|先停|等一下|打断一下|打断)")
HANDOFF = re.compile(COMMAND_PREFIX + r"(?:我的发言结束了|我的发言完毕|我[讲说]完了|我就[讲说]到这里|"
                     r"以上是我的(?:汇报|发言)|交给(?:主持人|鲲语)(?:了)?|请(?:主持人|鲲语)(?:接着|继续)主持)")
AGENDA_REQUEST = re.compile(r"(?:请你|麻烦你|请|你)?(?:先)?(?:介绍|说说|讲讲|过|梳理|列)(?:一下)?(?:今天的?|本次会议的?)?(?:会议)?议程"
                            r"|(?:今天的?|本次会议的?)?(?:会议)?议程(?:是什么|有哪些|怎么安排的?)")
ANSWER_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="host-answer")
TURN_GAP = 1.2  # 交棒后给下一位自然接话的时间（秒）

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
    "本项已经进行",
    "本项刚开始",
)

# 页面刷新/断线时旧 session 会被回收：这句主持词先等页面把新画面接回来再播，
# 超时还没有新 session 才放弃（避免"以为说了、现场其实没声"）。
SAY_RETRY_SECONDS = 30.0

# Floor v2（HOST_FLOOR_V2=1）的话权优先级，只传给 FloorState.may_speak，
# 不改变 say 队列的 FIFO 语义：收尾/换项/报时是 P0，回答 P1，追问提示 P2。
# /is_speaking 轮询节奏。默认值即线上行为；抽成常量只为基线压测能改一个参数重跑。
SETTLE_SECONDS = 2.5          # 首次轮询前先等 TTS 起播
POLL_INTERVAL_SECONDS = 0.5
END_CONFIRM_POLLS = 2         # 连续几次 false 才算播完（抗 TTS 欠载空档）
NO_START_GIVE_UP_SECONDS = 4.0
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
    return item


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


class MeetingHost:
    def __init__(self, sessionid, agenda=None, meeting_id=None):
        self.sessionid = sessionid
        self.meeting_id = str(meeting_id or os.getenv("KB_DEFAULT_MEETING", "default"))
        self.agenda = _agenda_from(agenda)
        self.state = "idle"
        self.current = 0
        self.transcript = []
        self.host_log = []
        self.unresolved = []
        self.last_citations = []
        self.partial = ""
        self.last_voice_at = time.time()
        self._turn_id = 0
        self.prompt_count = 0   # 本轮议程已提示次数
        self.item_started_at = None
        self._last_advance_at = 0.0   # 防抖：一次误听连喊两句“下一项”会跳项
        self.started_at = None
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
        # Set when the current line is preempted (interrupt/yield). _wait_speaking_done
        # waits on it, so an interrupt before the first /is_speaking poll cannot
        # leave the say-worker blocked for the full 10s empty-poll window.
        self._speech_stop = threading.Event()
        self._closing = False
        self._lock = threading.Lock()
        self._say_queue = queue.Queue()
        self._speech_worker_closed = False
        self._worker = threading.Thread(target=self._say_worker, name="host-say", daemon=True)
        self._worker.start()

    # ── lifecycle ─────────────────────────────────────────────
    def start(self):
        self.started_at = time.time()
        self.item_started_at = self.started_at
        self.state = "discussing"
        self.agenda[0]["status"] = "active"
        # 后台预热 KB 索引，不阻塞开场白；失败只记日志。
        self._kb_warm_async()
        titles = "、".join(a["title"] for a in self.agenda)
        opening = (
            f"各位好，我是本次会议的 AI 主持鲲语。今天有{len(self.agenda)}项议程：{titles}。"
            f"现在开始第一项：{self.agenda[0]['title']}，预计{self.agenda[0]['minutes']}分钟。"
        )
        self.speak(opening, kind="opening")

    def stop(self):
        if self.state != "closed":
            self.close_meeting()
        deadline = time.time() + 25
        while self._say_queue.unfinished_tasks > 0 and time.time() < deadline:
            time.sleep(0.2)
        while self._speaking and time.time() < deadline:
            time.sleep(0.2)
        if self.state == "closed":
            self.write_minutes()
        self.release_speech_worker()

    def release_speech_worker(self):
        with self._lock:
            if not self._speech_worker_closed:
                self._speech_worker_closed = True
                self._say_queue.put(None)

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
            self.transcript.append({"t": round(now, 1), "text": text})
            self.partial = ""
            self.last_voice_at = now
            was_speaking = self._speaking
            self._turn_id += 1
            turn = (self._turn_id, self.current)
            agenda_index = self.current
            agenda_item = (dict(self.agenda[self.current])
                           if 0 <= self.current < len(self.agenda) else {})
            # Persist the accepted final before closing can seal the minutes.
            self._minutes_ingest(turn[0], text, self.transcript[-1]["t"], agenda_index, agenda_item)
        logger.info("[HOST] transcript: %s", text)

        if CLOSE_COMMAND.fullmatch(last):
            self.close_meeting()
            return
        if ADVANCE_COMMAND.fullmatch(last):
            # 重复/误听的口令会直接跳掉一整项：2.5s 内只认第一次。
            if time.time() - self._last_advance_at < 2.5:
                return
            self._last_advance_at = time.time()
            self.advance(reason="user")
            return
        if parts and STOP_COMMAND.fullmatch(parts[0]):
            if was_speaking or address:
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
            if self.floor.on_final(text, event_id=(turn[0], text)):
                self._yield_floor(text)
        elif was_speaking and self._is_substantive(text):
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
            ANSWER_WORKER.submit(self.answer_question, text, turn)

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

    def _minutes_flush(self, reason, agenda_index=None, agenda_title=None, wait=False):
        engine = getattr(self, "minutes_engine", None)
        if not engine:
            return
        try:
            engine.flush_item(reason=reason, agenda_index=agenda_index,
                              agenda_title=agenda_title, wait=wait)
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
            self.host_log.append({
                "t": round(now, 1),
                "kind": "yield",
                "text": f"（听到插话，让出话权：{text[:30]}）",
            })
        logger.info("[HOST] yield floor: %s", text)

    def _has_floor(self, turn):
        return self.state == "discussing" and turn == (self._turn_id, self.current)

    def speak(self, text, kind="host", interrupt=False, citations=None, turn=None):
        with self._lock:
            if self._speech_worker_closed:
                return
            if turn is None and kind in ("answer", "time_check", "advance"):
                turn = (self._turn_id, self.current)
            self._say_queue.put((text, kind, interrupt, list(citations or []), turn))

    def _say_worker(self):
        while True:
            entry = self._say_queue.get()
            if entry is None:
                self._say_queue.task_done()
                return
            text, kind, interrupt, citations, turn = entry
            try:
                self._speech_stop.clear()
                if turn:
                    time.sleep(max(0, min(TURN_GAP, self.last_voice_at + TURN_GAP - time.time())))
                sent = False
                deadline = time.time() + SAY_RETRY_SECONDS
                while True:
                    if turn and not self._has_floor(turn):
                        break
                    sid = self.sessionid
                    try:
                        if interrupt:
                            self._post("/interrupt_talk", {"sessionid": sid})
                        payload = {
                            "sessionid": sid,
                            "text": text,
                            "type": "echo",
                            "interrupt": bool(interrupt),
                        }
                        if TTS_VOICE:
                            payload["tts"] = {"ref_file": TTS_VOICE}
                        self._post("/human", payload)
                        sent = True
                        break
                    except SessionUnavailable:
                        if time.time() >= deadline:
                            raise
                        time.sleep(0.3)
                if not sent:
                    continue
                now = time.time()
                with self._lock:
                    self.host_log.append({
                        "t": round(now, 1),
                        "kind": kind,
                        "text": text,
                        "citations": citations,
                    })
                    if citations:
                        self.last_citations = citations
                    self._speaking = True
                    self._speaking_until = now + 60
                if self.floor_v2 and self.floor:
                    # 优先级只供 floor.may_speak 使用，队列仍是 FIFO。
                    self.floor.begin_speech(text, priority=floor_priority(kind))
                logger.info("[HOST] say(%s): %s", kind, text)
                self._wait_speaking_done(sid)
            except SessionUnavailable:
                # 页面一直没接回来：这句不进 host_log，不把没播出的内容记成已说
                self.error = "画面连接已断开，这句没有播出"
                logger.warning("[HOST] drop line (%s), session gone: %s", kind, text)
            except Exception as e:
                self.error = str(e)
                logger.exception("[HOST] speak failed:")
            finally:
                with self._lock:
                    self._speaking = False
                    self._speaking_until = 0.0
                self._say_queue.task_done()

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
                r = requests.post(
                    SERVER + "/is_speaking",
                    json={"sessionid": sessionid},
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
        if not self.floor.tick():
            return False
        remaining = self.floor.resume_text()
        if not remaining:
            return False
        payload = {
            "sessionid": self.sessionid,
            "text": remaining,
            "type": "echo",
            "interrupt": False,
        }
        if TTS_VOICE:
            payload["tts"] = {"ref_file": TTS_VOICE}
        try:
            self._post("/human", payload)
        except Exception as e:
            logger.warning("[HOST] resume speech failed: %s", e)
            return False
        logger.info("[HOST] resume after pause: %s", remaining[:30])
        return True

    def _post(self, path, payload):
        r = requests.post(SERVER + path, json=payload, timeout=10)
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
        if self.floor_v2 and self.floor:
            self.floor.cancel_resume()
        self._speech_stop.set()
        try:
            self._post("/interrupt_talk", {"sessionid": self.sessionid})
            with self._lock:
                self._speaking = False
                self._speaking_until = 0.0
                self._turn_id += 1
                self.last_voice_at = time.time()
                self.host_log.append({"t": round(self.last_voice_at, 1), "kind": "interrupt", "text": "（已停止播报）"})
        except Exception as e:
            logger.exception("[HOST] interrupt failed:")
            self.error = str(e)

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

    def advance(self, reason="host"):
        if self._speaking:
            # 长回答还在播时报“下一项”：先停播，否则换项台词要排队到整句播完。
            self.interrupt()
        with self._lock:
            if self.state != "discussing":
                return
            previous = self.agenda[self.current]["title"]
            # Force the pending batch to flush before the agenda pointer moves.
            self._minutes_flush("advance", self.current, previous)
            self.agenda[self.current]["status"] = "done"
            if self.current >= len(self.agenda) - 1:
                self.current = len(self.agenda)
            else:
                self.current += 1
                self.agenda[self.current]["status"] = "active"
                self.item_started_at = time.time()
                self.prompt_count = 0
        if self.current >= len(self.agenda):
            self.close_meeting()
            return
        item = self.agenda[self.current]
        self.speak(
            f"{previous}先到这里。接下来进入第{self.current + 1}项：{item['title']}，预计{item['minutes']}分钟。",
            kind="advance",
        )
        # 后台预取下一项常见问法，命中 answer_with_kb 的 TTL 缓存；失败只 log。
        self._kb_prefetch_async()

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
            active_title = old[self.current]["title"] if 0 <= self.current < len(old) else None
            old_by_title = {a["title"]: a for a in old}
            for item in new_items:
                prev = old_by_title.get(item["title"])
                if not prev:
                    continue
                # Keep fields the editor didn't send (goal/done_when/owner/timebox).
                for key in ("goal", "done_when", "owner", "timebox_min"):
                    if key not in item and key in prev:
                        item[key] = prev[key]
                if prev["status"] in ("done", "skipped"):
                    item["status"] = prev["status"]
            active_idx = next(
                (i for i, a in enumerate(new_items) if a["title"] == active_title), None
            )
            if active_idx is None:
                # 当前项被删：顺延到原位置的新项；没有就落在最后一项
                active_idx = min(self.current, len(new_items) - 1)
            for i, item in enumerate(new_items):
                if i == active_idx:
                    item["status"] = "active"
                elif item["status"] == "active":
                    item["status"] = "pending"
                elif i < active_idx and item["status"] == "pending":
                    item["status"] = "done"
            active_changed = active_title != new_items[active_idx]["title"]
            self.agenda = new_items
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
        return self.status()

    def answer_question(self, question, turn=None):
        if turn is not None and not self._has_floor(turn):
            return
        text, citations = self._make_answer(question)
        if turn is None:
            self.speak(text, kind="answer", citations=citations)
        elif self._has_floor(turn):
            self.speak(text, kind="answer", citations=citations, turn=turn)

    def _make_answer(self, question):
        context = "\n".join(f"- {x['text']}" for x in self.transcript[-10:])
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
                    logger.info("[HOST] KB refused, fallback to common-sense answer")
                else:
                    return result.text, result.citations
            except Exception:
                logger.exception("[HOST] KB answer failed, falling back to transcript:")
                self.kb_error = "知识库回答失败，已退回会议记录模式"
        try:
            client = OpenAI(api_key="not-needed", base_url=LLM_BASE, timeout=20.0, max_retries=1)
            kwargs = {}
            extra = thinking_off_extra_body()
            if extra:
                kwargs["extra_body"] = extra
            resp = client.chat.completions.create(
                model=LLM_MODEL,
                messages=[
                    {"role": "system", "content": "你是会议 AI 主持鲲语。优先根据会议记录回答，用简短、口语化的中文，先给结论，不超过80字；如果记录里没有相关信息，就基于常识给一句简短判断，并说明这是常识判断，不要编造具体事实或数字。"},
                    {"role": "user", "content": f"会议记录：\n{truncate_context(context)}\n\n问题：{question}"},
                ],
                max_tokens=160,
                **kwargs,
            )
            answer = (resp.choices[0].message.content or "").strip()
            if not answer:
                answer = "这个问题我先记下来，会后确认。"
        except Exception as e:
            logger.exception("[HOST] LLM answer failed:")
            self.error = str(e)
            answer = "这个问题我先记下来，会后确认。"
        return answer, []

    def close_meeting(self):
        with self._lock:
            if self._closing or self.state == "closed":
                return
            self._closing = True
            self.state = "closing"
            if self.agenda and 0 <= self.current < len(self.agenda):
                self.agenda[self.current]["status"] = "done"
                for item in self.agenda[self.current + 1:]:
                    item["status"] = "skipped"
        self.speak("今天的会议到这里，我是鲲语，已经把结论和待办整理到纪要里。散会。", kind="closing")
        with self._lock:
            self.closed_at = datetime.now().isoformat(timespec="seconds")
        self.write_minutes()
        with self._lock:
            self.state = "closed"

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

    def write_minutes(self):
        # stop() 会在 close_meeting() 之后再写一次；已 closed 且文件存在就跳过，
        # 避免同一次收尾重复 finalize/写盘（内容相同但会多打 LLM/IO）。
        if getattr(self, "state", "") == "closed" and self.minutes_path and Path(self.minutes_path).exists():
            logger.info("[HOST] minutes already written, skip duplicate: %s", self.minutes_path)
            return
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

    def status(self):
        kb_status = None
        if self.kb:
            try:
                kb_status = self.kb.status(self.meeting_id)
            except Exception as exc:
                kb_status = {"ready": False, "error": str(exc)[:200]}
        elif self.kb_error:
            kb_status = {"ready": False, "error": self.kb_error}
        with self._lock:
            return {
                "sessionid": self.sessionid,
                "meeting_id": self.meeting_id,
                "state": self.state,
                "current": self.current,
                "agenda": [dict(x) for x in self.agenda],
                "transcript": self.transcript[-100:],
                "host_log": self.host_log[-60:],
                "partial": self.partial,
                "speaking": self._speaking,
                "started_at": self.started_at,
                "last_voice_at": self.last_voice_at,
                "minutes_path": self.minutes_path,
                "error": self.error,
                "last_citations": self.last_citations,
                "unresolved": self.unresolved[-20:],
                "kb": kb_status,
            }
