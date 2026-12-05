"""Speech-first answer shaping.

The LLM answer is a *display* document until proven otherwise.  If it contains
structure that cannot be spoken (tables, diagrams, code, Mermaid, HTML...),
ask the model for a spoken rendering instead of trying to repair the visual
document with regex alone.  The original display text is preserved for
host_log/minutes; only the TTS line uses the spoken rendering.

Normal prose is returned unchanged and never triggers an extra LLM call.
"""
from __future__ import annotations

from typing import Callable, Optional, Tuple

from tts.speech_text import needs_normalization, normalize_speech
from utils.logger import logger


def _has_words(text: str) -> bool:
    return any(ch.isalnum() for ch in (text or ""))


def speech_first_text(
    display: str,
    rewrite_fn: Optional[Callable[[str], str]] = None,
) -> Tuple[str, str]:
    """Return ``(speech, display)`` for a host answer.

    ``rewrite_fn`` is called only for structured display text.  A rewrite that
    still contains markup, is empty, or raises falls back to the deterministic
    renderer, so the TTS never receives the raw visual document.
    """
    display = str(display or "")
    if not needs_normalization(display):
        return display, display

    if rewrite_fn is not None:
        try:
            rewritten = str(rewrite_fn(display) or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[HOST] speech rewrite failed: %s", exc)
            rewritten = ""
        if rewritten and _has_words(rewritten) and not needs_normalization(rewritten):
            return rewritten, display

    return normalize_speech(display, "speech"), display
