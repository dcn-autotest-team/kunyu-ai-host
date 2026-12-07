# PLAYBACK-CHAIN-20261206 — TTS→render 播控链路 + 固定缓存

> PASS 15 ｜ FAIL 0 ｜ WARN 1 ｜ SKIP 0
> 真实 8002/18830；短/中/长三档文本，各一次；缓存只读抽查。

| 检查 | 结果 | 证据 |
|---|---|---|
| 短句 10 字 首声链路 <=3.2s | **PASS** | tts_first=1139.2ms prebuf1.92=1867.2ms render=760.0ms audible≈1967.2ms audio=2.00s |
| 中句 30 字 首声链路 <=3.2s | **PASS** | tts_first=1151.4ms prebuf1.92=2063.6ms render=753.8ms audible≈2163.6ms audio=4.08s |
| 长句 50 字 首声链路 <=3.2s | **PASS** | tts_first=1078.4ms prebuf1.92=2055.0ms render=753.5ms audible≈2155.0ms audio=6.56s |
| 三档文本首声估算 p50 <=3.2s（目标 E2E-B live miss） | **PASS** | p50=2155ms max=2164ms |
| 首片 1.28s render p50 < 1.90s（v2 4s 组件基线） | **PASS** | p50=754ms values=[760, 754, 754] |
| 缓存 clip 数量 = 19（m01 10 + m02 9） | **PASS** | clips=19 |
| 每个 clip 文件/manifest/哈希/尺寸/时长一致 | **PASS** | bad=0 [] |
| 音色分组 m01=10 / m02=9 | **PASS** | {'zh_meet_m02': 9, 'zh_meet_m01': 10} |
| KB 答案缓存 `联调验收定在周三。` 存在 | **PASS** | matches=1 |
| 缓存 kind 覆盖 opening/closing/advance/time_check/prompt/answer | **PASS** | {'advance': 4, 'answer': 7, 'opening': 2, 'prompt': 2, 'closing': 2, 'time_check': 2} |
| 缓存总体积约 17MB（15–20MB） | **PASS** | total=16.5MB |
| 抽查缓存音频送 render -> 200 MP4 | **PASS** | clip=10197031eb7be74bc727 render=766ms bytes=207807 |
| 空文本 TTS -> 400（不产生渲染请求） | **PASS** | status=400 body=b'{"error":{"message":"Input text cannot be empty","type":"BadRequestError","param":null,"code":400}}' |
| 未知音色 TTS -> 400 | **PASS** | status=400 |
| 空音频 render -> 4xx/5xx 且快速失败（不挂死） | **WARN** | status=500 ms=53 body=b'{"error": "ValueError: \\u97f3\\u9891\\u8f6c 16k \\u5931\\u8d25\\uff1a/tmp/tmpmhicfv43' |
| 边界测试后 render 仍健康 | **PASS** | status=200 |
