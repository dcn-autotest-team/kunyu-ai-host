# 上线前代码 delta 评审（20f28af..HEAD + 工作区）

- 评审对象：`git diff 20f28af..HEAD`（HEAD `9712c9b7d1c3828a7461b9152889948f52ca5dc4`）+ 74 个未提交改动/新文件。
- 环境：150 `/root/kunyu-app`；`kunyu-app.service` active，`ActiveEnterTimestamp=2026-12-05 15:11:28 UTC`，`NRestarts=0`。
- 重要事实：`VERSION=4b5b73afe762185611ee4ea890cef7710b84c948-150-merge-20261205`，与 git HEAD `9712c9b` **不一致**；`git status` 有 74 项 dirty（运行代码、声纹、speech-first、avatar/action、audit gate）。**现网运行的是未提交工作树代码**。评审期间仅做只读 curl/测试，未重启、未停服务、未开第二 host 会话。当前有 live 会话在跑（`status.running=true`）。

## 结论（先看这里）

1. **作为“受管变更”今晚合并/同步/正式上线：阻断。** 不是因为新代码会崩，而是 §8 五道门禁未闭环：最新 `--components` gate `20261205_151825` 仍 **FAIL**（TTS prebuffer p50 4.7588s vs 4.7187、max_chunk_gap p90 3.0188s vs 2.7050；LLM TTFT p50 0.2264s vs 0.1911）；换默认音色后 E2E-A/B 只在 13:29/13:34（换音色前）通过，当前 cache 32/32 是 `zh_female_ref1`、config 是 `zh_meet_f03`，E2E-A 全缓存会 miss；源码未回填 git、VERSION 不一致。按 AGENTS §8“任何一项 FAIL 不得提交/同步/上线”。
2. **当前 150 运行：可带病运行（已运行、无崩溃级问题）**，但有两个真实 P1 已知缺陷：声纹标签跨会议错标、speech_text 对含 `< > ~ # C++ C#` 的正常答案保真度下降。
3. **不建议整体回退。** 新功能单测/speech gate/E2E（换音色前）均过；建议定点修复 P1 + 补 P0 门禁后正式入仓。

## P0（上线/同步阻断，均为流程/部署完整性，不是运行时崩溃）

### P0-1 五道门禁未闭环，最新 components FAIL
- 证据：`tests/baseline/gates/20261205_151825.GATE.md`（Status FAIL；asr/render PASS；tts 2 FAIL；llm 1 FAIL）；`20261205_151745.GATE.md` 是 unit-only（`Components: none`）PASS，不能替代 components。
- 影响：无法证明新 delta 未拉低 TTS/LLM 生产指标；FAIL 也可能来自 live 会议抢占 NPU（AGENTS 要求此时“报告 blocker，不得用推算值”）。
- 修法：环境空闲、独占时用 qwen4 基线重跑 §8 五道门，产出 `tests/baseline/gates/<id>.GATE.md`（0 FAIL，SKIP 写原因）；TTS 两个 FAIL 先按 TODO-MASTER P0-2 定 voice/cache 基线与归因。

### P0-2 换音色后 cache/基线不一致，E2E-A 必 miss
- 证据：`config.yaml:21 REF_FILE: zh_meet_f03`；`meeting_host/cache/clips/a36/*/meta.json` 32 个全部 `voice: zh_female_ref1`，0 个 f03（本次实测统计）。E2E-A 缓存 key 含 voice。
- 影响：`--e2e --target-final-audio 0.5` 会 9/9 miss，无法达到“全缓存 0.5s”。
- 修法：二选一：按 f03 用 `avatars.fixed_cache_build` 重建 9 条 host 文本 cache 并签 base/voice change；或回滚 config 到 ref1（会议中禁止重启）。

### P0-3 源码/版本不可追溯，现网跑未提交代码
- 证据：`VERSION=4b5b73a...-150-merge-20261205` ≠ HEAD `9712c9b`；74 dirty；`host/speech_first.py`、`tts/speech_text.py`、`server/voiceprint_*`、`avatars/remote_m150_avatar.py` 等运行文件均未提交。
- 影响：下次 `scripts/sync-150.sh`（只取 git HEAD）会覆盖未提交运行代码；今天评审的代码与明天上线代码可能不是同一份。
- 修法：把 §8 列出的运行文件先 commit→push；150 只做 sync 覆盖；核对三处 commit 一致后再上线。

## P1（真实代码缺陷/风险，建议上线前修）

