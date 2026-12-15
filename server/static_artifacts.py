"""静态发布物保护：文件名判据也供免依赖的 CI 盘点使用（#474）。"""
from __future__ import annotations

import re

# 拦截带日期、序号和说明的备份，不误伤含 ".bakery" 等正常词的资源名。
_BACKUP = re.compile(r"\.bak(?:$|[-._~0-9])")


def is_static_artifact(path: str) -> bool:
    """只判目录项，不读内容；预压缩的副本也遵守原文件规则。"""
    for part in path.replace("\\", "/").casefold().split("/"):
        if part.endswith((".gz", ".br")):
            part = part[:-3]
        if _BACKUP.search(part) or part.endswith((".orig", ".tmp", ".swp", ".swo", "~")):
            return True
    return False


def mount_web_root(app, path):
    """主站（含活动页）和彩排共用。显式业务路由、查询参数不参与文件名判定。"""
    from aiohttp import web

    @web.middleware
    async def guard(request, handler):
        # 使用静态路由已经解析的文件名，在打开文件及生成下载/缓存头之前拒绝。
        if (request.method in {"GET", "HEAD"}
                and isinstance(request.match_info.route.resource, web.StaticResource)
                and is_static_artifact(request.match_info["filename"])):
            raise web.HTTPNotFound(headers={"Cache-Control": "no-store"})
        return await handler(request)

    app.middlewares.append(guard)
    return app.router.add_static("/", path=path)
