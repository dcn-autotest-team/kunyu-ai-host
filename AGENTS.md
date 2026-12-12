# 鲲语 AI 会议主持 — Agent 交接说明

> 最后核对 2026-12-11；当前发布 **v0.2.0**（tag `v0.2.0`，说明 `deploy/docs/RELEASE-0.2.0-PLAYBACK-20261206.md`，发布前准备 `deploy/docs/RELEASE-PREP-20261208.md`）。模块地图 `docs/MODULE-MAP.md`；排障先按 `docs/AGENT-TROUBLESHOOTING.md` 记录反例/判据/放行证据。

## 1. 部署拓扑

- **源码唯一真身（2026-12-09 起）**：150 `/root/kunyu-app`（git main）；Windows `D:\agent\kunyu-ai-host` 已退役。GitHub `dcn-autotest-team/kunyu-ai-host`（main），150 `backup` 远端可用。
- **主部署 150**（`ssh kuntai` = root@192.168.41.150）：应用 `kunyu-app.service`（Restart=always），HTTPS **8010**，`https://192.168.41.150:8010/host.html`（自签证书首次需信任）；渲染 `/root/musetalk-poc`，`musetalk-render.service`，卡 6，`0.0.0.0:18830`。
- TTS `127.0.0.1:8002`（Qwen3-TTS，默认 `zh_meet_m01`）。音色库 **16**（种子 15 + 克隆 `yanwh`；f03/f04/m02/m03/m04/test_low、`zh_female_ref1` 已退役，备份/恢复见 `deploy/docs/VOICE-CACHE-MATRIX-20261209.md`）。**可选≠已缓存**：当前节目音色 `zh_fleurs_f02` 缓存 0 条。
- ASR Qwen3-ASR `127.0.0.1:8001`（vLLM，`HOST_ASR_BACKEND=qwen3`）；不可达时 `host/hybrid_asr.py` 依次切 `18800` SenseVoice → SenseTime → 本地 funasr。14 段 CER **1.47%**（SenseVoice 3.68%）、E2E 转写 **0%**、live miss 2.095s。
- LLM `127.0.0.1:18010/v1`（qwen4-35b，卡 4，**LLM_DISABLE_THINKING=1**；上下文 131072，问答截 12000 字符）。
- **本机 8010** 保留回退（本机 4090 + 本地 musetalk），150 稳定前不要停。

## 2. 代码同步（GitHub → 150 自动拉取）

> 唯一路径：150 本地 commit → `git push backup main`；`kunyu-git-sync.timer` 每 5 分钟自动拉取并重启。

`scripts/git_sync.py`：fetch `backup main` → fast-forward → restart → `/api/host/status` 健康检查，失败回滚。**拉取前必须提交并推送**；本地领先/分叉/已跟踪改动只报告。HOLD、发布锁、会议中（`host.running` 或 brain `discussing`/`closing`）、`/api/show/state` 的 `meeting.running`、舞台 `viewport.visible`、三道门禁进程运行中 → 本轮延后。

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

> 只留结论；背景/复现/参数见 `deploy/docs/PITFALLS.md`（前端/编导台「从 AGENTS.md §3 迁入（2026-12-11）」；服务/配置「150 运行时细节」）。

