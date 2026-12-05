# 大会事件包 / 控制后端接入说明

本模块是**完全附加式**的：不修改 `host/`、`server/`、`web/` 下任何现有文件。
只需要在 `server/routes.py` 的 `setup_routes(app)` 里加一段注册代码，并在
现有静态目录之前挂一个可选的 `/event/` 前端目录。

## 1. 注册 API 路由

位置：`server/routes.py` 的 `setup_routes(app)` 内，建议放在
`setup_host_routes(app)` / `setup_kb_routes(app)` 之后、`app.router.add_static('/', ...)`
之前。原样加入：

```python
    # 注册大会事件包 / 控制 API（/api/event/*）
    try:
        from event_host.routes import setup_event_routes
        setup_event_routes(app)
    except Exception as e:
        logger.warning("[EVENT] failed to register event routes: %s", e)
```

`setup_event_routes` 只注册这些路由，不会启动 WebRTC、不会调用
`/offer`、`/api/host/start`、`/api/host/audio`、`/api/host/rebind`：

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/api/event/packs` | 事件包列表 |
| GET | `/api/event/pack?name=<id>` | 读取单个事件包 |
| POST | `/api/event/pack` | 保存事件包（body `{"pack":{...}}`） |
| POST | `/api/event/pack/duplicate` | 复制（body `{"from":"...","to":"..."}`） |
| DELETE | `/api/event/pack?name=<id>` | 删除（可选） |
| POST | `/api/event/pack/delete` | 删除的兼容写法（body `{"name":"<id>"}`，供 `event_host/web/editor.html` 使用） |
| GET | `/api/event/state?name=<id>` | 事件包 + 实时状态 |
| POST | `/api/event/control` | 控制动作 |
| GET | `/api/event/health` | 依赖健康检查 |

## 2. 静态目录 `/event/` 的挂载

如果 `event_host/web/` 存在（大屏/操作台前端），必须在**现有**
`app.router.add_static('/', path='web')` **之前**挂载，否则 `/` 会先匹配并吞掉
`/event/`：

```python
    # 必须放在 app.router.add_static('/', path='web') 之前
    app.router.add_static('/event/', path='event_host/web')
```

同样建议用 try/except 包住，目录不存在时不影响主应用：

```python
    try:
        app.router.add_static('/event/', path='event_host/web')
    except Exception as e:
        logger.warning("[EVENT] failed to mount event web: %s", e)
```

注意：`add_static` 的注册顺序在 aiohttp 里是“先注册先匹配”，这条一定要写在
现有 `add_static('/')` 上面。挂载后操作台/编辑器地址为
`https://<host>:8010/event/console.html` 与 `/event/editor.html`。

## 3. 数据目录与样例

- 默认目录：`meeting_host/events`（环境变量 `EVENT_PACK_DIR` 覆盖）。
  `meeting_host/` 在 150 的 `scripts/sync-150.sh` 同步时被排除，适合现场长期编辑。
- 文件名固定 `<id>.json`；保存前校验，临时文件 + `os.replace` 原子写。
- 目录为空且首次 `GET /api/event/packs` 时：
  1. 若 `event_host/packs/sample_conference.json` 存在，复制一份；
  2. 否则写入内联的最小默认包（`sample-conference`）。
- `duplicate` 目标已存在会返回 400（不覆盖现有包）；`POST /api/event/pack`
  保存同名包是覆盖（现场改台本用）。

## 4. 可选鉴权

写接口（保存、复制、删除、control）在环境变量 `EVENT_CONTROL_TOKEN` **非空**时
要求请求头 `X-Event-Token` 与之完全匹配，否则 401。未设置时保持内网无鉴权，
与现有 `/api/host/*` 一致。读接口（列表、读取、state、health）不鉴权。

```bash
export EVENT_CONTROL_TOKEN='...'
curl -k -H 'X-Event-Token: ...' -H 'Content-Type: application/json' \
  -d '{"action":"advance"}' https://127.0.0.1:8010/api/event/control
```

