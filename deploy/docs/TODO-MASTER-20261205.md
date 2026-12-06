# TODO 总账 / 有效性分析与整合（2026-12-05）

> 用途：把分散在多份 TODO/交接文档里的未完成项去重、核对、合并为唯一执行清单。
> 性质：只读核查 + 文档整合；**未改生产、未重启、未跑门禁**。
> 核查时间：2026-12-05 16:10–16:25 UTC，核查对象：150（192.168.41.150）。
> 来源：`TODO-20261205.md`、`TODO-CLOSEOUT-20261205.md`、`VOICE-LIBRARY-TODO-20261205.md`、`GAPS.md`、`HANDOFF-20261205.md`、`HANDOFF-PERF-20261205.md`、`HANDOFF-20261205-ONECLICK-CAPTURE.md`、`GATE-DEBT-20261205-SPEECH.md`、`MONITOR-P1-GATE-20261205.md`、`OPTIMIZATION-DECISIONS-20261205.md`、`EXTERNAL-PATH-TUNNEL-20261205.md`、`LLM-TUNING-20261205.md`、`TTS-TRIM-20261205.md`、`DELTA-REVIEW-20261205.md`、`RELEASE-0.1.0-20261205.md`、`presentation-20261205/`。
> 说法优先级：本文件 > 旧 TODO；但生产事实仍以现场只读核查为准。

## 0. 结论先行（v0.1.1 补丁发布后，2026-12-06）

1. **发布门禁已全绿**：全量 unittest 815 tests OK（4 skipped）；dry-run PASS；unit `v010_unit_f03` PASS；components `v010_components_f03` PASS（TTS WARN 无 FAIL）；E2E-A `v010_e2e_a_clean` PASS（final 0.234s/opening 0.197s）；E2E-B `v010_e2e_b_clean` PASS（final 0.225s/opening 0.207s）。
2. **f03 音色/缓存/基线已闭环**：TTS 时长基线按 `BASELINE-CHANGE-VOICE-F03-20261205` 迁到 f03；旧 ref1 基线保留。f03 固定句缓存已重建 33 条（含 1 条 E2E 实际答案变体），生产 cache 现为 33 f03 + 32 ref1。
3. **E2E 指标口径已闭环**：用 `KUNYU_E2E_PCM_TIMING=1` 的接收端 PCM 时钟计算 `final_to_audio`，缓存命中不再因无 render 日志而为空；E2E-A/B 均 0 FAIL。
4. **源码/仓库已闭环**：150 本地 release commit、GitHub `main` 发布快照、完整历史分支、`v0.1.1` tag；worktree 干净，root/web `VERSION=v0.1.1`。
5. **仍属 v0.1.x 的遗留**：P1-2 文本保真已修、P1-4 改写 timeout 已降；声纹 API 无鉴权、真实 Windows/60min 未验收、8002 无 healthcheck、旧 app/隧道未清理仍未闭环。

## 1. 现场快照（2026-12-05 16:10–18:05 UTC）

| 项 | 实测 |
|---|---|
| 服务 | `kunyu-app` active（15:11:28 启动）；`musetalk-render` active |
| 代码 | 发布版 `v0.1.1`（补丁）；root/web `VERSION=v0.1.1`（两者一致）；当前 HEAD 以 `git rev-parse` 为准 |
| 工作树 | 发布提交后干净；运行代码/gate artifacts/文档已分提交；bundle 见 `/root/kunyu-backups/kunyu-150-main-*.bundle` |
| GitHub | **已打通**：远端 `main` = 发布快照（保留远端 `config.yaml`/`data/avatars/.gitkeep`），`v0.1.1` tag；备份分支 `deploy-150-20261205`/`deploy-150-backup` = 完整 150 历史 |
| 同步副作用 | 切分支时远端旧 `config.yaml` 曾覆盖 150 生产配置；已从 13:39 的 f03 备份恢复（`REF_FILE=zh_meet_f03`、prebuffer 2.5、llm qwen4），服务未重启，运行态未受影响 |
| 8010 | HTTP 200；`running=false`、`error=null`；服务 active（15:11:28 启动，未重启） |
| 8002 | 20 个音色；默认 `zh_meet_f03`；`zh_female_ref1` 已退役/不在列表 |
| 固定句缓存 | 生产 cache 65 个 clip：**33 f03 + 32 旧 ref1**；E2E-A 9/9 命中；旧 ref1 保留作回退 |
| TTS 基线 | `tests/baseline/20261205_qwen4_f03/tts.json`（`REF_FILE=zh_meet_f03`）；旧 ref1 基线保留 |
| 门禁 | 全量 unittest **815 tests OK（skipped=4）**；dry-run **PASS**；unit `20261205_v010_unit_f03` **PASS**；speech `20261205_v010_speech` **PASS**；components `20261205_v010_components_f03` **PASS（TTS WARN）**；E2E-A `20261205_v010_e2e_a_final` **PASS（9/9）**；E2E-B `20261205_v010_e2e_b_final` **PASS（8/9+1 live）** |
| 旧 E2E PASS | `action_e2e_a_trim_all` 13:29、`action_e2e_b` 13:34；默认音色 13:36 才改 f03，**不能当当前证据** |
| 旧 app 实例 | 8015（06:06 起）、8016（11:38 起）仍在跑；8020 已在 E2E 后停止 |
| 其他负载 | 16:10 的 `qwen4-opt-static-c8` 已退出；当前 load ~10 |
| 8002 可靠性 | `prod-tts` `restart=no`、无健康检查；11:32 曾出现容器 Up 但 vLLM 进程 dead |
| 监控 | `/api/admin/metrics`、`/history`、`/health/live`、`/health/ready` 均 200；history 已有 181 个样本、约 2 小时（不是 24h） |
| 声纹 API | `/api/host/voiceprints`、`/api/host/speaker-labels` 均 200（旧文档说的 404 已消失） |
| 外网隧道 | `kunyu_path_proxy.py`（18081）与 SSH `-R 18090` 仍在跑；口令在 `/tmp/kunyu_proxy_creds` |

