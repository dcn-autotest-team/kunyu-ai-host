#!/usr/bin/python3
"""会前预检的“资料索引”门禁（#159）：KB 未建时汇总结果必须是 NO-GO。

`/api/show/preflight` 自 #179 起会把资料问答作为一条 `kb` 检查下发，但
`status` 仍只在 stage/avatar 等 critical 项上计算；KB 未就绪时整体仍可能是
GO（会中资料问答静默降级）。本脚本不改 server，只把**同一份**检查按编导台
已有的红黄规则合并成最终结论：

* 阻断 → NO-GO：missing / empty / failed / stale / building / changed /
  unbound / unverified / unavailable；
* 不阻断：unselected / disabled / private（没选资料、关闭 KB、未授权）。

阻断集合与 `web/console-next.html` 的 `indexWarning()` 完全一致——那里已经
把上述状态在编导台标红，这里把同一规则落到退出码，供开场脚本/值班使用。

只读：不建索引、不触发构建、不写数据库。

用法::

    # 生产（150/本机 8010）：读 /api/show/preflight（可选 ?pack=）
    python3 -I scripts/preflight_kb.py --url https://127.0.0.1:8010 --pack demo
    python3 -I scripts/preflight_kb.py --url https://127.0.0.1:8010 --json

    # 离线/开机前：直接读 meetings.db（只读，不会创建库或导入旧索引）
    python3 -I scripts/preflight_kb.py --meeting-id sample-conference-20261205

退出码：0 GO（KB 可问答）；2 NO-GO（含 KB 未就绪）；1 输入/连接错误。
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# web/console-next.html: indexWarning() treats these as "not our business":
# no pack selected yet, KB disabled, or caller not allowed to see the pack.
NON_BLOCKING = {"unselected", "disabled", "private"}


def kb_blocking(check) -> bool:
    """True when this KB row must turn the whole preflight into NO-GO."""
    if not isinstance(check, dict):
        return True
    return not check.get("ok") and check.get("state") not in NON_BLOCKING


def merge_status(checks) -> str:
    """Recompute GO/NO-GO with the KB row treated as a gate (fail closed)."""
    checks = [c for c in checks or [] if isinstance(c, dict)]
    if not checks:
        return "NO-GO"
    kb_rows = [c for c in checks if c.get("id") == "kb"]
    if not kb_rows:
        # An older server without the kb row cannot prove the index exists.
        return "NO-GO"
    if any(kb_blocking(c) for c in kb_rows):
        return "NO-GO"
    if any(not c.get("ok") for c in checks if c.get("critical")):
        return "NO-GO"
    return "GO"


def state_from_status(status: dict, provider: str = "local") -> str:
    """Mirror server.show_materials.probe_index()'s mapping of one raw status.

    Kept as a pure function so tests can pin it against the server matrix; the
    provider probe itself is the server's own read-only `probe_status`.
    """
    status = status or {}
    if status.get("building"):
        return "building"
    count = status.get("chunk_count")
    nonempty = type(count) is int and count > 0 and status.get("has_text", True)
    if status.get("error") or status.get("failed"):
        return "stale" if status.get("ready") is True and nonempty else "failed"
    if status.get("ready") is not True:
        return "missing"
    if not nonempty:
        return "empty" if provider == "local" else "unverified"
    return "ready"


def index_check(state: str) -> dict:
    from server.show_materials import index_check as server_index_check
    return server_index_check(state)


def local_check(meeting_id: str, db_path: str | None = None) -> dict:
    """Read-only check of the local pack for exactly this meeting."""
    if os.getenv("KB_ENABLED", "1").lower() in ("0", "false", "off"):
        return index_check("disabled")
    provider_name = (os.getenv("KB_PROVIDER", "local") or "local").strip()
    if provider_name != "local":
        # Remote provider health is not proof of a meeting-scoped index.
        return index_check("unverified")
    from host.kb.local_pack import LocalPackProvider

    provider = LocalPackProvider(db_path=db_path) if db_path else LocalPackProvider()
    status = provider.probe_status(meeting_id)
    return index_check(state_from_status(status, provider.name))


def _get_json(url: str, token: str = "", timeout: float = 8.0) -> dict:
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Control-Token"] = token
    request = urllib.request.Request(url, headers=headers)
    kwargs = {"timeout": timeout}
    if url.lower().startswith("https"):
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        kwargs["context"] = context
    with urllib.request.urlopen(request, **kwargs) as resp:
        payload = json.loads(resp.read().decode("utf-8", "replace"))
    if payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
        raise ValueError("invalid api payload: " + url)
    return payload["data"]


def remote_preflight(base: str, pack: str = "", token: str = "",
                     timeout: float = 8.0) -> dict:
    query = urllib.parse.urlencode({"pack": pack} if pack else {})
    url = base.rstrip("/") + "/api/show/preflight" + ("?" + query if query else "")
    return _get_json(url, token=token, timeout=timeout)


def run_remote(base: str, pack: str = "", token: str = "", timeout: float = 8.0) -> dict:
    data = remote_preflight(base, pack=pack, token=token, timeout=timeout)
    checks = data.get("checks") or []
    kb = next((c for c in checks if c.get("id") == "kb"), None)
    if kb is not None and kb.get("state") == "private":
        # Anonymous preflight hides the pack; that must not look like a pass.
        raise ValueError("未授权的预检无法确认资料索引；设置 KUNYU_CONTROL_TOKEN 或 --token")
    status = merge_status(checks)
    return {"mode": "remote", "url": base, "pack": pack, "checks": checks,
            "kb": kb, "status": status, "ok": status == "GO",
            "server_status": data.get("status")}


def run_local(meeting_id: str, db_path: str | None = None) -> dict:
    kb = local_check(meeting_id, db_path)
    blocking = kb_blocking(kb)
    return {"mode": "local", "meeting_id": meeting_id, "db": db_path,
            "kb": kb, "blocking": blocking, "ok": not blocking, "status": None}


def _emit(data: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    if data["mode"] == "remote":
        print(f"预检来源: {data['url']}" + (f" pack={data['pack']}" if data["pack"] else ""))
        if data.get("server_status") and data["server_status"] != data["status"]:
            print(f"服务端 status={data['server_status']} → 含资料索引后 {data['status']}")
        for check in data["checks"]:
            mark = "OK" if check.get("ok") else "!!"
            note = ""
            if check.get("id") == "kb":
                note = "（阻断）" if kb_blocking(check) else "（不阻断）"
            print(f" - {mark} {check.get('id'):<8} {check.get('label') or ''}"
                  f" state={check.get('state')} critical={bool(check.get('critical'))}"
                  f"{note} {check.get('detail') or ''}")
        print(f"合并结果: {data['status']}")
        return
    kb = data["kb"]
    print(f"资料索引门禁: meeting_id={data['meeting_id']} state={kb.get('state')} "
          f"ok={bool(kb.get('ok'))}" + ("（阻断）" if data["blocking"] else "（不阻断）"))
    print(f"detail: {kb.get('detail')}")
    print("结果: " + ("PASS" if data["ok"] else "FAIL"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="会前预检：资料索引门禁（只读）")
    parser.add_argument("--url", help="8010 基址，例如 https://127.0.0.1:8010")
    parser.add_argument("--pack", default="", help="资料包/活动 id；缺省用服务端当前会议")
    parser.add_argument("--meeting-id", help="离线模式：KB 的 meeting_id")
    parser.add_argument("--db", help="离线模式：meetings.db 路径（默认 MEETING_DB）")
    parser.add_argument("--token", default=os.getenv("KUNYU_CONTROL_TOKEN", ""),
                        help="控制台 token（含 pack 的预检需要授权）")
    parser.add_argument("--timeout", type=float, default=8.0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not args.url and not args.meeting_id:
        parser.error("需要 --url（服务端）或 --meeting-id（离线）")
    if args.url and args.meeting_id:
        parser.error("--url 与 --meeting-id 只能二选一")
    try:
        data = (run_remote(args.url, pack=args.pack, token=args.token, timeout=args.timeout)
                if args.url else run_local(args.meeting_id, args.db))
    except Exception as exc:
        print(f"preflight-kb: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    _emit(data, args.json)
    return 0 if data["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
