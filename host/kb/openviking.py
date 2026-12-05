"""OpenViking read-side adapter.

This is the reserved slot for "other knowledge bases". It implements the same
provider contract as the local pack, so switching `KB_PROVIDER=openviking`
changes where evidence comes from without touching the brain or UI.

Ingestion is intentionally not duplicated here: documents already live in
OpenViking through its own `/api/v1/resources` path. The meeting scope is
configured with OPENVIKING_SCOPE_TEMPLATE.
"""
import json
import os
import time
from pathlib import Path
from typing import Dict, List, Optional

from utils.logger import logger

from host.kb.base import Evidence, validate_meeting_id

OV_URL = os.getenv("OPENVIKING_URL", "").rstrip("/")
OV_KEY = os.getenv("OPENVIKING_API_KEY", "")
OV_SCOPE = os.getenv("OPENVIKING_SCOPE_TEMPLATE",
                     "viking://user/default/resources/meetings/{meeting_id}")
OV_TIMEOUT = float(os.getenv("OPENVIKING_TIMEOUT", "1.8"))
OV_MIN_SCORE = float(os.getenv("OPENVIKING_MIN_SCORE", "0.35"))
OV_VERIFY = os.getenv("OPENVIKING_VERIFY", "1") not in ("0", "false", "off")


def _load_conf() -> Dict:
    url, key = OV_URL, OV_KEY
    if not url or not key:
        path = os.getenv("OPENVIKING_CONF")
        if not path:
            path = os.path.join(os.path.expanduser("~"), ".openviking", "ovcli.conf")
        try:
            conf = json.loads(Path(path).read_text(encoding="utf-8"))
            url = url or str(conf.get("url") or "").rstrip("/")
            key = key or str(conf.get("api_key") or "")
        except Exception:
            pass
    return {"url": url, "key": key}


class OpenVikingProvider:
    name = "openviking"

    def __init__(self):
        self._health_at = 0.0
        self._healthy = False
        self.last_error = ""
        self.conf = _load_conf()

    @property
    def available(self) -> bool:
        return bool(self.conf.get("url") and self.conf.get("key"))

    def _headers(self) -> Dict:
        return {"X-API-Key": self.conf["key"], "Content-Type": "application/json"}

    def _request(self, method: str, path: str, **kwargs):
        import requests
        kwargs.setdefault("timeout", OV_TIMEOUT)
        kwargs.setdefault("headers", self._headers())
        kwargs.setdefault("proxies", {"http": None, "https": None})
        return requests.request(method, self.conf["url"] + path, verify=OV_VERIFY, **kwargs)

    def _scope(self, meeting_id: str) -> str:
        return OV_SCOPE.format(meeting_id=validate_meeting_id(meeting_id))

    # ── contract ──────────────────────────────────────────────
    def status(self, meeting_id: str) -> Dict:
        now = time.time()
        if now - self._health_at > 10:
            self._health_at = now
            try:
                resp = self._request("GET", "/health", timeout=0.8)
                self._healthy = resp.status_code == 200
                if not self._healthy:
                    self.last_error = f"health HTTP {resp.status_code}"
            except Exception as exc:
                self._healthy = False
                self.last_error = str(exc)[:200]
        return {
            "provider": self.name,
            "meeting_id": validate_meeting_id(meeting_id),
            "ready": self.available and self._healthy,
            "building": False,
            "docs": [],
            "chunk_count": 0,
            "brief_ready": bool(self.brief(meeting_id)),
            "error": "" if self._healthy else self.last_error,
            "mode": "remote",
            "scope": self._scope(meeting_id),
        }

    def build(self, meeting_id: str, files: List[str], manual: str = "") -> Dict:
        raise NotImplementedError(
            "OpenViking provider 只做读取；资料入库用 local provider，"
            "或通过 OpenViking /api/v1/resources 预先建立会议 scope"
        )

    def retrieve(self, meeting_id: str, query: str, top_k: int = 4,
                 max_chars: int = 1200) -> List[Evidence]:
        if not self.available:
            self.last_error = "OpenViking 未配置 OPENVIKING_URL/API_KEY"
            return []
        payload = {
            "query": query,
            "target_uri": self._scope(meeting_id),
            "limit": max(top_k * 2, 8),
            "read_content": True,
            "level": [2],
            "score_threshold": OV_MIN_SCORE,
        }
        try:
            resp = self._request("POST", "/api/v1/search/find", json=payload)
            if resp.status_code != 200:
                self.last_error = f"find HTTP {resp.status_code}: {resp.text[:200]}"
                logger.warning("[KB] %s", self.last_error)
                return []
            data = resp.json()
        except Exception as exc:
            self.last_error = str(exc)[:200]
            logger.warning("[KB] OpenViking find failed: %s", exc)
            return []
        result = data.get("result") or {}
        items = (result.get("resources") or []) + (result.get("memories") or [])
        evidence: List[Evidence] = []
        used = 0
        for item in items:
            uri = str(item.get("uri") or "")
            if not uri or uri.endswith("/") or ".overview.md" in uri or "_index.md" in uri:
                continue
            text = item.get("content") or item.get("abstract") or ""
            if not text.strip():
                continue
            title = str(item.get("title") or Path(uri).name)
            remaining = max_chars - used
            if remaining <= 80:
                break
            if len(text) > remaining:
                text = text[:remaining].rstrip() + "…"
            used += len(text)
            evidence.append(Evidence(
                chunk_id=uri,
                doc_id=uri,
                title=title,
                section=str(item.get("section") or ""),
                page=int(item.get("page") or 0),
                text=text,
                score=float(item.get("score") or 0),
                uri=uri,
            ))
            if len(evidence) >= top_k:
                break
        return evidence

    def read(self, meeting_id: str, chunk_id: str) -> Optional[Dict]:
        if not self.available or not chunk_id:
            return None
        try:
            resp = self._request("GET", "/api/v1/content/read", params={"uri": chunk_id})
            if resp.status_code != 200:
                return None
            data = resp.json()
            content = data.get("result")
            if isinstance(content, dict):
                content = content.get("content") or content.get("text") or ""
            return {"chunk_id": chunk_id, "title": Path(chunk_id).name, "text": str(content or "")}
        except Exception as exc:
            self.last_error = str(exc)[:200]
            return None

    def brief(self, meeting_id: str) -> str:
        # A pack may have been built locally for the same meeting id; reuse it.
        try:
            path = Path(os.getenv("KB_DIR", "meeting_host/kb")) / validate_meeting_id(meeting_id) / "brief.md"
            return path.read_text(encoding="utf-8") if path.is_file() else ""
        except OSError:
            return ""

    def delete(self, meeting_id: str) -> None:
        raise NotImplementedError("OpenViking provider 不删除远端 scope")