**有效性统计**：非演示文档共 109 个未勾选 checkbox（含 `RUNBOOK.md` 10 个操作 checklist），24 个已勾选；去重后约 30 个真正需要跟踪的条目；`presentation-20261205/` 另有 42 个 1228 演示 checklist，单独成轨。

## 2. P0 — 阻断同步/发布（4 组）

> **2026-12-05 18:05：4 组已全部闭环**（源仓/GitHub、f03 voice/cache/baseline、五道门、E2E 指标口径）。下面保留问题描述与验收命令作为历史记录。

### P0-1 源仓回填、GitHub 备份、VERSION 一致

**为什么仍有效**
- 150 工作树有 15 个已跟踪修改 + 59 个未跟踪文件；`sync-150.sh` 用 `git archive HEAD` 覆盖，会丢掉这些改动。
- 150 还有只存在于本机的提交（`9712c9b` 及之前若干提交），GitHub 推送被拒，Windows 源仓拿不到。
- `sync-150.sh --check` 只比较“Windows HEAD vs 150 `VERSION`”；当前 150 `VERSION` 落后于 150 实际 HEAD，**如果 Windows HEAD 正好是 `4b5b73a` 会误报 IN SYNC**，随后 sync 会用旧代码覆盖 150。

**动作**
1. ~~用户把 150 deploy key 加到 GitHub（`Settings → Deploy keys`，勾 write）~~ **已完成**：key `SHA256:FDxn…` 生效；`git push backup` 成功。远端 `main=84618fd`、备份分支 `deploy-150-20261205`/`deploy-150-backup`=`f3a0fb8`。仍需 Windows 源仓 fetch/merge，不能把 150 快照当唯一真身。加不上时用 `git bundle` 离线搬运：
   ```bash
   git -C /root/kunyu-app bundle create \
     /root/kunyu-backups/kunyu-150-$(date +%Y%m%d-%H%M).bundle main
   ```
   bundle 同时把未提交改动另存为 patch（`git diff --binary` + `git status` 清单），否则 bundle 只含已提交部分。
2. 在 150 分批 commit（本地提交，不需重启）：
   - 运行代码：`avatars/remote_m150_avatar.py`、`host/brain.py`、`host/speech_first.py`、`tts/base_tts.py`、`tts/speech_text.py`、`server/routes.py`、`server/voiceprint_routes.py`、`server/voiceprint_store.py`、`web/host.html`、`web/assets/js/caption-text.js`、`web/index.html`；
   - 测试/工具：`tests/test_remote_m150.py`、`tests/test_index_voice_select.py`、`tests/test_tts_markdown_clean.py`、`tests/test_caption_text_js.py`、`tests/test_speech_first.py`、`tests/test_speech_gate.py`、`tests/test_voiceprint_*`、`tests/speech_corpus.py`、`scripts/prepare_idle_action.py`、`scripts/speech_gate.py`、`scripts/optimization_gate.py`；
   - gate artifacts（`tests/baseline/gates/20261205_*`、`SPEECH-GATE.*`）与新文档。
3. ~~推 `main:deploy-150-backup` 或新建 `deploy-150-20261205`~~ **已完成**；Windows 侧仍需 fetch/merge，**不要按顺序重放 `deploy150/git-backup/patches/` 旧补丁**（已落后于生产树）。远端 `main` 是快照同步 commit（保留远端 `config.yaml`），不是 150 历史；完整 150 历史在 `deploy-150-20261205`。
4. 合并后统一更新根 `VERSION` 与 `web/VERSION` = 新 HEAD；重新生成 `kunyu-150-merge-20261205.patch`（`--binary`，排除 `deploy150/`）。
5. 之后才允许从 Windows 跑 `bash scripts/sync-150.sh --check`；确认差异是预期再 sync。

**验收**
- `git -C /root/kunyu-app status --porcelain` 只剩部署专属/未跟踪产物；
- GitHub 上能看到备份分支，Windows `git rev-parse HEAD` 含 150 的提交；
- `root VERSION == web VERSION == HEAD`；
- `sync-150.sh --check` 输出 IN SYNC（在回填完成后）。

