"""Provider contract for meeting knowledge bases.

A provider owns one meeting scope. It must never accept an arbitrary path or
scope from the HTTP layer: callers pass a validated meeting_id, the provider
maps it to its own storage/scope.

Provider methods are synchronous; HTTP routes run them in worker threads.
"""
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Protocol

MEETING_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def env_int(name: str, default: int, legacy: str = "") -> int:
    """Read an int env var, falling back to a legacy name and then default."""
    raw = os.getenv(name) or (os.getenv(legacy) if legacy else "") or ""
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


# Prompt budgets shared by the answer path and the prefetch path, so a
# prefetched query lands in the same cache slot that answer_with_kb reads.
def default_top_k() -> int:
    return env_int("KB_TOP_K", 4)


def default_evidence_chars() -> int:
    return env_int("KB_EVIDENCE_CHARS", 1500, legacy="KB_MAX_TOKENS")


def default_brief_chars() -> int:
    return env_int("KB_BRIEF_CHARS", 1200)


def default_transcript_chars() -> int:
    return env_int("KB_TRANSCRIPT_CHARS", 800)


def validate_meeting_id(value) -> str:
    """Return a safe meeting id or raise ValueError.

    Internal helper: an empty value resolves to "default" for callers that
    genuinely operate before a meeting exists. HTTP entry points must use
    ``require_meeting_id`` instead so an empty/absent id is rejected rather
    than silently falling back to the shared default scope.
    """
    meeting_id = str(value or "").strip()
    if not meeting_id:
        return "default"
    if not MEETING_ID_RE.fullmatch(meeting_id):
        raise ValueError("meeting_id must be 1-64 chars of letters, digits, _ or -")
    return meeting_id


def require_meeting_id(value) -> str:
    """Return a validated meeting id, raising ValueError if missing/empty.

    Strict entry-point validation for HTTP write routes (upload/manual/rebuild):
    a missing or empty id must never be coerced into the shared "default"
    scope, which would pollute meeting-scoped storage.
    """
    meeting_id = str(value or "").strip()
    if not meeting_id:
        raise ValueError("meeting_id is required")
    if not MEETING_ID_RE.fullmatch(meeting_id):
        raise ValueError("meeting_id must be 1-64 chars of letters, digits, _ or -")
    return meeting_id


def meeting_id_scope(value) -> str:
    """Resolve a read-side meeting id, tagging implicit default scope.

    Returns one of:
      - the validated meeting id (as-is when provided),
      - "default" when the id is absent/empty (legacy shared scope),
    Callers SHOULD surface whether the scope was implicit so responses are
    never silently shared. Raises ValueError if a non-empty id is malformed.
    """
    raw = str(value or "").strip()
    if not raw:
        return "default"
    if not MEETING_ID_RE.fullmatch(raw):
        raise ValueError("meeting_id must be 1-64 chars of letters, digits, _ or -")
    return raw


@dataclass
class Evidence:
    """One retrieved passage. `citation_no` is assigned at prompt assembly."""

    chunk_id: str
    title: str
    text: str
    section: str = ""
    page: int = 0
    score: float = 0.0
    doc_id: str = ""
    uri: str = ""
    citation_no: int = 0
    # Meeting-memory hits (#332): source="memory" and the provenance of the
    # past meeting. Pack hits leave these empty, so their citation shape is
    # unchanged.
    source: str = ""
    memory_id: str = ""
    meeting_key: str = ""
    meeting_title: str = ""
    created_at: str = ""
    source_quote: str = ""

    def as_citation(self) -> Dict:
        data = {
            "n": self.citation_no,
            "chunk_id": self.chunk_id,
            "title": self.title,
            "section": self.section,
            "page": self.page,
            "score": round(float(self.score), 3),
        }
        if self.source == "memory":
            data.update({
                "source": "memory",
                "memory_id": self.memory_id,
                "meeting_key": self.meeting_key,
                "meeting_title": self.meeting_title,
                "created_at": self.created_at,
                "text": self.text,
            })
        return data


class KBProvider(Protocol):
    name: str

    def status(self, meeting_id: str) -> Dict: ...
    def build(self, meeting_id: str, files: List[str], manual: str = "") -> Dict: ...
    def retrieve(self, meeting_id: str, query: str, top_k: int = 4,
                 max_chars: int = 1500, deadline_ms: int = 800,
                 filters: Optional[Dict] = None) -> List[Evidence]: ...
    def read(self, meeting_id: str, chunk_id: str) -> Optional[Dict]: ...
    def brief(self, meeting_id: str) -> str: ...
    def delete(self, meeting_id: str) -> None: ...
    # Optional warm-up hooks. Providers that cannot prefetch may omit them;
    # HTTP routes call them through getattr() and degrade gracefully.
    def warm(self, meeting_id: str) -> Dict: ...
    def prefetch(self, meeting_id: str, queries: List[str], ttl_s: int = 300) -> Dict: ...


_PROVIDERS: Dict[str, callable] = {}


def register_provider(name: str, factory: callable) -> None:
    _PROVIDERS[name.strip().lower()] = factory


def get_provider(name: Optional[str] = None) -> KBProvider:
    """Build the configured provider. Never caches: providers are cheap."""
    selected = (name or os.getenv("KB_PROVIDER", "local") or "local").strip().lower()
    if selected in _PROVIDERS:
        return _PROVIDERS[selected]()
    if selected == "local":
        from host.kb.local_pack import LocalPackProvider
        return LocalPackProvider()
    if selected == "openviking":
        from host.kb.openviking import OpenVikingProvider
        return OpenVikingProvider()
    raise ValueError(f"unknown KB_PROVIDER: {selected}")


BUILTIN_PROVIDERS = ("local", "openviking")


def provider_names() -> List[str]:
    """Every name get_provider accepts: built-ins plus registered plugins."""
    return sorted(set(BUILTIN_PROVIDERS) | set(_PROVIDERS))


def is_known_provider(name) -> bool:
    """True when a caller-supplied provider name resolves (normalized)."""
    return str(name or "").strip().lower() in provider_names()


def list_providers() -> List[Dict]:
    """Describe available backends for the UI; does not probe the network."""
    items = [
        {
            "name": "local",
            "label": "本地资料包",
            "available": True,
            "capabilities": ["build", "retrieve", "read", "brief", "manual",
                             "warm", "prefetch"],
        },
        {
            "name": "openviking",
            "label": "OpenViking",
            "available": bool(os.getenv("OPENVIKING_URL") or _has_ov_conf()),
            "capabilities": ["retrieve", "read"],
        },
    ]
    return items


def _has_ov_conf() -> bool:
    path = os.getenv("OPENVIKING_CONF")
    if not path:
        path = os.path.join(os.path.expanduser("~"), ".openviking", "ovcli.conf")
    return os.path.isfile(path)
