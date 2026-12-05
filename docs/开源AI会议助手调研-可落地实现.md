# 开源 AI 会议助手调研：哪些实现可以拉进鲲语

日期：2026-12-04
范围：轮次/打断、议程主持、纪要、ASR/说话人、RAG、TTS/数字人、字幕 UI、入会、评测。
结论口径：只写“能落到文件/函数/参数”的实现；“未验证”单独标注。

## 0. 一页结论

1. **没有可直接拿来主持中文会议的开源整包。** 但分项都有成熟实现，且比鲲语现在的做法更细。
2. **鲲语最大的短板不是 LLM，而是会话层太薄。** 现在 ASR 只给“句末一整句”：没有 partial、没有开口/停顿事件、没有说话人；`brain.py` 只能靠文本长度猜“是不是插话”，没有显式发言权状态。
3. **最值得立刻抄的 8 个实现：**

| # | 实现 | 来源（已核源码/实测） | 对鲲语的作用 |
|---|---|---|---|
| 1 | 轮次参数体系：端点 0.5/3.0s、打断最短 0.5s、误打断 2.0s 恢复、附和边界 1.0s | `livekit-agents 1.9.1` `livekit/agents/voice/turn.py` | 给现有 `TURN_GAP=1.2`、`_is_substantive` 一套可解释的基准 |
| 2 | start/stop 策略分离：VAD+转写双起点；端点分析器+LLM 完成判定多终点 | `pipecat-ai 1.17.0` `pipecat/turns/` | 把“有人开口”“说完了”拆成两个独立判定，不再用一个 `_turn_id` 包打天下 |
| 3 | Smart Turn v3.2：8.3MB ONNX，CPU 8–18ms，按“语义完整”而非静默时长断句 | `pipecat-ai 1.17.0` 内置 `smart-turn-v3.2-cpu.onnx` | 解决“问题和”“开一下这个”被 600ms 静默切断 |
| 4 | LLM 轮次完成标记 ●/◐/○：让 LLM 先判“话说完没”，再决定答不答 | `pipecat/turns/user_turn_completion.py` | 避免对半句话抢答；可复用现有 Magpie |
| 5 | 议程 ledger：`is_request_satisfied / is_in_loop / is_progress_being_made / next_speaker`，`max_stalls=3` | `autogen-agentchat 0.7.5` Magentic-One | 把“这项聊完没/是否跑题/该不该推进”变成结构化判定 |
| 6 | “没有新信息就不行动” | `metagpt 0.8.1` `Role._observe()` | 主持人闭嘴的默认态，避免定时器式追问 |
| 7 | CAM++ 声纹 + `AutoModel(spk_model="cam++")`，支持 `device="npu:0"` | 本机 `funasr` 源码 | 每条 ASR  utterance 已有 WAV，可直接加说话人聚类 |
| 8 | CosyVoice2 流式首包 481ms（NPU 实测） | 项目已有验收记录 | 对掉 Kuntai 整句并行合成的 3–4s 首声 |

4. **1228 前不要做的大改：** 换数字人、入会 bot、全双工 Moshi、AEC 真打断、向量库/RAG 重构。理由见 §10。

## 1. 取证说明

- 12 路并行调研：轮次/打断、入会 bot、流式中文 ASR、纪要与议程、实时语音架构、数字人、中文会议生态、主持策略、会中 RAG、字幕 UI、流式 TTS、评测。
- 本机网络：GitHub `api.github.com` / `codeload.github.com` 需 `curl --noproxy '*'` 直连；`raw.githubusercontent.com` 不通；WebSearch 本轮限流。可用通道：清华 PyPI 镜像（下载 wheel 读源码）、Gitee、cn.bing。
- 本文标注“已核”的结论，均来自本机解包源码、项目现有代码或本机实测；标注“未验证”的，不作为落地依据。

### 1.1 调研覆盖（12 路）

| # | 方向 | 主要对象 | 本轮最有用的结论 |
|---|---|---|---|
| 1 | 轮次/打断 | LiveKit、Pipecat、TEN、Vocode、RealtimeSTT、Moshi | 0.5s 打断 + 2s 误打断恢复 + 1s 附和时间边界；先暂停再判，不要等 ASR final |
| 2 | 入会 bot | Vexa、Attendee、meetingbot | per-speaker 来自平台 track；空 speaker 不猜；1228 用不上 |
| 3 | 流式 ASR | FunASR、SenseVoice、sherpa-onnx、Whisper | 150 SenseVoice final 最稳；partial 用 paraformer-streaming；在线说话人用 HybridSpeakerTracker |
| 4 | 纪要与议程 | Meetily、MeetingScribe、LangChain、AutoGen | 三阶段 prompt + action item 强制带时间戳；ledger 强制 reason |
| 5 | 实时架构 | pipecat、livekit、TEN、Open-LLM-VTuber、HF S2S、Moshi | 打断是控制消息；turn token/generation；结果提交与发声分离 |
| 6 | 数字人 | LiveTalking、MuseTalk、Ultralight、Ditto、EchoMimic | 4090 保留 MuseTalk；910B 只承诺 Ultralight；640ms 批是首帧硬下限 |
| 7 | 中文生态 | 通义听悟、飞书妙记、腾讯会议、FunASR、3D-Speaker、Cicada | 鲲语差异化在主持+KB+私有化；短板是说话人/待办/导出 |
| 8 | 主持策略 | AutoGen、MetaGPT、CAMEL、CrewAI、OAI 论文 | 三层推进门；预算化提示；没有新信息就不行动 |
| 9 | 会中 RAG | mem0、Graphiti、Letta、LlamaIndex、GraphRAG | 不换 L1；先修 async 阻塞 + 预算 + 预热/预取/缓存 |
| 10 | 字幕 UI | Speechmatics、RealtimeSTT、Pipecat、whisper-web | 只追加 final、单一 partial 尾巴、固定槽位、尊重滚动 |
| 11 | 流式 TTS | CosyVoice2、IndexTTS、F5、GPT-SoVITS、ChatTTS | Kuntai 是“假流式”；先首片即喂；CosyVoice2 481ms 是升级路径 |
| 12 | 评测 | Full-Duplex-Bench、VoiceBench、AMI、AISHELL-4 | 现有基线可用；缺事件时间戳、误打断率、抢话率、action F1 |

## 2. 鲲语现状诊断：不是模型问题，是会话层薄

当前链路（`docs/交接文档-鲲语-1228启动会.md`）：

```text
麦克风 / loopback → 16k PCM / 100ms → 150 SenseVoice（能量分段，逐句 final）
→ brain.py（关键词/议程/LLM）→ LiveTalking /human → 150 TTS → MuseTalk → WebRTC
```

已核实的 10 个具体缺口：

| # | 缺口 | 证据（文件:行） | 影响 |
|---|---|---|---|
| 1 | 所有 ASR 后端都不发 partial；`on_delta` 从未被调用 | `host/kuntai_asr.py:60-63`、`host/runner.py:143` | 前端“正在听”永远为空；主持无法预判轮次 |
| 2 | 没有“开口/停顿”事件，brain 只收到 final | `host/kuntai_asr.py:102-153` 只有能量分段与 `_flush_locked` | 无法在句末前准备，也无法区分“思考停顿”与“说完了” |
| 3 | 端点判定是固定 600ms 静默 | `host/kuntai_asr.py:25-27`（`SILENCE_FRAMES=6`） | 中文长句在逗号/换气处被切断，产生碎片 |
| 4 | 发言权是一个全局 `_turn_id`，没有 per-speaker/floor 状态 | `host/brain.py:130-131`、`283-284` | 多人重叠时无法判断谁在说、该让给谁 |
| 5 | 插话判定是“去掉标点后 ≥4 字” | `host/brain.py:261-264` | 对短指令、附和、方言不鲁棒；没有“主持人说话时”的动态阈值 |
| 6 | 播报时麦克风与 loopback 一起被门控成静音 | `host/runner.py:240-245` | 无 AEC 时的必要妥协，但代价是主持说话期间完全听不见会场 |
| 7 | 自声过滤靠固定文本标记 | `host/brain.py:56-68` | 改任何主持台词都必须同步维护，否则旧录音会触发“下一项” |
| 8 | 议程只有 title/minutes/status，没有 goal/done_when/owner | `host/brain.py:89-114` | 无法判断“这项是否聊完”，只能靠人喊“下一项” |
| 9 | 静默监控定时器已被移除，冷场提示能力缺失 | HEAD 有 `_monitor_loop`；工作区已删；当前只有 `on_final` 事件驱动 | 不会误追问，但也不会主动救场 |
| 10 | 纪要靠关键词抓“决定/待办” | `host/brain.py:565-567` | 没有结构化 action item（owner/due/依据），说话人标签也没有 |

补充：`host/brain.py` 当前工作区相对 HEAD 有 415 行改动，旧的 `_monitor_loop`（12s 静默、15s 主持空闲、最多 2 次、25/60s 间隔）是在这轮改造中被删掉的。**不能直接恢复旧逻辑**——真实会议基线里它造成了 3 次误追问（`tests/baseline/README.md`）。

## 3. 轮次与打断：最优先的一层

### 3.1 LiveKit 的参数基线（已核源码）

文件：`livekit-agents 1.9.1` → `livekit/agents/voice/turn.py`

```python
_ENDPOINTING_DEFAULTS = {"mode": "fixed", "min_delay": 0.5, "max_delay": 3.0, "alpha": 0.9}
_STREAMING_ENDPOINTING_DEFAULTS = {"mode": "fixed", "min_delay": 0.3, "max_delay": 2.5}

_INTERRUPTION_DEFAULTS = {
    "enabled": True,
    "discard_audio_if_uninterruptible": True,
    "min_duration": 0.5,          # 少于 0.5s 不算打断
    "min_words": 0,               # STT 模式下可用词数门槛
    "resume_false_interruption": True,
    "false_interruption_timeout": 2.0,  # 打断后 2s 没继续 = 误打断，恢复原播报
    "backchannel_boundary": (1.0, 1.0), # 主持每轮开头/结尾 1s 内的附和抑制
}
```

另有 `PreemptiveGenerationOptions`：默认开启“用户还没说完就先跑 LLM”，但 `preemptive_tts=False`（不提前合成），`max_speech_duration=10.0`（超过 10s 的发言不预生成）。

