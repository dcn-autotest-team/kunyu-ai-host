"""大会事件包控制后端：实时状态、控制动作与依赖健康检查。

本模块只依赖 host.runner 暴露的 runner/brain 现有方法，不改核心代码。
brain 上不存在的可选能力（jump_to/skip_current/mute 等）一律明确报
unsupported，绝不私改私有字段（mute 的降级除外，见 _mute_fallback）。
"""
from __future__ import annotations

import asyncio
import inspect
import os
import queue
import re
import time

import aiohttp

from utils.logger import logger

LIVE_STATES = ("discussing", "closing")

# 健康检查目标：都可在 150 用 EVENT_HEALTH_* 覆盖
HEALTH_TARGETS = (
    ("host", "EVENT_HEALTH_HOST", "https://127.0.0.1:8010/api/host/status"),
    ("render", "EVENT_HEALTH_RENDER", "http://127.0.0.1:18830/health"),
    ("tts", "EVENT_HEALTH_TTS", "http://127.0.0.1:8002/health"),
    ("asr", "EVENT_HEALTH_ASR", "http://127.0.0.1:18800/healthz"),
    ("llm", "EVENT_HEALTH_LLM", "http://127.0.0.1:18010/v1/models"),
)
# 允许更细的变量名覆盖（例如 EVENT_HEALTH_HOST_STATUS）
HEALTH_ENV_ALIASES = {
    "host": ("EVENT_HEALTH_HOST_STATUS",),
    "render": ("EVENT_HEALTH_RENDER_HEALTH",),
    "tts": ("EVENT_HEALTH_TTS_HEALTH",),
    "asr": ("EVENT_HEALTH_ASR_HEALTH",),
    "llm": ("EVENT_HEALTH_LLM_MODELS",),
}
HEALTH_TIMEOUT_SECONDS = 2.0


class ControlError(ValueError):
    """控制动作不合法（HTTP 层统一转 400 invalid）。"""


def _brain_of(runner):
    return getattr(runner, "brain", None) if runner is not None else None


def _require_live_brain(runner):
    brain = _brain_of(runner)
    if brain is None or getattr(brain, "state", None) not in LIVE_STATES:
        raise ControlError("host is not running")
    return brain


def brain_meeting_id(runner):
    """Return any brain meeting identity, including a just-closed meeting."""
    brain = _brain_of(runner)
    if brain is None:
        return None
    value = getattr(brain, "meeting_id", None)
    if not isinstance(value, str) or not value.strip():
        event = getattr(brain, "event", None)
        if isinstance(event, dict):
            value = event.get("meeting_id")
    if not isinstance(value, str) or not value.strip():
        status = getattr(brain, "status", None)
        if callable(status):
            try:
                value = _as_dict(status()).get("meeting_id")
            except Exception:
                value = None
    return str(value).strip() if isinstance(value, str) and value.strip() else None


def active_meeting_id(runner):
    """Return the meeting identity only while it is actually live."""
    brain = _brain_of(runner)
    if brain is None or getattr(brain, "state", None) not in LIVE_STATES:
        return None
    return brain_meeting_id(runner)


def assert_pack_scope(runner, pack=None):
    """Reject control writes aimed at a different running meeting.

    Legacy callers that omit a pack remain compatible. When both the pack and
    the live brain expose meeting IDs, they must match.
    """
    if not isinstance(pack, dict):
        return
    wanted = pack.get("meeting_id")
    if not isinstance(wanted, str) or not wanted.strip():
        return
    active = active_meeting_id(runner)
    if active and active != wanted.strip():
        raise ControlError("event pack is not the running meeting")


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _int_or_none(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value.strip()):
        return int(value)
    return None


