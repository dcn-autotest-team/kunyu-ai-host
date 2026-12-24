# 公网入口自环探活 RUNBOOK（#256）

> 适用：跑在**源站机器**（150）上的巡检、发布后自检、冒烟与 uptime 探针。
> 目标只有一个：**不要把「源站打自己公网入口」的 0 字节/超时判成公网入口故障**。
> 公网入口是否真的可用，权威判定来自**异地节点**（现有 Uptime Kuma 在另一台机器上）。
> 本文只描述代码里已有的探针、判据与处置顺序；不授予生产操作权限。

## 1. 术语：这里的 hairpin 指什么

- 本条 hairpin = **网络回环（hairpin NAT/回程）**：源站 → 公网边缘（frp `yanwh-3`）
  → 中转机 Apache（mp-433 vhost，`/kunyu` ProxyPass）→ SSH 反向隧道（远端回环 18090）
  → 150 本机路径代理 18081（`deploy/relay/kunyu_path_proxy.py`）→ 应用 8010。
  链路按 `EXTERNAL-PATH-TUNNEL-20261205.md` 的记录；该文标注为临时入口，现网以实际配置为准。
- **不是**音频外放回采 / 声卡 loopback：`capture_app` 的 loopback 设备是本机录音输入，
  与公网入口判定无关；将来若加音频 self-loop 测试，另立条目，不能套用本判据。
- 现场形状：大页面（首页、`console-next.html`，244 KB 量级）在 hairpin 上 **0 字节、
  20–60 秒打满超时（curl 000）**；同一页面的 LAN 直连和异地客户端正常。小页面多数能
  在 3–6 秒拿到响应（含 Apache 的 401）。

## 2. 入口与频次

### 2.1 手动跑一次（只读）

```bash
python3 -I scripts/public_entry_probe.py \
  --url "$KUNYU_PUBLIC_PROBE_URL" \
  --fallback-url "$KUNYU_PUBLIC_PROBE_FALLBACK_URL" \
  --auth-env KUNYU_PUBLIC_PROBE_AUTH \
  --timeout 8 --retries 2 --json
```

- `KUNYU_PUBLIC_PROBE_URL`：完整公网 URL，优先选**大页面**（`<public>/index.html` 最容易
  复现 hairpin）。公网前缀以 150 `/root/kunyu-app/.env` 的 `KUNYU_PUBLIC_BASE_URL` 为准；
  本文不写死公网 IP/域名。
- `KUNYU_PUBLIC_PROBE_FALLBACK_URL`：同一路径的内网直连，例如
  `https://127.0.0.1:8010/index.html`（**不要**填带 Basic Auth 的代理地址）。
- Basic Auth：公网入口由代理层校验。把 `user:password` 放在
  `/etc/kunyu-ops/public-entry.env` 的 `KUNYU_PUBLIC_PROBE_AUTH`（0600）。探针只从
  环境变量读，不进 argv、不进输出；URL 里的 userinfo 也会被抹掉。
- User-Agent：探针默认发送 `KunyuPublicEntryProbe/1.0`（`--user-agent` 可覆盖）。
  Cloudflare 会把默认的 `Python-urllib` UA 拦成 HTTP 403 / 17 字节 `error code: 1010`，
  不是入口或认证故障（#776）。
- 退出码：0 = pass/inconclusive/skip；2 = fail（公网与内网直连都失败），或
  `KUNYU_PUBLIC_PROBE_AUTH` 不是 `user:password`（配置错误在 stderr 提示）。

### 2.2 定时巡检（每 15 分钟）

单元模板 `deploy/systemd/kunyu-public-entry-check.{service,timer}` 由现有运维安装器接管
（不新增第三套巡检框架）：

```bash
bash scripts/install-ops-units.sh --dry-run          # 先看会写哪些 unit / env
bash scripts/install-ops-units.sh                    # 写 /etc/systemd/system + /etc/kunyu-ops/public-entry.env
systemctl list-timers kunyu-public-entry-check.timer
journalctl -u kunyu-public-entry-check.service -n 5 --no-pager
bash scripts/install-ops-units.sh --disable          # 停用（unit 文件保留）
```

- 频次：启用/开机后 3 分钟首跑，此后每 15 分钟（`OnUnitInactiveSec=15min`，单次最长 120 秒）。
- 安装器只写 unit 与 `/etc/kunyu-ops/public-entry.env`（缺才放模板，**不覆盖**现场值），
  不重启 8010、不启停容器。实际安装与首跑需要 150 窗口。
- 未配置 `KUNYU_PUBLIC_PROBE_URL` 时探针输出 `{"verdict":"skip","exit_code":0,...}`：
  「没测」不会伪装成通过。

配置模板见 `deploy/systemd/public-entry.env.example`。

## 3. 判据：看到什么算异常

| verdict | 退出码 | 含义 | 值班动作 |
|---|---|---|---|
| `pass` | 0 | 公网 URL 返回**非空 2xx** | 正常，无需动作 |
| `inconclusive` | 0 | 公网失败/非 2xx/0 字节，而内网直连 2xx；或未配 fallback | **不是公网故障**。按 §4 换异地节点复测；自环结果只记录，不告警 |
| `fail` | 2 | 公网与内网直连**都**失败 | 入口/应用真异常：可接 `OnFailure` 告警，按 §4 止损 |
| `skip` | 0 | URL 未配置 | 巡检没测；补配置，别当绿 |

