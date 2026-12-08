"""从大会事件包导出固定话术缓存种子（30fps 缓存用）。

事件包的 opening / closing / emergency 是逐字播报文本，适合预生成 A/V 缓存；
agenda 里的 script 目前只用于回声守卫，不作为固定播报，因此不导出。

用法：
  venv/bin/python scripts/export_event_cache_seed.py \
      --event meeting_host/events/sample-conference-20261205.json \
      --out deploy/cache/seed_event_sample-20261205.json

然后用固定缓存预构建命令为该形象/音色生成 30fps clip。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

KINDS = (("opening", "opening"), ("closing", "closing"), ("emergency", "emergency"))


def build_seed(event: dict) -> list[dict]:
    items = []
    seen = set()
    for key, kind in KINDS:
        text = str(event.get(key) or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        items.append({"kind": kind, "text": text})
    return items


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--event", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    event = json.loads(Path(args.event).read_text("utf-8"))
    items = build_seed(event)
    if not items:
        raise SystemExit("事件包没有 opening/closing/emergency 文本")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", "utf-8")
    print(json.dumps({"out": str(out), "lines": len(items),
                      "kinds": [i["kind"] for i in items]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
