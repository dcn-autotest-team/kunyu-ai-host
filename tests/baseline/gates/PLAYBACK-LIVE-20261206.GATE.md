# PLAYBACK-LIVE-20261206 — 现网全接口 + 后端端口极限测试

> PASS 156 ｜ FAIL 0 ｜ WARN 6 ｜ SKIP 1
> 8010 只读/无副作用；后端仅短音频/短文本；长文本仅流式读首块。

| 检查 | 结果 | 证据 |
|---|---|---|
| GET /api/admin/config | **PASS** | status=200 ms=5 |
| GET /api/admin/sessions | **PASS** | status=200 ms=1 |
| GET /api/admin/health/live | **PASS** | status=200 ms=0 |
| GET /api/admin/health/ready | **PASS** | status=200 ms=1 |
| GET /api/admin/metrics | **PASS** | status=200 ms=4 |
| GET /api/admin/metrics/history?limit=20 | **PASS** | status=200 ms=5 |
| GET /api/admin/profiles | **PASS** | status=200 ms=12 |
| GET /api/admin/profiles/switch/status | **PASS** | status=200 ms=1 |
| GET /api/avatar | **PASS** | status=200 ms=1 |
| GET /api/avatar/wave_stage_man/thumbnail | **PASS** | status=200 ms=1 |
| GET /api/avatar/tasks | **PASS** | status=200 ms=0 |
| GET /api/avatar/task/nonexistent-task | **PASS** | status=404 ms=0 |
| GET /api/host/status | **PASS** | status=200 ms=4 |
| GET /api/host/devices | **PASS** | status=200 ms=1 |
| GET /api/host/voices | **PASS** | status=200 ms=3 |
| GET /api/host/minutes/list | **PASS** | status=200 ms=5 |
| GET /api/host/minutes | **PASS** | status=200 ms=1 |
| GET /api/host/voiceprints | **PASS** | status=200 ms=1 |
| GET /api/host/speaker-labels | **PASS** | status=400 ms=0 |
| GET /api/kb/status | **PASS** | status=200 ms=1 |
| GET /api/kb/providers | **PASS** | status=200 ms=1 |
| GET /api/kb/metrics | **PASS** | status=400 ms=0 |
| GET /api/kb/chunk?id=nonexistent | **PASS** | status=400 ms=0 |
| GET /api/tts/ab | **PASS** | status=200 ms=1 |
| GET /api/event/health | **PASS** | status=200 ms=10 |
| GET /api/event/preflight | **PASS** | status=400 ms=0 |
| GET /api/event/state | **PASS** | status=400 ms=0 |
| GET /api/event/packs | **PASS** | status=200 ms=1 |
| GET /api/event/pack | **PASS** | status=400 ms=0 |
| GET /api/event/qa/status | **PASS** | status=400 ms=0 |
| GET /api/event/qa/list | **PASS** | status=400 ms=0 |
| GET /api/event/qa/export | **PASS** | status=400 ms=0 |
| GET /api/event/recap | **PASS** | status=400 ms=0 |
| GET /api/event/backup | **PASS** | status=400 ms=0 |
| GET /api/show/state | **PASS** | status=200 ms=1 |
| GET /api/show/preflight | **PASS** | status=200 ms=0 |
| GET /api/show/audit?limit=20 | **PASS** | status=200 ms=1 |
| GET /api/show/frame | **PASS** | status=404 ms=0 |
| GET /api/control/state | **PASS** | status=200 ms=4 |
| GET /api/control/frame | **PASS** | status=404 ms=0 |
| GET /v1/audio/voices | **PASS** | status=200 ms=0 |
| 8010 只读路由无 5xx/无异常 | **PASS** | failed=0/41 |
| 页面 /host.html 200 HTML | **PASS** | status=200 bytes=263102 ctype=text/html |
| 页面 /console.html 200 HTML | **PASS** | status=200 bytes=154908 ctype=text/html |
| 页面 /manage.html 200 HTML | **PASS** | status=200 bytes=497686 ctype=text/html |
| 页面 /index.html 200 HTML | **PASS** | status=200 bytes=126010 ctype=text/html |
| 页面 /admin.html 200 HTML | **PASS** | status=200 bytes=1114 ctype=text/html |
| 页面 /avatars.html 200 HTML | **PASS** | status=200 bytes=1120 ctype=text/html |
| 页面 /minutes.html 200 HTML | **PASS** | status=200 bytes=7231 ctype=text/html |
| 页面 /docs.html 200 HTML | **PASS** | status=200 bytes=12340 ctype=text/html |
| 页面 /virtualcam.html 200 HTML | **PASS** | status=200 bytes=24793 ctype=text/html |
| 页面 /voice_ab.html 200 HTML | **PASS** | status=200 bytes=11635 ctype=text/html |
| 页面 /index-en.html 200 HTML | **PASS** | status=200 bytes=26159 ctype=text/html |
| 页面 /admin-en.html 200 HTML | **PASS** | status=200 bytes=16858 ctype=text/html |
| 页面 /avatar-en.html 200 HTML | **PASS** | status=200 bytes=16936 ctype=text/html |
| 页面 /avatars-en.html 200 HTML | **PASS** | status=200 bytes=32924 ctype=text/html |
| 页面 /avatar.html 200 HTML | **PASS** | status=200 bytes=21070 ctype=text/html |
| 根路径重定向到 /index.html | **PASS** | status=200 location=None |
| POST /api/show/state -> 405 | **PASS** | status=405 |
| POST /api/host/status -> 405 | **PASS** | status=405 |
| POST /api/control/state -> 405 | **PASS** | status=405 |
| 未知路由 -> 404 | **PASS** | status=404 |
| CORS 预检 /api/show/command 通过 | **PASS** | status=200 allow-origin=https://192.168.41.150:8010 |
| 现网 host 状态可解析（会议未误启动） | **PASS** | running=False tts=omnitts |
| 现网 show state 契约完整 | **PASS** | revision=54 stage_online=False |
| 现网舞台页状态（测试未接管 WS） | **SKIP** | online=False page=index.html；离线不判失败（外部页面可能已关闭） |
| POST webrtc-stats 合法 -> 200 | **PASS** | status=200 |
| POST webrtc-stats 非法 sessionid {'sessionid': '../bad'} -> 400 | **PASS** | status=400 |
| POST webrtc-stats 非法 sessionid {'sessionid': ''} -> 400 | **PASS** | status=400 |
| POST webrtc-stats 非法 sessionid {'sessionid': 'xxxxxxxxxxxxxxxxxxxxxxxxx -> 400 | **PASS** | status=400 |
| POST webrtc-stats 异常数值被清洗不 5xx | **PASS** | status=200 body=b'{"code": 0}' |
| POST /api/host/start 非法/未运行 -> 4xx/安全 no-op | **PASS** | status=400 body=b'{"code": "invalid", "message": "event must be an object"}' |
| POST /api/host/start 非法/未运行 -> 4xx/安全 no-op | **PASS** | status=400 body=b'{"code": "invalid", "message": "start_at must be an integer"}' |
| POST /api/host/start 非法/未运行 -> 4xx/安全 no-op | **PASS** | status=400 body=b'{"code": "invalid", "message": "sessionid not found; connect the web page first"}' |
| POST /api/host/rebind 非法/未运行 -> 4xx/安全 no-op | **PASS** | status=400 body=b'{"code": "invalid", "message": "meeting is not running"}' |
| POST /api/host/speak 非法/未运行 -> 4xx/安全 no-op | **PASS** | status=400 body=b'{"code": "invalid", "message": "host is not running"}' |
| POST /api/host/agenda 非法/未运行 -> 4xx/安全 no-op | **PASS** | status=400 body=b'{"code": "invalid", "message": "items is required"}' |
| POST /api/host/feed 非法/未运行 -> 4xx/安全 no-op | **PASS** | status=400 body=b'{"code": "invalid", "message": "file is required"}' |
| POST /api/host/interrupt 非法/未运行 -> 4xx/安全 no-op | **PASS** | status=200 body=b'{"code": 0}' |
| POST /api/host/stop（未运行）不报 5xx | **PASS** | status=200 |
| host 错误路径后仍为未运行 | **PASS** | running=False |
| POST show/command 非法 None -> 4xx | **PASS** | status=400 body=b'{"code": "invalid", "message": "invalid JSON"}' |
| POST show/command 非法 {'action': 'captions_set'} -> 4xx | **PASS** | status=400 body=b'{"code": "invalid", "message": "command_id is required"}' |
| POST show/command 非法 {'command_id': 'x'} -> 4xx | **PASS** | status=400 body=b'{"code": "invalid", "message": "action is required"}' |
| POST show/command 非法 {'command_id': 'x', 'action': 'unknown'} -> 4xx | **PASS** | status=400 body=b'{"code": "invalid", "message": "\\u4e0d\\u652f\\u6301\\u7684\\u52a8\\u4f5c\\uff1aunknown"}' |
| POST show/command 非法 {'command_id': 'x', 'action': 'program_set', -> 4xx | **PASS** | status=400 body=b'{"code": "invalid", "message": "expected_revision is required"}' |
| POST show/command 非法 JSON -> 400 | **PASS** | status=400 |
| POST show/audio 缺 revision -> 400 | **PASS** | status=400 |
| POST show/audio 空文件 -> 4xx | **PASS** | status=400 |
| POST /api/control/send 非法 {'text': ''} -> 4xx | **PASS** | status=400 body=b'{"code": "invalid", "message": "text is required"}' |
| POST /api/control/send 非法 {'text': 'x', 'type': 'bad'} -> 4xx | **PASS** | status=400 body=b'{"code": "invalid", "message": "type must be echo or chat"}' |
| POST /api/control/command 非法 {'action': 'unknown-action'} -> 4xx | **PASS** | status=400 body=b'{"code": "invalid", "message": "\\u4e0d\\u652f\\u6301\\u7684\\u52a8\\u4f5c\\uff1aunknown-action"}' |
| POST /api/control/command 非法 {} -> 4xx | **PASS** | status=400 body=b'{"code": "invalid", "message": "action is required"}' |
| POST control/audio 缺文件 -> 400 | **PASS** | status=400 |
| POST /human 无会话 -> 业务错误不崩溃 | **PASS** | status=200 body=b'{"code": -1, "msg": "session not found"}' |
| POST /is_speaking 无会话 -> 业务错误不崩溃 | **PASS** | status=200 body=b'{"code": -1, "msg": "session not found"}' |
| POST /interrupt_talk 无会话 -> 业务错误不崩溃 | **PASS** | status=200 body=b'{"code": -1, "msg": "session not found"}' |
| POST /record 无会话 -> 业务错误不崩溃 | **PASS** | status=200 body=b'{"code": -1, "msg": "session not found"}' |
| POST /set_audiotype 无会话 -> 业务错误不崩溃 | **PASS** | status=200 body=b'{"code": -1, "msg": "session not found"}' |
| POST /humanaudio 缺文件 -> 业务错误不崩溃 | **PASS** | status=200 |
| POST tts/transcribe 空文件 -> 400 | **PASS** | status=400 |
| POST tts/transcribe 1s WAV -> ASR 200 | **PASS** | status=200 ms=96 body=b'{"code": 0, "data": {"text": "Yeah.", "audio_sec": 1.0, "infer_ms": 35.8}}' |
| render /health 200 + 1920x1080/fps25 | **PASS** | status=200 body=b'{"ok": true, "avatar_id": "wave_stage_man", "load_sec": 8.62, "frames": 286, "fps": 25, "api": 2, "caps": ["start_frame", "audio_offset_ms"]}' |
| GET /render -> 404 | **PASS** | status=404 |
| POST /health -> 404 | **PASS** | status=404 |
| render 非法 header start_frame=-1 -> 400 | **PASS** | status=400 body=b'{"error": "start_frame>=0; audio_offset_ms in [0,4000] and multiple of 40"}' |
| render 非法 header audio_offset_ms=41 -> 400 | **PASS** | status=400 body=b'{"error": "start_frame>=0; audio_offset_ms in [0,4000] and multiple of 40"}' |
| render 非法 header audio_offset_ms=4001 -> 400 | **PASS** | status=400 body=b'{"error": "start_frame>=0; audio_offset_ms in [0,4000] and multiple of 40"}' |
| render 非法 header audio_offset_ms=abc -> 400 | **PASS** | status=400 body=b'{"error": "start_frame/audio_offset_ms must be integers"}' |
| render 非法 header start_frame=abc -> 400 | **PASS** | status=400 body=b'{"error": "start_frame/audio_offset_ms must be integers"}' |
| render 非法音频 empty -> 4xx 且服务存活 | **WARN** | status=500 body=b'{"error": "ValueError: \\u97f3\\u9891\\u8f6c 16k \\u5931\\u8d25\\uff1a/tmp/tmptl_ltuuq/in.bin: Invalid dat' |
| render 非法音频 garbage -> 4xx 且服务存活 | **WARN** | status=500 body=b'{"error": "ValueError: \\u97f3\\u9891\\u8f6c 16k \\u5931\\u8d25\\uff1a/tmp/tmpzg5butvu/in.bin: Invalid dat' |
| 非法输入后 render 仍健康 | **PASS** | status=200 |
| render 首片 0.2s -> 200 MP4 | **PASS** | status=200 bytes=98688 total_ms=351.2 gen_ms=351.2 |
| render 常规 2s -> 200 MP4 | **PASS** | status=200 bytes=257122 total_ms=1089.0 gen_ms=1083.5 |
| render continuity start_frame=25/offset=40 -> 200 | **PASS** | status=200 start=25 offset=40 |
| render 3 并发 0.5s 全部 200 | **PASS** | statuses=[200, 200, 200] wall=827ms p50=652ms |
| TTS /v1/audio/voices 200 + m01 在列 | **PASS** | status=200 voices=17 |
| TTS 短句非流式 -> 200 WAV | **PASS** | status=200 bytes=61484 ms=1240 |
| TTS 短句流式 -> 200 + 首块 | **PASS** | status=200 bytes=61484 first_chunk=1258ms total=1258ms |
| TTS 非法 空 input -> 4xx | **PASS** | status=400 ms=2 body=b'{"error":{"message":"Input text cannot be empty","type":"BadRequestError","param":null,"code":400}}' |
| TTS 非法 缺 input -> 4xx | **PASS** | status=400 ms=1 body=b'{"error":{"message":"[{\'type\': \'missing\', \'loc\': (\'body\', \'input\'), \'msg\': \'Field required\', \'input\'' |
| TTS 非法 不存在的音色 -> 4xx | **PASS** | status=400 ms=1 body=b'{"error":{"message":"Base task with built-in speaker \'no_such_voice_xyz\' requires \'ref_audio\' for vo' |
| TTS 非法 非法 response_format -> 4xx | **PASS** | status=400 ms=1 body=b'{"error":{"message":"[{\'type\': \'literal_error\', \'loc\': (\'body\', \'response_format\'), \'msg\': \\"Input s' |
| TTS 非法 非法 task_type -> 4xx | **PASS** | status=400 ms=1 body=b'{"error":{"message":"[{\'type\': \'literal_error\', \'loc\': (\'body\', \'task_type\'), \'msg\': \\"Input should ' |
| TTS 非法 speed=0 -> 4xx | **PASS** | status=400 ms=1 body=b'{"error":{"message":"[{\'type\': \'greater_than_equal\', \'loc\': (\'body\', \'speed\'), \'msg\': \'Input should ' |
| TTS 非法 speed=-1 -> 4xx | **PASS** | status=400 ms=1 body=b'{"error":{"message":"[{\'type\': \'greater_than_equal\', \'loc\': (\'body\', \'speed\'), \'msg\': \'Input should ' |
| TTS 非法 speed=10 -> 4xx | **PASS** | status=400 ms=1 body=b'{"error":{"message":"[{\'type\': \'less_than_equal\', \'loc\': (\'body\', \'speed\'), \'msg\': \'Input should be ' |
| TTS 非法 input 非字符串 -> 4xx | **PASS** | status=400 ms=1 body=b'{"error":{"message":"[{\'type\': \'string_type\', \'loc\': (\'body\', \'input\'), \'msg\': \'Input should be a va' |
| TTS 360 字长文本 -> 200 | **PASS** | status=200 bytes=2430764 ms=37833 |
| TTS 6000+ 字流式首块 + 主动断开不崩溃 | **PASS** | status=200 first_chunk=1336ms bytes_read=49152 |
| TTS 2 并发短句全部 200 | **PASS** | statuses=[200, 200] wall=2105ms |
| TTS 2MB JSON（短 input + 非法 format）-> 4xx 不 5xx | **PASS** | status=400 ms=7 |
| ASR /healthz 200 | **PASS** | status=200 body=b'{"ok":true,"model":"sensevoice-small-int8","device":"cpu","threads":4,"loaded":true}' |
| ASR /health 404（契约用 /healthz） | **PASS** | status=404 |
| GET /asr -> 405 | **PASS** | status=405 |
| ASR 2s 音调 WAV -> 200 + infer_ms | **PASS** | status=200 text='I.' infer_ms=52.8 ms=55 |
| ASR 空文件 -> 4xx（当前 500/断连，健壮性缺口） | **WARN** | status=500 body=b'Internal Server Error' |
| ASR 非音频 -> 4xx（当前 500/断连，健壮性缺口） | **WARN** | status=None body=b'ClientOSError: [Errno 104] Connection reset by peer' |
| ASR 非法输入后仍健康 | **PASS** | status=200 |
| ASR ?lang=en -> 200 或明确 4xx | **PASS** | status=200 text='Yeah.' |
| ASR ?warm=true -> 200 | **PASS** | status=200 |
| ASR /asr/chunked 6s/2s -> 200 + ≥2 段 | **PASS** | status=200 ms=160 segs=3 |
| ASR 2 并发 1.5s 全部 200 | **PASS** | statuses=[200, 200] wall=113ms |
| LLM /v1/models 200 + qwen4-35b | **PASS** | status=200 body=b'{"object":"list","data":[{"id":"qwen4-35b","object":"model","created":1796596287,"owned_by":"vllm","root":"/models/Qwen4-35B-A3B-w4a8","parent":null,"max_model_' |
| LLM 短问答非流式 -> 200 | **PASS** | status=200 ms=272 text='你好' |
| LLM 短问答流式 -> 200 + 首 token | **PASS** | status=200 first=269ms total=286ms |
| LLM 非法 空 messages -> 4xx | **PASS** | status=400 ms=1 body=b'{"error":{"message":"messages must be a non-empty list. (parameter=messages)","type":"BadRequestErro' |
| LLM 非法 缺 messages -> 4xx | **PASS** | status=400 ms=1 body=b'{"error":{"message":"1 validation error:\\n  {\'type\': \'missing\', \'loc\': \'body.messages\', \'msg\': \'Fiel' |
| LLM 非法 非法 model -> 4xx | **PASS** | status=404 ms=2 body=b'{"error":{"message":"The model `no-such-model` does not exist. Valid aliases: qwen4-35b.","type":"No' |
| LLM 非法 max_tokens=0 -> 4xx | **PASS** | status=400 ms=4 body=b'{"error":{"message":"max_tokens must be at least 1, got 0. (parameter=max_tokens, value=0)","type":"' |
| LLM 非法 max_tokens=-1 -> 4xx | **PASS** | status=400 ms=4 body=b'{"error":{"message":"max_tokens must be at least 1, got -1. (parameter=max_tokens, value=-1)","type"' |
| LLM 非法 messages 非数组 -> 4xx | **PASS** | status=400 ms=1 body=b'{"error":{"message":"1 validation error:\\n  {\'type\': \'list_type\', \'loc\': \'body.messages\', \'msg\': \'In' |
| LLM 200k 字超长 prompt：不 5xx；200 时确认 token 上限 | **PASS** | status=200 ms=575 prompt_tokens=100023 |
| LLM 200k 字被静默截断到 <=131072 tokens（应用侧需自行截断） | **PASS** | prompt_tokens=100023（输入 20 万汉字） |
| LLM 3 并发短问答全部 200 | **PASS** | statuses=[200, 200, 200] wall=557ms |
| 8001 Qwen3-ASR /health 可达 | **PASS** | status=200 |
| 8001 Qwen3-ASR /v1/models 200 | **PASS** | status=200 body=b'{"object":"list","data":[{"id":"qwen3-asr","object":"model","created":1796596288,"owned_by":"vllm","root":"/work/weights' |
| 18802 备用 TTS 端口在监听 | **PASS** | listening=True |
| 18802 /healthz 200 + loaded | **PASS** | status=200 body=b'{"ok":true,"loaded":true,"sr":44100}' |
| 18802 /tts/wav 短句 -> 200 WAV | **PASS** | status=200 bytes=82210 ms=443 |
| 18802 空文本 -> 4xx（当前 200 返回静音，健壮性缺口） | **WARN** | status=200 bytes=4548 body=b'RIFF\xbc\x11\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00D\xac\x00\x00\x88X\x01\x00\x02\x00\x10\x00data\x98\x11\x00\x00\xff\xff\x00\x00\x00\x00\x00\x00\x00\x00\xff\xff\xff\xff\xff\xff\xff\xff\x00\x00\x00\x00\x00\x00\x00\x00\xff\xff\x00\x00\x00\x00\x00\x00\xff\xff' |
| 18802 speed=0 -> 4xx | **WARN** | status=500 body=b'Internal Server Error' |
