# 鲲语舞台验收 v2：先验声画，再验首声

这份标准用于发版判定，不替代 [现场走台清单](STAGE-DEMO-ACCEPTANCE-20261209.md)，不改变舞台服务或既有基线。没有同版本原始证据时标 **REVIEW，不放行**。历史 PASS、浏览器回环、物理投影音响是三种不同证据，不互相替代。

| 门禁 | 通过条件 |
| --- | --- |
| 声画内容（先做） | 项目既有限值保持：帧媒体偏差绝对值 p50 ≤100 ms / p95 ≤150 ms，校准口型包络偏移 ≤150 ms，视频 ≥28.5 fps，视频间隙 P99 ≤120 ms；同时必须有可听长段自然话术、嘴部活动、无分组丢失/渲染丢帧/重同步丢帧或音频独播。单测时钟对齐、人头或衣服移动，不算口型对齐。独立收集设备实拍，至少审看长句头、中、尾。 |
| 现场阻断项 | 冷起首字、缓存/实时接续 FIFO、≥30 秒自然长句、进退全屏与刷新、FTB 切黑恢复、PANIC 实际静音和恢复、字幕隐藏/重连不漏出旧内容、完整走台。两轮无双声、断句、旧声或旧字幕；每个场景有时间点及录到同场投影音响的证据。 |
| 首声 | 开场触发到第一声，与问句结束到回答第一声分开。开场 p50 ≤0.5 s；缓存答复 p50 ≤0.5 s；未命中 p50 ≤3.2 s。每组至少 100 个完整试次才报告 P99，附 n、p50、p95、P99、最大值。问答的缓存与实时各自要求 P99 ≤同环境旧版的 50%（性能目标，不是已达标数）；开场 P99 只记录，沿用既有 p50 门槛。 |
| 缓存/真实端到端 | 必须分别跑全命中和指定实时未命中。用接收侧 PCM/可闻采集判定，不用 ASR final、TTS 首包、服务端 start/end 代替可闻。无声、负延迟、缺样保留为失败或证据不足；全命中仅允许跳过该组“实时未命中”指标。 |
| ASR、TTS、LLM、渲染组件 | 沿用 `scripts/optimization_gate.py` 既有基线阈值，核查整段 CER（漏识别也计入）、TTS 首包/预缓冲/供给与间隙、LLM 首 token/全量/结构、渲染帧率/帧数及每份画面质量指标。WARN、空配对或缺原始数据不能亮绿灯。 |
| 单元、浏览器与恢复 | 既有测试不改判据，已知基线失败保留，不得称全绿。隔离回归与现场结果分开记录，验收要保留完整测试报告。 |

## 证据束与执行

先通过既有命令生成原始报告，以及浏览器/WebRTC、同场录像和测时脚本生成的原始记录。测试入口不能打到舞台当前会话；先由值守人确认隔离槽位/配置。现有源报告都不要手改：

- `units`：`python scripts/optimization_gate.py --unit-only --unit-tests "$(python scripts/stage_acceptance_gate.py --print-unit-modules)"`。固定 41 项计划包含该版本已批准的 31 个离线模块和舞台回归，不能靠输入报告自删。模块漏跑、零用例、部分跳过一律 REVIEW；明确失败仍为 FAIL。
- `av`：隔离 Chromium 的 `tests/tools/av_sync_gate.py --require-evidence`；
- `components`：`scripts/optimization_gate.py --components asr,tts,llm,render`；
- `cache-hit` / `cache-miss`：相同隔离测试、分别指定缓存工作负载，开启 `KUNYU_E2E_PCM_TIMING=1` 保存接收侧证据。

把 JSON 放同一目录，`manifest.json` 记录：`schema: kunyu-stage-v2`；`candidate_sha` 为完整提交；`setup` 含 `capture_profile`、`workload_sha256`、`video`、`audio`、`browser`、`environment`。每个 `reports.<名>` 记录 `file`、`sha256`、`candidate_sha` 和 `capture_profile`。报告中的不合格条目优先为 FAIL，缺项或不可读则 REVIEW。摘要不能代替独立检查。

- `venue` 含 `source: projector_speaker_recording`、`candidate_sha`、`profile`、`reviewer` 及 `scenarios`；场景名参见执行器 `VENUE`，每项记录 `status`、`recording_sha256`、`timecode`。
- `latency` 按 `opening`、`cache_hit`、`cache_miss` 分组；`candidate`、`baseline` 各记录 `candidate_sha`、完整 `setup`、`source: audible_receiver`、`recording_sha256`、`origin`（开场 `trigger_to_audible`，问答 `question_end_to_audible`）。`attempts` 中每次试次有唯一的 `id` 和 `seconds`；未听到填 null，不能删该样本。基线和候选问答必须是同一套试次 ID；P99 使用 nearest rank。
- 文件哈希只用来核对输入是否被替换，不能证明采集来源；外放录音与判读记录仍由现场值守人核对。不要把现场录音或私人逐字稿提交到 Git。

`python scripts/stage_acceptance_gate.py /path/to/manifest.json`：退出 0 为 PASS、1 为 FAIL、3 为 REVIEW。只读取证据，不启动服务、会议或发布。

### 最小清单起点

下例只生成空清单；不会伪造测试、录像或可闻样本。先在采集工作树定位完整提交，再运行。将工作负载摘要替换为真实素材清单的 SHA-256，并填写真实设备组合；模板不能放行。只对本候选本次运行生成的原始报告设置版本与采集配置，不能给历史报告改标签。

```sh
mkdir -p acceptance && cd acceptance
python - <<'GENERATE'
import json, subprocess
from pathlib import Path
sha = subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
setup = {k:"" for k in ("capture_profile","video","audio","browser","environment","workload_sha256")}
m = dict(schema="kunyu-stage-v2", candidate_sha=sha, setup=setup, reports={}, venue={}, latency={})
Path("manifest.json").write_text(json.dumps(m, indent=2) + "\n")
GENERATE
```

报告摘要：`sha256sum <报告文件>`。AV 生产者的 `status` 是渲染器健康快照，不是总体判定；核对 `checks` 和原始 `summary` 后再汇总。组件和端到端报告必须是 `kunyu.optimization_gate.v1`。对齐两版的同一提交基线、相同试次 ID 和设置；不承认命中组与未命中组分别挑选旧版本。逐条对照 `host_actions` 的应播顺序与接收 PCM，漏句不能通过。

字幕/话术专项：`python scripts/speech_gate.py --out-dir <隔离产物目录>`。保留既有 JSON 和 Markdown 字段；语料和 fuzz 计数来自实际完成的 unittest subTest。全跳过、部分跳过、全部未启动、子进程超时均不能宣称通过；自检不等于字幕在现场排版与可读性合格。
