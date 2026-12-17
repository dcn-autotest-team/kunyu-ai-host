"""Home page voice chat entry gate. Standard library only: runs in the static gate.

Old browsers and in-app WebViews that predate Fetch Metadata (iOS Safari < 16.4,
Chromium WebView < 76) send no ``Sec-Fetch-Site``. The public ``/kunyu`` path
relay rewrites ``Host`` to the loopback upstream, so the former fallback
``Origin == request.scheme://request.host`` can never match a public page: treat
a missing ``Sec-Fetch-Site`` as entrance only when the ``Referer`` origin exactly
matches an origin configured from the public entry, or when the document
response already planted the ``kunyu_entry=1`` proof cookie. That cookie is
HttpOnly + SameSite=Lax and is set only on our own HTML documents, so cross-site
subrequests and third-party pages cannot obtain it.

The allowlist comes from configuration only. Never derive it from
``request.host``/``Host``: that is exactly what the relay rewrites. No
configuration means no fallback (403), so a deployment must opt in.
"""
import os
from urllib.parse import urlsplit

ENTRY_ORIGINS_ENV = "KUNYU_HOME_CHAT_ENTRY_ORIGINS"
PUBLIC_BASE_ENV = "KUNYU_PUBLIC_BASE_URL"
# Proof planted on HTML documents by server.routes security_headers_middleware.
ENTRY_COOKIE = "kunyu_entry"
ENTRY_COOKIE_PROOF = "1"


def http_origin(value):
    """Return the normalized ``scheme://host[:port]`` of an http(s) URL, else None."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.netloc:
        return None
    if parts.username is not None or parts.password is not None:
        return None  # an origin never carries userinfo; do not parse tricks
    host = (parts.hostname or "").lower()
    if not host:
        return None
    if ":" in host:  # IPv6 literal: keep the brackets browsers serialize
        host = f"[{host}]"
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{host}" if port in (None, default) else f"{scheme}://{host}:{port}"


def entry_origins(env=None):
    """Configured public entry origins for the no-Fetch-Metadata fallback.

    ``KUNYU_HOME_CHAT_ENTRY_ORIGINS`` (comma separated) wins; otherwise the
    origin of ``KUNYU_PUBLIC_BASE_URL`` is used. Neither -> empty tuple, so a
    missing ``Sec-Fetch-Site`` stays 403 (fail closed).
    """
    environ = os.environ if env is None else env
    origins = []
    for item in (environ.get(ENTRY_ORIGINS_ENV) or "").split(","):
        origin = http_origin(item)
        if origin and origin not in origins:
            origins.append(origin)
    if origins:
        return tuple(origins)
    base = http_origin(environ.get(PUBLIC_BASE_ENV) or "")
    return (base,) if base else ()


def entry_allowed(*, voice_chat, site, origin, referer, cookie, allowed_origins):
    """Whether browser metadata proves the request started on our own page.

    ``site`` is ``Sec-Fetch-Site``. When present it is authoritative: only
    ``same-origin`` passes and nothing falls back to ``Referer`` or the cookie.
    When absent (old browser/WebView), a supplied ``Origin`` must match one
    configured origin; then either the document proof cookie
    (``kunyu_entry=1``, planted only on our HTML documents) or a parseable
    http(s) ``Referer`` origin that exactly matches one configured origin
    passes. ``Origin: null`` and a missing ``X-Kunyu-Voice-Chat`` are always
    rejected; without configured origins the fallback stays closed.
    """
    if voice_chat != "1":
        return False
    if origin is not None and origin.strip().lower() == "null":
        return False
    if site is not None:
        return site.strip() == "same-origin"
    if not allowed_origins:
        return False
    if origin is not None and http_origin(origin) not in allowed_origins:
        return False
    if cookie == ENTRY_COOKIE_PROOF:
        return True
    referer_origin = http_origin(referer)
    return referer_origin is not None and referer_origin in allowed_origins