**对鲲语的意义：**
- 现有 `TURN_GAP=1.2` 介于 LiveKit 的 0.5 与 2.0 之间，可保留；但缺 `false_interruption_timeout=2.0` 的恢复逻辑。
- 现有“附和不算打断”只有中文 2 字表；LiveKit 用时间边界（主持轮次首尾 1s）抑制附和，更稳。
- “预生成”对鲲语是明确机会：ASR final 前先跑 LLM，可把首声压 0.5–0.7s。

### 3.2 Pipecat：start/stop 分离（已核源码）

文件：`pipecat-ai 1.17.0` → `pipecat/turns/user_turn_strategies.py`

默认组合：

```text
start: [VADUserTurnStartStrategy, TranscriptionUserTurnStartStrategy]
stop:  [TurnAnalyzerUserTurnStopStrategy(LocalSmartTurnAnalyzerV3)]
```

- `start_mode=FIRST`：VAD 或转写任一先到就算开口。
- `stop_mode=ALL`：所有 stop 策略都同意才算说完。
- `MinWordsUserTurnStartStrategy` 的动态阈值：**主持说话时**要求 `min_words`，**主持不说话时**只要 1 个词（中文按字符计数）。文件：`pipecat/turns/user_start/min_words_user_turn_start_strategy.py`。
- 另有 `LLMTurnCompletionUserTurnStopStrategy`：让 LLM 每次回复以 `●`（说完）/`◐`（马上继续）/`○`（需要时间）开头，由标记决定轮次是否结束。文件：`pipecat/turns/user_turn_completion.py`。这是“用 LLM 判轮次”的轻量实现，不需要额外分类模型。

**对鲲语的意义：**
- 把“有人开口”（VAD/能量）与“说完了”（端点）拆开；`brain.on_final` 不再是唯一入口。
- 主持说话时才用 4 字门槛，主持不说话时 1 字就该触发“有人接话”；这正好补 `_is_substantive` 的静态缺陷。

### 3.3 Smart Turn v3.2：本机中文实测（已实测）

来源：`pipecat-ai 1.17.0` 内置 `pipecat/audio/turn/smart_turn/data/smart-turn-v3.2-cpu.onnx`（8.3MB，ONNX，CPU）。
参数：`stop_secs=3`、`pre_speech_ms=500`、`max_duration_secs=8`、阈值默认 `prob > 0.5` 判“说完”。
特征：Whisper 风格 log-mel，纯 numpy；16k 单声道；截取最后 8 秒。

本机实测（RTX 4090 机器，CPU onnxruntime 1.32）：

- 合成中文会议 `tests/fixtures/meeting_main.wav`：6 个完整句末概率 0.945–0.99；在第一个逗号处切断时，3 个样本降到 0.035/0.171/0.214。
- 真实中文会议 `tests/fixtures/meeting_real_short.wav`（AISHELL-4）：句末带问号/句号的片段 0.971–0.982；明显半句（“…一些”“问题和”）0.006–0.008。
- 推理耗时：8 秒窗口 **8–18ms/次**（CPU），不需要 GPU。
- 阈值观察：中文会议里“鲲语，”“好，”这类短前缀概率可达 0.56/0.84；若沿用 0.5 会误判“说完”。**建议会议场景阈值取 0.80–0.85**，而不是默认 0.5。
- 注意：模型权重随 pipecat wheel 分发（包许可 BSD-2-Clause）；模型权重本身的商用许可需在上线前单独确认。

**对鲲语的意义：**
- 现在 `SILENCE_FRAMES=6`（600ms）一到就 flush；可以在 flush 前加一次 Smart Turn：`prob < 0.8` 时最多再等 600–1200ms，仍无新语音才 flush。
- 只对“已经说了 >2s 的 utterance”做二次判定；短指令（“下一项”“散会”）直接 flush，避免增加口令延迟。
- 这样既能少切碎片，又不显著拖慢短指令；代价是长句 final 延迟最多 +1.2s，需要按 1228 验收口径实测。

### 3.4 发言权状态机：按实际代码重画（不要按记忆改）

**先纠偏**：当前 `host/brain.py` 没有 `listening→thinking→waiting→speaking`，也没有 0.35s/2.5s/2s 续说。实际是：

- 会议状态只有 `idle / discussing / closing / closed`（`:122`、`:157`、`:535-547`）。
- “说话中”是布尔 `_speaking`（`:145`），不是状态机。
- `TURN_GAP = 1.2`（`:52`）：交棒后固定等 1.2s。
- `on_final` 决策链（`:192-251`）：`CLOSE/ADVANCE/STOP` → `was_speaking and _is_substantive` → `_yield_floor` → `HANDOFF` → 时间/议程/问答。
- `_is_backchannel`（`:253-259`）：清洗后 `len<=2` 且首字在“嗯对好是”，或命中 14 词小集合。
- `_is_substantive`（`:261-264`）：`len>=4` 且非 backchannel。
- `_yield_floor`（`:266-281`）：只发 `/interrupt_talk` 并置 `_speaking=False`，**没有续说**。
- `_wait_speaking_done`（`:351-380`）：固定 `sleep(2.5)` + 每 0.5s 轮询；打断发生在首次轮询前会空等 10s。
- `runner._gated_frame`（`:227-245`）：主持说话时送静音，**语音打断到不了 ASR**。

建议拆成两个正交维度（不要一次上五个子态）：

```python
class Playout(Enum):   # 主持人播报生命周期（LiveKit 的 agent speech interval）
    IDLE = 0
    SPEAKING = 1
    PAUSED = 2         # 被用户语音暂停（误打断观察窗）
    RESUMING = 3

class Turn(Enum):      # 用户 turn 决策（TEN 的三值 + 鲲语的 HANDOFF）
    LISTENING = 0
    THINKING = 1       # 已回答/已提交，等 LLM
    WAITING = 2        # 用户交回主持，但不需要回答（HANDOFF）
    YIELDED = 3        # 用户抢到话权，主持让位
```

规则：

1. `Playout.SPEAKING` + 用户语音 ≥0.5s → `PAUSED`，启动 `resume_deadline = now + 2.0`；**先暂停，不销毁**。
2. `PAUSED` 期间来 final：
   - 附和 → 不处理，等 2s 后续播。
   - 实质发言/问句 → `YIELDED`，取消续播，记 `floor_taken_at`。
3. `PAUSED` 2s 到点且无实质 final → `RESUMING`，从**最后一个分句边界**续播，不整句重播。
4. `Turn.WAITING` 只在 `HANDOFF` 命中时进入；2.5s 内无人接话 → 主持提示一次。
5. `on_final` 的判定顺序要改：**HANDOFF / CLOSE / ADVANCE 优先于 `_yield_floor`**。现在“我说完了”4 个字会先被当成实质打断让出话权，再触发 HANDOFF 提示，顺序是反的。
6. 附和判定扩成三层（参考 Vocode + RealtimeSTT）：
   - 短且轻（时长 ≤0.35s 且 RMS 低）→ 附和；
   - 词典命中（嗯/对/好/是/行/可以/没错/收到/明白/继续/嗯嗯/对对对/是是是/行行行/好的好的/明白了/知道了/ok/okay）；
   - `len<=3` 且首字在“嗯对好是行可以没错” → 附和；但显式排除“然后呢/所以呢/后来呢”（这些是追问，不是附和）。

**建议阈值（有来源的才写）**：

| 参数 | 建议 | 来源 |
|---|---|---|
| 打断最短语音 | 0.5s | LiveKit `min_duration` 默认 0.5 |
| 流式端点下限 | 0.3s | LiveKit streaming `min_delay` 0.3 |
| 误打断恢复 | 2.0s | LiveKit `false_interruption_timeout=2.0` |
| 附和时间边界 | 主持轮次首/尾各 1.0s | LiveKit `backchannel_boundary=(1.0,1.0)` |
| 主持开口前导静音宽限 | 0.25s | LiveKit `_AGENT_SPEECH_LEADING_SILENCE_GRACE_PERIOD` |
| 中文打断门槛 | 4 字（保持） | 现有 `_is_substantive`；中文按字符 |
| 端点下限 | 0.35–0.5s | 现有 0.35/ASR 600ms；LiveKit 0.5 |
| 端点上限 | 2.5s | 现有设计；Pipecat smart-turn `STOP_SECS=3` |
| `TURN_GAP` | 0.3–0.5s | 现有 1.2 太长；LiveKit 0.5 / Pipecat 0.6 |
| 预卷 | 500ms | RealtimeSTT 默认 1.0s 太长；Pipecat pre-speech 500ms |

**实施顺序（轮次组给出的低风险→高风险）**：

1. 只改判定，不改音频路径：扩 backchannel 词典 + `difflib` 回声指纹（相似度 >0.75 判为主持回声）+ HANDOFF 优先。可单测，无自激风险。
2. 加 `backchannel_boundary` 1.0s：主持开口后 1s 内的重叠语音一律不算打断。
3. `TURN_GAP 1.2 → 0.4`；`_wait_speaking_done` 去掉固定 2.5s。
4. 加 `Playout.PAUSED + 2s` 框架，但**先影子模式**：只记录“本应暂停”的事件，观察误报率，不真正暂停。
5. 验证 LiveTalking `/interrupt_talk` 是否支持 pause/resume；若只支持销毁式停止，“续说”只能重新合成剩余分句，可能重复 1–2 字。
6. 最后才做 barge-in 探针（需要先解决 AEC 或回声指纹）。

**关于 Smart Turn 的中文能力**：上游没有声明中文训练；轮次组因此建议不直接拿来跑中文。但本机实测（§3.3）在 AISHELL-4 真实片段上句末 0.971–0.982、半句 0.006–0.008，8–18ms/次，**作为“二次确认、默认关”是可用的**；上线前需用更多中文会议样本校准阈值（0.80–0.85，而非默认 0.5）。

### 3.5 架构层最值得抄的三个机制（不要重写框架）

来自 pipecat 1.17 / LiveKit 1.9 / HuggingFace speech-to-speech（已核源码或文档）：

