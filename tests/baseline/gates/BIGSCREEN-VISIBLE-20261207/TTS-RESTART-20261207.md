# TTS 8002 重启复测（2026-12-07）

## 决策

共享 `prod-tts` 在重启前 30 次调用 first_audio p50 1.317–1.391s，高于门禁
1.2505s。按“先记录 → 再变更 → 再验证”，先确认 8010/8017 均无 running
meeting、8002 无其它活跃连接，然后重启 TTS 服务（保留容器文件系统和
speaker cache）。

## 重要操作事实

`docker restart prod-tts` **只会重启容器 entrypoint**；该容器 entrypoint 是
`sleep infinity`，不会自动拉起 vLLM，8002 会不可用。恢复方式：

```bash
docker exec -d prod-tts bash -c '
source /usr/local/Ascend/ascend-toolkit/set_env.sh 2>/dev/null
export PYTORCH_NPU_ALLOC_CONF=expandable_segments:True
export ASCEND_RT_VISIBLE_DEVICES=2
export TORCH_DEVICE_BACKEND_AUTOLOAD=1
export VLLM_WORKER_MULTIPROC_METHOD=spawn
cd /work
nohup vllm serve /work/weights/Qwen3-TTS-12Hz-1.7B-Base --omni \
  --host 0.0.0.0 --port 8002 --served-model-name qwen3-tts --trust-remote-code \
  > /work/out/serve_tts.log 2>&1 &
'
```

健康：`/v1/audio/voices` 200，含 `zh_meet_m01`；本次 75s 就绪。speaker cache
保留。AGENTS.md 已补这条坑。

## 重启前 / 后 30 次 TTS

| run | first_audio p50 | first p90 | prebuffer p50 | gap p90 | 结论 |
|---|---:|---:|---:|---:|---|
| tts6  | 1.391 | 1.453 | 2.420 | 2.015 | 中心值偏慢 |
| tts6b | 1.317 | 1.453 | 2.376 | 1.961 | 中心值偏慢 |
| **tts6c（重启后）** | **1.110** | **1.207** | **1.993** | **1.771** | **中心值恢复** |
| 阈值 | 1.2505 | — | 2.2212 | 2.0734 | — |

重启把 p50/p90 拉回基线；但不是全部：随后 components gate（30 次）仍出现
尾部尖峰：

| components run | first p50 | first p90 | prebuffer p90 | gap p90 | 结果 |
|---|---:|---:|---:|---:|---|
| 153429 | 1.188 | 2.260 | 3.245 | 2.534 | FAIL（gap p90） |
| 153932 | 1.118 | 2.005 | 3.266 | 2.269 | FAIL（gap p90） |

结论：**重启解决了持续中心漂移，没有解决 2–4s 的尾部尖峰**。门禁阈值
2.0734 仍会被单次长首块触发。

## 现场旁证

15:41 用户启动了一场 **5 项议程 / `zh_spark_yanglan`** 的会议；该议程/音色
没有固定缓存（`cache miss kind=opening chars=79`），opening 走 live TTS，
`first_sound=5.30s`、`wall=16.42s`。这不是客户端大屏修复引入，也不是网速：
是“未缓存的自定义议程/音色 + TTS 尾部尖峰”。

## 下一步（未执行）

- 专用 TTS 实例/隔离（需占空闲卡；当前 live meeting 中不做）。
- TTS 尾部调优/升配（vLLM/omni 参数），需单独基线变更与门禁。
- 或接受当前 p50 已恢复、p90 偶发尖峰，并对自定义议程预建固定缓存。
