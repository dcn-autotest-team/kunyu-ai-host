# 首页语音：静音误识别与长答断档对照

固定对照主分支 `2d0838497f9ac74a5f50f5f9fbabf9f097606d47`，不更新已有 T16 30 fps 性能基线。不宣称该提交已经核对为用户实际手机加载版本。改动仅在首页：空闲输入达到短时语音证据才开识别，保留起音缓冲；播放中将已经收到的 PCM 提前交给音频时钟，不加首播缓冲、不改音色、模型或回答长度。

## 可重复门槛

- 同一返回协议和音频，纯静音及选定噪声不得提交模型请求；有效短句必须恰好提交一轮。刻意打断后未播内容不得继续播放。
- 稳态 42 秒的内部近静音不超过 25 ms，672,000 个样本、文本按顺序一次播完；候选首声不慢于同输入对照 +100 ms。在同浏览器与负载下配对；单样本不能当作 p95。
- 受控 44 秒夹具在约 31 秒注入 880 ms 主线程忙碌，要求对照实际近静音大于 55 ms 才算已复现，候选不超过 55 ms，704,000 个样本、不重播、不漏句。采样从 Web Audio 实际输出的两个可闻样本之间统计，不用页面状态替代。生产网络或合成没有及时送来 PCM 时，此改动不能凭空补音。
- 固定时钟 42 秒脚本保留两处各 80 ms 的原始音频停顿、首个调度时间和全部 PCM；800–1450 ms 负载作为灵敏度，不承诺所有阻塞无断档。
- [同输入原始数据](HOME-VOICE-P0-20261217.json)，[启听 PCM 单独对照](HOME-VOICE-IDLE-ONSET-20261217.GATE.md)。后者 16 个短声对齐和 28 个普通话样本保留了原音：识别请求起点可能晚 0–128 ms，句尾送识别时间不变。不到 80 ms 的极短突发可能不被当作语音，真实环境仍需验收。

## Chromium 对照结果（390×844，本地合成夹具）

| 测项 | 对照 | 最终候选 |
| --- | ---: | ---: |
| 噪声误提交，正常短句提交 | 1，1 | 0，1 |
| 稳态 42 秒最长内部近静音 | 0.0625 ms | 0.0625 ms |
| 稳态 42 秒首声（各一次） | 128.06 ms | 104.06 ms |
| 44 秒注入卡顿，最长内部近静音 | 150 ms | 8 ms（最终回归）；前次 0.0625 ms |
| 44 秒调度样本、字幕顺序 | 704,000，完整 | 704,000，完整 |

候选的点按打断及会议开始关闭收音回归通过。桌面 Firefox 对照和候选均在模拟音频启动阶段未进入监听，没有有效播放测量，不记 PASS。

## 运行

```sh
KUNYU_HOME_IDLE_BASELINE=/path/to/exact/baseline node --test tests/home_voice_idle_onset.test.cjs
node tests/verify_home_voice_render_reserve.cjs /path/to/exact/baseline/web/assets/js/home-voice-chat.js web/assets/js/home-voice-chat.js
python -m unittest tests.verify_home_voice_p0 tests.verify_home_voice_bargein.VoiceCall.test_tap_aborts_live_model_without_closing_mic_and_meeting_stops_capture -v
```

浏览器夹具使用现有首页按钮、对话框、脚本和本地测试后端。对照跑 P0 脚本预期在噪声与故障注入断档两项断言失败；不能将断言失败视为候选通过。此项是附加体验门槛：未运行真实外网 Android Firefox 的录放、线上 ASR/TTS、W916/150 的五道正式门禁、GitHub Actions。不得据此标定为生产已验收、可部署或宣布已解决用户手机上的唯一根因。
