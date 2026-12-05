# 访问控制与安全基线（可选，默认关闭）

商用部署不应把会议控制、纪要、KB 和形象管理暴露给能访问 8010 的任何人。本版本提供一层**可选**访问控制；未设置 `KUNYU_ACCESS_KEY` 时行为与之前完全一致，现网不会被打断。

## 1. 启用

在 `kunyu-app.service` 或启动环境里设置：

```bash
KUNYU_ACCESS_KEY='<至少 16 位随机串>'
# 可选：审计日志位置，默认 data/audit.log
KUNYU_AUDIT_LOG=/root/kunyu-app/data/audit.log
```

重启应用后：

- 浏览器访问 `/host.html`、`/manage.html` 等页面会 302 到 `/login.html?next=...`；
- 输入密钥后写入 HttpOnly、Secure（HTTPS 下）、SameSite=Lax 的 `kunyu_auth` cookie，有效期 12 小时；
- `/health`、`/api/version`、`/api/admin/health/live|ready`、登录页保持公开，供监控使用；
- API 脚本可用 `X-Kunyu-Key: <key>`；WebSocket / 外挂采集可用 `?access_key=<key>`（或 `?key=`）；
- `POST /api/auth/logout` 清除会话。

## 2. 审计

所有已认证的 `POST/PUT/DELETE/PATCH /api/*` 会追加一行 JSONL 到 `KUNYU_AUDIT_LOG`：

```json
{"ts":"2026-12-05T...","event":"mutation","ip":"...","method":"POST","path":"/api/host/start","status":200}
```

登录成功/失败、限流分别记 `login_ok` / `login_failed` / `login_rate_limited`。日志不含请求体、密钥或音频内容。

## 3. 浏览器安全基线

- 默认关闭通配 CORS；需要跨域集成时显式设置：
  `KUNYU_CORS_ORIGINS=https://crm.example.com,https://portal.example.com`
- 所有响应带 `X-Content-Type-Options: nosniff`、`X-Frame-Options: SAMEORIGIN`、`Referrer-Policy: no-referrer`、`Permissions-Policy`。
- 登录接口按 IP 限制 5 次/60 秒。

## 4. 边界与后续

- 当前是**单一共享密钥**，没有用户账号、角色和 SSO。适合单机私有化首版；企业客户建议在反向代理层接 OIDC/SAML，并把代理认证头映射为角色。
- 角色化（admin/operator/viewer）、租户隔离、密钥轮换与审计查询页属于下一阶段。
- 外挂采集器把密钥放在 server URL 的 query 中即可：
  `--server 'https://192.168.41.150:8010?access_key=<key>'`；生产环境应使用 HTTPS，避免密钥出现在明文日志。