- **编导台入口（2026-12-10）**：`/console.html` 跳 `web/console-next.html?rehearsal=1&remote=1`（旧页 `console-legacy.html` 回滚）；未接管只读、关闭交还租约、空闲进页弹一次接管。接管后未连画面再问；舞台在线直发 `avatar_start`，离线给「打开舞台页」（`kunyu-flow-stage`），不能绕过 `index.html` 连数字人。
- **接管后自动连 / 零尺寸不否决（2026-12-11）**：接管成功自动 `avatar_start`（媒体未连发 `avatar_reconnect`）；`viewport` 零尺寸不否决 `prepare`/`reconnect`/「画面已连接」，只有 `visible=false` 才算后台。
- **会议主线（2026-12-11）**：流程条只挂 kickoff → meeting-agenda → minutes（`console-next`、`host.html`、大屏 `index` 均不挂；index 保留 `kunyu-flow-stage` 窗口名供聚焦）；条只读状态、不持租约。细则 `docs/MEETING-MAINLINE.md`。
- **议程交接 / 一次播完 / 彩排（2026-12-10）**：`?agenda=handoff` 直跳全页议程；「一次播完」自动推进、可人工接管；`POST /api/agenda/video` 出带 AAC 的 MP4，`discussing`/`closing` 时 409 退回音频预览。隔离彩排 `scripts/rehearsal_server.py --port 18127`，独立 `test-artifacts/rehearsal/`，无 Avatar 会话（409）。- **新版已接**：播出/待播、上屏/回切、安全/长按静音、输出、形象/音色、资料/PPT、说话/打断、运行单、预检、会议状态、审计、指标；信号源并入「会议议程」页底部芯片；`/api/host/advance|close`；纪要读 `/api/host/minutes/list`。逐项见 PITFALLS。
- **生产实测（2026-12-10）**：PDF/PPT、形象热切换、假麦、全链路接管、KB 检索均 applied；见 PITFALLS 与 `deploy/docs/RELEASE-PREP-20261208.md`；物理麦只能在操作员机器跑（`deploy/docs/OP-MIC-CHECK.md`）。
- **音画实测/基线（2026-12-10）**：批准基线 **T16 `tpl_meeting_room_man` + `zh_meet_m01`**；`AVSYNC-COMMERCIAL-20261210B` 14 PASS / 0 FAIL / 2 REVIEW / 1 SKIP；`tts.duration` 有抖动、`--e2e` 缺 `final_to_audio_s` 需补测。
- **说话/打断**：舞台页已声明会话走 `say_text` 保口型；未声明降级 `/api/host/speak`、`/api/host/interrupt`，都没有才 409。
- **播报与画面解耦（2026-12-11）**：数字人不在画面（整屏资料或 program 非 `avatar_live`/`lower_third`）时播报走 `POST /api/show/stage-audio` 独立音轨，避免舞台后台重建时 `#audio` 瞬断“已发送无声”；可见时仍 `say_text`；「打断」先停该音轨。
- **连接中换音色（2026-12-11）**：上屏连上数字人后，换主持音色只重绑媒体会话（`avatar_reconnect`，形象/渲染不动）；换形象仍要求先结束会议。回归 `tests/test_avatar_programme_pair.py::test_connected_stage_blocks_face_switch_but_allows_voice_rebind`、`tests/test_console_avatar_choice.py::test_live_connection_applies_voice_only_with_stage_rebind`。
- **语音提醒弹窗（2026-12-11）**：仅「大屏在线 + 持租约 + 未静音」可发；文字 ≤320 字（服务端 TTS，`stage_audio_play` 带 `text`）或 ≤4MB WAV；`stage_audio_play/stop` 必须收到舞台 `started`/`stopped` ACK。UX 见 PITFALLS；回归 `tests/test_console_rehearsal.py::test_voice_reminder_dialog_end_to_end`、`tests/verify_standalone_stage_player.py`。
- **输出帧率**：`.env KUNYU_RENDER_FPS` 必须等于 `MUSETALK_FPS` 与 `/health` fps（当前 30）；`agent_text_gate.py` 自动核对。
- **单会话闸门 / 多观众**：8010 只留一路渲染，其它页 `MediaRelay` 订阅（`viewer` 只读、5s 后给可见页 `promote`）；刷新走 `resume` 重绑。
- **HTTPS / 浏览器收音**：采集要安全上下文，必须 `https://` 或 localhost（`http://IP` 下 `mediaDevices` 不可用）；150 无声卡，用 `getDisplayMedia`/`getUserMedia`，WS `/api/host/audio` 推 16k PCM。
- **ASR 门禁缺口**：18s 硬切已加 `HOST_ASR_SPLIT_OVERLAP_SEC=0.5` 重叠去重（CER 降 1.6–2.3 点），但 `host/kuntai_asr.py` 该修复**未跑 §8 五道门、无 GATE.md**，发布前必须补跑。
- **服务与依赖**：speaker 在容器内、重建会丢，`start_all.sh` 后必须跑 `seed_voices_8002.py`；**不要 `docker restart prod-tts`**；依赖 pin 以 `requirements.txt` 为准（`agent_text_gate.py` 对照 venv）；卡 6 首发偶发 507034 由 systemd 兜住。
- **TTS / 渲染 / 音画**：`omni_tts_prebuffer_sec: 1.92`，不回纯流式/1.28 以下；首片 1.28 / 后片 1.6 / 下限 1.2，**首片 PCM 等 `/render` 返回才交 pacer**；`REMOTE_RENDER_AUDIO_FIRST_VIDEO` 必须 `delay`；`av_sync_gate.py` 硬判 `frame_media_offset`（|p50|≤100ms、p95_abs≤150ms、drift≤150ms）。
- **固定话术缓存**：按 avatar×voice 存 `meeting_host/cache/clips/`；换音色/形象必须 `deploy/agent/deploy.sh prebuild-cache` 重建。
- **LLM / 数据 / 监控**：`qwen4-35b` + `LLM_DISABLE_THINKING=1`，问答截 12000 字符；数据在 `data/admin.db`、`meeting_host/{cache/clips,minutes,kb,show}`；监控 `manage.html#admin`（`/api/admin/metrics`，3s）与 `host.html` 的 `getStats()` POST（`/api/host/webrtc-stats`，5s）。
- **模板库**：`/api/avatar` 的 `renderable=true` 为当前生产；`/api/avatar/activate` 做门禁/备份/热切换/健康校验/失败回滚（会议中 409，成功 `avatar_reconnect`）；形象/音色统一在编导台「节目设置」；`wave_stage_man` v4 保留回滚。
- **Show Control / 视觉基线**：`/console.html` 为权威控制面（revision/租约/幂等/审计），`stage.online` 是 WS 连接态、`stage.stale` 才是心跳旧；S1 深空控制台，**不要回退 v2 卡片仪表盘**；验收 `tests/tools/show_control_gate.py`。
- **屏幕资料侧栏 / 收尾清场**：资料由 `graphic` 唯一驱动（`layout=side` 62/38、自动分页），chat/TTS 分段不进资料层；`MeetingEndWatcher` 在 `closed`/换 brain 后 `reset_after_meeting()` 撤资料、名牌回 `avatar_live`，**不做无人控台自动清场**。见 `tests/test_index_stage_sidebar.py` 与 PITFALLS。
- **本机 8010**：`scripts/start_windows.ps1 -AvatarId a36 -Port 8010`；代理开启时 `NO_PROXY` 含 150 与内网段。

