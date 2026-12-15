"""Private, read-only material lookup for the director; never invokes a show effect."""
import asyncio
import os
import sys
from concurrent.futures import ThreadPoolExecutor

from utils.logger import logger


class MaterialReader:
    """One optional job, no queue and no use of the host's executor."""
    def __init__(self, operation=None):
        self._operation = operation
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="desk-material")
        self._work = None

    async def read(self, *args):
        if self._work is not None and not self._work.done():
            return {"status": "busy"}
        self._work = asyncio.get_running_loop().run_in_executor(
            self._pool, self._lookup, *args)
        try:
            # A timed-out or abandoned request still occupies the slot until
            # the underlying provider actually returns. Never accumulate jobs.
            return await asyncio.wait_for(asyncio.shield(self._work), timeout=3)
        except asyncio.TimeoutError:
            return {"status": "timeout"}

    def _lookup(self, *args):
        try:
            return (self._operation or lookup)(*args)
        except Exception:
            logger.exception("[SHOW] material lookup failed")
            return {"status": "unavailable"}

    async def close(self, app):
        self._pool.shutdown(wait=False, cancel_futures=True)


def _active_host():
    # A control-only rehearsal server has no host stack to start or import.
    module = sys.modules.get("host.runner")
    if module is None:
        return None
    host = module.runner.brain
    return host if host and host.state in module.LIVE_STATES else None


def _context(pack_id, current_meeting=None, *, list_packs=True):
    from event_host import store as events
    from host.kb import require_meeting_id

    host = _active_host()
    active = current_meeting() if current_meeting else None
    if host:
        if pack_id or (active and active.get("instance_id") != host.meeting_id):
            return {"status": "changed"}, None
        if host.kb is None:
            return {"status": "unavailable"}, None
        meeting_id, provider = host.meeting_id, host.kb.name
        title = (host.event or {}).get("title") or "当前会议"
        source = f"live:{host.started_at}"
    elif active and active.get("state") != "starting":
        # During handover never silently fall back to a previous selection.
        return {"status": "changed"}, None
    elif pack_id or (active and active.get("event_id")):
        provider = os.getenv("KB_PROVIDER", "local")
        if pack_id:
            if not events.pack_dir().is_dir():
                return {"status": "changed"}, None
            try:
                pack = events.load_pack(pack_id)
            except ValueError:
                return {"status": "changed"}, None
            meeting_id, title, source = pack.get("meeting_id"), pack["title"], "pack:" + pack_id
        if active and active.get("event_id"):
            # meeting_routes.start clones this exact source into the live instance.
            if pack_id and meeting_id != active["event_id"]:
                return {"status": "changed"}, None
            meeting_id = active["event_id"]
            source = "starting:" + active["instance_id"]
            title = active.get("title") or "待开会议"
    else:
        if not list_packs:
            return {"status": "unselected"}, None
        packs = [{"id": item["id"], "title": item["title"], "date": item["date"]}
                 for item in events.list_packs(seed=False)]
        return {"status": "choose_pack" if packs else "no_meeting", "packs": packs}, None
    if os.getenv("KB_ENABLED", "1").lower() in ("0", "false", "off"):
        return {"status": "unavailable"}, None
    try:
        meeting_id = require_meeting_id(meeting_id)
    except ValueError:
        return {"status": "unbound"}, None
    if meeting_id == "default":  # never present the shared fallback as this meeting
        return {"status": "unbound"}, None
    return {"status": "active", "scope": f"{source}:{meeting_id}", "title": title}, (provider, meeting_id)


def probe_index(pack_id="", current_meeting=None):
    """Same scope as a question, without retrieval, writes or a provider error leak."""
    from host.kb import get_provider

    if os.getenv("KB_ENABLED", "1").lower() in ("0", "false", "off"):
        return {"status": "disabled"}
    context, target = _context(pack_id, current_meeting, list_packs=False)
    if not target:
        return {"status": context["status"]}
    name, meeting_id = target
    provider = get_provider(name)
    status = getattr(provider, "probe_status", provider.status)(meeting_id)
    current, current_target = _context(pack_id, current_meeting, list_packs=False)
    if (current.get("scope") != context["scope"] or target != current_target
            or status.get("meeting_id") != meeting_id):
        return {"status": "changed"}
    if status.get("building"):
        return {"status": "building"}
    count = status.get("chunk_count")
    nonempty = type(count) is int and count > 0 and status.get("has_text", True)
    if status.get("error") or status.get("failed"):
        stale = status.get("ready") is True and nonempty
        return {"status": "stale" if stale else "failed"}
    if status.get("ready") is not True:
        return {"status": "missing"}
    if not nonempty:
        # Remote health alone does not prove a nonempty meeting-scoped index.
        return {"status": "empty" if provider.name == "local" else "unverified"}
    return {"status": "ready"}