**来源**：`TODO-20261205` P0、`TODO-CLOSEOUT` P0、`VOICE-LIBRARY-TODO` P0、`HANDOFF-20261205` P0-2/3、`HANDOFF-PERF` #1、`GAPS` 9、`OPTIMIZATION-DECISIONS` #1、`MONITOR-P1-GATE` 上线前。

### P0-2 定 voice/cache/基线，处理 f03 的 gate 缺口

**为什么仍有效**
- 生产 `config.yaml` 已是 `zh_meet_f03`，但 32/32 缓存、TTS 基线、旧 E2E 证据全部是 `zh_female_ref1`。
- `scripts/optimization_gate.py` 的 `voice_change` 只支持 `BASELINE_TTS_PROFILE=prod_qwen` 和 `VOICE_CHANGE_PROFILE=matcha_zh_baker`；**f03 没有对应 profile**，`voice_ab_signoff.json` 也不存在。
- `151825` 以 `prod_qwen` profile 测 f03，等价于拿 ref1 基线评 f03，TTS FAIL 不能直接归因代码或环境。

**决策已定（2026-12-05 16:30，用户授权 agent 决定）：采用方案 A，保留 f03。** **18:00 已执行**：TTS 时长基线按 `BASELINE-CHANGE-VOICE-F03-20261205` 迁到 `20261205_qwen4_f03`；f03 固定句缓存重建 32 条，生产 cache 现为 32 f03 + 32 ref1；components/E2E-A/B 均 PASS。下面方案 B 只作为回退保留。

**方案 A（保留 f03，维护现方案）**
1. 用 `avatars.fixed_cache_build`（单条 clip，`--voice zh_meet_f03`）或现有批量缓存构建入口，把 32 条固定句/9 条 E2E 文本逐条重建；验证 `meta.json` 32/32 = f03。
2. 给 gate 增加 f03 支持，二选一：
   - 新增 `--tts-profile`/voice-change profile（代码改动，需 unit gate）；或
   - 按 `BASELINE-POLICY.md` §4 提交 `BASELINE-CHANGE-<date>.md`，记录“TTS 基线随默认音色从 ref1 迁到 f03”，附实测样本、旧/新阈值、批准人。
3. 生成 `optimization/voice_ab/voice_ab_signoff.json`：字段 `approved_by`、`approved_at`、`baseline`（profile=`prod_qwen`，audio=旧参考音）、`candidate`（audio=f03）、`audio_hashes`（两个 WAV 的 sha256）、`notes`；需用户批准。**注意现有校验要求 `candidate.profile == matcha_zh_baker`，f03 会被判错**；所以必须先完成第 2 步的 f03 profile 扩展，或改走 BASELINE-CHANGE 流程。signoff 只豁免旧音色相似度，**不豁免 CER/时长/gap**。同时记录用户批准 f03 作为默认音色的来源/授权。
4. 空闲窗口跑旧参考音 vs f03 的延迟 A/B（`optimization/tts/bench_tts.py --voice … --reps 3`），比较 `prebuffer_ready_s.p50`、`max_chunk_gap_s.p90`，给 `151825` 的 TTS FAIL 归因。
5. 重建开场/收尾/advance/time_check/prompt/answer 缓存后，确认无 ref1 clip 被命中。

**方案 B（回滚 ref1，仅作回退）**
- 恢复 `/root/kunyu-backups/config-voice-change-20261205-133630/config.yaml`（REF_FILE=ref1）；
- `bash /root/prod/seed_voices.sh` 重灌 ref1；重启 8010；旧缓存/旧基线可复用。
- 代价：ref1 已退役、用户此前的音色库工作作废；不推荐，除非用户明确要求。

**验收**：缓存 voice=f03；gate 的 voice/baseline 元数据与实际一致；TTS components PASS（或已批准的 BASELINE-CHANGE 生效）；A/B 证据落盘。

**来源**：`TODO-20261205` 声纹/P0 语音节、`TODO-CLOSEOUT` P0 voice/cache + 默认音色审批 + 旧参考音 A/B、`VOICE-LIBRARY-TODO` P1 默认音色、`GATE-DEBT` §3/4.1、`LLM-TUNING` TTS 结论。

### P0-3 补跑五道门禁（正确基线 + 干净窗口）

**为什么仍有效**
- 最新 components `20261205_151825` FAIL；E2E-A/B 换音色后未跑；ASR 18s overlap、avatar/action、speech-first/speech_text、声纹 DB 都没有完整 gate artifact。
- 确实存在 `20261205_130015` / `20261205_multiagent_components_qwen4` 的 components PASS，但都在 **13:36 改默认音色 f03 之前**；换音色后的 `20261205_final_components`（13:47）与 `151825`（15:21）都 FAIL。`20261205_c1_static_gate`（15:47）只是 LLM 单组件候选门，不能替代五道门。
- `151825` 的 LLM FAIL 是基线错误：用了 `20261204_full_clean`（qwen35b）而不是已批准的 `20261205_qwen4_full_clean`（TTFT 阈值 0.3105）。按后者 0.2264 应 PASS；重跑必须换基线。
- TTS 两个 FAIL 需要先由 P0-2 定 voice/baseline，否则会继续复现。