## 4. 验收命令

```bash
ssh kuntai 'systemctl is-active kunyu-app musetalk-render; cat /root/kunyu-app/VERSION'
curl -k -sS https://192.168.41.150:8010/api/host/status          # 150 状态
curl -sS http://192.168.41.150:18830/health                        # 渲染
curl -k -sS https://192.168.41.150:8010/api/admin/metrics          # 负载/链路/会议
curl -sS http://127.0.0.1:8010/api/host/status                     # 本机回退
```

真实会议验收：150 `host.html` 打开画面 → 收音选电脑声音 → 开始听会（共享屏幕并勾选音频）→ 看转写/主持回应 → 结束出纪要；录屏/录音在 `data/record/`。

### 4.1 测试分层（2026-12-10 起）

- **普通 bugfix/小改动**：只跑相关模块（`venv/bin/python -m unittest tests.test_<area>`），至少跑快速集 `venv/bin/python scripts/optimization_gate.py --unit-only --baseline tests/baseline/20261208_t16_30fps`（40 模块/393 tests/约 1min）。
- **静态规则门**（任何改动都跑）：`venv/bin/python scripts/rules_gate.py`；检查项见脚本 docstring。
- **全量** `venv/bin/python -m unittest discover -s tests -t . -p 'test_*.py'`（180+ 模块、1600+ 用例，约 1/3 是 Playwright UI）**只在用户明确说“全量”或发布前跑**；不要普通修复顺手跑，也不要和 E2E/性能门禁并行（会互相污染延迟数据）。
- 发布代理 fast lane 默认 `KUNYU_RELEASE_PR_FULL_UNIT=0`；只有显式设 `1` 才每 PR 跑全量，夜间 `release_verify` 仍跑一次全量。

