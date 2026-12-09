"""Private, read-only material lookup for the director; never invokes a show effect."""
import asyncio
import os
import re
from concurrent.futures import ThreadPoolExecutor

from utils.logger import logger


class MaterialReader:
    """One optional job, no queue and no use of the host's executor."""
    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="desk-material")
        self._work = None

    async def read(self, question, pack_id, expected_scope):
        if self._work is not None and not self._work.done():
            return {"status": "busy"}
        self._work = asyncio.get_running_loop().run_in_executor(
            self._pool, self._lookup, question, pack_id, expected_scope)
        try:
            # A timed-out or abandoned request still occupies the slot until
            # the underlying provider actually returns. Never accumulate jobs.
            return await asyncio.wait_for(asyncio.shield(self._work), timeout=3)
        except asyncio.TimeoutError:
            return {"status": "timeout"}

    @staticmethod
    def _lookup(*args):
        try:
            return lookup(*args)
        except Exception:
            logger.exception("[SHOW] material lookup failed")
            return {"status": "unavailable"}

    async def close(self, app):
        self._pool.shutdown(wait=False, cancel_futures=True)


def _active_host():
    from host.runner import LIVE_STATES, runner

    host = runner.brain
    return host if host and host.state in LIVE_STATES else None


def _context(pack_id):
    from event_host import store as events
    from host.kb import require_meeting_id

    host = _active_host()
    if host:
        if pack_id:
            return {"status": "changed"}, None
        if host.kb is None:
            return {"status": "unavailable"}, None
        meeting_id, provider = host.meeting_id, host.kb.name
        title = (host.event or {}).get("title") or "当前会议"
        source = f"live:{host.started_at}"
    elif pack_id:
        try:
            pack = events.load_pack(pack_id)
        except ValueError:
            return {"status": "changed"}, None
        if os.getenv("KB_ENABLED", "1").lower() in ("0", "false", "off"):
            return {"status": "unavailable"}, None
        meeting_id, provider = pack.get("meeting_id"), os.getenv("KB_PROVIDER", "local")
        title, source = pack["title"], "pack:" + pack_id
    else:
        packs = [{"id": item["id"], "title": item["title"], "date": item["date"]}
                 for item in events.list_packs(seed=False)]
        return {"status": "choose_pack" if packs else "no_meeting", "packs": packs}, None
    try:
        meeting_id = require_meeting_id(meeting_id)
    except ValueError:
        return {"status": "unbound"}, None
    if meeting_id == "default":  # never present the shared fallback as this meeting
        return {"status": "unbound"}, None
    return {"status": "active", "scope": f"{source}:{meeting_id}", "title": title}, (provider, meeting_id)


def _spoken_excerpt(question, text):
    """Pick a short, verbatim line, not a generated or truncated factual claim."""
    from host.kb.local_pack import content_query, tokens

    terms = set(tokens(content_query(question)))
    choices = []
    fence = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("```", "~~~")):
            fence = "" if line.startswith(fence) and fence else line[:3]
            continue
        if fence or line.startswith(("#", ">", "!", "`", "<")) or "|" in line:
            continue
        for sentence in re.split(r"(?<=[。！？!?])", line):
            sentence = sentence.strip()
            if not (2 <= len(sentence) <= 120) or sentence.endswith(("…", "：", ":", "？", "?")):
                continue
            overlap = len(terms.intersection(tokens(sentence)))
            if overlap:
                choices.append((overlap, sentence))
    return max(choices, key=lambda item: item[0])[1] if choices else ""


def lookup(question=None, pack_id="", expected_scope=""):
    context, target = _context(pack_id)
    if not target or question is None:
        return context
    if expected_scope and expected_scope != context["scope"]:
        return {"status": "changed"}
    # Separate instance: don't overwrite the host's per-query diagnostics.
    from host.kb import get_provider
    provider_name, meeting_id = target
    provider = get_provider(provider_name)
    status = provider.status(meeting_id)
    if status.get("building"):
        return {"status": "building"}
    if not status.get("ready"):
        unavailable = bool(status.get("error")) or provider.name != "local"
        return {"status": "unavailable" if unavailable else "empty"}
    hits = provider.retrieve(meeting_id, question, top_k=1, max_chars=1200)
    current, _ = _context(pack_id)
    if current.get("scope") != context["scope"]:
        return {"status": "changed"}
    if not hits or not hits[0].text.strip():
        return {"status": "unavailable" if getattr(provider, "last_error", "") else "no_match"}
    hit = hits[0]
    return {"status": "found", "scope": context["scope"], "text": hit.text,
            "excerpt": _spoken_excerpt(question, hit.text),
            "citation": {"n": 1, "title": hit.title or "本场资料",
                         "section": hit.section or "", "page": hit.page or None}}