**顺序（环境空闲后独占执行）**
```bash
cd /root/kunyu-app
# 1) dry-run
venv/bin/python scripts/optimization_gate.py --dry-run \
  --baseline tests/baseline/20261205_qwen4_full_clean

# 2) unit（含 speech/theme/voiceprint 静态）
venv/bin/python scripts/optimization_gate.py --unit-only \
  --baseline tests/baseline/20261205_qwen4_full_clean \
  --timestamp 20261205_master_unit

# 3) components（先用 qwen4 基线；TTS 需 P0-2 完成）
venv/bin/python scripts/optimization_gate.py --components asr,tts,llm,render \
  --baseline tests/baseline/20261205_qwen4_full_clean \
  --timestamp 20261205_master_components

# 4) E2E-A 全缓存（8020 必须按已定 voice/cache 重建）
BENCH_API=https://127.0.0.1:8020 KUNYU_E2E_PCM_TIMING=1 \
venv/bin/python scripts/optimization_gate.py --components e2e --skip-unit \
  --baseline tests/baseline/20261205_qwen4_full_clean \
  --target-final-audio 0.5 --target-opening-audio 0.5 \
  --timestamp 20261205_master_e2e_a

# 5) E2E-B 缓存 miss（删指定 KB answer clip，重启 8020 后再跑 3.2/0.5）
```

**环境前提**
- 无 live meeting / 无 8010 页面 / `running=false`；
- 8015/8016/8020 旧实例与外部 LLM 实验容器先确认归属并停掉（当前 `qwen4-opt-static-c8` 在跑，load 高）；
- 8010 残留的 `running=true` 状态先由用户确认结束或重启，不能带状态跑；
- 一次只跑一个 gate，不并行；E2E 用独立日志/独立缓存目录。

**产物**：`tests/baseline/gates/<id>.GATE.md`，0 FAIL；SKIP 写明原因；FAIL 不得同步/上线。

**来源**：`TODO-20261205` P0/P1 gate 节、`TODO-CLOSEOUT` P0 gates、`GATE-DEBT` §4、`HANDOFF-20261205` P0-1、`GAPS` 8、`MONITOR-P1-GATE` 上线前。

### P0-4 正式 E2E 指标口径（缓存命中 `final_to_audio`）

**为什么仍有效**
- 官方 gate 的 `host_speech.final_to_audio_s` 依赖 `[RemoteM150] chunk` 渲染日志；缓存命中句没有 render 日志，被排除，导致 `final_to_audio_p50=None` / FAIL。
- 同场 `utils.trace` 证据是 `opening 33.6–37.7ms`、turn `ASR final→webrtc_audio_start p50≈227–229ms`，与已接受的 opt_cache 0.142/0.220s 一致。
- 这是“指标口径”问题，不是性能回退；不能私改阈值，需要团队/用户批准。

**动作**
1. 二选一：把 gate 的缓存路径改为使用 `utils.trace` 的 `webrtc_audio_start`；或在缓存命中时补发可解析的 render/trace 标记。
2. 如改基线/口径，单独提交 `deploy/docs/BASELINE-CHANGE-<date>.md`（旧/新口径、样本、证据、批准人）。
3. 用新口径重跑 E2E-A/B，确认 `final_to_audio_p50` 不是 None。

**验收**：E2E-A/B 有有效数值；`BASELINE-CHANGE` 已批准；0 FAIL。

**来源**：`TODO-CLOSEOUT` P0 E2E 口径、`MONITOR-P1-GATE` 失败/阻塞 2/3。

## 3. P1 — 上线/现场验收（11 组）

### P1-0 上线前代码缺陷（来自 2026-12-05 16:24 delta 评审）

> 证据：`DELTA-REVIEW-20261205.md`；评审时 8010 在跑 live 会话，现已结束。以下 4 项是旧 TODO/交接文档没有覆盖的真实缺陷。

