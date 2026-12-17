#!/usr/bin/env python3
"""现场信号监控：量化“语音输入被切段”和“播报被切段”。

只读 ``/var/log/kunyu-ai-host/livetalking.log*``，不改任何运行时行为。
行时间戳同时认 legacy ``YYYY-MM-DD HH:MM:SS,mmm``（CST 墙钟）与 #252 之后的
ISO-8601（``…T…+08:00`` / ``…Z``）；带时区的行先换算到日志时钟再判窗口。
发帧 fps 只在“活动段”上算：每 100 帧一条 ``actual avg final fps``，按
``落盘时刻 - 100/fps`` 还原这 100 帧的覆盖区间；区间之间 >2s 没有帧就算空闲，
窗口带 ``idle_mix/active_seconds/idle_seconds``，活动不足 60s 不参与掉帧告警。
``video start`` 之后的第一条 100 帧样本是建连 warm-up（connection_warmup），单列不计。

盯两类信号：

输入侧（会议听会）
- ``[ASR-*] utterance queued: speech=Xs``：VAD 每切一段就是一次 ASR 请求。
  短段占比高（<1.5s）说明用户话没说完就被切走。
- ``[HOST] transcript`` 之后 2s 内出现 ``[HOST] say(...)``：主持人过早接话。
- ``[HOST] yield floor``：主持人让出话权（被打断）。

输出侧（数字人播报）
- ``OmniTTS POST``：每次请求就是一次独立合成；请求之间的间隔约等于句子边界。
- ``notify: {... 'status': 'start'/'end'}``：音轨消费时间，end→下一个 start
  的间隔就是听众听到的停顿。
- ``video resync drops=``、``actual avg final fps``：画面追帧丢帧/掉帧。

用法::

    # 看最近 30 分钟，直接打印报告
    venv/bin/python scripts/monitor_live_signals.py --once --minutes 30

    # 常驻：每 120s 落一条窗口摘要（jsonl + 人类可读），异常同时打 stdout
    venv/bin/python scripts/monitor_live_signals.py --follow --window 120
"""
from __future__ import annotations

import argparse
import ast
import json
import math
import re
import statistics
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOG_DIR = Path("/var/log/kunyu-ai-host")
DEFAULT_OUT = ROOT / "meeting_host" / "monitor"

# 日志行时间戳有两种格式并存（#252 之后 app.log 改 ISO-8601）：
#   legacy: 2026-12-14 13:35:02,123 - …（无时区，按日志墙钟=CST 解释）
#   ISO:    2026-12-14T13:35:02.123+08:00 INFO …（带偏移，按偏移换算）
# 两者都先落到同一个“日志时钟”（UTC + log offset）再做窗口比较。
_TS_TOKEN = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?)(?:\s+-\s*|\s+)")
_DATE_LIKE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}")
_ASR_UTT = re.compile(r"\[(ASR[^\]]*)\] utterance queued: speech=(\d+\.\d+)s audio=(\d+\.\d+)s")
_TRANSCRIPT = re.compile(r"\[HOST\] transcript: (.*)")
_HOST_SAY = re.compile(r"\[HOST\] say\(([^)]+)\): (.*)")
_YIELD = re.compile(r"\[HOST\] yield floor: (.*)")
_TTS_POST = re.compile(r"OmniTTS POST .*?text=(.*)")
_NOTIFY = re.compile(r"notify:(\{.*\})")
_RESYNC = re.compile(r"video resync drops=(\d+)/(\d+) lag>")
_FPS = re.compile(r"actual avg final fps:([0-9]{1,16}\.[0-9]{1,12})(?=\s|fps\b|$)")
_VIDEO_START = re.compile(r"video start:[0-9]+\.[0-9]+")
_MEETING_START = re.compile(r"\[HOST\] runner started.*?session=([^\s]+)")
_MEETING_STOP = re.compile(r"\[HOST\] runner stopped")
# 门禁/E2E 用的合成会议 run_id；这些会话不算“真实使用”，统计时排除。
_GATE_MARKERS = ("host-baseline", "e2e", "bench", "AVSYNC", "CONSOLE-")

