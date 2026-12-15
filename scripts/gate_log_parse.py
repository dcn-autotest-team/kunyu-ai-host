"""Parse one kunyu app-log line into a tz-aware instant, level and message.

The host has written two layouts over time, and the gate must read both:

  legacy ``logging`` layout (``utils/logger.py`` file handler)::

      2026-12-14 17:27:01,123 - utils.logger - INFO - [HOST] runner stopped

  ISO-8601 layout emitted by the deployed logger::

      2026-12-15T07:43:32.762+08:00 WARNING utils.logger: [AUTH] token expired

Both reduce to :class:`LogLine`; ``t`` is POSIX epoch seconds, so lines from
mixed layouts sort and compare on one clock. Milliseconds are optional and the
zone may be ``Z``, ``+08:00``/``-0500``, or absent; absent zones use the host
log zone (``KUNYU_LOG_TZ``, default ``Asia/Shanghai``).

Pure standard library on purpose: static CI and the gate import this without
numpy/requests.
"""
from __future__ import annotations

import os
import re
from datetime import datetime
from typing import NamedTuple, Optional
from zoneinfo import ZoneInfo

LEVELS = "INFO|WARNING|ERROR"

# Logger name sits between the timestamp and the level. Non-greedy so a name
# containing " - " cannot swallow the level marker.
_LEGACY_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{1,6})"
    r" - .*? - (?P<level>" + LEVELS + r") - (?P<msg>.*)$")

# `2026-12-15T07:43:32[.762][Z|+08:00] LEVEL logger: msg`
_ISO_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?"
    r"(?:Z|[+-]\d{2}:?\d{2})?)"
    r" (?P<level>" + LEVELS + r") (?P<logger>[^:]+):[ \t]*(?P<msg>.*)$")

_OFFSET_NO_COLON_RE = re.compile(r"([+-]\d{2})(\d{2})$")


class LogLine(NamedTuple):
    t: float                 # POSIX epoch seconds (tz-aware instant)
    dt: datetime             # the same instant, timezone attached
    level: str               # INFO | WARNING | ERROR
    msg: str                 # message body after the level
    logger: Optional[str] = None   # logger name; None for the legacy layout


def default_log_tz():
    """Zone for naive timestamps: KUNYU_LOG_TZ, else Asia/Shanghai, else None."""
    name = (os.getenv("KUNYU_LOG_TZ", "Asia/Shanghai") or "Asia/Shanghai").strip()
    try:
        return ZoneInfo(name)
    except Exception:  # tzdata missing: fall back to the process-local zone
        return None


_UNSET = object()


def _to_aware(ts_text: str, default_tz) -> datetime:
    if "T" in ts_text:
        # fromisoformat accepts '.' and ',' fractions; normalise Z and +0800.
        text = _OFFSET_NO_COLON_RE.sub(r"\1:\2", ts_text.replace(",", "."))
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    else:
        dt = datetime.strptime(ts_text, "%Y-%m-%d %H:%M:%S,%f")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz) if default_tz is not None else dt.astimezone()
    return dt


def parse_log_line(line: str, *, default_tz=_UNSET) -> Optional[LogLine]:
    """Parse one line; None when the layout does not match (never raises).

    ``default_tz`` applies to naive timestamps. Omit it to use
    :func:`default_log_tz`; pass ``None`` to use the process-local zone.
    """
    m = _LEGACY_RE.match(line)
    logger = None
    if m is None:
        m = _ISO_RE.match(line)
        if m is None:
            return None
        logger = m.group("logger").strip()
    if default_tz is _UNSET:
        default_tz = default_log_tz()
    dt = _to_aware(m.group("ts"), default_tz)
    return LogLine(t=round(dt.timestamp(), 6), dt=dt, level=m.group("level"),
                   msg=m.group("msg"), logger=logger)
