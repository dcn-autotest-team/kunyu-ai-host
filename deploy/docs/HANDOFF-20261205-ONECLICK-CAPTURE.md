# 外挂采集“一键 / 无感”链路交接（2026-12-05）

> 归档时间：2026-12-05 03:50 UTC（Asia/Shanghai 11:50）。范围：设置页一键下载、外挂采集器 WebSocket、自动开页/开画面/开始会议、开机自启。
> 入口仍是 `AGENTS.md`；踩坑细节见 `PITFALLS.md` 的 P16–P19。
> 本文是本次会话的权威记录。`EXPERIENCE-HANDOFF-20261205.md` 里采集包 hash、以及“服务端 fatal 拒绝后停止重连”的描述是 03:47 的旧版本，已由本文 P17–P19 的改动取代。

## 0. 一句话结论

外挂采集链路从“要先开对页面、按顺序点开始、再点采集”改成：

**双击一次 `.cmd` → 自动下载/解压 → 独立 Edge/Chrome 演示配置自动开页 → 自动打开画面 → 自动开始会议 → 采集器自动连接。**

现场 0 点击；可选安装开机自启后，登录 Windows 即自动开会。

## 1. 本会话解决的问题

| 用户现象 | 根因 | 处理 |
|---|---|---|
| 设置页「一键下载并启动」在 Windows PowerShell 报 `基础连接已经关闭: 发送时发生错误` | 一键脚本写死测试端口 **8015**，而不是生产 8010；脚本也没有代理/证书兜底 | 脚本改为跟随当前页面 origin；下载优先 `curl.exe -k --noproxy "*"`，PowerShell 回退补 TLS1.2/证书放行/清代理 |
| 采集器显示 `重连中（5 次）· 已送 0 帧`，会议其实没开始 | 服务端先发 `{"code":-1,"msg":"当前会议不是…采集模式"}` 再立即关闭；采集器队列里已有 loopback PCM，发送线程先撞上关闭，拒绝原因还没被读取线程解析 | `capture_app.py::_run` 在发送循环 `finally` 等待读取线程收尾（≤1s）并复查拒绝消息；本地 20/20 复现、修复后 0/20 |
| 会议开始后采集器不自动恢复 | 旧逻辑把服务端拒绝当“致命”并停止 | 改为“等待会议开始（自动连接）”，每 2s 重试，会议一开始自动接上 |
| 双击两次启动两个采集器会互踢 | 服务端 4001 关闭旧连接，旧实例当成普通断线又抢回来 | 识别 4001 为“本实例已被另一个采集器接管”，旧实例退出 |
| 浏览器首次打开页面会弹自签证书、自动播放被拦 | Chromium 的安全策略 | 独立演示浏览器配置：`--ignore-certificate-errors` + `--autoplay-policy=no-user-gesture-required`，只作用于该配置 |
| 现场还要点「开始听会」 | 页面没有无人值守模式 | `host.html` 新增 `oneclick=1` / `autostart=1`：自动开画面并在 `connect()` 成功后自动 `startLoopback()` |

## 2. 最终现场流程

### 2.1 推荐：双击一次

1. 设置页点「一键下载并启动」→ 得到 `kunyu-capture-oneclick.cmd`。
2. 双击脚本：下载 zip 到 `%TEMP%`，解压并启动 `start-demo.cmd`。
3. `start-demo.cmd`：
   - 自动打开 `https://<服务器>:8010/host.html?capture=app&oneclick=1&autostart=1`；
   - 优先用 Edge/Chrome 的独立演示配置（`%LOCALAPPDATA%\kunyu-demo-browser`）启动，带自动播放/证书放行/最大化；
   - 给采集器传 `--autostart`。
4. 页面自动打开画面并自动开始会议；采集器自动开始采集，会议没起来时显示“等待会议开始（自动连接）”。
5. 默认浏览器没有 Edge/Chrome 时退回默认浏览器；若声音被拦，点一次「开启声音」。

### 2.2 可选：登录即开会

1. 把 zip 解压到固定目录（如 `C:\kunyu-capture`），先手动跑通一次。
2. 双击 `安装开机自启.cmd`：在 Startup 和桌面创建「鲲语会议演示」快捷方式。
3. 以后登录该 Windows 用户后全自动开始。
4. 取消：删除对应快捷方式（`Win+R` → `shell:startup`）。
5. 真正“上电即开会”还需 Windows 自动登录，属于操作系统层。

### 2.3 手动回退

