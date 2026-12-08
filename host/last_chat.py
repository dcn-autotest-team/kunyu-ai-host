"""最近一次编导台 chat 回答的落盘缓存。

LLM 长回答会按 `HOST_CHAT_MAX_SPEECH_CHARS` 截断朗读，但完整回答仍要能被
编导台查看（“只显示不朗读”）：`llm.py` 在流结束后原子写入这里，编导台的
「抓取最近答疑」在 host_log 没有结构化资料时回退到这里。文件默认在
`meeting_host/chat/last.json`（sync-150 不覆盖 meeting_host/）。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict

_LOCK = threading.Lock()


def last_chat_path() -> Path:
    return Path(os.getenv("HOST_LAST_CHAT_PATH", "meeting_host/chat/last.json"))


def write_last_chat(prompt: str, text: str, *, spoken_chars: int = 0,
                    capped: bool = False) -> bool:
    if not text:
        return False
    path = last_chat_path()
    payload = {
        "ts": round(time.time(), 3),
        "prompt": str(prompt or "")[:2000],
        "text": str(text)[:6000],
        "chars": len(str(text)),
        "spoken_chars": int(spoken_chars),
        "capped": bool(capped),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp.%d.%s" % (
            os.getpid(), threading.get_ident()))
        with _LOCK:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False,
                          separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        return True
    except Exception:
        return False


def read_last_chat(path: Path | None = None) -> Dict[str, Any]:
    path = path or last_chat_path()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return {}
    if not isinstance(data, dict) or not data.get("text"):
        return {}
    return data