SHORT_UTTERANCE_SEC = 1.5
HOST_EARLY_REPLY_SEC = 2.0
NOTIFY_GAP_ALERT_SEC = 0.5
# end→start 间隔超过这个值的，视为两条独立播报/两个会话，不算“段间停顿”。
GAP_CEILING_SEC = 10.0
MIN_FPS_ALERT = 24.0
RESYNC_DROPS_ALERT = 30
# 发帧日志每 100 帧落一条 actual avg final fps；一条样本覆盖 100/fps 秒。
FPS_BATCH_FRAMES = 100
# 相邻样本的覆盖区间之间 >2s 没有帧，才切出新的 activity segment。
ACTIVITY_GAP_SEC = 2.0
# 窗口活动时间不足 60s 时不参与掉帧告警（空闲摊薄后的最低值没有代表性）。
MIN_ACTIVE_SECONDS = 60.0
# 建连首 100 帧（video start 后的第一条样本）标 connection_warmup，不计入 fps。
# 回看窗口前 60s 只为找到跨窗口边界的 video start。
WARMUP_LOOKBACK_SEC = 60.0


@dataclass
class FpsStats:
    """每条发送端日志是 100 帧/耗时；累积耗时而非保存所有帧率。"""
    count: int = 0
    invalid: int = 0
    minimum: Optional[float] = None
    rate_sum: Decimal = Decimal(0)
    seconds: Decimal = Decimal(0)

    def append(self, rate: Optional[float]) -> bool:
        if rate is None or not math.isfinite(rate) or rate < 0:
            self.invalid += 1
            return False
        self.count += 1
        self.minimum = rate if self.minimum is None else min(self.minimum, rate)
        # 按日志十进制精度累加，避免同一批样本因排列顺序导致末位取整反转。
        value = Decimal(str(rate))
        with localcontext() as ctx:
            ctx.prec, ctx.rounding = 56, ROUND_HALF_EVEN
            self.rate_sum += value
            if rate:
                self.seconds += 100 / value
        return True

    def average(self) -> Optional[float]:
        if not self.count:
            return None
        # 零速率保留为掉帧，不可跳过它后再计算出健康的平均值。
        if self.minimum == 0:
            return 0.0
        # 先去除循环除法的末尾误差；否则精确落在第 5 位半数的值会翻边。
        with localcontext() as ctx:
            ctx.prec, ctx.rounding = 56, ROUND_HALF_EVEN
            rate = 100 * self.count / self.seconds
            return float(round(round(rate, 18), 4))

    def sample_mean(self) -> Optional[float]:
        with localcontext() as ctx:
            ctx.prec, ctx.rounding = 56, ROUND_HALF_EVEN
            return float(round(self.rate_sum / self.count, 4)) if self.count else None


@dataclass(frozen=True)
class FpsActivity:
    """一个窗口里“有帧”的时长：按 100 帧样本还原的覆盖区间求并集。"""
    active_seconds: float
    idle_seconds: float
    idle_mix: bool
    segments: int


@dataclass
class ParseHealth:
    """本窗口读取日志行的时间戳解析统计（解析失败的行必须显式计数）。"""
    legacy: int = 0
    iso: int = 0
    unparsed: int = 0

    @property
    def parsed(self) -> int:
        return self.legacy + self.iso


@dataclass(frozen=True)
class ParsedTs:
    """解析结果：tz_aware=False 时 value 是日志墙钟；True 时 value 是 UTC。"""
    value: datetime
    tz_aware: bool
    offset_hours: Optional[float] = None


