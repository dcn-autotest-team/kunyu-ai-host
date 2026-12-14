# 会前预检：资料索引门禁（#159）

## 问题

`/api/show/preflight` 自 #179 起已经把资料问答作为一条 `kb` 检查下发，编导台
也会按 `indexWarning()`（`web/console-next.html`）把 `missing / empty / failed /
stale / building / changed / unbound / unverified` 标红；但 **`data.status` 只在
critical 项（stage/avatar）上计算**，KB 未建时整体仍可能返回 `GO`。值班人只看
那个 GO/NO-GO 徽标，于是会中「资料问答」静默降级成“资料里没有提到”。

本提交不改 `server/*.py`（属 Lane A 文件锁），而是把**同一份检查**按编导台已
有的阻断规则合并成最终结论，并接进开场预检：

- `scripts/preflight_kb.py`：只读 CLI。`--url` 读 `/api/show/preflight` 后重算
  `GO/NO-GO`；`--meeting-id` 离线读 `meetings.db`（`LocalPackProvider.probe_status`，
  不会建库、不导入旧索引），打印 `PASS/FAIL`。
- `scripts/preflight.ps1`：新增 `-KbMeetingId`，应用已启动时用
  `/api/kb/status` 判 `ready && chunk_count>0`，未指定或未就绪直接 FAIL。
- `tests/test_preflight_kb.py`：钉住阻断集合、状态映射矩阵、离线/HTTP 两种
  CLI 路径与退出码。

阻断集合与 `web/console-next.html` 完全一致：只有 `unselected / disabled /
private` 不阻断（没选资料、关闭 KB、未授权），其余一律 NO-GO。这是 fail-closed：
预检漏报的代价（整场问答不可用）远高于误报。

## 复现与验收（实测）

改动前（150，2026-12-14 05:3x UTC，只读）：

```bash
curl -sk 'https://127.0.0.1:8010/api/kb/status?meeting_id=sample-conference-20261205'
# {"ready": false, "building": false, "docs": [], "chunk_count": 0,
#  "brief_ready": false, "error": "没有可解析的资料；请检查文件格式或填写资料卡"}
curl -sk 'https://127.0.0.1:8010/api/show/preflight'
# checks = stage / avatar / frame / lease / audio / captions / meeting / kb
# kb.state = failed / missing（行里有），但 data.status 仍只由 stage/avatar 决定
```

改动后（本机，`MEETING_DB` 指向同一个库的只读副本）：

```bash
python3 -I scripts/preflight_kb.py --meeting-id sample-conference-20261205 --json
# {"mode":"local","kb":{"id":"kb","state":"failed","ok":false,...},
#  "blocking":true,"ok":false} → 退出码 2
python3 -I scripts/preflight_kb.py --url https://127.0.0.1:8010 --json
# 服务端 status=GO、kb.state=failed 时 → "status":"NO-GO"，退出码 2
```

Python 侧回归：

```
python -m unittest tests.test_preflight_kb        # 13 passed
```

`tests/test_show_kb_preflight.py` 仍全绿（本提交没改 server）：它断言
`unselected/unbound` 时服务端 `status=GO` 不变；本 CLI 在“索引不可用”
（missing/empty/failed/stale/building/unverified…）时一律阻断，与编导台
`indexWarning()` 标红的集合一致。

## 150 上的验证（只读）

```bash
# 1) 现状：同一个 meeting_id 的索引状态 + 现有预检
curl -sk 'https://127.0.0.1:8010/api/kb/status?meeting_id=geti-meeting-id'
curl -sk 'https://127.0.0.1:8010/api/show/preflight?pack=<pack>'

# 2) 合并门禁（需要控制台 token 才能读到 pack 私有信息）
KUNYU_CONTROL_TOKEN=... python3 -I /root/kunyu-app/scripts/preflight_kb.py \
  --url https://127.0.0.1:8010 --pack <pack> --json
# 期望：kb.state=missing/empty 时 "status":"NO-GO"，退出码 2

# 3) 离线（应用未启动/维护窗口）
python3 -I /root/kunyu-app/scripts/preflight_kb.py --meeting-id <meeting_id> --json
```

Windows 侧开场预检：

```powershell
scripts/preflight.ps1 -KbMeetingId <meeting_id>
# 应用已启动且索引未建时： [FAIL] 资料索引 ... ready=False chunks=0 → exit 1
```

## 需要协调（server 一行，属 Lane A）

`/api/show/preflight` 自己的 `status` 仍不含 kb 项。建议在
`server/show_routes.py::show_preflight_get` 追加后重算：

```python
data["checks"].append(index_check(status))
kb = next(c for c in data["checks"] if c["id"] == "kb")
if kb["state"] not in ("unselected", "disabled", "private"):
    data["status"] = "GO" if all(c["ok"] for c in data["checks"]
                                if c["critical"] or c["id"] == "kb") else "NO-GO"
```

并同步 `tests/test_show_kb_preflight.py` 里对 `missing/empty/failed/stale/building`
的 status 断言。Lane A 合入后，本 CLI 的 `--url` 模式与服务端结论一致，无需再改。

## 风险与回滚

- 行为变化：`preflight.ps1` 在应用已启动但未指定 `-KbMeetingId` 时 FAIL——这是有
  意的（不能静默）。不想阻断的调用方显式设 `-KbMeetingId` 或先关 KB
  （`KB_ENABLED=0` 时状态为 `disabled`，不阻断）。
- 只读：CLI 不建索引、不触发 rebuild/warm，不写 `meetings.db`；HTTP 模式只发 GET。
- 12/28 演示可用性：默认配置下 KB 已建（`mainconf-20261205` ready），行为不变；
  未建时才从“静默 GO”变成“显式 NO-GO”。
- 回滚：`git revert` 本提交即可；无数据/服务变更。