### 4.2 CI/CD（2026-12-10 起）

分层与清单以代码为准：`scripts/ci.sh`（`static|fast|full`）+ `.github/workflows/ci.yml`；GitHub 只跑免服务用例，150 手工/发布代理跑 fast/full。

- **GitHub 层只跑免服务用例**：不装 torch、不连 8010/8001/8002/18830/18010；清单 `scripts/ci_static_modules.txt` / `ci_node_suites.txt` 的条目存在性与「只 import 标准库/aiohttp/本仓」由 `rules_gate.py` 校验。
- **发布代理**：`release_agent.py` 的 `fast()` 每 PR 跑 `agent_text_gate --refs-only`，`release_verify()` 跑全量；`KUNYU_RELEASE_BASELINE` 与 `ci.sh`/优化门默认值由 `rules_gate.py` 校验必须等于 §8 唯一基线。
- **测试分层与清理**：清单见 `tests/README.md`；删测试必须有证据（页面/控件已删、夹具不存在、被新用例完全覆盖）。`console-legacy.html` 用例**保留**（旧页是回滚入口）。

## 5. 回滚

- 回退本机演示：浏览器改开 `http://127.0.0.1:8010/host.html`（本机 8010 仍在跑）。停 150 应用：`ssh kuntai 'systemctl stop kunyu-app'`；恢复 `systemctl start kunyu-app`。
- 代码回滚：`git revert <commit>` 后提交并 `git push backup main`，由 `kunyu-git-sync.timer` 自动拉取部署。
- 同步不会恢复数据（纪要/KB/admin.db），数据回滚需单独备份。

## 6. 协作纪律

- 同一时间只允许一个写入者对 `/root/kunyu-app` 的代码文件负责；发现他人未提交改动先保留、不覆盖。
- 不动 150 上他人的服务/容器/卡（卡 0–5 有 ASR/TTS/llm35b；卡 6 本项目渲染；卡 7 有他人 TTS `18816`（vLLM），不要擅自回收/切分）。
- 改动先提交再同步；生产变更一次一个执行者，不在会议进行中重启。
- **视觉基调（2026-12-10 用户确认，长期保持）**：「极简磨砂」是用户明确喜欢、要长期保留的风格，屏幕资料面板及同类信息面板默认沿用：深/浅烟熏玻璃（浮层 0.65/0.68 + 16px 背景模糊，两栏/整屏实心页面色）、26px 圆角 + 1px 发丝边 + 上沿镜面高光 + 大而软投影、头部一行四件（标题/类型/同步点/关闭、同一条左网格线）、大留白 + 细线表格 + 数字等宽、品牌红只做 5px 同步点与标题下 16×2px 短线。不要回到全大写英文眉题、满宽红色信号轨、红色色块 tab、重描边/硬边；换风格前先问用户。

## 7. 一键部署包（Agent 入口）

- 入口 `deploy/agent/deploy.sh`，契约 `deploy/agent/contract.json`（Agent 只解析这个）。
- 子命令、文档与边界（不要在现网 150 直接 `up`、Docker 目标、权重挂载、演示冻结）见 `deploy/docs/AGENT-DEPLOY.md`；只读体检 `preflight --json` / `verify` / `status --json`。