- `start.cmd`：只启采集器，手动选设备/阈值，再点「开始采集」。
- 浏览器手动打开 `https://<服务器>:8010/host.html?capture=app`，点「打开画面」→「开始听会」。
- 顺序反了也没关系：采集器会等待自动重连。

## 3. 改动清单

| 文件 | 改动 |
|---|---|
| `web/manage.html` | 一键按钮改为 `downloadCaptureOneClick()`：拉取脚本模板并注入 `location.origin`；zip 下载 `?v=11`，模板 `?v=7` |
| `web/assets/downloads/kunyu-capture-oneclick.cmd` | 默认 8010；zip 地址由 `KUNYU_CAPTURE_SERVER` 推导；curl 优先、PowerShell 回退；失败提示代理/网络排查 |
| `web/assets/downloads/kunyu-capture-app-20261204.zip` | 重建；当前 sha256 `8280ee95…255566` |
| `scripts/build_capture_zip.py`（新增） | 固定时间戳、显式文件白名单、可复现构建；`--check` 校验 |
| `capture_app/start.cmd` | 默认服务地址 8015 → 8010 |
| `capture_app/start-demo.cmd`（新增） | 自动开页 + `--autostart`；Edge/Chrome 演示配置；无浏览器时回退 |
| `capture_app/安装开机自启.cmd`（新增） | Startup + 桌面快捷方式（可选） |
| `capture_app/capture_app.py` | `--autostart`；拒绝等待重连；拒绝消息竞态修复；4001 接管退出 |
| `capture_app/README.md` | 一键/无感/开机自启/`--autostart` 说明；默认端口改 8010 |
| `capture_app/requirements.txt`（新增源文件） | 与 zip 内依赖清单一致，便于重建 |
| `web/host.html` | `oneclick=1` 自动开画面；`autostart=1` 自动开始会议；开始成功后补一次音频播放 |
| `tests/test_capture_app_ws_reject.py` | 覆盖“拒绝后自动恢复”“4001 接管退出” |
| `tests/test_capture_app_server.py` | 增加 `--autostart` 解析、oneclick/autostart 静态断言 |
| `tests/test_manage_settings_ui.py` | 覆盖 origin 注入、禁止出现 `:8015`、更新 zip sha256 |
| `utils/trace.py` | 修复并发会话在 03:38 引入的 `global` 位置 SyntaxError；未改逻辑 |
| `deploy/docs/PITFALLS.md` | 新增 P16–P19，记录根因、证据、回滚 |

## 4. 版本与当前状态

| 项 | 值 |
|---|---|
| zip | `kunyu-capture-app-20261204.zip`，33,032 bytes |
| zip sha256 | `8280ee952650bd1877ddeca8930c992b9d73d6a6a0522941068277d460255566` |
| 一键脚本 | `/assets/downloads/kunyu-capture-oneclick.cmd?v=7` |
| zip 下载 | `/assets/downloads/kunyu-capture-app-20261204.zip?v=11` |
| 8010 状态（03:49 UTC） | `running=false`，`capture=app`，`error=null`；上一场已正常结束 |
| 最近纪要 | `meeting_host/minutes/20261205-113911-198115.md` |
| 根 / `web/VERSION` | 均为 `620b943bae…-prefetch`（另一个会话 03:15 已对齐） |
| 服务重启 | **本次没有重启**；全部为静态资源/采集器包变更 |

构建/校验：

```bash
python3 -I scripts/build_capture_zip.py          # 重建
python3 -I scripts/build_capture_zip.py --check  # 不一致退出 1
```

## 5. 验证证据

- `tests.test_capture_app_ws_reject`：2/2（拒绝后自动恢复、4001 接管退出）
- `tests.test_capture_app_server`：30/30（含 oneclick/autostart 静态断言、`--autostart` 解析）
- `tests.test_manage_settings_ui`：8/8（origin 注入、zip hash）
- `tests.test_settings_features`：5/5（另一会话已修复 `web/VERSION`）
- `host.html` / `manage.html` 内联 JS `node --check` 通过
- 8010 实际下载 zip 与声明 sha256 一致
- 运行日志：`[HOST] app audio capture connected`，随后会议正常结束并写纪要
  - 说明采集器→服务端音频链路已打通；完整的 v11 Windows“双击到自动开始”仍需现场按 2.1 走一遍确认

## 6. 部署 / 回滚

### 部署

