"""纯状态机：会议主持人的话权（floor）判定。

本模块只做“状态 + 判定”，不发网络请求、不 sleep、不起线程。时间全部通过可注入的
``clock`` 或显式 ``now`` 传入，单测可以用 fake clock 精确复现 0.5s / 2.0s / 1.0s
这些边界。线程安全：所有公开方法都在同一把 ``threading.RLock`` 内迁移状态，
重复事件（同一 final、并发语音帧、并发 tick）不会产生第二次迁移。

两层状态（成对迁移）：

``Playout``（喇叭）
    IDLE      没在播报
    SPEAKING  正在播一句
    PAUSED    听到疑似打断的语音，先暂停（保留剩余文本，不销毁）
    RESUMING  判定为误打断，从最后分句边界续播剩余文本

``Turn``（话轮归属）
    LISTENING 主持人没占话轮，房间自由发言
    THINKING  主持人占着话轮（准备回答或正在播报）
    WAITING   暂停中，等这一轮用户说完再决定续播还是让出
    YIELDED   已让出话权，不续播；直到下一次 ``begin_speech``

一次播报的时间线::

    begin_speech(t0)
      |<- 首 1.0s（含开口前 0.25s 宽限）重叠语音不算打断 ->|
      |                                                     |<- 尾 1.0s 同样不算 ->|
      |----- 中间语音连续 >=0.5s：pause(t)，deadline=t+2.0 ------|
          暂停期间 final：
            - 附和（嗯/对/好的/收到…） -> 继续 PAUSED，deadline 不变
            - 实质句 / 问句            -> YIELDED，取消续播
          2.0s 到点仍无实质 final（tick） -> RESUMING，resume_text() 续播剩余

续播边界：取“最后一个完整播完的分句”的结尾。暂停时当前分句可能只播了一半，
续播会从该分句开头起，宁可重播半句也不丢内容；已完整播完的分句不会重播。

与 brain 的常量保持一致（brain 本轮不改，下一轮集成时统一引用）：
0.5s / 2.0s / 1.0s / 0.25s / TURN_GAP=1.2，对应 LiveKit 的
``min_duration``、``false_interruption_timeout``、``backchannel_boundary``、
``_AGENT_SPEECH_LEADING_SILENCE_GRACE_PERIOD``。
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from enum import Enum
from typing import Callable, Optional

__all__ = [
    "Playout",
    "Turn",
    "FloorState",
    "MIN_INTERRUPT_SECONDS",
    "FALSE_INTERRUPT_TIMEOUT",
    "TURN_EDGE_GUARD",
    "SPEECH_LEAD_GRACE",
    "TURN_GAP",
    "PARTIAL_STABLE_SECONDS",
    "DEFAULT_CHARS_PER_SECOND",
    "INTERRUPT_PRIORITY_MAX",
    "CLAUSE_BREAKS",
]

# ── 默认参数（与 LiveKit / brain 对齐） ─────────────────────────────
MIN_INTERRUPT_SECONDS = 0.5        # 用户语音至少持续这么久才可能是接管话权
FALSE_INTERRUPT_TIMEOUT = 2.0     # 暂停后等实质 final 的时长
TURN_EDGE_GUARD = 1.0             # 主持轮次首/尾 1s 内的重叠语音不算打断
SPEECH_LEAD_GRACE = 0.25          # 主持开口前 0.25s 宽限（语音起点在此内不算打断）
TURN_GAP = 1.2                    # 交棒后给下一位自然接话的时间
PARTIAL_STABLE_SECONDS = 0.5      # partial 至少稳定这么久才认为用户说完了
DEFAULT_CHARS_PER_SECOND = 5.0    # 中文 TTS 粗略语速，用于估算已播进度
INTERRUPT_PRIORITY_MAX = 1        # P0/P1 可以打断自己；P2 及以下不行
FINAL_DEDUPE_WINDOW = 0.4         # 同一 final 文本在该窗口内视为重复上报

CLAUSE_BREAKS = "，,。！？；;、：:\n"

# 判定附和的词表与 brain.MeetingHost.BACKCHANNEL / FOLLOW_UPS 保持一致。
BACKCHANNEL = frozenset({
    "嗯", "对", "好", "是", "是的", "没错", "可以", "行", "好的", "嗯嗯", "对对",
    "继续", "收到", "明白", "好好", "是是", "行行", "可以可以", "好的好的",
    "明白了", "知道了", "ok", "okay",
})
FOLLOW_UPS = frozenset({"然后呢", "所以呢", "后来呢", "接着呢", "还有呢"})
QUESTION_MARKERS = ("吗", "怎么", "为什么", "多少", "是不是", "能不能", "呢")

_NORMALIZE = re.compile(r"[^\w\u4e00-\u9fff]")


class Playout(str, Enum):
    IDLE = "idle"
    SPEAKING = "speaking"
    PAUSED = "paused"
    RESUMING = "resuming"


class Turn(str, Enum):
    LISTENING = "listening"
    THINKING = "thinking"
    WAITING = "waiting"
    YIELDED = "yielded"


def _normalized(text: str) -> str:
    return _NORMALIZE.sub("", (text or "").lower())


def clause_cutoff(text: str, played_chars: float) -> int:
    """最后一个“完整播完”的分句边界之后的下标；没有完整分句则返回 0。"""
    played = max(0, min(int(played_chars), len(text)))
    for idx in range(played - 1, -1, -1):
        if text[idx] in CLAUSE_BREAKS:
            return idx + 1
    return 0


class FloorState:
    """单人主持人 + 多人会议的话权状态机。"""

    def __init__(
        self,
        clock: Optional[Callable[[], float]] = None,
        *,
        chars_per_second: float = DEFAULT_CHARS_PER_SECOND,
        min_interrupt: float = MIN_INTERRUPT_SECONDS,
        false_interrupt_timeout: float = FALSE_INTERRUPT_TIMEOUT,
        turn_edge_guard: float = TURN_EDGE_GUARD,
        speech_lead_grace: float = SPEECH_LEAD_GRACE,
        turn_gap: float = TURN_GAP,
        partial_stable: float = PARTIAL_STABLE_SECONDS,
        interrupt_priority_max: int = INTERRUPT_PRIORITY_MAX,
        final_dedupe_window: float = FINAL_DEDUPE_WINDOW,
        classifier: Optional[Callable[[str], str]] = None,
    ):
        self._clock = clock or time.time
        self.chars_per_second = max(0.1, float(chars_per_second))
        self.min_interrupt = float(min_interrupt)
        self.false_interrupt_timeout = float(false_interrupt_timeout)
        self.turn_edge_guard = float(turn_edge_guard)
        self.speech_lead_grace = float(speech_lead_grace)
        self.turn_gap = float(turn_gap)
        self.partial_stable = float(partial_stable)
        self.interrupt_priority_max = int(interrupt_priority_max)
        self.final_dedupe_window = float(final_dedupe_window)
        self.classifier = classifier

        self._lock = threading.RLock()
        self.playout = Playout.IDLE
        self.turn = Turn.LISTENING
        self.text = ""
        self.priority = 1
        self.last_reason = ""
        self.last_final_outcome = ""

        self.transitions = deque(maxlen=200)
        self.events = deque(maxlen=200)

        self._speech_started_at: Optional[float] = None
        self._speech_expected_end: Optional[float] = None
        self._resume_started_at: Optional[float] = None
        self._played_override: Optional[float] = None
        self._resume_at: Optional[int] = None
        self._paused_at: Optional[float] = None
        self._pause_deadline: Optional[float] = None
        self._last_speech_end_at: Optional[float] = None

        self._voice_since: Optional[float] = None
        self._last_voice_at: Optional[float] = None
        self._voice_onset_ts: Optional[float] = None

        self._partial = ""
        self._last_partial_at: Optional[float] = None
        self._last_final_text = ""
        self._last_final_at: Optional[float] = None
        self._event_ids: deque = deque(maxlen=64)
        self._event_id_set: set = set()

        self.final_count = 0

    # ── 时间 / 迁移记录 ────────────────────────────────────────
    def _now(self, now: Optional[float]) -> float:
        return float(self._clock() if now is None else now)

    def _set(self, playout: Playout, turn: Turn, now: float, reason: str) -> bool:
        prev = (self.playout, self.turn)
        if prev == (playout, turn):
            return False
        self.playout = playout
        self.turn = turn
        self.last_reason = reason
        self.transitions.append({
            "t": round(now, 3),
            "playout_from": prev[0].value,
            "playout_to": playout.value,
            "turn_from": prev[1].value,
            "turn_to": turn.value,
            "reason": reason,
        })
        return True

    def _event(self, now: float, kind: str, **extra) -> None:
        self.events.append({"t": round(now, 3), "reason": kind, **extra})

    # ── 只读属性 ──────────────────────────────────────────────
    @property
    def is_speaking(self) -> bool:
        """是否真的在出声（PAUSED 时不出声，不能拿它去门控输入）。"""
        with self._lock:
            return self.playout in (Playout.SPEAKING, Playout.RESUMING)

    @property
    def holds_floor(self) -> bool:
        with self._lock:
            return self.playout is not Playout.IDLE

    @property
    def pause_deadline(self) -> Optional[float]:
        with self._lock:
            return self._pause_deadline

    @property
    def paused_at(self) -> Optional[float]:
        with self._lock:
            return self._paused_at

    @property
    def last_voice_at(self) -> Optional[float]:
        with self._lock:
            return self._last_voice_at

    @property
    def last_partial_at(self) -> Optional[float]:
        with self._lock:
            return self._last_partial_at

    # ── 播报事件 ──────────────────────────────────────────────
    def begin_speech(self, text: str, now: Optional[float] = None,
                     priority: int = 1) -> bool:
        """开始播一句新词。暂停/续播中的旧句子被新句取代。"""
        text = (text or "").strip()
        if not text:
            return False
        with self._lock:
            now = self._now(now)
            supersede = self.playout is not Playout.IDLE
            self.text = text
            self.priority = int(priority)
            self._played_override = None
            self._resume_at = None
            self._paused_at = None
            self._pause_deadline = None
            self._resume_started_at = None
            self._speech_started_at = now
            self._speech_expected_end = now + len(text) / self.chars_per_second
            self._set(Playout.SPEAKING, Turn.THINKING, now,
                      "begin_supersede" if supersede else "begin")
            return True

    def note_progress(self, played_chars: float, now: Optional[float] = None) -> None:
        """调用方知道实际播到第几个字时（例如按分句送 TTS）直接记账。"""
        with self._lock:
            self._now(now)
            self._played_override = max(0.0, float(played_chars))

    def _played_chars_at(self, now: float) -> float:
        if self._played_override is not None:
            return float(self._played_override)
        if (self.playout is Playout.RESUMING and self._resume_at is not None
                and self._resume_started_at is not None):
            return self._resume_at + (now - self._resume_started_at) * self.chars_per_second
        if self._speech_started_at is not None:
            return (now - self._speech_started_at) * self.chars_per_second
        return float(len(self.text))

    def pause(self, now: Optional[float] = None, played_chars: Optional[float] = None,
              reason: str = "voice_interrupt") -> bool:
        """暂停当前播报（不销毁剩余文本）。只在 SPEAKING/RESUMING 时有效。"""
        with self._lock:
            now = self._now(now)
            if self.playout not in (Playout.SPEAKING, Playout.RESUMING):
                return False
            played = (self._played_chars_at(now) if played_chars is None
                      else float(played_chars))
            self._played_override = None
            self._resume_at = clause_cutoff(self.text, played)
            self._paused_at = now
            self._pause_deadline = now + self.false_interrupt_timeout
            self._resume_started_at = None
            self._set(Playout.PAUSED, Turn.WAITING, now, reason)
            self._event(now, "pause", played=round(played, 2),
                        resume_at=self._resume_at,
                        deadline=round(self._pause_deadline, 3))
            return True

    def resume(self, now: Optional[float] = None, reason: str = "resume") -> bool:
        """从最后分句边界续播剩余文本。只在 PAUSED 时有效。"""
        with self._lock:
            now = self._now(now)
            if self.playout is not Playout.PAUSED:
                return False
            remaining_raw = self.text[self._resume_at or 0:]
            if not remaining_raw.strip(" \t" + CLAUSE_BREAKS):
                # 没有剩余内容（暂停在句末）：直接算播完
                self._pause_deadline = None
                self._paused_at = None
                self._resume_at = None
                self._set(Playout.IDLE, Turn.LISTENING, now, "resume_nothing_left")
                return False
            self._resume_started_at = now
            self._speech_started_at = now
            self._speech_expected_end = now + len(remaining_raw) / self.chars_per_second
            self._pause_deadline = None
            self._paused_at = None
            self._played_override = None
            self._set(Playout.RESUMING, Turn.THINKING, now, reason)
            self._event(now, "resume", resume_at=self._resume_at)
            return True

    def cancel_resume(self, now: Optional[float] = None,
                      reason: str = "substantive_final") -> bool:
        """取消续播并让出话权（YIELDED）。重复调用幂等。"""
        with self._lock:
            now = self._now(now)
            if self.playout is Playout.IDLE:
                return False
            self._pause_deadline = None
            self._paused_at = None
            self._resume_at = None
            self._resume_started_at = None
            self._speech_started_at = None
            self._speech_expected_end = None
            self._played_override = None
            self._set(Playout.IDLE, Turn.YIELDED, now, reason)
            self._event(now, "yield", cause=reason)
            return True

    def finish(self, now: Optional[float] = None, reason: str = "played") -> bool:
        """一句播完（或被外部停掉）。YIELDED 状态保留，直到下一次 begin_speech。"""
        with self._lock:
            now = self._now(now)
            if self.playout is Playout.IDLE:
                return False
            keep_yielded = self.turn is Turn.YIELDED
            self._pause_deadline = None
            self._paused_at = None
            self._resume_at = None
            self._resume_started_at = None
            self._speech_started_at = None
            self._speech_expected_end = None
            self._played_override = None
            self._last_speech_end_at = now
            self._set(Playout.IDLE,
                      Turn.YIELDED if keep_yielded else Turn.LISTENING,
                      now, reason)
            return True

    def reset(self, now: Optional[float] = None) -> None:
        with self._lock:
            now = self._now(now)
            self._set(Playout.IDLE, Turn.LISTENING, now, "reset")
            self.text = ""
            self.priority = 1
            self._pause_deadline = None
            self._paused_at = None
            self._resume_at = None
            self._resume_started_at = None
            self._speech_started_at = None
            self._speech_expected_end = None
            self._played_override = None
            self._partial = ""
            self._last_partial_at = None

    # ── 用户语音事件 ──────────────────────────────────────────
    def on_voice_activity(self, voiced: bool, now: Optional[float] = None,
                          duration: Optional[float] = None) -> bool:
        """喂入一帧 VAD 结果。

        ``duration`` 给定时表示“这段语音已经连续说了这么久”，用于调用方自己
        统计语音长度（例如按 RMS 切段）；不给则按连续 voiced 帧自行累计。
        返回是否发生了 pause 迁移。
        """
        with self._lock:
            now = self._now(now)
            self._last_voice_at = now
            if not voiced:
                self._voice_since = None
                self._voice_onset_ts = None
                return False
            if duration is not None:
                self._voice_since = now - max(0.0, float(duration))
            elif self._voice_since is None:
                self._voice_since = now
            self._voice_onset_ts = self._voice_since
            return self._maybe_pause(now)

    def on_voice_run(self, duration: float, now: Optional[float] = None) -> bool:
        """一段已确定的连续语音（长度 duration，结束于 now）。"""
        with self._lock:
            now = self._now(now)
            self._last_voice_at = now
            self._voice_since = now - max(0.0, float(duration))
            self._voice_onset_ts = self._voice_since
            return self._maybe_pause(now)

    def on_partial(self, text: str, now: Optional[float] = None,
                   voice: bool = True) -> bool:
        """ASR partial。默认同时算一次语音活动（partial 说明有人正在说）。"""
        with self._lock:
            now = self._now(now)
            self._partial = (text or "").strip()
            self._last_partial_at = now if self._partial else None
            if voice and self._partial:
                return self.on_voice_activity(True, now=now)
            return False

    def _is_guarded_onset(self, onset: float) -> bool:
        """语音起点是否落在首尾保护区（含开口前 0.25s 宽限）。"""
        start = self._speech_started_at
        end = self._speech_expected_end
        if start is not None and onset < start + self.turn_edge_guard:
            if onset >= start - self.speech_lead_grace:
                return True
        if end is not None and onset >= end - self.turn_edge_guard:
            return True
        return False

    def _maybe_pause(self, now: float) -> bool:
        with self._lock:
            if self.playout not in (Playout.SPEAKING, Playout.RESUMING):
                return False
            if self._voice_since is None:
                return False
            run = now - self._voice_since
            if run < self.min_interrupt:
                return False
            onset = self._voice_since
            if self._is_guarded_onset(onset):
                return False
            if (self.playout is Playout.RESUMING
                    and self._resume_started_at is not None
                    and onset < self._resume_started_at):
                # 续播前就在说的同一段语音：不再来回暂停/续播
                return False
            return self.pause(now, reason="voice_interrupt")

    # ── final 判定 ────────────────────────────────────────────
    def is_backchannel(self, text: str) -> bool:
        t = _normalized(text)
        if not t:
            return True
        if t in FOLLOW_UPS:
            return False
        return t in BACKCHANNEL or (len(t) <= 3 and t[0] in "嗯对好是行可以没错收到明白")

    def classify(self, text: str) -> str:
        """返回 ``backchannel`` / ``question`` / ``substantive``。"""
        if self.classifier:
            return str(self.classifier(text))
        t = _normalized(text)
        if not t:
            return "backchannel"
        if t in FOLLOW_UPS:
            return "question"
        if self.is_backchannel(text):
            return "backchannel"
        stripped = (text or "").strip()
        if stripped.endswith(("?", "？")) or any(m in t for m in QUESTION_MARKERS):
            return "question"
        return "substantive"

    def is_substantive(self, text: str) -> bool:
        return self.classify(text) != "backchannel"

    def _remember_event_id(self, event_id) -> None:
        if event_id in self._event_id_set:
            return
        if len(self._event_ids) == self._event_ids.maxlen:
            old = self._event_ids[0]
            self._event_id_set.discard(old)
        self._event_ids.append(event_id)
        self._event_id_set.add(event_id)

    def on_final(self, text: str, now: Optional[float] = None, event_id=None) -> bool:
        """一句用户 final。返回 True 表示“应停止播报并让出话权”。

        迁移规则：
        - PAUSED + 附和      -> 继续等（deadline 不变，返回 False）
        - PAUSED + 实质/问句 -> YIELDED，取消续播（返回 True）
        - SPEAKING/RESUMING + 实质/问句 -> YIELDED（返回 True）
        - 其余（附和、已让出、重复上报） -> 无迁移（返回 False）
        """
        text = (text or "").strip()
        if not text:
            return False
        with self._lock:
            now = self._now(now)
            if event_id is not None:
                if event_id in self._event_id_set:
                    self.last_final_outcome = "duplicate"
                    return False
                self._remember_event_id(event_id)
            if (self._last_final_text == text
                    and self._last_final_at is not None
                    and now - self._last_final_at <= self.final_dedupe_window):
                self.last_final_outcome = "duplicate"
                return False
            self._last_final_text = text
            self._last_final_at = now
            self.final_count += 1

            # final 说明这轮语音结束
            self._voice_since = None
            self._voice_onset_ts = None
            self._last_voice_at = now
            self._partial = ""
            self._last_partial_at = None

            kind = self.classify(text)
            if self.playout is Playout.PAUSED:
                if kind == "backchannel":
                    self.last_final_outcome = "backchannel_kept"
                    self._event(now, "backchannel_kept", text=text[:30],
                                deadline=self._pause_deadline)
                    return False
                self.last_final_outcome = "yielded"
                self.cancel_resume(now, reason="substantive_final")
                return True
            if self.playout in (Playout.SPEAKING, Playout.RESUMING):
                if kind == "backchannel":
                    self.last_final_outcome = "backchannel_ignored"
                    self._event(now, "backchannel_ignored", text=text[:30])
                    return False
                self.last_final_outcome = "yielded"
                self.cancel_resume(now, reason="substantive_final")
                return True
            self.last_final_outcome = "ignored"
            return False

    # ── 2s 定时 ───────────────────────────────────────────────
    def tick(self, now: Optional[float] = None) -> bool:
        """检查暂停是否到点；到点且无实质 final 则 RESUMING。"""
        with self._lock:
            now = self._now(now)
            if self.playout is not Playout.PAUSED or self._pause_deadline is None:
                return False
            if now < self._pause_deadline:
                return False
            return self.resume(now, reason="false_interrupt_timeout")

    def seconds_until_resume(self, now: Optional[float] = None) -> Optional[float]:
        with self._lock:
            if self._pause_deadline is None:
                return None
            now = self._now(now)
            return max(0.0, self._pause_deadline - now)

    # ── 续播文本 ──────────────────────────────────────────────
    def _resume_text(self) -> str:
        if not self.text or self._resume_at is None:
            return ""
        if self.playout not in (Playout.PAUSED, Playout.RESUMING):
            return ""
        return self.text[self._resume_at:].lstrip(" \t" + CLAUSE_BREAKS)

    def resume_text(self) -> str:
        """暂停/续播时剩余的文本；其他状态返回空串。"""
        with self._lock:
            return self._resume_text()

    # ── 是否该开口 ────────────────────────────────────────────
    def may_speak_reason(
        self,
        now: Optional[float] = None,
        last_voice_at: Optional[float] = None,
        partial_age: Optional[float] = None,
        speaking: Optional[bool] = None,
        priority: Optional[int] = None,
    ) -> Optional[str]:
        """按固定顺序判定；返回第一个拦截原因，None 表示可以开口。

        顺序：priority（P2 及以下不打断自己）→ turn_gap（距最后语音
        < grace+gap）→ partial（未稳定）→ paused（自己还在等判定）。
        """
        with self._lock:
            now = self._now(now)
            if priority is None:
                priority = 1
            self_end = bool(speaking) or self.playout in (
                Playout.SPEAKING, Playout.RESUMING, Playout.PAUSED)
            if self_end and int(priority) > self.interrupt_priority_max:
                return "priority"
            if last_voice_at is None:
                last_voice_at = self._last_voice_at
            if last_voice_at is not None:
                gap = now - float(last_voice_at)
                if gap < self.speech_lead_grace + self.turn_gap:
                    return "turn_gap"
            if partial_age is not None and float(partial_age) < self.partial_stable:
                return "partial"
            if self.playout is Playout.PAUSED:
                return "paused"
            return None

    def may_speak(
        self,
        now: Optional[float] = None,
        last_voice_at: Optional[float] = None,
        partial_age: Optional[float] = None,
        speaking: Optional[bool] = None,
        priority: Optional[int] = None,
    ) -> bool:
        return self.may_speak_reason(now, last_voice_at, partial_age, speaking, priority) is None

    # ── 诊断 ──────────────────────────────────────────────────
    def status(self) -> dict:
        with self._lock:
            return {
                "playout": self.playout.value,
                "turn": self.turn.value,
                "priority": self.priority,
                "text_len": len(self.text),
                "resume_at": self._resume_at,
                "resume_text": self._resume_text(),
                "deadline": self._pause_deadline,
                "paused_at": self._paused_at,
                "voice_active": self._voice_since is not None,
                "last_voice_at": self._last_voice_at,
                "partial": self._partial,
                "last_final_outcome": self.last_final_outcome,
                "last_reason": self.last_reason,
            }

    def transition_log(self) -> list:
        with self._lock:
            return list(self.transitions)
