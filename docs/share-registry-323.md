# 分享链接可管理（#323）——后端契约、存储与回滚

> 2026-12-15。范围：`server/share_token.py`、`server/host_routes.py`、
> 新增 `server/share_registry.py`、`tests/`、本文件。未改 `web/`、`deploy/`、
> `host/`、`tts/`，未动 relay 认证面（#253 仍由页面/部署侧处理）。

## 1. 存储形态

- **独立 SQLite 文件**：与 `meetings.db` 同目录（`MEETING_DB` 指到哪就跟
  到哪；否则 `HOST_MINUTES_DIR`，默认 `meeting_host/minutes/share_links.db`，
  目录已被 `.gitignore` 覆盖）；`KUNYU_SHARE_REGISTRY_DB` 可整体覆盖路径。
- **不改** meetings.db / admin.db 的 schema，没有对既有数据的结构迁移。
- 表 `share_links`：

| 字段 | 类型 | 含义 |
|---|---|---|
| `share_id` | TEXT PK | 签发时随机生成的 16 位 hex，只给管理接口，不是凭证 |
| `token_hash` | TEXT UNIQUE | `sha256(token)`；明文 token 永不落盘 |
| `meeting_id` | TEXT | 单场 id（与 token payload 一致） |
| `created_at_ms` | INTEGER | 登记时间（UTC 毫秒）；补登记的老链接是补登记时间 |
| `expires_at_ms` | INTEGER | 到期时间（来自 token 的 `exp_ms`） |
| `created_by` | TEXT | 凭证来源：`token-header` / `token-query` / `token-cookie` / `no-token-intranet`；补登记为空 |
| `origin` | TEXT | `issued`（本功能上线后签发） / `adopted`（老链接首次成功访问补登记） |
| `revoked_at_ms` | INTEGER NULL | 单条撤销时间；NULL = 未撤销 |
| `visits` | INTEGER | 成功访问次数（见 §4） |
| `last_visit_at_ms` | INTEGER NULL | 最后一次成功访问时间 |

- 索引：`idx_share_links_meeting_created (meeting_id, created_at_ms DESC)`，
  支撑“本场按创建时间倒序”。
- 连接风格与 `admin_db` / `host.minutes.store` 一致：短连接 +
  `busy_timeout=5000`，首次建表时 `journal_mode=WAL`、`synchronous=NORMAL`。

## 2. 迁移与回滚

- **迁移**：首次使用时 `CREATE TABLE/INDEX IF NOT EXISTS`；没有需要搬运的
  旧行。升级前已签发的链接未登记，按 §3 的兼容规则在首次成功访问时补登记。
- **回滚（代码）**：`git revert <本 PR 合并提交>`，重启服务。旧版本根本
  不打开 `share_links.db`，验签/分享行为立即回到升级前。**不删列、不删数据。**
- **回滚（数据，可选）**：仅当要清掉撤销/统计状态时，停服后执行
  `mv meeting_host/minutes/share_links.db{,-wal,-shm} <备份目录>/` 再启动；
  其它数据库与纪要文件不动。注意：文件移走后，已撤销的链接会因“未登记
  = 未撤销”重新可访问（与丢失注册表同义），这是回滚的已知代价。
- **失败降级（不静默空表）**：注册表打不开/损坏/不可写时，管理接口与公开
  访问都显式 `503 share_registry_unavailable`，不会当成“没有链接”或
  “未撤销”。公开访问 fail closed：宁可暂时不服务，也不放行可能已撤销的链接。

## 3. 老链接兼容（唯一规则）

**未登记 = 未撤销，仍可访问；首次成功访问补登记（`origin='adopted'`）。**

依据：token 是自包含 HMAC 凭证，升级前签发的链接无法在签发后补记录；
若选择“未登记即拒绝”，升级瞬间会让所有已发出的客户链接失效（含
`/api/meeting/close` 收尾自动签发的链接）。补登记时 `created_at` 是访问
时间而非真实签发时间，列表里用 `origin='adopted'` 标明。不存在第二种解释。

## 4. 接口契约

管理接口都在 `/api/host/` 前缀内，沿用 `control_auth_middleware`：配置
`KUNYU_CONTROL_TOKEN` 后，缺失/错误令牌返回 **401**（与现有中间件语义一致，
不是 403）；未配置令牌时保持原有“内网全放行”行为。

### 4.1 签发（兼容扩展）

