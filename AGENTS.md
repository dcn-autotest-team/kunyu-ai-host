# 鲲语 AI 会议主持 — Agent 交接说明

> 本文件面向接手本项目的任意 agent。只写可执行事实与命令；当前状态以文中日期 + 实际核查为准。
> 最后核对：2026-12-08。当前发布：**v0.2.0**（git tag `v0.2.0`；发布说明 `deploy/docs/RELEASE-0.2.0-PLAYBACK-20261206.md`）；2026-12-08 发布前准备/话音同步验收见 `deploy/docs/RELEASE-PREP-20261208.md`。
> 模块职责、成员清单与上下游：`docs/MODULE-MAP.md`（L2 模块地图，2026-12-07）。
> 首次处理故障：先按[故障排查与验收手册](docs/AGENT-TROUBLESHOOTING.md)记录反例、判据和放行证据。

## 1. 部署拓扑（当前）

- **源码唯一真身（2026-12-09 起）**：150 的 `/root/kunyu-app`（git main）；Windows `D:\agent\kunyu-ai-host` 已退役。GitHub `https://github.com/dcn-autotest-team/kunyu-ai-host`（main），150 的 `backup` 远端可用。
- **主部署：150**（`ssh kuntai` = root@192.168.41.150）
  - 应用 `/root/kunyu-app`，`kunyu-app.service`（Restart=always），HTTPS **8010**；`https://192.168.41.150:8010/host.html`（自签证书，首次需信任）
  - 渲染 `/root/musetalk-poc`，`musetalk-render.service`，卡 6，`0.0.0.0:18830`
  - TTS `127.0.0.1:8002`（Qwen3-TTS，默认 `zh_meet_m01`）。音色库 **16** = 种子 15（meet 3 / fleurs 4 / spark 7 / f5 1）+ 克隆 `yanwh` 1，f03/f04/m02/m03/m04/test_low、`zh_female_ref1` 已退役（备份 `/root/kunyu-backups/tts-voices-20261209/`）；参考音在 `data/voice-seeds/user-clones/`，`seed_voices_8002.py` 可恢复。**音色可选≠已缓存**：当前节目音色 `zh_fleurs_f02` 缓存 0 条，见 `deploy/docs/VOICE-CACHE-MATRIX-20261209.md`。
  - ASR Qwen3-ASR `127.0.0.1:8001`（vLLM，`HOST_ASR_BACKEND=qwen3`）；不可达时 `host/hybrid_asr.py` 切 `18800` SenseVoice → SenseTime → 本地 funasr。14 段 CER **1.47%**（SenseVoice 3.68%）、E2E 转写 **0%**、live miss 2.095s。
  - LLM `127.0.0.1:18010/v1`（qwen4-35b，卡 4，**LLM_DISABLE_THINKING=1**；上下文 131072，问答截断 12000 字符）
- **本机 8010**：保留为回退（本机 4090 + 本地 musetalk），用户确认 150 稳定前不要停。

## 2. 代码同步（GitHub → 150 自动拉取）

> 唯一路径：150 本地 `git commit` → `git push backup main`；`kunyu-git-sync.timer` 每 5 分钟自动拉取并重启。

### 2.1 自动拉取并重启（2026-12-10 起）

`kunyu-git-sync.timer` 每 5 分钟跑 `scripts/git_sync.py`：`git fetch backup main` → 远端前进且能 fast-forward 时合并 → `systemctl restart kunyu-app` → 轮询 `https://127.0.0.1:8010/api/host/status`，失败自动回滚到拉取前提交。**拉取前必须先把本地改动提交并推送**（本地领先/分叉、工作树有已跟踪改动时脚本只报告、不部署）。下列情况本轮延后、下一轮再试：`/root/kunyu-release/HOLD`、发布代理持锁、会议进行中（`host.running` 或 brain `discussing`/`closing`）、`/api/show/state` 的 `meeting.running`、舞台页 `viewport.visible=true`、门禁进程（`optimization_gate.py`/`agent_text_gate.py`/`stage_acceptance_gate.py`）运行中。