- 150 工作树：`/root/kunyu-app`（**不是 git 仓库**）。
- 本次没有重启 `kunyu-app`；静态文件由 aiohttp `add_static('/')` 直接读盘。
- 采集器新包要用户重新下载才会生效（旧解压副本仍在跑旧代码）。

### 回滚

1. 代码/静态文件：从 `/root/kunyu-backups/kunyu-demo-snapshot-20261204-1612.tar.gz` 取回对应文件；或还原到本文改动前的版本。
2. 浏览器：删除 `%LOCALAPPDATA%\kunyu-demo-browser`，下次会重新创建演示配置。
3. 开机自启：删除 Startup/桌面「鲲语会议演示」快捷方式。
4. 采集器：关掉窗口，重新解压旧 zip 后运行 `start-demo.cmd`。

## 7. 未闭环 / 风险

1. **回源 git 是硬要求**：这些改动只在 150 工作树，下次 `scripts/sync-150.sh` 会覆盖。需要把上述文件同步回 `D:\agent\kunyu-ai-host` 并提交。
2. **8015 测试实例仍在监听**（历史遗留，决策要求只留 8010）；未擅自停，需人工确认后回收。
3. **并发写入**：本会话期间另一个会话改过 `utils/trace.py`（03:38 引入 SyntaxError，已修复）和 `web/VERSION`（03:15 对齐）、`EXPERIENCE-HANDOFF-20261205.md`（03:47 写入了旧的采集包 hash 和“拒绝后停止重连”）。后续改动前先确认没有其他写入者。
4. **`--ignore-certificate-errors` 只用于独立演示 profile**，不要加到日常浏览器；它会让该 profile 忽略所有证书错误。
5. 首次运行仍需安装 Python 依赖；无麦克风时只能“仅系统回放”，语音打断不可用。
6. 现场“无人值守”依赖：Edge/Chrome 存在、Python 依赖可安装、Windows 用户已登录；上电即开还需自动登录。
7. 自动开始依赖议程非空：若用户把议程标题删空，`startLoopback()` 会提示失败，需在页面补一条议程后重试。

## 8. 接手命令

```bash
# 当前会议状态
curl -k -sS https://192.168.41.150:8010/api/host/status

# zip 是否与声明一致
curl -k -sS 'https://192.168.41.150:8010/assets/downloads/kunyu-capture-app-20261204.zip?v=11' | sha256sum
# 期望 8280ee952650bd1877ddeca8930c992b9d73d6a6a0522941068277d460255566

# 回归
cd /root/kunyu-app
venv/bin/python -m unittest tests.test_capture_app_ws_reject tests.test_capture_app_server tests.test_manage_settings_ui tests.test_settings_features -v
python3 -I scripts/build_capture_zip.py --check

# 服务与版本
ssh kuntai 'systemctl is-active kunyu-app; cat /root/kunyu-app/VERSION'
```

## Appendix A. 关键协议与常量

- 采集 WS：`wss://<host>:8010/api/host/audio?source=app`
- 采集页面：`/host.html?capture=app&oneclick=1&autostart=1`
- 一键脚本环境变量：`KUNYU_CAPTURE_SERVER`（设置页注入 `location.origin`）
- 采集器自动启动：`--autostart`
- 服务端拒绝：WS 文本 `{"code":-1,"msg":"…"}`；接管：close code `4001`
- 演示浏览器：`--user-data-dir=%LOCALAPPDATA%\kunyu-demo-browser --ignore-certificate-errors --autoplay-policy=no-user-gesture-required --start-maximized`
- 打包白名单：`CHECKLIST.txt`、`README.md`、`__init__.py`、`aec.py`、`capture_app.py`、`requirements.txt`、`start-cli.cmd`、`start-demo.cmd`、`start.cmd`、`诊断.cmd`、`安装开机自启.cmd`

## Appendix B. 用户原始报错

```text
Invoke-WebRequest : 基础连接已经关闭: 发送时发生错误。
+ CategoryInfo : InvalidOperation: (System.Net.HttpWebRequest:HttpWebRequest) [Invoke-WebRequest], WebException
```

采集器状态：

```text
服务：wss://192.168.41.150:8010/api/host/audio?source=app · 重连中（5 次）· 已送 0 帧
未检测到麦克风：自动切换为“仅系统回放”，语音打断不可用。
```

WS 探针返回：

```json
{"code": -1, "msg": "当前会议不是浏览器/外挂采集模式"}
```

实际状态：`running=false, capture=server`（会议未开始），说明是“先开采集器、未开始听会”的顺序问题。
