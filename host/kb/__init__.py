"""Meeting knowledge base providers.

The meeting host only talks to this package:
  from host.kb import get_provider
  provider = get_provider()          # KB_PROVIDER=local (default) / openviking
  provider.retrieve(meeting_id, question) -> [Evidence]

`local` is the default lightweight backend: documents are parsed into a
meeting-scoped pack (meetings.db: kb_chunks + kb_packs, with a brief.md export)
and searched with a pure-Python character-bigram BM25. It needs no service,
no vector store and no network at meeting time.

`openviking` is an optional adapter for the existing OpenViking service. It
only implements read-side retrieval for now; ingestion stays with the local
pack or OpenViking's own `/api/v1/resources` API.
"""
from host.kb.base import (  # noqa: F401
    Evidence,
    KBProvider,
    get_provider,
    list_providers,
    meeting_id_scope,
    register_provider,
    require_meeting_id,
    validate_meeting_id,
)