细节：

- **0 字节的 200 不算 pass**（`_ok()` 只认非空 2xx；#256 的 244 KB 页面就可能返回空 200）。
- **401/403 不算 pass，但会如实记录 status/bytes**：这是认证/授权问题，不是 hairpin。
  长期 401 先核对 `KUNYU_PUBLIC_PROBE_AUTH` 与代理 realm；没有凭据时不能把 401 判成
  「公网入口不可用」。若 403 响应体是 17 字节 `error code: 1010`，是 Cloudflare 拦截了
  UA（见 §2.1），不要误当凭据错误。
- 同域大页面 000 + 小页面能拿到 401/200 → 典型 hairpin 大页面卡死，判 `inconclusive`；
  **不要**因此重启 8010、reload Apache 或重建隧道。
- 连续两次 `fail`，或 `inconclusive` 时异地节点也失败 → 才按 §4 处置。

### 3.1 Cloudflare 525/521/522（回源/TLS）只读判据

- `525` = Cloudflare 与源站 TLS 握手失败；`521/522` = 回源连接被拒/超时。先在中转机
  只读核对 `apachectl -S`、`ss -ltnp`、`/etc/apache2/sites-enabled/*` 与 `ports.conf`：
  若 `Listen 443` 存在但没有 `*:443` TLS vhost，443 实际是明文 HTTP（`openssl s_client
  -connect 127.0.0.1:443` 报 wrong version number），CF 回源 443 必得 525；若 TLS vhost
  在 4331 且 433 由 haproxy 按 TLS ClientHello 转 4331，则 CF 回源端口必须指向该 TLS 入口。
- 2026-12-22 现场即为此形状；2026-12-24 复测公网已能回源（未带凭据 401、带 Basic Auth
  200），说明外部回源端口已调整，但 443 明文配置仍在，CF 若切回 443 仍会复发。
- **边界**：Cloudflare 回源端口/规则、Apache vhost、haproxy 都是外部生产配置，需 owner
  窗口修改并 reload；巡检/修复会话只记录只读证据并升级，不在会议中或未授权时改。

## 4. 异常处置（先只读确认，再决定是否动服务）

1. **源站只读三连**（把三条原文都贴进工单，不要只写「公网挂了」）：

```bash
curl -sk -m 8  -o /dev/null -w '%{http_code} %{size_download}B %{time_total}s\n' https://127.0.0.1:8010/api/host/status
curl -sk -m 20 -o /dev/null -w '%{http_code} %{size_download}B %{time_total}s\n' "$KUNYU_PUBLIC_PROBE_URL"
curl -sk -m 20 -o /dev/null -w '%{http_code} %{size_download}B %{time_total}s\n' "$KUNYU_PUBLIC_PROBE_FALLBACK_URL"
```

2. **换异地节点复测**（Uptime Kuma 所在机，或任何不在源站的客户端）同一个公网 URL：
   - 异地非空 2xx → 公网入口对客户可用；结论写 `inconclusive`，不告警，只记录自环样本。
   - 异地也失败 → 才判公网入口故障。
3. 确认故障后，才按现有运维流程看 frp / 中转机 Apache / SSH 隧道 / 路径代理。Cloudflare
   525/521/522 先按 §3.1 只读核对回源端口与 TLS 监听；Apache reload、隧道重建、8010
   重启都需要单独窗口与负责人；会议/演示中不做，也不碰音频链路。
4. 公共结论：源站自环只能说明「自环不可信」或「应用整体挂了」，**不能证明公网入口好坏**。

## 5. hairpin 实测结论（#256）

以下均为**源站机器上**的实测记录（来源：issue #256 的评论；域名/IP 脱敏），不是本轮新跑：

- 2026-12-15 15:52（现网 `5b513b8f`）：

```text
self-loop index.html          → 000 0 B   20.000s   （-m 20 打满，与 60s 0 字节同形）
self-loop minutes.html        → 401 31 B  5.71s
self-loop console-next.html   → 401 31 B  3.52s
```

- 更早记录：`console-next.html` 3/3 `000 60.00s 0B`；10 次 `/kunyu/api/show/state`
  中 3 次 000、1 次 502，成功 3.34–15.48s；同一时刻异地客户端 200 2.0s；LAN 直连 7ms、
  243,896 B。

**结论：不通过。** hairpin 路径对大页面仍 0 字节/打满超时；问题在自环路径，不是公网入口
整体不可用。该形状（公网 000/0 B + 内网 2xx）在探针里判 `inconclusive`、退出 0，
**接入后不会把 hairpin 误报成公网故障**；只有异地把大页面也打不开才是真故障。

本轮**未在 150 复测**（未登录、未改任何音频/服务），因此不提供新样本；timer 安装与首跑
需要 150 窗口。

## 6. 变更与回滚

- 涉及文件：`scripts/public_entry_probe.py`、`deploy/systemd/kunyu-public-entry-check.{service,timer}`、
  `deploy/systemd/public-entry.env.example`、`scripts/install-ops-units.sh`、本文件。
- Linux 只读语法核对：`systemd-analyze verify deploy/systemd/kunyu-public-entry-check.service`。
- 停用：`bash scripts/install-ops-units.sh --disable`。
- 探针只读、不改运行时状态，不需要数据回滚；URL/凭据配错只影响巡检输出。