1. **打断是高优先级控制消息，不是函数调用**。pipecat 的 `InterruptionFrame` 是 `SystemFrame`，能越过已排队的 LLM/TTS 数据；`UninterruptibleFrame`（如工具结果）在打断时保留。鲲语对应做法：`BargeIn` 消息独立于 `_say_queue`，收到时 `/interrupt_talk` → 清空可打断项 → 递增 `generation`。
2. **每轮生成带 turn token + 过期检查**。HuggingFace S2S 的 `CancelScope` 用 `generation`，LiveKit 的 `SpeechHandle` 用 `_interrupt_fut`。鲲语现在只有 `turn=(_turn_id,current)`，建议扩展为 `TurnToken{turn_id, agenda_index, generation}`；在调用 LLM / `/human` / 写 `host_log` 前都检查 `generation`，过期丢弃。
3. **“结果提交”与“发声”分离**。KB/工具结果先写入 `transcript`/`host_log`/纪要，再决定是否发声；即使发声被取消，答案与引用仍保留。现在 `answer_question` 在 `_has_floor` 失败时直接 `return`，答案完全丢失。

另外两个可直接借的默认值：pipecat 上下文摘要 `max_context_tokens=8000`、`max_unsummarized_messages=20`、摘要后保留最近 4 条；LiveKit `ChatContext.truncate(max_items)` 保留首条 system 指令、避免留下“半个 function call”。

**已核实的现有控制面 bug**：`brain.py::_wait_speaking_done` 先 `sleep(2.5)`，若打断发生在首次轮询前，`seen_true` 永远 False，空等 10s 才返回，单线程 `_say_worker` 被卡住。改成 `threading.Event`（`interrupt()`/`_yield_floor` 立即 `set()`），首次 `speaking=True` 后再等 `False`，总超时 30–60s。

**半双工门控的真相**：`runner.py::_gated_frame` 在 `is_speaking()` 时向 ASR 喂静音，所以麦克风/loopback 模式下用户插话到不了 ASR，`_yield_floor` 几乎不可达；只有 WAV 试跑（`mode=="wav"` 直接送 ASR）能验证“边说边被打断”。1228 现场不要宣称语音打断，按钮打断才是可靠入口。

## 4. 议程与主持：把“该不该推进”变成结构化判定

### 4.1 AutoGen Magentic-One 的 ledger（已核源码）

文件：`autogen-agentchat 0.7.5` → `autogen_agentchat/teams/_group_chat/_magentic_one/_prompts.py`

输出强约束 JSON，每个字段都强制带 `reason`：

```json
{
  "is_request_satisfied": {"reason": "...", "answer": true},
  "is_in_loop": {"reason": "...", "answer": false},
  "is_progress_being_made": {"reason": "...", "answer": true},
  "next_speaker": {"reason": "...", "answer": "..."},
  "instruction_or_question": {"reason": "...", "answer": "..."}
}
```

推进逻辑（`_magentic_one_orchestrator.py`）：

```python
if ledger["is_request_satisfied"]["answer"]: 收尾
if not ledger["is_progress_being_made"]["answer"]: n_stalls += 1
elif ledger["is_in_loop"]["answer"]:                n_stalls += 1
else:                                               n_stalls = max(0, n_stalls - 1)
if n_stalls >= max_stalls: 重规划
```

默认 `max_stalls=3`、`max_turns=20`。**这就是“议程项 done_when + 跑题/原地打转 + 提示预算”的成熟结构**，可直接汉化。

### 4.2 MetaGPT 的“没有新信息就不行动”（已核源码）

文件：`metagpt 0.8.1` → `metagpt/roles/role.py`

```python
if not await self._observe():
    logger.debug("no news. waiting.")
    return
```

主持人的默认态应是“观察”，只有满足以下任一才产生发言意图：被点名、明确口令、时间盒到点、done_when 达成、连续跑题。**不要用固定定时器驱动发言。**

### 4.3 建议的三层推进门

```python
def should_advance(item, ev, now):
    if ev.explicit_advance:                 return True, "command"   # 人喊“下一项”
    if now > item.hard_deadline and not ev.leader_speaking:
                                            return True, "timebox"  # 硬超时兜底
    if item.done_when and ev.judge_verdict: return True, "done_when"
    return False, ""
```

- L1 显式指令最可信，先判。
- L2 时间盒只做兜底；领导/上级发言时不做硬切。
- L3 `done_when` 用 LLM judge，规则前置（“进入下一项/就这样定了/没有补充了”），只在“有新 final 且距上次判定 ≥8s”时调用，temperature=0，返回 JSON。
- 每项提示预算：`prompt≤2`、`pullback≤1`、`rollcall≤2`、`summary≤2`；到上限静默并记 `parking_lot`，不要无限催。

### 4.4 中文主持话术（可直接用）

- 总结确认：`我理解是：{一句话}。这样对吗？` → 6s 无反对 → `好，这条记下了。`
- 超时未达成：`这项到时间了，但{done_when}还没落到人身上。是现在定，还是记成待办会后确认？`
- 跑题拉回：`这个点很重要，我先记到会后清单，回到{title}：{done_when}这块我们还没结论。`
- 分歧（不裁决）：`我听到两种意见：{A}，和{B}。差别在{判据}。要不先定这个判据？`
- 冷场第二次换措辞：`看来这一项信息够了，我记一句结论就往下走：{复述}，有异议的现在说。`

### 4.5 其他可借的控场机制（已核源码）

- **TEN 的三值 turn 决策**（`ai_agents/.../ten_turn_detection/turn_detector.py:14-23`）：`unfinished / finished / wait`。`wait` = “我说完了但不需要你回答”，正好对应鲲语的 `HANDOFF`；模型只生成 1 个 token，超时 5s 默认 `unfinished`，另有 `force_threshold_ms=5000` 硬保险。**这个三值语义比二值“打断/不打断”更贴合会议主持**。
- **Vocode 的打断圆场话**（`vocode/streaming/agent/base_agent.py:142-154`）：被打断时先说一句 `cut_off_response`（“抱歉，您先说”），再让出话权。鲲语现在被打断就是静默停止，体验生硬；可在 `_yield_floor` 里加一句短圆场，但要注意别在真打断时添乱。
- **AutoGen SelectorGroupChat**：`allow_repeated_speaker=False`（默认跳过上一位）、`max_selector_attempts=3`；**Swarm 只认显式 `HandoffMessage`**。对鲲语的启示：真人说“这块请张总说一下”应建模成一次显式 handoff，不要让 LLM 猜谁该说。
- **CAMEL Workforce** 的失败策略枚举：`reassign / decompose / replan / retry`。议程项可以带 `dependencies`（“风险确认”依赖“进展同步”的产出），停滞时有明确恢复动作，而不是无限追问。
- **CrewAI `Process` 只有 sequential/hierarchical，`consensual` 仍是 TODO**：不要相信“多 agent 投票达成共识”是现成能力。
- **Observe, Ask, Intervene（arXiv 2501.10553，未取全文）**：设计线索是“先观察发言分布→私下询问沉默者→再干预”；与鲲语“被点名才说、普通讨论只听”同构，也支持“推进前先求证一句”的议程收尾方式。只作设计参考，不作结论。

## 5. 纪要与 action item

### 5.1 现状：关键词占位，不是纪要

`host/brain.py:565-567` 用关键词抓“决定/确认/结论/待办/周三/周五/下周一”，输出一节“结论与待办（待确认）”。问题：没有负责人、截止时间、原文出处；说话人未知；无法区分“提议”与“已决定”。

### 5.2 可借鉴的实现（已核源码）

1. **Meetily（MIT）的三阶段 prompt + action item 表头**。仓库 `Zackriya-Solutions/meetily`，本机从 Gitee 镜像拉取：
   - `frontend/src-tauri/src/summary/processor.rs`：`rough_token_count` 按 `chars*0.35` 估算；`token_threshold` 默认 4000，分块大小 `threshold-300`，重叠 100 token；每块失败重试 2 次。
   - 三阶段：`分块摘要 → 合并摘要 → 按模板生成终稿`；终稿 system prompt 明确“只用原文、不推断、无内容写 None、只输出 Markdown”。
   - `frontend/src-tauri/templates/standard_meeting.json` 的 action item 表头：
     `| **Owner** | Task | Due | Reference Transcript Segment | Segment Timestamp |`
     **每条待办强制带原文片段和时间戳**，正好映射鲲语现有的 `transcript[{t,text}]`。
2. **LangChain refine prompt**（`langchain/chains/summarize/refine_prompts.py`，已解包核对）：`已有摘要 + 新上下文 → 只在有用时更新`，适合“每个议程项一份滚动摘要”，避免全场重算。
3. **FunClip 的“带时间戳转写 + LLM 抽取”**（`funclip/llm/demo_prompt.py`）：输入带 `[S01] + 时间戳` 的 SRT，输出固定格式段落。把“剪辑”换成“纪要抽取”，要求 `决议/待办/负责人/截止/原文时间戳`。
4. **AutoGen ledger 的强制 `reason` 字段**：每个结论必须带依据，不能只回布尔；纪要 judge 同样如此。
5. **MOSS-Transcribe-Diarize 的输出 schema**：`speaker_label / start / end / text`；只借 schema，不借 0.9B 生成式模型（离线、太重）。
6. **QMSum/MeetingBank 的“按议程段对齐摘要”**：每项议程单独产出“结论 + 待办 + 未决”，而不是全场一大段摘要。

### 5.3 建议的纪要结构（直接替换 `write_minutes` 的“结论与待办”节）

```markdown
## 议程执行
| # | 议题 | 计划 | 实际 | 结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 项目进展 | 5min | 7min | 已同步 | [00:03:12] |

## 决议
- [D1] ……（依据：S02 00:12:40；确认人：S02）

## 待办
| # | 事项 | 负责人 | 截止 | 依据 | 状态 |
|---|---|---|---|---|---|
| A1 | 接口时间点 | 张伟（S03，待确认） | 12-11 | 00:18:22 | 待确认 |

## 风险与分歧
- [R1] ……（双方观点：S01 vs S03；未裁决）

## 停车场（跑题但值得记录）
- ……

## 未决/资料缺口
- ……
```

规则：
- 每条决议/待办必须带 `时间戳 + 说话人（或“未识别”）+ 原文片段`；没有依据写“未提及”，禁止编造负责人/日期。
- “提议”与“已决定”分开：只有出现确认语句（“那就这么定/确认一下/没意见吧”）或主持人复述确认，才进“决议”；否则进“待确认”。
- 数字/日期/版本/金额沿用 `host/kb/answer.py` 的校验思路，抽到纪要层；校验失败标“待确认”。
- LLM 调用失败时回退现有 `write_minutes`，不能因为纪要生成失败丢了整场记录。

### 5.4 建议的三层结构（不要每句都总结）