```bash
systemctl list-timers kunyu-git-sync.timer            # 下次运行
journalctl -u kunyu-git-sync.service -n 50            # 最近一轮
/usr/bin/python3 -I scripts/git_sync.py --dry-run     # 只 fetch + 报告，不部署
/usr/bin/python3 -I scripts/git_sync.py --force       # 忽略“有人在看/门禁中”，立即部署（HOLD 仍生效）
cat /var/lib/kunyu-git-sync/last.json                 # 上次结果
bash scripts/install-git-sync.sh                      # 安装/启用（--disable 停用，--dry-run 只看）
```

`kunyu-branch-watch.timer` 仍在跑（新分支出现且舞台离线才重启）；两者共用 `/root/kunyu-release/lock`，不会同时重启 8010。

## 3. 150 运行时要点（踩过的坑）

> 每条只留结论；背景/复现/参数/验收记录见 `deploy/docs/PITFALLS.md`——前端/编导台条目在「从 AGENTS.md §3 迁入（2026-12-11）」，服务/配置条目在「150 运行时细节」，小节名与标题基本对应（合并条目对应同主题各节）。

- **编导台入口（2026-12-10 起）**：`/console.html` 跳 `web/console-next.html?rehearsal=1&remote=1`（旧页 `console-legacy.html` 回滚）；未接管只读、关闭交还租约、空闲进页弹一次接管。
- **编导台进页第二步（2026-12-10）**：接管后画面未连会再问一次；舞台在线直发 `avatar_start`，离线给「打开舞台页」（`kunyu-flow-stage`）；不能绕过 `index.html` 连数字人。
- **接管后自动连数字人 / 零尺寸不再否决连接（2026-12-11）**：接管成功自动 `avatar_start`（媒体未连发 `avatar_reconnect`）；`viewport` 零尺寸不否决 `prepare`/`reconnect`/「画面已连接」，只有 `visible=false` 才算后台。
- **会议主线（2026-12-10）**：五页共用流程条 kickoff → meeting-agenda → console → index → minutes，`host.html` 辅助入口不挂；条只读状态、不持租约。细则 `docs/MEETING-MAINLINE.md`。
- **议程交接 / 一次播完 / 彩排数字人（2026-12-10）**：`?agenda=handoff` 直跳全页议程；「一次播完」自动推进、可人工接管；独立彩排 `POST /api/agenda/video` 出带 AAC 的 MP4，`discussing`/`closing` 时 409 退回音频预览。
- **新版编导台隔离彩排**：`scripts/rehearsal_server.py --port 18127`，独立 `test-artifacts/rehearsal/`；无 Avatar 会话（409）。
- **新版已接**：播出/待播、上屏/回切、安全画面与长按静音、输出开关、形象/音色、文字资料与演示文稿（PPT）、说话/打断、运行单、预检、会议状态、审计、指标；`/api/host/advance`、`/api/host/close`；纪要读 `/api/host/minutes/list`。
- **生产实测（2026-12-10）**：PDF 与 PPT 上下屏/翻页全 applied；形象 T04↔T16 热切换舞台在线（仅 `tpl_stage_man_illustrated` 可渲染，其余 400）；假麦真实链路出转写/`[answer]`/纪要；全链路接管→上屏→播报→打断→停止出纪要；KB 检索 `found` 并保留 citations；物理麦只能在操作员机器跑（见 `deploy/docs/OP-MIC-CHECK.md`）。
- **音画实测与基线恢复（2026-12-10）**：生产已回批准基线 **T16 `tpl_meeting_room_man` + `zh_meet_m01`**；`AVSYNC-COMMERCIAL-20261210B` 14 PASS / 0 FAIL / 2 REVIEW / 1 SKIP；`tts.duration` 有抖动、`--e2e` 缺 `final_to_audio_s` 观测需补测。
- **说话/打断**：舞台页已声明会话走 `say_text` 保口型；未声明降级 `/api/host/speak`、`/api/host/interrupt`，都没有才 409。
- **播报与画面解耦（2026-12-11）**：数字人不在画面（整屏资料或 program 非 `avatar_live`/`lower_third`）时播报走舞台独立音轨 `POST /api/show/stage-audio`，避免舞台后台重建时 `#audio` 瞬断“已发送无声”；可见时仍 `say_text`；「打断」先停该音轨。
- **语音提醒弹窗（2026-12-11）**：仅「大屏在线 + 持租约 + 未静音」可发；文字 ≤320 字（服务端 TTS 合成）或 ≤4MB WAV，`stage_audio_play/stop` 必须收到舞台 `started`/`stopped` ACK；租约/大屏/静音变化时开着的弹窗实时刷新（`window.__kunyuNoticeSync`）；旧舞台页回 `unsupported action` 提示刷新 index.html，服务重启的 `Failed to fetch` 提示稍后重试。回归 `tests/test_console_rehearsal.py::test_voice_reminder_dialog_end_to_end`；真实舞台页解码播放 `tests/verify_standalone_stage_player.py`（10/10，已补 Python 3.10 `asyncio.timeout` shim）。
- **输出帧率**：`.env KUNYU_RENDER_FPS` 必须等于 `MUSETALK_FPS` 与 `/health` fps（当前 30）；`agent_text_gate.py` 自动核对。
- **单会话闸门 / 多观众**：8010 只留一路渲染，其它页 `MediaRelay` 订阅（`viewer` 只读、5s 后给可见页 `promote`）；刷新走 `resume` 重绑。
- **HTTPS 证书 / 浏览器收音**：采集要安全上下文，必须 `https://` 或 localhost（`http://IP` 下 `mediaDevices` 不可用）；150 无声卡，用 `getDisplayMedia` 或 `getUserMedia`，WS `/api/host/audio` 推 16k PCM。
- **收音准确率 / ASR 门禁缺口**：18s 硬切已加 `HOST_ASR_SPLIT_OVERLAP_SEC=0.5` 重叠去重（CER 降 1.6–2.3 点），但 `host/kuntai_asr.py` 该修复**未跑 §8 五道门、无 GATE.md**，发布前必须补跑。
- **服务与依赖**：speaker 在容器内、重建会丢，`start_all.sh` 启动后跑 `seed_voices_8002.py`；**不要 `docker restart prod-tts`**（`sleep infinity`，不起 vLLM）；`aiortc==1.15.0`/`av==17.1.0`/`pylibsrtp==1.0.0`/`aioice==0.10.2`/`cryptography==44.0.3`/`pyOpenSSL==25.0.0`；卡 6 首发偶发 `Vector core execution timed out (507034)`，systemd 重启兜住。
- **TTS / 渲染 / 音画**：`omni_tts_prebuffer_sec: 1.92`，不回纯流式/1.28 以下；首片 1.28 / 后片 1.6 / 下限 1.2，**首片 PCM 等 `/render` 返回才交 pacer**；`REMOTE_RENDER_AUDIO_FIRST_VIDEO` 必须 `delay`；`av_sync_gate.py` 硬判 `frame_media_offset`（|p50|≤100ms、p95_abs≤150ms、drift≤150ms）。
- **固定话术缓存**：按 avatar×voice 存 `meeting_host/cache/clips/`；换音色/形象必须 `deploy/agent/deploy.sh prebuild-cache` 重建。
- **LLM / 数据 / 监控**：`qwen4-35b` + `LLM_DISABLE_THINKING=1`，问答截 12000 字符；数据在 `data/admin.db`、`meeting_host/{cache/clips,minutes,kb,show}`；监控 `manage.html#admin`（`/api/admin/metrics`，3s）与 `host.html` 的 `getStats()` POST（`/api/host/webrtc-stats`，5s）。
- **模板库**：`/api/avatar` 的 `renderable=true` 为当前生产；`/api/avatar/activate` 做门禁/备份/热切换/健康校验/失败回滚（会议中 409，成功 `avatar_reconnect`）；形象/音色统一在编导台「节目设置」；`wave_stage_man` v4 保留回滚。
- **Show Control / 视觉基线**：`/console.html` 为权威控制面（revision/租约/幂等/审计），`stage.online` 是 WS 连接态、`stage.stale` 才是心跳旧；S1 深空控制台，**不要回退 v2 卡片仪表盘**；验收 `tests/tools/show_control_gate.py`。
- **屏幕资料侧栏 / 收尾清场**：资料由 `graphic` 唯一驱动，`layout=side` 62/38 两栏、自动分页；chat/TTS 分段不进资料层；2026-12-10 分浮层玻璃/实心色（门禁 `tests/test_index_stage_sidebar.py`）；`MeetingEndWatcher` 在 `closed`/换 brain 后 `reset_after_meeting()` 撤资料、名牌回 `avatar_live`，**不做无人控台自动清场**。
- **本机 8010**：`scripts/start_windows.ps1 -AvatarId a36 -Port 8010`；代理开启时 `NO_PROXY` 含 `192.168.41.150` 与内网网段。

