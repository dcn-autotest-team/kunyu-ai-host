# 术语表 / 热词（#324）

一场会的专有词两件事：**ASR 别听错**（hotword boosting）和 **KB 别检索不到**（同义词召回）。
两者共用一份术语表：全局一份，每场会可覆盖。

## 现有面（不新造第二套）

| 环节 | 改动前的真实状态 |
|---|---|
| `server/asr_server.py`（`/api/asr`） | WebSocket 配置里的 `hotwords` **只打日志**（`hotwords=True/False`），没有拼进 8001 `/v1/audio/transcriptions` 的表单 |
| `host/qwen_asr.py`（会议主链路 → 8001） | 请求体只有 `model/language/response_format` |
| `host/kuntai_asr.py`（150 SenseVoice `/asr`） | 请求体只有 WAV 文件 |
| `host/local_asr.py` | WS 配置只有 `chunk_size/wav_name/is_speaking/mode/itn`，所以 asr_server 那行日志实际上永远是 `hotwords=False` |
| `host/kb/local_pack.py` | `QUERY_ALIASES` 是**预留但为空**的静态替换表（`normalize_query` 已接）；没有会议级映射 |
| 配置层级 | 没有会话/全局两层配置，也没有术语维护接口；`config.yaml` 里没有 hotwords 键 |

所以本特性是在这几处**已有字段/已有钩子**上补齐来源、合并与持久化，没有第二个配置文件、没有第二套命名：
存储叫 `vocab`（JSON），送给 ASR 的字段仍叫 `hotwords`（沿用 asr_server 已经在日志里读的名字）。

## 存储

```
meeting_host/vocab/global.json          # 全局层
meeting_host/vocab/meetings/<id>.json   # 会级覆盖（meeting_id 与 KB 同一套校验）
```

```json
{"version": 1, "terms": [
  {"term": "鲲泰", "type": "公司", "reading": "kun tai",
   "synonyms": ["KunTai", "昆泰"], "translations": {"en": "KunTai"}}
]}
```

- 目录用 `VOCAB_DIR`（默认 `meeting_host/vocab`），写入是临时文件 + `os.replace` 原子替换（与 `server/meeting_registry.py` 同款）。
- **没有迁移**：文件不存在 = 空表；老部署升级后行为不变。回滚 = 删掉 `VOCAB_DIR` 或用接口清空，不触碰 `meeting_host/kb`、`meetings.db`、纪要。
- 手改坏的文件不会被当成致命错误：读取失败按空表降级并打 `[VOCAB] invalid ...` 警告，会议照常转写。
- 为什么不放 `meeting_host/kb/<id>/vocab.json`：KB 的 `delete()` 会 `rmtree` 整个会议目录，删资料不该顺带清空术语表。

## 合并规则（会级为准）

1. 按规范化词条（NFKC + 小写 + 标点转空格）合并：**同名词条整条替换**（type/reading/synonyms/translations 都取会级）。
2. 会级条目的 synonyms 命中某个全局词条名时，那个全局词条整体让位——这样"同一实体两套写法（鲲泰 / 鲲台）"不会两个词条同时进 boosting，规范写法由会级决定。
3. 送 ASR 的词 = 生效词条的 `term` + `synonyms`，全局去重、上限 200 条。
4. `translations`（#328，可选）按目标语言给固定译法，双语字幕翻译必须原样使用；最多 5 种语言、每条 ≤64 字，语言标签为 `en`/`ja`/`ko`/`zh-Hans`/`zh-Hant` 等 BCP-47 短标签。

## 注入点（真实请求体）

| 调用方 | 改动 |
|---|---|
| `host/qwen_asr.py::_transcribe` / `::_retry_sensevoice` | 词表非空时请求体加 `hotwords=鲲泰,KunTai`；空表时请求体与改动前逐字节一致 |
| `host/kuntai_asr.py::_transcribe` | 同上（`POST /asr` 的 `data`） |
| `host/local_asr.py` | WS 配置加同名字段；`server/asr_server.py` 收到后拼进 8001 的表单 |
| `server/asr_server.py` | 客户端没带词表时，回落到本进程术语表（全局 + 正在开的会）——首页语音对话（`wav_name=home-chat`）因此也自动获得热词；日志从 `hotwords=True/False` 改成实际条数 |
| `host/kb/local_pack.py::_score` | 查询先按术语表把口语变体替换成规范写法再分词（`content_query(query, aliases)`），**索引结构不变** |

"当前会议"由 `host/brain.py::MeetingHost.__init__` 登记（`vocab.set_active_meeting(meeting_id)`），
ASR 客户端在每次转写时读取——进程内只跑一场会（8010 单会话闸门），不引入第二处会话状态。

