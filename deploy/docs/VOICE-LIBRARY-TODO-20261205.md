# 音色库 / 主持音色 / A/B — 遗留项（2026-12-05）

> **2026-12-05 16:25：已整合到 `TODO-MASTER-20261205.md`（唯一执行清单）；本文件保留为来源记录。**
> 本轮已完成：克隆上传→音色库、主持页按会话选音色、服务端 ASR 识别、
> 非中英语言自动回退、PCM/下载/种子保护、A/B 页面 `/voice_ab.html`。
> 下面是仍未闭环、需要下一个执行者的项。按优先级排列。
>
> **2026-12-05 后续变化（另一位执行者）**：TTS 种子集已从
> `zh_female_ref1` / `zh_test_low` 换成 `zh_meet_*`、`zh_fleurs_*`、
> `zh_spark_*`、`zh_f5_basic` 等，并把 `config.yaml REF_FILE` 改为
> `zh_meet_f03`。因此旧 A/B 样本已作废并重建为
> `zh_meet_f03`（A，生产默认） vs `zh_meet_m02`（B，会议男声）。
> 主持页选择 `zh_meet_m02` 已实测会话 `REF_FILE=zh_meet_m02`，
> 且实际 TTS 日志出现 `OmniTTS POST ... voice=zh_meet_m02`。
>
> **2026-12-05 15:25 回归补充**：新版 manage（他人改版）冒烟通过——
> 20 个音色、搜索 "meet" 7 行、服务端 ASR 识别正确、上传/授权/创建/
> 合成/删除全部通过；音色库工具栏 A/B 链接可用。
> 长文本 126 字实测：18.1s 生成、22.7s 音频、HTTP 200。

## P0 — 同步/回源前必须处理

- [ ] **把本轮改动回源 Windows/git，再 sync**
  - 150 代码已提交到本地 git；源码真身仍是 `D:\agent\kunyu-ai-host`。
  - 补丁分四层（都在 `deploy150/git-backup/patches/`）：
    1. `kunyu-voice-library-20261205.patch`：旧 manage + host + server
       ASR/A/B 路由 + `web/voice_ab.html`；应用在旧 manage 树上。
    2. `manage-redesign-additions-20261205.patch`：只给“新版 manage 改版”
       加 A/B 链接 + 长文本 120s 合成超时；应用在改版 manage 之后。
    3. `run_host_scenario-refaudio.patch`：`tests/tools/run_host_scenario.py`
       加 `--refaudio/--reftext`，用于整场 WAV 试跑时指定音色。
    4. `voice-default-labels-reseed-20261205.patch`：新版 manage 的「会议默认」标签/
       默认音色提示/唯一名称修正 + `scripts/seed_voices_8002.py` + `start_all.sh`
       `[4/4]` 自愈 + `seed_aishell_voices.py` m03 退役 + 相关 tests/AGENTS/本文件。
       应用在 1–3 之后。
  - `/tmp` 同名文件是 150 当前工作副本，已验证可 apply。
  - 关键提交：`87f3b03`（服务端 ASR/语言回退）、`54a0856`（A/B 页面）。
  - 注意：补丁只含我们的改动，**不含**另一位执行者未提交的 `web/manage.html`
    改版、`web/host.html`、`web/index.html`、`server/routes.py`、声纹改动。
  - 回源后先 `bash scripts/sync-150.sh --check`，不要直接 sync；sync 会覆盖
    这三个文件。

- [ ] **GitHub 异地备份（需要用户操作）**
  - 150 已生成 deploy key 公钥：
    `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKkYvG4URyZY12fo6Slji9JndtOyaPJN2xFYLUOfMFeV kunyu-150-git-backup`
  - 用户需在 GitHub 仓库 Settings → Deploy keys 添加并勾选 write access。
  - 然后执行（只推新分支，不动 main）：
    ```bash
    git -C /root/kunyu-app push backup main:deploy-150-backup
    git -C /root/kunyu-app push backup deploy-150-20261205
    ```
  - 当前 `ssh -T git@github-kunyu` 仍是 publickey denied，说明 key 未加。

## P1 — 上线/验收前应完成