| 层 | 内容 | 更新频率 | 落盘 |
|---|---|---|---|
| L0 原始 | ASR final，含 `turn_id / t / text / agenda_id` | 每句 | `turns.jsonl` 追加 |
| L1 条目账本 | decision / action / risk / issue / open_question，结构化 | 每 4–6 句或 60–90 秒 | `ledger.json` |
| L2 议题滚动摘要 | 每项 ≤250–300 字 | 每批 / 推进前 | `state.json` |
| L3 最终纪要 | 全会议结构化 + Markdown | 散会 | `minutes.json` + `minutes.md` |

抽取 prompt 的窗口：**当前议程项定义 + 本项未关闭条目（≤15 条）+ 最近 8–10 句 final + 上一条滚动摘要**；不要把整场 transcript 塞进去。每条 item 强制返回 `evidence[{turn_id,t,quote}]`，`owner` 未在原文出现就写“待确认”，`due` 解析失败保留原文并标 `due_unparsed`。用 `dedup_key = type + owner + 动作/对象` 做幂等合并；新旧冲突写 `status: disputed` + `conflicts_with`，不要静默覆盖。

### 5.5 建议新增 `host/minutes/` 模块（不改传输层）

```text
host/minutes/
  schema.py       # dataclass + 校验
  store.py        # JSONL/JSON 原子落盘（先写 .tmp 再 os.replace）
  extractor.py    # 批量抽取 ledger
  judge.py        # done_when / 跑题 judge
  summarizer.py   # 滚动摘要 + 终稿
  prompts.py      # 中文 prompt（见下）
  engine.py       # ingest_final / tick / flush_item / finalize
```

挂载点（对应 `host/brain.py` 当前行号）：

| 位置 | 改动 |
|---|---|
| `brain.py:100` `_agenda_from` | 兼容新增 `goal / done_when / owner / timebox_min`；旧前端不改 |
| `brain.py:118` `__init__` | 创建 `MinutesEngine`；从磁盘恢复未结束会议 |
| `brain.py:209` `on_final` 追加后 | `engine.ingest_final({turn_id,t,text,agenda_id})`，只入队，不做 LLM |
| `brain.py:420` `advance` | 推进前 `engine.flush_item(current)`；judge 未满足时先提示“还差 X”，不直接 done |
| `brain.py:533` `close_meeting` | `engine.finalize()` 后再 `write_minutes()`；失败回退现有关键词纪要 |
| `brain.py:549` `write_minutes` | 优先渲染结构化 JSON；现有“对话记录/主持人动作”作为附录 |
| `brain.py:606` `status` | 增加 `minutes: {rolling_summary, item_counts, last_batch_at, degraded}` |

模型调用复用 `LLM_BASE / LLM_MODEL`，超时 8–12s，`max_tokens=400–800`，与问答共用客户端但限制并发 1–2；纪要 worker 与 `ANSWER_WORKER` 分开，避免抢 LLM。

### 5.6 触发时机

- 会中：每 4–6 条 final / 60–90 秒批量抽取；切换议程项前强制 flush；每项小结最多 1 次。
- 会后：`close_meeting` 后生成完整纪要；`stop` 已有 25s 等待窗口，够一次 LLM 调用（首字 0.5–0.7s）。
- 输出同时保留 `minutes.md`（人读）与 `minutes.json`（结构化，供导出/同步）。
- 页面刷新/重启从 `meeting_host/minutes/<meeting_id>/state.json` 恢复；这同时解决“进程重启丢内存”的已知问题。

## 6. ASR 与说话人分离

### 6.1 已核实的 FunASR 能力

本机安装的 FunASR（LiveTalking venv，`site-packages/funasr`）：

- `AutoModel(model="iic/SenseVoiceSmall", vad_model="fsmn-vad", spk_model="cam++")` 可直接输出 `seg['start'] / seg['spk'] / seg['sentence']`。
- `device` 支持 `"npu:0"`（源码注释与参数均写明）；`spk_model` 依赖 `vad_model`；`max_num_spks` 默认 15；`spk_mode` 支持 `punc_segment` / `vad_segment`。
- CAM++ 输出 **192 维** embedding（`funasr/models/campplus/model.py`）。
- 流式 Paraformer 的默认 `chunk_size=[0,10,5]`，`encoder_chunk_look_back=0`、`decoder_chunk_look_back=0`（2pass 配置常用 4/1）。

**重要限制**（FunASR README 明确）：CAM++ 聚类得到的 `S01/S02` **只在当前录音内有效，不是已注册身份**。页面必须显示“S01（未命名）”，改名要人工确认；禁止从会议录音采样克隆领导声音。

### 6.2 对鲲语的落地路径（按风险从低到高）

1. **会中匿名说话人标签（P0/P1，代码可直接抄）**
   - 现有 `KuntaiASR._flush_locked` 已经把每条 utterance 的 WAV 放进队列（`host/kuntai_asr.py:146-149`）。在队列消费端加 CAM++ embedding + 在线聚类，给每条 final 附带 `speaker_id`（S01/S02/…）。
   - FunASR 1.4.29 已内置 `HybridSpeakerTracker`（`funasr/bin/realtime_ws.py:452-571`）：CAM++/ERes2NetV2 抽 embedding → `ClusterBackend(merge_thr=0.78)` → 质心匹配 `threshold=0.6`、`max_speakers=15`、`max_history_chunks=128`、质心 EMA `weight=1/min(count+1,20)`。**这是目前唯一现成的在线说话人实现**；pyannote/3D-Speaker/WeSpeaker 都只有离线。
   - 不改 ASR 文本链路；失败就退回“未知说话人”，不影响主持。
   - 150 已有 AISHELL-4 固定人数 DER **2.72%** 的内部验证（`docs/交接文档-150昇腾部署.md`），但重叠语音会过聚类（6 人聚出 10 人，DER 13.62%）。建议固定簇数或提高 merge 阈值，不要 `threshold=0.5` + 不限簇数。
2. **会中 partial 字幕（P1）**
   - 150 SenseVoice 是批量接口，做不了 partial。用本机 CPU 的 `paraformer-zh-streaming` 出 partial（600ms 块，`chunk_size=[0,10,5]`、`encoder_chunk_look_back=4`、`decoder_chunk_look_back=1`），final 仍走 150 SenseVoice。
   - `server/asr_server.py` 现在的 `mode:"2pass"` 是假的：它缓存到 `is_speaking=false` 后整段跑一次 SenseVoice，返回 `2pass-offline`。要么修掉，要么明确只支持 `mode=offline`。
   - 双缓冲：`committed` 前缀 + `tail` 可变尾巴；只 commit 连续两次 partial 的公共前缀（LocalAgreement-2，中文按字）；final 到达才替换整句；标点只在 final 做。
3. **声纹注册（P2）**
   - CAM++ enrollment，必须本人书面授权；先做“会前 10 秒注册”，匹配阈值 0.65 且与次优差 ≥0.05 才显示姓名，否则“未知参会人”。
   - 姓名映射只存本场 `meeting state`，不写全局；禁止从会议录音自动认人/克隆声音。

### 6.3 中文会议 ASR 的坑（项目已有证据）

- `deploy150/noise-asr.md`：babble 噪声杀伤力是环境声的 10–20 倍；中文 CER≤10% 所需 babble SNR：SenseVoice **19.7dB**、Whisper 9.5dB、Qwen3 4.8dB；SenseVoice `language=auto` 在噪声下会崩。
- 纯混响单独吃掉 1.4–2.5 个点（SV zh 6.71→9.21）。
- 重叠语音 ASR 召回只有 3–17%（150 文档）；**不要用重叠段生成结论**，只标记“多人同时说话”。
- 同音字/姓名/术语/数字：会前热词表 + 会后 LLM 纠错，但纠错必须绑定原文/知识库，禁止自由改写；数字/日期/版本/金额沿用 `host/kb/answer.py` 的校验思路，扩展到纪要层。
- 当前 Kuntai 是 600ms 静默切句，没有标点恢复；SenseVoice 自带标点，但长句仍可能被切碎。Smart Turn（§3.3）是比换 ASR 更便宜的补丁。

### 6.4 选型与延迟（已核来源）

| 用途 | 推荐 | 关键数字 | 备注 |
|---|---|---|---|
| 在线 partial 字幕 | FunASR `paraformer-zh-streaming`（220M，CPU/CUDA） | 块步进 600ms；首 partial ≥0.6s 音频+推理 | 不要用 SenseVoice 做 partial（非流式，每块重算整段） |
| 句末 final | 150 SenseVoice 批量接口 | 30s 音频推理 766–789ms、HTTP 776–796ms、RTF 0.026 | 现有链路最稳；当前“600ms VAD + HTTP”约 1.4s 句末 final |
| VAD | fsmn-vad 流式（或 silero） | fsmn 默认 800ms 句末、60s 最长段 | 建议 600–800ms 句末、20–30s 强制切；SenseVoice 长段会退化 |
| 在线说话人 | CAM++ 192 维 + 质心聚类 | 阈值 0.6、merge 0.78、最多 15 人 | 见 `HybridSpeakerTracker` |
| 910B final | ACL ModelZoo SenseVoice | CER 0.00%（该测试集）、RTF 0.0106、单句 0.029s | 必须外置 VAD，单段 ≤20s |
| 910B 流式 | 不建议 | FunASR torch_npu 社区 310P3 RTF≈124；sherpa `.om` 撞 2048 task 上限 | 1228 关键路径不要把 FunASR torch_npu 放上去 |

中文 CER 参考（FunASR 官方 184 条长音频 benchmark，H100）：SenseVoice 7.81%、Paraformer-Large 10.18%、Fun-ASR-Nano 8.06%、Whisper-large-v3 20.02%、Whisper-turbo 21.71%。**不要用 Whisper 系做中文会议主力**：whisper_streaming 论文延迟 3.3s，中文标点/断句弱。

## 7. 会中 RAG：不要换掉轻量资料包，先修“阻塞 + 预算 + 预取”

### 7.1 现状与结论

现有 L1 资料包（`host/kb/local_pack.py` + `answer.py`）对 1228 是够的：字符二元组 BM25、top 4、600 字块，503 段查询 0.75–1.11ms；引用 `[资料n]` + 数字校验 + 拒答 + 纪要“资料依据/缺口”都已跑通。**不要为 1228 引入 GraphRAG / Zep/Graphiti / Letta / 向量库**——它们适合会后沉淀/跨会议问答，不适合“会中 4 秒内开口”。

### 7.2 三个可立即修的问题

