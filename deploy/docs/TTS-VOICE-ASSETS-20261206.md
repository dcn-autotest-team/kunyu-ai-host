# 用户克隆音色资产：存储、备份与恢复（2026-12-06）

> 结论：用户克隆音色**不在应用数据库**，而是 `prod-tts` 容器内的
> `~/.cache/vllm-omni/speakers/*.safetensors`。容器 `restart` 会扫描恢复；
> 容器**删除/重建**会丢。本文记录现状、备份/恢复脚本和后续产品化方向。

## 1. 实际存储位置

| 数据 | 位置 | 持久性 |
|---|---|---|
| 用户克隆（`lele`、`yanwh`） | `prod-tts` 容器 `/root/.cache/vllm-omni/speakers/<name>_<consent>_<timestamp>.safetensors` | 容器重启保留；删除重建丢失 |
| 种子/精选音色 | 宿主机 `data/voice-seeds/` + `scripts/seed_voices_8002.py` | 持久，容器重建后可重灌 |
| 应用 `data/admin.db` | 只有 `avatars` 表 | **没有音色表** |
| 合成结果音频 | 不落服务端；浏览器返回 blob | 用户下载才保存 |
| 参考音频原始文件 | 不单独保存；解码后 PCM 写进 safetensors 的 `audio` tensor | 随 safetensors |

`lele` 的 safetensors 实测：

```text
audio: 436,800 float32 @ 48kHz = 9.1 秒
metadata: name=lele, consent=consent_v1_..., ref_text="大家，欢迎参今。",
          file_size=873644, original_filename=recording_20261206_143527-clone.wav
```

9.1 秒音频只配 8 个字的参考文本，属于“文本明显偏短”。这是异常长/短输出的
高风险输入；新流程会在创建前用“验收试听 + 时长/ASR 校验”拦住。

## 2. 备份 / 恢复

脚本：

- `scripts/backup_tts_speakers.sh`
  - 只读 `docker cp`，写 `/root/kunyu-backups/tts-speakers/<timestamp>/`
  - 生成 `SHA256SUMS`、`manifest.json`、`latest` 软链
  - 保留最近 10 份；跳过明显截断的小文件
- `scripts/restore_tts_speakers.sh`
  - 默认 dry-run；`--yes` 才执行
  - 拷回容器 → `pkill "[v]llm serve"` → `/root/prod/start_all.sh` → 等 `/health`
  - **会停 TTS，禁止在会议进行中执行**

```bash
# 备份
bash /root/kunyu-app/scripts/backup_tts_speakers.sh

# 看要恢复什么（不执行）
bash /root/kunyu-app/scripts/restore_tts_speakers.sh

# 维护窗口恢复
bash /root/kunyu-app/scripts/restore_tts_speakers.sh --yes
```

定时备份（可选，已提供 unit 文件）：

```bash
sudo cp /root/kunyu-app/deploy/systemd/kunyu-tts-speakers-backup.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now kunyu-tts-speakers-backup.timer
systemctl list-timers kunyu-tts-speakers-backup.timer
```

备份不能替代产品级持久化：定时器有最长 10 分钟的窗口；容器重建后仍需人工
恢复。更彻底的做法是把 `/root/.cache/vllm-omni/speakers` 做成宿主机 bind
mount（需要重建 `prod-tts`，必须单独安排停机窗口），或由应用侧维护
`data/voice-library/` + registry 作为真身、TTS 只做可替换缓存。

## 3. 产品化建议

1. **输入门禁**：参考音频 1–10 秒（推荐 3–5 秒）、单人、参考文本逐字一致；
   文本/时长不匹配禁止创建。
2. **发布门禁**：创建前用 `ref_audio` data URL 做一次验收试听；检查输出时长与
   目标文本长度，并用 SenseVoice 做内容回听；异常不进入共享音色库。
3. **持久化**：用户音色是资产，不应只存在容器可写层；至少 host bind mount +
   备份，长期用 app-owned registry（原始 WAV + metadata + embedding + consent）。
4. **存量审计**：`lele` 已被管理页标记为“样本/文本待核”；建议删除后重录
   3–5 秒、按原文填写参考文本，不要继续用于会议。
5. **队列保护**：会议进行中管理页暂停试听/合成；管理端与会议端共用 8002 单
   实例 vLLM，管理请求不应把会议 TTS 挤到 15 秒超时。

## 4. 当前手工备份

2026-12-06 已手工备份一份：

```text
/root/kunyu-backups/tts-speakers-20261206/   (约 10MB)
```

这是临时兜底；正式使用上面的脚本和定时器。
