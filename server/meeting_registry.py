"""会议实例（meeting instance）注册表。

一场会议 = 一个服务端权威 ``instance_id``（uuid4 hex），同时就是节目会话 id
（``program_session_id == instance_id``）。会议状态为 ``starting|live|closing|closed|cancelled``
（另留 ``failed`` 供启动失败收尾）：``starting`` 是「已预约、尚未起 runner」的占位，
可由 prepare 创建/幂等更新，start 成功后转 ``live``；关闭后不可复用，只作留档。
``starts_at`` 是预约墙钟时间（epoch 毫秒，可空），与 ``started_at``（实际开局）分开。

自动开局（starting + starts_at 到点）：用 ``start_claim`` 字段做 CAS 领取，同一记录
同一时刻只允许一个开局者（调度器或人工 start）；领取有 TTL，进程崩溃后可重试。
失败记账写 ``auto_start_attempts``/``auto_start_next_at``/``last_start_error``，
连续失败到上限置 ``auto_start_paused``（记录仍是 starting，可人工 start 或重新预约）。

存储：``root/<instance_id>.json``，临时文件 + ``os.replace`` 原子落盘；纯标准库，
不引数据库。事件/业务大会标识走 ``event_id``（可选），与会议身份解耦；``event``
（事件包原始对象）也随预约留存，自动开局时原样交给 runner。
"""
from __future__ import annotations

import heapq
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

logger = logging.getLogger(__name__)

ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
ACTIVE_STATES = ("starting", "live", "closing")
KNOWN_STATES = ("starting", "live", "closing", "closed", "failed", "cancelled")
REASON_MAX = 300
DEFAULT_ROOT = "meeting_host/meetings"
DEFAULT_START_CLAIM_TTL_MS = 60_000
CLAIM_KEY = "start_claim"
HOST_MAX = 120


def _clean_host(value: Any) -> Optional[str]:
    """操作员显示名：字符串 trim，空/缺省 → None，超长按 _text 风格截到 120。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("host must be a string")
    return value.strip()[:HOST_MAX] or None


def _clean_reason(value: Any) -> Optional[str]:
    """改期/取消原因：字符串 trim，空→None，超长截到 300；非字符串抛 ValueError。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("reason must be a string")
    return value.strip()[:REASON_MAX] or None


def validate_instance_id(value: Any) -> str:
    """校验并规范化 instance_id；非法抛 ValueError。"""
    if not isinstance(value, str):
        raise ValueError("instance_id 必须是字符串")
    value = value.strip()
    if not ID_RE.fullmatch(value):
        raise ValueError("instance_id 格式不正确（应为 8–64 位字母、数字、下划线或短横线）")
    return value


def _now_ms(clock: Callable[[], float]) -> int:
    return int(clock() * 1000)