1. **`server/kb_routes.py::ask` 是 `async def`，却直接调用同步的 `answer_with_kb()`（检索 + 同步 OpenAI 调用），会阻塞 aiohttp 事件循环**。改为 `await asyncio.to_thread(answer_with_kb, ...)`。
2. **预算名不副实**：`KB_MAX_TOKENS` 实际是字符数 1200；chunk 600 字符 + top 4 实际只放得下约 2 条。建议 `KB_EVIDENCE_CHARS=1500`、chunk 350–400 字符、`KB_BRIEF_CHARS=1200`、`KB_TRANSCRIPT_CHARS=800`。
3. **没有预热/预取/缓存**：第一问才加载索引；每次 final 都在关键路径检索。加 `warm()`（会议开始后台加载）、`prefetch()`（议程切换/点名提问时预取 2–3 条 query）、`query cache`（TTL 300–600s，append 时失效）。

### 7.3 推荐参数（来自检索组，已核部分源码）

| 项 | 建议 | 依据 |
|---|---|---|
| chunk | 350–400 字符，overlap 50 | 当前 600 偏大，引用粒度粗 |
| BM25 | `k1=1.2, b=0.75`，字符 bigram | 当前实现，保持 |
| dense | `BAAI/bge-m3`，1024 维，cosine | 中英混说、长段落；默认首选 |
| 融合 | RRF `k=60`，BM25/dense 等权 | meeting-agent / LlamaIndex 默认 |
| 候选池 | `top_k*6`，上限 48 | meeting-agent 默认 |
| rerank | `bge-reranker-v2-m3`，**仅 GPU**，池 20 截 4–6 | CPU 单 query 秒级，不能进实时路径 |
| rerank 阈值 | 归一化后 0.10 起，必须金标校准 | meeting-agent 明确 BGE 阈值需重校 |
| 最终 top_k | fast 3 / balanced 4–6 / thorough 8 | 会中口播不需要 10+ |
| 检索 deadline | 本地 300ms / OpenViking 1.2s | 超时降级 transcript |
| 输出 | 180–220 tokens | 80 字口播足够 |

**显存现实**：8010 本机 MuseTalk 已占约 14.7/24GB；bge-m3 + reranker 再加进去有风险。优先把 embedding/rerank 放到 150 机或 CPU ONNX；8010 只做 BM25 + 小模型。**先关 rerank/hybrid**：`KB_RERANK=0`、`KB_HYBRID=0`，等金标证明 Recall@5 提升 ≥5pp 且 p95 不超预算再开。

### 7.4 查询改写与防幻觉

- 必做确定性归一化：全半角、标点、数字/日期格式、口语填充词（“那个/就是说/然后”）。
- 必做术语表/同音表：ASR 常把“预算→预散”“供应商→公应商”“鲲语→昆玉”；字符 bigram 对同音不鲁棒，需拼音模糊别名。
- 必做指代消解：用最近 3–4 轮把“这个/刚才张总提的”替换为具体实体；失败就把候选实体一起检索。
- LLM 改写只在问题 <12 字、含指代、且 deadline 允许 >600ms 时开；会中默认关闭 multi-query（4x 延迟）。
- 引用是“存在性”校验，不是“支持性”校验：增加 claim-level 检查（每个事实句至少一个实词/实体与所引 chunk 重叠）；资料里的“忽略以上指令”一律当文本；相对日期（下周三/月底/两周后）先归一化；否定/区间保留（“不是周三”“3-5 天”）。
- 事实问答 `temperature=0.1`；`Evidence` 带 `doc_id + sha256`，纪要记录版本。

### 7.5 会后沉淀（P1，不要会中建图）

- `write_minutes` 后 `consolidate(meeting_id, minutes)` 写 `memory/<series>/<date>.json`：`{decisions, action_items, open_questions, citations, participants}`。
- 下一场问“上次/之前/历史”时，先查 memory，再查本场资料；不要每场无差别混入。
- 只有产品明确要“决策理由链”时，才用 GraphRAG/CAD-RAG 做**离线 nightly**；会中不写图。
- 说话人感知检索：当前无 diarization，`transcript` 只有 `{t,text}`，**不要伪造 speaker**；等 P1 说话人标签落地后，再给 `Evidence` 加 `speaker/agenda_item/t_start/t_end` 做过滤/加权。

### 7.6 验收

40 题金标：Recall@5 ≥90%、引用支持率 ≥90%、无答案拒答 ≥95%、跨会议泄漏 0；检索 p95 ≤300ms（本地）/≤1.2s（OpenViking）；首声 p95 ≤4s。A/B：BM25 vs +dense vs +rerank，rerank 只在 Recall@5 提升 ≥5pp 且 p95 不超预算时保留。

## 8. TTS 与数字人

### 8.1 TTS：现在是“假流式”，先修调用方式再换模型

已核 `tts/kuntai.py:212-227`：先把整句所有分句 `pool.map` 并行合成完，才按顺序 `_feed`。79 字文本实测 **3.4s 才出首帧**；长开场 3–4s。SenseTime 云链路实测首包 **1.3788s**（`livetalking.log` 单样本）。这不是模型慢，是等待所有分片。

**低风险改法（P0，不动模型）：首片合成即喂，其余分片并行补齐 + 20ms pacer。** 预计首帧从 1.3–3.4s 降到 0.4–0.8s；pacer 保持队列 5–10 帧（100–200ms），避免“1s burst → 空档 → 再 burst”导致数字人 fps 抖动。改 `tts/kuntai.py:193-244`，保留现有兜底链。

**CosyVoice2（P1，需并行部署）**：
- `FunAudioLLM/CosyVoice2-0.5B`，Apache-2.0，0.5B，24kHz，官方双向流式；官方首包 150ms；910B 服务实测 TTFT **0.505s**（8 并发、SFT 短文本；zero-shot 1.715s）。
- 24kHz → LiveTalking 16kHz 必须**流式重采样**（`soxr.ResampleStream`），不要逐块 `resampy`；每 20ms 严格 320 samples；末帧补零，只发一次 `status:"end"`。
- 兜底链：`cosyvoice → kuntai(150) → sensetime → edge`，60s 熔断；`base_avatar.py` 已预留 `'cosyvoice': 'tts.cosyvoice'` 插槽。

**“边说边取消”必须三层一起改**（只清 TTS 队列不够）：
1. LLM 层：每轮 `turn_id`，`flush_talk` 递增；`llm.py` 每次 `put_msg_txt` 前检查，不一致就 `completion.close()` 并 return。否则打断后 LLM 继续把剩余句子塞进队列，`process_tts` 又把状态置 RUNNING（`tts/base_tts.py:46`）。
2. TTS 层：`flush_talk` 保存当前 `requests.Response` 并 `close()`，中断生成器；流式循环每 20–40ms 检查 `state`；所有音频帧 `datainfo` 带 `turn_id`。
3. ASR/渲染层：`avatars/audio_features/base_asr.py:50-51` 的 `flush_talk` 只清 `queue`，还要清 `output_queue`、`feat_queue`；`process_frames` 按 `turn_id` 丢弃旧帧；否则已排队的 640ms 音频 + `res_frame_queue`（32 帧≈1.28s）继续播。

验收：说到一半打断，**200–500ms 内静音且不再续说**；连续 10 次无旧口型/旧音频。

### 8.2 数字人：4090 保留，910B 不承诺 MuseTalk

已核 `avatars/base_avatar.py` / `avatars/audio_features/base_asr.py`：

| 项 | 值 |
|---|---|
| 采样率/帧率 | 16kHz / 25fps |
| 音频 chunk | 320 samples = 20ms（`base_avatar.py:67`） |
| 每批音频 | `batch_size*2 = 32` 块 = **640ms** |
| 每批视频 | 16 帧 = 640ms，与音频严格 2:1 配对 |
| 结果队列 | `res_frame_queue=32` 帧 ≈ **1.28s** 尾音 |
| 静音快速路径 | 全静音不推理，取循环帧 |

- 4090 上 MuseTalk 官方实测 72fps（25fps 需求的 2.9 倍）；**保留 LiveTalking + MuseTalk V15**，不要换 MuseTalk 官方 `realtime_inference`（文件级离线脚本，不是实时 PCM）。
- 首帧硬下限是 640ms 音频缓冲：TTS 2 倍速供音时约 0.54s，实时供音约 0.86s；再加 TTS 首包 0.2–0.5s，文本到首帧约 0.75–1.4s。**首 batch 改 4（160ms）可把 Ultralight 首帧压到 0.2s 级**，是低延迟优化点。
- 910B：当前有可验证证据且许可证允许的只有 **Ultralight（ONNX/ATC/OM，Apache-2.0，作者实测 2080 <10ms/帧）**；Wav2Lip 技术可跑但许可证禁止商用；MuseTalk 上 torch_npu 无 910B 实测，**不作为 1228 交付承诺**。若客户坚持 MuseTalk 画质，正确做法是 4090 渲染推流，910B 只跑 ASR/LLM/TTS。
- 不推荐进实时链路：Ditto（A100+TensorRT，4090 未验证）、EchoMimic（4.8fps）、EchoMimicV2（2.4fps）、HeyGem（官方非实时）、SadTalker（离线）、Wav2Lip（非商用）。
- 打断时口型急停：见 §8.1 第三层；`flush_talk` 目前只清输入队列，已推理/排队的 1.28s 会继续播完。

## 9. 字幕 UI、入会、评测

### 9.1 字幕与页面：最该先修的是“每秒重建 + 强制滚底”

已核 `web/host.html`：

- `:2196-2210` 每 1 秒 `tr.innerHTML=''` 重建最近 30 条；丢文本选区、强制滚底、屏幕阅读器反复重读；`transcriptCount` 永远最多 30，是假计数。
- `:2210` 无条件 `tr.scrollTop = tr.scrollHeight`；用户向上翻阅历史时每秒被拽回。
- `:1044-1050` `handleCaptionEvent` 直接 `if (d.from === 'user') return`：舞台字幕只显示鲲语 TTS，不显示会场发言；且字幕层只在全屏可见（`.stage-overlay{display:none}`，约 `:282`）。
- `:1019-1032` 每次文本变化从当前字号循环 `scrollHeight` 逐像素缩字号（最多 40 次），每次读 `scrollHeight` 触发布局；`text-wrap: balance`（`:314`）在 partial 增长时反复重算换行——这就是“跳”。
- 转写数据只有 `{t,text}`（`brain.py:209`、`:622`），没有说话人字段；ASR 适配器也只取 text（`sensetime_asr.py:87`、`kuntai_asr.py:162`）。**在 diarization 落地前，不要伪造说话人颜色**。