### P1-1 声纹说话人标签跨会议错标（meeting_key 永远为空）
- 位置：`host/brain.py:1967` `status()` **没有 `meeting_key` 字段**（`status` 只返回 sessionid/meeting_id）；`host/brain.py:634` `_state_payload` 读 `getattr(engine,"meeting_key")`，但 `MinutesEngine` 无该属性（真值在 `engine.store.meeting_key`，见 `host/minutes/store.py:326`）→ 永远 `""`；因此 `web/host.html:4776` `String(brain.meeting_key||'')` 永远空，`web/host.html:3999-4012` `vpLoadLabels` 只能按 `meeting_id` 拉标签，`server/voiceprint_store.py:196-208 / 288-302` 直接 `WHERE meeting_id=?` 返回**同一 client meeting_id 的所有历史 run**，`_vpTurnSpeakers` 又按 turn_id 匹配，而 turn_id 每场从 1 重置。
- 证据（本次 /tmp 实测，`/tmp/launch-delta/vp_xmeet.py`）：同一 `meeting_id=client-xyz` 建两场 run，昨天 run 的 turn_id=1 标成“张三”，今天按 meeting_id 拉取仍得到 `[('run_yesterday','1','张三')]`；今天 post 会解析到今天 run，但**读**已串场。新会议 turn 1 会显示昨天 turn 1 的说话人。
- 影响：纪要/转写显示错误说话人（隐私+正确性）；`meeting_id` 按 store 文档就是跨会议复用的。
- 修法：`brain.status()` 增 `meeting_key` 且取 `engine.store.meeting_key`；前端 `vpLoadLabels` 优先用 `meeting_key`，无 key 时不要只按 `meeting_id` 读全历史；`list_speaker_labels` 建议强制 meeting_key。

### P1-2 speech_text 误判正常文本，保真/语义下降
- 位置：`tts/speech_text.py:43 _MARKUP_ANY` 把单个 `< > ~ # * [ ] $ …` 当结构化；`needs_normalization` 命中后 `tts/base_tts.py:24 clean_tts_text` 直接走 `normalize_speech`；`_scrub_output`（`:422`）删 `~ < > #`，`_summarize_diagram` 对无标签的 `a->b` 返回 FALLBACK。
- 证据（本次实测 `tts.base_tts.clean_tts_text`）：
  - `覆盖率>90%，延迟<200ms。` → `覆盖率 90%，延迟 200ms。`（比较关系被删，语义变了）
  - `价格区间 1000~2000 元。` → `价格区间 10002000 元。`（数字被合并）
  - `C++ 和 C# 团队都在用。` → `C++ 和 C 团队都在用。`（C# 变 C）
  - `我们用了 a->b 的调用链。` → 直接 fallback `这部分结构我放在侧栏里，先不逐字念。`（整句语义丢失）
- 影响：经由 `base_tts.put_msg_txt` 的 manual/聊天/TTS 路径会失真；`answer_question` 有 LLM 改写兜底，但改写失败时同样退化。
- 修法：`_MARKUP_ANY` 只匹配成对/行首标记与真正的图形行；对数字区间 `~`、比较符 `> <`、`C#/C++` 保留；不要把单符号升级为 diagram/fallback。补 corpus 负样本。

### P1-3 声纹端点无鉴权，LAN 可读/写/删生物特征与全部说话人标签
- 位置：`server/voiceprint_routes.py:107-116` 注册 `GET/POST/DELETE /api/host/voiceprints`、`GET/POST /api/host/speaker-labels`，**无任何 token/session 校验**；`app.py:227/237` 注册于全局 CORS `*` 之前、`app.py:269` 绑定 `0.0.0.0`；仓库无 middleware/auth（grep 无）。
- 证据：`curl -k https://127.0.0.1:8010/api/host/voiceprints` → 200；GET 无参数 `speaker-labels` 返回**所有会议**标签；DELETE 可枚举后逐个删。
- 影响：LAN 上任意人能拉取 192 维声纹（生物特征 PII）、删/改共享声纹、读全会议说话人。虽然既有 `/api/host/*` 也无鉴权，但这些是新增 PII/破坏性写。
- 修法：至少复用单会话闸门或加反向代理鉴权；`speaker-labels` 无参时拒绝；删除/写限本机或加 CSRF/来源校验；前端删掉“声纹只存本机、不上传”的过期注释（`web/host.html:3816` 附近）并在上传前征得同意。

### P1-4 结构化答案多一次同步 LLM 改写，单 worker 串行放大延迟
- 位置：`host/brain.py:1603` 对所有 `needs_normalization` 答案调用 `_rewrite_for_speech`；`host/brain.py:1615 timeout=6.0`；`ANSWER_WORKER = ThreadPoolExecutor(max_workers=1)`（`:96`），答案全串行。
- 影响：一个含 `< > # * [` 的问题会额外最多 6s 才开口；LLM 慢/宕时退化为确定性 renderer（fail-open，不会静音），但会拖住后续所有答案。
- 修法：只在确有可读结构时触发；缓存/超时下调；把改写与 `_make_answer` 合并为一次 structured output（文档 L0 计划）或异步预取。

## P2（可上线后处理）