```
GET /api/host/minutes/share?meeting_id=<8..64 位 [A-Za-z0-9_-]>&expires_days=1|7
```

- `expires_days` 可省略：默认仍是 **24 小时**（`KUNYU_MINUTES_SHARE_TTL_SEC`
  可覆盖，均封顶 7 天）。显式值只接受 `1` / `7`，其它（含 `2`、`8`、
  `1.0`、`abc`、`-1`）→ 400 `invalid_expiry`。
- **TTL 上限保持 7 天不变**；把它延长属对外安全面变更，需产品负责人
  决策（#323 协调方 2026-12-15 决定），本 PR 不提供超过 7 天的预设。
- 成功 `200`：
  ```json
  {"ok": true, "code": 0, "data": {
    "share_url": "https://<公网前缀>/after-meeting.html?t=<token>",
    "expires_at": "2026-12-16T09:00:00Z",
    "id": "9f3c0d2e7a1b4c55"
  }}
  ```
  `id` 是新增字段，只用于列表/撤销；token 仍是唯一凭证。
- 原有错误保持：`meeting_id` 非法 400；未配置分享密钥 503
  `share_unavailable`；无纪要 404 `minutes_not_found`。
- **缺 `KUNYU_PUBLIC_BASE_URL` / 配置非法 → 503 `share_base_unconfigured`
  且不签发**（#253 的 fail-closed + #378 的错误语义）：错误体固定为
  ```json
  {"ok": false, "code": "share_base_unconfigured",
   "message": "分享链接未开通：管理员需先配置公网入口",
   "error": {"code": "share_base_unconfigured",
             "message": "分享链接未开通：管理员需先配置公网入口"},
   "share_base_configured": false}
  ```
  面向用户的响应**不出现任何环境变量名**；`KUNYU_PUBLIC_BASE_URL`
  只在服务端 WARNING 日志里（按 missing/invalid 各告警一次）。
  “配置非法”指：非 `http(s)` 绝对地址、带用户信息/查询串/片段。带路径前缀
  （如 `https://<host>/kunyu/`）是合法的，会原样保留。
- 登记失败 → `503 share_registry_unavailable`，**不交付链接**（避免发出
  一张撤销不了的链接）。

### 4.2 列表

```
GET /api/host/minutes/share/list?meeting_id=...      （最多 50 条，倒序）
```

`200`：

```json
{"ok": true, "code": 0, "data": {
  "meeting_id": "meet-...",
  "items": [{
    "id": "9f3c0d2e7a1b4c55",
    "meeting_id": "meet-...",
    "created_at": "2026-12-15T09:00:00Z",
    "expires_at": "2026-12-16T09:00:00Z",
    "created_by": "token-header",
    "origin": "issued",
    "revoked_at": null,
    "visits": 1,
    "last_visit_at": "2026-12-15T09:20:00Z",
    "status": "active"
  }]
}}
```

- `status`：`revoked`（撤销优先） / `expired`（未撤销且已到期） / `active`。
- 不返回 `token` 或 `token_hash`；页面无法从列表重建凭证。
- 注册表故障 → `503 share_registry_unavailable`（不是空列表）。

### 4.3 撤销（幂等）

```
POST /api/host/minutes/share/revoke
Content-Type: application/json
{"meeting_id": "meet-...", "id": "9f3c0d2e7a1b4c55"}
```

- `200`：
  ```json
  {"ok": true, "code": 0, "data": {
    "id": "9f3c0d2e7a1b4c55",
    "meeting_id": "meet-...",
    "revoked_at": "2026-12-15T09:25:00Z",
    "already_revoked": false,
    "status": "revoked"
  }}
  ```
- 重复撤销：仍 `200`，`already_revoked=true`，`revoked_at` 保持第一次。
- `meeting_id` 不匹配、未知 id → 404 `share_not_found`；id 格式非法/JSON
  非法/缺字段 → 400。
- 撤销后 `GET /api/public/minutes/<token>` 以及单场媒体
  （`/recording`、`/deck`、`/deck/<n>.jpg`）都返回
  `410 share_revoked`，文案：“链接已失效，请联系主持人重新获取”。

### 4.4 公开访问与计数口径

- `GET /api/public/minutes/<token>`：验签 → 查撤销（早拒绝）→ 读纪要 →
  **原子地再查撤销并计数** → 200。计数在返回 200 之前完成。
