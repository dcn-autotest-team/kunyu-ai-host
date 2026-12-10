# 发布代理（每 10 分钟扫描 + 夜间自动发布）— 2026-12-07

> 入口：`scripts/release_agent.py`；systemd 单元：`deploy/systemd/kunyu-release-agent.{service,timer}`；
> 安装：`bash scripts/install-release-agent.sh`。状态/报告/证据都在 `/root/kunyu-release/`，
> 不写生产工作区（除最终发布的 release 提交）。

## 1. 它做什么

timer 每 10 分钟（`OnUnitInactiveSec=10min`，首次在 timer 启动 2 分钟后由
`OnActiveSec=2min` 触发）拉起一次 `run`，单次运行按顺序：

1. **前置检查**（任一不满足就只写报告并退出）
   - `HOLD` 文件存在 → 暂停；
   - 已有 `optimization_gate` / `run_host_scenario` / `show_control_gate` 在跑 → 跳过，
     不污染别人的性能测量；
   - `8010 /api/host/status` 不可达，或 `running/meeting_id/discussing/closing` → 跳过；
   - 生产工作区 `git status` 不干净 → 跳过（用户 2026-12-07 选定：有未提交任务不发布）。
2. **扫描队列**
   - 远端 `pr/*` 分支（GitHub `backup` remote，SSH）；
   - 本地已提交但未合入 `main` 的分支；
   - 黑名单：`main`、`release-*`、`deploy-*`、`pre-merge-*`、`sync-150-main`、
     `product/v1-hardening`、`wip-*`、`backup-*`（可用 `KUNYU_RELEASE_BRANCH_BLACKLIST`
     追加，逗号分隔，支持 `*`）。
3. **逐个合并 + 门禁**（在隔离克隆 `/root/kunyu-release/integration` 里做）
   - `git merge --no-ff <sha>`；冲突 → `reset --hard` 回退并记 blocked；
   - 跑该 PR 的门禁，见 §3；通过 → 把门禁证据 `git commit --amend` 进这个 merge
     提交（一个 PR 一个提交，可单独 `git revert`）；
   - 失败 → `reset --hard` 回退，记 blocked；同一分支 head 不变则不再重试，
     变了会自动重试。
4. **发布**（仅当：进入夜间窗口 `22:00 Asia/Shanghai`、当天没发过、队列为空、
   主分支静默 ≥45 分钟、工作区干净、无会议）见 §4。

> 合并与门禁全部发生在隔离克隆里，生产 `main` 工作区不受影响；只有发布那一刻
> 才 `git merge --ff-only` 到生产。这样白天合并不会提前改掉线上静态页面。

## 2. PR 队列约定

- 远端：把分支推到 GitHub 并命名 `pr/<topic>`，例如 `pr/console-s1`。
- 本地：在 `/root/kunyu-app` 里提交到 `feature/*`、`fix/*`、`chore/*` 即可。
- **被其它 worktree checkout 的本地分支默认不入队**（视为别人正在干活，不是已提交
  的 PR）；`KUNYU_RELEASE_SKIP_ACTIVE_WORKTREES=0` 可关掉这条保护。
- 不希望被自动合并的分支，用上面的黑名单或 `HOLD` 文件挡住。

## 3. 门禁矩阵

| 级别 | 触发 | 跑什么 |
|---|---|---|
| fast（每个 PR） | 改动不碰受管面 | `--dry-run`、`--unit-only`（约 45s）；全量 `unittest discover` 默认不跑（仅 release 或显式 `KUNYU_RELEASE_PR_FULL_UNIT=1`） |
| managed（每个 PR） | 改动命中 `host/`、`tts/`、`avatars/`、`server/host_routes.py`、`server/routes.py`、`server/show*`、`llm.py`、`app.py`、`config.py`、`deploy/docker/`、`deploy/tts/`、`tests/baseline/` 等 | fast + `--components asr,tts,llm,render` + E2E-A + E2E-B |
| release（发布前） | 夜间窗口 | 五道门（dry-run / unit-only / components / E2E-A / E2E-B）+ 全量单测 + `speech_gate.py` + `show_control_gate.py` + `playback_audit/audit_ui.py` + `tests.test_manage_settings_ui` |

E2E 使用隔离实例：从集成分支起一个 8020 实例（`app.py --listenport 8020`），
缓存用 `meeting_host/cache` 的硬链接副本，不动生产缓存；E2E-B 在副本里删掉
含 `联调验收定在周三` 的 clip 后重启实例再跑。缓存里没有当前 `config.yaml`
的 avatar clip 时直接 FAIL（需先 `prebuild-cache`），不伪造 PASS。

