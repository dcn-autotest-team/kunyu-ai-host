"""Batched structured extraction with a fake-LLM-friendly interface.

`llm` may be:
  - a callable: llm(messages, max_tokens=..., timeout=...) -> JSON string
  - an object with .chat.completions.create(...)
  - None: use LLM_BASE/LLM_MODEL from the environment
Set llm_enabled=False (HOST_MINUTES_LLM=0) for deterministic local extraction.
"""
import json
import os
import re
import time

from utils.logger import logger
from utils.llm_compat import thinking_off_extra_body

from host.minutes import prompts, schema

LLM_BASE = os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:3425/v1")
LLM_MODEL = os.getenv("HOST_LLM_MODEL", "npu/deepseek-v41-flash-1214-w4a8")


def _default_llm(messages, max_tokens, timeout):
    from openai import OpenAI
    client = OpenAI(api_key="not-needed", base_url=LLM_BASE, timeout=timeout, max_retries=0)
    kwargs = {}
    extra = thinking_off_extra_body()
    if extra:
        kwargs["extra_body"] = extra
    resp = client.chat.completions.create(
        model=LLM_MODEL,
        messages=messages,
        max_tokens=max_tokens,
        timeout=timeout,
        temperature=0,
        **kwargs,
    )
    return (resp.choices[0].message.content or "").strip()


def parse_json_object(raw):
    """Extract the first JSON object from fenced/verbose model output."""
    text = str(raw or "").strip()
    if not text:
        return None
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except ValueError:
            return None
    return None


class ExtractionResult:
    def __init__(self, items=None, mode="llm", error="", latency=0.0, summary=""):
        self.items = list(items or [])
        self.mode = mode
        self.error = error
        self.latency = latency
        self.summary = summary


_LOCAL_RULES = (
    ("open_question", re.compile(r"待确认|不确定|不清楚|还没定|谁负责|怎么办|是否|要不要"),
     re.compile(r"？|\?|吗|呢")),
    ("risk", re.compile(r"风险|担心|隐患|来不及|阻塞|卡住|延期|缺人|资源不足|可能不行")),
    ("issue", re.compile(r"问题|故障|异常|报错|挂了|失败|不一致|对不上")),
    ("decision", re.compile(r"决定|定了|确定|确认|结论|拍板|就这么")),
    ("action", re.compile(r"负责|跟进|推进|安排|落实|完成|提交|输出|对接|联系|处理|修复|上线|排期")),
)


def _sentences(text):
    return [s.strip() for s in re.split(r"[。！？!?；;\n]+", str(text or "")) if s.strip()]


class Extractor:
    def __init__(self, llm=None, enabled=True, timeout=10.0, max_tokens=600,
                 max_failures=2, max_items=None):
        self.llm = llm
        self.enabled = bool(enabled)
        self.timeout = max(8.0, min(45.0, float(timeout)))
        self.max_tokens = max(400, min(3000, int(max_tokens)))
        self.max_failures = max(1, min(10, int(max_failures)))
        try:
            self.max_items = int(max_items if max_items is not None
                                 else os.getenv("HOST_MINUTES_MAX_ITEMS", "8"))
        except (TypeError, ValueError):
            self.max_items = 8
        self.max_items = max(6, min(40, self.max_items))
        self.failures = 0
        self.calls = 0
        self.last_error = ""

    def _call(self, messages):
        llm = self.llm
        if llm is None:
            return _default_llm(messages, self.max_tokens, self.timeout)
        if callable(llm):
            return llm(messages, max_tokens=self.max_tokens, timeout=self.timeout)
        if hasattr(llm, "chat") and hasattr(llm.chat, "completions"):
            resp = llm.chat.completions.create(
                model=getattr(llm, "minutes_model", LLM_MODEL),
                messages=messages,
                max_tokens=self.max_tokens,
                timeout=self.timeout,
            )
            return (resp.choices[0].message.content or "").strip()
        raise TypeError("llm must be callable, openai-like, or None")

    def available(self):
        return self.enabled and self.failures < self.max_failures

    def extract(self, turns, agenda_item=None, llm_allowed=True, now=None,
                known_items=None):
        started = time.perf_counter()
        if not turns:
            return ExtractionResult(items=[], mode="empty", latency=0.0)
        use_llm = bool(self.enabled and llm_allowed and self.available())
        if not use_llm:
            return ExtractionResult(
                items=self.local_items(turns, agenda_item or {}),
                mode="local",
                latency=time.perf_counter() - started,
            )
        messages = prompts.build_messages(
            agenda_item or {}, turns, known_items=known_items,
            max_items=self.max_items,
        )
        try:
            self.calls += 1
            raw = self._call(messages)
        except Exception as exc:
            self.failures += 1
            self.last_error = str(exc)[:200]
            logger.warning("[MINUTES] LLM extract failed (%d): %s", self.failures, exc)
            return ExtractionResult(
                items=self.local_items(turns, agenda_item or {}),
                mode="local",
                error=self.last_error,
                latency=time.perf_counter() - started,
            )
        parsed = parse_json_object(raw)
        if not isinstance(parsed, dict):
            self.failures += 1
            self.last_error = "bad_json"
            logger.warning("[MINUTES] bad LLM JSON: %s", str(raw)[:200])
            return ExtractionResult(
                items=self.local_items(turns, agenda_item or {}),
                mode="local",
                error=self.last_error,
                latency=time.perf_counter() - started,
            )
        self.failures = 0
        items = parsed.get("items")
        if not isinstance(items, list):
            items = []
        return ExtractionResult(
            items=items,
            mode="llm",
            summary=str(parsed.get("summary") or ""),
            latency=time.perf_counter() - started,
        )

    def local_items(self, turns, agenda_item):
        """Deterministic keyword fallback: no LLM, every item cites its turn."""
        out = []
        seen = set()
        for turn in turns:
            turn_id = turn.get("turn_id")
            for sentence in _sentences(turn.get("text")):
                kind = None
                for candidate, first, *rest in _LOCAL_RULES:
                    if first.search(sentence) or any(p.search(sentence) for p in rest):
                        kind = candidate
                        break
                if not kind:
                    continue
                owner = schema.find_owner_text(sentence)
                due = schema.find_due_text(sentence)
                text = sentence[:120]
                key = schema.make_dedup_key(kind, owner or schema.PENDING_OWNER, text)
                if key in seen:
                    continue
                seen.add(key)
                out.append({
                    "type": kind,
                    "text": text,
                    "owner": owner or None,
                    "due": due or None,
                    "evidence": [{"turn_id": turn_id, "quote": turn.get("text")}],
                    "_agenda": agenda_item,
                })
        return out[:self.max_items]