## 5. 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `EVENT_PACK_DIR` | `meeting_host/events` | 事件包目录，自动创建 |
| `EVENT_CONTROL_TOKEN` | 空 | 非空时启用写接口鉴权 |
| `EVENT_HEALTH_HOST` | `https://127.0.0.1:8010/api/host/status` | 主持状态（自签证书 ssl=False） |
| `EVENT_HEALTH_RENDER` | `http://127.0.0.1:18830/health` | 渲染服务 |
| `EVENT_HEALTH_TTS` | `http://127.0.0.1:8002/health` | TTS |
| `EVENT_HEALTH_ASR` | `http://127.0.0.1:18800/healthz` | ASR |
| `EVENT_HEALTH_LLM` | `http://127.0.0.1:18010/v1/models` | LLM |

健康检查总超时 2 秒/项，任何异常只记 `ok=false`，接口不会 500。除上表变量，
也接受 `EVENT_HEALTH_HOST_STATUS`、`EVENT_HEALTH_RENDER_HEALTH`、
`EVENT_HEALTH_TTS_HEALTH`、`EVENT_HEALTH_ASR_HEALTH`、`EVENT_HEALTH_LLM_MODELS`
这些细粒度别名。

## 6. 控制动作

统一返回 `{"code":0,"data":{"action":"...","degraded":false,"live":{...}}}`；
失败返回 400 `{"code":"invalid","message":"..."}`。除 `status` 外，全部要求
`runner.brain` 存在且 `state` 为 `discussing` / `closing`，否则
`host is not running`。

| action | 行为 |
| --- | --- |
| `status` | 只返回实时状态（不要求会议进行中） |
| `advance` | `brain.advance(reason="manual")` |
| `back` | `brain.jump_to(current-1, speak=True)`，无方法则 `unsupported` |
| `jump` | body `index`（0-based），`brain.jump_to(index, speak=True)` |
| `skip` | `brain.skip_current()` |
| `mute` | 优先 `brain.mute()`；没有则降级：`interrupt()` + 清空 `_say_queue`，`degraded=true` |
| `unmute` | `brain.unmute()` |
| `standby` / `resume_standby` | `brain.set_standby(True/False)` |
| `time_check` | `brain.time_check()` |
| `speak_script` | body `index` 或 `text`；取 `pack.agenda[index].script` 或 text，`brain.speak(..., kind="manual", interrupt=True, force=True)`；`speak` 不支持 `force` 时自动降级为不带 force |
| `apply_pack` | body `pack`（完整事件包）或 `name`；`brain.set_event(pack)`（无则跳过）+ `brain.update_agenda(pack["agenda"])`，`degraded` 标出被跳过的步骤 |
| `close` | `brain.close_meeting(wait=False)`，二次确认由前端负责 |

`mute` 降级只会停当前句/清待播队列，**自动回答仍可能再开口**；要真正静音需要
在核心 brain 里扩展 `mute()/unmute()`。`back/jump/skip/standby` 同样依赖核心
是否提供对应方法，后端不会偷偷改私有字段。

`speak_script(index)` 与 `apply_pack` 需要事件包时，支持 body `name`、
body `pack`（字符串 id，`console.html` 的写法）或 body `pack`（完整事件包对象）。

## 7. 事件包约定补充

- 根级可选 `start_at_index`（整数，0-based，表示从第几项开始主持）：
  校验不拒绝、保存/读取原样保留，`GET /api/event/state` 的 `data.pack` 原样带回。
- `operator` 里可选 `allow_voice_close`（默认 `true`）：不做强校验，原样保留。
- 未知字段一律保留，方便后续扩展；只强校验 schema/id/title/agenda 及每项的
  title、minutes(1-240)、status(pending/active/done/skipped)。
- `pack.agenda` 与 `live.agenda` 不一致时以 `live.agenda` 的当前项/状态为准，
  由前端自行合并。

## 8. 验收

```bash
curl -k -sS https://127.0.0.1:8010/api/event/packs
curl -k -sS 'https://127.0.0.1:8010/api/event/state?name=sample-conference'
curl -k -sS -H 'Content-Type: application/json' \
  -d '{"action":"advance"}' https://127.0.0.1:8010/api/event/control
curl -k -sS https://127.0.0.1:8010/api/event/health
```
