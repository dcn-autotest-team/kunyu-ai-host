# 固定台词缓存：状态可见性与手动预热（#346）

固定台词缓存按 `avatar + voice` 预生成（key 见 `avatars/fixed_cache_store.py`）。
换音色后旧 clip 全部 miss，固定台词逐条现场合成，首声多等 1–3 秒；此前只有
命令行 `deploy/agent/deploy.sh prebuild-cache` 能重建，页面上既看不到状态也没有入口。

本改动只增加**后端可见性与手动触发**，不改缓存格式、不动 8002 引擎：

- `avatars/fixed_cache_admin.py`：状态读取 + 进程内预热任务表 + warn-once 集合；
- `avatars/fixed_cache_prebuild.py`：`prebuild(..., progress_fn=...)` 每条处理完回调一次（可选参数，CLI 行为不变）；
- `server/fixed_cache_routes.py`：独立路由模块（`/api/show/fixed-cache*`），在 `server/routes.py` 注册；
- `avatars/fixed_cache_player.py` / `avatars/remote_m150_avatar.py`：缺缓存告警改走同一 warn-once。

## 接口

### `GET /api/show/fixed-cache[?avatar=&voice=]`

不传参数时取当前服务：`opt.avatar_id` + 节目音色（`/api/programme` 的 voice，回退 `opt.REF_FILE`）。

响应 `200`：

```json
{
  "code": 0,
  "data": {
    "avatar": "tpl_warm_studio_woman",
    "voice": "zh_spark_yanglan",
    "kinds": ["opening", "closing"],
    "cache_dir": "meeting_host/cache",
    "expected": 13,
    "prepared": 0,
    "missing": 13,
    "missing_lines": [{"kind": "opening", "text": "..."}],
    "missing_truncated": false,
    "state": "empty",
    "first_sound_slow": true,
    "voices": {"zh_meet_m01": 13},
    "running": false,
    "job": null,
    "last_error": null,
    "updated_at": 1765000000.0
  }
}
```

`state`：

| 值 | 含义 |
| --- | --- |
| `no_source` | 该形象在缓存里没有任何文本可复制（`expected == 0`），谈不上预热 |
| `empty` | 有源文本，目标音色 0 条 → 固定台词全部现场合成（首声慢 1–3 秒） |
| `partial` | 0 < prepared < expected |
| `ready` | prepared == expected，固定台词全部命中 |

`job` 是最近一次预热任务（`state=running|done|failed`、`task_id`、`phase`（如
`synthesizing 3/13`）、`built/skipped/failed`、`error`、`aborted`、`failures`、起止时间）。
进程重启后 `job` 丢失，但 `prepared/expected/missing` 始终从磁盘重新计算。

错误：

- `400 invalid_avatar`：avatar 缺失、过长或含路径/非法字符；
- `400 invalid_voice`：空音色、占位音色（`vivian`/`default` 等）或超过 2–64 字符；
- `401 unauthorized`：配置 `KUNYU_CONTROL_TOKEN`/`EVENT_CONTROL_TOKEN` 后缺令牌
  （全站中间件既有语义是 401，不是 403）；
- `503 unavailable`：只读扫描本身失败。

### `POST /api/show/fixed-cache/prewarm`

Body：`{"avatar"?: str, "voice"?: str, "force"?: bool}`（缺省同 GET 的当前组合）。

- `202`：任务已接受或已在跑，`data` 为任务快照；运行中重复触发返回同一
  `task_id` 且 `already_running: true`，不会起第二个任务；
- `409 no_source`：该形象没有可复制的固定台词文本（缓存里一个 clip 都没有）；
- `400`：参数非法（同 GET）；
- `401`：未授权。

预热在后台线程执行 `avatars.fixed_cache_prebuild.prebuild`：先读缓存里该形象的
全部固定台词文本（`--from cache` 语义），逐条走现有 TTS 客户端（当前配置的
`TTS_SERVER`/8010 代理）+ `/render`，写入既有 ClipStore。批量开始前与每条之前
都做会议空闲检查（进程内读 `host.runner`），会议中会拒绝并写入 `last_error`。
请求立即返回，不阻塞保存节目单或正在进行的会议；也不在换音色时自动触发。

