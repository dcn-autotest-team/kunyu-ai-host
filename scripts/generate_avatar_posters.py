#!/usr/bin/env python3
"""为形象管理页批量生成 4:5 展示图 poster.jpg。

用法：
    python3 scripts/generate_avatar_posters.py                 # 补缺失/过期
    python3 scripts/generate_avatar_posters.py --force         # 全部重生成
    python3 scripts/generate_avatar_posters.py --ids tpl_stage_man a36
    python3 scripts/generate_avatar_posters.py --avatars-root /root/kunyu-app/data/avatars
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.avatar_posters import POSTER_NAME, make_poster  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--avatars-root", default="./data/avatars")
    parser.add_argument("--ids", nargs="*", default=None)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    root = os.path.abspath(args.avatars_root)
    if not os.path.isdir(root):
        print(f"avatars root not found: {root}", file=sys.stderr)
        return 2

    ids = args.ids or sorted(
        name for name in os.listdir(root)
        if not name.startswith(".") and os.path.isdir(os.path.join(root, name))
    )

    made = skipped = failed = 0
    for avatar_id in ids:
        avatar_dir = os.path.join(root, avatar_id)
        poster = os.path.join(avatar_dir, POSTER_NAME)
        before = os.path.getmtime(poster) if os.path.isfile(poster) else None
        path = make_poster(avatar_dir, force=args.force)
        if not path:
            print(f"FAIL {avatar_id}: no usable frame")
            failed += 1
        elif before is not None and os.path.getmtime(path) == before:
            print(f"skip {avatar_id}")
            skipped += 1
        else:
            print(f"ok   {avatar_id} -> {os.path.relpath(path, root)}")
            made += 1

    print(f"posters: generated={made} skipped={skipped} failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
