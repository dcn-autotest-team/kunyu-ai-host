# 音色 A/B 样本刷新 API（#446）

页面 `/voice_ab.html` 的「生成样本」已接线到本接口（#446）：点击后 POST，收到 202 就按
1 秒轮询，完成后用 `result.manifest` 刷新页面样本（#372 的浏览器本地合成已移除）。
本接口把同一对音色的样本落成 `GET /api/tts/ab` 读的 manifest + wav，刷新页面后仍可用，
`generated_at` 是本次生成时间。

- 实现：`server/tts_ab_routes.py`（`server/routes.py` 只做注册）
- 合成：现有 8002 `POST /v1/audio/speech`（`WAV / 语速 1.0 / Chinese / Base`），
  与 `deploy150/voice_ab/build_voice_ab.py` 同一组参数；不改 8002 容器/镜像/引擎文件
- 鉴权：`server/auth_middleware.py` 的控制面中间件。配置 `KUNYU_CONTROL_TOKEN` 后与
  其它 `/api/*` 一样要求令牌；**未配置令牌保持现状**（内网演示不新增限制）

## 请求

```http
POST /api/tts/ab/refresh
Content-Type: application/json
X-Control-Token: <配置了令牌时必带>

{
  "voice_a": "zh_meet_m01",
  "voice_b": "zh_fleurs_f02",
  "sentences": ["第一句。", "第二句。"]
}
```

- `voice_a` / `voice_b`：必填，必须在 8002 `GET /v1/audio/voices`（含
  `uploaded_voices`）的当前集合内；`voice_a == voice_b` 回 400（同一音色无可比性，
  页面本身也拦）。
- `sentences`：可选字符串数组，**≤6 句、每句 ≤200 字**（去掉首尾空白后计）。
  省略时沿用现有 manifest 的句子（自定义文本不丢），没有 manifest 就用固定六句
  （与页面 `DEFAULT_SENTENCES` 同文本）。

## 响应

`POST` 与轮询返回同一信封（`Cache-Control: no-store`）：

```json
{
  "code": 0,
  "data": {
    "task_id": "0f9c…",
    "status": "completed",
    "elapsed_ms": 2140,
    "result": {
      "voice_a": "zh_meet_m01",
      "voice_b": "zh_fleurs_f02",
      "generated_at": "2026-12-15 17:02:11",
      "manifest": { "…" }
    }
  }
}
```

- **同步优先**：合成+落盘 ≤ `TTS_AB_REFRESH_SYNC_SECONDS`（默认 3 秒）→ **200**，
  上面的 `status=completed`。
- 超时 → **202**，`status="running"`、`result=null`，用 `task_id` 轮询：
  `GET /api/tts/ab/refresh/{task_id}`（未完成时 200 + `status="running"`，完成后
  200 + `status="completed"`）。
- `result` 在同步 200 与轮询完成两条路径**字段名/类型/嵌套完全一致**，页面只解析一次。
  `elapsed_ms` 在 `result` 外层，不进结果对象。
- `result.manifest` 与 `GET /api/tts/ab` 的 `data` **逐字段相同**，也是落盘的
  `<VOICE_AB_DIR>/manifest.json`：`generated_at`（本地时间字符串）、
  `config`（`format/speed/language/task_type`）、`voices`（`A/B`）、
  `sentences[]`（`id/label/text/files{A,B}/durations{A,B}`）。音频经
  `GET /api/tts/ab/{file}` 读取。
- 任务失败（8002 500/不可达等）→ 502 `{"code": "tts_error", "message": …, "task_id": …}`；
  轮询同一任务得到同一错误；旧样本不受影响。

### 校验错误（400）

错误体带**稳定 code + 字段名**，且不触发任何合成：

| code | field | 触发 |
|---|---|---|
| `invalid_json` | — | 请求体不是 JSON 对象 |
| `invalid_voice` | `voice_a` / `voice_b` | 非字符串、空、占位值（如 `default`）、长度非法 |
| `unknown_voice` | `voice_a` / `voice_b` | 不在当前音色库（已退役/未注册）；`data.voices` 给当前集合 |
| `same_voice` | `voice_b` | 两个音色相同 |
| `invalid_sentences` | `sentences` / `sentences[i]` | 非字符串数组、空数组、元素非字符串或为空 |
| `too_many_sentences` | `sentences` | 超过 6 句 |
| `sentence_too_long` | `sentences[i]` | 某句超过 200 字 |
| `voice_library_unavailable` | — | 8002 音色库不可达（503，不臆测音色有效性） |

其它：轮询未知/过期任务 404 `not_found`；未配令牌时鉴权中间件不生效，配了令牌但
缺令牌 → 401 `unauthorized`。

## 并发与落盘

- 同一 `voice_a+voice_b` 对同时只跑一个任务：重复请求（含不同 `sentences`）合并到
  同一 `task_id`，以先到任务的句子为准；合成只跑一次。
- 任务表在进程内（`app[REFRESH_SERVICE]`），完成项保留 10 分钟供轮询；不落额外状态文件。
- 音频按内容寻址命名（`<id>-<A|B>-<sha256[:12]>.wav`），先写同目录临时子目录，
  全部合成成功后才搬进样本目录；manifest 用同目录 `mkstemp` + `os.replace` 原子替换
  并 `0600`。任一步失败：新文件撤回、旧 manifest 与旧音频一字不动。
- manifest 是单文件，多个不同音色对并发提交时按进程内提交锁顺序落盘（后写生效）。

## 手工验证

```bash
curl -k -sS -X POST https://<app>/api/tts/ab/refresh \
  -H 'Content-Type: application/json' \
  -d '{"voice_a":"zh_meet_m01","voice_b":"zh_fleurs_f02","sentences":["各位好。","散会。"]}'
# 202 时：
curl -k -sS https://<app>/api/tts/ab/refresh/<task_id>
# 页面读取路径：
curl -k -sS https://<app>/api/tts/ab
```

回归：`python -m unittest tests.test_tts_ab_refresh tests.test_voice_ab_refresh_page -v`（本机假 8002，免服务）。
