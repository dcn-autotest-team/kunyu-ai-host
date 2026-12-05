# 鲲语 AI 会议主持 — 初始版本 v0.1.0（2026-12-05）

> 状态：**初始内部版本**。发布 150 生产树快照；不是对外 GA，不改变“源码真身 Windows/git”的约定。
> 发布提交/tag 以文末“发布坐标”为准；门禁债务与已知限制见第 4 节，不能把“已发布”当成“性能门禁全绿”。

## 1. 版本内容

- 会议主持状态机：开场、议程推进、点名问答、打断、收尾、纪要。
- 150 生产链路：app HTTPS `8010`、MuseTalk render `18830`、Qwen3-TTS `8002`（默认 `zh_meet_f03`，20 个音色）、SenseVoice ASR `18800`、Qwen4-35B LLM `18010`。
- 音色库：克隆/上传/试听/A/B、主持页按会话选音色、服务端 ASR 识别、`seed_voices_8002.py` 容器重建自愈。
- 浏览器声纹：CAM++ 浏览器端 embedding、SQLite 持久化、`meeting_key + turn_id` 回写；本版修复跨会议错标（`engine.store.meeting_key`）和无参导出全部标签。
- 语音/字幕双通道：speech-first 改写 + display 原文；框线/表格/代码/Mermaid/HTML/LaTeX 不进入 TTS/字幕；177 corpus / 23 类 / 200 fuzz 自动门禁。
- 外挂采集一键/无感链路：`kunyu-capture-oneclick.cmd`、Edge/Chrome 演示 profile、自动开页/开画面/开始会议；浏览器电脑声音/麦克风回退。
- 会议资料库轻量版：本地 BM25 + 引用 chip + 纪要“资料依据/资料缺口”。
- 运维：GitHub 发布快照 + `deploy-150-20261205` 完整历史分支；`sync-150.sh` 同步时同时写 root/web `VERSION`。

## 2. 验证证据

| 项 | 结果 | 证据 |
|---|---|---|
| 全量 unittest | **815 tests, OK (skipped=4), exit 0** | `tests/baseline/gates/20261205_v010_full_unittest.txt` |
| dry-run | **PASS**（imports/config/baseline valid，self-check 34 PASS） | `tests/baseline/gates/20261205_v010_dryrun.txt` |
| unit gate | **PASS（22 modules，f03 基线）** | `tests/baseline/gates/20261205_v010_unit_f03.GATE.md` |
| speech/caption gate | **PASS（57 tests / 177 corpus / 23 类 / 200 fuzz）** | `tests/baseline/gates/20261205_v010_speech.SPEECH-GATE.*` |
| components gate | **PASS（ASR/LLM/render PASS；TTS WARN，无 FAIL）** | `tests/baseline/gates/20261205_v010_components_f03.GATE.md` |
| E2E-A 全缓存 | **PASS**（9/9 命中；final→audio p50 0.211s、opening 0.210s、1665 帧、15 转写、4/4 动作、CER 3.68%） | `tests/baseline/gates/20261205_v010_e2e_a_final.GATE.md` |
| E2E-B 缓存 miss | **PASS**（8/9 命中 + 1 live；final→audio p50 0.250s、opening 0.207s、1665 帧、15 转写、4/4 动作、CER 3.68%） | `tests/baseline/gates/20261205_v010_e2e_b_final.GATE.md` |
| 真实 Windows/60min | 未跑 | 见 `TODO-MASTER-20261205.md` P1 |

> E2E 用 `KUNYU_E2E_PCM_TIMING=1` 的接收端 PCM 时钟计算 `final_to_audio`，避免缓存命中无 render 日志导致指标为空；E2E-A/B 均为 0 FAIL。缓存命中计数证据见 `tests/baseline/gates/20261205_v010_e2e_cache_evidence.md`（A 9/0，B 8/1）。
> TTS 时长基线已按 `BASELINE-CHANGE-VOICE-F03-20261205` 从 ref1 迁到 f03；旧基线保留。f03 固定句缓存已重建 33 条并加入生产 cache（当前 33 f03 + 32 ref1）。

> 全量测试跳过的 4 项：2 项 `soundcard` 设备依赖、1 项现场实时 LLM 纪要 E2E（`KUNYU_REAL_LLM_TEST=1` 才跑，本次单独跑通过）、1 项条件跳过。实时 LLM E2E 单独命令：`KUNYU_REAL_LLM_TEST=1 venv/bin/python -m unittest tests.test_minutes_real.RealMagpieMinutesTest`。

## 3. 部署与回滚

- 150：系统 systemd/容器按 `AGENTS.md` §1；代码同步按 §2（先 commit，再 `sync-150.sh`）。
- 回滚应用：`ssh kuntai 'systemctl stop kunyu-app'` / 恢复上一版代码后 `sync-150.sh --force`。
- 回滚音色：恢复 `/root/kunyu-backups/config-voice-change-20261205-133630/config.yaml` 并重灌 ref1（仅回退场景；当前默认 f03）。
- 数据（纪要/KB/admin.db）不在代码回滚范围，需单独备份。

## 4. 已知限制 / 门禁债务（发布时必须带出）

1. **voice A/B signoff 未生成**：f03 走 `BASELINE-CHANGE-VOICE-F03-20261205`，未启用 gate 的 `matcha_zh_baker` voice-change 模式；signoff 只豁免旧音色相似度，本版没有用它绕过 CER/时长/gap。
2. **speech_text 误伤正常文本**：`覆盖率>90%`、`1000~2000`、`C#`、`a->b` 等会被删符号/合并/整句 fallback；P1-2 未修。
3. **声纹 API 无鉴权**：`/api/host/voiceprints`、`/api/host/speaker-labels` 仍无 token/session；本版只修了无参导出和 `meeting_key`。只在 LAN/本机使用，不要暴露公网。
4. **真实长稳未验收**：Windows 麦克风/系统音频 20–30 分钟、60 分钟会议、24h render RSS 均未做。
5. **8002 自愈/种子保护**：`prod-tts` `restart=no`、无 healthcheck；DELETE 种子和 `CustomVoice` 无 voice 崩溃属共享服务 owner。
6. **c2w/旧栈**：c2w 18817 inactive；卡 0 旧 18080 栈仍在监听；8015/8016/8020 旧实例未清理。
7. **自定义空闲动作数据**：生产 `data/actions/actions.json` 曾缺失导致 8010 启动崩溃；已恢复为空列表并让服务重新 active。若要恢复动作帧，需按 `scripts/prepare_idle_action.py` 重新生成并写回配置。

## 5. 发布坐标

- 发布 tag：`v0.1.0`（annotated；门禁全绿后已重新打/重推）
- 150 本地提交：release commit（见 `git log`）
- GitHub `main`：发布快照（保留远端 `config.yaml`）
- GitHub 完整历史：`deploy-150-20261205` / `deploy-150-backup`
- 150 当前配置：`REF_FILE=zh_meet_f03`、`omni_tts_prebuffer_sec=2.5`、`HOST_LLM_MODEL=qwen4-35b`
- 基线变更：`deploy/docs/BASELINE-CHANGE-VOICE-F03-20261205.md`
- f03 归一化单元/组件/E2E 证据：`tests/baseline/gates/20261205_v010_*`（含 `20261205_v010_e2e_cache_evidence.md`）

