"""Disk layout for one meeting's minutes (L0-L3), crash-tolerant and recoverable.

meeting_host/minutes/
  <stamp>.md                    # L3 published Markdown (legacy page reads this)
  <stamp>-structured/
    turns.jsonl                 # L0 append-only finals
    ledger.json                 # L1 decision/action/risk/issue/open_question
    summaries.json              # L2 rolling per-agenda summaries
    minutes.json                # L3 structured snapshot
    minutes.md                  # L3 copy inside the session directory
"""
import json
import os
import threading
from datetime import datetime
from pathlib import Path

from utils.logger import logger


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class MinutesStore:
    def __init__(self, root, session_dir=None, meeting_id="default"):
        self.root = Path(root)
        self.meeting_id = meeting_id
        self.session_dir = Path(session_dir) if session_dir else self.root / (
            datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-structured"
        )
        self.turns_path = self.session_dir / "turns.jsonl"
        self.ledger_path = self.session_dir / "ledger.json"
        self.summaries_path = self.session_dir / "summaries.json"
        self.minutes_path = self.session_dir / "minutes.json"
        self.markdown_path = self.session_dir / "minutes.md"
        self._lock = threading.Lock()
        self._ready = self.session_dir.exists()

    def ensure(self):
        with self._lock:
            if not self._ready:
                self.session_dir.mkdir(parents=True, exist_ok=True)
                self._ready = True

    def append_turn(self, turn):
        self.ensure()
        line = json.dumps(turn, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._lock:
            with open(self.turns_path, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()

    def load_turns(self):
        if not self.turns_path.exists():
            return []
        turns = []
        try:
            with open(self.turns_path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        turns.append(json.loads(line))
                    except ValueError:
                        logger.warning("[MINUTES] skip corrupt turn line: %s", line[:80])
        except OSError as exc:
            logger.warning("[MINUTES] read turns failed: %s", exc)
        return turns

    def _load_json(self, path, default):
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("[MINUTES] read %s failed: %s", path.name, exc)
            return default

    def load_ledger(self):
        data = self._load_json(self.ledger_path, {})
        return data if isinstance(data, dict) else {}

    def save_ledger(self, items, extra=None):
        self.ensure()
        data = {
            "version": 1,
            "meeting_id": self.meeting_id,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "items": items,
        }
        if extra:
            data.update(extra)
        atomic_write(self.ledger_path, json.dumps(data, ensure_ascii=False, indent=2))

    def load_summaries(self):
        data = self._load_json(self.summaries_path, {})
        return data if isinstance(data, dict) else {}

    def save_summaries(self, summaries):
        self.ensure()
        atomic_write(self.summaries_path, json.dumps(summaries, ensure_ascii=False, indent=2))

    def load_minutes(self):
        data = self._load_json(self.minutes_path, {})
        return data if isinstance(data, dict) else {}

    def save_minutes(self, doc):
        self.ensure()
        atomic_write(self.minutes_path, json.dumps(doc, ensure_ascii=False, indent=2))

    def write_markdown(self, text):
        self.ensure()
        atomic_write(self.markdown_path, text)
        return self.markdown_path


def new_session_paths(root, stamp=None):
    """Pick a non-colliding pair of root Markdown and structured session dir."""
    root = Path(root)
    stamp = stamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    markdown = root / f"{stamp}.md"
    suffix = 2
    while markdown.exists():
        markdown = root / f"{stamp}-{suffix}.md"
        suffix += 1
    session = root / f"{stamp}-structured"
    suffix = 2
    while session.exists():
        session = root / f"{stamp}-structured-{suffix}"
        suffix += 1
    return markdown, session
