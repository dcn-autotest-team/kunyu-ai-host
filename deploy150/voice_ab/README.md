# 音色 A/B 样本构建

页面：`https://192.168.41.150:8010/voice_ab.html`

样本目录：`/root/kunyu-app/data/voice_ab/`（运行时数据，不进 git/sync）
页面路由：`GET /api/tts/ab`、`GET /api/tts/ab/{name}`（只服务 manifest 登记的文件）

## 生成生产默认 vs 男声对照

```bash
/root/kunyu-app/venv/bin/python \
  /root/kunyu-app/deploy150/voice_ab/build_voice_ab.py
```

默认 A = `config.yaml` 的 `REF_FILE`（当前生产默认音色，现为 `zh_meet_f03`），
默认 B = `zh_meet_m02`（会议男声，沉稳）。也可以显式指定：

```bash
/root/kunyu-app/venv/bin/python \
  /root/kunyu-app/deploy150/voice_ab/build_voice_ab.py \
  --voice-a zh_meet_f03 --voice-b zh_meet_f04
```

## 用你自己的克隆音色做 A/B

先确保克隆音色已经在 8002 音色库里（管理工作台 → TTS 语音 → 上传克隆），然后：

```bash
/root/kunyu-app/venv/bin/python \
  /root/kunyu-app/deploy150/voice_ab/build_voice_ab.py \
  --voice-b <你的克隆音色名>
# --voice-a 不填时自动用 config.yaml 的 REF_FILE
```

刷新 `/voice_ab.html` 即可；页面默认隐藏音色名，点右上角「显示音色名」再揭示。

## 注意

- 脚本固定 6 句主持常用话术，参数 WAV / 语速 1.0 / 语言 Chinese / Base。
- 生成前先确认 8002 健康：`curl -sS http://127.0.0.1:8002/health`。
- 如果 8002 挂掉，脚本会报 HTTP 错误且不会写新 manifest；旧样本保留。
- 想换格式/语速/语言：`--format mp3 --speed 1.2 --language Auto`。