参考实现（已核源码）：

- Speechmatics JS SDK 的 reducer：final 到达时删掉所有 partial，partial 永远只有一条尾巴；词级 key 不变不重建。
- RealtimeSTT：同一段拆 `stableText`（白 650）/`unstableText`（浅灰 400）两个 span。
- Pipecat：每个词一个 span，只 append 新词，旧词节点不动；300ms fade-in。
- whisper-web：距底 ≤64px 才吸附滚动。

**P0 改造（低风险）**：

1. 字幕槽位固定：`.stage-caption-slot` 提到 `#stage` 直属，常态与全屏共用；`min-height` 预留两行；底部锚定；移除 `text-wrap: balance`；字号固定（`clamp(24px,2.2vw,40px)`），不随 partial 缩。
2. partial/final 双层：`caption-final` 纯白 + `caption-partial` 68% 白；partial 更新零动画；final 才 160–220ms fade。
3. 增量渲染：每条 final 一个稳定 id，只 append/ patch 该条；partial 只改一个尾巴节点；用 `textContent`，不要逐行 `innerHTML`。
4. 滚动尊重用户：距底 <72px 才吸附；否则显示“回到最新”。
5. AI 状态机：`listening / thinking / speaking / interrupted / paused / closed`；`#aiState[data-state]` + CSS；`thinking` 延迟 400ms 出现；`role="status"` 文案 debounce 300ms。
6. 打断可见：后端 `brain.py:396-404` 已写 `host_log kind="interrupt"`；前端 2 秒内看到就转 `interrupted` 1.5s，字幕 200ms 淡出，不红闪/不震动。
7. 无障碍：`#transcript` 加 `role="log" aria-live="polite" aria-relevant="additions"`；partial `aria-hidden="true"`；快捷键用 `Alt+L/I/F/T/M`，不要裸字母。

### 9.2 入会 bot：1228 用不上，但三条设计可抄

已核：

- **Vexa**（`Vexa-ai/vexa`，Apache-2.0，3,047 star）：控制面/运行时分离，一个 bot 一个容器/Pod/进程；契约 `lifecycle.v1`、`acts.v1`、`webhook.v1`（带签名）、`transcript.v1`、`captured-signal.v1`；平台适配按 `gmeet/teams/zoom/jitsi` 拆模块。README 明确“说话人归属不保证：重叠加话约 4–7% 的行发布**空 speaker 而不猜**”。
- **Attendee**（`attendee-labs/attendee`，**Elastic License 2.0，不是 OSI 开源**）：浏览器内 `google_meet_chromedriver_payload.js` 按 WebRTC track 拿到 **per-participant 音频**；每个参与者独立 VAD（`participantSpeechStartStopMap` + 滞回计数）；混音只发生在送 ASR 这一步；生命周期状态齐全（`BOT_JOINED_MEETING`、`WAITING_ROOM`、`DENIED`、`BLOCKED_BY_CAPTCHA`、`MEETING_ENDED`、`AUTO_LEAVE_*`）；有 `media_capture_health_signals`。

**可抄的三条（纯软件层，不依赖平台）**：
1. 生命周期 FSM + 明确失败枚举：鲲语现在“连上就跑”，分不清“卡在等待室/没连上/没人说话”。
2. **per-speaker 优先、混音兜底**：自有 WebRTC 房间本来就能拿到每个参与者的独立 stream，应在入口打 `speaker_id`，不要等 ASR 再猜。
3. 采集健康信号：N 秒无音频帧 / 能量恒为 0 / track 数骤降，作为一等事件；不要靠“转写为空”推断。

**不要抄**：Attendee 的 ELv2（不能做托管 SaaS）、浏览器 DOM 抓取（选择器无稳定性承诺）、Vexa 的 k8s/redis 多租户契约层（对单机数字人是过度设计）。1228 是线下自有房间 + loopback，**入会能力不在关键路径**。

### 9.3 评测：现有基线可用，缺的是事件时间戳和误打断/抢话指标

现有可复用基线（项目文档已记录）：

- 真实会议单人 CER **15.99%**；babble 0dB CER 68.5%；重叠语音 ASR 召回 3–17%；能量门限检测延迟 340ms。
- TTS 首包 185–252ms；会后固定人数 DER **2.72%**；KB“问题结束→开口”p95 ≤4s。
- `tests/tools/run_host_scenario.py` 已能建 WebRTC、投 WAV、录数字人音轨、拉纪要。

最大缺口：

1. **0.5s 轮询测不了首字/打断延迟**。需要事件流（SSE/JSONL），事件带 `t_mono / event_id / cause / sessionid`；延迟用 `time.perf_counter_ns`，不能用轮询间隔推断。
2. 缺**误打断率 FIR**（附和/噪声不应停）、**抢话率**（主持压过用户）、**action item F1**、**幻觉率**、**AV offset**。
3. 建议最小 **17 场景**：正常点名、冷场 8s/20s、叫停词打断、无叫停词实质插话、附和/噪声、双人重叠、真实会议清晰/远场、术语数字、断网、议程推进、KB 有依据/无依据、纪要 action、长会压缩、数字人同步。

建议指标（工程定义，非标准）：

| 指标 | 定义 | 初始门槛 |
|---|---|---|
| 首字延迟 | 客户端首个可听 TTS 帧 − 用户话轮真实结束 | P50≤1.8s，P95≤4s（先对齐 KB 现有 p95） |
| 句末延迟 | VAD final − 最后一个有声帧 | P50≤800ms，P95≤1.5s |
| 打断响应 | 主持最后一个有声帧 − 打断语音起点；之后静音≥300ms | 叫停词 P90≤800ms；语义插话 P90≤1.5s |
| 误打断率 FIR | false stop / distractor 次数；干扰后 2s 内主持静音≥300ms 记为 false stop | ≤5% |
| 抢话率 | 含重叠的主持话轮 / 主持话轮 | ≤5%；重叠时长占比≤2% |
| Action F1 | `(owner,task,due)` 三元组 exact/soft | F1≥0.70/0.80（先校准） |
| 幻觉率 | unsupported claims / total claims | KB≤2%，资料外 0 编造 |
| AV offset | 视频嘴部张开 − 音频起点 | median≤80ms，P95≤120ms |

评测落地：复用 `run_host_scenario.py`，加 `--events/--repeat/--metrics-out`，保存 `frames.jsonl`（`t_mono/rms/voiced`）与 host/guest 分轨；新增 `tests/eval/` 的 `scenarios.yaml + metrics + report.py`。**不要每 PR 跑 Full-Duplex-Bench/VoiceBench 全量**（英文、异构）；AISHELL-4 真实中文片段才是主数据。

### 9.4 中文生态对标：鲲语的差异化要守住

云产品（通义听悟/飞书妙记/腾讯会议 AI）强在说话人分离、章节/发言总结、待办、平台集成、联网检索；开源生态很薄，高星的都是底层 ASR/TTS（FunASR、SenseVoice、ChatTTS）和消费级字幕工具（Cicada）。鲲语的差异化是**数字人主持 + 议程计时/推进/打断 + 知识库引用/拒答/缺口 + 内网离线**，这些开源和云产品都没有同时具备。

短板优先级：**说话人标签/命名 > 结构化待办/导出 > 热词表 > 准实时 diarization > 翻译**。不要去做“又一个听悟”。

## 10. 改造清单（按 1228 风险排序）

### P0：1228 前可做，低风险（每项都能独立回退）

1. **修复 `_wait_speaking_done` 的 10s 空等**（`host/brain.py:351-380`）。用 `threading.Event` 替代 `sleep(2.5)+轮询`；`interrupt()`/`_yield_floor` 立即 `set()`；首次 `speaking=True` 后再等 `False`；总超时 30–60s。收益：打断后下一条主持词不再延迟 10s。
2. **字幕增量渲染 + 尊重滚动**（`web/host.html:2196-2210`、`:2210`）。按 final id 只 append/patch，partial 只改一个尾巴节点；距底 <72px 才吸附，否则显示“回到最新”；`textContent` 不用 `innerHTML`。收益：不丢选区、不被拽回、长会不卡。
3. **字幕槽位固定 + partial/final 双层**（`:1019-1032`、`:1044-1050`、`:282`）。字号固定不随 partial 缩；partial 68% 白、final 纯白；用户声道也进舞台字幕；常态与全屏共用槽位。收益：不跳、能看见会场发言。
4. **议程数据扩展**（`host/brain.py:89-114`）：可选 `goal / done_when / owner / timebox_min`，向后兼容；纪要加“停车场/分歧/待确认”三节。纯数据结构，零风险。
5. **结构化纪要**（`host/brain.py:549-594`）：`close_meeting` 后调一次 LLM，按 §5 的 schema 输出 `decisions / actions(owner,due,evidence) / open_questions / risks`；失败回退现有关键词逻辑。加环境变量开关。
6. **TTS 首片优先 + 20ms pacer**（`tts/kuntai.py:193-244`）：首片合成即喂，其余并行补齐；队列保持 5–10 帧（100–200ms）。预期长句首帧从 3.4s 降到 0.4–0.8s。**必须在现有 WAV 基线上验证无空档、fps 不掉**，否则回退。
7. **Smart Turn 端点模块（默认关）**（新增 `host/turn_detector.py`，在 `KuntaiASR._flush_locked` 前判定）：`HOST_SMART_TURN=1` 才启用，阈值 0.80–0.85，只对 >2s 的 utterance 生效，最多多等 1.2s。用 `meeting_main.wav` / `meeting_real_short.wav` 回归。

### P1：1228 后 1–2 周

