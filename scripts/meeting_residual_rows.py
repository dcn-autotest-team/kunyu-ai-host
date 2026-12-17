#!/usr/bin/env python3
"""#600 residual meeting rows: read-only list, then one-row close after approval.

A failed start used to leave ``meetings.status='live'`` with ``ended_at NULL`` and
no registry instance, so history showed "进行中" forever and ``/api/meeting/close``
answered 400. This lists those rows without writing. Closing one row needs
``--close <meeting_key> --apply`` plus a backup; the plain ``--close`` is a dry run
that prints the exact SQL and the rollback statement.

Never run --apply without explicit operator approval (production is otherwise
read-only for this task).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from host.minutes.store import close_meeting_row_by_ref, meeting_db_path  # noqa: E402
from host.minutes.timebase import utc_epoch  # noqa: E402

FIELDS = ("meeting_key", "meeting_id", "status", "started_at", "ended_at",
          "updated_at", "title", "session_dir")
RESIDUAL_REASON = "operator_residual_close"


def open_readonly(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise SystemExit("meetings.db 不存在：%s" % path)
    con = sqlite3.connect("file:%s?mode=ro" % path.as_posix(), uri=True)
    con.row_factory = sqlite3.Row
    return con


def residual_rows(db_path: Path, older_than_s: int) -> list[dict]:
    con = open_readonly(db_path)
    try:
        rows = con.execute(
            "SELECT %s FROM meetings WHERE status<>'closed' AND ended_at IS NULL "
            "ORDER BY started_at" % ", ".join(FIELDS)).fetchall()
    finally:
        con.close()
    now_s = time.time()
    out = []
    for row in rows:
        item = {key: row[key] for key in FIELDS}
        epoch = utc_epoch(row["started_at"])
        item["age_s"] = int(now_s - epoch) if epoch is not None else None
        if item["age_s"] is None or item["age_s"] >= older_than_s:
            out.append(item)
    return out


def print_table(rows: list[dict]) -> None:
    width = max([len("meeting_key")] + [len(r["meeting_key"]) for r in rows])
    print("%-*s  %-8s  %-8s  %-25s  %-25s  %s" % (
        width, "meeting_key", "status", "age", "started_at", "updated_at", "title"))
    for row in rows:
        age = "-" if row["age_s"] is None else "%ds" % row["age_s"]
        print("%-*s  %-8s  %-8s  %-25s  %-25s  %s" % (
            width, row["meeting_key"], row["status"], age,
            row["started_at"], row["updated_at"], row["title"]))
    print("count=%d" % len(rows))


def show_close_plan(db_path: Path, ref: str) -> int:
    con = open_readonly(db_path)
    try:
        row = con.execute(
            "SELECT %s, meta_json FROM meetings WHERE meeting_key=?" % ", ".join(FIELDS),
            (ref,)).fetchone()
        if row is None:
            row = con.execute(
                "SELECT %s, meta_json FROM meetings WHERE meeting_id=? "
                "ORDER BY updated_at DESC LIMIT 1" % ", ".join(FIELDS),
                (ref,)).fetchone()
    finally:
        con.close()
    if row is None:
        print("没有这一行：%s" % ref)
        return 2
    before = {key: row[key] for key in FIELDS + ("meta_json",)}
    print("dry-run: 目标行")
    print(json.dumps(before, ensure_ascii=False, indent=2))
    print("\n--apply 会执行的等价 SQL：")
    print("UPDATE meetings SET status='closed', ended_at=COALESCE(ended_at, '<now>'), "
          "meta_json='<meta+ended_reason=%s>', updated_at='<now>' "
          "WHERE meeting_key='%s' AND status<>'closed';" % (
              RESIDUAL_REASON, row["meeting_key"]))
    print("\n回滚（--apply 前会先复制备份）：")
    print("UPDATE meetings SET status='%s', ended_at=%s, meta_json='%s', updated_at='%s' "
          "WHERE meeting_key='%s';" % (
              row["status"], "NULL" if row["ended_at"] is None else "'%s'" % row["ended_at"],
              str(row["meta_json"]).replace("'", "''"), row["updated_at"],
              row["meeting_key"]))
    print("\n未写入。确认后：python scripts/meeting_residual_rows.py --db %s "
          "--close %s --apply" % (db_path, row["meeting_key"]))
    return 0


def apply_close(db_path: Path, ref: str) -> int:
    backup = db_path.with_name(db_path.name + ".bak-" +
                               datetime.now().strftime("%Y%m%d-%H%M%S"))
    src = sqlite3.connect("file:%s?mode=ro" % db_path.as_posix(), uri=True)
    dst = sqlite3.connect(str(backup))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    result = close_meeting_row_by_ref(ref, ended_reason=RESIDUAL_REASON,
                                      db_path=db_path)
    if result is None:
        print("没有这一行：%s" % ref)
        return 2
    if result.get("ambiguous"):
        print("该 id 对应多场进行中的会议，请用 meeting_key 指定：%s"
              % ", ".join(result["ambiguous"]))
        return 3
    row = result["row"]
    print(json.dumps({"closed": result.get("closed"), "row": row,
                      "backup": str(backup)}, ensure_ascii=False))
    print("回滚：把 %s 覆盖回 %s（先停服务）" % (backup, db_path))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=None, help="meetings.db（默认按 MEETING_DB / HOST_MINUTES_DIR）")
    parser.add_argument("--older-than", type=int, default=3600,
                        help="只列 started_at 超过多少秒的残留行（默认 3600）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--close", metavar="MEETING_KEY_OR_ID",
                        help="单行收尾；不带 --apply 时只打印计划与回滚 SQL")
    parser.add_argument("--apply", action="store_true", help="执行 --close（写入，需操作员授权）")
    args = parser.parse_args(argv)

    db_path = Path(args.db) if args.db else Path(meeting_db_path())
    if args.close:
        if args.apply:
            return apply_close(db_path, args.close)
        return show_close_plan(db_path, args.close)

    rows = residual_rows(db_path, max(0, args.older_than))
    if args.json:
        print(json.dumps({"db": str(db_path), "count": len(rows), "rows": rows},
                         ensure_ascii=False, indent=2))
    else:
        print("db=%s older_than=%ds" % (db_path, args.older_than))
        print_table(rows)
        if rows:
            print("\n建议（需操作员授权，本次未执行）：")
            print("python scripts/meeting_residual_rows.py --db %s --close %s"
                  % (db_path, rows[0]["meeting_key"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