## 8. 性能基线门禁（强制）

> 细则见 `deploy/docs/BASELINE-POLICY.md`；本节只写必须遵守的结论。

- **受管改动**：`host/`、`tts/`、`avatars/`、`server/host_routes.py`、`server/routes.py`（`/human`）、`config.yaml`/`.env` 的 TTS/LLM/render/host 键、`meeting_host/cache/` 的 clip/key、渲染/TTS/LLM/ASR 服务的模型/镜像/vLLM flags/systemd/drop-in，以及任何主持文本/音色/avatar 变更。
- **唯一基线（2026-12-08 起）**：`tests/baseline/20261208_t16_30fps/{asr,tts,llm,render,e2e}.json`。render 为 T16 **30fps** 实测（4.0s/120 帧，p50 **2.1759–2.1932s**）；E2E 阈值 A 0.5/0.5、B 3.2/0.5。旧 `20261206_m01` 为 25fps 回滚对照；理由/实测见 `deploy/docs/BASELINE-CHANGE-20261208-RENDER-30FPS.md`、`RELEASE-PREP-20261208.md`。gate 传 `--baseline tests/baseline/20261208_t16_30fps`。30fps/T16：旧基线会因 `fps_tolerance`/总延迟 FAIL；新基线下 `COMPONENTS-T16-30FPS-20261208` 全套 PASS（tts WARN），T16 已重建 10 条 30fps/m01 clip（否则 E2E-A 必 miss）。
- **必须过五道门**（缺一不可，任一 FAIL 不得提交/同步/上线）：`bash scripts/ci.sh gates`，顺序/参数固定在脚本：dry-run → unit-only → components(asr,tts,llm,render) → E2E-A(0.5/0.5，隔离实例 `e2e_b_gate.py --mode hit`，不直连生产 8010) → E2E-B(3.2/0.5，隔离实例移除指定 KB clip)；基线取 `KUNYU_CI_BASELINE`（默认唯一基线）。单项直跑仍传 `--baseline tests/baseline/20261208_t16_30fps`。
- **证据**：每次改动必须附 `tests/baseline/gates/<id>.GATE.md`（0 FAIL；SKIP 写明原因）；无 gate artifact 视为未验证。
- **禁止**用预计/TP1 推算 TP2/模拟管线/单次最快值更新基线；只接受直接实测。环境被 live meeting 或他人 NPU 占用时报告 blocker，不得用推算值。
- **换音色/换模型**：额外跑 `--tts-profile matcha_zh_baker`，并提供 `optimization/voice_ab/voice_ab_signoff.json`（用户批准 + A/B WAV sha256）；signoff 只豁免旧音色相似度，**不豁免 CER/时长/gap**。细则见 `deploy/docs/BASELINE-POLICY.md`、`tests/optimization/README.md`。
- **阈值/基线变更**：必须单独提交 `deploy/docs/BASELINE-CHANGE-<date>.md`（旧/新阈值、方法、样本量、证据、影响、批准人）；禁止改松阈值让改动通过，旧基线保留。
- **演示冻结**：演示前不跑 sync、不重启 8002/18010/8010、不开第二页面、不跑回归；演示后按 `deploy/docs/OPTIMIZATION-DECISIONS-20261205.md` 决策矩阵统一判断。

## 9. 并行工作纪律（2026-12-10）

- **不让主 Agent 干可并行的活**：搜索/梳理/跑测试/页面取证全派子 Agent；主 Agent 只拆解、写入、汇总。
- **能拆就并行**：互不依赖的子任务同一轮一次性派发，数量不设上限；先拆后派。
- **只在真依赖时串行**：后一步要用前一步产出；同一文件单写入者（§6）；150 生产变更一次一个执行者。
- **派发边界**：prompt 给白名单 + “最多 N 项就停”；禁止逐文件 Read/逐个 grep，用批量 `rg`/脚本/Glob；结论只报“文件:行号 + 结论 + 风险”；诊断代理不读 `output.txt`。
- **并发上限**：模型网关 2–3 个一批（10 个分 3–4 批）；预估 >15 轮的普查拆小或改脚本。
- **汇总收口**：子 Agent 结论由主 Agent 核对后再对外陈述。

