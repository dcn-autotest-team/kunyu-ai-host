# 外网路径隔离访问（临时）— 2026-12-05

> 状态：**临时测试入口，不是正式部署**。记录时入口在线；150 重启、隧道或代理退出后失效。
> 目的：让外网通过 `IP:端口/路径` 访问同一套 150 应用，用于克隆音色/页面测试。
> 安全边界：管理页本身没有登录；外网入口只有代理层 HTTP Basic Auth。测试结束必须清理并轮换口令。

## 1. 结论

- **同一份应用、同一个 150 进程、同一份数据**。外网不是第二套部署，只是多一层入口。
- 应用**不自动探测** `/kunyu`。路径前缀、绝对路径重写、Basic Auth 都由外层代理完成。
- 应用只读取两个**可选** meta（代理注入；没有则保持 150 原有行为）：
  - `kunyu-tts-base`：`web/manage.html` 的 `loadConfig()` 用它作为同源 TTS 地址。
  - `kunyu-base-path`：`captureServerOrigin()` 用它拼一键采集脚本的服务地址。
- 直连 150 保持原样：`https://192.168.41.150:8010/...`，无 meta、无 Basic Auth，TTS 仍用 `http://<host>:8002`。
  （150 的 8010 是 HTTPS-only；`http://192.168.41.150:8010` 打不开。）

## 2. 访问链路

```text
外网浏览器
  -> https://218.23.116.223:33829/kunyu/...
  -> frp (yanwh-3)
  -> 192.168.141.87:433 Apache（mp-433 vhost，自签证书）
  -> /kunyu/ ProxyPass -> 127.0.0.1:18090（远端回环，SSH 隧道）
  -> SSH -R 127.0.0.1:18090 -> 127.0.0.1:18081（150 本机路径代理）
  -> /kunyu/*      -> 127.0.0.1:8010（应用）
  -> /kunyu/_tts/* -> 127.0.0.1:8002（TTS）
```

注意：中转机本机 `18081` 已被 docker-proxy 占用，所以远端隧道回环端口用 **18090**，不要用 18081。

## 3. 组件与文件

### 150 本机路径代理

- 仓库版本：`deploy/relay/kunyu_path_proxy.py`（辅助工具，不属于产品运行时）。
- 当前运行实例：`deploy/relay/kunyu_path_proxy.py`，监听 `127.0.0.1:18081`（2026-12-05 已从 `/tmp` 副本切换到仓库版本）。
- 口令：不写入仓库；当前在 `/tmp/kunyu_proxy_creds`（0600）。通过 `KUNYU_PROXY_PASSWORD` 传入，避免出现在进程列表。
- 启动示例：

```bash
KUNYU_PROXY_PASSWORD='<临时口令>' \
python3 deploy/relay/kunyu_path_proxy.py \
  --listen 127.0.0.1:18081 --prefix /kunyu \
  --app 127.0.0.1:8010 --tts 127.0.0.1:8002 \
  --user kunyu
```

代理能力：
- `/kunyu/*` -> 应用（前缀剥离；HTML/JS/CSS 绝对路径重写；应用 JSON/HTML 里的内网绝对 origin 重写为公网 `/kunyu`）。
- `/kunyu/_tts/*` -> TTS 8002（同源，不单独暴露 8002）。
- WebSocket：`/kunyu/api/asr`、`/kunyu/api/host/audio` 原样隧道到 8010（Apache 侧 `ws://`，代理侧对 8010 走 TLS）。
- 注入 `<meta name="kunyu-base-path" content="/kunyu">` 与 `<meta name="kunyu-tts-base" content="/kunyu/_tts">`。
- 路径重写特殊处理：`/tts/`、`/event/` 使用 `(?<!kunyu)(?<!api)`，避免把 `/api/tts/...`、`/api/event/...` 二次改写成 `/kunyu/api/kunyu/...`。
- 安全/缓存：Location 绝对跳转改写为相对路径（不带 userinfo/口令）；代理日志只记 path 不记 query；路径穿越拦截；HTML/JS/应用 JSON 返回 `Cache-Control: no-store`。

### SSH 反向隧道

- 150 -> `root@192.168.141.87`，使用用户提供的 key：`/root/.ssh/kunyu_141_87_user`。
- 命令：

```bash
ssh -N -T -o BatchMode=yes -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=20 -o ServerAliveCountMax=3 -o IdentitiesOnly=yes \
  -i /root/.ssh/kunyu_141_87_user \
  -R 127.0.0.1:18090:127.0.0.1:18081 \
  root@192.168.141.87
```

- 远端检查：`ss -lntp | grep :18090` 应显示 sshd。

### 中转机 Apache

文件：`/etc/apache2/sites-available/mp-433.conf`。

新增内容（临时）：

```apache
# WebSocket（放在已有 RewriteEngine On 之后）
RewriteCond %{HTTP:Upgrade} =websocket [NC]
RewriteRule ^/kunyu/(.*)$ ws://127.0.0.1:18090/kunyu/$1 [P,L]

# HTTP 路径
ProxyPass        /kunyu/ http://127.0.0.1:18090/kunyu/ retry=0
ProxyPassReverse /kunyu/ http://127.0.0.1:18090/kunyu/

# 精确路径跳转
RedirectMatch 302 ^/kunyu$ /kunyu/
```