def live_state(runner=None, pack=None):
    """事件包实时状态：runner.status() + brain.status() 的聚合。

    elapsed_sec = now - item_started_at；remaining_sec = minutes*60 - elapsed，
    允许为负，表示该项已超时。若提供了 pack 且正在运行的会议属于另一个
    meeting_id，则只返回不可用快照，避免把另一场活动的议程/状态泄露给控制台。
    """
    active = brain_meeting_id(runner)
    wanted = pack.get("meeting_id") if isinstance(pack, dict) else None
    if isinstance(wanted, str) and wanted.strip() and active and active != wanted.strip():
        return {
            "available": False,
            "running": False,
            "state": None,
            "current": None,
            "agenda": [],
            "item": None,
            "next": None,
            "item_started_at": None,
            "elapsed_sec": None,
            "remaining_sec": None,
            "speaking": False,
            "muted": False,
            "standby": False,
            "asr_connected": False,
            "tts_backend": None,
            "source_rms": 0.0,
            "source_error": None,
            "error": None,
            "meeting_id": None,
        }
    status = {}
    if runner is not None:
        try:
            status = _as_dict(runner.status())
        except Exception as exc:
            logger.warning("[EVENT] runner.status failed: %s", exc)
            status = {"error": str(exc)}

    brain = _brain_of(runner)
    brain_status = _as_dict(status.get("brain"))
    if brain is not None and not brain_status:
        # runner.status() 通常已带 brain 快照；没有时再单独取一次
        try:
            brain_status = _as_dict(brain.status())
        except Exception as exc:
            logger.warning("[EVENT] brain.status failed: %s", exc)
            brain_status = {"error": str(exc)}

    # brain 的状态优先；没有 brain（或 status 失败）时退回 runner.status 里的字段
    base = brain_status if brain_status else _as_dict(status.get("brain"))
    if not base:
        base = status

    agenda = base.get("agenda")
    if not isinstance(agenda, list):
        raw_agenda = getattr(brain, "agenda", None) if brain is not None else None
        if isinstance(raw_agenda, list):
            agenda = [
                dict(item) if isinstance(item, dict) else item
                for item in raw_agenda
            ]
        else:
            agenda = []

    current = _int_or_none(base.get("current"))
    if current is None:
        current = _int_or_none(getattr(brain, "current", None)) if brain is not None else None

    item = None
    next_item = None
    if isinstance(current, int) and 0 <= current < len(agenda):
        if isinstance(agenda[current], dict):
            item = dict(agenda[current])
        if current + 1 < len(agenda) and isinstance(agenda[current + 1], dict):
            next_item = dict(agenda[current + 1])

    start = getattr(brain, "item_started_at", None) if brain is not None else None
    if start is None:
        start = base.get("item_started_at")

    elapsed = None
    remaining = None
    if isinstance(start, (int, float)) and not isinstance(start, bool):
        elapsed = round(time.time() - float(start), 1)
        if item is not None:
            minutes = _int_or_none(item.get("minutes")) or 0
            remaining = round(minutes * 60 - elapsed, 1)
    elif item is not None:
        minutes = _int_or_none(item.get("minutes")) or 0
        remaining = float(minutes * 60)

    speaking = base.get("speaking")
    if speaking is None and brain is not None and callable(getattr(brain, "is_speaking", None)):
        try:
            speaking = brain.is_speaking()
        except Exception:
            speaking = False

    def _flag(*names):
        if brain is None:
            return False
        for name in names:
            if hasattr(brain, name):
                return bool(getattr(brain, name))
        return False

    state = base.get("state")
    if state is None and brain is not None:
        state = getattr(brain, "state", None)

    return {
        "available": brain is not None,
        "running": bool(status.get("running")),
        "state": state,
        "current": current,
        "agenda": agenda,
        "item": item,
        "next": next_item,
        "item_started_at": start,
        "elapsed_sec": elapsed,
        "remaining_sec": remaining,
        "speaking": bool(speaking),
        # 核心目前没有静音/待机字段；扩展实现后自动读取，缺失时退回 status
        "muted": _flag("muted", "_muted") or bool(base.get("muted", False)),
        "standby": _flag("standby", "_standby") or bool(base.get("standby", False)),
        "asr_connected": bool(status.get("asr_connected")),
        "tts_backend": status.get("tts_backend"),
        "source_rms": status.get("source_rms", 0.0),
        "source_error": status.get("source_error"),
        "error": status.get("error") or base.get("error"),
        "meeting_id": status.get("meeting_id") or base.get("meeting_id"),
    }


