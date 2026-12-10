#!/usr/bin/env python3
"""校验一场「浏览器麦克风」听会的证据是否齐全，供操作员机器验收用。

只读：GET /api/host/status + 最新纪要 Markdown，不启动/停止会议。

用法（在能访问 8010 的机器上）：
    venv/bin/python scripts/check_meeting_evidence.py --base https://192.168.41.150:8010
    # 指定纪要文件
    venv/bin/python scripts/check_meeting_evidence.py --minutes meeting_host/minutes/xxx.md

判据（全部满足才 PASS）：
1. capture == "browser"（浏览器收音，不是 server/wav）
2. source_frames > 0（真的有音频帧进服务端）
3. 纪要“对话记录”至少 1 条
4. 纪要“主持人动作”里至少 1 条 [answer]（主持对说话有回应）
5. 纪要“原始发言”>= 1
输出 JSON，退出码 0=PASS / 1=FAIL。
"""
import argparse
import json
import re
import ssl
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def fetch_status(base: str, timeout: float = 15.0) -> dict:
    ctx = ssl._create_unverified_context()
    with urllib.request.urlopen(base.rstrip('/') + '/api/host/status', context=ctx, timeout=timeout) as r:
        return json.load(r).get('data') or {}


def latest_minutes(root: Path) -> Path | None:
    files = sorted((root / 'meeting_host' / 'minutes').glob('*.md'),
                   key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def check(status: dict, minutes_text: str | None) -> dict:
    checks = []
    capture = str(status.get('capture') or '')
    checks.append({'id': 'capture_browser', 'ok': capture == 'browser',
                   'detail': 'capture=%s' % (capture or '—')})
    frames = int(status.get('source_frames') or 0)
    checks.append({'id': 'audio_frames', 'ok': frames > 0,
                   'detail': 'source_frames=%d' % frames})

    dialog = re.findall(r'^- \d{2}:\d{2}:\d{2} ', minutes_text or '', re.M)
    section = re.search(r'## 对话记录\n(.*?)(?:\n## |\Z)', minutes_text or '', re.S)
    turns = len([ln for ln in (section.group(1).splitlines() if section else [])
                 if ln.strip().startswith('- ') and '无' not in ln])
    checks.append({'id': 'transcript', 'ok': turns >= 1,
                   'detail': '对话记录 %d 条' % turns})

    answers = len(re.findall(r'\[answer\]', minutes_text or ''))
    checks.append({'id': 'host_answer', 'ok': answers >= 1,
                   'detail': '[answer] %d 条' % answers})

    raw = re.search(r'原始发言：\s*(\d+)\s*条', minutes_text or '')
    raw_n = int(raw.group(1)) if raw else 0
    checks.append({'id': 'raw_turns', 'ok': raw_n >= 1,
                   'detail': '原始发言 %d 条' % raw_n})

    ok = all(c['ok'] for c in checks)
    return {'status': 'PASS' if ok else 'FAIL', 'checks': checks,
            'capture': capture, 'source_frames': frames}


def main() -> int:
    parser = argparse.ArgumentParser(description='校验浏览器麦克风听会证据')
    parser.add_argument('--base', default='https://127.0.0.1:8010')
    parser.add_argument('--minutes', default='')
    parser.add_argument('--root', default=str(ROOT))
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    status = fetch_status(args.base)
    path = Path(args.minutes) if args.minutes else latest_minutes(Path(args.root))
    text = path.read_text(encoding='utf-8') if path and path.is_file() else None
    report = check(status, text)
    report['minutes'] = str(path) if path else ''
    report['running'] = bool(status.get('running'))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print('证据：%s（%s）' % (report['status'], report['minutes'] or '无纪要'))
        for c in report['checks']:
            print('  %s %s · %s' % ('✓' if c['ok'] else '✕', c['id'], c['detail']))
    return 0 if report['status'] == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
