# 首页语音对话：播放期门控（#395）

手机外放 → 麦克风回采 → ASR 把助手自己的播报转成「用户输入」→ 下一轮被打断、
记录出现「（已打断）」。本页只讲服务端这一半；浏览器侧回声判定在
`web/assets/js/home-voice-chat.js`（另一条线）。

## 播放状态真相（服务端能观测到什么）

播放发生在浏览器（WebAudio），服务端**没有**播放回调，也没有
`/api/.../is_speaking` 可读的首页对话状态（`/is_speaking` 只属于数字人会话）。
所以门控用本对话自己能观测到的三件事：

1. `/api/home-chat/turn` 下发的每一句将被朗读的文本（SSE `sentence`、
   `opening`）；
2. opening 子句的**真实 WAV 时长**（`size / (rate * width)`，服务端已知）；
3. 其余句子的时长**按字数估算**：`len(去标点文本) / KUNYU_HOME_CHAT_SPEECH_CPS`
   （默认 4.6 字/秒），并按客户端「一句播完再播下一句」的次序顺延。

播放窗口 = `[开始, 开始 + 时长 + 尾量]`；窗口外再保留
`KUNYU_HOME_CHAT_ECHO_TTL`（默认 6 秒）的**内容兜底**，因为 ASR 常在播报结束
后才返回转写。兜底只与最近 12 句去标点文本比较（完全相同、片段包含 ≥5 字、
或相似度 ≥ `KUNYU_HOME_CHAT_ECHO_SIMILARITY`，默认 0.72）。

## 门控规则（`server/home_voice_chat.py: PlaybackGate`）

| ASR 转写 | 服务端动作 |
|---|---|
| 命中中断词表 `BARGE_IN_WORDS`（停 / 停下 / 停一下 / 停下来 / 停止 / 打断 / 住口 / 别说了） | 放行并复位播放窗口，走客户端已有的打断路径 |
| 播放窗口内，或与刚播过的句子高度相似 | 丢弃：返回空 `text` + `"suppressed": "self_playback"`，计数 +1 |
| 其余 | 原逻辑不变（转写原样返回） |

- 只作用于带 `wav_name="home-chat"` 的 ASR 会话；会议主持侧（`wav_name="live"`，
  `host/local_asr.py`）不读这个门控。
- ASR 推理失败（`error`）不进门控，原来的报错文本照旧返回；断线/重连不变。
- 复位条件：新对话轮开始（`/api/home-chat/turn`）、ASR WebSocket 断开、命中
  中断词、单句窗口到 `KUNYU_HOME_CHAT_PLAYBACK_CAP`（默认 30 秒）上限。
  所以异常中断（客户端 `stop()`、模型报错）最多多门控一段窗口时长，不会永久卡住。

## 环境变量

| 变量 | 默认 | 含义 |
|---|---|---|
| `KUNYU_HOME_CHAT_SPEECH_CPS` | 4.6 | 朗读字数/秒，估算句长 |
| `KUNYU_HOME_CHAT_PLAYBACK_TAIL` | 0.35 | 每句窗口尾部余量 |
| `KUNYU_HOME_CHAT_PLAYBACK_CAP` | 30 | 单句窗口上限（秒） |
| `KUNYU_HOME_CHAT_ECHO_TTL` | 6 | 窗口结束后按内容兜底判回声的时长（秒） |
| `KUNYU_HOME_CHAT_ECHO_SIMILARITY` | 0.72 | 内容相似度阈值 |

## 键与已知限制

- 播放状态按 **TCP peer 地址** 分键：`/api/home-chat/turn` 与 `/api/asr` 必须来自
  同一个调用方（手机直连 150、或同一台公网 relay 转发）才共享同一份播放状态；
  两条路径若经不同代理到达，门控会安静地不生效（不报错、不误拦）。
- 播放时长是估算而非客户端播放回调（opening 子句除外）：估算偏短会漏一小段回声，
  偏长会在句尾多门控一小段；`KUNYU_HOME_CHAT_PLAYBACK_TAIL` 与 `..._SPEECH_CPS`
  可按现场音色调整。
- 多个浏览器经同一 relay 且同一时刻各自在对话中时共用键；当前部署是单入口单对话，
  冲突只会多丢一次回声判定，不会串内容。
- 客户端按 `wav_name="home-chat"` 区分：旧缓存页面不带这个标记时行为与改动前一致。

## 记录不夹原始 JSON（#393 同链路）

`_plain_text()` 在服务端出口洗掉泄漏的 JSON 信封：完整可解析的
`{"text":"…"}` 取内层文本；截断不可解析的 `{"text":"…` 只去信封本身。
作用于 SSE `sentence` / `opening`、非流式回答和首页对话的 ASR 转写。
对话语义不变。

## 验证范围

`tests/test_home_voice_self_interrupt.py` 走真实路由（`/api/home-chat/turn` +
`/api/asr`）与真实门控，只替换 LLM 上游与 ASR 推理：

- 播报中注入同文本回采转写 → 不产生打断、`self_playback` 计数 +1、模型只被调用 1 次；
- 连续 3 轮零自我打断；
- 播报中「停」→ 打断生效并复位；随后正常句子照常识别；
- 窗口过期后正常转写照常识别；
- ASR 推理失败 → 原 `error` 路径不变，连接可继续使用；
- `wav_name="live"` 在播报中不被拦（会议链路不受影响）；
- JSON 信封（完整/截断）被洗掉。

**本机不能复现真实手机外放**：上面证明的是门控逻辑与路由契约正确；手机外放
回采需要在 150 部署后由真机实测。
