# 重启权收敛：单一闸门 + 队列（#190）

24 小时内 8010 被 Deactivated/Started 19 次，根因是三条定时任务各自重启、且
“空闲”判据不一致：`git_sync.blocker()` 认“舞台页可见 / 数字人已连接”为忙，
branch-watch 少了这两项，于是观众正在看舞台时也重启。本改动把判据和重启动作
收敛到 `scripts/restart_gate.py`。

## 单一判据

`busy_reason()` 依次检查（任一命中即延后）：

1. `/api/host/status` 不可达或格式不对；
2. `running`（会议运行中）；
3. brain `discussing` / `closing`；
4. `/api/show/state` 的 `meeting.running`；
5. 舞台页 `viewport.visible`；
6. 舞台 `online` 且 `avatar.conn == "connected"`；
7. 三道门禁（`optimization_gate.py` / `agent_text_gate.py` /
   `stage_acceptance_gate.py`）在跑。

`scripts/git_sync.py` 的 `blocker()` 现在只是这个函数的薄包装；branch-watch、
后续任何驱动都必须用它。

## 队列与闸门

- `scripts/branch_watch.py`：只扫远端分支，新分支写一条请求到
  `/var/lib/kunyu-restart/queue/`，**不再自己 `systemctl restart`**。
- `scripts/git_sync.py`：持有 `kunyu-git-sync.timer` 的 tick 就是闸门；无新提交时
  调用 `restart_gate.consume()`，空闲且距上次重启 ≥ `KUNYU_RESTART_MIN_INTERVAL_SEC`
  （默认 1800s）才消费一条。有新提交时走原部署/回滚逻辑，成功后清空队列。
- 每次重启（部署、回滚、队列）都追加 `/root/kunyu-release/restarts.jsonl`
  （时间/来源/原因/结果/head）；`--report` 统计 24h 次数与失败。

```bash
python3 -I scripts/restart_gate.py --busy              # 当前判据（只读）
python3 -I scripts/restart_gate.py --pending --json   # 队列
python3 -I scripts/restart_gate.py --report --hours 24 --threshold 10
```

退出码：`--busy` 空闲 0 / 忙 3；`--report` 超过阈值 1。可直接接监控/日报。

## 150 安装与核对（不重启 8010）

```bash
# 只读：确认旧 branch-watch 的执行入口
systemctl cat kunyu-branch-watch.service 2>/dev/null || true
systemctl list-timers kunyu-branch-watch.timer kunyu-git-sync.timer
cat /var/lib/kunyu-git-sync/last.json 2>/dev/null

# 安装新单元（同一 timer 名，ExecStart 指向新脚本；只排队不重启）
bash /root/kunyu-app/scripts/install-ops-units.sh --dry-run
bash /root/kunyu-app/scripts/install-ops-units.sh
systemctl show kunyu-branch-watch.service -p ExecStart
journalctl -u kunyu-branch-watch.service -n 20

# 队列与计数
ls -l /var/lib/kunyu-restart/queue/
python3 -I /root/kunyu-app/scripts/restart_gate.py --busy
python3 -I /root/kunyu-app/scripts/restart_gate.py --report --hours 24
```

验收：branch-watch 一轮日志只有 `{"new": [...], "queued": [...]}`，**没有**
`systemctl restart`；舞台页可见时 `--busy` 返回 `stage page visible`；队列在
舞台不可见后的下一个 git-sync tick 被消费并写 `last.json result=restarted`。

## 风险与回滚

- 行为变化：新分支不再“立即重启”，而是等下一个空闲窗口；分支本身已推送到
  远端，不影响调试。默认队列为空，12/28 演示可用性不变。
- 频率：`KUNYU_RESTART_MIN_INTERVAL_SEC` 默认 30 分钟；紧急发布仍可用
  `git_sync.py --force`（HOLD 仍生效）。
- 回滚：`bash scripts/install-ops-units.sh --disable` 停用新 branch-watch timer；
  恢复旧 timer 的旧 unit 文件即可。`restarts.jsonl` 只追加，可直接保留。
- 发布代理仍是独立重启者（夜间发布），但同样受会议判据与
  `/root/kunyu-release/lock` 保护；本次只统一了它的重启记录（`source=release-agent`）。
