# 音色库与固定话术缓存矩阵（2026-12-09）

> 适用：150 现网 `8002` Qwen3-TTS + `8010` 主持/编导台。
> 结论：音色库 **16 个**（15 个现行种子 + 用户克隆 `yanwh`）；`zh_female_ref1` 已删除。
> 音色“可选”不等于“固定话术已缓存”，换音色/形象前先看 §3。

## 1. 现行口径（16）

| 来源 | 数量 | 名字 |
|---|---:|---|
| AISHELL 会议音色 | 3 | `zh_meet_f01`、`zh_meet_f02`、`zh_meet_m01`（默认） |
| FLEURS 音色 | 4 | `zh_fleurs_f01/f02/m01/m02` |
| Spark / F5 | 8 | `zh_spark_dehua/lijing/luyu/mayun/nezha/yanglan/yuchengdong`、`zh_f5_basic` |
| 用户克隆 | 1 | `yanwh`（操作者本人克隆，consent `consent_v1_20261206090954_45wpftz2`） |

已退役且不再自动注册：`zh_meet_f03`、`zh_meet_f04`、`zh_meet_m02`、`zh_meet_m03`、`zh_meet_m04`、`zh_test_low`。
`zh_female_ref1` 于 2026-12-09 删除，备份：`/root/kunyu-backups/tts-voices-20261209/`。

容器重建后的恢复路径：`/root/prod/start_all.sh` 会执行 `scripts/seed_voices_8002.py`，
从 `data/voice-seeds/` 恢复 15 个现行种子；`data/voice-seeds/user-clones/manifest.json`
负责恢复 `yanwh`，因此重建后仍是 **16 个**。`yanwh` 的参考音是从 8002 的 speaker
embedding（`audio` 张量，48kHz mono float32）还原的 WAV，字节数 466606 与原始上传记录一致，
并已用临时音色做过注册往返验证。

`data/` 按仓库约定不入 git（运行时数据，与 fleurs/aishell 参考音一致）。换机或数据目录
丢失时，从 `/root/kunyu-backups/tts-voices-20261209/yanwh_ref.wav` 恢复，或按 §5 的方法
从 `yanwh_...safetensors` 重新导出。

## 2. “20 个音色”的来历

`deploy/docs/RELEASE-0.1.0-20261205.md` 的“20 个”是 12-05 发布时的页面计数，不是规格：

- 12-05 11:53 AISHELL 灌音快照为 14 个（ref1 + fleurs 4 + meet 8 + test_low）；
- 之后 user-spark 批次 +8 → 22；
- 12-06 退役 f03/f04/m02/m04/test_low 并删除 m03 → 16；
- 12-06 上传 `yanwh` → 17；
- 12-09 删除 `ref1` → 16。

以后不要再用“20”做审计基准；以种子清单 + 8002 实际注册为准。

## 3. 固定话术缓存矩阵（实测 2026-12-09）

缓存布局：`meeting_host/cache/clips/<avatar>/<key20>/meta.json`，key 含 `voice + avatar + tts_engine + pipeline + fps`。

| 形象 | 已缓存音色 | 条数 |
|---|---|---:|
| `tpl_warm_illustrated_woman`（当前） | `zh_meet_m01` | 13 |
| `tpl_meeting_room_man`（T16） | `zh_spark_yanglan` / `zh_meet_m01` | 20 / 10 |
| `tpl_warm_studio_woman`（T13） | `zh_meet_m01` | 13 |
| `wave_stage_man`（v4 回滚） | `zh_meet_m01` / `zh_meet_m02` | 10 / 9 |
| `a36`（旧链） | `zh_meet_f03`（已退役） | 13 |

其余 13 个音色在所有形象下都是 **0 条**。当前节目音色 `zh_fleurs_f02` 为 0 条，
意味着开场/推进/收尾等固定句会全部走实时 TTS；当前形象 `tpl_warm_illustrated_woman`
只有 `zh_meet_m01` 的 13 条可用。

**换音色/形象的规则**：
1. 优先选矩阵里已经有缓存的 avatar×voice 组合；
2. 需要新组合时先跑 `deploy/agent/deploy.sh prebuild-cache --voice <voice> --avatar <avatar>`，
   再确认 `/api/host/cache-coverage?avatar=<avatar>` 的计数；
3. 编导台「节目设置」现在会在音色下拉下方提示“固定话术缓存：N 条”，N=0 时标红；
4. `POST /api/programme` 会拒绝不在 8002 库里的音色（`code=unknown_voice`，HTTP 400）；
   TTS 不可达时放行（fail-open），避免中断现场。

## 4. 审计与运维命令

```bash
# 只读审计：期望/实际/缺失/退役（最后一行是 JSON）
/root/kunyu-app/venv/bin/python scripts/seed_voices_8002.py --dry-run --json

# 容器重建后补齐缺失音色（不覆盖已存在的）
cd /root/kunyu-app && ./deploy/agent/deploy.sh seed-voices

# 一键 verify 现在包含 voice_library 审计
./deploy/agent/deploy.sh verify

# 编导台正在用的缓存覆盖
curl -ksS 'https://127.0.0.1:8010/api/host/cache-coverage?avatar=tpl_warm_illustrated_woman'

# 删除一个音色前先备份 speaker 文件
docker cp prod-tts:/root/.cache/vllm-omni/speakers/<file>.safetensors /root/kunyu-backups/tts-voices-20261209/
curl -X DELETE http://127.0.0.1:8002/v1/audio/voices/<name>
```

## 5. 本次证据

- 删除 `ref1` 前备份：`zh_female_ref1_...safetensors` sha256 `1650ae3d…f630`；
  `yanwh` 备份 sha256 `59f62cf8…f040`。
- 还原的 `yanwh` WAV sha256 `d5bd747c…7f4f`，格式 `RIFF PCM 16-bit mono 48000 Hz`。
- 还原方法：speaker 文件的 `audio` 张量（float32，48kHz）乘 32767 取整转 int16 PCM，
  写标准 WAV 头；`metadata` 同时提供 `ref_text` / `consent` / `speaker_description`。
- 往返验证：用还原 WAV 注册临时音色 `zz_seedcheck_yanwh`（`success:true`，file_size 466606），
  随后 `DELETE` 成功，库计数回到 16。
- 删除后：`/v1/audio/voices` 16 个；容器 `speakers/` 16 个文件；
  `seed_voices_8002.py --dry-run --json` → `expected 16 / present 16 / missing 0 / status ok`。