## 4. 验收命令

```bash
# 150 应用与版本
ssh kuntai 'systemctl is-active kunyu-app musetalk-render; cat /root/kunyu-app/VERSION'
# 150 状态（HTTPS）
curl -k -sS https://192.168.41.150:8010/api/host/status
# 渲染服务
curl -sS http://192.168.41.150:18830/health
# 管理后台监控（负载/链路/会议）
curl -k -sS https://192.168.41.150:8010/api/admin/metrics
# 本机回退
curl -sS http://127.0.0.1:8010/api/host/status
```

真实会议验收：150 的 `host.html` 打开画面 → 收音选电脑声音 → 开始听会（共享屏幕并勾选音频）→ 看转写/主持回应 → 结束出纪要；录屏/录音在 `data/record/`。

### 4.1 测试分层（2026-12-10 起）

- **普通 bugfix/小改动**：只跑相关模块（`venv/bin/python -m unittest tests.test_<area>`），至少跑快速集
  `venv/bin/python scripts/optimization_gate.py --unit-only --baseline tests/baseline/20261208_t16_30fps`
  （40 个受管模块 / 393 tests / 约 1min）。
- **全量** `venv/bin/python -m unittest discover -s tests -t . -p 'test_*.py'`
  （180+ 模块、1600+ 用例，约 1/3 是 Playwright UI）**只在用户明确说“全量”或发布前跑**；
  不要普通修复顺手跑，也不要和 E2E/性能门禁并行（会互相污染延迟数据）。
