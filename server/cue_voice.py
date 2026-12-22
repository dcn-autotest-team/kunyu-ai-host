"""Per-cue host voice and visual theme.

The programme voice remains the default for every cue. A cue may name an
explicit ``voice`` (already validated by the plan schema) or be recognised as
an award cue by its title; award cues use the uploaded male voice when the TTS
catalogue authorises it. Validity/consent stays with the existing catalogue
checks in ``server.rundown_start.voice_source`` — this module only decides
which voice a cue should use and which visual theme that voice implies.
"""
from __future__ import annotations

import os
import re
from typing import Any, Iterable

from tts.voice_guard import clean_voice

AWARD_KEYWORD = "颁奖"
DEFAULT_MALE_VOICE = "zh_xt_m_yunyang"
VOICE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,63}")
_MALE_MARKER = re.compile(r"(^|[_.-])(m\d+|male|man|yunyang)([_.-]|$)")


class CueVoiceError(RuntimeError):
    """An explicit cue voice was refused by the catalogue/authorization check."""

    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = str(reason or "voice_unverified")


def award_voice() -> str:
    value = str(os.getenv("KUNYU_AWARD_VOICE") or "").strip()
    return value if VOICE_RE.fullmatch(value or "") else DEFAULT_MALE_VOICE


def clean_cue_voice(value: Any) -> str:
    """Return a safe host voice name, or '' when the value is unusable."""
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if not VOICE_RE.fullmatch(raw):
        return ""
    return clean_voice(raw)


def cue_explicit_voice(cue: Any) -> str:
    """Explicit cue override. Empty means none; malformed values are refused."""
    if not isinstance(cue, dict) or "voice" not in cue:
        return ""
    raw = cue.get("voice")
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str) or raw != raw.strip():
        raise CueVoiceError("voice_unverified")
    voice = clean_cue_voice(raw)
    if not voice:
        raise CueVoiceError("voice_unverified")
    return voice


def cue_is_award(cue: Any) -> bool:
    return isinstance(cue, dict) and AWARD_KEYWORD in str(cue.get("title") or "")


def catalogue_names(catalogue: Any) -> set[str]:
    """All provider-advertised names (presets + uploaded voices)."""
    if not isinstance(catalogue, dict):
        return set()
    names = {n.strip() for n in (catalogue.get("voices") or [])
             if isinstance(n, str) and n.strip()}
    for item in (catalogue.get("uploaded_voices") or []):
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
            names.add(item["name"].strip())
    return names


def voice_theme(voice: Any) -> str:
    name = str(voice or "").strip()
    if name and name.casefold() == award_voice().casefold():
        return "male"
    if _MALE_MARKER.search(name.casefold()):
        return "male"
    return "female"


def resolve_cue_voice(cue: Any, base_voice: Any, *, available: Iterable[str] | None = None,
                      check=None) -> str:
    """Choose the voice for one cue.

    ``check(voice)`` validates an explicit or automatically selected voice with
    the existing catalogue/consent rules and raises :class:`CueVoiceError` when
    refused. Explicit overrides fail loudly; the automatic award fallback uses
    the programme voice when the male voice is absent or unauthorised.
    """
    base = str(base_voice or "").strip()
    explicit = cue_explicit_voice(cue)
    if explicit:
        if not VOICE_RE.fullmatch(explicit):
            raise CueVoiceError("voice_unverified")
        if check is not None:
            check(explicit)
        return explicit
    if cue_is_award(cue):
        male = award_voice()
        names = None if available is None else set(available)
        if (names is None or male in names) and VOICE_RE.fullmatch(male):
            allowed = True
            if check is not None:
                try:
                    check(male)
                except CueVoiceError:
                    allowed = False
            if allowed:
                return male
    return base
