"""Meeting knowledge base providers.

The meeting host only talks to this package:
  from host.kb import get_provider
  provider = get_provider()          # KB_PROVIDER=local (default) / openviking
  provider.retrieve(meeting_id, question) -> [Evidence]

`local` is the default lightweight backend: documents are parsed into a
meeting-scoped pack (meetings.db: kb_chunks + kb_packs, with a brief.md export)
and searched with a pure-Python character-bigram BM25. It needs no service,
no vector store and no network at meeting time.

`memory` (#332) is the second partition of the same index: after a meeting
closes, confirmed decisions/actions/risks/open questions and verified Q&A are
written to meetings.db:kb_memories (soft-deletable) and indexed as
kb_chunks.source='memory'. Retrieval scans both partitions; the client
meeting_id is the recall scope. `KB_MEMORY_INGEST=0` stops writes and recall.

`openviking` is an optional adapter for the existing OpenViking service. It
only implements read-side retrieval; it does not implement meeting memory.
"""
from host.kb.base import (  # noqa: F401
    Evidence,
    KBProvider,
    get_provider,
    is_known_provider,
    list_providers,
    meeting_id_scope,
    provider_names,
    register_provider,
    require_meeting_id,
    validate_meeting_id,
)