KB 缓存键仍是 `normalize_query`，所以 `PUT/DELETE /api/vocab` 写完会调用
`local_pack.invalidate_query_cache()` 立即让旧别名下的缓存答案失效，不必等 300s TTL。

## 注入方式（#417，默认不变）

`HOST_ASR_HOTWORDS_MODE` 决定词表放进哪个请求字段：

| 值 | 8001 qwen3（`/v1/audio/transcriptions`） | 18800 SenseVoice（`/asr`） |
|---|---|---|
| `field`（默认） | `hotwords=<逗号串>`（#324 现状；实测引擎忽略） | `hotwords=<逗号串>`（引擎忽略） |
| `prompt` | `prompt=<逗号串>`（OpenAI 字段；vLLM 映射为 `stt_params.request_prompt` 的 system turn，实测生效） | 不带（18800 只声明 `file`，没有 prompt 通道） |
| `off` | 两个字段都不带 | 不带 |

- 空词表时三种模式的请求体都与改动前逐字节一致。
- `prompt` 的值就是原来的 `hotwords_param()`（逗号连接；术语表已禁止词条含逗号/控制字符）。
- 未配置或拼错按 `field` 处理并打警告。
- 默认值的取舍与 A/B 数字见 `docs/ASR-HOTWORDS-MODE-417.md`；改默认值需产品/部署决策。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/vocab?meeting_id=<id>` | 读全局层 + 会级层 + 生效词条 + `hotwords` + 上限；不传 meeting_id 时 `meeting_terms=null` |
| PUT | `/api/vocab` | `{"scope":"global"\|"meeting","meeting_id":...,"terms":[...]}`，**整层替换** |
| DELETE | `/api/vocab?scope=meeting&meeting_id=<id>` | 清会级覆盖 → 回到全局 |
| DELETE | `/api/vocab?scope=global` | 清全局表（回滚/重置用） |

- 鉴权沿用 `server/auth_middleware.py`：`/api/vocab` 落在 `/api/` 保护前缀内；未配 `KUNYU_CONTROL_TOKEN` 时与其它接口一样放行（150 演示现状），配了则要求 `X-Control-Token` / `?token=` / 同源 cookie。
- 校验（400，报文点名第几条/哪个字段）：`terms` 必须是数组、≤200 条；词条 ≤32 字、非空、不得含逗号/控制字符、层内不得重复；`synonyms` ≤8 个、≤32 字、不得等于词条；`translations` ≤5 种语言、每种 ≤64 字、标签必须是字母/数字/连字符短标签；`meeting_id` 走 KB 同一套正则。

### 页面需要的字段（前端另开）

设置页「术语表」区块：`GET /api/vocab?meeting_id=<当前会议实例 id>` 拿 `global_terms` / `meeting_terms` / `hotwords` 数量做"已注入"提示；
保存时 `PUT` 整层；"恢复全局"按钮 = `DELETE ?scope=meeting&meeting_id=...`。
CSV 导入由页面解析成 `terms` 再 `PUT`（100 条写入实测 <1s，见测试）。
`meeting_id` 取自 `brain.meeting_id`（会议实例 id，`/api/host/status` 已暴露）。

## 验证与边界

已在本机跑通（`python -m unittest`）：`tests/test_vocab_store.py`、`tests/test_vocab_routes.py`、
`tests/test_asr_hotwords.py`（真 HTTP/WS 请求 + 记录表单的假后端）、`tests/kb/test_vocab_aliases.py`。

双语字幕侧（#328）另有 `tests/test_caption_translate.py` 与 `tests/test_caption_translate_routes.py`：
术语命中时断言译文**文本**包含 `translations[lang]`，词表内容变化后同一句必定缓存未命中。

**已验证（#417，2026-12-15）**：8001 的 vLLM `qwen3-asr` 忽略 `hotwords`（四种形状逐字一致；
容器内 `qwen3_asr.py` 零引用），但消费 OpenAI `prompt` 字段；18800 `/asr` 只收 `file`。
真实 TTS 音频 A/B 的数字见 `docs/ASR-HOTWORDS-MODE-417.md`。默认值仍是 `field`，
是否切 `prompt` 由协调方/老板按数字决定。

已知边界：
- `host/sensetime_asr.py`（商汤云端 VAD）没有热词参数，未注入；
- 18800 `/asr` 没有 prompt 通道：`prompt` 模式在最底层 fallback 上等同 `off`；
- `KB_PROVIDER=openviking` 时检索走远端 `find`，同义词映射只覆盖默认的 `local` provider；
- 热词只影响解码，不做转写文本二次替换（后者会把正常词也改掉）。
