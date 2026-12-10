# 操作员机器：浏览器麦克风听会验收（2026-12-10）

> 状态：**物理麦克风待操作员执行**。150 无声卡（`/proc/asound/cards` 为空），助手侧只验证了 Chromium 假设备链路；2026-12-10 用户选择先跳过，代码与校验脚本已就绪，随时可按本页执行并回贴 PASS JSON。

150 本身没有声卡（`/proc/asound/cards` 为空），物理麦克风只能在**操作员机器**上用浏览器完成。
本页给出一次跑完的步骤和一键证据校验。

## 一、准备
- 操作员机器有声卡/麦克风，浏览器能访问 `https://192.168.41.150:8010`（自签证书需先信任）。
- 150 上 `kunyu-app`、`musetalk-render` 为 active；`/api/host/status` 返回 200。
- 当前没有其他会议在跑（`running=false`）。

## 二、操作步骤
1. 打开 `https://192.168.41.150:8010/host.html`。
2. 点「打开画面」，等到画面出现、`sessionid` 就绪。
3. 收音设置保持「麦克风」（`inputMode=mic`，页面默认）。
4. 点「开始听会」，浏览器弹麦克风授权时选“允许”。
5. 看页面电平表应随说话波动；对着麦克风说一句带唤醒词的问题，例如：
   `鲲语，请问联调验收定在什么时候？`
6. 观察：字幕/对话里出现转写 → 主持开口回应（本机也能听到数字人播报）。
7. 点「结束听会」，等 30–60 秒让收尾 TTS 播完、纪要落盘。

## 三、证据与判据
一键校验（在 150 或能访问 8010 的机器上）：

```bash
cd /root/kunyu-app
venv/bin/python scripts/check_meeting_evidence.py \
  --base https://192.168.41.150:8010 --json
```

判据（全部满足为 PASS，退出码 0）：
- `capture=browser`（不是 server/wav）
- `source_frames > 0`（浏览器经 `/api/host/audio` 真推了 PCM）
- 最新纪要「对话记录」≥ 1 条
- 纪要「主持人动作」含至少 1 条 `[answer]`
- 纪要「原始发言」≥ 1 条

把命令输出的 JSON 贴进验收记录即可；示例（假设备跑通时的输出）：

```json
{"status":"PASS","capture":"browser","source_frames":2261,
 "checks":[{"id":"capture_browser","ok":true},{"id":"audio_frames","ok":true},
           {"id":"transcript","ok":true},{"id":"host_answer","ok":true},
           {"id":"raw_turns","ok":true}]}
```

## 四、常见失败
- 电平不动、`source_frames=0`：麦克风权限被拒 / 选错设备 / 没点「开始听会」。
- 有电平但没转写：ASR 8001 不可达；`/api/host/status` 看 `asr_backend`、`asr_error`。
- 有转写但无 `[answer]`：问题里没喊「鲲语」或 ASR 没出 final；换一句更清楚的话再说一次。
- 结束很久没纪要：等收尾播报结束；`meeting_host/minutes/` 看最新 md。
