# Gate Debt — avatar/action + speech_text（2026-12-05）

> 用途：记录**还未闭环**的性能门禁与补跑前置条件。不要用旧 GATE.md 冒充当前代码通过。

## 0. 根治架构（2026-12-05）

根因不是“某个表格没识别”，而是**一条 LLM 文本同时服务耳朵和眼睛**。业内共识是按模态分离：

1. **L0 生成契约**：LLM 直接产出 `speech`（可口述）+ `display`（富文本）两个字段，schema 校验；普通回答零额外调用。
2. **L1 speech-first 改写**（已实现，未提交）：结构化 display 只对 TTS 做一次受约束改写，display 原样进 host_log/纪要；失败回退确定性 renderer；按 hash 缓存。
3. **L2 确定性 renderer**（已实现）：表格/图/代码/HTML/LaTeX/JSON 等 alt 摘要 + fail-closed scrub。
4. **L3 TTS 文本规范化**（待做）：数字/URL/缩写/SSML；参考 NeMo text processing / SSMD。
5. **L4 校验与可观测**（部分）：禁用 token 门禁、177 corpus/200 fuzz、流式前缀/分块；待加 ASR 回环 CER 与线上 fallback 指标。

L1 代码：`host/speech_first.py`、`host/brain.py`、`tests/test_speech_first.py`；已通过 7 个 speech-first 测试 + 52 个 say-queue 回归。
L0 尚未实现；下一步用 JSON schema/structured output 让模型一次产出 speech/display，消除 L1 的额外调用。

## 1. 已提交 / 线上

- 静态主题 + 浏览器声纹：`07a885f`
- Profile 语音变更记录：`b914b23`
- 生产 8010：13:40:38 重启过，当前加载的是**未提交**的 avatar/action + speech_text 工作树代码；`REF_FILE=zh_meet_f03`。

## 2. 未提交（受管，等门禁）

- `avatars/remote_m150_avatar.py`：自定义空闲动作帧
- `web/index.html`：首页动作接线 + 主题（主题部分也因同一文件被押后）
- `tests/test_remote_m150.py`、`tests/test_index_voice_select.py`
- `scripts/prepare_idle_action.py`、`web/assets/a36_action_ref.jpg`
- `host/speech_first.py`、`host/brain.py`（speech-first 改写 + display 双通道）、`tests/test_speech_first.py`
- `tts/speech_text.py`、`tts/base_tts.py`
- `web/assets/js/caption-text.js`、`tests/test_tts_markdown_clean.py`、`tests/test_caption_text_js.py`
- `tests/speech_corpus.py`、`tests/test_speech_gate.py`、`scripts/speech_gate.py`
- `scripts/optimization_gate.py`（新增 speech/theme/voiceprint 到 curated unit）
- gate artifacts（`20261205_*`、`SPEECH-GATE.*`）

## 3. 当前阻塞

1. **生产 8010 正在开会**（live meeting），load 高；E2E/组件是 exclusive，不能跑。
2. **voice/cache 不一致**：
   - 当前 `config.yaml`: `REF_FILE: zh_meet_f03`
   - `meeting_host/cache/clips/a36/*/meta.json`: 32/32 仍是 `voice: zh_female_ref1`
   - E2E-A 全缓存 key 含 voice；直接跑会 9/9 miss，0.5s 目标必然失败。
   - Avatar E2E-A/B 的旧 PASS（`20261205_action_e2e_a_trim_all`、`action_e2e_b`）是**换 voice 前**的数据，不能当当前通过。
   - 2026-12-05 14:45 又新增 8 个用户参考音色到 8002（`zh_f5_basic`、`zh_spark_*`）；默认仍是 `zh_meet_f03`。TTS 基线/缓存与新音色差异更大，必须先定 voice 再跑门禁。
3. **TTS 组件基线**是旧 voice（prod_qwen/ref1）；当前 voice 已变，components 的 TTS 指标可能 WARN/FAIL，需要按 BASELINE-CHANGE 流程或换回旧 voice。

## 4. 补跑顺序（环境空闲后）

### 4.1 先决定 voice/cache

二选一，需产品确认：

- A. 保留新 voice `zh_meet_f03`：用 `avatars.fixed_cache_build` 按 E2E 的 9 条 host 文本重建 cache（`--voice zh_meet_f03`），并确认 voice 变更的 signoff/baseline 记录；然后跑 components/E2E。
- B. 回滚旧 voice `zh_female_ref1`：按 `/root/kunyu-backups/config-voice-change-20261205-133630/` 恢复 `config.yaml`，并重新 seed ref1；然后旧 cache 可复用。回滚需重启 8010，会议中禁止。

### 4.2 五道门禁（qwen4 基线）

```bash
cd /root/kunyu-app

# 1) dry-run
venv/bin/python scripts/optimization_gate.py --dry-run \
  --baseline tests/baseline/20261205_qwen4_full_clean

# 2) unit + speech/theme/voiceprint static
venv/bin/python scripts/optimization_gate.py --unit-only \
  --baseline tests/baseline/20261205_qwen4_full_clean \
  --timestamp 20261205_final_unit_v5

# 3) components
venv/bin/python scripts/optimization_gate.py --components asr,tts,llm,render \
  --baseline tests/baseline/20261205_qwen4_full_clean \
  --timestamp 20261205_final_components_v2

# 4/5) E2E-A/B on isolated 8020 (app must be rebuilt for chosen voice/cache)
BENCH_API=https://127.0.0.1:8020 KUNYU_E2E_PCM_TIMING=1 \
venv/bin/python scripts/optimization_gate.py --components e2e --skip-unit \
  --baseline tests/baseline/20261205_qwen4_full_clean \
  --target-final-audio 0.5 --target-opening-audio 0.5 \
  --timestamp 20261205_final_e2e_a

# E2E-B：重启 8020 用 cacheB（删指定 KB answer clip），再跑 3.2/0.5
```

8020 启动/停止见 `deploy/docs/SPEECH-TEST-CASES.md` 与 `optimization/integration/ACTIVATE.md`；
`HOST_FIXED_CACHE_DIR` 用隔离副本，不动生产 `meeting_host/cache`。

### 4.3 全绿后

1. 提交 avatar/action + speech_text + gate artifacts；
2. 更新 `web/VERSION` 与根 `VERSION`；
3. 重新生成 `deploy150/git-backup/patches/kunyu-150-merge-20261205.patch`（`b3a3a40..HEAD`，`--binary`，排除 `deploy150/`）；
4. 通知用户验证；**不要**在会议中重启或强推 main（旧脚本 `sync-150.sh` 已删除，部署走 GitHub 拉取）。

## 4.4 已完成的可做项（2026-12-05 15:20）

- Unit gate `20261205_final_unit_v6`：**PASS，22 modules**（含 speech-first、speech gate、主题、声纹前端+后端测试）。
- 静态主题/声纹 UI `07a885f`；manage base-path `1be04cf`；relay 工具/文档 `513f671`；TODO/语音文档已提交。
- TTS 此刻 155% CPU（其他 agent 占用），**f03 gate cache 重建与 components/E2E 仍阻塞**；不要在高 TTS 负载下重建/测量。

## 5. 当前不要做

- 不要覆盖 8010 正在加载的未提交代码（GitHub 拉取只在工作树干净时生效，`git_sync` 会自己让路）。
- 不要在会议中重启 8010/切 profile。
- 不要拿 `action_e2e_b`/`action_e2e_a_trim_all` 当当前代码的 gate。