## 存储 / 回滚

- **不新增状态文件**：任务表与 warn-once 集合只在内存；缓存仍写既有
  `meeting_host/cache/clips/<avatar>/<key>/`，无迁移。
- 老数据照旧读取；没有 `HOST_FIXED_CACHE_DIR` 时仍用 `meeting_host/cache`。
- 回滚：revert 本 PR 提交即可；预热写出的新音色 clip 可直接删除对应
  `clips/<avatar>/<voice 对应 key>` 目录，或用既有 `fixed_cache_store.prune` 清理。
- 失败不静默空表：单条失败进 `job.failures` 与 `last_error`；连续失败达到
  `max_failures` 时批次中止并把 `aborted` 原因一起写进状态。

## 首声延迟：能测/不能测

- **不能在本机验证真实首声**：本机没有 8002 TTS 与 18830 渲染；预热的 stub
  测试只证明状态判定、任务编排、幂等、降噪与不阻塞，不产生真实合成耗时。
- 本机可测的只有「缓存命中时读取固定台词」的本地成本（`ClipStore.lookup` +
  `read_audio` + 首帧 decode）；该数字依赖素材分辨率，不能当首声延迟。
- 150 上用既有 trace（`meeting_host/traces/*.jsonl`）前后打点：

```bash
ssh kuntai 'cd /root/kunyu-app && venv/bin/python - <<'"'"'PY'"'"'
import glob, json, statistics
events = {}
for path in glob.glob("meeting_host/traces/*.jsonl"):
    for line in open(path, encoding="utf-8"):
        try:
            e = json.loads(line)
        except Exception:
            continue
        if e.get("trace_id"):
            events.setdefault(e["trace_id"], {})[e.get("name")] = e.get("t")
hit, miss = [], []
for bucket in events.values():
    queued = bucket.get("host_line_queued")
    first_video = bucket.get("render_first_video")
    if queued is None or first_video is None:
        continue
    (miss if bucket.get("tts_first_sound") is not None else hit).append(
        first_video - queued)
def median(xs):
    return round(statistics.median(xs) * 1000, 1) if xs else None
print("cache_hit  first_frame_ms n=%d median=%s" % (len(hit), median(hit)))
print("cache_miss first_frame_ms n=%d median=%s" % (len(miss), median(miss)))
PY'
```

先跑一次（当前换音色后应为 miss 组），执行 `prebuild-cache`/页面一键预热后再跑一次，
对比 `cache_miss` 组消失、`cache_hit` 组的中位首帧时间。

## 页面接入清单（本 PR 不改 `web/`）

- `web/console-next.html:1302-1340` `mountHostVoice()`：在 `hint` 下方加一行状态
  ——GET `/api/show/fixed-cache?avatar=<当前形象>&voice=<下拉音色>`，按
  `data.state` 渲染「已预热 {prepared}/{expected} 条」/「未预热，首声约慢 1–3 秒」；
  `data.running` 时显示「预热中 {job.phase}」；`data.last_error` 显示「上次失败：…，可重试」。
- 同文件 `mountHostVoice()` 返回对象旁加「预热固定台词」按钮：POST
  `/api/show/fixed-cache/prewarm`，`202` 后轮询 GET（建议 2s）直到 `job.state` 非
  `running`；`409 no_source` 提示“该形象没有可复制的固定台词文本”。
- `web/console-next.html:3190-3215`（应用形象/音色的确认回调）：音色变更成功后
  刷新上述状态，**不自动触发预热**（避免会议中抢 TTS）。
- `web/host.html:2482-2505` `loadProgrammeVoice()`：可选，在音色旁边追加同一条
  「未预热」提示；无按钮（主持页只读）。
- 需要的字段名：`avatar, voice, prepared, expected, missing, state, first_sound_slow,
  running, job.task_id, job.state, job.phase, job.error, last_error`。
