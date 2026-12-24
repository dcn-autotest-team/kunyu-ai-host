# WS 来源判据（#428 / #900）

入口（#900 起统一）：`/api/show/ws?role=stage|operator|viewer|display`、
`/api/show/monitor`、`/api/show/audio`、`/api/show/frame/ws`、
`/api/control/ws?role=stage`。控制面令牌（`KUNYU_CONTROL_TOKEN` /
`EVENT_CONTROL_TOKEN`）的校验顺序不变；下面是**来源**这一层。

| 请求 | 结果 |
|---|---|
| `Origin` 与请求同源（内网直连） | 101 |
| `Origin` = 公网地址 + 回环 peer + 匹配的 `X-Forwarded-Host`（`/kunyu` 中继） | 101 |
| `Origin` 跨源 / `null` / 受信代理不匹配 | 101 握手后 `close(4403, "origin rejected")` |
| 无 `Origin` + `X-Kunyu-Stage: 1` | 101（脚本/运维客户端） |
| 无 `Origin`，或该头重复 / 逗号拼接 / 空串 / 其它值 | 4403 |
| `Origin` 非法 + `X-Kunyu-Stage: 1` | 4403（Origin 优先，声明头不能覆盖） |

- 声明头必须**恰好一条**且值恰为 `1`；`1,1`、两条同名头、`0`、`true` 均不采信。
- 配了控制面令牌时沿用 #285 原逻辑：来源判据不执行（跨源令牌控制放行）。本次不动令牌/受信
  分支，因此上面的判据只在**未配令牌**的部署上生效。
- `role=viewer|display` 与监看/音频/帧流/旧控制通道同样使用本判据（#900），不能仅凭角色放行。
- 脚本示例：`websocat -H='X-Kunyu-Stage: 1' ws://127.0.0.1:8010/api/show/ws?role=stage`
  （配了令牌再追加 `&token=<KUNYU_CONTROL_TOKEN>`）。

实现：`server/show_routes.py::_same_origin` / `_origin_required` + `server/stage_client_header.py`；
`show_audio.py` / `frame_ws.py` / `control_routes.py` 复用同一判据。判据单测
`tests/test_stage_ws_no_origin_428.py`、全通道回归 `tests/test_ws_origin_guard_900.py`，
纯头解析进静态门 `tests/test_stage_client_header_static.py`。