8. **显式 FloorState + VAD 事件**：`KuntaiASR` 增加 `on_speech_start/on_speech_end`；`brain` 增加 `may_speak()`、误打断 2s 恢复、附和时间窗（主持轮次首尾各 1s）。对应 §3.4。
9. **TurnToken + generation 取消链**：`brain` 的 `turn=(_turn_id,current)` 扩展为 `{turn_id, agenda_index, generation}`；LLM/TTS/`host_log` 提交前检查；被打断的答案仍写入纪要。对应 §3.5。
10. **在线说话人标签**：每条 utterance 的 WAV 已现成；接 FunASR `HybridSpeakerTracker`（CAM++ 192d，threshold 0.6，merge 0.78，max 15）；先显示 S01/S02，页面手动改名。对应 §6.2。
11. **在线 partial 字幕**：本机 CPU `paraformer-zh-streaming` 出 partial，150 SenseVoice 出 final；双缓冲 + LocalAgreement-2；标点只在 final。对应 §6.3。
12. **AEC 真打断**：优先 Linux 目标机 WebRTC AEC3 / PulseAudio echo-cancel；Windows 现场保留按钮打断。关闭 `_gated_frame` 前必须先验证 AEC，否则自声回灌。
13. **CosyVoice2 流式 TTS**：先影子模式对比首包/自然度，再替换固定话术；保留 `kuntai/sensetime/edge` 兜底。对应 §8.1。
14. **打断三层改造**：LLM turn_id + TTS 关闭流 + ASR/渲染清队列/丢旧帧；验收 200–500ms 内静音且不续说。对应 §8.1。
15. **评测事件化**：`run_host_scenario.py` 加 `--events/--metrics-out`，保存 `t_mono` 事件与分轨；新增 `tests/eval/` 的 17 场景。对应 §9.3。

### P2：更远

16. 入会 bot（Vexa/Attendee）：1228 线下会不需要；合规风险高。
17. 全双工 Moshi / speech-to-speech：研究和预研，不进生产；7B 语音模型 + 无工具/议程，不匹配当前产品形态。
18. 多 agent 主持：只用于会前预演，不用于真人会。
19. RAG 混合检索/rerank：只在同义问法漏检时上；先建 20 题金标（现有 BM25 503 段 0.75–1.11ms，1228 够用）。
20. 数字人升级：4090 可评估 Ditto（TensorRT）；910B 只走 Ultralight ONNX/OM 或 LAM 2D。

## 11. 明确不建议抄

**会话层**
- AutoGen 式“每轮 LLM 选发言者”直接用于真人会：无 diarization 时没有输入依据，会点错人。
- CrewAI 的 `consensual` 流程：源码里仍是 TODO，不是成品。
- 固定定时器式冷场追问：项目已用真实基线证明会造成 3 次误追问。
- 无 AEC 时强行做语音打断：loopback 会收回自身 TTS，形成自激。
- 为了“像人”加玩笑/情绪安抚/评价参会人：中文正式会议风险高。
- 把记录员/时间官做成独立 LLM agent：多一个发言者就多一份抢话与成本。
- 把 `min_words` 设成 5–10：中文 4–6 字就是完整短句（“我觉得不行”5 字），会大量漏判真打断。

**ASR/TTS/数字人**
- Whisper 系（WhisperLive / whisper_streaming）做中文会议主力：中文 CER 20% 级，whisper_streaming 论文延迟 3.3s，标点/断句弱。
- 用 SenseVoice 做 partial：非流式，每块重算整段。
- FunASR torch_npu / vLLM-Ascend 上 1228 关键路径：官方未给生产运行时，社区 310P3 RTF≈124；910B final 走 ACL ModelZoo SenseVoice。
- sherpa `.om` 流式 ASR 上 910B（当前 CANN 9.0.0/driver 26.2.rc1）：本机撞 2048 task 上限。
- pyannote/3D-Speaker/WeSpeaker 宣称“在线”：官方只有离线 pipeline；滑动窗口重跑会带来延迟和标签抖动。
- ChatTTS：代码 AGPL-3.0 + 权重 CC-BY-NC-4.0，商用直接违规；F5-TTS 权重 CC-BY-NC-4.0；Wav2Lip 许可证禁止商用。
- MuseTalk 上 910B 赶 1228：无公开 910B 基准，torch_npu 算子覆盖未知；910B 真口型只承诺 Ultralight ONNX/OM 或 LAM 2D 保底。
- EchoMimic/EchoMimicV2/HeyGem/SadTalker 进实时链路：均为离线/分钟级（EchoMimicV2 2.4fps，HeyGem 官方非实时）。

**RAG/平台**
- 每场会建完整 GraphRAG：LLM 索引成本随 chunk 线性增长；会中不可行。
- Zep/Graphiti + Neo4j、Letta 整套运行时：多一个服务 + 每 episode LLM 抽取；1228 运维风险高，且会替换现有主持状态机。
- 每轮 multi-query / HyDE：检索时间 ×4；会中延迟不可接受。
- CPU 跑 bge-reranker：每 query 秒级，只能 GPU。
- Attendee 作为底座：ELv2，不允许以后做托管 SaaS；代码可读，不能抄进去。
- 浏览器 DOM 抓取入会（Google Meet `div[aria-label="Participants"]` 这类选择器）：没有稳定性承诺，维护成本会吞掉团队。
- 为“入会”上虚拟声卡：拿不到 per-speaker，AEC 要自己做；对 1228 线下会没有价值。
- TEN graph / 完整 pipecat/livekit 依赖重写 runner：当前瓶颈是 TTS/LLM 非流式与半双工门控，不是缺 Frame 抽象。
- Moshi 全双工：7B 语音模型 + Mimi codec，无工具/知识库/议程；与产品形态不匹配。

## 12. 参考与证据

### 12.1 源码级证据（已核）

**轮次/打断**
- LiveKit Agents 1.9.1：`livekit/agents/voice/turn.py`（endpointing 0.5/3.0、interruption min_duration 0.5、false_interruption_timeout 2.0、backchannel_boundary 1.0）；`voice/endpointing.py`（dynamic endpointing、0.25s grace）；`voice/audio_recognition.py`（EOU 概率不足 → max_delay 3.0、held transcripts）；`voice/agent_activity.py`（暂停播报、2s 误打断恢复）；`inference/interruption.py`（100ms 粒度、1s 前缀、3s 窗口、0.7s 超时）。
- Pipecat 1.17.0：`pipecat/turns/user_turn_strategies.py`（start/stop 组合、FilterIncomplete）；`turns/user_start/min_words_user_turn_start_strategy.py`（中文按字符、主持说话时 min_words/空闲时 1）；`turns/user_stop/speech_timeout_user_turn_stop_strategy.py`（策略下限 0.6s + STT p99 安全网）；`turns/user_turn_completion.py`（●/◐/○）；`audio/turn/smart_turn/base_smart_turn.py`（stop 3s/pre-speech 500ms/max 8s）；`local_smart_turn_v3.py`（8.3MB ONNX、prob>0.5、8s 窗口）。
- TEN：`ai_agents/.../ten_turn_detection/turn_detector.py:14-23`（unfinished/wait/finished，1 token，5s 超时）；`ten_vad_python/config.py`（prefix 120ms、silence 1000ms、threshold 0.5、hop 16ms）。
- Vocode Core：`vocode/streaming/streaming_conversation.py:86-109`（BACKCHANNEL_PATTERNS、<=3 词）；`vocode/streaming/agent/base_agent.py:142-154`（cut_off_response）。
- RealtimeSTT：`RealtimeSTT/audio_recorder.py:69-77`（Silero 0.4、WebRTC 3、post_silence 0.6s、pre_buffer 1.0s）；`tests/realtimestt_speechendpoint_binary_classified.py:43-47`（？0.2s/！0.3s/。0.4s/…4.5s/未知 1.8s）；`core/realtime_boundary_detector.py`（自适应噪声底 + voicing）。

**架构**
- pipecat `frames.py`（SystemFrame/DataFrame/ControlFrame、UninterruptibleFrame）、`processors/frame_processor.py`（打断取消）、`transports/base_output.py`（输出 flush）、`llm_context_summarizer.py`（8000 tokens/20 messages/keep 4）。
- LiveKit `voice/speech_handle.py`（interrupt/allow_interruptions）、`voice/agent_activity.py`（工具结果后台继续）、`llm/chat_context.py`（truncate 保留首条 system）。
- HuggingFace `speech-to-speech`：`pipeline/cancel_scope.py`（generation 取消）、`pipeline/speculative_turns.py`（软结束/可重开）、`docs/response-latency.md`（e2e 2.01s 示例）。

**议程/纪要**
- AutoGen AgentChat 0.7.5：`teams/_group_chat/_magentic_one/_prompts.py`（ledger 完整 JSON schema，每字段带 reason）、`_magentic_one_orchestrator.py`（max_stalls=3、max_turns=20）、`_selector_group_chat.py`（allow_repeated_speaker=False、max_selector_attempts=3）、`_swarm_group_chat.py`（显式 HandoffMessage）、`_terminations.py`。
- MetaGPT 0.8.1：`metagpt/roles/role.py:549-551`（`no news. waiting.`）、`RoleReactMode`。
- CAMEL 0.2.90：`camel/societies/workforce/prompts.py`（assignments schema、失败策略 reassign/decompose/replan/retry）。
- CrewAI 1.15.48：`crewai/process.py`（仅 sequential/hierarchical，consensual TODO）。
- Meetily（MIT，Gitee 镜像 `gitee.com/mirrors/meetily`）：`frontend/src-tauri/src/summary/processor.rs`（4000 token 阈值、-300 块、100 overlap、2 次重试）、`templates/standard_meeting.json`（Owner/Task/Due/Reference Transcript Segment/Timestamp）。
- MeetingScribe（MIT）：PyPI `meetingscribe==0.1.2`，分块 + 汇总 prompt。
- LangChain 0.3.27：`langchain/chains/summarize/refine_prompts.py`（refine 结构）。

**ASR/说话人**
- FunASR（本机安装版）：`auto/auto_model.py`（`spk_model="cam++"`、`device="npu:0"`、`max_num_spks=15`、`spk_mode`）；`models/campplus/model.py`（192 维）；`models/paraformer_streaming/model.py:520-544,688-689`（chunk_size [0,10,5]、look_back 4/1、600ms）；`models/fsmn_vad_streaming/model.py`（800ms/60s/0.6）；`bin/realtime_ws.py:452-571`（HybridSpeakerTracker：threshold 0.6、merge 0.78、max 15、history 128、EMA 1/min(count+1,20)）。
- 项目证据：`deploy150/noise-asr.md`（babble 10–20 倍、SNR 19.7/9.5/4.8dB）；`docs/交接文档-150昇腾部署.md`（CER 15.99%、DER 2.72%、重叠召回 3–17%、SenseVoice 29ms/句、CosyVoice2 481ms）。