## 10. 并行会话收口看板（2026-12-11 起）

> 每 2 分钟扫描本工作区 top-level 会话，未收口则回推继续指令，避免“人不在就停在那里”。

- **脚本/定时器**：`scripts/agent_closure_watch.py`（只读 `/root/.zcode/cli/db/db.sqlite`，默认只扫不发）；`kunyu-agent-watch.timer` 每 2 分钟 `--apply --max-nudges 1 --min-idle-min 3`；安装 `bash scripts/install-agent-closure-watch.sh`，停用 `--disable`。
- **回推**：`zcode --cwd /root/kunyu-app --resume <sess_...> -p <继续指令> --mode yolo --json`（150 用 `/root/.zcode/server/bin/zcode`）。**同一会话同一时间只允许一个 resume 投递进程**；重复 spawn 会让同一会话并发跑回合、互相覆盖文件。投递前先 `pgrep -af 'resume <sid>'`，有则等或杀掉旧的。
- **判定**（全部满足才发）：空闲 ≥10 分钟且无在跑回合；无更晚活跃的 fork 子会话；且命中一项——仍有 `pending`/`in_progress` 待办、最后回复有“需要你确认/等你回复/等你决定”、有 `admitted` 但超 10 分钟未消费的输入。
- **闸门**：`/root/kunyu-release/HOLD`、会议中（`host.running` 或 `meeting.running`）、同会话 30 分钟冷却、每天最多 3 次、每轮最多 1 条；不满足只记 `skip`。
- **收口约定**：完成时最后一条回复写 `已收口：<可核对证据>`；被用户决策阻塞时只回一个具体问题。
- **结果推送**：由未收口变已收口时，**一次性**推到“用户最近在用的会话”；会议中/HOLD 只记录不推送。

命令：`/usr/bin/python3 -I scripts/agent_closure_watch.py --list --window-hours 24` / `--dry-run` / `journalctl -u kunyu-agent-watch.service -n 80`。

## 11. 问题出口：IMPOSSABLE 文档（2026-12-11 起）

- E2E/修复会话遇到“经过两版方案（含极限复盘）仍解不好，或客观解决不了”的问题，**不许硬凑修复、不许标 FIXED**，写 `test-artifacts/e2e/IMPOSSABLE-<日期>.md`。
- 每条带：现象/复现、至少两版尝试与证据、根因、为什么当前条件解不了、解开需要的条件（权限/数据/硬件/第三方/产品决策/工期）、建议交给哪级 agent。
- 测试会话在 `ISSUES-<日期>.md` 标 `[IMPOSSABLE-CANDIDATE]`，不降级/不删除；修复会话正式落入 IMPOSSABLE 并在 CLOSURE 单列。其余问题照常修复并回写 ISSUES/CLOSURE。

## 12. 产品/体验常驻巡检（2026-12-11 起）

- **常驻 PM 会话** `sess_b6079fe5-129f-4154-975f-8a243b59fbb3`（id 存 `/var/lib/kunyu-product-review/session_id`）。角色：产品经理 + UX，看信息架构、操作心智、状态可见性、空态/错误态、术语一致性、流程断点、视觉一致性（§6 长期保持）。
- **定时器** `kunyu-product-review.timer` 每 3 小时唤醒（`scripts/product_review_tick.py --apply`）；安装 `bash scripts/install-product-review.sh --session <sess_...>`，停用 `--disable`。
- **闸门**：HOLD、会议中、PM 会话最近 15 分钟有活动 → 跳过；会议中只读评审、不派单。
- **输入**：`git log/diff/status`、`test-artifacts/e2e/ISSUES|CLOSURE|IMPOSSABLE`、`/var/lib/kunyu-agent-watch/decisions.jsonl`，避免重复评审。
- **产出** `test-artifacts/pm/REVIEW-<date>.md`（问题/证据/用户影响/严重度/两版以上方案/建议动作）、`test-artifacts/pm/IDEAS.md`、`DISPATCH-<date>.md`。**派单**只派“问题明确 + 验收可测 + 不改产品方向”的条目，一次最多 2 个执行会话（CreateSession），同文件单写入者；需用户决策的写「需用户决策」区，不擅自开工。
- 常用命令：

