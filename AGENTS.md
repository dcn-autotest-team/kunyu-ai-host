# 鲲语 AI 会议主持 — Agent 交接说明

> 本文件面向接手本项目的任意 agent。只写可执行事实与命令；当前状态以文中日期 + 实际核查为准。
> 最后核对：2026-12-08。当前发布：**v0.2.0**（git tag `v0.2.0`；发布说明 `deploy/docs/RELEASE-0.2.0-PLAYBACK-20261206.md`）；2026-12-08 发布前准备/话音同步验收见 `deploy/docs/RELEASE-PREP-20261208.md`。
> 模块职责、成员清单与上下游：`docs/MODULE-MAP.md`（L2 模块地图，2026-12-07）。

> 首次处理故障：先按[故障排查与验收手册](docs/AGENT-TROUBLESHOOTING.md)记录反例、判据和放行证据。

## 1. 部署拓扑（当前）

- **源码唯一真身（2026-12-09 起）**：**150 上的 `/root/kunyu-app`**（git，main）。Windows `D:\agent\kunyu-ai-host` 已退役，不再作为发布源，也不再从它覆盖 150；改动直接在 150 仓库提交并推送 GitHub。
- **GitHub**：`https://github.com/dcn-autotest-team/kunyu-ai-host`（main）。150 的 `backup` 远端已可用（2026-12-09 实测 `git push backup main` 成功）。
- **主部署：150 服务器**（`ssh kuntai` = root@192.168.41.150）
  - 应用：`/root/kunyu-app`，systemd `kunyu-app.service`（Restart=always），HTTPS **8010**
  - 渲染：`/root/musetalk-poc`，systemd `musetalk-render.service`，卡 6，`0.0.0.0:18830`
  - TTS：`127.0.0.1:8002`（Qwen3-TTS，当前默认音色 `zh_meet_m01`）。音色库 **16**：现行种子 15（meet 3 / fleurs 4 / spark 7 / f5 1）+ 用户克隆 `yanwh` 1；`zh_female_ref1` 已于 2026-12-09 删除（备份 `/root/kunyu-backups/tts-voices-20261209/`），f03/f04/m02/m03/m04/test_low 退役。`yanwh` 参考音已从 speaker embedding 还原并写入 `data/voice-seeds/user-clones/`，容器重建后 `seed_voices_8002.py` 可恢复全部 16 个；审计用 `seed_voices_8002.py --dry-run --json`（`deploy.sh verify` 的 `voice_library` 同源）。**音色可选≠已缓存**：固定话术缓存按 avatar×voice，当前节目音色 `zh_fleurs_f02` 为 0 条，详见 `deploy/docs/VOICE-CACHE-MATRIX-20261209.md`。
  - ASR：Qwen3-ASR `127.0.0.1:8001`（vLLM，主持链路 `HOST_ASR_BACKEND=qwen3`）；`host/hybrid_asr.py` 在 8001 不可达/连续失败时切换到 `18800` SenseVoice → SenseTime → 本地 funasr。Qwen3 14 段 fixture CER **1.47%**（SenseVoice 3.68%）、E2E 转写 **0%**、live miss 2.095s。
  - LLM：`127.0.0.1:18010/v1`（qwen4-35b，卡 4，**LLM_DISABLE_THINKING=1**；上下文 131072，主持问答截断 12000 字符）
  - 访问：`https://192.168.41.150:8010/host.html`（自签证书，浏览器首次需信任）
- **本机 8010**：仍保留为回退（本机 4090 + 本地 musetalk），在用户确认 150 稳定前不要停。

## 2. 代码同步（历史流程，2026-12-09 起停用）

> **不要再用本节流程。** 发布源已改为 150 本地 `/root/kunyu-app`；`scripts/sync-150.sh` 会把旧工作树覆盖到 150，属于回退风险，除非用户明确重新授权。150 直接 `git commit` 后 `git push backup main` 即可。

### 2.1 自动拉取并重启（2026-12-10 起）