- 发布代理 fast lane 默认 `KUNYU_RELEASE_PR_FULL_UNIT=0`；只有显式设 `1` 才每 PR 跑全量，
  夜间 `release_verify` 仍会跑一次全量。

### 4.2 CI/CD（2026-12-10 起）

三层，同一份清单，谁失败谁红：

| 层 | 触发 | 跑什么 | 时长 |
|---|---|---|---|
| GitHub Actions `.github/workflows/ci.yml` | push main / PR | `compileall` + 11 个免服务模块（`scripts/ci_static_modules.txt`）+ 6 个 node 套件（`scripts/ci_node_suites.txt`） | ~5s（150 实测） |
| 150 `bash scripts/ci.sh fast` | 手工 / 发布代理 fast lane | static 全量 + 门禁 dry-run + 门禁 unit-only + `agent_text_gate --refs-only` | ~1min（实测 58s） |
| 150 `bash scripts/ci.sh full` | 发布前 / 夜间 `release_verify` | 五道门（dry-run、unit-only、components、E2E-A、E2E-B）+ 全量单测 + `agent_text_gate` 全量 | ~15–20min（components 2.6min、E2E 3.2min/次、全量单测 4.3min@1098 用例为历史实测；抖动重跑 30min+） |

`scripts/ci.sh` 每段打印累计耗时，无需掐表。

