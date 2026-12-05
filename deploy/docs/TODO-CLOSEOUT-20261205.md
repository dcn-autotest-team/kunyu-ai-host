# 统一收口 TODO（2026-12-05）

> **2026-12-05 16:25：已整合到 `TODO-MASTER-20261205.md`（唯一执行清单）；本文件保留为来源记录。**
> 用途：给用户统一收口多个 agent 的剩余事项；本文件只列状态、决策点和验收命令，不改变生产。
> 关联：`deploy/docs/TODO-20261205.md`、`deploy/docs/GAPS.md`、`deploy/docs/HANDOFF-20261205.md`、`deploy/docs/BASELINE-POLICY.md`。
> 快照：2026-12-05 15:26 UTC，基于 150 生产只读核查。

## 0. 当前生产快照

- 8010：active；`active_profile=stable`
- 默认音色：`config.yaml` 的 `REF_FILE=zh_meet_f03`
- TTS：`8002`，`omni_tts_prebuffer_sec=2.5`
- c2w/18817：inactive；卡 3 当前空闲
- Profile 后端 409 已加载；最近切换 job=`success`
- 当前无会议；`tts_error=None`
- 8002 音色：**20 个**
  - 默认：`zh_meet_f03`
  - 已删除：`zh_female_ref1`（旧默认）、`zh_meet_m03`（会议实录男声 03）
  - 新增 8 个：`zh_f5_basic`、`zh_spark_dehua/lijing/luyu/mayun/nezha/yanglan/yuchengdong`
  - 仍保留：`zh_test_low`（低音对照）
- 固定句缓存：**32/32 个 clip 仍是 `zh_female_ref1`，0 个 f03**（已核查 `meeting_host/cache/clips`）
- 备份：
  - 改默认前配置：`/root/kunyu-backups/config-voice-change-20261205-133630/`
  - 代码/Profile/UI 包：`/root/kunyu-backups/kunyu-profiles-web-20261205-v2.tar.gz`
    SHA256：`3815bc3fe381d40a0811bf2ecca48a47e9d94ad7001871a021c9e2dbea764c11`
  - 新增音色原始/裁剪/manifest：`/root/kunyu-backups/kunyu-user-voices-20261205.tar.gz`
    SHA256：`28d90c806b58b03364f02c2e8c35f5cf66e7effe74075ebabc21b3af9662b706`

## P0 — 阻断同步/发布

- [ ] **先冻结源仓同步，回填 Windows/git**
  - 当前 150 工作树包含尚未回源的 Profile 会议门禁、UI fail-closed、`--no-block`、脚本多道闸、音色/配置变更。
  - **在回填前不要运行 `scripts/sync-150.sh`**，否则会用 Windows HEAD 覆盖 150 改动。
  - 回填后先 `bash scripts/sync-150.sh --check`，确认差异为预期，再考虑 sync。
  - 回源范围至少：`server/profile_routes.py`、`server/routes.py`、`web/manage.html`、`scripts/switch-profile.sh`、`scripts/profile-switch-job.sh`、`scripts/tts-c2w-run.sh`、`scripts/install-tts-c2w.sh`、`deploy/profiles/*`、相关文档；并确认 `config.yaml` 的 `REF_FILE=zh_meet_f03` 是否要进入部署模板。
  - 验收：Windows `git rev-parse HEAD`、GitHub main、150 `VERSION` 三处一致。

- [ ] **决定并处理 voice/cache 一致性（阻塞门禁）**
  - 现状：默认已换 `zh_meet_f03`，但固定缓存 32/32 仍是 `zh_female_ref1`。
  - 已选方向：保留 f03。需要二选一：
    - [ ] 用 f03 重建 32 个固定句 clip（推荐，保持现方案）；或
    - [ ] 回滚默认到 ref1 并重灌 ref1（只作为回退）。
  - 重建/回滚后必须验证开场、收尾、advance、time_check、prompt、answer 的缓存命中不是旧音色。
  - 证据：缓存 meta 中 `voice=zh_meet_f03`，无 ref1 旧 clip 被选中。