- [x] **整场 WAV 试跑（非默认种子音色 zh_meet_m02）已完成**
  - 2026-12-05 15:27–15:31，独立会话 + 3 项议程 + `web/baseline/meeting.wav`，
    `run_host_scenario.py --refaudio zh_meet_m02 --meeting-id voice-ab-rehearsal-20261205`。
  - 结果：feed 200，15 转写 / 11 主持动作，3 项议程全 done，1661 帧，
    0 error；TTS 日志 10 条 `OmniTTS POST ... voice=zh_meet_m02`；
    `avatar_audio.wav` 48.62s；纪要已生成。
  - 证据：`meeting_host/gates/voice-ab-20261205/{result.json,minutes.md,avatar_audio.wav}`。
  - 测试纪要已从生产 `meeting_host/minutes` 与 `meetings.db` 删除，未留垃圾。
  - 仍未做：用**用户真实克隆音色**的整场试跑（等用户提供样本/时间）。

- [ ] **克隆音色整场试跑（等真实样本）**
  - 选用户真实克隆音色 → 打开画面 → 开始听会，跑 3 项议程；
    检查转写/主持回应/纪要/音色一致性。
  - 若由 agent 跑：确认无用户页面/会议/门禁占用，用独立 `meeting_id`，
    记录 `meeting_host/gates/` 证据，结束后清理测试纪要/DB。

- [ ] **默认音色切换未闭环（P1）**
  - 他人已把 `REF_FILE` 从 `zh_female_ref1` 改为 `zh_meet_f03`；旧性能基线
    （`20261204_opt_cache` 的 opening 0.142s / final 0.220s）是按旧音色测的，
    `AGENTS.md` §3/§8 也仍写 `zh_female_ref1`。
  - 换音色按 §8 需要新的 voice A/B signoff + 五道门禁；当前没有看到
    `optimization/voice_ab/voice_ab_signoff.json` 的更新或新音色 GATE。
  - 新默认音色如果没通过门禁，不能宣称性能验收通过。

- [ ] **用用户真实克隆音色重建 A/B**
  - 当前 `/voice_ab.html` 是 `zh_meet_f03`（生产默认） vs `zh_meet_m02`（男声）。
  - 用户上传克隆后运行：
    ```bash
    /root/kunyu-app/venv/bin/python deploy150/voice_ab/build_voice_ab.py \
      --voice-a zh_female_ref1 --voice-b <克隆名>
    ```
  - 需要用户人耳判断；脚本已验证 6 句 × 2 音色、顺序播放、文件服务。

- [ ] **给 8002 加自恢复（需共享服务 owner 同意）**
  - 2026-12-05 11:32 实测：`prod-tts` 容器显示 Up，但内部 vLLM 进程已 dead
    （`[vllm] <defunct>`），`/health` 拒绝连接；手动 `docker restart prod-tts`
    后 58s 恢复，种子音色自动恢复。
  - 容器 restart policy 是 `no`；进程死了容器不一定重启。
  - 建议加 systemd healthcheck/autoheal（例如每 30s 探 `/health`，连续失败
    2 次重启），但这是卡 2 共享服务；未 owner 同意前不要改。

- [ ] **补跑 §8 五道门禁**
  - 本轮 UI/API 改动（`server/host_routes.py` 新增 `/api/tts/*`）属于受管文件；
    需在无会议/无他人 NPU 占用窗口补 `--dry-run`、`--unit-only`、
    `--components`、E2E-A、E2E-B，产出 `tests/baseline/gates/<id>.GATE.md`。
  - 当前 `--unit-only` 仍因另一位执行者的 Qwen4 纪要 WIP 在
    `tests.test_minutes_engine` 失败（8F+1E），不是本功能改动；等其收口后重跑。

## P2 — 体验/清理

- [x] **管理页加 A/B 入口（已完成）**
  - 改版 `web/manage.html` 已提交；音色库工具栏已加 `A/B 试听` 链到
    `/voice_ab.html`。
  - 直链仍可用：`https://192.168.41.150:8010/voice_ab.html`。

- [ ] **长文本/并发压测**
  - 已测：126 字 → 18.1s 生成 / 22.72s 音频；240 字 → 42.7s 生成 /
    44.8s 音频（新版 manage，合成请求单独 120s timeout），均 HTTP 200。
  - 已改：合成请求 `AbortSignal.timeout(120000)`；界面提示长文本 30–60s。
  - 未测：500+ 字、长时间连续合成、多人同时合成；更长文本可能需要流式。