1. **声纹标签跨会议错标（P1-1，最高优先）**：`host/brain.py` 的 `status()` 不返回 `meeting_key`；`_state_payload()` 从 `engine.meeting_key` 取，但真实值在 `engine.store.meeting_key`，所以前端拿到的 `meeting_key` 永远为空；`speaker-labels` 只按 `meeting_id` 读，而 `meeting_id` 跨会议复用、`turn_id` 每场从 1 重置 → 新会议第 1 句会显示上一场第 1 句的说话人。已用 `/tmp/launch-delta/vp_xmeet.py` 复现。**2026-12-05 16:35 已修**：`status()`/`_state_payload()` 改用 `engine.store.meeting_key`；前端 `vpLoadLabels` 已有 `meeting_key` 时优先使用；`list_speaker_labels` 无参时返回 400（不再导出全会议标签）。新增 `tests.test_brain_rules.test_status_exposes_store_meeting_key`（15 项 PASS）与 `tests.test_voiceprint_store` 无参 400 断言（5 项 PASS）。仍需真实会议验证。
2. **speech_text 误伤正常文本（P1-2）**：`tts/speech_text.py` 的 `_MARKUP_ANY` 把单个 `< > ~ # * [ ] $` 当结构化，`needs_normalization` 命中后 `_scrub_output` 删符号；实测 `覆盖率>90%` → `覆盖率 90%`、`1000~2000` → `10002000`、`C#` → `C`、`a->b` → 整句 fallback。**2026-12-06 已修**：`_scrub_output` 把 `C#/F#` 转 `C sharp/F sharp`、数字区间转“到”、比较符转“大于/小于”、ASCII 箭头转“到”；`_is_diagramish` 只在 ≥2 个箭头时判图；新增 `test_speech_gate.test_prose_operators_and_sharp_names_keep_meaning`，speech gate PASS（58 tests）。
3. **声纹 API 无鉴权（P1-3）**：`/api/host/voiceprints`、`/api/host/speaker-labels` 无 token/session 校验；LAN 可读 192 维声纹（生物特征）、删共享声纹、读全会议标签。**2026-12-05 16:36 已加 `speaker-labels` 无参 400**；仍缺鉴权/租户/加密。至少复用单会话闸门或反代鉴权；写/删限本机或加 CSRF/来源校验；前端删除“只存本机、不上传”过期注释并在上传前征得同意。
4. **结构化答案多一次同步 LLM 改写（P1-4）**：`host/brain.py` 对所有 `needs_normalization` 答案调用 `_rewrite_for_speech`（timeout 6s），`ANSWER_WORKER` 单 worker 串行；一个含 `< > # * [` 的问题会额外最多 6s 才开口，并拖住后续答案。**2026-12-06 已缓解**：`_rewrite_for_speech` 默认 timeout 降为 3.0s（`HOST_SPEECH_REWRITE_TIMEOUT` 可覆盖）；P1-2 修复后普通文本不再触发改写。根治仍走 L0 structured output（backlog 1）。

**验收**：P1-1/P1-2 加单测/负样本并通过；P1-3 至少加读/写/删保护；P1-4 有超时/缓存证据；四项完成后重新跑 speech gate + unit gate。

1. **全量回归**：空闲窗口跑 `TORCH_DEVICE_BACKEND_AUTOLOAD=0 venv/bin/python -m unittest discover -s tests -t . -p 'test_*.py'`；记录通过/失败数。当前只做过 20–26 项相关回归，未形成全量结论。来源：`TODO-20261205` P1、`TODO-CLOSEOUT` P1、`EXPERIENCE-HANDOFF`。
2. **Windows/浏览器真机验收 20–30 分钟**：无麦走 `host.html` 电脑声音（共享系统音频）；有麦走采集器 zip（`?v=11`，sha256 `8280ee95…`）。覆盖设备枚举、开始采集、断流重连、4001 接管、会议未开始自动等待、结束退出；按 `SPEECH-TEST-CASES.md` 做一轮人工语音/字幕案例。来源：`TODO-20261205` P1、`HANDOFF-ONECLICK` §7、`VOICE-LIBRARY` P1、`SPEECH-TEST-CASES`。
3. **真实 60 分钟会议长稳**：记录 ASR 空转写率/p95、主持人播报时 `_gated_frame` 置零时长、render HBM/RSS、8010 RSS、断流次数；不能拿 256s/30s 替代。来源：`HANDOFF-20261205` P1、`GAPS` 收音、`TODO-20261205`。
4. **24h render/app RSS/HBM 曲线**：当前 metrics history 只有约 2h；render 进程 RSS 约 28.6GB（已加载模型，不代表泄漏）。需要 24h 观察，排除慢泄漏。来源：`HANDOFF-20261205` P1。
5. **环境清理与单实例**：停/确认 8015、8016、8020 与 `qwen4-opt-static-c8` 等实验实例；演示/验收只留 8010。8010 的残留 running 状态先确认。来源：`HANDOFF-PERF` #2、`HANDOFF-ONECLICK` §7、`TODO-20261205` 清理候选。
6. **8002 可靠性（共享服务，需 owner 同意）**：`prod-tts` `restart=no`、无 healthcheck；建议外部健康检查/autoheal（systemd timer 或等价编排）每 30s 探 `/health`，连续 2 次失败重启；DELETE 种子保护、`CustomVoice` 无 voice 崩溃属上游/卡 2 owner。来源：`VOICE-LIBRARY` P1/P2、`TODO-CLOSEOUT` P1。
7. **部署/种子脚本去 ref1 化**：**2026-12-06 已修**：`deploy/agent/deploy.sh seed-voices` 改为调用 `scripts/seed_voices_8002.py`（读 seeds、只补缺失、校验 REF_FILE），旧硬编码路径仅留兼容回退；`/root/prod/seed_voices.sh` 已改为同一脚本 wrapper（备份 `.bak-ref1-20261206`），dry-run 显示 20 音色/缺 0/默认 f03 OK；`.env.example` 的 `HOST_TTS_VOICE` 示例改为 `zh_meet_f03`。来源：`TODO-CLOSEOUT` P1、`VOICE-LIBRARY` P2、`GAPS` P0-6。
8. **同源 TTS 代理 + 主持页音色显示名**：**主持页显示名已修（2026-12-06）**：`/api/host/voices` 返回 `display_names`（来自 `speaker_description`），`host.html` 下拉优先显示友好名。**同源 TTS 代理仍未做**：直连 LAN 时 8010 页面访问 `http://<host>:8002`，Firefox/Safari 会拦；外网隧道已用 `/kunyu/_tts`。需决定是否在 8010 前加同源反代/代理。来源：`TODO-CLOSEOUT` P1、`VOICE-LIBRARY` P2。
9. **烟测/测试数据清理**：`meeting_host/minutes/20261205-085906-688869*`（deploy-smoke）等测试纪要仍在；先备份再删，不要误删真实纪要。来源：`HANDOFF-20261205` P2、`TODO-20261205` P1/P2。
10. **外网临时隧道收口**：`kunyu_path_proxy.py` + SSH `-R 18090` 仍在跑，管理页无登录、仅 Basic Auth，口令在 `/tmp/kunyu_proxy_creds`。测试结束应清理并轮换口令；若要长期保留，迁 systemd/EnvironmentFile + IP 白名单/SSO。来源：`EXTERNAL-PATH-TUNNEL` §7/8/9。
11. **声纹发布验收/安全边界（若声纹随本次上线）**：真实会议多说话人阈值（0.62/0.08）验收、短句继承标注/降权、纪要/回放/导出展示 speaker、speaker-labels 的 PUT/DELETE 纠正入口；`voiceprints` 目前全局表无 `owner_user_id/tenant_id`、`embedding_json` 明文、API 无鉴权（与 host API 一致，内网），对外暴露前必须加归属/访问控制/加密/删除审计/限流。离线匿名 diarization（pyannote/FunASR 等）作为会后增强单列 backlog。来源：`TODO-20261205` 声纹 P1。

