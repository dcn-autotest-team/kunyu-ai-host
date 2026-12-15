#!/usr/bin/env python3
"""隔离的新版编导台彩排实例（只读脚本，不碰生产 8010）。

用途：在没有会场、没有渲染服务的机器上，用真实 Show Control 协议彩排
``web/console-next.html?rehearsal=1``。状态与审计写到独立目录，
默认监听 127.0.0.1:18127，不会连接 150 的节目状态。

用法：
    python3 scripts/rehearsal_server.py                 # 默认端口
    python3 scripts/rehearsal_server.py --port 18130 --state-dir /tmp/ku-rehearsal
    # 给局域网里的浏览器用（沿用 certs/ 自签证书，页面才拿得到安全上下文）
    python3 scripts/rehearsal_server.py --host 0.0.0.0

同时打开：
    http://127.0.0.1:18127/console-next.html?rehearsal=1   新版编导台（真实协议）
    http://127.0.0.1:18127/console-next.html               同一界面的本地演示
    http://127.0.0.1:18127/index.html?show_control=1              观众端（需要舞台页才能出画面）

边界：
- 不启用 stage_media / RTC，所以观众端只能验证字幕、场景、静音等状态，不出数字人画面。
- 舞台页（index.html）连上后才会 ack；没有舞台时命令会标 degraded，但状态照样推进。
- 本实例没有数字人/Avatar 会话：说话、打断、语音上传会返回 409（需要真实舞台会话），
  这三项请在 150 正式实例上验收。
"""
import argparse
import asyncio
import socket
import ssl
import sys
from pathlib import Path

from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.show_routes import setup_show_routes  # noqa: E402
from server.static_artifacts import mount_web_root  # noqa: E402


def build_app(state_dir: Path) -> web.Application:
    state_dir.mkdir(parents=True, exist_ok=True)
    app = web.Application()
    # 必须先于根静态目录挂载，否则 /api/show/* 会被 web/ 吞掉。
    setup_show_routes(app, state_path=str(state_dir / "state.json"),
                      audit_path=str(state_dir / "audit.jsonl"))
    mount_web_root(app, ROOT / "web")
    return app


def _lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.168.41.1", 9))
            return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"


async def serve(host: str, port: int, state_dir: Path,
                cert: str = "", key: str = "") -> None:
    app = build_app(state_dir)
    runner = web.AppRunner(app)
    await runner.setup()
    ssl_ctx = None
    if cert and key:
        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_ctx.load_cert_chain(cert, key)
    site = web.TCPSite(runner, host, port, ssl_context=ssl_ctx)
    await site.start()
    shown = _lan_ip() if host in ("0.0.0.0", "::") else host
    scheme = "https" if ssl_ctx else "http"
    base = "%s://%s:%d" % (scheme, shown, port)
    # 非本机访问必须带 remote=1：页面默认只在本机开放真实写入。
    flag = "" if shown in ("127.0.0.1", "localhost") else "&remote=1"
    print("彩排实例已启动：%s" % base)
    print("  新版编导台（真实协议）：%s/console-next.html?rehearsal=1%s" % (base, flag))
    print("  本地演示（默认）：      %s/console-next.html" % base)
    print("  观众端：                %s/index.html?show_control=1" % base)
    print("  状态目录：              %s" % state_dir)
    print("Ctrl-C 结束；本实例不写入 150 的节目状态。")
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description="隔离的新版编导台彩排实例")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18127)
    parser.add_argument("--state-dir", default=str(ROOT / "test-artifacts" / "rehearsal"))
    parser.add_argument("--cert", default=str(ROOT / "certs" / "cert.pem"))
    parser.add_argument("--key", default=str(ROOT / "certs" / "key.pem"))
    parser.add_argument("--no-tls", action="store_true")
    args = parser.parse_args()
    cert, key = ("", "") if args.no_tls else (
        args.cert if Path(args.cert).is_file() else "",
        args.key if Path(args.key).is_file() else "",
    )
    try:
        asyncio.run(serve(args.host, args.port, Path(args.state_dir), cert, key))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