- [ ] **按 AGENTS §8 补五道门禁并留 GATE.md**
  - 现有记录（见 `TODO-20261205.md` 15:15 节）：components 曾 FAIL（TTS gap/prebuffer、LLM TTFT，环境有外部 VLLM/负载）；E2E-A/B 未跑。
  - 顺序：`--dry-run` → `--unit-only` → `--components asr,tts,llm,render` → E2E-A 全缓存 → E2E-B 缓存 miss。
  - 必须在无 live meeting、无外部 VLLM/门禁占用、缓存一致后独占执行。
  - 产物：`tests/baseline/gates/<id>.GATE.md`，0 FAIL；SKIP 必须写原因；FAIL 不得提交/同步/上线。
  - 禁止用推算值、TP1 外推或单次最快值更新基线。

- [ ] **完成默认音色变更的审批/证据**
  - `REF_FILE` 从 ref1 改为 f03 属于受管音色变更；需记录用户批准、A/B 或至少可复现的听感/质量证据。
  - 现有 8 个新音色只做了 HTTP/短句合成验证，未做 CER、时长、gap、真实会议验收。
  - 若要求严格按 `voice_ab_signoff.json` 流程，先补 A/B 与签名，再进入发布。

- [ ] **解决正式 E2E 指标口径**
  - `host_speech.final_to_audio` 依赖 render 日志，缓存命中场景会漏计；这是已知 blind spot。
  - 需要团队/用户批准 `deploy/docs/BASELINE-CHANGE-<date>.md`，明确缓存命中的 SLI 口径；不得私改阈值让结果通过。

## P1 — 上线/现场验收

- [ ] **c2w 若继续使用，补齐验收**
  - c2w 目前 inactive；f03 已注册在 `/root/tts_c2w/home-prod/.cache/vllm-omni/speakers/`，新 8 个音色**未加入 c2w**。
  - 需要：c2w 启动预热、f03/新音色可选、真实 60 分钟会议、多人抢话、五道门禁。
  - `tts-c2w-run.sh` 启动仍只 seed `zh_female_ref1`；若 home 卷被重建，f03 会丢，需改成 seed f03（或纳入持久卷备份）。

- [x] **8002 音色库重灌自愈（容器重建场景）已补（commit `388b694`）**
  - `scripts/seed_voices_8002.py`：读 `data/voice-seeds/` 的 FLEURS/AISHELL `seeds.json` 与 `manifest.json`，只注册缺失音色，校验 `config.yaml` 的 `REF_FILE` 在库；退役 `zh_female_ref1`/`zh_meet_m03` 默认跳过。
  - `/root/prod/start_all.sh` 的 `[4/4]` 在 TTS 就绪后自动跑（非致命，`KUNYU_SKIP_VOICE_SEED=1` 跳过）；备份 `/root/prod/start_all.sh.bak-voice-seed-20261205-153645`。
  - 已覆盖 8002 的 20 个音色（FLEURS/AISHELL/user-spark/zh_test_low）；离线单测 `tests/test_seed_voices_8002.py` 10 项通过，真实注册/删除临时音色验证过。
  - 仍未覆盖：c2w/18817 的 home 卷仍只 seed `zh_female_ref1`，启动 c2w 前需单独补齐。
- [ ] **部署脚本仍硬编码退役 ref1**
  - `deploy/agent/deploy.sh seed-voices` 与 `/root/prod/seed_voices.sh` 仍会重灌 `zh_female_ref1`（以及后者重灌 `zh_test_low`）；容器重建后误跑会把 ref1 加回，与默认 f03 冲突。改为读 `config.yaml REF_FILE` 或直接调 `scripts/seed_voices_8002.py`。
- [ ] **8010 同源 TTS 代理（直连 LAN）**
  - 外网隧道已用 `kunyu-tts-base=/kunyu/_tts`（见 `EXTERNAL-PATH-TUNNEL-20261205.md`）；直连 `https://192.168.41.150:8010` 仍访问 `http://…:8002`，Chromium 只警告，Firefox/Safari 会拦。需重启 8010 + 门禁，详见 `VOICE-LIBRARY-TODO-20261205.md`。
- [ ] **8002 服务端保护（共享服务 owner）**
  - DELETE 对种子无保护；`task_type=CustomVoice` 且无 `voice` 会打崩 `prod-tts` EngineCore（2026-12-05 11:32 实测）。管理页只做了前端 guard，服务端修复归 vllm-omni/卡 2 owner；详见 `VOICE-LIBRARY-TODO-20261205.md`。
