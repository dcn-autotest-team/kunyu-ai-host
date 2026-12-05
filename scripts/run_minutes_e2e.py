"""Real-Magpie E2E for structured minutes (host/minutes).

Feeds a synthetic Chinese meeting transcript through MinutesEngine with the
real local Magpie model, then writes minutes.json / minutes.md and validates:
schema completeness, verbatim evidence quotes, owner fallback, due parsing,
and no fabricated dates / amounts / versions / numbers / names.

Only talks to MAGPIE_BASE_URL (default http://127.0.0.1:3425/v1). Meeting
content never leaves the machine. If Magpie or the model is unavailable the
script reports status="unverified" and exits non-zero instead of faking a pass.

Usage:
    python scripts/run_minutes_e2e.py
    python scripts/run_minutes_e2e.py --turns-file path/to/turns.jsonl
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from openai import OpenAI

from host.minutes import schema
from host.minutes.engine import MinutesEngine

DEFAULT_BASE_URL = os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:3425/v1")
DEFAULT_MODEL = os.getenv("HOST_LLM_MODEL", "npu/deepseek-v41-flash-1017-w4a8")
MEETING_T0 = 1796000000  # fixed synthetic wall clock base; due dates use real now

AGENDA = [
    {"index": 0, "title": "项目范围与版本目标", "minutes": 10},
    {"index": 1, "title": "交付计划与人员分工", "minutes": 12},
    {"index": 2, "title": "风险与预算", "minutes": 12},
    {"index": 3, "title": "收尾与下次安排", "minutes": 6},
]

# 36 turns. Each tuple is (turn_id, agenda_index, text).
FULL_TURNS = [
    (1, 0, "各位好，今天是 2026 年 12 月 4 日，鲲语项目 V2.3 启动会，预计 40 分钟。"),
    (2, 0, "先对齐范围：V2.3 包含实时字幕、结构化纪要和知识库问答三个模块。"),
    (3, 0, "V2.2 上季度已经验收，客户满意度 92%，这次不能低于这个水平。"),
    (4, 0, "实时字幕的端到端延迟，我建议目标定在 800 毫秒以内。"),
    (5, 0, "800 毫秒可以，超过 1 秒用户就会明显感到滞后。"),
    (6, 0, "那我们就决定，V2.3 字幕端到端延迟目标为 800 毫秒以内。"),
    (7, 0, "纪要模块要输出结论、待办、风险、待确认四类，每条都要有原文依据。"),
    (8, 0, "字段命名和 JSON schema 由张伟来定，避免前后端对不上。"),
    (9, 0, "我补充一点，纪要里不能出现原文没有的人名和金额。"),
    (10, 0, "好，范围就按这三块，V2.3 不新增其他功能。"),
    (11, 1, "接下来排期。第一次内部演示定在 12 月 20 日，客户验收定在 12 月 27 日。"),
    (12, 1, "时间点我确认，12 月 20 日做内部演示，12 月 27 日客户验收。"),
    (13, 1, "张伟负责在 12 月 10 日前输出纪要字段文档。"),
    (14, 1, "李娜负责在 12 月 12 日前整理客户资料清单，重点标出扫描件。"),
    (15, 1, "王强负责在 12 月 15 日前完成演示环境部署。"),
    (16, 1, "周涛负责在 12 月 18 日前完成 500 并发压测报告。"),
    (17, 1, "压测标准按 99.5% 成功率，低于这个要定位原因。"),
    (18, 1, "前端联调什么时候开始？"),
    (19, 1, "前端联调 12 月 16 日开始，后端接口 12 月 14 日冻结。"),
    (20, 1, "好，分工和排期就按刚才说的执行。"),
    (21, 2, "下面过风险和预算。客户资料里有一部分是扫描件，OCR 质量可能不稳定。"),
    (22, 2, "如果扫描件识别准确率不到 85%，知识库回答的可信度会受影响。"),
    (23, 2, "我们决定 OCR 验收线按 85%，低于 85% 的文档走人工复核。"),
    (24, 2, "预算方面，本季度总额 48 万元，研发 30 万，硬件 18 万。"),
    (25, 2, "GPU 服务器报价 16.8 万，加上机柜和网络设备 2.5 万，已经超过 18 万。"),
    (26, 2, "超支大概 1.3 万，这个需要陈晨确认能不能追加。"),
    (27, 2, "我这边可以先走预算调整流程，但需要 12 月 9 日前提交。"),
    (28, 2, "硬件采购的最终金额和供应商定了吗？"),
    (29, 2, "还没有定，要等采购那边 12 月 8 日报价。"),
    (30, 2, "客户验收的参会人名单确认了吗？"),
    (31, 2, "还没有确认，客户说 12 月 11 日才能给名单。"),
    (32, 2, "另外提醒一下，V2.3.1 的热修复窗口安排在 2027 年 1 月 5 日。"),
    (33, 3, "还有没有其他问题？"),
    (34, 3, "没有了。"),
    (35, 3, "好，今天先到这里。会后我把待办和风险整理成纪要发到项目群。"),
    (36, 3, "下次周会定在 12 月 11 日上午十点。"),
]

EXPECTED = {"decision": 3, "action": 4, "risk": 2, "open_question": 2}

TOP_REQUIRED = (
    "version", "meeting_id", "generated_at", "meeting", "agenda", "items",
    "summaries", "counts", "turns", "llm", "fallback", "session_dir",
)
ITEM_REQUIRED = (
    "id", "type", "text", "owner", "due", "due_iso", "due_unparsed", "status",
    "agenda_index", "agenda_title", "evidence", "dedup_key", "conflicts_with",
    "created_at", "updated_at",
)


def compact(value):
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", "", text)


def contains(haystack, needle):
    if not needle:
        return False
    if needle in haystack:
        return True
    return compact(needle) in compact(haystack)


def load_turns_file(path):
    turns = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            turns.append((obj["turn_id"], int(obj.get("agenda_index", 0)), obj["text"]))
    return turns


def write_turns_jsonl(path, turns):
    with open(path, "w", encoding="utf-8") as fh:
        for turn_id, agenda_index, text in turns:
            fh.write(json.dumps({
                "turn_id": turn_id,
                "t": round(MEETING_T0 + turn_id * 15.0, 1),
                "text": text,
            }, ensure_ascii=False) + "\n")


def magpie_status(base_url, model, timeout=3.0):
    url = base_url.rstrip("/") + "/models"
    try:
        req = urllib.request.Request(url, headers={"Authorization": "Bearer not-needed"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ids = [str(m.get("id")) for m in data.get("data") or []]
        return {"reachable": True, "models": ids, "model_available": model in ids}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"reachable": False, "models": [], "model_available": False,
                "error": str(exc)[:300]}


class RecordingLLM:
    """OpenAI-compatible callable that records latency and token usage."""

    def __init__(self, base_url, model, clock_origin, timeout=20.0):
        self.base_url = base_url
        self.model = model
        self.origin = clock_origin
        self.client = OpenAI(api_key="not-needed", base_url=base_url,
                             timeout=timeout, max_retries=0)
        self.records = []

    def __call__(self, messages, max_tokens=600, timeout=10):
        seq = len(self.records) + 1
        started = time.perf_counter()
        user = ""
        for msg in messages or []:
            if msg.get("role") == "user":
                user = str(msg.get("content") or "")
                break
        agenda = ""
        for line in user.splitlines():
            if line.startswith("当前议程："):
                agenda = line.split("当前议程：", 1)[1].split("；", 1)[0].strip()
                break
        turn_ids = [int(x) for x in re.findall(r"^\[#(\d+)\]", user, re.MULTILINE)]
        record = {
            "seq": seq,
            "agenda": agenda,
            "turn_ids": turn_ids,
            "max_tokens": max_tokens,
            "timeout_s": timeout,
            "started_offset_ms": round((started - self.origin) * 1000, 1),
        }
        content = ""
        try:
            resp = self.client.chat.completions.create(
                model=self.model, messages=messages, max_tokens=max_tokens, timeout=timeout
            )
            content = (resp.choices[0].message.content or "").strip()
            usage = getattr(resp, "usage", None)
            record.update({
                "ok": True,
                "finish_reason": getattr(resp.choices[0], "finish_reason", ""),
                "prompt_tokens": getattr(usage, "prompt_tokens", None),
                "completion_tokens": getattr(usage, "completion_tokens", None),
                "total_tokens": getattr(usage, "total_tokens", None),
                "content_chars": len(content),
                "content_preview": content[:160],
            })
        except Exception as exc:
            record.update({"ok": False, "error": str(exc)[:300], "content_chars": 0})
        finally:
            record["llm_ms"] = round((time.perf_counter() - started) * 1000, 1)
            record["finished_offset_ms"] = round((time.perf_counter() - self.origin) * 1000, 1)
        self.records.append(record)
        return content


def _scan_tokens(text, pattern, all_text, label):
    problems = []
    for match in pattern.finditer(text):
        token = match.group(0).strip()
        if token and not contains(all_text, token):
            problems.append(f"{label}: token not in transcript: {token}")
    return problems


def _evidence_source(item, turns_by_id):
    parts = []
    for ev in item.get("evidence") or []:
        turn = turns_by_id.get(str(ev.get("turn_id")))
        if turn is not None:
            parts.append(turn)
    return "\n".join(parts)


def validate_document(doc, turns):
    """Validate the written minutes.json against the raw transcript.

    `turns` accepts either (turn_id, text) or (turn_id, agenda_index, text).
    """
    normalized = []
    for entry in turns:
        if len(entry) == 3:
            normalized.append(entry)
        else:
            turn_id, text = entry
            normalized.append((turn_id, 0, text))
    turns_by_id = {str(turn_id): text for turn_id, _agenda, text in normalized}
    all_text = "\n".join(text for _id, _agenda, text in normalized)
    result = {
        "json_ok": isinstance(doc, dict),
        "schema_missing": [],
        "counts_mismatch": [],
        "evidence_problems": [],
        "owner_problems": [],
        "due_problems": [],
        "hallucination_problems": [],
    }
    if not result["json_ok"]:
        return result
    for key in TOP_REQUIRED:
        if key not in doc:
            result["schema_missing"].append(f"top:{key}")
    if not isinstance(doc.get("items"), list):
        result["schema_missing"].append("top:items(not list)")
        return result
    for item in doc["items"]:
        item_id = item.get("id") or "?"
        for key in ITEM_REQUIRED:
            if key not in item:
                result["schema_missing"].append(f"{item_id}:{key}")
        if item.get("type") not in schema.ITEM_TYPES:
            result["schema_missing"].append(f"{item_id}:bad_type={item.get('type')}")
        evidence = item.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            result["evidence_problems"].append(f"{item_id}: no evidence")
            continue
        for ev in evidence:
            if not isinstance(ev, dict):
                result["evidence_problems"].append(f"{item_id}: evidence not object")
                continue
            turn_id = str(ev.get("turn_id"))
            quote = str(ev.get("quote") or "")
            source = turns_by_id.get(turn_id)
            if source is None:
                result["evidence_problems"].append(f"{item_id}: unknown turn_id {turn_id}")
            elif not quote:
                result["evidence_problems"].append(f"{item_id}: empty quote")
            elif quote not in source:
                result["evidence_problems"].append(
                    f"{item_id}: quote not verbatim in #{turn_id}: {quote[:70]}")
        source_text = _evidence_source(item, turns_by_id)

        owner = str(item.get("owner") or "")
        if item.get("type") == "action":
            if not owner:
                result["owner_problems"].append(f"{item_id}: empty owner")
            elif owner != schema.PENDING_OWNER:
                if not contains(source_text, owner):
                    result["owner_problems"].append(
                        f"{item_id}: owner {owner} not in evidence source")
                if not contains(all_text, owner):
                    result["owner_problems"].append(
                        f"{item_id}: owner {owner} not in transcript")

        due = str(item.get("due") or "")
        due_iso = str(item.get("due_iso") or "")
        due_unparsed = bool(item.get("due_unparsed"))
        if due:
            if not contains(all_text, due):
                result["due_problems"].append(f"{item_id}: due not in transcript: {due}")
            if due_iso:
                try:
                    datetime.strptime(due_iso, "%Y-%m-%d")
                except ValueError:
                    result["due_problems"].append(f"{item_id}: bad due_iso {due_iso}")
                if due_unparsed:
                    result["due_problems"].append(
                        f"{item_id}: parsed due marked due_unparsed: {due}")
            elif not due_unparsed:
                result["due_problems"].append(
                    f"{item_id}: unparsed due not flagged: {due}")
        elif due_iso or due_unparsed:
            result["due_problems"].append(f"{item_id}: due metadata without due")

        text = str(item.get("text") or "")
        for pattern, label in (
            (re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*[日号]?"), "date"),
            (re.compile(r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]"), "date"),
            (re.compile(r"\d+(?:\.\d+)?\s*(?:万元|万|元)"), "amount"),
            (re.compile(r"\d+(?:\.\d+)?\s*%"), "percent"),
            (re.compile(r"[Vv]\d+(?:\.\d+)*"), "version"),
            (re.compile(r"\d+(?:\.\d+)?\s*毫秒"), "latency"),
            (re.compile(r"\d+(?:\.\d+)?"), "number"),
        ):
            result["hallucination_problems"] += _scan_tokens(
                text, pattern, all_text, f"{item_id}:{label}")
        for match in re.finditer(r"([\u4e00-\u9fff]{2,4})(?:负责|跟进|推进|牵头)", text):
            name = match.group(1)
            if name not in all_text:
                result["hallucination_problems"].append(
                    f"{item_id}: name-like token not in transcript: {name}")

    actual_counts = {kind: 0 for kind in schema.ITEM_TYPES}
    for item in doc["items"]:
        if item.get("type") in actual_counts:
            actual_counts[item["type"]] += 1
    reported = doc.get("counts") or {}
    for kind, value in actual_counts.items():
        if int(reported.get(kind, -1)) != value:
            result["counts_mismatch"].append(f"{kind}: reported={reported.get(kind)} actual={value}")
    result["counts"] = actual_counts
    result["coverage"] = {
        kind: {"expected": expected, "actual": actual_counts.get(kind, 0),
               "ok": actual_counts.get(kind, 0) >= expected}
        for kind, expected in EXPECTED.items()
    }
    result["coverage_ok"] = all(x["ok"] for x in result["coverage"].values())
    result["passed"] = not any(
        result[key] for key in (
            "schema_missing", "counts_mismatch", "evidence_problems",
            "owner_problems", "due_problems", "hallucination_problems",
        )
    )
    return result


def _copy(src, dst):
    src = Path(src)
    if src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return str(dst)
    return ""


def run(base_url, model, turns, timeout=12, max_tokens=800, artifacts=None):
    started = time.perf_counter()
    artifacts = Path(artifacts or ROOT / "artifacts")
    run_dir = artifacts / "minutes_real_20261204_run"
    run_dir.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory(prefix="minutes-real-e2e-")
    tmpdir = Path(tmp.name)
    turns_path = tmpdir / "turns.jsonl"
    write_turns_jsonl(turns_path, turns)
    turn_bytes = turns_path.read_bytes()
    transcript_sha256 = hashlib.sha256(turn_bytes).hexdigest()

    llm = RecordingLLM(base_url, model, clock_origin=started, timeout=timeout + 5)
    engine = MinutesEngine(
        meeting_id="minutes-real-20261204",
        agenda=AGENDA,
        root=tmpdir / "session-root",
        llm=llm,
        llm_enabled=True,
        batch_size=5,
        batch_seconds=75,
        timeout=timeout,
        max_tokens=max_tokens,
        max_calls_per_minute=100,
    )
    ingest_started = time.perf_counter()
    call_windows = []
    agenda_seen = sorted({agenda for _tid, agenda, _text in turns})
    for agenda_index in agenda_seen:
        agenda_item = next((dict(x) for x in AGENDA if x["index"] == agenda_index), None)
        group = [x for x in turns if x[1] == agenda_index]
        for turn_id, _agenda, text in group:
            engine.ingest_final(
                turn_id=turn_id,
                text=text,
                t=MEETING_T0 + turn_id * 15.0,
                agenda_index=agenda_index,
                agenda_item=agenda_item,
            )
        # Mimic the host forcing a flush when the agenda item changes.
        engine.flush_item("agenda", wait=True, timeout=60)
    ingest_ms = round((time.perf_counter() - ingest_started) * 1000, 1)

    finalize_started = time.perf_counter()
    finalize_ok = engine.finalize(timeout=60)
    finalize_ms = round((time.perf_counter() - finalize_started) * 1000, 1)

    write_started = time.perf_counter()
    write_result = engine.write_minutes(context={
        "meeting": {"title_time": "2026-12-04 09:30"},
        "agenda": AGENDA,
        "sections": {},
    })
    write_ms = round((time.perf_counter() - write_started) * 1000, 1)
    total_ms = round((time.perf_counter() - started) * 1000, 1)

    minutes_json = Path(write_result["json_path"]) if write_result.get("json_path") else None
    doc = {}
    if minutes_json and minutes_json.exists():
        doc = json.loads(minutes_json.read_text(encoding="utf-8"))
    validation = validate_document(doc, turns)

    outputs = {
        "turns_jsonl": _copy(turns_path, run_dir / "turns.jsonl"),
        "minutes_json": _copy(minutes_json, run_dir / "minutes.json") if minutes_json else "",
        "minutes_md": _copy(write_result.get("path"), run_dir / "minutes.md"),
        "ledger_json": _copy(Path(write_result.get("session_dir", "")) / "ledger.json",
                             run_dir / "ledger.json"),
        "summaries_json": _copy(Path(write_result.get("session_dir", "")) / "summaries.json",
                                run_dir / "summaries.json"),
    }
    session_dir = write_result.get("session_dir", "")
    calls = llm.records
    llm_sum_ms = round(sum(x.get("llm_ms", 0.0) for x in calls), 1)
    token_sum = {
        "prompt_tokens": sum(int(x.get("prompt_tokens") or 0) for x in calls),
        "completion_tokens": sum(int(x.get("completion_tokens") or 0) for x in calls),
        "total_tokens": sum(int(x.get("total_tokens") or 0) for x in calls),
    }
    evidence = {
        "status": "verified" if validation.get("passed") else "failed_validation",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "worktree": str(ROOT),
        "base_url": base_url,
        "model": model,
        "turns": len(turns),
        "transcript_sha256": transcript_sha256,
        "transcript": {"path": outputs["turns_jsonl"], "bytes": len(turn_bytes),
                       "jsonl_sha256": transcript_sha256},
        "call_count": len(calls),
        "calls": calls,
        "token_sum": token_sum,
        "engine_llm": doc.get("llm") or engine.status(),
        "timings": {
            "ingest_and_batch_ms": ingest_ms,
            "finalize_ms": finalize_ms,
            "write_ms": write_ms,
            "llm_sum_ms": llm_sum_ms,
            "total_ms": total_ms,
            "retrieve_ms": None,
            "retrieve_note": "minutes 抽取没有独立检索阶段；每次调用延迟见 calls[].llm_ms",
        },
        "finalize_ok": finalize_ok,
        "write": write_result,
        "session_dir": session_dir,
        "outputs": outputs,
        "counts": doc.get("counts"),
        "validation": validation,
        "items": doc.get("items") or [],
    }
    out = artifacts / "minutes_real_20261204.json"
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.cleanup()
    return evidence, out


def main(argv=None):
    parser = argparse.ArgumentParser(description="Real Magpie minutes E2E")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--turns-file", default="")
    parser.add_argument("--timeout", type=float, default=12.0)
    parser.add_argument("--max-tokens", type=int, default=800)
    parser.add_argument("--artifacts", default=str(ROOT / "artifacts"))
    args = parser.parse_args(argv)

    turns = load_turns_file(args.turns_file) if args.turns_file else FULL_TURNS
    status = magpie_status(args.base_url, args.model)
    if not status["reachable"] or not status["model_available"]:
        evidence = {
            "status": "unverified",
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "worktree": str(ROOT),
            "base_url": args.base_url,
            "model": args.model,
            "magpie": status,
            "turns": len(turns),
            "call_count": 0,
            "reason": "Magpie unreachable or model unavailable; no real call was made.",
        }
        out = Path(args.artifacts) / "minutes_real_20261204.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
        return 2

    evidence, out = run(args.base_url, args.model, turns,
                        timeout=args.timeout, max_tokens=args.max_tokens,
                        artifacts=args.artifacts)
    printable = dict(evidence)
    printable.pop("items", None)
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    print("\nEVIDENCE:", out)
    print("ITEMS:")
    for item in evidence.get("items", []):
        print(json.dumps({k: item.get(k) for k in (
            "type", "text", "owner", "due", "due_iso", "due_unparsed", "status")},
            ensure_ascii=False))
    return 0 if evidence["status"] == "verified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
