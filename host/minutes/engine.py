"""Minutes engine: L0 ingest is non-blocking; LLM runs only in the worker.

Batch policy: legacy mode every 4-6 finals (default 5) or 60-90 seconds
(default 75). HOST_MINUTES_LONG_BATCH=1 switches to 180 finals / 30 minutes
and defers agenda-change flushes until the batch is full or the meeting
closes. At most HOST_MINUTES_LLM_CALLS_PER_MIN calls per rolling minute;
finalization may burst up to HOST_MINUTES_FINALIZE_MAX_CALLS. Any LLM failure
falls back to local keyword extraction; if structured writing itself fails,
brain writes legacy.
"""
import os
import math
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

from utils.logger import logger

from host.minutes import schema, summarizer
from host.minutes.extractor import Extractor
from host.minutes.store import (
    MinutesStore, atomic_write, meeting_db_path, meeting_id_for_session,
    new_session_paths,
)


def _env_flag(name, default=True):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in ("0", "false", "off", "no", "disabled")


def _env_int(name, default, low=None, high=None):
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    if low is not None:
        value = max(low, value)
    if high is not None:
        value = min(high, value)
    return value


class MinutesEngine:
    def __init__(self, meeting_id="default", agenda=None, root=None, session_dir=None,
                 markdown_path=None, llm=None, llm_enabled=None, enabled=True,
                 batch_size=None, batch_seconds=None, timeout=None, max_tokens=None,
                 max_calls_per_minute=None, now_fn=None, max_items=None,
                 max_failures=None, long_batch=None, *, defer_registration=False):
        self.meeting_id = str(meeting_id or "default")
        self.enabled = bool(enabled)
        self.agenda = [dict(x) for x in (agenda or [])]
        self._now_fn = now_fn
        self._lock = threading.RLock()
        self._queue = queue.Queue()
        self._worker = None
        self._finalized = False
        self._finalize_event = None
        self._finalize_error = ""
        self._worker_error = ""
        self._closed = False
        self._flush_scheduled = False
        self._pending = []
        self._pending_since = None
        self._processed_turns = 0
        self.items = []
        self.summaries = {}
        self.turns = []
        self._turns_by_id = {}
        self.llm_calls = 0
        self.llm_failures = 0
        self.budget_skipped = 0
        self.dropped = 0
        self.last_mode = "idle"
        self.last_error = ""
        self.long_batch = (bool(long_batch) if long_batch is not None
                           else _env_flag("HOST_MINUTES_LONG_BATCH", False))
        self.max_items = int(max_items if max_items is not None
                             else _env_int("HOST_MINUTES_MAX_ITEMS", 8, 6, 40))
        self.long_max_chars = _env_int(
            "HOST_MINUTES_LONG_MAX_CHARS", 24000, 2000, 120000)
        self.known_item_limit = _env_int("HOST_MINUTES_KNOWN_ITEMS", 12, 0, 40)
        self.long_min_call_turns = _env_int(
            "HOST_MINUTES_LONG_MIN_CALL_TURNS", 60, 0, 240)
        self.max_final_calls = _env_int(
            "HOST_MINUTES_FINALIZE_MAX_CALLS", 6, 1, 20)
        self._final_calls = 0

        default_batch = (_env_int("HOST_MINUTES_LONG_BATCH_TURNS", 180, 60, 240)
                         if self.long_batch
                         else _env_int("HOST_MINUTES_BATCH_SIZE", 5, 4, 6))
        self.batch_size = int(batch_size if batch_size is not None else default_batch)
        default_seconds = (_env_int("HOST_MINUTES_LONG_BATCH_SECONDS", 1800, 0, 3600)
                           if self.long_batch
                           else _env_int("HOST_MINUTES_BATCH_SECONDS", 75, 60, 90))
        self.batch_seconds = float(
            batch_seconds if batch_seconds is not None else default_seconds)
        default_finalize = "60" if self.long_batch else "15"
        try:
            self.finalize_timeout = float(os.getenv(
                "HOST_MINUTES_FINALIZE_TIMEOUT", default_finalize))
            if not math.isfinite(self.finalize_timeout) or self.finalize_timeout <= 0:
                raise ValueError("invalid finalize timeout")
        except ValueError:
            self.finalize_timeout = 60.0 if self.long_batch else 15.0
        self.max_calls_per_minute = int(
            max_calls_per_minute if max_calls_per_minute is not None
            else _env_int("HOST_MINUTES_LLM_CALLS_PER_MIN",
                          4 if self.long_batch else 1, 0)
        )
        if llm_enabled is None:
            llm_enabled = _env_flag("HOST_MINUTES_LLM", True)
        self.extractor = Extractor(
            llm=llm,
            enabled=bool(llm_enabled),
            timeout=float(timeout if timeout is not None
                          else _env_int("HOST_MINUTES_LLM_TIMEOUT",
                                        30 if self.long_batch else 10, 8, 45)),
            max_tokens=int(max_tokens if max_tokens is not None
                           else _env_int("HOST_MINUTES_LLM_MAX_TOKENS",
                                         2000 if self.long_batch else 600, 400, 3000)),
            max_failures=int(max_failures if max_failures is not None
                             else _env_int("HOST_MINUTES_MAX_FAILURES",
                                           3 if self.long_batch else 2, 1, 10)),
            max_items=self.max_items,
        )

        base = Path(root or os.getenv("HOST_MINUTES_DIR", "meeting_host/minutes"))
        resume = Path(session_dir) if session_dir else None
        if resume is None:
            resume_env = os.getenv("HOST_MINUTES_RESUME_DIR")
            resume = Path(resume_env) if resume_env else None
        if resume is not None:
            # 断点续跑：库里记录了 session_dir → meeting_id，优先用库里的
            resolved = meeting_id_for_session(resume, meeting_db_path(base))
            if resolved:
                self.meeting_id = resolved
            self.store = MinutesStore(base, resume, self.meeting_id)
            self.markdown_path = Path(markdown_path) if markdown_path else resume / "minutes.md"
            self._resumed = True
        else:
            self.markdown_path, session = new_session_paths(base)
            self.store = MinutesStore(base, session, self.meeting_id)
            self._resumed = False
        self._llm_stamps = []
        if defer_registration:
            # New guarded opening only: no row or prior transcript may be adopted
            # until the meeting and its director plan can be registered together.
            if self._resumed:
                raise ValueError("a new rundown cannot resume a minutes directory")
            return
        # 会议信息进库：纪要没写完也能列出这场会。
        try:
            self.store.touch_meeting(self.agenda)
        except Exception as exc:
            logger.warning("[MINUTES] meeting register failed: %s", exc)
        self._load()

    # ── state ─────────────────────────────────────────────────
    def _now(self):
        return self._now_fn() if callable(self._now_fn) else datetime.now()

    def _load(self):
        try:
            self.turns = self.store.load_turns()
            self._turns_by_id = {str(t.get("turn_id")): t for t in self.turns}
            ledger = self.store.load_ledger()
            self.items = ledger.get("items") if isinstance(ledger.get("items"), list) else []
            self.summaries = self.store.load_summaries()
            processed = ledger.get("processed_turns", 0)
            if isinstance(processed, int):
                self._processed_turns = max(0, min(processed, len(self.turns)))
            self._pending = self.turns[self._processed_turns:]
            if self._pending:
                self._pending_since = time.monotonic()
            if self.turns or self.items:
                logger.info("[MINUTES] resumed %s turns=%d items=%d",
                            self.store.session_dir, len(self.turns), len(self.items))
        except Exception as exc:
            logger.warning("[MINUTES] state load failed: %s", exc)
            self.turns, self.items, self.summaries = [], [], {}
            self._turns_by_id = {}

    def _agenda_snapshot(self, agenda_index=None, agenda_item=None):
        item = dict(agenda_item or {})
        if agenda_index is None:
            agenda_index = item.get("index", item.get("agenda_index", 0))
        try:
            index = int(agenda_index or 0)
        except (TypeError, ValueError):
            index = 0
        if not item.get("title") and 0 <= index < len(self.agenda):
            item = dict(self.agenda[index])
        item.setdefault("index", index)
        item.setdefault("title", item.get("title") or "未命名议程")
        return index, item

    # ── L0 ingest (never calls LLM) ────────────────────────────
    def ingest_final(self, turn_id, text, t=None, agenda_index=None, agenda_item=None):
        text = str(text or "").strip()
        if not self.enabled or not text:
            return None
        index, item = self._agenda_snapshot(agenda_index, agenda_item)
        turn = {
            "turn_id": turn_id,
            "t": round(float(t if t is not None else time.time()), 1),
            "text": text,
            "agenda_index": index,
            "agenda_title": item.get("title", ""),
        }
        with self._lock:
            if self._closed or self._finalize_event is not None:
                return None
            try:
                self.store.append_turn(turn)
            except Exception as exc:
                # A transient sqlite busy must not disable the extraction worker
                # for the rest of the meeting (_worker_error gates every flush).
                logger.warning("[MINUTES] append turn failed (kept in memory): %s", exc)
            self._pending.append(turn)
            self.turns.append(turn)
            self._turns_by_id[str(turn_id)] = turn
            if self._pending_since is None:
                self._pending_since = time.monotonic()
            if len(self._pending) >= self.batch_size:
                self._schedule_flush("batch")
        return turn

    def _schedule_flush(self, reason):
        with self._lock:
            if self._closed or self._finalize_event is not None or self._flush_scheduled:
                return
            self._flush_scheduled = True
            self._ensure_worker()
            self._queue.put(("flush", reason))

    def flush_item(self, reason="item", agenda_index=None, agenda_title=None,
                   wait=False, timeout=None):
        """Force a flush of pending turns (agenda change / close)."""
        with self._lock:
            if self._closed:
                return self._finalized
            if (self.long_batch and reason in ("advance", "agenda", "jump")
                    and self._finalize_event is None and not wait
                    and len(self._pending) < self.batch_size):
                return True
            event = self._finalize_event
            if event is None:
                self._ensure_worker()
                self._flush_scheduled = True
                self._queue.put(("flush", reason))
                if wait:
                    event = threading.Event()
                    self._queue.put(("barrier", event))
            if not wait:
                return True
        return event.wait(timeout if timeout is not None else self.finalize_timeout)

    # ── worker ────────────────────────────────────────────────
    def _ensure_worker(self):
        with self._lock:
            if self._closed:
                return
            if self._worker is None:
                self._worker = threading.Thread(
                    target=self._worker_loop, name="minutes-worker", daemon=True
                )
                self._worker.start()

    def _worker_loop(self):
        while True:
            try:
                task = self._queue.get(timeout=1.0)
            except queue.Empty:
                task = None
            if task is None:
                with self._lock:
                    pending = bool(self._pending)
                    since = self._pending_since
                if (pending and since and self.batch_seconds > 0
                        and time.monotonic() - since >= self.batch_seconds):
                    self._schedule_flush("timer")
                continue
            kind = task[0]
            if kind == "stop":
                self._queue.task_done()
                return
            try:
                if kind == "flush":
                    self._flush_pending(task[1])
                elif kind == "barrier":
                    task[1].set()
                elif kind == "finalize":
                    self._flush_pending("finalize")
                    self._finalized = not self._worker_error
            except Exception as exc:
                self._worker_error = str(exc) or type(exc).__name__
                logger.exception("[MINUTES] worker task failed:")
            finally:
                self._queue.task_done()
                if kind == "finalize":
                    task[1].set()
            if kind == "finalize":
                return

    def _llm_budget_ok(self, force=False):
        if force:
            return self._final_calls < self.max_final_calls
        now = time.monotonic()
        self._llm_stamps = [x for x in self._llm_stamps if now - x < 60]
        return len(self._llm_stamps) < self.max_calls_per_minute

    def _split_long(self, turns, min_tail=None):
        """Split pending turns by count and chars so one prompt stays bounded.

        A tiny tail created by a race with ingest must not become its own LLM
        call: when min_tail is set, merge it into the previous chunk.
        """
        chunks = []
        current = []
        current_chars = 0
        for turn in turns:
            text = str(turn.get("text") or "")
            if current and (len(current) >= self.batch_size
                            or (self.long_max_chars
                                and current_chars + len(text) > self.long_max_chars)):
                chunks.append(current)
                current = []
                current_chars = 0
            current.append(turn)
            current_chars += len(text) + 1
        if current:
            chunks.append(current)
        if (min_tail and len(chunks) > 1
                and len(chunks[-1]) < min_tail):
            chunks[-2].extend(chunks[-1])
            chunks.pop()
        return chunks

    def _flush_pending(self, reason="flush"):
        with self._lock:
            if self._worker_error:
                return
            pending = self._pending
            self._pending = []
            self._pending_since = None
            self._flush_scheduled = False
        if not pending:
            return
        if (self.long_batch and len(pending) < self.long_min_call_turns
                and reason not in ("finalize", "closing")):
            # A tiny tail left by a race with the worker must not become its
            # own LLM call; keep it for the next full batch or the close flush.
            with self._lock:
                self._pending = pending + self._pending
                if self._pending_since is None:
                    self._pending_since = time.monotonic()
                self._flush_scheduled = False
            return
        if self.long_batch:
            # One prompt may span several agenda items; schema.build_item
            # attributes each item to the agenda of its first valid evidence.
            min_tail = (None if reason in ("finalize", "closing")
                        else self.long_min_call_turns)
            work = [(None, chunk)
                    for chunk in self._split_long(pending, min_tail=min_tail)]
        else:
            groups = {}
            for turn in pending:
                key = (turn.get("agenda_index", 0), turn.get("agenda_title", ""))
                groups.setdefault(key, []).append(turn)
            work = list(groups.items())
        notes = {}
        for key, turns in work:
            if self.long_batch:
                index, agenda_item = None, None
            else:
                index, title = key
                agenda_item = {"index": index, "title": title or "未命名议程"}
            known = None
            if self.long_batch and self.known_item_limit:
                known = [f"{x.get('type')}:{x.get('text')}"
                         for x in self.items[-self.known_item_limit:]]
            allowed = self._llm_budget_ok(force=(reason == "finalize"))
            calls_before = self.extractor.calls
            result = self.extractor.extract(
                turns, agenda_item, llm_allowed=allowed, now=self._now(),
                known_items=known,
            )
            if self.extractor.calls > calls_before:
                self._llm_stamps.append(time.monotonic())
                self.llm_calls += 1
                if reason == "finalize":
                    self._final_calls += 1
            elif self.extractor.enabled and not allowed:
                self.budget_skipped += 1
            self.last_mode = result.mode
            if result.error:
                self.llm_failures += 1
                self.last_error = result.error
            for raw in result.items:
                item, drop_reason = schema.build_item(
                    raw, self._turns_by_id, agenda_item=agenda_item, now=self._now()
                )
                if item is None:
                    self.dropped += 1
                    logger.info("[MINUTES] drop item (%s): %s", drop_reason, str(raw)[:120])
                    continue
                schema.merge_into_ledger(self.items, item)
            if result.summary and index is not None:
                notes[index] = result.summary
        self._processed_turns += len(pending)
        self._save(notes)
        logger.info("[MINUTES] flush(%s): turns=%d items=%d mode=%s llm=%d",
                    reason, len(pending), len(self.items), self.last_mode, self.llm_calls)

    def _save(self, notes=None):
        self.summaries = summarizer.update_summaries(self.items, self.summaries, notes)
        self.store.save_summaries(self.summaries)
        self.store.save_ledger(self.items, extra={
            "llm": {"calls": self.llm_calls, "failures": self.llm_failures,
                    "budget_skipped": self.budget_skipped},
            "turns": self._processed_turns,
            "processed_turns": self._processed_turns,
        })

    def finalize(self, timeout=None):
        """Flush everything, mark final, persist summaries. Bounded wait."""
        with self._lock:
            if self._closed:
                return self._finalized
            if self._finalize_event is None:
                self._ensure_worker()
                self._finalize_event = threading.Event()
                self._queue.put(("finalize", self._finalize_event))
            event = self._finalize_event
        if not event.wait(timeout if timeout is not None else self.finalize_timeout):
            self._finalize_error = "structured minutes finalization timed out"
            return False
        if not self._finalized:
            self._finalize_error = self._worker_error or "structured minutes finalization failed"
        return self._finalized

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            worker = self._worker
            if worker is not None and self._finalize_event is None:
                self._queue.put(("stop", None))
        if worker is not None:
            worker.join(1.0)

    # ── L3 output ─────────────────────────────────────────────
    def write_minutes(self, context=None):
        """Persist L3 snapshot + Markdown. Returns {ok, path, ...}; never raises."""
        context = context or {}
        ok = False
        try:
            if not self.finalize():
                self.last_error = self._finalize_error or "structured minutes engine is closed"
                return {"ok": False, "error": self.last_error, "path": str(self.markdown_path)}
            meeting = context.get("meeting") or {}
            agenda = context.get("agenda") or self.agenda
            sections = context.get("sections") or {}
            meta = {
                "structured": "ok",
                "turns": len(self.turns),
                "mode": self.last_mode,
                "llm_calls": self.llm_calls,
                "llm_failures": self.llm_failures,
                "fallback": bool(self.llm_failures or self.budget_skipped),
            }
            doc = {
                "version": 1,
                "meeting_id": self.meeting_id,
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "meeting": meeting,
                "agenda": agenda,
                "items": self.items,
                "summaries": list(self.summaries.values()),
                "counts": {
                    kind: sum(1 for x in self.items if x.get("type") == kind)
                    for kind in schema.ITEM_TYPES
                },
                "turns": len(self.turns),
                "llm": {
                    "calls": self.llm_calls,
                    "failures": self.llm_failures,
                    "budget_skipped": self.budget_skipped,
                    "enabled": self.extractor.enabled,
                },
                "fallback": meta["fallback"],
                "session_dir": str(self.store.session_dir),
            }
            self.store.save_minutes(doc)
            markup = summarizer.render_minutes(
                meeting, agenda, self.items, self.summaries, sections, meta
            )
            session_md = self.store.write_markdown(
                markup, md_name=Path(self.markdown_path).name
            )
            if Path(self.markdown_path) != session_md:
                atomic_write(self.markdown_path, markup)
            logger.info("[MINUTES] minutes written: %s items=%d llm=%d",
                        self.markdown_path, len(self.items), self.llm_calls)
            ok = True
            return {
                "ok": True,
                "path": str(self.markdown_path),
                "db": str(self.store.db_path),
                "session_dir": str(self.store.session_dir),
                "items": len(self.items),
                "llm_calls": self.llm_calls,
                "fallback": meta["fallback"],
            }
        except Exception as exc:
            logger.exception("[MINUTES] structured minutes failed:")
            self.last_error = str(exc)[:200]
            return {"ok": False, "error": self.last_error, "path": str(self.markdown_path)}
        finally:
            # Keep the engine open when finalization fails (timeout included) so
            # "结束并出纪要" can be retried instead of losing structured minutes.
            if ok:
                self.close()

    def status(self):
        with self._lock:
            return {
                "enabled": self.enabled,
                "session_dir": str(self.store.session_dir),
                "turns": len(self.turns),
                "items": len(self.items),
                "pending": len(self._pending),
                "llm_calls": self.llm_calls,
                "llm_failures": self.llm_failures,
                "budget_skipped": self.budget_skipped,
                "llm_enabled": self.extractor.enabled,
                "long_batch": self.long_batch,
                "max_items": self.max_items,
                "last_mode": self.last_mode,
                "last_error": self.last_error,
                "markdown_path": str(self.markdown_path),
            }
