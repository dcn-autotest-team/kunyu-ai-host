# KUNYU 性能基准 · 云端临时实例

源码基线 `73943212d0300f5ac0fc5c61396a768196c92da0`，只改候选的会议注册表与两个读操作的调度位置。没有合并、部署、访问 150，未对实际会中数据发请求。参考评分目标是整站 100 倍与内存 10 倍，而不是验收结论。

## 复现

在经过审核的临时工作副本启动，保持相同 Python/aiohttp/Pillow，Linux；**不要在生产目录执行**。本次使用 Python 3.12.16 / aiohttp 3.14.5 / Pillow 13.0。无需新依赖。

```sh
python scripts/bench_api_inventory.py > coverage-static.json
python scripts/bench_api_fixture.py --samples 30 > api.json
python scripts/bench_api_inventory.py --pilot api.json > coverage.json
python scripts/bench_meeting_registry.py --mode tick --meetings 600 --cues 12 --runs 25
python scripts/bench_meeting_registry.py --mode list --meetings 600 --cues 12 --runs 25
python -m unittest discover -s tests -p test_registry_scan_fairness.py
```

对 main 先仅应用 **工具补丁**，收集基线；对同一 main 再应用 **产品补丁**，从新进程复测。基准接口与输入固定，文件、数据库、令牌均为临时合成。主应用盘点按显式 method+path，框架自动生成的 HEAD/CORS 和静态目录单列；注册成功可能受可选依赖及 RTC 配置影响。部署目录独立 ASR/TTS/渲染/本地 LLM 接口见 sidecar_inventory.json，不与主站相加。

## 读数边界

- 22 个主站操作：20 HTTP 和 2 WS。HTTP 计客户端请求到响应体读完；WS 计连接到首条实际消息。监听音频用合成一帧 PCM；不是声卡出声或数字人画面解码。单并发、2 次预热、30 次测量；P99 为本组最大值，样本量不支持线上尾延迟承诺。
- 单独热点：默认 1.5 秒一次预约扫描；600 场、每场 12 段台词，正常文件格式、单运行进程。tick 的结果必须始终 idle；列表需 50 场按顺序返回，A/B 响应 SHA256 必须完全相同。记录函数总耗时、列表 HTTP 回包耗时、1ms 心跳的最长间隔、Linux 整个隔离进程的 VmHWM（含本地客户端，不是 GPU、浏览器或整站内存）。不同场景的分母不可混用。
- 移出事件循环并且按需保留记录，不缓存判定，不改写磁盘或会议生命周期。读取仍随历史总场数线性增长；冷热文件缓存、磁盘、并发和档案大小均会影响结果。
- 选定固定的接管、权限、上屏、语音、断线恢复、真实转码与 GPU 流媒体场景应单独联测。现有 scripts/optimization_gate.py 是回归门禁；scripts/bench_baseline.py 和 scripts/bench_speech_end.py 属于特定服务基准，不可把过去或模拟数字视为该部署实测。
- 如需机房结论，在隔离副本使用与 150 一致的构建/服务账号/代理/模型，确认只用合成会议或已清洗配置，再执行同场景采样。暂未实测项逐项标注，不自动向真实会场重放写操作。

## 已测结果

三轮交错顺序、每轮独立进程，以每轮 p95 的中位数报告；原始样本在相应 JSON。后台扫描期间的 1ms 心跳最大间隔 37.269 → 4.991 ms；列表请求期间 38.210 → 10.947 ms。列表真正的 HTTP 完整回包 p95 38.392 → 36.978 ms，波动大，未证明显著提速；含反序列化与校验的总耗时 43.494 → 44.528 ms。扫描进程峰值 RSS 38.92 → 34.00 MB；列表 65.23 → 62.53 MB。不是整站 100 倍或内存十倍。

本次主站清单共 168 个显式 method+path：151 个业务操作、17 个支持/兼容和兜底规则；151 个中的 22 个在单机合成负载计时，另 129 个没有性能数。22 个的性能采样 660 次，另有 44 次预热；孤立套件峰值 RSS 47.87 MB。部署目录额外列出 10 个单独进程的 ASR/TTS/LLM/渲染操作；不是 150 当前部署版本的断言。受测主站 24 个注册文件的 Git blob 均与 reference_commit 精确相同。

回归：main 原有相关用例 69/69；4 个新增回归在 main 有 3 个失败、候选 4 个均过；候选合计 73/73。其中等待线程、取消后不得 claim、目录文件被替换后下次查询可见均有覆盖。工作副本分层仅用于候选测试，不上传临时 __init__。测试过的功能不是线上验收。