命令：`/usr/bin/python3 -I scripts/product_review_tick.py --list` / `systemctl list-timers kunyu-product-review.timer` / `cat /var/lib/kunyu-product-review/ticks.jsonl`。

## 13. 会话提前结束的通知义务（2026-12-11 起）

- **任何会话提前结束/被阻塞/需要方向或决策时，不许只停在最终回复**：先用 `SendToSession` 给主控发 ≤5 行状态（已做什么/卡在哪/需要什么），等主控回复后再收口。
- **文件兜底（推荐同时做）**：写 `/var/lib/kunyu-orchestrator/inbox/<角色>-<HHMM>.md`，4 行 `status: done|blocked` / `what:` / `evidence:` / `need:`；`agent_closure_watch.py` 每 2 分钟扫 inbox 转主控，送达后移入 `delivered/`。主控 id 在 `/var/lib/kunyu-orchestrator/session_id`（可被 `KUNYU_ORCHESTRATOR_SESSION` 覆盖）。
- 若当前工具没有 `SendToSession`，就在最终回复**第一行**写 `[NEED-ORCHESTRATOR]`：看板会扫描该标记并告警主控。
- **主控职责**：收到告警先判断——给方向/决策/资源/改派更强的会话；会议中只读判断、不动生产，不要丢掉这类会话。看板告警有 60 分钟冷却；主动 `SendToSession` 优先。

## 14. Bug 证据标准：必须页面点击复现（2026-12-11 起）

- **没有页面点击证据的不算 bug**：每条必须写入口 URL、点击/输入序列、期望、实际（含页面文案或响应原文）、截图或日志路径、时间。代码推断只记疑点（NEEDS-REPRO），不进修复队列。
- **修复前后同一路径**：修前按记录步骤复现一次；修后用完全相同的点击序列复验并附新截图/状态输出。没有复验证据的修复不算完成。
- **时序类误判**：涉及异步刷新/WS 的，至少重试 3 次或等待状态刷新后再定级；排除测试脚本竞态后才允许标 P0/P1。
- 无法页面复现、且连续两版方案仍解不了的，按 §11 进 IMPOSSABLE 文档。

## 15. 每日汇总（2026-12-11 起）

- `scripts/daily_digest.py` 汇总：验收问题总数、修复轮结果、未收口 IMPOSSABLE、会话待办、看板 24h 回推/告警/收口，推到主控会话。
- `kunyu-daily-report.timer` 每天服务器 UTC 01:00（北京 09:00）跑一次；安装 `bash scripts/install-daily-report.sh`，立即跑 `--now`，停用 `--disable`。
- 输出留在 `/var/lib/kunyu-daily-report/last.md`；手动预览 `python3 -I scripts/daily_digest.py --dry-run`。

## 16. 提交与部署授权（2026-12-11 用户授权）

- 用户授权：**证据齐全、页面点击复验通过、定向测试与 `rules_gate` 通过、无会议/无 HOLD 时，可自行 commit 并 push `backup main`**，不需要逐次请示；`kunyu-git-sync.timer` 会自动拉取部署。
- 仍须请示的情况：改动涉及产品方向/口径、需要生产停机或重建渲染资源、无法页面复验、门禁 FAIL、会议进行中、或存在未解决的冲突/覆盖风险。
- 提交前：`git status` 确认只包含已验证文件；提交信息写清范围与证据路径；不要把多个无关会话的未验证改动混进同一提交。