def _parse_index(value, label="index"):
    if isinstance(value, bool):
        raise ControlError(f"{label} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value.strip()):
        return int(value.strip())
    raise ControlError(f"{label} must be an integer")


def _speaks_with_force(speak):
    """检查 brain.speak 是否接受 force 关键字（核心实现目前不接受）。"""
    try:
        signature = inspect.signature(speak)
    except (TypeError, ValueError):
        return False
    params = signature.parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return True
    return "force" in params


def _drain_say_queue(brain):
    """逐项 get_nowait + task_done 清空播报队列，返回清掉的条数。"""
    say_queue = getattr(brain, "_say_queue", None)
    if say_queue is None:
        return 0
    cleared = 0
    while True:
        try:
            say_queue.get_nowait()
        except queue.Empty:
            break
        try:
            say_queue.task_done()
        except ValueError:
            pass
        cleared += 1
    return cleared


def _mute_fallback(brain):
    """核心没有 mute() 时的降级：停当前句并清空待播队列。"""
    interrupt = getattr(brain, "interrupt", None)
    if not callable(interrupt):
        raise ControlError("unsupported: host brain has no mute()/interrupt()")
    interrupt()
    cleared = _drain_say_queue(brain)
    return (
        cleared,
        "degraded mute: 只停了当前句/队列，自动回答仍可能再开口，"
        "建议核心扩展 brain.mute()/unmute()（本次清掉 %d 条待播）" % cleared,
    )


def _resolve_script_text(params, pack):
    text = params.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()

    index = params.get("index")
    if index is None:
        raise ControlError("text or index is required")
    index = _parse_index(index, "index")
    if not isinstance(pack, dict):
        raise ControlError("pack name is required when speak_script uses index")
    agenda = pack.get("agenda")
    if not isinstance(agenda, list) or not 0 <= index < len(agenda):
        raise ControlError("index out of range")
    item = agenda[index]
    script = item.get("script") if isinstance(item, dict) else None
    if not isinstance(script, str) or not script.strip():
        raise ControlError("agenda item has no script")
    return script.strip()


def _call_speak(brain, text):
    speak = getattr(brain, "speak", None)
    if not callable(speak):
        raise ControlError("unsupported: host brain has no speak()")
    if _speaks_with_force(speak):
        speak(text, kind="manual", interrupt=True, force=True)
    else:
        # 核心目前的 speak 没有 force：仍然播，只是不承诺抢占优先级
        speak(text, kind="manual", interrupt=True)


def apply_action(action, params, runner, pack=None):
    """执行控制动作，返回 {"action","degraded","live"}（失败抛 ControlError）。"""
    action = str(action or "").strip()
    params = _as_dict(params)
    if not action:
        raise ControlError("action is required")

    # status 不要求会议在进行中，只回报实时状态
    if action == "status":
        return {
            "action": "status",
            "degraded": False,
            "live": live_state(runner, pack),
        }

    assert_pack_scope(runner, pack)
    brain = _require_live_brain(runner)
    degraded = False
    message = None

    if action == "advance":
        advance = getattr(brain, "advance", None)
        if not callable(advance):
            raise ControlError("unsupported: host brain has no advance()")
        advance(reason="manual")

    elif action == "back":
        jump_to = getattr(brain, "jump_to", None)
        if not callable(jump_to):
            raise ControlError(
                "unsupported: host brain has no jump_to(); cannot go back"
            )
        current = _int_or_none(getattr(brain, "current", None))
        if current is None:
            raise ControlError("host brain current is unavailable")
        target = current - 1
        if target < 0:
            raise ControlError("already at the first agenda item")
        jump_to(target, speak=True)

    elif action == "jump":
        jump_to = getattr(brain, "jump_to", None)
        if not callable(jump_to):
            raise ControlError("unsupported: host brain has no jump_to()")
        if params.get("index") is None:
            raise ControlError("index is required")
        target = _parse_index(params.get("index"), "index")
        if target < 0:
            raise ControlError("index out of range")
        agenda = getattr(brain, "agenda", None)
        if isinstance(agenda, list) and target >= len(agenda):
            raise ControlError("index out of range")
        jump_to(target, speak=True)

    elif action == "skip":
        skip = getattr(brain, "skip_current", None)
        if not callable(skip):
            raise ControlError("unsupported: host brain has no skip_current()")
        skip()

    elif action == "mute":
        mute = getattr(brain, "mute", None)
        if callable(mute):
            mute()
        else:
            _, message = _mute_fallback(brain)
            degraded = True

    elif action == "unmute":
        unmute = getattr(brain, "unmute", None)
        if not callable(unmute):
            raise ControlError("unsupported: host brain has no unmute()")
        unmute()

    elif action == "standby":
        set_standby = getattr(brain, "set_standby", None)
        if not callable(set_standby):
            raise ControlError("unsupported: host brain has no set_standby()")
        set_standby(True)

    elif action == "resume_standby":
        set_standby = getattr(brain, "set_standby", None)
        if not callable(set_standby):
            raise ControlError("unsupported: host brain has no set_standby()")
        set_standby(False)

    elif action == "time_check":
        time_check = getattr(brain, "time_check", None)
        if not callable(time_check):
            raise ControlError("unsupported: host brain has no time_check()")
        time_check()

    elif action == "speak_script":
        text = _resolve_script_text(params, pack)
        _call_speak(brain, text)

    elif action == "apply_pack":
        if not isinstance(pack, dict):
            raise ControlError("pack is required for apply_pack")
        skipped = []
        set_event = getattr(brain, "set_event", None)
        if callable(set_event):
            set_event(pack)
        else:
            # 核心没有 set_event：跳过并把事件包上下文留给 update_agenda
            skipped.append("brain.set_event")
        update_agenda = getattr(brain, "update_agenda", None)
        if callable(update_agenda):
            update_agenda(pack.get("agenda") or [])
        else:
            skipped.append("brain.update_agenda")
        if skipped:
            degraded = True
            message = "apply_pack 已执行，跳过：%s（核心未提供对应方法）" % "、".join(skipped)

    elif action == "close":
        close_meeting = getattr(brain, "close_meeting", None)
        if not callable(close_meeting):
            raise ControlError("unsupported: host brain has no close_meeting()")
        close_meeting(wait=False)

    else:
        raise ControlError(f"unknown action: {action}")

    result = {
        "action": action,
        "degraded": degraded,
        "live": live_state(runner, pack),
    }
    if message:
        result["message"] = message
    return result


async def _check_one(session, name, url):
    started = time.monotonic()
    detail = ""
    ok = False
    try:
        kwargs = {"ssl": False} if url.lower().startswith("https://") else {}
        async with session.get(url, **kwargs) as response:
            body = await response.text()
            ok = 200 <= response.status < 300
            detail = f"HTTP {response.status}"
            if not ok:
                detail += (": " + body[:120].replace("\n", " "))
    except Exception as exc:
        detail = f"{type(exc).__name__}: {str(exc)[:160]}"
    ms = int(round((time.monotonic() - started) * 1000))
    return {"name": name, "ok": ok, "ms": ms, "detail": detail}


async def health():
    """检查 8010/18830/8002/18800/18010 五个依赖；异常只记 false，不抛出。"""
    targets = []
    for name, env_name, default in HEALTH_TARGETS:
        url = os.getenv(env_name)
        if not url:
            for alias in HEALTH_ENV_ALIASES.get(name, ()):
                url = os.getenv(alias)
                if url:
                    break
        targets.append((name, url or default))
    timeout = aiohttp.ClientTimeout(total=HEALTH_TIMEOUT_SECONDS)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            checks = await asyncio.gather(
                *[_check_one(session, name, url) for name, url in targets]
            )
    except Exception as exc:
        # 例如 ClientSession 创建失败；按全部失败上报，绝不 500
        logger.warning("[EVENT] health session failed: %s", exc)
        checks = [
            {
                "name": name,
                "ok": False,
                "ms": 0,
                "detail": f"{type(exc).__name__}: {str(exc)[:160]}",
            }
            for name, _ in targets
        ]
    return {"ok": all(check["ok"] for check in checks), "checks": list(checks)}
