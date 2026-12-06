# 鲲语 AI 会议主持 — v0.1.1 补丁版本（2026-12-06）

> 状态：**v0.1.0 之后的补丁版本**。针对发布后评审发现的文本保真、语音改写时延、种子脚本和主持页显示名做修正；不改生产配置、不重启 8010。
> 基线：`tests/baseline/20261205_qwen4_f03`（f03）；旧 ref1 基线保留。
> 后续版本：**v0.2.0 播放性能版**（`RELEASE-0.2.0-PLAYBACK-20261206.md`）已把生产切到 `wave_stage_man` v2 + `zh_meet_m01`，本文件的 f03 基线仅历史对照。

## 1. 本版修复

- **P1-2 `speech_text` 误伤正常文本**：`C#/F#` → `C sharp/F sharp`，`1000~2000` → `1000到2000`，`>`/`<` → `大于/小于`，`a->b` → `a到b`；单箭头不再误判为图。新增 `test_prose_operators_and_sharp_names_keep_meaning`，speech gate 58 tests PASS。
- **P1-4 语音改写时延**：`_rewrite_for_speech` 默认 timeout 6s → 3s（`HOST_SPEECH_REWRITE_TIMEOUT` 可覆盖）；普通文本不再触发额外改写。L0 structured output 仍是 backlog。
- **种子脚本去 ref1**：`deploy/agent/deploy.sh seed-voices` 调用 `scripts/seed_voices_8002.py`；`/root/prod/seed_voices.sh` 改为同一脚本 wrapper（备份 `.bak-ref1-20261206`）；`.env.example` 示例改为 `zh_meet_f03`。
- **主持页音色显示名**：`/api/host/voices` 返回 `display_names`（`speaker_description`），`host.html` 下拉显示友好名。
- **测试稳定性**：修复 `test_capture_app_ws_reject` 的接收端竞态等待，全量套件不再偶发失败。

## 2. 验证证据（0 FAIL）

| 项 | 结果 | 证据 |
|---|---|---|
| 全量 unittest | **816 tests, OK (skipped=4), exit 0** | `tests/baseline/gates/20261206_v011_full_unittest.txt` |
| dry-run | **PASS** | `tests/baseline/gates/20261206_v011_dryrun.txt` |
| unit gate | **PASS（22 modules）** | `tests/baseline/gates/20261206_v011_unit.GATE.md` |
| speech/caption | **PASS（58 tests；177 corpus / 23 类 / 200 fuzz）** | `tests/baseline/gates/20261206_p1_2_speech.SPEECH-GATE.md` |
| components | **PASS（ASR/LLM/render PASS；TTS WARN，无 FAIL）** | `tests/baseline/gates/20261206_v011_components.GATE.md` |
| E2E-A 全缓存 | **PASS（9/9 命中；final→audio 0.244s、opening 0.212s、1665 帧、15 转写、4/4 动作、CER 3.68%）** | `tests/baseline/gates/20261206_v011_e2e_a.GATE.md` |
| E2E-B 缓存 miss | **PASS（8/9 命中 + 1 live；final→audio 0.256s、opening 0.212s、1665 帧、15 转写、4/4 动作、CER 3.68%）** | `tests/baseline/gates/20261206_v011_e2e_b_final2.GATE.md` |

缓存计数证据：`tests/baseline/gates/20261206_v011_e2e_cache_evidence.md`（A 9/0，B 8/1；B 移除了全部含 `联调验收` 的 answer 变体，实测 live miss）。

## 3. 仍未闭环（不阻断 v0.1.1）

1. 声纹 API 无鉴权/租户隔离/embedding 加密；`speaker-labels` 仅有无参 400 保护。
2. 真实 Windows 麦克风/系统音频 20–30 分钟、60 分钟会议、24h render RSS 未验收。
3. 8002 `prod-tts` `restart=no`/无 healthcheck；种子 DELETE 与 `CustomVoice` 无 voice 崩溃属共享服务 owner。
4. 同源 TTS 代理（Firefox/Safari mixed-content）、c2w、旧 18080 栈、8015/8016 清理未做。
5. `data/actions/actions.json` 当前为空；自定义空闲动作帧未恢复。
6. `voice_ab_signoff.json` 未生成；f03 走 BASELINE-CHANGE，不启用 voice-change 模式。

## 4. 发布坐标

- 发布 tag：`v0.1.1`（annotated）
- 本地提交：当前 release commit（见 `git log`）
- GitHub `main`：发布快照（保留远端 `config.yaml`）
- 完整历史：`deploy-150-20261205` / `deploy-150-backup`
- 150 配置：`REF_FILE=zh_meet_f03`、prebuffer 2.5、qwen4-35b；生产 cache 33 f03 + 32 ref1