- 公网映射来自配置注释：`218.23.116.223:33829 --(frp yanwh-3)--> 本机 192.168.141.87:433`。
- 语法检查/热加载：`apache2ctl configtest && systemctl reload apache2`。
- 清理用的“干净备份”（加 kunyu 之前）：
  - `/root/mp-433.conf.bak-20261205-215854`
  - 之后的 `bak-ws-*`、`bak-exact-*` 都包含临时改动。
  - **若其他人在此之后也改过该文件，不要整文件恢复；只删除 `kunyu` 三处 block 后 configtest/reload。**

## 4. 应用侧兼容钩子

`web/manage.html` 只有两处小改动，均为“有 meta 才生效”：

1. `loadConfig()` 优先级：
   `?tts=` 查询参数 > `kunyu-tts-base` meta > `localStorage` > 默认 `http://<host>:8002`
   - 因此外网不带 `?tts=`、甚至浏览器存过错误的公网 8002，也会用 `/kunyu/_tts`。
   - 直连 150 没有 meta，行为不变。
2. `captureServerOrigin()`：
   - 有 `kunyu-base-path` 时返回 `location.origin + base`，保证一键采集脚本回调带 `/kunyu`；
   - 没有时保持 `location.origin`。

> 这两处改动必须保留在提交里。若未来 `sync-150.sh` 用不含这两个钩子的版本覆盖，外网无 `?tts=` 的页面会回退到 8002（带 `?tts=` 仍可用）。

## 5. 访问方式

```text
https://218.23.116.223:33829/kunyu/manage.html#tts
https://218.23.116.223:33829/kunyu/index.html
https://218.23.116.223:33829/kunyu/host.html
```

- HTTP Basic Auth：用户名 `kunyu`；口令不写入本文档，见 `/tmp/kunyu_proxy_creds`（0600）。
- 自签证书，浏览器首次需信任。
- 管理页 TTS 地址应为 `/kunyu/_tts`；不要改成 `http://218.23.116.223:8002`（8002 未对外）。
- 不带 `?tts=` 也可以；代理注入的 meta 会兜底。

## 6. 验证记录（2026-12-05）

- 页面逐个打开：`index / host / manage / docs / virtualcam / voice_ab / 英文页 / legacy`，均 200；除下列应用侧 404 外无 404/JS 报错。
- 管理页四 Tab（形象/TTS/管理后台/设置）无报错；TTS 音色库正常。
- 公网真实 TTS 自测：上传 `zz_proxy_selftest_*` -> 列表可见 -> 删除成功 -> 列表确认清除。
- ASR multipart 通过公网成功（`/kunyu/api/tts/transcribe` -> `code:0`）。
- 浏览器 WebSocket `/kunyu/api/asr` 实测 `OPEN`；`/kunyu/api/tts/ab`、`/kunyu/api/event/pack` 路由返回正确 JSON（不再双前缀 404）。
- 直连 150 回归：`https://192.168.41.150:8010/manage.html#tts` 正常，TTS 仍为 `http://192.168.41.150:8002`。

### 6.1 访问速度优化（2026-12-06）

外网页面慢的主因在 150 的路径代理 `deploy/relay/kunyu_path_proxy.py`，不是隧道 RTT：

- 旧实现逐 token `re.sub`，`manage.html`（498KB）单次重写约 254ms；实测外网 TTFB 330ms，其中约 250ms 是代理 CPU。
- 文本响应强制 `Cache-Control: no-store`，每次刷新全量重传；gzip 只在 Apache 端做，150 → 中转机隧道仍传未压缩正文。
- 非文本响应 `resp.read()` 全量缓冲后才转发（29MB ONNX / 11MB wasm 会整块进内存）。

已在 150 换成 1.1 版（仅 `deploy/relay/kunyu_path_proxy.py`，不属于产品运行时）：

1. 重写改为两次单遍正则（origin + 路径 token），`manage.html` 重写 242ms → 44ms；同时修正旧版多遍重写把 `/assets/vendor/...`、`/tts/index-en.html` 重复加前缀为 `/kunyu/assets/kunyu/...` 的问题。
2. 代理内先 gzip 再进隧道（`manage.html` 498KB → 95KB），Apache 检测到已有 `Content-Encoding` 直接透传。
3. 重写结果按上游内容 sha1 缓存；返回弱 `ETag` + `Cache-Control: no-cache`，刷新命中 `If-None-Match` 返回 304（不再重传 95KB）。
4. 二进制 / TTS 音频改为流式转发；上游 HTTP(S) 连接线程内 keep-alive。

实测（150 → 公网入口，`curl --compressed`）：