- [ ] **ASR 多语言样本**
  - “识别”已改服务端 SenseVoice，默认 `lang=zh`；中文/英文样本实测正确。
  - 真实日语/韩语克隆样本未验证；ASR 服务是全局单例，切换 lang 会 reload
    识别器，可能影响正在进行的会议 ASR。若要做，需加“无会议时才切 lang”的
    保护，或在 API 层做独立实例。

- [ ] **A/B 样本持久化**
  - `data/voice_ab/` 是运行时数据，不在 git/sync；丢了可随时用
    `deploy150/voice_ab/build_voice_ab.py` 重建。不需要单独备份。

## 2026-12-05 15:50 收口补充（commit `388b694`）

### 已落地

- [x] **管理页感知会议默认音色**
  - 从 `/api/host/voices` 的 `default` 读取 `config.yaml REF_FILE`，在音色库给默认音色打
    「会议默认」红标，服务器配置下方显示「会议默认音色：会议实录女声 03 zh_meet_f03」。
  - 「用于主持」的延迟确认改为引用**当前**默认音色，不再写死已退役的「种子女声」。
  - 覆盖 `tests.test_manage_pages.ManagePageTest.test_tts_voice_library_redesign`。
- [x] **共享前缀描述的音色标签修正**
  - `Spark 音频 · 哪吒 / 马云 / …` 这类同前缀描述，名称改取后半段（哪吒/马云），
    前缀放到描述位；`F5-TTS 基础参考 · 太乙真人` 同理。否则 7 个用户音色会全叫
    「Spark 音频」。生产页已核对：20 个音色、无 console error。
- [x] **8002 统一重灌脚本（容器重建自愈）**
  - 新增 `scripts/seed_voices_8002.py`：读 `data/voice-seeds/` 下
    FLEURS/AISHELL `seeds.json` 与顶层/`*/manifest.json`，**只注册缺失音色**
    （不重发已有音色，避免默认音色 speaker 向量冷启动），最后校验 `config.yaml`
    的 `REF_FILE` 是否在库；退役 `zh_female_ref1`/`zh_meet_m03` 默认跳过
    （`--include-retired` 覆盖）。纯标准库，支持 `--dry-run/--json`。
  - 已把 `zh_test_low` 的参考音持久化到 `data/voice-seeds/legacy/`；
    20 个音色（含 8 个 user-spark）全部有可重放来源。
  - 生产 `--dry-run`：expected 20 / present 20 / missing 0 / default f03 OK。
  - 离线单测 `tests/test_seed_voices_8002.py`（10 项，假 8002），另用真实 8002
    注册/删除了一次临时音色验证 POST 路径。
- [x] **TTS 就绪后自动自愈**
  - `/root/prod/start_all.sh` 结果块之后新增 `[4/4] 音色库自愈`：`RC=0` 时
    `timeout 180 python3 scripts/seed_voices_8002.py`，失败只 WARN、不改变
    START_ALL_OK；`KUNYU_SKIP_VOICE_SEED=1` 跳过、
    `KUNYU_VOICE_SEED_DRY_RUN=1` 只检查。备份
    `/root/prod/start_all.sh.bak-voice-seed-20261205-153645`，`bash -n` + 四种
    分支（成功/dry-run/跳过/RC=1/脚本缺失）已实跑。
- [x] **`seed_aishell_voices.py` 退役音色保护**
  - 默认跳过 `zh_meet_m03`（2026-12-05 13:45 已从 8002 删除），
    `--include-retired` 才恢复；重跑不会把 m03 加回来。
- 回归：`tests.test_manage_pages / test_manage_theme / test_manage_settings_ui /
  test_avatar_pages / test_settings_features / test_theme_static /
  test_seed_voices_8002` 共 43 项，42 通过；唯一失败是既有的
  `web/VERSION`（`599366…`）≠ 根 `VERSION`（`4b5b73…`），不属于本轮改动。

### 仍阻塞 / 待办（做不了的原因已写清）

