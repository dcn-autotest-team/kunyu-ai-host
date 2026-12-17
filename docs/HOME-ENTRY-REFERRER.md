# 首页 AI 对话入口：Referer 策略与同站证明

适用：`server/routes.py`（安全响应头）、`server/home_chat_entry.py`（入口判据）、
`server/home_voice_chat.py`（`/api/home-chat/access|turn`）。

## 为什么

全站默认 `Referrer-Policy: no-referrer` 与老浏览器入口回退冲突：iOS Safari < 16.4、
旧 WebView 不发 `Sec-Fetch-Site`，入口又只接受 Referer origin 命中白名单，于是
浏览器被本站策略要求不发 Referer，永久 403。

## 现在的行为

1. **只对 `text/html` 文档响应**改用 `Referrer-Policy: strict-origin-when-cross-origin`。
   同源请求带 origin-only Referer（不含路径/query），跨站只带 origin。API、静态
   资源、错误页仍 `no-referrer`。处理器显式设置的 `Referrer-Policy` 不被覆盖
   （带 token 的分享页继续 `no-referrer`）。
2. **文档响应**附带同站证明 cookie：
   `Set-Cookie: kunyu_entry=1; Path=/; Max-Age=1800; HttpOnly; SameSite=Lax`。
   HttpOnly 防脚本读取；SameSite=Lax 保证跨站 iframe/子请求不带，第三方页面
   也无法为本域设置。只写在文档响应，API 不带。
3. **入口判据三选一**（`entry_allowed`，顺序固定）：
   - `Sec-Fetch-Site: same-origin`；存在且非 same-origin 一律 403（有 cookie 也不行）。
   - 缺 `Sec-Fetch-Site` 时，Referer 解析成 http(s) origin 并**精确**命中
     `KUNYU_HOME_CHAT_ENTRY_ORIGINS`（未配置则由 `KUNYU_PUBLIC_BASE_URL` 推导）。
   - 缺 `Sec-Fetch-Site` 时，带 `kunyu_entry=1` cookie。
   - 白名单未配置、`Origin: null`、`Origin` 不匹配白名单、缺
     `X-Kunyu-Voice-Chat: 1` 都保持 403，一条不放宽。

## 诊断

入口检查每次输出至多一行 `home_chat_entry`，**级别按结果区分**：

- **放行**：`INFO`，默认不出（`KUNYU_ENTRY_DEBUG=1` 时才输出），避免每次打开首页
  都刷 `WARNING`；
- **拒绝**（`403 home_entry_required` / `401` 控制令牌失败 / `403 device_not_enabled`）：
  恒为 `WARNING`，不需要开 debug 就能定位被拦原因。

```
home_chat_entry voice=<1|0> site=<值或-> origin=<origin 或 -> referer=<origin 或 -> cookie=<1|0> allowed=<1|0> reason=<home_entry_required|control_token|device_not_enabled|relay|ok> ua=<UA 前 60 字>
```

只记 origin 与是否存在，不记完整 URL、query、token、cookie 值。

## 回归

- 纯函数矩阵：`tests/test_home_chat_entry.py`（进 `scripts/ci_static_modules.txt`）。
- 路由/日志：`tests/test_home_voice_chat.py`。
- 中间件头：`tests/test_backend_guards.py`。
