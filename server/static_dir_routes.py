"""目录入口：目录里已经有 index 页时 301 到它，没有 index 的目录保持原样。

背景（issue #386）：生产是 ``app.router.add_static('/', path='web')``，
aiohttp 的 ``StaticResource`` 默认 ``show_index=False``，请求正好命中一个
真实目录（``/tts``、``/tts/``）时直接 ``raise HTTPForbidden()``——即使目录
里已经有 ``index.html``。于是 ``/tts/index.html`` 是 200，``/tts`` 却是
裸 ``403: Forbidden``。

这里只为**已知带 index 跳转页**的目录登记显式 GET：

- ``Location`` 由请求自身路径推导（``request.path`` 去尾斜杠 + ``/index.html``），
  反向代理保留前缀时（``/kunyu/tts``）同样得到 ``/kunyu/tts/index.html``；
- 登记时目录里没有 index 就跳过，该目录继续由根静态资源返回 403
  （不打开目录列表、不放行任意目录）。
"""
from __future__ import annotations

from pathlib import Path

from aiohttp import web

INDEX_FILE = "index.html"


def index_location(request_path: str) -> str:
    """``/tts``、``/tts/`` 都指向同一个 ``<prefix>/tts/index.html``。"""
    return request_path.rstrip("/") + "/" + INDEX_FILE


async def dir_index_redirect(request: web.Request) -> web.StreamResponse:
    raise web.HTTPMovedPermanently(location=index_location(request.path))


def setup_static_dir_routes(app: web.Application, web_root: str | Path = "web") -> list[str]:
    """必须早于 ``add_static('/')`` 调用；返回实际登记的目录（无 index 不登记）。

    路由路径是字面量：``scripts/rules_gate.py`` 用它们核对鉴权/CORS 覆盖面。
    """
    if not (Path(web_root) / "tts" / INDEX_FILE).is_file():
        return []
    app.router.add_get("/tts", dir_index_redirect)
    app.router.add_get("/tts/", dir_index_redirect)
    return ["/tts"]