`kunyu-git-sync.timer` 每 5 分钟跑 `scripts/git_sync.py`：`git fetch backup main` → 远端前进且能 fast-forward 时合并 → `systemctl restart kunyu-app` → 轮询 `https://127.0.0.1:8010/api/host/status`，健康检查失败自动回滚到拉取前提交。**拉取前必须先把本地改动提交并推送**（本地领先/分叉、工作树有已跟踪改动时脚本只报告、不部署）。下列情况本轮延后、下一轮再试：`/root/kunyu-release/HOLD`、发布代理持锁、会议进行中（`host.running` 或 brain `discussing`/`closing`）、`/api/show/state` 的 `meeting.running`、舞台页 `viewport.visible=true`（有人正看着画面）、门禁进程（`optimization_gate.py`/`agent_text_gate.py`/`stage_acceptance_gate.py`）运行中。

```bash
systemctl list-timers kunyu-git-sync.timer            # 下次运行
journalctl -u kunyu-git-sync.service -n 50            # 最近一轮
/usr/bin/python3 -I scripts/git_sync.py --dry-run     # 只 fetch + 报告，不部署
/usr/bin/python3 -I scripts/git_sync.py --force       # 忽略“有人在看/门禁中”，立即部署（HOLD 仍生效）
cat /var/lib/kunyu-git-sync/last.json                 # 上次结果
bash scripts/install-git-sync.sh                      # 安装/启用（--disable 停用，--dry-run 只看）
```

旧的 `kunyu-branch-watch.timer` 仍在跑：它只在新分支出现时重启，且要求舞台离线。两者共用 `/root/kunyu-release/lock`，不会同时重启 8010。

150 不能认证 GitHub（私有仓库），因此用“本地提交 → SSH archive 覆盖”的单向同步：

```bash
# 1) 本地先 commit（同步只取 git HEAD，未提交改动会被拒绝）
git add <files> && git commit -m "..." && git push origin main

# 2) 同步到 150：自动写 VERSION、重启、健康检查（已一致则跳过）
bash scripts/sync-150.sh

# 只检查是否一致（不一致退出码 1）
bash scripts/sync-150.sh --check

# 版本号一致也强制覆盖 / 只同步不重启
bash scripts/sync-150.sh --force
bash scripts/sync-150.sh --no-restart
```

脚本行为与边界：
- 覆盖 `/root/kunyu-app` 的代码文件，**排除** `config.yaml`、`.env`、`certs/`、`data/`、`meeting_host/`、`venv/`、`logs/`（这些是 150 部署专属，不能被仓库版本冲掉）。
- 覆盖后写 `/root/kunyu-app/VERSION` = 提交号；重启 `kunyu-app.service`；轮询 HTTPS `/api/host/status` 直到 200，并确认 `systemctl is-active`。
- **不要直接在 150 上改代码**：下一次同步会覆盖。要改就改本地仓库，提交后同步。
- 若改了 `config.yaml` 的**结构**（新增配置项），需要手工在 150 的 `/root/kunyu-app/config.yaml` 补对应键（同步不会覆盖它）。

核对三处一致：

```bash
git -C D:/agent/kunyu-ai-host rev-parse HEAD
ssh kuntai 'cat /root/kunyu-app/VERSION'
# 期望三者相同（GitHub main 用 git ls-remote 或网页核对）
```

## 3. 150 运行时要点（踩过的坑）

