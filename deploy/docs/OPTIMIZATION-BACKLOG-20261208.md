# 性能优化实验记录 / 待办（2026-12-08）

> 记录“已做、实验结论、做不了/不做”的硬数据，避免只凭口头判断。
> 环境：150，卡 6，MuseTalk，`MUSETALK_BATCH=32`（除实验标注），30fps 生产。

## 1. 已完成

| 项 | 结果 |
|---|---|
| 真 30fps 直播 | 浏览器 30/29.8fps，1080p，A/V 18.1–18.2ms |
| 真 30fps 缓存 | 当前形象 10 条 clip，meta fps=30，178/178 唯一帧；播放 30.0fps，A/V 40ms |
| 首片音画屏障 | 首片 `/render` 返回后才开音频时钟；trace video→audio 1–7ms |
| 长会漂移 | WebRTC video ticks 精确 `90000/30=3000`；旧 2999 会 30 分钟漂 0.6s |
| 视频队列 lead | 直播首帧后提前 2 帧（`REMOTE_RENDER_VIDEO_QUEUE_LEAD=0.066`）；缓存提前 3 帧 |
| 首片超时 | `REMOTE_RENDER_READ_TIMEOUT_FIRST=4s`，避免屏障卡 60s |
| 缓存重建 | `fixed_cache_store.FPS` 跟随 `KUNYU_RENDER_FPS`；`tpl_warm_illustrated_woman` / `tpl_warm_studio_woman` 各 10 条 30fps |
| 大会事件包缓存 | `scripts/export_event_cache_seed.py` 从事件包导出 opening/closing/emergency；sample 事件包为两个形象各建 3 条，共 13 条/形象，全部 30fps 且唯一帧；event opening 39.12s=1174 帧，实测 cache hit chars=223 |

## 2. 大会事件包缓存（已做）

```bash
venv/bin/python scripts/export_event_cache_seed.py \
  --event meeting_host/events/<id>.json \
  --out deploy/cache/seed_event_<id>.json
KUNYU_RENDER_FPS=30 venv/bin/python -m avatars.fixed_cache_prebuild \
  --from seed --seed-file deploy/cache/seed_event_<id>.json \
  --avatar <renderable> --voice zh_meet_m01 \
  --cache-dir /root/kunyu-app/meeting_host/cache --no-prune
```

`sample-conference-20261205` 已导出并构建：opening 39.12s/1174 帧、closing 29.92s/898 帧、
emergency 6.88s/206 帧；两个形象各 13 条，均 30fps 且唯一帧。事件包启动实测
`cache hit kind=opening chars=223`，开场从约 2s 降到缓存路径。

## 3. 60fps 实验（结论：MuseTalk 1080p 60fps 不可行）

临时把 `MUSETALK_FPS=60`（`MUSETALK_SOURCE_FPS=25`，BATCH=32），直接 POST `/render`：

| 音频分片 | 输出帧数 | cold render | warm render | 音频时长 | 结论 |
|---|---:|---:|---:|---:|---|
| 1.28s | 77 | 2.768s | **1.503s** | 1.28s | 慢 0.22s，持续负余量 |
| 1.60s | 96 | 1.745s | **1.740s** | 1.60s | 慢 0.14s，持续负余量 |

60fps 下 UNet 每帧成本几乎线性；1.6s 片已经 1.74s，后续分片必然堆积，不能靠“加大分片”解决（3.2s 片约 3.5s，仍慢）。**结论：当前 MuseTalk + 910B4 的单卡 1080p 60fps 不可上线。** 已恢复 30fps。

## 4. Batch 实验（结论：不采纳 48，40 收益不足）

| 配置 | 1.28s 首片 warm | 1.6s 后片 warm | 卡 6 HBM | 结论 |
|---|---:|---:|---:|---|
| BATCH=32（生产） | 0.96s | 1.08s | 约 68%（历史 25fps） | 基线 |
| BATCH=40 | 0.914s | 1.113s | 未测 | 首片 -5%，后片 +3% |
| BATCH=48 | 0.912s | 1.074s | **59.8/65.5GB ≈91%** | 首片 -5%，后片持平，HBM 风险高 |

- BATCH 48 接近 HBM 上限，会议中多观众/编码抖动可能触发 OOM；不采纳。
- BATCH 40 对首片只省约 0.05s，后片更慢；不采纳。
- 已恢复 BATCH=32。

## 5. 30→60 插帧实验（结论：CPU 光流不可实时，线性混合有重影）

对 1080p 缓存帧做中间帧：

| 方法 | 单个中间帧耗时 | 30 中间帧/秒的成本 | 质量 |
|---|---:|---:|---|
| 线性混合 `addWeighted` | **0.91ms** | ~27ms CPU/s，可实时 | 双曝光/重影，不是真运动 |
| Farneback 光流 + remap | **375–491ms** | ~11–15s CPU/s，慢 10 倍以上 | 边缘伪影，1080p 不实时 |
| RIFE/神经插帧 | 未安装权重，未测 | 需 NPU 模型与质量评估 | 可能可实时但需单独立项 |

**结论：用 CPU 光流把 30fps 补到 60fps 没有生产可行性；线性混合只能算“60 帧输出”，不是“60fps 运动”。**

## 6. 做不了 / 暂不做（记录）

| 项 | 原因 |
|---|---|
| MuseTalk 1080p 60fps | 1.6s 片 render 1.74s，持续负余量；加大分片仍线性变慢 |
| 720p60 当前 MuseTalk | 人脸固定 256，UNet 每帧成本不随输出分辨率显著下降，仍约 2 倍帧成本 |
| CPU 光流 60fps 插帧 | 1080p 单中间帧 375–491ms，无法实时 |
| BATCH 48 | HBM 59.8/65.5GB（91%），稳定性风险，首片收益仅 5% |
| 完全“每像素真 30” | 形象素材仍是 25fps 源；需 30fps 形象包（重采集或 RIFE），不是播放器参数 |
| 自适应 TTS 预缓冲 | 1.92→1.2–1.5 可省 0.4–0.7s，但长句 >80ms 空洞风险，需要 A/B 门禁 |
| 两片预取 | 代码只领先一片；可做，但需改 fetch/prefetch 队列并测切换峰值 |
| 8+ 屏 | 单 app 编码/带宽；需 SFU/硬件编码/多机 |

## 7. 下一步优先级

1. **两片预取 + 更大视频 lead**：压低直播句首/切换 190ms 峰值（当前无风险）。
2. **按事件/议程扩缓存**：把脚本段落从约 2s 降到 0.2–0.3s；需事件包生成流程。
3. **30fps 形象包**：如果“每像素真 30”是硬指标，重采集 30fps 素材或用 RIFE 生成，再重建 latents/full_imgs。
4. **60fps 只能换渲染器或 NPU RIFE**：单独 PoC，不纳入当前发布。
5. 30fps 新基线的五道门禁在空闲窗口补跑；旧基线是 25fps。