class MeetingRegistry:
    """一场会议一条 JSON 记录；写盘原子、进程内线程安全、读盘权威。"""

    def __init__(self, root: Any = DEFAULT_ROOT,
                 clock: Optional[Callable[[], float]] = None) -> None:
        self.root = Path(root)
        self.clock = clock or time.time
        self._lock = threading.Lock()
        self.root.mkdir(parents=True, exist_ok=True)

    # ── 路径 ────────────────────────────────────────────────
    def path_for(self, instance_id: str) -> Path:
        return self.root / (instance_id + ".json")

    # ── 读 ──────────────────────────────────────────────────
    def get(self, instance_id: str) -> Optional[Dict[str, Any]]:
        try:
            instance_id = validate_instance_id(instance_id)
        except ValueError:
            return None
        return self._read(self.path_for(instance_id))

    def active(self) -> Optional[Dict[str, Any]]:
        """state 为 starting/live/closing 的最新一场（按 started_at，同刻按 id）。

        ``starting`` 的 ``started_at`` 为 None（按 0 参与排序），只有存在多条
        预约记录时才靠 instance_id 决胜；正常流程同刻只有一场 starting。
        """
        latest = None
        latest_key = None
        for record in self._iter_records():
            if record.get("state") not in ACTIVE_STATES:
                continue
            key = (int(record.get("started_at") or 0), record.get("instance_id") or "")
            if latest_key is None or key >= latest_key:
                latest, latest_key = record, key
        return latest

    def list(self, limit: int = 50) -> List[Dict[str, Any]]:
        """最近 limit 场（started_at 倒序；未开局的 starting 排在其后）。limit<=0 返回空表。"""
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 50
        if limit <= 0:
            return []
        return heapq.nlargest(
            limit, self._iter_records(),
            key=lambda r: (int(r.get("started_at") or 0), r.get("instance_id") or ""),
        )

    # ── 写 ──────────────────────────────────────────────────
    def create(self, *, event_id: Optional[str] = None,
               instance_id: Optional[str] = None,
               program_session_id: Optional[str] = None,
               agenda: Any = None,
               state: str = "live",
               title: Optional[str] = None,
               starts_at: Optional[int] = None,
               event: Any = None,
               host: Any = None) -> Dict[str, Any]:
        """新建一条记录；默认仍是旧的 ``state=live``（现有调用方语义不变）。

        ``state="starting"`` 时 ``started_at=None``，预约时间放 ``starts_at``；
        ``live`` 仍以创建时刻为 ``started_at``。显式 ``title`` 优先于 agenda/event_id 推导。
        ``event``（事件包原始对象）随记录留存，自动开局时原样交给 runner；
        ``host`` 是操作员显示名（trim，空→None，≤120 字），不拿 meeting_id 冒充。
        """
        if state not in KNOWN_STATES:
            raise ValueError("state must be one of: " + ", ".join(KNOWN_STATES))
        instance_id = validate_instance_id(instance_id if instance_id is not None
                                           else uuid.uuid4().hex)
        program_session_id = validate_instance_id(program_session_id if program_session_id is not None
                                                  else instance_id)
        with self._lock:
            if self.path_for(instance_id).exists():
                raise ValueError("meeting instance already exists")
            record = self._build_record(instance_id, program_session_id, state=state,
                                        event_id=event_id, agenda=agenda, title=title,
                                        starts_at=starts_at, event=event, host=host)
            self._write(record)
            return dict(record)

    def prepare(self, *, instance_id: Optional[str] = None,
                event_id: Optional[str] = None,
                title: Optional[str] = None,
                starts_at: Optional[int] = None,
                agenda: Any = None,
                event: Any = None,
                host: Any = None) -> Dict[str, Any]:
        """创建或幂等更新一场 ``state=starting`` 的会议（同刻只有一场在准备）。

        - 没有 starting 记录（或给了不存在的 ``instance_id``）→ 新建；``instance_id``
          缺省用 uuid4 hex。
        - 已有 starting 记录（或 ``instance_id`` 指向它）→ 就地更新 ``starts_at``/
          ``title``/``event_id``/``agenda``/``event``/``host``，不换 id、不新建记录。
        - 命中的记录已是 live/closing/closed → ValueError（调用方转 409）。

        ``host`` 为操作员显示名；缺省（None）保留旧值，空串/空白 → None 清除。
        ``starts_at`` 为预约墙钟 epoch 毫秒，``None`` 表示不排期；改期（starts_at
        变化）会清掉自动开局的失败退避/暂停标记，让新一轮预约重新计时。整个过程
        持锁，扫描 + 落盘原子。已在自动开局领取中也不阻塞（领取方拿到的旧副本
        只用于启动，新预约以盘上为准）。
        """
        if instance_id is not None:
            instance_id = validate_instance_id(instance_id)
        if starts_at is not None:
            starts_at = int(starts_at)
        with self._lock:
            record: Optional[Dict[str, Any]] = None
            if instance_id is not None:
                record = self._read(self.path_for(instance_id))
            else:
                for candidate in self._all():
                    if candidate.get("state") == "starting":
                        record = candidate
                        break
            if record is None:
                instance_id = validate_instance_id(instance_id if instance_id is not None
                                                   else uuid.uuid4().hex)
                record = self._build_record(instance_id, instance_id, state="starting",
                                            event_id=event_id, agenda=agenda,
                                            title=title, starts_at=starts_at,
                                            event=event, host=host)
                self._write(record)
                return dict(record)
            if record.get("state") != "starting":
                raise ValueError("meeting instance is not starting")
            old_starts_at = record.get("starts_at")
            record["starts_at"] = starts_at
            if old_starts_at != starts_at:
                for key in ("auto_start_attempts", "auto_start_next_at",
                            "auto_start_paused", "last_start_error"):
                    record.pop(key, None)
            if event_id is not None:
                record["event_id"] = event_id
            if event is not None:
                record["event"] = event
            if host is not None:
                record["host"] = _clean_host(host)
            if title is not None:
                record["title"] = title.strip() or None
            elif agenda is not None:
                record["title"] = self._title(agenda, record.get("event_id"))
            if agenda is not None:
                record["agenda"] = agenda
            self._write(record)
            return dict(record)

    def reschedule(self, instance_id: str, *, starts_at: int,
                   actor: Any = None, reason: Any = None) -> Dict[str, Any]:
        """改期：``starting``/``cancelled`` → ``starting`` + 新 ``starts_at``。

        - 已 live/closing/closed/failed → ValueError（调用方转 409）；正在进行的会
          必须先 close，不能在开局后悄悄改写。
        - 已是 starting 且时间相同 → 原记录原样返回（幂等：不刷新时间戳、不重排）。
        - 取消后再改期 = 恢复为「计划中」；``cancelled_*`` 字段保留作历史，
          ``state`` 才是权威。
        - 时间变化会清掉自动开局的失败退避/暂停标记，让新预约重新计时。

        不碰在途 ``start_claim``：调度器领取后会在激活锁内复核状态与 ``starts_at``，
        改到未来时主动让位，不会把会议提前起起来。
        """
        instance_id = validate_instance_id(instance_id)
        starts_at = int(starts_at)
        actor = _clean_host(actor)
        reason = _clean_reason(reason)
        with self._lock:
            record = self._read(self.path_for(instance_id))
            if record is None:
                raise ValueError("会议实例不存在")
            state = record.get("state")
            if state not in ("starting", "cancelled"):
                raise ValueError("meeting instance is not reschedulable")
            if state == "starting" and record.get("starts_at") == starts_at:
                return dict(record)
            record["state"] = "starting"
            record["starts_at"] = starts_at
            for key in ("auto_start_attempts", "auto_start_next_at",
                        "auto_start_paused", "last_start_error"):
                record.pop(key, None)
            record["rescheduled_at"] = _now_ms(self.clock)
            if actor is not None:
                record["rescheduled_by"] = actor
            if reason:
                record["rescheduled_reason"] = reason
            self._write(record)
            return dict(record)

    def cancel(self, instance_id: str, *, actor: Any = None,
               reason: Any = None) -> Dict[str, Any]:
        """取消未开始的会议：``starting`` → ``cancelled``，撤销自动开局资格。

        - 已 ``cancelled`` → 原记录原样返回（幂等：不改首次取消时间/原因）。
        - live/closing/closed/failed → ValueError（调用方转 409）：先把会结束掉。
        - 清掉 ``start_claim``：在途自动开局在领取/激活复核时失败，runner 不会起；
          失败退避标记也一并清掉，取消的会不会留下重试状态。
        """
        instance_id = validate_instance_id(instance_id)
        actor = _clean_host(actor)
        reason = _clean_reason(reason)
        with self._lock:
            record = self._read(self.path_for(instance_id))
            if record is None:
                raise ValueError("会议实例不存在")
            state = record.get("state")
            if state == "cancelled":
                return dict(record)
            if state != "starting":
                raise ValueError("meeting instance is not cancellable")
            record["state"] = "cancelled"
            record["cancelled_at"] = _now_ms(self.clock)
            if actor is not None:
                record["cancelled_by"] = actor
            if reason:
                record["cancelled_reason"] = reason
            record.pop(CLAIM_KEY, None)
            record.pop("auto_start_next_at", None)
            record.pop("auto_start_paused", None)
            self._write(record)
            return dict(record)

    def activate(self, instance_id: str, *, program_session_id: Optional[str] = None,
                 agenda: Any = None,
                 started_at: Optional[int] = None,
                 claim_token: Optional[str] = None,
                 host: Any = None) -> Dict[str, Any]:
        """``starting`` → ``live``：runner 起成功后才调用，``starts_at`` 保留作历史。

        ``host`` 非空时覆盖操作员显示名；缺省保留 prepare 时存的值（start 未带
        host 不能把已有值擦掉）。``claim_token`` 非空时校验 ``start_claim`` 仍是
        本次领取（调度器/人工各自的 token）：被别人抢走/已关闭 → ValueError，
        调用方负责回收本次 runner。成功后清掉领取标记与自动开局退避记账。
        """
        instance_id = validate_instance_id(instance_id)
        if program_session_id is not None:
            program_session_id = validate_instance_id(program_session_id)
        with self._lock:
            record = self._read(self.path_for(instance_id))
            if record is None:
                raise ValueError("会议实例不存在")
            if record.get("state") != "starting":
                raise ValueError("meeting instance is not starting")
            if claim_token is not None:
                claim = record.get(CLAIM_KEY)
                held = claim.get("token") if isinstance(claim, dict) else None
                if held != claim_token:
                    raise ValueError("meeting start claim lost")
            record["state"] = "live"
            record["started_at"] = (int(started_at) if started_at is not None
                                    else _now_ms(self.clock))
            if program_session_id is not None:
                record["program_session_id"] = program_session_id
            if agenda is not None:
                record["agenda"] = agenda
            if host is not None:
                record["host"] = _clean_host(host)
            record.pop(CLAIM_KEY, None)
            record.pop("auto_start_next_at", None)
            record.pop("auto_start_paused", None)
            record.pop("last_start_error", None)
            self._write(record)
            return dict(record)

    def claim_start(self, instance_id: str, *, token: str,
                    ttl_ms: int = DEFAULT_START_CLAIM_TTL_MS,
                    manual: bool = False) -> Optional[Dict[str, Any]]:
        """CAS 领取自动/人工开局权：成功返回记录快照，失败返回 None。

        - 记录必须仍是 ``starting``；否则 None（live/closed 都不许再起）。
        - ``manual=False`` 时尊重失败退避：``auto_start_paused`` 或未到
          ``auto_start_next_at`` → None；人工 ``manual=True`` 忽略退避。
        - 已有未过期 ``start_claim``（别的开局者）→ None；过期（进程崩溃）可抢占。
        整个过程持锁，读-判-写一次落盘，多线程/多 tick 只有一个领取者。
        """
        instance_id = validate_instance_id(instance_id)
        now = _now_ms(self.clock)
        with self._lock:
            record = self._read(self.path_for(instance_id))
            if record is None or record.get("state") != "starting":
                return None
            if not manual:
                if record.get("auto_start_paused"):
                    return None
                next_at = record.get("auto_start_next_at")
                if next_at is not None and now < int(next_at):
                    return None
            claim = record.get(CLAIM_KEY)
            if isinstance(claim, dict):
                claimed_at = claim.get("at")
                if isinstance(claimed_at, (int, float)) and \
                        now - int(claimed_at) < int(ttl_ms):
                    return None
            record[CLAIM_KEY] = {"token": token, "at": now}
            self._write(record)
            return dict(record)

    def release_start_claim(self, instance_id: str, *, token: str) -> bool:
        """释放本次领取（失败/被取消/让位）；token 不匹配时不动别人的领取。"""
        instance_id = validate_instance_id(instance_id)
        with self._lock:
            record = self._read(self.path_for(instance_id))
            if record is None:
                return False
            claim = record.get(CLAIM_KEY)
            if not isinstance(claim, dict) or claim.get("token") != token:
                return False
            record.pop(CLAIM_KEY, None)
            self._write(record)
            return True

    def note_start_failure(self, instance_id: str, *, token: str, error: Any,
                           next_at: Optional[int] = None,
                           max_attempts: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """自动开局失败记账：释放领取、累加次数、写退避时间/错误。

        到 ``max_attempts`` 置 ``auto_start_paused``（记录保持 starting，可人工
        start 或重新预约清退避）。token 不匹配（领取已被抢占）→ None 且不改盘。
        """
        instance_id = validate_instance_id(instance_id)
        with self._lock:
            record = self._read(self.path_for(instance_id))
            if record is None or record.get("state") != "starting":
                return None
            claim = record.get(CLAIM_KEY)
            if not isinstance(claim, dict) or claim.get("token") != token:
                return None
            record.pop(CLAIM_KEY, None)
            attempts = int(record.get("auto_start_attempts") or 0) + 1
            record["auto_start_attempts"] = attempts
            record["last_start_error"] = str(error)[:500]
            if next_at is not None:
                record["auto_start_next_at"] = int(next_at)
            if max_attempts is not None and attempts >= int(max_attempts):
                record["auto_start_paused"] = True
            self._write(record)
            return dict(record)

    def find_by_program_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """按当前/历史节目会话找会议实例（刷新 rebind 后 session 可能变化）。"""
        try:
            session_id = validate_instance_id(session_id)
        except ValueError:
            return None
        for record in self._all():
            if (record.get("program_session_id") == session_id
                    or record.get("instance_id") == session_id):
                return record
        return None

    def attach_session(self, instance_id: str, session_id: str) -> Dict[str, Any]:
        """把同一会议实例绑到新的节目会话（刷新/重连 rebind），实例 id 不变。"""
        instance_id = validate_instance_id(instance_id)
        session_id = validate_instance_id(session_id)
        with self._lock:
            record = self._read(self.path_for(instance_id))
            if record is None:
                raise ValueError("会议实例不存在")
            record["program_session_id"] = session_id
            self._write(record)
            return dict(record)

    def close(self, instance_id: str, *, state: str = "closed",
              ended_at: Optional[int] = None) -> Dict[str, Any]:
        """收盘；已 closed 幂等返回原记录。"""
        instance_id = validate_instance_id(instance_id)
        if state not in ("closing", "closed", "failed"):
            raise ValueError("state must be closing, closed or failed")
        with self._lock:
            record = self._read(self.path_for(instance_id))
            if record is None:
                raise ValueError("会议实例不存在")
            if record.get("state") == "closed":
                return dict(record)
            record["state"] = state
            # 取消/收尾后任何在途自动开局都不能再 activate（claim token 校验会失败）。
            record.pop(CLAIM_KEY, None)
            if record.get("ended_at") is None:
                record["ended_at"] = int(ended_at) if ended_at is not None else _now_ms(self.clock)
            self._write(record)
            return dict(record)

    # ── 内部 ────────────────────────────────────────────────
    def _build_record(self, instance_id: str, program_session_id: str, *,
                      state: str, event_id: Optional[str], agenda: Any,
                      title: Optional[str], starts_at: Optional[int],
                      event: Any = None, host: Any = None) -> Dict[str, Any]:
        now = _now_ms(self.clock)
        clean_title = title.strip() if isinstance(title, str) and title.strip() else None
        return {
            "instance_id": instance_id,
            "event_id": event_id or None,
            "event": event,
            "host": _clean_host(host),
            "program_session_id": program_session_id,
            "state": state,
            "started_at": None if state in ("starting", "cancelled") else now,
            "starts_at": int(starts_at) if starts_at is not None else None,
            "ended_at": None,
            "agenda": agenda,
            "title": clean_title or self._title(agenda, event_id),
        }

    @staticmethod
    def _title(agenda: Any, event_id: Optional[str]) -> Optional[str]:
        if isinstance(agenda, dict):
            title = agenda.get("title")
            if isinstance(title, str) and title.strip():
                return title.strip()
        if isinstance(event_id, str) and event_id.strip():
            return event_id.strip()
        return None

    def _iter_records(self) -> Iterator[Dict[str, Any]]:
        if not self.root.is_dir():
            return
        try:
            entries = list(self.root.iterdir())
        except OSError:
            logger.warning("[MEETING] registry dir unreadable: %s", self.root, exc_info=True)
            return
        for entry in entries:
            name = entry.name
            if not name.endswith(".json") or not ID_RE.fullmatch(name[:-5]):
                continue
            record = self._read(entry)
            if record is not None:
                yield record

    def _all(self) -> List[Dict[str, Any]]:
        return list(self._iter_records())

    def _read(self, path: Path) -> Optional[Dict[str, Any]]:
        try:
            with path.open("r", encoding="utf-8") as fh:
                record = json.load(fh)
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            logger.warning("[MEETING] unreadable record: %s", path, exc_info=True)
            return None
        if not isinstance(record, dict) or not record.get("instance_id"):
            return None
        # 旧记录（本字段上线前写下）没有 host：读取时补 None，get/list/API 都是 null，
        # 不报错、也不拿 meeting_id 冒充主持人。
        record.setdefault("host", None)
        return record

    def _write(self, record: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.path_for(record["instance_id"])
        fd, tmp = tempfile.mkstemp(prefix="." + record["instance_id"] + ".",
                                  suffix=".tmp", dir=str(self.root))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(record, fh, ensure_ascii=False, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
