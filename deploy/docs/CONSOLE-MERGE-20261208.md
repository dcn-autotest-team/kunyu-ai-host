# 8010 编导台 S1/Resilience 合并加载记录（2026-12-08 02:03 UTC）

## 事实

- 8010 的 `web/console.html`、`web/assets/console.css`、`web/assets/console.js` 已是 S1/Resilience 最新工作树版本，不是 v2 卡片版本。
- `kunyu-app.service` 于 **02:04:13 UTC** 重启，加载了最新 `server/show_state.py`、`server/show_routes.py`；重启瞬间舞台页 WS 断开，随后由投屏页自动重连，数字人恢复 connected。
- 重启后实际状态：`stage.online=true`、`stage.connected=true`、`stage.stale=false`、`avatar.conn=connected`、`preflight=GO`、无会议；现场编导租约由页面自动接回，未被部署脚本抢占。
- 最新后端已在日志中出现 owner 保护：旧的无 owner 舞台页在线时，新 owner 页面被 `legacy incumbent online` 拒绝，避免新开的 index.html 把会场大屏踢掉。

## 门禁与验证（针对重启后的精确文件）

- `tests/baseline/gates/CONSOLE-MERGED-LIVE-20261208.GATE.md`：**26 PASS / 0 FAIL / 3 SKIP**。
- 门禁记录的 source sha256 与当前文件全部 MATCH（`show_state.py`、`show_routes.py`、`console.html`、`console.js`、`console.css`、`show-agent.js`）。
- 单测：`test_show_state` 28、`test_show_routes` 25、`test_control_routes` 11，全部 OK。
- 现网浏览器加载 `/console.html`：无 pageerror；接管/设置/舞台在线读取正常；未在测试中抢占现场控制权。
- 3 个 SKIP 仍为真实音视频、90 分钟彩排、TTS/render 硬件延迟。

## 备份

- `/root/kunyu-backups/console-merge-20261208-020353/`
- 含重启前当前文件和 `hashes.txt`。这次操作只重启进程加载已有文件，没有覆盖新的 S1/Resilience 文件。

## 注意

- 当前源码仍大量处于未提交状态；后续 `sync-150.sh` 从旧提交同步会覆盖这些文件。合入主仓前不要执行自动同步。
- 源码有其他并发写入者；本记录只对应 `CONSOLE-MERGED-LIVE-20261208` 门禁快照。之后任何前端/后端文件再变，都必须重新跑门禁。
