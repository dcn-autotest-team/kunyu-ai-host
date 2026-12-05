# 音色库 / 主持音色 / A/B — 遗留项（2026-12-05）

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
  - 补丁分两层（都在 `deploy150/git-backup/patches/`）：
    1. `kunyu-voice-library-20261205.patch`：旧 manage + host + server
       ASR/A/B 路由 + `web/voice_ab.html`；应用在旧 manage 树上。
    2. `manage-redesign-additions-20261205.patch`：只给“新版 manage 改版”
       加 A/B 链接 + 长文本 120s 合成超时；应用在改版 manage 之后。
    3. `run_host_scenario-refaudio.patch`：`tests/tools/run_host_scenario.py`
       加 `--refaudio/--reftext`，用于整场 WAV 试跑时指定音色。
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