- [ ] **TTS 流式延迟 A/B：旧参考音 `ref_1.wav` vs 新默认 `zh_meet_f03`**
  - 目的：判断 `tests/baseline/gates/20261205_151825.GATE.md` 的 TTS
    `prebuffer_p50 4.76 > 4.72`、`max_chunk_gap_p90 3.02 > 2.71` FAIL
    是换音色导致还是当时环境（外部 VLLM/负载）导致。
  - 本轮准备跑时，另一会话于 15:27 启动 `run_host_scenario.py --refaudio
    zh_meet_m02` 整场 WAV 试跑（15:31 结束），我的守卫脚本自动中止，
    未注册临时音色、未发任何 TTS 请求。该整场试跑不等于延迟 A/B。
  - 空闲窗口命令（临时注册旧参考音为 `zz_ab_tmp_oldref`，测完 DELETE；
    详见 `/tmp/tts-voice-ab/run.sh`）：
    ```bash
    /root/kunyu-app/venv/bin/python -I optimization/tts/bench_tts.py \
      --backend openai --base-url http://127.0.0.1:8002 --voice <voice> \
      --reps 3 --concurrency 1 --no-asr --out /tmp/tts-voice-ab/<voice>
    ```
    对 `zz_ab_tmp_oldref` 与 `zh_meet_f03` 各跑一次，比较
    `prebuffer_ready_s.p50` 与 `max_chunk_gap_s.p90`；结论写回
    `tests/baseline/gates/` 或本文件。
- [ ] **8010 同源 TTS 代理（直连 LAN 的 mixed-content）**
  - 现状：`https://192.168.41.150:8010` 页面直连 `http://…:8002`，Chromium
    对私有 IP 放行但只是 warning；Firefox/Safari 会拦截。外网隧道已由
    `deploy/relay/kunyu_path_proxy.py` 注入 `kunyu-tts-base=/kunyu/_tts`
    解决（见 `EXTERNAL-PATH-TUNNEL-20261205.md`），直连 LAN 仍未解决。
  - 需要改 `server/host_routes.py` 或在 8010 前加同源反代，并重启 8010；
    重启窗口 + §8 门禁，当前不做。
- [ ] **8002 服务端种子保护 + `CustomVoice` 无 voice 崩溃**
  - `DELETE /v1/audio/voices/<name>` 对种子无任何保护（2026-12-05 审计实测
    删除/恢复过 `zh_test_low`）；管理页的“精选/种子/预设不可删除”只是前端
    guard，`curl` 可绕过。
  - `POST /v1/audio/speech` 传 `task_type=CustomVoice` 且不带 `voice` 会让
    `prod-tts` EngineCore 直接死掉（2026-12-05 11:32 实测，需重启容器）；
    Base 权重没有内置 `spk_id`，服务端却在 `supported_speakers` 非空时放行。
  - 这是卡 2 共享服务 / vllm-omni 上游问题，未 owner 同意不改；管理页已阻止
    无音色合成，但不能防其他客户端。
- [ ] **部署脚本仍会重灌已退役的 `zh_female_ref1`**
  - `deploy/agent/deploy.sh seed-voices` 和 `/root/prod/seed_voices.sh`
    仍硬编码 ref1 / `zh_test_low`；容器重建后若有人跑它们，会把 ref1 加回，
    与“默认 f03”冲突。应改成读 `config.yaml REF_FILE` 或只跑
    `scripts/seed_voices_8002.py`（后者已覆盖缺失音色并校验默认）。
- [ ] **主持页音色下拉仍显示技术名**
  - 友好名称目前只在 `manage.html` 生效；`host.html` 的下拉直接用 8002 的
    `name`（`zh_meet_f03` 等）。`host.html` 属于其他执行者在改的文件，
    未动；可在 `/api/host/voices` 增加 `display_name` 或让 host 读取
    `uploaded_voices.speaker_description` 解决。
- [ ] **c2w/18817 音色未纳入同一自愈**
  - `tts-c2w-run.sh` 仍只 seed `zh_female_ref1`；`zh_meet_f03` 和 8 个
    user-spark 未注册到 c2w 的 home 卷。c2w 当前 inactive，启动前需单独
    补齐或切回 stable profile。