- **GitHub 层只跑免服务用例**：不装 torch、不连 8010/8001/8002/18830/18010；新模块进 `ci_static_modules.txt` 前先在裸 venv 验过（`python3 -m venv /tmp/cienv && /tmp/cienv/bin/pip install aiohttp`）。
- **node 套件是纯标准库 `node --test`**，Python 包装器（`test_stage_edges`/`test_stage_open_deadline`/`test_console_director`/`test_host_first_frame`）负责接进 discover。
- **发布代理已接文档门**：`release_agent.py` 的 `fast()` 每 PR 跑 `agent_text_gate --refs-only`，`release_verify()` 跑全量；`KUNYU_RELEASE_BASELINE` 必须等于 §8 唯一基线（`tests/baseline/20261208_t16_30fps`，2026-12-10 修过一次漂移）。
- **测试分层与清理**：清单见 `tests/README.md`；删测试必须有证据（页面/控件已删、夹具不存在、被新用例完全覆盖）。`console-legacy.html` 用例**保留**（旧页是回滚入口）。

## 5. 回滚

- 回退到本机演示：浏览器改开 `http://127.0.0.1:8010/host.html`（本机 8010 仍在跑）。
- 停 150 应用：`ssh kuntai 'systemctl stop kunyu-app'`；恢复：`systemctl start kunyu-app`。
- 代码回滚：`git revert <commit>` 后提交并 `git push backup main`，由 `kunyu-git-sync.timer` 自动拉取部署。
- 注意：同步不会恢复数据（纪要/KB/admin.db），数据回滚需单独备份。

## 6. 协作纪律

- 同一时间只允许一个写入者对 `D:\agent\kunyu-ai-host` 的代码文件负责；发现他人未提交改动先保留、不覆盖。
- 不动 150 上他人的服务/容器/卡（卡 0–5 有 ASR/TTS/llm35b；卡 6 是本项目渲染；卡 7 目前有他人 TTS `18816`（vLLM），不要擅自回收/切分）。
- 改动先提交再同步；生产变更一次一个执行者，不在会议进行中重启。
- **视觉基调（2026-12-10 用户确认，长期保持）**：「极简磨砂」是用户明确喜欢、要长期保留的风格，屏幕资料面板及同类信息面板默认沿用：深/浅烟熏玻璃（浮层 0.65/0.68 + 16px 背景模糊，两栏/整屏实心页面色）、26px 圆角 + 1px 发丝边 + 上沿镜面高光 + 大而软投影、头部一行四件（标题 / 类型 / 同步点 / 关闭、同一条左网格线）、大留白 + 细线表格 + 数字等宽、品牌红只做 5px 同步点与标题下 16×2px 短线。不要再回到全大写英文眉题、满宽红色信号轨、红色色块 tab、重描边/硬边；换风格前先问用户。

## 7. 一键部署包（Agent 入口）

- 入口 `deploy/agent/deploy.sh`，契约 `deploy/agent/contract.json`（Agent 只解析这个）。
- 全部子命令、文档清单与边界（不要在现网 150 直接 `up`、Docker 目标、权重挂载、演示冻结）见 `deploy/docs/AGENT-DEPLOY.md`。
- 只读体检：`preflight --json` / `verify` / `status --json`。

## 8. 性能基线门禁（强制）

> 细则见 `deploy/docs/BASELINE-POLICY.md`；本节只写必须遵守的结论。