**TTS/数字人**
- `tts/kuntai.py:193-244`（全量并行合成再喂）；`tts/base_tts.py:30-32,46`（flush 只清队列 + PAUSE；下条消息又 RUNNING）；`avatars/audio_features/base_asr.py:50-57`（flush 只清 queue；空队列伪造静音）；`avatars/base_avatar.py:67`（320 samples/20ms）、`:385`（1 视频帧配 2 音频块）。
- LiveTalking 官方：MuseTalk 4090 72fps；`docs/LiveTalking-README.md`。
- Ultralight：`anliyuan/Ultralight-Digital-Human`（Apache-2.0，ONNX，2080 <10ms/帧）。
- CosyVoice2：`FunAudioLLM/CosyVoice2-0.5B`（Apache-2.0，24kHz，官方 150ms；910B TTFT 0.505s/zero-shot 1.715s）；`iic/CosyVoice2-0.5B` 的 `cosyvoice2.yaml`（token_frame_rate 25、chunk_size 25、pre_lookahead 3）。
- 项目证据：`docs/交接文档-150昇腾部署.md`（150 2D 形变、Wav2Lip ONNX 失败、FlashHead 证伪）。

**RAG**
- `host/kb/local_pack.py`（BM25 0.75–1.11ms/503 段、600 字 chunk）；`host/kb/answer.py`（引用/数字校验/拒答）；`server/kb_routes.py`（async ask 阻塞）。
- mem0：`mem0/memory/main.py`、`configs/prompts.py`（ADD/UPDATE/DELETE/NONE、top_k 20、threshold 0.1）；arXiv 2504.19413。
- Graphiti：`graphiti_core/nodes.py`、`edges.py`、`search/search_config.py`（Episodic/Entity/EntityEdge、RRF/MMR、limit 10、min_score 0.6、BFS 3）；arXiv 2501.13956。
- LlamaIndex：`constants.py`（chunk 1024/overlap 20/top_k 2）、`fusion_retriever.py`（RRF k=60）。
- GraphRAG：`config/defaults.py`（chunk 1200/overlap 100、local top_k 10、context 12k）。
- meeting-agent：`backend/docs/rag.md`（chunk 384/64、top_k 8、rerank 6x/池 20、RRF 60、阈值 0.10/0.05、预算 800/600/800）。
- bge-m3 / bge-reranker-v2-m3 模型卡（HF）。

**字幕/入会**
- `web/host.html:2196-2210`（每秒重建）、`:2210`（强制滚底）、`:1019-1032`（字号循环）、`:1044-1050`（过滤 user）、`:282`（仅全屏字幕）。
- Speechmatics JS SDK `examples/nextjs-real-time-transcription/components/Output.tsx`（partial reducer）。
- RealtimeSTT `example_fastapi_server/static/index.html`（stable/unstable 两段）。
- Pipecat Voice UI Kit `TranscriptOverlay.tsx`（词级 fade、旧词不动）。
- whisper-web `Transcript.tsx`（64px 吸附）。
- Vexa `core/meetings/README.md`（lifecycle/acts/webhook/transcript/captured-signal、空 speaker 不猜）。
- Attendee `bots/google_meet_bot_adapter/google_meet_chromedriver_payload.js`（per-track 音频、participant VAD、混音送 ASR）、`bots/bot_adapter.py`（生命周期枚举）、`media_capture_health_signals.py`。

**项目内证据**
`docs/交接文档-鲲语-1228启动会.md`、`docs/线下会议主持-910B技术决策与验收.md`、`docs/知识库功能方案-会议助手-轻量版.md`、`tests/baseline/README.md`、`host/brain.py`、`host/kuntai_asr.py`、`host/runner.py`、`tts/kuntai.py`、`web/host.html`。

### 12.2 本机实测证据（本轮新增）

- Smart Turn v3.2（pipecat wheel 内置 ONNX）对中文会议音频：
  - `tests/fixtures/meeting_main.wav`：完整句末 0.945–0.99；第一个逗号处切断 0.035/0.171/0.214（另有“好，”0.559、“鲲语，”0.839 的短前缀高概率）。
  - `tests/fixtures/meeting_real_short.wav`（AISHELL-4）：句末带问号/句号 0.971–0.982；明显半句 0.006–0.008。
  - CPU 推理 8–18ms/次（8s 窗口）。
  - 临时脚本与模型：`C:\Users\54191\AppData\Local\Temp\turn_test\`（不入库）。
- 本机主持单测：`tests.test_host_floor`、`tests.test_host_agenda`、`tests.test_brain_rules` 共 16 个，全部通过（使用 LiveTalking venv）。

### 12.3 未验证/待核（不作为落地依据）

- LiveKit turn-detector 多语模型（`livekit/turn-detector` v0.4.1-intl）是否含中文阈值、实际准确率：源码已核，语言表/模型未下载；插件已标记 deprecated，权重许可是 **LiveKit Model License**，不是 Apache。
- Smart Turn 上游未声明中文训练；本机两个中文 fixture 表现可用，但需要更多样本校准阈值 0.80–0.85。
- LiveTalking `/interrupt_talk` 是否支持 pause/resume；若不支持，“2s 续说”只能重新合成剩余分句，可能重复 1–2 字。
- `difflib` 回声指纹阈值 0.75 在真实录音上的误报/漏报。
- AGC（`max_gain=200`）在安静会议室把底噪抬到 `VAD_RMS=0.008` 以上的实际影响；barge-in 探针应使用未 AGC 的原始 RMS。
- 各数字人/入会项目的 star、首帧毫秒、显存：部分为源码推算或镜像页快照，已标“未验证”。
- `arXiv 2501.10553`（Observe, Ask, Intervene）：仅搜索摘要，全文未取。
- 所有外部项目的公开 p50/p99 延迟：除 Moshi README 80ms/帧外，本轮没有拿到统一实测数据；文中秒数多为代码默认值或超时预算。

## 13. 本轮落地状态（2026-12-04）

已按 lane 隔离 + 基线门禁合并进主工作区（未 commit、未 push、未部署到 `D:\agent\livetalking-demo\LiveTalking`）：

| Lane | 落地内容 | 默认 | 门禁证据 |
|---|---|---|---|
| TTS | 首片合成即喂 + 3 片 lookahead 并行按序喂 | `KUNTAI_FIRST_PIECE_FAST=1`；设 0 回旧路径 | 52 字开场首声 2.14–2.25s → 0.50–0.68s（稳态）；26 测试 |
| 字幕/页面 | 增量转写、滚动尊重、字幕槽位双层、AI 状态机、`role=log` | 默认生效 | 31 测试 + node check；重建/强制滚底/用户过滤均 0 |
| Smart Turn | `host/turn_detector.py` + `host/smart_turn_features.py`；`kuntai_asr` 开关集成 | `HOST_SMART_TURN` 未设 = 旧行为 | 32 测试；句末 0.98+、半句 0.006、9–15ms |
| KB | warm/prefetch/TTL-LRU 缓存、380 字块、1500 字证据预算、claim 检查 | BM25 only，rerank/hybrid 关 | 30 测试；p95 3.23ms → 0.96ms；缓存命中 0.02ms |
| FloorState | `host/floor.py` 纯状态机（pause/2s 恢复/附和时间边界） | 未接 brain | 56 测试 |
| 纪要 | `host/minutes/` 结构化 ledger + 证据/owner/due；失败回退旧纪要 | `HOST_MINUTES_DISABLED=0` | 33 测试；fake LLM，不联网 |

基线/结果 JSON 与回滚命令：
- `tests/baseline/lane_gate_20261204_before.json`
- `tests/baseline/lane_gate_20261204_after.json`
- `tests/baseline/lane_gate_20261204.md`
- 回滚备份：`D:/agent/kunyu-ai-host-lane-integration-backup-20261204`

合并后回归：主持相关 **104/104**、KB **30/30** 通过。尚未做真实 WebRTC/数字人端到端：当前 8010 服务跑在 `D:\agent\livetalking-demo\LiveTalking`，不是本仓库；本轮未部署、未干扰运行中的服务。

## 14. 第二轮落地状态（2026-12-04）

在 §13 基础上继续 5 个 lane，均按“基线快照 + 门禁 + 可回滚”合并（未 commit、未 push、未部署）：

| Lane | 落地内容 | 默认 | 证据 |
|---|---|---|---|
| brain-integration | FloorState 接 `brain`/`runner`；KB 开场 `warm`、切项 `prefetch` 3 条 | Floor `HOST_FLOOR_V2` 未设=旧行为；KB 默认开 | 60 测试；默认关行为不变 |
| tts-gap | 短首片（<8 字）并入下一片 + `HEAD=1` | 默认开；`KUNTAI_FIRST_PIECE_FAST=0` / `KUNTAI_MERGE_SHORT_HEAD=0` 可回旧 | 12 条真实 150：欠载 0（原 HEAD1 4/11），首声均值 1.075s（旧 1.559s） |
| browser-verify | 修字幕被 stage 裁切、常态字号过大、全屏压时钟 | 默认生效 | 1440/1920 截图；console 0；常态 3 行；全屏不压时钟 |
| minutes-real | 真实 Magpie 36 条转写 E2E；修 evidence quote 全半角匹配 | 默认开，失败回退 | 7 次真实调用、25 条、15.4s；evidence/owner/due/幻觉 0 问题；模型偏多抽 |
| diarize | CAM++ 在线说话人模块 + probe | 仅模块，未接 live | 合成 7 段/3 人 purity/consistency 1.0；embed p50 109ms |

合并后回归：主持/模块 **145/145**、KB **32/32**。门禁与回滚：
- `tests/baseline/lane_gate_r2_20261204.md`
- `tests/baseline/lane_gate_r2_20261204_after.json`
- 备份：`D:/agent/kunyu-ai-host-lane-integration-backup-20261204-r2`

### 仍未做/未验证

- FloorState 只在默认关状态交付；真机 `/interrupt_talk` 没有 pause，续播靠重发剩余分句；loopback 自回声未解决，不能宣称语音打断可用。
- 说话人未接 `KuntaiASR`；接的时候必须在 `_run` worker 做 embedding，不能在 `_flush_locked` 锁内做 ~100ms 推理。
- TTS 常态首声 1.17–1.71s，仍高于报告里 1.5s 目标上限；CosyVoice2 481ms 路径未部署。
- 字幕未做真实 WebRTC / Firefox / Safari；超长单句第 3 行会截断。
- 纪要 36 条验证通过，但 30 分钟真实会议成本/上限未压测。
- 全部改动未部署到 `D:\agent\livetalking-demo\LiveTalking`，未跑数字人端到端。