## 4. P2 — 清理/一致性/体验（8 组）

1. **VERSION/下载元数据**：zip sha 已对齐（`8280ee95…`，测试常量一致）；根 `VERSION` 与 `web/VERSION` 已统一为发布标签 `v0.1.1`，`tests.test_settings_features` 5 项 PASS。`sync-150.sh` 已改为同步时同时写 root/web `VERSION`=HEAD，避免旧版根/web 不一致。来源：`TODO-20261205` P2、`GAPS` 版本。
2. **主题/首页收尾**：`web/assets/theme.js` 两处改动已提交（`fb6cfc6`：legacy minimal→light、toggle 移到 header），**此项可关闭**；`web/index.html` 主题+avatar 动作仍与 WIP 混在一起，等 avatar 门禁全绿一起提交。同步后重跑 14 页主题冒烟；静态资源可选加 `?v=`。来源：`TODO-20261205` P1/P2。
3. **声纹体验/资产**：`minutes_turns.speaker_*` 已写入但 Markdown/回放未展示；历史 turn 无 `turn_id` 需离线回填；浏览器端 29MB 模型+11MB ORT 低端机性能待评估；`campplus_cn_common.onnx` 与 `web/assets/vendor/ort/` 被 `.gitignore` 排除，新部署必须跑 `scripts/install-voiceprint-assets.sh`，回源不要丢 `web/assets/js/voiceprint.js`。来源：`TODO-20261205` 声纹 P1。
4. **`zh_test_low` 去留 + ref1 缓存清理**：`zh_test_low` 仍在客户可选列表；32 个 ref1 clip（约 23MB）是否保留作回退或清理，等 voice 决策后处理。来源：`TODO-CLOSEOUT` P1/P2。
5. **长文本/多语言/A-B 扩展**：TTS 已测 126/240 字；500+ 字、连续合成、多人并发未测。ASR 日语/韩语样本未验证，切 lang 会 reload 全局识别器，需“无会议才切”。用户真实克隆音色的 A/B 与整场试跑等样本/时间。来源：`VOICE-LIBRARY` P2、`TODO-CLOSEOUT`。
6. **c2w 若继续使用**：当前 inactive、18817 无监听；`tts-c2w-run.sh` 仍只 seed ref1，f03/8 个 user-spark 未注册到 c2w home；需预热、音色可选、60min/抢话/门禁。若不再用可关闭。来源：`TODO-CLOSEOUT` P1、`VOICE-LIBRARY` P2。
7. **镜像/容器/旧栈清理**：`kunyu-app:qwen-test`（25.5GB）、`kunyu-app:demo/rehearsal` 等；卡 0 旧 18080 栈仍在监听（18080/18810/18900），确认不再作兜底后再停；卡 3 `cv3` 已退出；卡 1 `prod-asr` 是 ASR 第三层 fallback，建议保留。删除前确认不是他人服务/候选验证。不要动卡 2/4/5/6 与卡 7 他人 TTS 18816。来源：`TODO-20261205` P2、`HANDOFF-20261205` P2、`CARD-CLEANUP.md`。
8. **文档/配置模板/门禁自动化**：`config.yaml` 未入库（150 专属）；f03 默认、新增键（`omni_tts_prebuffer_sec` 等）需要写进 `AGENT-DEPLOY.md`/部署模板；AGENTS §8 的 qwen4 基线说明已补，后续只需随部署模板同步 f03/配置键；同步后校验 zip/版本/测试常量。门禁侧还应把 opt_cache 设默认、把 E2E-B 的隔离实例+cache miss 自动化。来源：`TODO-CLOSEOUT` P2、`GAPS`、`BASELINE-CHANGE-20261205`、`HANDOFF-PERF` #8。