全量单测先跑一次 `unittest discover`；如果失败，把失败模块逐个在独立进程里重跑
（`KUNYU_RELEASE_UNITTEST_RETRIES=2` 次）。高负载下 `test_remote_m150` 这类线程/
时延用例会被别的模块的全局状态或负载带崩，独立重跑能区分“顺序抖动”与“真回归”：
只有独立重跑仍失败才判 FAIL，报告里写明 full-run 与 isolated rerun 的差异。

## 4. 发布动作（全部成功后）

1. `git fetch /root/kunyu-release/integration release/integration` → 生产 `main`
   `git merge --ff-only`；
2. 把门禁证据从 `/root/kunyu-release/gates/<run>/` 复制到 `tests/baseline/gates/`；
3. 生成 `deploy/docs/RELEASE-<ver>-<YYYYMMDD>.md`，写 `web/VERSION` 与部署本地 `VERSION`；
4. 一个 release 提交 `chore(release): vX.Y.Z` + annotated tag；
5. `systemctl restart kunyu-app`，轮询 `https://127.0.0.1:8010/api/host/status` 直到 `code=0`；
6. 健康后再 `git push backup main` + 推送 tag（推失败只告警，不回滚已健康的部署）。

版本号按 conventional commits 自动判断：有 `feat` → minor，`!`/`BREAKING CHANGE` →
major，其余 → patch；上一个 tag 取自 `git describe --tags --abbrev=0`。

健康检查失败 → `git reset --hard <发布前提交>`、删 tag、重启并再次健康检查（fail-closed）。

## 5. 配置项（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `KUNYU_RELEASE_STATE_DIR` | `/root/kunyu-release` | 状态/克隆/报告/日志目录 |
| `KUNYU_RELEASE_TZ` | `Asia/Shanghai` | 窗口时区 |
| `KUNYU_RELEASE_WINDOW_START` | `22:00` | 夜间窗口起点 |
| `KUNYU_RELEASE_QUIET_MIN` | `45` | 主分支静默分钟数 |
| `KUNYU_RELEASE_BASELINE` | `tests/baseline/20261206_m01` | 基线目录 |
| `KUNYU_RELEASE_E2E_PORT` | `8020` | 隔离 E2E 实例端口 |
| `KUNYU_RELEASE_E2E_MISS_TEXT` | `联调验收定在周三` | E2E-B 要删的缓存 clip 文本 |
| `KUNYU_RELEASE_SKIP_E2E` | `0` | 维护时置 1（SKIP 会写进报告，不伪造 PASS） |
| `KUNYU_RELEASE_PR_FULL_UNIT` | `0` | 每个 PR 是否跑全量单测；默认关，发布前 `release_verify` 仍会跑一次全量 |
| `KUNYU_RELEASE_UNITTEST_RETRIES` | `2` | 失败模块独立重跑的次数 |
| `KUNYU_RELEASE_BRANCH_BLACKLIST` | 空 | 追加黑名单（逗号分隔） |
| `KUNYU_RELEASE_SKIP_ACTIVE_WORKTREES` | `1` | 跳过其它 worktree checkout 的分支 |
| `KUNYU_RELEASE_SERVICE` | `kunyu-app` | 重启的 systemd 服务 |

`safe` 命令：

```bash
venv/bin/python scripts/release_agent.py scan      # 只扫描队列（会建/刷新隔离克隆）
venv/bin/python scripts/release_agent.py status    # 最近一次报告 + state
venv/bin/python scripts/release_agent.py run --dry-run   # 只规划，不写 git、不重启
venv/bin/python scripts/release_agent.py release --force # 人工立即发布（仍要求全绿+空闲）
```

## 6. 安装与暂停

```bash
bash scripts/install-release-agent.sh
systemctl list-timers kunyu-release-agent.timer
journalctl -u kunyu-release-agent.service -n 80
touch /root/kunyu-release/HOLD     # 暂停全部合并/发布
rm /root/kunyu-release/HOLD
```

## 7. 已知限制 / 注意

- 一个失败的 PR 会一直留在队列里（每次扫描都重新记录 SKIP），从而使发布条件
  “队列为空”不成立——这是“直到全绿才发布”的预期行为。要放行，先修分支或把
  它加入黑名单。
- 发布时必须要有绿色 E2E-A/B；如果 `config.yaml` 的 avatar 在
  `meeting_host/cache/clips/` 下没有 clip，会直接 FAIL。换形象后先跑
  `deploy/agent/deploy.sh prebuild-cache`（缓存 key 含 voice/avatar/pipeline）。
- 生产是自签 HTTPS，健康检查用 `-k` 等价逻辑（不校验证书），只读 `/api/host/status`。
- 隔离克隆 `clone --shared` 借用主仓库对象；不要在主仓库执行 aggressive `git gc --prune`
  时同时发布。
- 本代理不处理数据回滚（纪要/KB/admin.db），只回滚代码与版本号。
