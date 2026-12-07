# PLAYBACK-DEEP-TTS-20261207 — m01 时长重复测量

> PASS 5 ｜ FAIL 0 ｜ WARN 2 ｜ SKIP 0
> 8002 m01 / Base / IC12 / 1.92s；每句 5 次；CER 走隔离 SenseVoice。

| 检查 | 结果 | 证据 |
|---|---|---|
| opening: audio 10.480s vs baseline 9.760s | **PASS** | delta=7.38% cv=5.36% active=10.46s trailing=0.02s gap=1.613s cer=0.0824 |
| answer: audio 5.440s vs baseline 5.760s | **PASS** | delta=-5.56% cv=2.35% active=5.34s trailing=0.06s gap=1.589s cer=0.0357 |
| advance: audio 4.960s vs baseline 5.520s | **WARN** | delta=-10.14% cv=4.41% active=4.84s trailing=0.06s gap=1.58s cer=0.08 |
| time_check: audio 2.640s vs baseline 2.880s | **PASS** | delta=-8.33% cv=6.82% active=2.54s trailing=0.02s gap=1.142s cer=0.0833 |
| closing: audio 5.680s vs baseline 5.760s | **PASS** | delta=-1.39% cv=3.38% active=5.56s trailing=0.04s gap=1.563s cer=0.1143 |
| 最差逐句 duration 偏差 <=15%（沿用 gate 阈值） | **WARN** | worst=10.14% |
| 所有合法请求均返回音频且 CER 可计算 | **PASS** | labels=opening,answer,advance,time_check,closing |