- **编导台入口（2026-12-10 起）**：`/console.html` 是跳转页，默认落到新版 `web/console-next.html?rehearsal=1&remote=1`（真实播控）。旧界面保留在 `/console-legacy.html` 作为回滚；`console-notion-demo.html` 只做兼容跳转。新版页面未接管播控时全部写入按钮只读，接管后才写 Show Control；关闭页面自动交还租约，刷新自动接回。进页时若播控空闲，页面会主动弹一次「接管并占用播控？」（`#takeoverPrompt`，确认即 `lease_acquire`；选「先只读查看」不再重复弹）；若已被别的编导占用则不弹窗，只在条上显示「交接控制」按钮。
- **编导台进页第二步（2026-12-10）**：接管成功后若数字人画面没连上，会再问一次（`#avatarPrompt`）。舞台页在线时直接发 `avatar_start` 并跳到「信号源 → 数字人主持」；舞台页离线（控制台没有接收方）时给「打开舞台页」，复用窗口名 `kunyu-flow-stage` 打开/聚焦 `index.html`，舞台一上线自动补 `avatar_start`。`index.html` 是唯一舞台页（`show-agent` 只挂在它上面），控制台不能绕过它单独连数字人。数字人面板的状态按 `stage.online + avatar.conn` 实时刷新，不再只读 `desired`，也不会在舞台离线时显示“画面已连接”。
- **会议主线（2026-12-10）**：五页顶部共用 `nav[data-meeting-flow]` 流程条（`web/assets/js/meeting-flow.js` + `meeting-flow.css`），主线为 **① 编排节目单 kickoff → ② 议程彩排 meeting-agenda → ③ 接管播控 console → ④ 开会大屏 index → ⑤ 纪要 minutes**；`host.html` 是听会/答疑/结束会议的主持控制页，作为辅助入口不挂流程条。流程条只读 `/api/show/state` 与 `/api/host/status`，不持租约、不写 ShowState；内嵌模式（`?embedded=1` / `?desk=1`）不显示。流程条右侧有「← 上一步」与「下一步」，已走过的步骤可点回看，更后面的步骤只显示状态；回退带 `?from=<当前步骤>`，kickoff/agenda 据此从 `sessionStorage` 恢复上次交接的运行单，回退到播控/大屏时按窗口名复用已开标签页，不重开一页顶掉正在播的画面。kickoff 新增「带去议程彩排 →」写 `kunyu.meeting-agenda.incoming` 后跳 `#handoff`，原「交给正式编导台 →」保留为直达捷径。细则与交接键见 `docs/MEETING-MAINLINE.md`。
- **会议议程交接（2026-12-10）**：`console.html`/`console-next.html` 收到 `?agenda=handoff` 不再展开编导台里的议程嵌入卡，直接跳 `meeting-agenda.html#handoff` 全页编辑（交接单放在一次性 `sessionStorage(kunyu.meeting-agenda.incoming)`，不塞进地址栏）；议程页「交给正式编导台」写回 `kunyu.console.agenda` 并回 `console.html?agenda=loaded`，编导台启动时强制载入一次后把参数从地址栏移除（刷新以本页草稿为准）。
- **议程「一次播完」（2026-12-10）**：议程页/编导台嵌入卡新增「一次播完（不逐项确认）」。空闲时点击会以自动推进模式开跑；在「等待人工确认」时点击则从当前环节起改为自动推进。有串词的播完自动继续，空串词环节直接跳过；仍可随时「人工接管」。常规「开始本机彩排」保持原样（嘉宾/茶歇/问答/机动仍需人工确认）。实现见 `meeting-agenda-runner.js` 的 `autoAdvance`/`playThrough`。
- **议程彩排数字人（2026-12-10）**：独立打开 `meeting-agenda.html` 彩排时，`POST /api/agenda/video` 用节目音色合成 WAV 再交 18830 `/render` 成带 AAC 音轨的 MP4，页面 `<video>` 直接播放（口型与声音同源），字幕按串词文本叠在画面底部。默认静音只关声音，画面/口型/字幕照常。`host.runner` 处于 `discussing/closing` 时接口 409，页面退回 `POST /api/tts/preview` 音频彩排，避免抢现场播报的渲染队列；内嵌编导台不重复渲染。
- **新版编导台隔离彩排**：`venv/bin/python scripts/rehearsal_server.py --host 0.0.0.0 --port 18127`，独立状态目录 `test-artifacts/rehearsal/`，不读写 150 正式节目；地址 `https://<host>:18127/console-next.html?rehearsal=1&remote=1`。该实例没有数字人/Avatar 会话，说话/打断/上传音频会返回 409。
- **新版已接**：播出/待播、上屏/回切、安全画面与长按静音、输出开关（声音/字幕/大屏/录制）、节目形象启用（`/api/avatar/activate`）与音色（`/api/programme`）、文字屏幕资料与演示文稿（`graphic_*`/`deck_back`）、说话/打断/音频上传、运行单面板（`#meetingAgenda`）、上线预检、会议状态、事件日志（`/api/show/audit`）、服务器指标（`/api/admin/metrics`）。
- **画面类型含 PPT（2026-12-10）**：新版台编辑单个环节时，「画面类型」新增「演示文稿（PPT）」；按环节添加/选择 PPT、选页送入待播，确认上屏走 `graphic_take`，大屏按 `graphic.program` 显示同一页；播出条 `pgPrev`/`pgNext` 直接发 `graphic_page` 给后台翻页。回归：`tests/test_console_rehearsal.py::test_screen_type_deck_takes_air_and_pages_from_console`、`tests/test_presentation_workflow.py::test_screen_type_deck_goes_to_stage_and_pages_from_console`。
- **新版会议控制（2026-12-10）**：工具页「会议主持」卡在开会时显示「下一项」「结束会议」，对应 `POST /api/host/advance`、`POST /api/host/close`（走 `brain.advance` / `brain.close_meeting`）。实测按钮推进 0→1、按钮结束出纪要，纪要含 `[advance]`/`[closing]`。
- **新版文稿/形象/移动端实测（2026-12-10）**：生产上传 2 页 PDF 后预览→上屏→翻页→回切→撤下全部 applied；「启用此形象」对当前形象返回 `changed:false` 且不重启渲染；形象切换受模板可渲染限制（当前仅 `tpl_stage_man_illustrated` 可渲染），其余形象会 400，属产品限制。390×844 下工作区与工具页横向溢出 0。
- **音画实测与基线恢复（2026-12-10）**：生产从 T13 暖光女主持 + `zh_spark_yanglan` 恢复到批准基线 **T16 `tpl_meeting_room_man` + `zh_meet_m01`**（工具页「呈现基线」可一键恢复）。`tests/tools/av_sync_gate.py --id AVSYNC-COMMERCIAL-20261210B`：**14 PASS / 0 FAIL / 2 REVIEW / 1 SKIP**，frame media offset p50 **-22.9ms**、p95_abs **43.3ms**、drift 61.9ms、slope -3.3ms/min，元素偏移 35ms，丢帧 0，29.35fps；REVIEW 为嘴部包络弱相关与浏览器 rVFC 采样稀疏。门禁注意：`--components` 的 `tts.duration` 有抖动（首跑 17.4% FAIL、重跑 PASS）；`--e2e` 两次均缺 `host_speech.final_to_audio_s` 观测（E2E FAIL），需单独补测后再用于发布门禁。
- **操作员麦克风验收（2026-12-10 用户选择先跳过物理麦）**：150 无声卡，物理麦克风只能在操作员机器上跑；步骤与一键证据校验见 `deploy/docs/OP-MIC-CHECK.md`（`scripts/check_meeting_evidence.py`，PASS 退出码 0）。
- **浏览器麦克风实测（2026-12-10）**：host.html 用 Chromium 假麦克风（`--use-file-for-fake-audio-capture`，16.96s 片源）走真实 `getUserMedia → /api/host/audio` 链路；`capture=browser`、WS 帧 2261，ASR 转写「鲲语，请问联调验收具体定在什么时候？」，主持 `[answer]` 回应，结束出纪要（抽取模式 llm，失败 0）。片源循环会导致重复转写/重复回答，属假设备副作用。
- **形象切换实测（2026-12-10）**：新版台「更换形象 → 启用此形象」把生产从 T04 切到 T16（`/health` 380 帧）再切回 T04（95 帧），舞台保持在线、applied revision 追平；`/api/avatar` 的 `renderable` 只表示“已加载”，模板库形象都可通过 `/api/avatar/activate` 热切换，面板文案已改为「可切换/仅预览」。
- **真实文档资料包（2026-12-10）**：用 pandoc 生成 `kb_doc.docx`（含“联调验收定在周三下午三点，张伟负责权限与审计”等事实），`POST /api/kb/upload` 到 meeting_id `mainconf-20261205`；KB ready、3 chunks；新版台检索同一问题返回 `found`，引用 `kb_doc / 时间与分工`，送入预览后 citations 保留。
- **新版纪要入口**：工具页「会议纪要」卡直接读 `/api/host/minutes/list`，提供「打开最近纪要」（`/minutes.html?file=<md>`）和「纪要列表」；预检/会议状态/审计也在工具页，打开期间自动刷新。
- **说话/打断的降级**：舞台页未声明会话（观众页没绑定会议）时，新版台自动改用 `/api/host/speak`、`/api/host/interrupt`，不会只报 409。
- **新版全链路实测（2026-12-10，150 生产）**：host.html 打开画面后用 wav 片源起真实听会；新版台完成接管→应用待播→上屏（applied 287）→发送播报→打断→安全静音→恢复→停止出纪要。纪要含 ASR 转写、`[yield]` 让话、`[answer]` 主持回应与资料缺口，文件 `meeting_host/minutes/20261210-162236-049120.md`，入口 `/minutes.html?file=20261210-162236-049120.md` 返回 200。
- **说话/打断的前提**：要有舞台页声明会话（先开会/连上数字人），否则返回 409「舞台页尚未声明会话」，不是新版台本身的故障。