_INDEX_MESSAGES = {
    "private": "请在已授权的编导台检查资料问答。",
    "disabled": "未启用资料问答，不影响主持。",
    "unselected": "未选资料包，不影响主持。",
    "unbound": "本场未关联独立资料，无法确认资料问答。",
    "changed": "会议或资料包已变化，请重新选择本场资料。",
    "building": "资料索引建立中，暂不能问答，请稍后复查。",
    "failed": "资料索引建立失败，资料问答不可用，请在「会议资料」中重新导入。",
    "stale": "资料更新失败，仍有旧索引，请重新核对后再问答。",
    "missing": "资料索引未建立，资料问答将不可用。请在「会议资料」中导入资料后复查。",
    "empty": "资料索引为空，资料问答将不可用。请补充资料后复查。",
    "unverified": "无法确认本场资料索引，请先试查一条问题。",
    "ready": "本场资料索引已就绪。",
}


def index_check(status):
    return {"id": "kb", "label": "资料问答", "critical": False,
            "ok": status == "ready", "state": status,
            "detail": _INDEX_MESSAGES.get(status, "暂时无法检查资料索引，请稍后重试。")}


# 「没选资料 / 关闭 KB / 未授权 / 共享默认包未绑定会议」不阻断普通会议；
# 其余非 ready 状态都意味着本场资料问答不可用，必须把整体预检压成 NO-GO（#159）。
_NON_BLOCKING_INDEX = {"unselected", "disabled", "private", "unbound"}


def index_blocks(status):
    return status != "ready" and status not in _NON_BLOCKING_INDEX


def _spoken_excerpt(question, text, aliases=None):
    """Pick a short, verbatim line, not a generated or truncated factual claim.

    ``aliases`` is the meeting glossary map (#419): the evidence gate already
    matched the canonical spelling, so this filter must judge the same query
    instead of the spoken variant the documents never contain.
    """
    from host.kb.relevance import EvidenceQuery, split_sentences

    query = EvidenceQuery(question, aliases)
    choices = []
    fence = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("```", "~~~")):
            fence = "" if line.startswith(fence) and fence else line[:3]
            continue
        if fence or line.startswith(("#", ">", "!", "`", "<")) or "|" in line:
            continue
        for sentence in split_sentences(line):
            sentence = sentence.strip()
            if not (2 <= len(sentence) <= 120) or sentence.endswith(("…", "：", ":", "？", "?")):
                continue
            overlap = query.score(sentence, allow_short=True)
            if overlap:
                choices.append((overlap, sentence))
    return max(choices, key=lambda item: item[0])[1] if choices else ""


def lookup(question=None, pack_id="", expected_scope="", current_meeting=None):
    context, target = _context(pack_id, current_meeting)
    if not target or question is None:
        return context
    if expected_scope and expected_scope != context["scope"]:
        return {"status": "changed"}
    # Separate instance: don't overwrite the host's per-query diagnostics.
    from host import vocab
    from host.kb import get_provider
    from host.kb.relevance import retrieve_evidence
    provider_name, meeting_id = target
    provider = get_provider(provider_name)
    status = provider.status(meeting_id)
    if status.get("building"):
        return {"status": "building"}
    if not status.get("ready"):
        unavailable = bool(status.get("error")) or provider.name != "local"
        return {"status": "unavailable" if unavailable else "empty"}
    aliases = vocab.aliases(meeting_id)
    hits = retrieve_evidence(provider, meeting_id, question, aliases=aliases)
    current, current_target = _context(pack_id, current_meeting)
    if current.get("scope") != context["scope"] or target != current_target:
        return {"status": "changed"}
    if not hits or not hits[0].text.strip():
        return {"status": "unavailable" if getattr(provider, "last_error", "") else "no_match"}
    hit = hits[0]
    return {"status": "found", "scope": context["scope"], "text": hit.text,
            "excerpt": _spoken_excerpt(question, hit.text, aliases),
            "citation": {"n": 1, "title": hit.title or "本场资料",
                         "section": hit.section or "", "page": hit.page or None}}