- `scripts/prepare_idle_action.py:82-89 --clean` 会删除 `--out` 下所有 `*.jpg/*.png`（非递归）；手工工具，误指目录有误删风险。建议限制在 frames 目录或先备份。命令注入无（subprocess 列表、无 shell、数值参数）。
- 空闲动作 `avatars/remote_m150_avatar.py:243-290`：属性在 `BaseAvatar.__init__` 已初始化，空帧/None/坏图都能回退 idle，未见崩溃；`mirror_index` 在 size=0 会除零，但上游已判空，安全。
- 声纹资产 `web/assets/models/*.onnx`、`web/assets/vendor/ort/` 被 `.gitignore`（15/16、36 行），不进 `sync-150`；150 现有（14:06 安装），但新机/搬运会缺，voiceprint.js 会静默禁用（fail-open）。依赖 `scripts/install-voiceprint-assets.sh`。
- `voiceprint_routes` 每条 label 单独 `asyncio.to_thread` + 单事务；批量 POST 大数组可放大 DB/线程开销（client_max_size 100MB）。建议限条数。

## 兼容性 / 音色

- 默认音色：`config.yaml REF_FILE: zh_meet_f03` 与 8002 现网默认一致；`scripts/seed_voices_8002.py` 幂等、只补缺失并校验 REF_FILE，`zh_meet_m03` 退休避免误复活（`seed_aishell_voices.py` `RETIRED`）。方向正确。
- 旧 `zh_female_ref1`：仅残留于 `meeting_host/cache/clips/*/meta.json`（32 个）与 voice-seeds 元数据；新代码不直接引用。cache 用 f03 会 miss，属 P0-2，不是崩溃。
- 8002 曾在日志出现 `音色未注册 'zh_meet_f03'`（历史），说明容器重建丢失音色的老问题仍在；seed 在 start_all 里兜底，但运行中丢失无自愈。建议上线前确认 8002 当前含 f03。
- event_pack/KB/minutes：`turn_id` 现随 transcript 下发（`brain.py:899-906`），`status().transcript[-100:]` 自带 turn_id，KB/minutes 字段未被破坏；`speaker_labels` 新增列 `ALTER TABLE minutes_turns` 在启动时幂等执行。

## 已执行的测试（本机 / 150，只读/TMP）

- `py_compile`：`host/speech_first.py tts/speech_text.py scripts/speech_gate.py scripts/prepare_idle_action.py server/voiceprint_routes.py server/voiceprint_store.py host/brain.py tts/base_tts.py server/routes.py avatars/remote_m150_avatar.py` → OK。
- `TORCH_DEVICE_BACKEND_AUTOLOAD=0 python3 -m unittest tests.test_speech_first tests.test_speech_gate tests.test_voiceprint_store tests.test_voiceprint_host_client tests.test_tts_markdown_clean tests.test_caption_text_js` → 57 tests OK。
- `venv/bin/python -m unittest tests.test_remote_m150 tests.test_brain_rules tests.test_brain_floor_integration tests.test_host_resilience tests.test_event_brain_extensions tests.test_close_meeting_order` → 103 tests OK（3 个系统 python 因缺 soundfile/resampy 无法 import，改用 venv 后通过）。
- `venv/bin/python -m unittest tests.test_voiceprint_static tests.test_voiceprint_js tests.test_manage_pages tests.test_manage_settings_ui tests.test_manage_theme tests.test_theme_static` → 29 OK。
- `scripts/speech_gate.py --out-dir /tmp/launch-delta/gates` → PASS（57 tests）。
- `GET https://127.0.0.1:8010/api/host/voiceprints` → 200 `{"code":0,"data":[]}`；`GET /api/host/status` → 200（live running）。

## 上线判定

| 维度 | 判定 |
|---|---|
| 运行时崩溃/静音/丢句 | 未发现 P0；speech/speech_text 对新答案 fail-open，首句/开场路径未被改分句逻辑，单测+speech gate 过 |
| 作为受管变更正式合并/同步/上线 | **阻断**：§8 五道门未闭环（components FAIL、换音色 E2E 未跑）、cache/voice 不一致、源码未回填、VERSION 不一致 |
| 当前 150 继续带病运行 | **可**，但需接受 P1-1 跨会议错标、P1-2 符号答案失真、P1-3 LAN 无鉴权读取声纹 |
| 回退 | **不建议整体回退**；建议先修 P1-1/P1-2，再按 §8 补 gate，再 commit→sync |

## Top 5

1. P0 门禁：最新 components `20261205_151825` FAIL（TTS prebuffer/gap、LLM TTFT）；换音色后 E2E-A/B 未重跑 → 今晚不得正式上线。
2. P0 声纹/语音答案代码未入 git、VERSION≠HEAD、74 dirty，sync 会覆盖运行代码。
3. P1-1 `meeting_key` 永远为空，`speaker_labels` 按 meeting_id 读全历史 + turn_id 重置 → 新会议错标说话人（已实测复现）。
4. P1-2 `speech_text` 对 `> < ~ # C++ C#` 误判，`clean_tts_text` 删比较符/合并数字/整句 fallback（已实测）。
5. P1-3 `/api/host/voiceprints`、`/api/host/speaker-labels` 无鉴权，LAN 可读写删生物特征与全部标签；客户端自动上传且注释过期。