@dataclass
class WindowStats:
    start: datetime
    end: datetime
    utterances: list[float] = field(default_factory=list)
    transcripts: list[tuple] = field(default_factory=list)
    host_says: list[tuple] = field(default_factory=list)
    yields: int = 0
    tts_posts: list[float] = field(default_factory=list)
    notify_start: list[tuple] = field(default_factory=list)  # (ts, speech_id)
    notify_end: list[tuple] = field(default_factory=list)
    resync_drops: list[int] = field(default_factory=list)
    fps: FpsStats = field(default_factory=FpsStats)
    fps_timeline: list[tuple[datetime, float]] = field(default_factory=list)
    fps_warmup: int = 0
    events: int = 0
    last_event: Optional[datetime] = None
    parse_health: ParseHealth = field(default_factory=ParseHealth)
    gate_windows: int = 0

    # ── 派生指标 ─────────────────────────────────────────────
    def short_share(self) -> Optional[float]:
        if not self.utterances:
            return None
        return sum(1 for d in self.utterances if d < SHORT_UTTERANCE_SEC) / len(self.utterances)

    def early_replies(self) -> int:
        """transcript 之后很快出现的主持人播报（含插话）。"""
        n = 0
        for ts, _text in self.transcripts:
            for host_ts, kind, _htext in self.host_says:
                if 0 <= (host_ts - ts).total_seconds() <= HOST_EARLY_REPLY_SEC:
                    n += 1
                    break
        return n

    def speech_gaps(self) -> list[float]:
        """同一段播报里 end→下一个 start 的停顿（秒）。

        只统计 <= GAP_CEILING_SEC 的间隔：更大的间隔是两条独立播报/两个会话
        （例如聊天问答之间、会议间隙），不是“一句话被切成段”。
        """
        gaps = []
        ends = sorted(self.notify_end)
        starts = sorted(self.notify_start)
        for ts, _sid in ends:
            for nxt, _nsid in starts:
                if nxt > ts:
                    gap = (nxt - ts).total_seconds()
                    if gap <= GAP_CEILING_SEC:
                        gaps.append(gap)
                    break
        return gaps

    def tts_request_gap_p50(self) -> Optional[float]:
        if len(self.tts_posts) < 3:
            return None
        gaps = [b - a for a, b in zip(sorted(self.tts_posts), sorted(self.tts_posts)[1:])]
        return statistics.median(gaps)

    def fps_activity(self) -> FpsActivity:
        """按发帧时间戳切 activity segment：覆盖区间之间 >2s 无帧就算空闲。

        日志只有每 100 帧一条聚合行，没有逐帧时间戳；用 ``ts - 100/rate``
        还原样本覆盖区间。相邻区间端点间隔 >2s 才切段，所以“stage online
        但没持续出帧”的空档不会被摊进 fps。建连首 100 帧已在 collect 剔除。
        直接 append 到 fps 的调用没有时间戳：有样本就按整窗活动处理。
        """
        window_seconds = max(0.0, (self.end - self.start).total_seconds())
        samples = sorted(self.fps_timeline)
        if not samples:
            active = window_seconds if self.fps.count else 0.0
            idle = max(0.0, window_seconds - active)
            return FpsActivity(round(active, 4), round(idle, 4), False, 0)
        spans: list[tuple[datetime, datetime]] = []
        seg_start: Optional[datetime] = None
        seg_end: Optional[datetime] = None
        prev_ts: Optional[datetime] = None
        for ts, rate in samples:
            covered = FPS_BATCH_FRAMES / rate if rate > 0 else 0.0
            start = ts - timedelta(seconds=covered)
            if seg_start is None or seg_end is None:
                seg_start, seg_end = start, ts
            elif prev_ts is not None and (start - prev_ts).total_seconds() > ACTIVITY_GAP_SEC:
                spans.append((seg_start, seg_end))
                seg_start, seg_end = start, ts
            else:
                seg_end = ts
            prev_ts = ts
        spans.append((seg_start, seg_end))
        active = 0.0
        for start, end in spans:
            lo = max(start, self.start)
            hi = min(end, self.end)
            if hi > lo:
                active += (hi - lo).total_seconds()
        active = min(active, window_seconds)
        idle = max(0.0, window_seconds - active)
        return FpsActivity(round(active, 4), round(idle, 4),
                           active > 0 and idle > 0, len(spans))

    def alerts(self) -> list[str]:
        out = []
        share = self.short_share()
        if share is not None and len(self.utterances) >= 5 and share >= 0.4:
            out.append(f"{share:.0%} 的 ASR 段 <{SHORT_UTTERANCE_SEC}s（话没说完就被切段）")
        early = self.early_replies()
        if self.transcripts and early >= max(3, len(self.transcripts) // 2):
            out.append(f"{early}/{len(self.transcripts)} 段用户发言后 {HOST_EARLY_REPLY_SEC:.0f}s 内主持人接话")
        if self.yields:
            out.append(f"主持人被插话让出话权 {self.yields} 次")
        gaps = self.speech_gaps()
        if gaps:
            bad = [g for g in gaps if g > NOTIFY_GAP_ALERT_SEC]
            if bad:
                out.append(f"播报段间停顿 >{NOTIFY_GAP_ALERT_SEC}s：{len(bad)} 次，最大 {max(bad):.1f}s")
        activity = self.fps_activity()
        if (self.fps.minimum is not None and self.fps.minimum < MIN_FPS_ALERT
                and activity.active_seconds >= MIN_ACTIVE_SECONDS):
            out.append(f"渲染掉帧：最低 {self.fps.minimum:.1f}fps")
        if self.fps.invalid:
            out.append(f"帧率样本异常：{self.fps.invalid} 条，不可据此验收")
        if self.resync_drops and max(self.resync_drops) >= RESYNC_DROPS_ALERT:
            out.append(f"画面追帧丢帧：单次最多 {max(self.resync_drops)} 帧")
        return out

    def summary(self) -> dict:
        share = self.short_share()
        gaps = self.speech_gaps()
        activity = self.fps_activity()
        return {
            "window": [self.start.isoformat(timespec="seconds"), self.end.isoformat(timespec="seconds")],
            "asr": {
                "utterances": len(self.utterances),
                "speech_sec": [round(d, 2) for d in self.utterances],
                "short_share": None if share is None else round(share, 3),
                "transcripts": [
                    {"t": ts.strftime("%H:%M:%S"), "text": text[:80]}
                    for ts, text in self.transcripts[-12:]
                ],
            },
            "host": {
                "lines": len(self.host_says),
                "early_replies": self.early_replies(),
                "yields": self.yields,
                "kinds": sorted({kind for _ts, kind, _t in self.host_says}),
            },
            "tts": {
                "requests": len(self.tts_posts),
                "request_gap_p50_s": None if self.tts_request_gap_p50() is None
                else round(self.tts_request_gap_p50(), 2),
            },
            "playback": {
                "speech_gaps_gt_0_5s": sum(1 for g in gaps if g > NOTIFY_GAP_ALERT_SEC),
                "speech_gap_max_s": round(max(gaps), 3) if gaps else 0.0,
                "fps_min": self.fps.minimum,
                "fps_avg": self.fps.average(),
                "fps_sample_mean": self.fps.sample_mean(),
                "fps_samples": self.fps.count,
                "fps_warmup_samples": self.fps_warmup,
                "fps_invalid": self.fps.invalid,
                "idle_mix": activity.idle_mix,
                "active_seconds": round(activity.active_seconds, 2),
                "idle_seconds": round(activity.idle_seconds, 2),
                "activity_segments": activity.segments,
                "resync_drops_max": max(self.resync_drops) if self.resync_drops else 0,
            },
            "sampling": {
                # 窗口内是否有真实新样本：0 时只能报“无采样”，旧样本不是当前值。
                "events": self.events,
                "last_event": None if self.last_event is None
                else self.last_event.isoformat(timespec="seconds"),
                "lines_legacy": self.parse_health.legacy,
                "lines_iso": self.parse_health.iso,
                "lines_unparsed": self.parse_health.unparsed,
            },
            "alerts": self.alerts(),
            "gate_windows_excluded": self.gate_windows,
        }


def _parse_ts(raw: str) -> Optional[ParsedTs]:
    """解析两种日志时间戳，失败返回 None（调用方跳过并计数，不沿用旧时间）。

    - legacy ``2026-12-14 13:35:02,123``：无时区 → 日志墙钟（150 上是 CST）。
    - ISO ``2026-12-14T13:35:02.123+08:00`` / ``...Z``：带时区 → 统一换成 UTC；
      原偏移单独记录，供日志时钟投票，避免把带时区的行当墙钟猜。
    """
    text = raw.strip()
    if "T" in text:
        text = re.sub(r"([+-]\d{2})(\d{2})\b", r"\1:\2", text)  # +0800 → +08:00
        text = text.replace("Z", "+00:00")
    else:
        # 3.10 只接受小数点，不能直接传毫秒逗号。
        text = text.replace(",", ".")
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    if value.tzinfo is None:
        return ParsedTs(value, False)
    offset = value.utcoffset()
    hours = None if offset is None else offset.total_seconds() / 3600.0
    return ParsedTs(value.astimezone(timezone.utc).replace(tzinfo=None),
                    True, hours)


def _split_ts(line: str) -> tuple[Optional[str], str]:
    """拆出时间戳 token 与正文；无时间戳的行返回 (None, 原行)。"""
    m = _TS_TOKEN.match(line)
    if not m:
        return None, line
    return m.group(1), line[m.end():]


def _to_log_clock(parsed: ParsedTs, offset: timedelta) -> datetime:
    """把解析结果落到日志时钟（窗口/文件 mtime 都用这个基准）。"""
    return parsed.value + offset if parsed.tz_aware else parsed.value


def _log_files(log_dir: Path) -> list[Path]:
    files = sorted(log_dir.glob("livetalking.log*"), key=lambda p: p.stat().st_mtime)
    return files


def clock_offset(log_dir: Path) -> timedelta:
    """日志时钟相对 UTC 的偏移（按最近时间戳的“整点多数”投票）。

    150 上 kunyu-app 用 TZ=Asia/Shanghai 写日志（UTC+8），但同一份共享日志
    里也可能有按 UTC 写日志的测试实例。用“最后一条 vs 文件 mtime”会被混写
    带偏（曾算出 -8h，窗口全空），所以取最近 N 条时间戳相对 utcnow 的整点
    偏移，谁多听谁的。

    ISO 行自带偏移（#252 之后 app.log 就是这样），直接按行内偏移投票，不去
    猜墙钟；legacy 行无时区，仍按“墙钟 vs utcnow”投票。
    """
    from collections import Counter
    now_utc = datetime.utcnow()
    votes: Counter = Counter()
    for path in list(reversed(_log_files(log_dir)))[:2]:
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as handle:
                tail_lines = deque(handle, maxlen=400)
        except OSError:
            continue
        for line in tail_lines:
            token, _body = _split_ts(line)
            if token is None:
                continue
            parsed = _parse_ts(token)
            if parsed is None:
                continue
            if parsed.tz_aware:
                hours = round(parsed.offset_hours or 0.0)
            else:
                hours = round((parsed.value - now_utc).total_seconds() / 3600.0)
            if -14 <= hours <= 14:
                votes[hours] += 1
    if not votes:
        return timedelta(0)
    hours = votes.most_common(1)[0][0]
    return timedelta(hours=hours)


def log_now(log_dir: Path, offset: Optional[timedelta] = None) -> datetime:
    return datetime.utcnow() + (offset if offset is not None else clock_offset(log_dir))


def iter_events(lines: Iterable[str], since: Optional[datetime] = None,
                until: Optional[datetime] = None,
                offset: timedelta = timedelta(0),
                health: Optional[ParseHealth] = None,
                warmup_lookback: timedelta = timedelta(0)) -> Iterable[tuple]:
    """Yield (timestamp, kind, payload) from log lines.

    legacy/ISO 时间戳都先归一成日志时钟（UTC + offset）再和 since/until 比较；
    看起来是时间戳却解析失败的行整行跳过并计入 ``health.unparsed``，其后的续
    行也不得继承上一条有效时间（否则会把废行算进窗口）。真正的多行续行（行
    首不是时间戳）沿用上一条时间戳。

    窗口前的回看（``warmup_lookback``）只产出 ``video_start``：窗口边界恰好落在
    建连首 100 帧里时，也能把那条样本标成 connection_warmup。
    """
    ts: Optional[datetime] = None
    for line in lines:
        token, body = _split_ts(line)
        if token is not None:
            parsed = _parse_ts(token)
            ts = None if parsed is None else _to_log_clock(parsed, offset)
            if health is not None:
                if parsed is None:
                    health.unparsed += 1
                elif parsed.tz_aware or "T" in token:
                    health.iso += 1
                else:
                    health.legacy += 1
        elif _DATE_LIKE.match(line):
            # 时间戳长得像但格式不认识：跳过并计数，绝不借用旧时间。
            ts = None
            if health is not None:
                health.unparsed += 1
        else:
            body = line  # 多行消息的续行，沿用上一条时间戳
        if ts is None:
            continue
        if since and ts < since:
            if (warmup_lookback and ts >= since - warmup_lookback
                    and "video start:" in body):
                yield ts, "video_start", None
            continue
        if until and ts > until:
            continue
        if m_asr := _ASR_UTT.search(body):
            yield ts, "asr_utt", float(m_asr.group(2))
        elif m_tr := _TRANSCRIPT.search(body):
            yield ts, "transcript", m_tr.group(1).strip()
        elif m_say := _HOST_SAY.search(body):
            yield ts, "host_say", (m_say.group(1), m_say.group(2).strip())
        elif m_yield := _YIELD.search(body):
            yield ts, "yield", m_yield.group(1).strip()
        elif m_tts := _TTS_POST.search(body):
            yield ts, "tts_post", m_tts.group(1)
        elif m_notify := _NOTIFY.search(body):
            try:
                event = ast.literal_eval(m_notify.group(1))
            except (ValueError, SyntaxError):
                continue
            if isinstance(event, dict):
                yield ts, "notify", event
        elif m_resync := _RESYNC.search(body):
            yield ts, "resync", int(m_resync.group(1))
        elif _VIDEO_START.search(body):
            yield ts, "video_start", None
        elif "actual avg final fps:" in body:
            m_fps = _FPS.search(body)
            yield ts, "fps", float(m_fps.group(1)) if m_fps else None


def _is_connection_warmup(ts: datetime, rate: Optional[float],
                          start: Optional[datetime]) -> bool:
    """video start 后的第一条 100 帧样本 = 建连首 100 帧（包含建连等待）。

    warm-up 样本的覆盖起点（track 创建时刻）早于 ``video start`` 的落盘时刻；
    正常批次的覆盖起点在 video start 之后，所以不会误伤。
    """
    if start is None or ts < start:
        return False
    if rate is None or not math.isfinite(rate) or rate <= 0:
        return True
    covered = FPS_BATCH_FRAMES / rate
    return ts - timedelta(seconds=covered) <= start


def _gate_windows(log_dir: Path, start: datetime, until: datetime,
                  offset: timedelta) -> list[tuple]:
    """门禁/E2E 合成的会议时间窗（这些会话的日志不能算现场信号）。

    会话由 ``[HOST] runner started session=…`` 起、``runner stopped`` 止；
    会话内出现 ``host-baseline-v1:`` 这类 run_id 就判定为门禁。
    """
    windows: list[tuple] = []
    current: Optional[dict] = None
    # 会话可能在窗口开始前就启动（门禁跑到一半才进来）：边界要往前多看
    # 一段，事件过滤仍按窗口本身。
    boundary_floor = start - timedelta(hours=4)
    for path in _log_files(log_dir):
        try:
            file_clock = datetime.utcfromtimestamp(path.stat().st_mtime) + offset
            if file_clock < start - timedelta(hours=4):
                continue
            with path.open("r", encoding="utf-8", errors="ignore") as handle:
                for line in handle:
                    # 四小时回看只用于识别会话边界和门禁标记。其余行留给
                    # iter_events 按原窗口解析，不要为它们再次构造 datetime。
                    if "[HOST] runner " not in line and not (
                            current and any(mark in line for mark in _GATE_MARKERS)):
                        continue
                    token, body = _split_ts(line)
                    parsed = _parse_ts(token) if token is not None else None
                    ts = None if parsed is None else _to_log_clock(parsed, offset)
                    if ts is None or ts > until or ts < boundary_floor:
                        continue
                    if _MEETING_START.search(body):
                        current = {"start": ts, "end": until, "gate": False}
                    elif current and any(mark in body for mark in _GATE_MARKERS):
                        current["gate"] = True
                    elif _MEETING_STOP.search(body) and current:
                        current["end"] = ts
                        if current["gate"]:
                            windows.append((current["start"], current["end"]))
                        current = None
        except OSError:
            continue
    if current and current["gate"]:
        windows.append((current["start"], current["end"]))
    return windows


def collect(windows_start: datetime, until: datetime,
            log_dir: Path = DEFAULT_LOG_DIR,
            offset: Optional[timedelta] = None) -> WindowStats:
    stats = WindowStats(start=windows_start, end=until)
    if offset is None:
        offset = clock_offset(log_dir)
    gates = _gate_windows(log_dir, windows_start, until, offset)
    stats.gate_windows = len(gates)
    # 最近一条 video start：其后第一条 100 帧样本是建连 warm-up，不计入 fps。
    warmup_start: Optional[datetime] = None

    def in_gate(ts: datetime) -> bool:
        return any(a <= ts <= b for a, b in gates)

    for path in _log_files(log_dir):
        try:
            file_clock = datetime.utcfromtimestamp(path.stat().st_mtime) + offset
            if file_clock < windows_start - timedelta(seconds=60):
                continue
            with path.open("r", encoding="utf-8", errors="ignore") as handle:
                health = stats.parse_health
                for ts, kind, payload in iter_events(
                        handle, windows_start, until, offset, health,
                        timedelta(seconds=WARMUP_LOOKBACK_SEC)):
                    if ts < windows_start:
                        # 回看只产出窗口前的 video_start；不算窗口事件。
                        if kind == "video_start":
                            warmup_start = ts
                        continue
                    if in_gate(ts):
                        continue
                    stats.events += 1
                    stats.last_event = ts
                    if kind == "asr_utt":
                        stats.utterances.append(payload)
                    elif kind == "transcript":
                        stats.transcripts.append((ts, payload))
                    elif kind == "host_say":
                        stats.host_says.append((ts, payload[0], payload[1]))
                    elif kind == "yield":
                        stats.yields += 1
                    elif kind == "tts_post":
                        stats.tts_posts.append(ts.timestamp())
                    elif kind == "notify":
                        status = payload.get("status")
                        sid = payload.get("_remote_speech_id")
                        if status == "start":
                            stats.notify_start.append((ts, sid))
                        elif status == "end":
                            stats.notify_end.append((ts, sid))
                    elif kind == "resync":
                        stats.resync_drops.append(payload)
                    elif kind == "video_start":
                        warmup_start = ts
                    elif kind == "fps":
                        warmup = _is_connection_warmup(ts, payload, warmup_start)
                        if warmup_start is not None and ts >= warmup_start:
                            warmup_start = None
                        if warmup:
                            stats.fps_warmup += 1
                        elif stats.fps.append(payload):
                            stats.fps_timeline.append((ts, payload))
        except OSError:
            continue
    return stats


def print_report(stats: WindowStats) -> None:
    summary = stats.summary()
    print(f"窗口 {summary['window'][0]} → {summary['window'][1]}")
    asr = summary["asr"]
    print(f"  输入：ASR 段 {asr['utterances']} 个"
          f"，短段占比 {asr['short_share'] if asr['short_share'] is not None else 'n/a'}")
    for item in asr["transcripts"]:
        print(f"    {item['t']} {item['text']}")
    host = summary["host"]
    print(f"  主持：播报 {host['lines']} 句，其中紧接用户发言 {host['early_replies']} 句"
          f"，让出话权 {host['yields']} 次")
    tts = summary["tts"]
    print(f"  播报：TTS 请求 {tts['requests']} 次，请求间隔中位 {tts['request_gap_p50_s']}s")
    play = summary["playback"]
    fps_min = f"{play['fps_min']}fps" if play["fps_min"] is not None else "n/a"
    fps_avg = f"{play['fps_avg']}fps" if play["fps_avg"] is not None else "n/a"
    print(f"  音轨：段间停顿 >0.5s {play['speech_gaps_gt_0_5s']} 次（最大 {play['speech_gap_max_s']}s）"
          f"；最低 {fps_min}；按时长加权 {fps_avg}（{play['fps_samples']} 个样本）"
          f"；活动 {play['active_seconds']}s / 空闲 {play['idle_seconds']}s"
          f"（idle_mix={str(play['idle_mix']).lower()}，"
          f"建连 warm-up {play['fps_warmup_samples']} 条不计）"
          f"；追帧丢帧最多 {play['resync_drops_max']} 帧")
    sampling = summary["sampling"]
    if summary["alerts"]:
        print("  ⚠ " + "；".join(summary["alerts"]))
    elif sampling["events"] == 0:
        print(f"  本窗口无采样：窗口内没有可用的日志事件（文件内可解析 "
              f"legacy {sampling['lines_legacy']} 行 / ISO {sampling['lines_iso']} 行，"
              f"解析失败跳过 {sampling['lines_unparsed']} 行）；"
              f"无发帧样本，无活动，不告警（不能判断是否掉帧，"
              f"也不能沿用窗口外的旧样本）")
    elif not play["fps_samples"]:
        print("  本窗口无发帧样本（无活动），不告警；不能判断是否掉帧")
    else:
        print("  ✓ 本窗口未发现切段/接话/掉帧异常")
    if sampling["events"] and sampling["lines_unparsed"]:
        print(f"  另有 {sampling['lines_unparsed']} 行时间戳解析失败，已跳过未计入窗口")


def resolve_offset(log_dir: Path, hours: Optional[float]) -> timedelta:
    """显式 --log-offset-hours 优先；否则按最近时间戳多数投票。"""
    if hours is not None:
        return timedelta(hours=hours)
    return clock_offset(log_dir)


def run_once(minutes: int, log_dir: Path, hours: Optional[float] = None) -> int:
    offset = resolve_offset(log_dir, hours)
    until = log_now(log_dir, offset)
    start = until - timedelta(minutes=minutes)
    stats = collect(start, until, log_dir, offset)
    print(f"[monitor] log clock offset {offset} (window in log clock)")
    print_report(stats)
    return 0


def run_follow(window: int, out_dir: Path, log_dir: Path,
               hours: Optional[float] = None) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl = out_dir / "live-signals.jsonl"
    human = out_dir / "live-signals.log"
    offset = resolve_offset(log_dir, hours)
    start = log_now(log_dir, offset) - timedelta(seconds=window)
    print(f"[monitor] watching {log_dir}/livetalking.log*, window={window}s, "
          f"clock offset {offset}, out={out_dir}", flush=True)
    try:
        while True:
            time.sleep(window)
            now = log_now(log_dir, offset)
            stats = collect(start, now, log_dir, offset)
            summary = stats.summary()
            with jsonl.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(summary, ensure_ascii=False) + "\n")
            with human.open("a", encoding="utf-8") as handle:
                ts = now.strftime("%Y-%m-%d %H:%M:%S")
                handle.write(f"[{ts}] ASR 段 {summary['asr']['utterances']}"
                             f"，短段 {summary['asr']['short_share']}"
                             f"，TTS {summary['tts']['requests']} 请求"
                             f"，停顿>0.5s {summary['playback']['speech_gaps_gt_0_5s']}"
                             f"，fps_min {summary['playback']['fps_min']}"
                             f"，fps_avg {summary['playback']['fps_avg']}"
                             f"，fps_samples {summary['playback']['fps_samples']}"
                             f"，fps_warmup {summary['playback']['fps_warmup_samples']}"
                             f"，active_seconds {summary['playback']['active_seconds']}"
                             f"，idle_seconds {summary['playback']['idle_seconds']}"
                             f"，idle_mix {summary['playback']['idle_mix']}"
                             f"，fps_invalid {summary['playback']['fps_invalid']}"
                             f"，events {summary['sampling']['events']}"
                             f"，lines legacy/ISO/跳过 "
                             f"{summary['sampling']['lines_legacy']}/"
                             f"{summary['sampling']['lines_iso']}/"
                             f"{summary['sampling']['lines_unparsed']}"
                             f"，alerts {len(summary['alerts'])}\n")
                for alert in summary["alerts"]:
                    handle.write(f"  ⚠ {alert}\n")
            if not summary["sampling"]["events"]:
                print(f"[monitor {now.strftime('%H:%M:%S')}] 本窗口无采样："
                      f"窗口内没有可用日志事件，不沿用旧样本", flush=True)
            if summary["sampling"]["lines_unparsed"]:
                print(f"[monitor {now.strftime('%H:%M:%S')}] 已跳过 "
                      f"{summary['sampling']['lines_unparsed']} 行时间戳解析失败",
                      flush=True)
            for alert in summary["alerts"]:
                print(f"[monitor {now.strftime('%H:%M:%S')}] ⚠ {alert}", flush=True)
            start = now
    except KeyboardInterrupt:
        return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--once", action="store_true", help="分析最近 N 分钟后退出")
    parser.add_argument("--minutes", type=int, default=30)
    parser.add_argument("--follow", action="store_true", help="常驻，每 window 秒落一条摘要")
    parser.add_argument("--window", type=int, default=120)
    parser.add_argument(
        "--log-offset-hours", type=float, default=None,
        help="日志时钟相对 UTC 的偏移（150 上 kunyu-app 是 8）；默认自动投票")
    args = parser.parse_args(argv)
    if not args.log_dir.is_dir():
        print(f"log dir not found: {args.log_dir}", file=sys.stderr)
        return 2
    if args.follow:
        return run_follow(max(30, args.window), args.out, args.log_dir,
                          args.log_offset_hours)
    return run_once(max(1, args.minutes), args.log_dir, args.log_offset_hours)


if __name__ == "__main__":
    raise SystemExit(main())