- **受管改动**：`host/`、`tts/`、`avatars/`、`server/host_routes.py`、`server/routes.py`（`/human`）、`config.yaml`/`.env` 的 TTS/LLM/render/host 键、`meeting_host/cache/` 的 clip/key、渲染/TTS/LLM/ASR 服务的模型/镜像/vLLM flags/systemd/drop-in，以及任何主持文本/音色/avatar 变更。
- **唯一基线（2026-12-08 起）**：`tests/baseline/20261208_t16_30fps/{asr,tts,llm,render,e2e}.json`。render 为当前生产形象 `tpl_meeting_room_man`（T16）**30fps** 实测：4.0s 输入 120 帧，`latency_s.p50` **2.1759–2.1932s**，单帧 **18.1–18.3ms**（旧 25fps 基线 1.8985s/100 帧/18.99ms）；asr/tts/llm/e2e 复制自已批准的 `20261206_m01`。E2E 阈值不变：A 全缓存 final→audio 0.5s、opening 0.5s；B 缓存 miss final→audio 3.2s、opening 0.5s。2026-12-08 实测：A final→audio p50 **0.437s**、opening **0.276s**；B live miss **2.329s**、opening **0.300s**；miss 为指定 KB 答案 `联调验收定在周三。`。旧 `20261206_m01` 保留为 **25fps 历史对照/回滚基线**；`20261208_t16_30fps` 的采用见 `deploy/docs/BASELINE-CHANGE-20261208-RENDER-30FPS.md`（APPROVED 2026-12-08）。跑 gate 传 `--baseline tests/baseline/20261208_t16_30fps`。
  - **30fps / T16 基线为何变更（2026-12-08）**：旧 render 基线是 `wave_stage_man` 25fps（4s/100 帧，p50 1.8985s）；当前产品 T16 30fps（4s/120 帧，p50 2.1759–2.1932s）。同一段音频多 20% 帧，总延迟 +15%，但单帧 18.1ms **快于** 旧 19.0ms。用旧基线会因 `render.fps_tolerance`（30 vs 25）和总延迟 FAIL；新基线下 `COMPONENTS-T16-30FPS-20261208` 全套 PASS（tts WARN）。T16 固定缓存已于 2026-12-08 重建 10 条 30fps/m01 clip（否则 E2E-A 必 miss）。
- **必须过五道门**（缺一不可，任何一项 FAIL 不得提交/同步/上线）：
  1. `scripts/optimization_gate.py --dry-run --baseline tests/baseline/20261208_t16_30fps`
  2. `--unit-only --baseline tests/baseline/20261208_t16_30fps`
  3. `--components asr,tts,llm,render --baseline tests/baseline/20261208_t16_30fps`
  4. E2E-A 全缓存：`--e2e --target-final-audio 0.5 --target-opening-audio 0.5 --baseline tests/baseline/20261208_t16_30fps`
  5. E2E-B 缓存 miss（隔离实例，移除指定 KB clip）：`--e2e --target-final-audio 3.2 --target-opening-audio 0.5 --baseline tests/baseline/20261208_t16_30fps`
- **证据**：每次改动必须附 `tests/baseline/gates/<id>.GATE.md`（0 FAIL；SKIP 必须写明原因）；没有 gate artifact 的改动视为未验证。
- **禁止**用预计/TP1 推算 TP2/模拟管线/单次最快值更新基线；只接受直接实测。环境被 live meeting 或他人 NPU 占用时，报告 blocker，不得用推算值。
- **换音色/换模型**：额外跑 `--tts-profile matcha_zh_baker`（当前 gate 只支持 `prod_qwen`/`matcha_zh_baker`；f03 等新音色需先扩展 profile 或走 BASELINE-CHANGE），并需要 `optimization/voice_ab/voice_ab_signoff.json`（用户批准 + A/B WAV sha256）；signoff 只豁免旧音色相似度，**不豁免 CER/时长/gap**。m01 已按 `BASELINE-CHANGE-20261206-V020` 迁移 TTS 基线，signoff 见 `optimization/voice_ab/voice_ab_signoff.json`，不启用 matcha voice-change 模式；f03 旧基线保留历史对照。
- **阈值/基线变更**：必须单独提交 `deploy/docs/BASELINE-CHANGE-<date>.md`（旧/新阈值、方法、样本量、证据、影响、批准人）；禁止改松阈值让改动通过。旧基线保留。
- **演示冻结**：演示前不跑 sync、不重启 8002/18010/8010、不开第二页面、不跑回归；演示后按 `deploy/docs/OPTIMIZATION-DECISIONS-20261205.md` 决策矩阵统一判断。