- **输出帧率**：`.env KUNYU_RENDER_FPS` 必须等于渲染单元 `MUSETALK_FPS` 与 `/health` 报的 fps（当前 30）；不一致会让画面跑快/跑慢。由 `scripts/agent_text_gate.py` 自动核对。

- **单会话闸门**：同一时间只允许一个页面连 8010（第二个页面会被拒），刷新/切页走 resume 重绑，不新建渲染线程（详见 `deploy/docs/PITFALLS.md`）。

- **HTTPS 自签证书**：浏览器采集（麦克风/系统音频）要求安全上下文，必须用 `https://` 或 localhost 隧道访问，`http://IP` 下 `navigator.mediaDevices` 不可用（详见 `deploy/docs/PITFALLS.md`）
- **浏览器收音**：150 没有声卡，页面用 `getDisplayMedia`（电脑声音，共享时必须勾选“分享系统音频”）或 `getUserMedia`（麦克风）采集，经 WebSocket `/api/host/audio` 推 16k PCM（详见 `deploy/docs/PITFALLS.md`）
- **收音准确率/长稳（2026-12-05 实测）**：`MAX_SPEECH_FRAMES=180` 硬切已加 `HOST_ASR_SPLIT_OVERLAP_SEC=0.5` 尾部重叠+去重，20 组片段噪声/混响 CER 降 1.6–2.3 个点（详见 `deploy/docs/PITFALLS.md`）
- **ASR 修复门禁缺口（2026-12-05，P0）**：`host/kuntai_asr.py` 的 18s 重叠修复已部署到 8010，但**没有跑 §8 的五道性能门禁、没有 GATE.md**（详见 `deploy/docs/PITFALLS.md`）
- **一个节目、多观众（2026-12-07）**：8010 只保留一路数字人渲染（`session_manager` 里的节目会话），所有页面通过 `MediaRelay` 订阅同一路音视频（详见 `deploy/docs/PITFALLS.md`）
- **舞台页 / 观众屏（2026-12-10）**：`/api/show/ws` 分两个角色——`role=stage` 是唯一写入舞台页（执行命令、回传监视帧、拥有大屏/声音输出，同一时间只认一个）；`role=viewer` 是只读观众屏，收同一份 ShowState 显示名牌/资料/字幕/安全画面，但不执行命令、不报帧、不占舞台位。舞台页离开 5 秒后服务端给观众屏发 `promote`，可见页才去接管；现役页在后台（`viewport.visible=false`）时新可见页可直接接管。`index.html` 被 4008/4009 拒绝后自动转观众屏，不再空白待命。详见 `deploy/docs/PITFALLS.md`。
- **音色库（8002）持久化**：`/root/prod/start_all.sh` 启动成功后自动跑 `python3 scripts/seed_voices_8002.py`（只补缺失音色并校验 `config.yaml` 的 `REF_FILE`（详见 `deploy/docs/PITFALLS.md`）
- **不要 `docker restart prod-tts`**：（2026-12-07 实测）：容器 entrypoint 是 `sleep infinity`，`docker restart` 只保留容器文件系统（speaker cache 在），**不会自动拉起 vLLM**（详见 `deploy/docs/PITFALLS.md`）
- **TTS 防卡顿配置**：不要改回纯流式/1.28 以下（详见 `deploy/docs/PITFALLS.md`）
- **渲染延迟（2026-12-07：30fps + 音画屏障）**：**首片 PCM 必须等 `/render` 返回后才交给 pacer**（`REMOTE_RENDER_AUDIO_FIRST_DECODE_LEAD=0.2`（详见 `deploy/docs/PITFALLS.md`）
- **发布前话音同步门禁（2026-12-08）**：`drop` 在 TTS/渲染迟到时按解码时刻丢帧，冷 TTS 可整片丢光（`video frame drops=42/42`），浏览器 30fps 实际是保持帧、嘴唇冻结，但元素偏移仍恒定 27–29ms（详见 `deploy/docs/PITFALLS.md`）
- **嘴型/清晰度修复（2026-12-08）**：长句首片只等 0.2s 导致第 2/3 片迟到（详见 `deploy/docs/PITFALLS.md`）
- **固定话术缓存（2026-12-06 / 2026-12-08 T16）**：换音色/形象必须 `deploy/agent/deploy.sh prebuild-cache` 重建，缓存 key 含 voice/avatar/pipeline（详见 `deploy/docs/PITFALLS.md`）
- **aiortc 依赖必须锁版本**：（150 venv）：`aiortc==1.15.0`、`av==17.1.0`、`pylibsrtp==1.0.0`、`aioice==0（详见 `deploy/docs/PITFALLS.md`）
- **卡 6 首启超时**：`musetalk-render` 首次加载偶发 `Vector core execution timed out (507034)`，sy（详见 `deploy/docs/PITFALLS.md`）
- **LLM**：完整回答原子写入 `meeting_host/chat/last.json`，`GET /api/host/last-chat` 读取，编导台「屏幕资料 → 抓取最近答疑」回退到它（只显示不朗读）（详见 `deploy/docs/PITFALLS.md`）
- **数据位置**：纪要 `meeting_host/minutes`（详见 `deploy/docs/PITFALLS.md`）
- **管理后台监控**：`host.html` 每 5 秒把浏览器侧 `getStats()` 摘要 POST 到 `/api/host/webrtc-stats`（详见 `deploy/docs/PITFALLS.md`）
- **数字人模板库（2026-12-07）**：`wave_stage_man` v4 保留回滚（详见 `deploy/docs/PITFALLS.md`）
- **远程编导台 / Show Control v1（2026-12-06）**：`/console.html` 为权威演出控制面（ShowState revision + 租约 + 幂等命令 + 审计 + Program（详见 `deploy/docs/PITFALLS.md`）
  - **2026-12-08 韧性修正**：`stage.online` 改为 WS 连接态（心跳旧显示「画面暂停」，`stage.stale` 才是心跳旧）（详见 `deploy/docs/PITFALLS.md`）
- **屏幕资料侧栏（2026-12-07，2026-12-08 改为广播图形层）**：数字人仍只念 speech-first 摘要，字幕/TTS 不变（详见 `deploy/docs/PITFALLS.md`）。**2026-12-10 起跟随主题 + 按“是否遮挡画面”分两种面色**：浮层（默认/`is-over`/大屏/主持全屏）盖在视频上，用半透明烟熏玻璃（深色 `rgba(13,14,18,.65)`、浅色 `rgba(250,251,253,.68)`）+ 16px 背景模糊 + 上沿内高光/大软投影拉开层次（不支持 backdrop-filter 的浏览器自动退回 0.84/0.88 的厚底）；两栏（`is-docked`）、整屏（`is-full`）、手机 sheet 不挡画面，直接用页面自己的面色（`--kt-surface-solid` / `--kt-page-bg`）。**待机海报态例外**：海报（`#videoEmpty` 没有 `.hide`）还在时画面上是整幅品牌海报、没有数字人可让位，`is-docked` 按浮层玻璃呈现（`#videoFrame:has(.video-empty:not(.hide))` 覆盖令牌）。**不要用 `#btnStart` 判断**：连上渲染后按钮先隐藏、海报要等首帧才退场，那段时间正是首页最常被看到的状态。两栏高度**随内容**（早先 `top`+`bottom` 同时固定会撑成满列、4 行表格下留一大片空白）；广播字号按面板宽度 clamp（两栏 15–20px、宽表 14–18px，肩上浮层 15–18px），`is-over.has-wide-table` 加宽到 `min(46%,560px)` / `min(44vw,760px)` 以免第四列被裁。**2026-12-10 视觉改版**：头部去掉全大写英文眉题（Screen material），收成一行四件（标题 / 类型 / 同步状态 / 关闭钮），标题与正文共用同一条左网格线；类型前用 1px 发丝线分隔，不再有第二条状态行。面板 26px 大圆角 + 1px 发丝描边 + 上沿镜面高光 + 大而软的投影；品牌红只留 5px 同步呼吸点和标题下 16×2px 短线（不再有贯穿全高的信号轨）。新资料上屏时头部下沿发丝线亮一次红（`is-updating`），正文按块 40ms 递进入场。`stage-sidebar.js?v=` 同步 bump。令牌 `--ss-o-*`（浮层）/`--ss-s-*`（实体），对比度门禁 `tests/test_index_stage_sidebar.py`（浮层 0.55≤α<1 且正文 ≥7、表头 ≥4.5（α<0.8 必须同时有 backdrop-filter 模糊）；两栏 α=1 且等于页面卡片色；待机下两栏为半透明）。改 CSS 同步 bump `web/index.html`、`web/host.html` 的 `stage-sidebar.css?v=`。
- **会议收尾自动清场（2026-12-10）**：`MeetingEndWatcher`（`server/show_routes.py`）每 2s 只读 `host.runner.runner.brain.state`；会议 `closing`→`closed`（或 runner 换/清 brain）后调用 `ShowState.reset_after_meeting()` 撤下 `graphic.program`/`previous_deck`，把 `lower_third`/`qa_card` 退回 `avatar_live` 并下发舞台。`holding`/`emergency_line`/`blackout` 和编导 `preview` 不动。舞台刷新/多观众仍从同一份 ShowState 恢复，所以收尾后刷新不会再带出上一场的屏幕资料/名牌。**编导推屏的内容不做“无人控台自动清场”（2026-12-10 用户明确要求）：即使关掉编导台/大屏页，桌面上的名牌与屏幕资料也保留在 ShowState 里，重新打开 `index.html` 照常恢复。**验收 `tests/test_show_state.py::test_reset_after_meeting_clears_material_and_name_card`、`tests/test_show_routes.py::MeetingEndWatcherTest`。
- **编导台视觉基线（2026-12-07 用户选定 / 2026-12-08 已合并）**：方向：科技演播室、常暗监视墙、信号源机架、HUD、切播台（FTB/PANIC 按住）、运行单、事件日志、帧跟踪（详见 `deploy/docs/PITFALLS.md`）
- **本机 8010 启动**：`powershell -ExecutionPolicy Bypass -File scripts/start_windows.ps1 -A（详见 `deploy/docs/PITFALLS.md`）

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

真实会议验收：浏览器打开 150 的 `host.html` → 打开画面 → 收音设置选电脑声音 → 开始听会（共享屏幕并勾选音频）→ 说话看转写/主持回应 → 结束出纪要。录屏/录音文件在 150 的 `data/record/`。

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

`scripts/ci.sh` 每段打印累计耗时与总耗时，不需要另外掐表。

- **GitHub 层只跑免服务用例**：不装 torch、不连 8010/8001/8002/18830/18010。新增模块进 `ci_static_modules.txt` 前，先在裸 venv 验过（`python3 -m venv /tmp/cienv && /tmp/cienv/bin/pip install aiohttp`，跑通再登记）。
- **node 套件是纯标准库 `node --test`**，对应 Python 包装器（`test_stage_edges`/`test_stage_open_deadline`/`test_console_director`/`test_host_first_frame`）继续负责把它们接进 discover。
- **发布代理已接文档门**：`release_agent.py` 的 `fast()` 每 PR 跑 `agent_text_gate --refs-only`，`release_verify()` 跑全量。线上 unit 的 `KUNYU_RELEASE_BASELINE` 必须等于 AGENTS §8 的唯一基线（`tests/baseline/20261208_t16_30fps`）；2026-12-10 修过一次漂移（曾有 unit 覆盖成 `20261206_m01`）。
- **测试分层与清理原则**：`tests/README.md` 列了各层清单；删除测试必须有证据（目标页面/控件已删、夹具文件不存在、被新用例完全覆盖）。只压 `console-legacy.html` 的用例**保留**——旧页是文档写明的回滚入口，删了等于回滚无回归。

## 5. 回滚

- 回退到本机演示：浏览器改开 `http://127.0.0.1:8010/host.html`（本机 8010 仍在跑）。
- 停 150 应用：`ssh kuntai 'systemctl stop kunyu-app'`；恢复：`systemctl start kunyu-app`。
- 代码回滚：本地 `git revert <commit>` → 提交 → `bash scripts/sync-150.sh`（会重新覆盖并重启）。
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