- **只有 200 计数 +1 并更新 `last_visit_at`**；以下都不计入 success：
  撤销（410）、过期/未知/篡改（404）、无纪要（404）、注册表故障（503）。
  不单独记录被拒次数（未实现 rejected 计数，避免把“被转发扫描”当访问）。
- 单场媒体路由只做撤销检查，不计数（否则一次页面加载会因 PPT/录屏放大 visits）。
- 并发：计数/撤销各是一条 SQL（`INSERT .. ON CONFLICT DO UPDATE SET visits+1`
  / `UPDATE .. WHERE revoked_at_ms IS NULL`），由 SQLite 串行化。20 个并发
  成功访问精确 +20；撤销与访问并发只有两种线性化结果：先访问（200、+1、
  随后撤销）或先撤销（410、不计数）。

### 4.5 管理面状态（#378）

`GET /api/host/status` 的 `data` 新增只读布尔位：

```json
{"share_base_configured": true}
```

`false` 表示整条客户分享链路当前不可用（签发必然 503
`share_base_unconfigured`），页面/管理员不必靠猜或读错误文案。该位只看
公网前缀是否存在且合法，不校验“是否真的公网可达”，也不暴露配置值。

## 5. 页面 owner 需要的改动（`web/`，本 PR 未改）

1. `web/host.html`：
   - `:1810-1827` 纪要抽屉工具栏/“更多”菜单区：加“分享管理”入口与面板，
     展示字段直接用 §4.2 的 `items[]`；
   - 签发调用 `web/host.html:6311` 的 `copyMinutesShareLink()`：
     查询串加 `&expires_days=<1|7>`（默认不传 = 24h），并保存响应
     `data.id`；
   - 撤销按钮：`POST /api/host/minutes/share/revoke`，body 用当前选中会议的
     `meeting_id` + 行 `id`；成功后重新拉列表；
   - 列表状态文案：`active` / `revoked` / `expired`；访问显示
     `visits` 与 `last_visit_at`。
2. `web/assets/js/after-meeting.js`：
   - `:409-412` 的 `status === 410` 分支已能显示可读错误；建议在
     `codeOf(payload) === 'share_revoked'` 时用“主办方已关闭这条分享链接，
     请联系主办方重新获取”，避免复用“已过期”文案；
  - `:12-13` 的 `COPY_EXPIRED_TEXT` 把有效期写死，且与当前 24 小时默认
    不符，建议改成“链接已失效或已过期，请联系会议主办方重新获取”。
  - `web/host.html` 生成链接失败时（#378）：`code ===
    'share_base_unconfigured'` 映射成“当前环境未开通客户分享，请联系
    管理员”，不再原样显示服务端 `message` 里的内部配置名。
3. relay Basic Auth 放行、`/api/public/*` 公网可达性仍属 #253，不在本 PR。

## 6. 本机验证命令

```bash
python -m unittest tests.test_share_manager tests.test_public_minutes_share -v
python -m compileall -q server/share_registry.py server/share_token.py server/host_routes.py
python scripts/rules_gate.py
```

真实链路（本机独立进程/临时库）：签发 → 列表 → 公开访问一次（visits=1）
→ 撤销 → 再访问 410；注册表落盘只含 `token_hash`。

## 7. 部署前置：客户分享公网入口（#378）

**一行文档**：部署必须配置 `KUNYU_PUBLIC_BASE_URL=<对外可访问前缀>`（例
`https://<公网域名>/kunyu/`，反代挂载路径要一起写），否则会后「生成客户
链接」一律 503 `share_base_unconfigured`，整条客户分享链路不可用。

- 只认这一个变量：不回退请求 Host，也不借用
  `KUNYU_HOME_CHAT_ENTRY_ORIGINS` 的 origin（用途不同，混用会造成隐性
  耦合；入口校验见 `docs/home-voice-chat.md`）。
- 代码只校验“http(s) 绝对地址且不含用户信息/查询/片段”，不判断是否真的
  公网可达：填内网地址或 `http://` 也会照原样签发，能否被客户打开由部署/
  网络保证。
- 线上核对：`GET /api/host/status` 看 `share_base_configured`；主机上看
  `systemctl show kunyu-app -p Environment` 与 `.env` 是否含该键。
- `.env.example:84-89` 的旧注释（“TTL 默认 30 天；基址不填用签发请求
  origin”）已与实现不符：当前默认 TTL **24 小时**，且基址不填**不签发**。