| 请求 | 旧 | 新（冷 / 热） |
|---|---|---|
| `manage.html` TTFB | 330ms | 195ms / 98ms |
| `manage.html` 总耗时 | 547ms | 278ms / 151ms |
| `manage.html` 传输量 | 498KB | 95KB（gzip） |
| `voiceprint.js` | 257ms TTFB | 5ms 本机 / 命中后 304 |
| 11MB wasm TTFB | 86ms（全量缓冲） | 3.6ms（流式） |
| TTS 合成 2 字 | 735ms | 735ms（模型耗时，代理无损） |
| WebSocket `/api/asr` | 101 | 101 |

剩余下限：公网 RTT 约 90ms（150→141.87 RTT 20.7ms + frp/公网）、TTS 合成本身 0.7–2s、29MB ONNX 首次下载约 3.5s（受隧道带宽限制）。可选下一步：中转机 Apache 启用 HTTP/2（当前只有 HTTP/1.1，`mp-433` 是共享 vhost，需另行确认）。

代理改动后必须手动重启（当前无 systemd 守护）：

```bash
pkill -f 'kunyu_path_proxy.py'
cd /root/kunyu-app
KUNYU_PROXY_PASSWORD='<当前口令>' \
  nohup python3 deploy/relay/kunyu_path_proxy.py \
    --listen 127.0.0.1:18081 --prefix /kunyu \
    --app 127.0.0.1:8010 --tts 127.0.0.1:8002 --user kunyu \
    >> /tmp/kunyu_proxy.log 2>&1 &
```

注意：
- `/tmp/kunyu_proxy_creds` 是两行文本：`user=kunyu` / `password=<口令>`；填认证框时只取 `password=` 后面的值。2026-12-06 有过一次整行复制（33 字符）导致 401；代理 1.1 已兼容整行粘贴与首尾空白。
- 2026-12-06 16:29 起 Basic Auth realm 改为 `kunyu-20261206`，用于让浏览器丢弃旧 realm 下缓存的错误凭据；口令本身未变。
- 若从 Windows 源仓库跑 `sync-150.sh`，会用旧版覆盖并回退到 254ms；需要把该文件同步回源仓库后再发布。
- 缓存/ETag 在代理进程内，重启后首次请求为冷请求（约 44ms 重写 + gzip），随后命中。

## 7. 已知限制

- 主持页 baseline 模式请求 `/api/host/voiceprints`、`/api/host/speaker-labels`，**在 8010 本机也直接 404**；这是应用缺接口，不是路径代理问题。
- “一键采集”下载的 Windows 脚本不带 Basic Auth，经公网代理会 401；需要时另加临时 token/凭据。
- 外网 WebRTC 是否可连取决于网络/TURN。一次实测 index 画面可连；host 页面不保证。
  2026-12-07：已在 87 部署 TURN/TCP 并由 150 路径代理注入页面；tailnet 路径已验证，
  公网 TCP 33830 仍待 FRP/NAT 映射，详见 `TURN-TCP-20261207.md`。
- 外网与 150 直连共享同一套数据/音色库/单会话闸门；外网创建的测试音色会出现在 150 音色库，测完删除。
- 入口只在隧道 + 代理 + Apache 三样同时在线时可用；150 重启会断开。

## 8. 清理步骤（测试结束）

1. 停 SSH 隧道（150）：
   ```bash
   pkill -f 'R 127.0.0.1:18090:127.0.0.1:18081'
   ```
2. 停 150 路径代理：
   ```bash
   pkill -f 'kunyu_path_proxy.py'
   ```
3. 中转机：从 `mp-433.conf` 删除 kunyu 的 WebSocket 规则、`ProxyPass /kunyu/`、`RedirectMatch ^/kunyu$` 三处，然后：
   ```bash
   apache2ctl configtest && systemctl reload apache2
   ```
   或在确认无他人改动时恢复干净备份 `/root/mp-433.conf.bak-20261205-215854`。
4. 验证原有公网入口未受影响（例如 `https://218.23.116.223:33829/app/login.html`）。
5. 删除 `/tmp/kunyu_proxy_creds`、`/tmp/kunyu_proxy.log`、`/tmp/kunyu_tunnel.log`、`/tmp/mp-433.*`；轮换已暴露过的一次性 Basic Auth 口令。
6. 用户提供的 `/root/.ssh/kunyu_141_87_user` 不要擅自删除；由用户决定是否保留。我们生成的 `kunyu_tunnel_ed25519` 未被授权，可删除。

## 9. 长期化建议（如要保留外网入口）

1. 把 `deploy/relay/kunyu_path_proxy.py` 从 `/tmp` 迁到 systemd（口令放 `EnvironmentFile`，0600），SSH 隧道用 systemd/autossh 守护。
2. Apache `/kunyu/` 配置纳入正式 vhost 管理；加来源 IP 白名单或 SSO，不要只靠 Basic Auth。
3. 使用受信任证书/域名（或 Cloudflare Tunnel 等）替代自签证书；麦克风录制需要受信任的安全上下文。
4. 优先考虑应用原生 base-path 支持，替代代理式绝对路径重写；至少要把 `manage.html` 的两个 meta 钩子提交并纳入同步。
5. 保持 8002 只在本机/同源代理内，不直接映射公网。