## 9. 并行工作纪律（用户强制，2026-12-10）

> 用户明确：Token 无限，不需要为省 token 而串行。**速度与效率优先——这是本项目的硬要求**，并行的目的就是把总墙钟时间压到最短。

- **速度优先于一切非硬约束**：同一件事有很多种做法时，选能最快出结果的那条（并行派发 > 串行自跑；批量读取/批量命令 > 逐个调用；先拿到可验证结果再补细节）。不要为了"稳妥""好看""少开 Agent"而多花时间。
- **不让主 Agent 干可并行的活**：凡是能外包给子 Agent 的搜索、梳理、跑测试、页面实测、取证，全部派出去，主 Agent 只做拆解、写入、汇总与对外陈述，避免主线被长任务堵住。
- **能拆就必须并行**：任何任务只要能拆成多个互不依赖的子任务（多个模块搜索/梳理、多个文件改造、多套测试、多份文档、多个页面回归、多点取证），**必须在同一轮一次性派发多个子 Agent 同时执行**，而不是自己一条条跑、也不要排队等待上一个 Agent 完成再开下一个。
- **数量不设上限**：按子任务数量开 Agent，需要 10 个就开 10 个，不要因为"怕多"而合并或延后。
- **先拆后派**：接到任务先明确切分（读+搜 / 各模块实现 / 各层验证 / 各页面 UI 实测 / 文档与门禁），把彼此无依赖的部分全部并行。
- **只在这些情况下才串行**（真依赖，不是省成本）：
  - 后一步必须用前一步的产出（例如先定接口再写实现、先改代码再跑门禁）；
  - 多个子任务要写同一批文件（`AGENTS.md` §6 的"同一时间一个写入者"），把写入集中在主 Agent 自己身上，子 Agent 只做只读或分文件改造；
  - 150 生产上的单写入者约束（重启 8010/播控租约/会议进行中），生产变更仍一次一个执行者。
- **派发即并行**：多个 `Agent` 调用放在同一条消息里一起发出；不要串行地"一个完成后我再开下一个"。
- **汇总要收口**：子 Agent 的结论由主 Agent 合并核对后再对外陈述，不要直接把各自的原始输出丢给用户。
- 违反本条的典型反例：串行地逐个 grep、逐个文件 Read、逐个模块跑测试、逐个页面手点验收——这些都应并行。
- **子代理派发必须写死边界（2026-12-10 实测教训）**：派 Explore 做“全站普查/约束排查”这类宽泛任务时，单个代理跑到了 46–59 轮模型往返、99–117 次工具调用、约 500 万 tokens、9 分钟才收口；工具本身只花 60–67 秒，墙钟全耗在每回合约 95k token 的重读上。以后派发一律按下面写：
  - prompt 里给**白名单**（具体页面/文件/测试模块）和**上限**（“最多 N 项候选就停”）；到上限立即交结果，未覆盖的写“未覆盖”，禁止自行扩范围。
  - **禁止逐文件 Read / 逐个 grep**：要求一条批量 `rg`（带 `--include`）或一个遍历脚本 + 一次 Glob 拿下事实；需要多个角度就拆成多个并行代理，而不是让一个代理反复往返。
  - 结论只报“文件:行号 + 结论 + 风险/禁令”，不要贴原文段落。
  - 诊断类代理只查 `metadata.json`/进程/负载，**不读**子代理 `output.txt` 原文（里面没有提速所需信息）。
  - §9 的“数量不设上限”指总任务数；**同一时刻打模型网关的并发控制在 2–3 个**，要开 10 个就分 3–4 批连着发。2026-12-10 的 10 分钟窗口里有 22 个会话、约 605 次模型请求，单请求 p90 被抬到 20s+，是那次变慢的主因之一。
  - 派发前先估“这个代理大概要跑几轮”：超过 15 轮的普查任务必须再拆小或改成脚本一次算完。