## 5. 产品/技术 backlog（有效但不阻塞本次发布，6 组）

1. **Speech L0/L3/L4**：L1 speech-first 已实现未提交；L0 让 LLM 直接产出 `{speech, display}` schema，消除额外调用；L3 TTS 文本规范化（数字/URL/缩写/SSML）；L4 ASR 回环 CER/fallback/rewrite 指标。来源：`GATE-DEBT` §0、`TODO-20261205` P0 语音节。
2. **LLM 调优候选**：启动 warmup（c8→c4→c1）已验证、c1-only static + `max-num-seqs=1` 已过 LLM 组件门（TPOT −9~10%，TTFT 不变，重启 2.5min）；仍需生产同参 E2E/60min 与无会议窗口切换。minutes 长批 4096+MTP7 只对长批有利，short Q&A 回退；prefix caching 需单独 A/B。来源：`LLM-TUNING` §5–9、`HANDOFF-PERF` #4–6、`OPTIMIZATION-DECISIONS`。
3. **TTS 流式 code2wav**：直测 opening 2.859 / say 2.778 / final 3.001（TTS 归属 −1.385），但 2.5s/total/gap 略差；先 60min pilot 再 opt-in。**TTS trim/预缓冲 2.0 已结案**：f03 首静音仅 40ms，保持 prebuffer 2.5、trim=0；只有换回长首静音音色才重开。来源：`HANDOFF-PERF` §3、`TTS-TRIM` §5、`VOICE-LIBRARY`。
4. **ASR 可选后端/端点**：Qwen3 无自动 fallback，启用前必须先做 Qwen→Kuntai 18800→SenseTime/local 健康回落；自适应端点 T=150 多会议集验证后再 opt-in。来源：`HANDOFF-20261205` P1、`HANDOFF-PERF` #7。
5. **渲染/双讲/商业许可**：Wav2Lip256 仅内部演示，商业需许可；24h render 泄漏观察；`REMOTE_RENDER_CONTEXT_MS=200`/`HOST_STATE_RESUME`/`BARGEIN_ENABLE` 需真机听感/双讲验收后再开；`_gated_frame` 在主持人播报时置零，参会人同时说话不会被转写，需要 AEC/双讲检测/barge-in 才能改变。来源：`HANDOFF-PERF` #8、`HANDOFF-20261205` P1、`EXPERIENCE-HANDOFF` §5、`OPTIMIZATION-DECISIONS`。
6. **Docker/交付/运维**：`full` compose 未在 150 跑（端口/NPU 被现网占用）；模型 bundle 未在另一台目标机验证；旧栈切换无自动回滚编排；证书自动化、定时/异机备份、Prometheus/告警/自动重启、CI、模型许可、多卡映射均未闭环；vNPU/共卡/MinerU 本地方案只有规划、未实测（见 `NPU-PARTITION.md`/`CAPACITY-PLAN.md`）。`product/v1-hardening` 按 `COMMERCIAL-PAUSE-20261205.md` 暂停，等用户决定。来源：`GAPS` P0/P1/P2、`TODO-20261205` 末节。

## 6. 已关闭 / 已失效 / 已降级（不再作为 TODO）

