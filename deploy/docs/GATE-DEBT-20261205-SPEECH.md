# Gate Debt — avatar/action + speech_text（2026-12-05）

> 用途：记录**还未闭环**的性能门禁与补跑前置条件。不要用旧 GATE.md 冒充当前代码通过。

## 1. 已提交 / 线上

- 静态主题 + 浏览器声纹：`07a885f`
- Profile 语音变更记录：`b914b23`
- 生产 8010：13:40:38 重启过，当前加载的是**未提交**的 avatar/action + speech_text 工作树代码；`REF_FILE=zh_meet_f03`。

## 2. 未提交（受管，等门禁）

- `avatars/remote_m150_avatar.py`：自定义空闲动作帧
- `web/index.html`：首页动作接线 + 主题（主题部分也因同一文件被押后）
- `tests/test_remote_m150.py`、`tests/test_index_voice_select.py`
- `scripts/prepare_idle_action.py`、`web/assets/a36_action_ref.jpg`
- `tts/speech_text.py`、`tts/base_tts.py`、`host/brain.py`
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
4. 通知用户验证；**不要**在会议中重启或跑 `sync-150.sh`。

## 5. 当前不要做

- 不要跑 `sync-150.sh`（会覆盖 8010 正在加载的未提交代码）。
- 不要在会议中重启 8010/切 profile。
- 不要拿 `action_e2e_b`/`action_e2e_a_trim_all` 当当前代码的 gate。