- [ ] **旧参考音 vs `zh_meet_f03` 流式延迟 A/B**
  - `20261205_151825` 的 TTS prebuffer/gap FAIL 尚未归因；本轮被 15:27–15:31 的 `voice-ab-rehearsal` 占用而中止。空闲窗口用 `optimization/tts/bench_tts.py --voice` 对 `zz_ab_tmp_oldref`/`zh_meet_f03` 各跑 3 轮，详见 `VOICE-LIBRARY-TODO-20261205.md`。

- [ ] **决定 `zh_test_low` 是否保留**
  - 它是 ref1 降 5 半音的低音对照，当前仍出现在客户可选列表；若不需要，删除并同步清理 seed。

- [ ] **固定句缓存预热**
  - 首次用 f03 时，32 个旧 ref1 clip 不命中，开场/收尾会走实时 TTS；确认是否需要在空闲窗口预生成 f03 缓存。
  - 旧 32 个 ref1 clip 不会被 voice=f03 命中；可保留作回退，也可在确认后清理。

- [ ] **全量回归（空闲窗口）**
  - `TORCH_DEVICE_BACKEND_AUTOLOAD=0 venv/bin/python -m unittest discover -s tests -t . -p 'test_*.py'`
  - 现有 9 个 manage 页 Playwright 回归已 OK；全量仍受环境/并发写入影响。

- [ ] **真实浏览器/Windows 验收**
  - 无麦克风：`host.html` → 电脑声音 → 共享系统音频；有麦克风：采集器；至少 20–30 分钟不断流 + 重连。
  - 记录：转写、主持回应、渲染、WebRTC stats、断流次数；录屏/录音在 `data/record/`。

- [ ] **清理烟测数据**
  - 确认并清理 `meeting_host/minutes/20261205-*` 中测试生成纪要前先备份，避免误删真实纪要。

## P2 — 清理/一致性

- [ ] **并发写入收口**
  - 150 工作树仍可能有其他 agent 的 `tts/`、`avatars/`、`web/*`、`host/brain.py`、主题 WIP；统一收口前逐项确认，避免把未验收改动一起发布。
  - 主题 WIP、声纹、speech-first 等事项见 `TODO-20261205.md`；不要把本文件的语音变更和它们的门禁混在一起。

- [ ] **缓存/容器清理**
  - 旧 ref1 固定缓存 32 clip（约 23M）是否清理、c2w 旧 home 目录（home3*/home-prod）是否归档，确认后再动。
  - 不要动卡 0–5、卡 7 的他人服务；c2w 只占卡 3。

- [ ] **文档/版本**
  - 更新 `VERSION`/`web/VERSION` 前先完成源仓合并；不要只改 150。
  - 如果 `config.yaml` 的 f03 默认需要在其他部署复现，写入部署模板/`AGENT-DEPLOY.md` 的配置说明。

## 回滚

- 回滚默认音色：
  1. `cp /root/kunyu-backups/config-voice-change-20261205-133630/config.yaml /root/kunyu-app/config.yaml`
  2. `bash /root/prod/seed_voices.sh` 重灌 ref1（会同时重建 `zh_test_low`）
  3. `systemctl restart kunyu-app`
- 回滚 Profile/UI：用 `kunyu-profiles-web-20261205-v2.tar.gz` 对回文件，重启前确认无会议。
- 回滚新音色：调用 `DELETE /v1/audio/voices/<name>`；不要删除 f03 默认。
- 回滚 m03：重跑 8 音色 seed 或单独注册旧参考（仅确需恢复时）。

## 收口顺序建议

1. 先决定 voice/cache（保留 f03 + 重建缓存，或回退）。
2. 空闲窗口跑五道门禁 + 全量回归。
3. 回填 Windows/git，`sync-150.sh --check` 后再同步。
4. c2w 若要上，补 60 分钟/抢话/门禁。
5. 最后处理 E2E 指标口径、清理烟测数据和版本号。

> 注意：本文件是收口清单，不代表任何未勾选项已验收；不要用“已部署”替代“已跑过门禁”。