| 原 TODO | 判定 | 证据 |
|---|---|---|
| `theme.js` 最后两处收尾待提交 | **已关闭** | `fb6cfc6 fix(theme): map legacy minimal theme and place toggle in header` |
| zip sha256/测试常量/后台卡片不一致 | **已关闭（仅 VERSION 仍不一致）** | zip 实际 = `8280ee952650…255566`，`tests/test_manage_settings_ui.py` 常量一致 |
| `/api/host/voiceprints` 在 8010 也 404 | **已失效** | 当前 GET 返回 200；旧文档 `EXTERNAL-PATH-TUNNEL` §7 写于接口上线前 |
| 监控 P1 “代码完成未上线” | **已过期（部分关闭）** | `metrics/history`、`health/live`、`health/ready` 均 200；history 有 181 样本；只剩 E2E 指标口径（P0-4） |
| TTS live trim / prebuffer 2.0 | **结案，不作 TODO** | `TTS-TRIM`：f03 首静音 40ms，trim 无收益；2.0 与 2.5 同块边界，保持 2.5 |
| Matcha 音色 A/B + signoff | **降级/可关闭** | 现网已用 f03，`voice_ab_signoff.json` 不存在；Matcha 不在当前发布路径，除非用户重开音色质量评估 |
| `action_e2e_a_trim_all` / `action_e2e_b` PASS 可复用 | **已失效** | PASS 于 13:29/13:34；默认音色 13:36 才改 f03，属换音色前证据 |
| `20261204_opt_cache` 14 条缓存 HIT | **已失效（旧音色）** | 当前 cache 32/32 ref1、生产 f03；旧基线不能证明 f03 命中 |
| “150 不是 git 仓库” | **已过期** | 150 现在是 git 仓库，HEAD `9712c9b`；但仍不是源真身，sync 仍会覆盖 |
| 根/web VERSION `620b943...` | **已过期** | 当前 `4b5b73a…` / `5993667…`，且都不等于 HEAD |
| `151825` LLM TTFT FAIL 归因于 host load | **判断错误（需重跑）** | 该次 baseline 是 `20261204_full_clean`（阈值 0.1911）；qwen4 基线阈值 0.3105，实测 0.2264 应 PASS |
| 8015 旧实例仍在监听 | **仍有效（清理项）** | 8015 进程自 06:06 起一直在跑；另有 8016/8020 |
| 1228 演示“声音继续 zh_female_ref1” | **前提失效** | ref1 已不在 8002 列表；生产默认 f03。演示文档需改 f03 或有明确许可的预设音色 |
| `A/B 样本持久化` | **无需跟踪** | `data/voice_ab/` 是运行数据，可由 `build_voice_ab.py` 重建 |
| `部署后 LLM 重启需等 200` | **运行注意事项，不是 TODO** | 保留在 RUNBOOK/门禁检查即可 |
| `生产与仅播放会议并行，不作隔离长稳证据` | **证据边界说明，不是 TODO** | 已记录，不影响新验收 |
| `GAPS` P0 “音色 seed 未在新容器验证” | **部分降级** | `scripts/seed_voices_8002.py` 已有 10 项离线测试 + 真实注册/删除验证；未验证的是 c2w/新 Docker 容器 |

## 7. 分轨：1228「最佳呈现」演示（不属于本次发布）

`presentation-20261205/` 是调研方案，不是生产变更单；42 个 checklist 单独执行，不并入产品 TODO。当前必须先处理 4 个决策/硬门槛：

1. **声音授权前提要改**：文档写 `zh_female_ref1`，但 ref1 已退役、现网 f03；需确认 f03 的来源/授权，或换有明确许可的预设音色。
2. **a36 形象的模型许可/商用范围**（Z-Image Turbo 条款）。
3. **1228 最终议程、讲者姓名/职务/称谓、每段时长**。
4. **12-08 前 4090 能否出 10s 中文样片**；不能则租 4090/48GB。

硬门槛：**12-12 G1**（样片口型/伪影/身份）、**12-19 G2**（全片 QC + 真实播放器试播）、**12-25 G3**（真实 LED/投影/PA/cue-to-cue）。`stage_layout=split` 只有 `stage-split/host-split.patch` 与预览，**未进生产代码**；若启用需按 AGENTS §8 单独提交/门禁。AV/舞台 42 项验收见 `STAGE-AV-SPEC.md`、`AV-CUE-SHEET.md`。

## 8. 建议执行顺序

1. **现在（不占 NPU）**：确认 8010 残留 running 状态；把 150 工作树做本地 commit 或 `git bundle` 备份；用户加 GitHub deploy key；修 `deploy.sh`/`seed_voices.sh` 的 ref1 硬编码（不重启）。
2. **空闲窗口**：清理 8015/8016/8020 与外部 LLM 实验；定 voice（推荐保留 f03）；重建 f03 cache；补 f03 profile/`BASELINE-CHANGE` 与 signoff；跑旧 ref vs f03 延迟 A/B。
3. **独占跑批**：五道门禁（qwen4 基线）+ 全量 unittest；E2E 指标口径先批准；产出 0 FAIL GATE。
4. **回填/同步**：提交全部受管代码 + artifacts；Windows/GitHub 合并；统一 `VERSION`；`sync-150.sh --check` 确认后再 sync。
5. **真实验收**：Windows 20–30 分钟、60 分钟会议、24h RSS；清理烟测数据/镜像/隧道。
6. **收尾**：关闭已失效 TODO；更新 AGENTS §7/§8 与部署模板；1228 演示轨按 12-12/12-19/12-25 单独推进。

## 9. 维护规则

- 新 TODO 先加到本文件对应优先级；旧文档只保留为“来源/证据”，不再新增条目。
- 每次勾选必须附命令输出/artifact 路径；不能用“已部署”代替“已跑过门禁”。
- 涉及 `host/`、`tts/`、`avatars/`、`server/routes.py`、`server/host_routes.py`、TTS/LLM/render/host 配置、音色/avatar 的改动，按 AGENTS §8 五道门禁执行；FAIL 不得同步/上线。
- 本文件中的“已关闭/已失效”结论如被后续代码推翻，重新打开并写明证据。
