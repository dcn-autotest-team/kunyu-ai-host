# 小泰版开场/收场固定缓存重建（#483 第 3 步）

> **演示后执行，需部署窗口**：重建会调用 8002 TTS 与 18830 渲染，必须在无会议、无演示的空闲窗口一次做完，不要和门禁/演练并行。本文不改阈值、不改基线、不改 `server/webrtc.py`。

## 1. 背景

`host` 的开场/收场话术已在 #519（`2b42b21`，2026-12-16）改成「小泰」；固定台词缓存里的旧 clip 仍是在「鲲语」文案下生成的。clip key 含文案：

```text
avatars/fixed_cache_store.py:58  clip_key() = sha256(schema, pipeline, kind, text, avatar_id, voice, tts_engine, sample_rate, fps)[:20]
avatars/fixed_cache_store.py:49  normalize_text() = " ".join(text.split())
```

文案一变 key 就变，旧 clip 不会被误用（只是白占空间），但新文案没有对应 clip → 开场/收场逐条现场合成。E2E-A 的读数（#483 诊断与本次修前 5 次实测）：

| 项 | 读数 |
| --- | --- |
| `e2e.opening_audio`（feed→首个可听） | **4.658–8.110 s**（冷启动首跑 27.755 s），阈值 0.5 → FAIL |
| `verified_all_cache` | **false**（开场/收场 live miss；7 个 answer/prompt/advance/time_check 行仍全 hit） |
| `e2e.live_final_to_audio` | FAIL：`no live latency or positive all-cache evidence; 小泰开场/收场缓存待重录（#483 三步第 3 步）` |
| `e2e.final_to_audio_p50` | 口径修正（#558）后 0.171–0.241、5/5 PASS，与本步无关 |

现状核验（150，2026-12-17，只读）：

```bash
curl -k -sS 'https://127.0.0.1:8010/api/show/fixed-cache?avatar=tpl_warm_studio_woman&voice=zh_meet_m01'
# {"avatar":"tpl_warm_studio_woman","voice":"zh_meet_m01","expected":16,"prepared":16,"missing":0,"state":"ready",...}
```

这个 `ready` 是「缓存里已有的每个文本都有当前音色的 clip」，**不证明种子文案齐全**：`tpl_warm_studio_woman` 的缓存里有 6 条仍是「鲲语」的 clip（`grep -l 鲲语 meeting_host/cache/clips/tpl_warm_studio_woman/*/meta.json`），而种子的 13 条里只有 9 条命中：

| 音色 | 种子 13 条命中 | 缺的 4 条 |
| --- | --- | --- |
| `zh_meet_m01`（`config.yaml` `REF_FILE`，门禁用） | 9 | opening + closing ×3 |
| `zh_spark_yanglan`（页面当前节目音色，`/api/programme`） | 9 | opening + closing ×3 |

判断「缺哪些」用 dry-run，不要看上面的 `state`：

```bash
cd /root/kunyu-app && set -a && . ./.env && set +a
venv/bin/python -m avatars.fixed_cache_prebuild --from seed \
  --seed-file deploy/cache/seed_wave_m01.json \
  --avatar tpl_warm_studio_woman --voice zh_meet_m01 \
  --cache-dir meeting_host/cache --dry-run \
  | python3 -c 'import json,sys;d=json.load(sys.stdin);print(len(d["planned"]),[p["kind"] for p in d["planned"]],len(d["skipped"]))'
# 2026-12-17 实测: 4 ['opening','closing','closing','closing'] 9
```

## 2. 前提：音色与文案来源

**8002 音色**（`GET /v1/audio/voices`，2026-12-17 实测含 `zh_meet_m01`）：

```bash
curl -sS http://127.0.0.1:8002/v1/audio/voices | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d["voices"])'
# ['yanwh','zh_f5_basic','zh_fleurs_f01',...,'zh_meet_m01','zh_spark_*',...]
```

- 服务端默认音色 = `config.yaml` 的 `REF_FILE: zh_meet_m01`（`host/*`、`/api/host/voices` 的 default 同源）。
- 页面节目音色可与默认不同：`/api/programme` 当前是 `zh_spark_yanglan`（`updated_by: qa-a`）。E2E-A 用 `run_host_scenario --new-session`，**固定走 config 默认音色**（不复用页面会话，`scripts/bench_baseline.py:1053`）。
- 门禁组合 = `config.yaml` 的 `avatar_id`（当前 `tpl_warm_studio_woman`）× `REF_FILE`（`zh_meet_m01`）；页面当前音色的缓存同样缺 4 条（见 §1 表），演示若用它需另跑一次。

**文案来源（唯一模板）**

| 台词 | 模板（运行时） | 种子（缓存预构建） |
| --- | --- | --- |
| opening | `host/brain.py:686` `各位好，我是本次会议的 AI 主持{PRESENTER_NAME}…` | `deploy/cache/seed_wave_m01.json:24`、`seed_wave_m02.json:12` |
| closing `no_items_with_transcript` | `host/closing_lines.py:21-22`（`STATIC_VARIANTS`，头在 `:19`） | `seed_wave_m01.json:32`、`seed_wave_m02.json:28` |
| closing `empty_meeting` | `host/closing_lines.py:23-24`（`STATIC_VARIANTS`） | `seed_wave_m01.json:36`、`seed_wave_m02.json:32` |
| closing `with_conclusion` / `risks_only` | `host/closing_lines.py:35-39` 动态（条数无上限） | **不可静态预热**，不要求命中 |

`PRESENTER_NAME = "小泰"` 在 `utils/presenter_identity.py:3`（`host/brain.py:686`、`host/closing_lines.py:17` 同源）。

**种子文案：已经是小泰版，本步不需要再改。** 证据：

```bash
git log -1 --format='%h %s' -- deploy/cache/seed_wave_m01.json   # 2b42b21 feat(presenter)… (#519)
git blame -L 24,24 deploy/cache/seed_wave_m01.json                # 2b42b21 … "…AI 主持小泰。"
python -m unittest tests.test_fixed_line_seed                     # 收尾静态两版必须逐字出现在每个种子
```

- `#483` 诊断里说的「缓存种子文案仍是鲲语」指的是**磁盘上的旧 clip**（`meta.json` 的 `text`），不是仓库里的种子 JSON；种子在 #519 已改成小泰。
- `seed_wave_m01.json:28` / `seed_wave_m02.json:24` 还留着旧的通用收尾「已经把结论和待办整理到纪要里」，`closing_lines.py` 不再产出这句（`STATIC_VARIANTS` 只有另外两版）。它不会造成 miss，**本条不改**；要清掉就单独提 PR 删该条目（13→12）。
- `scripts/bench_baseline.py:427` 的 `TTS_TEXTS` 仍是「鲲语」，那是 **TTS 基准采样文本**，不是缓存种子，不要为缓存去改它（会动 tts 基线口径）。
- 确认文案没漂：`python -m unittest tests.test_fixed_line_seed tests.test_host_closing_claim`。

## 3. 运行步骤

### 3.1 先决条件

- 会议空闲：`curl -k -sS https://127.0.0.1:8010/api/host/status` → `running:false`（预热默认检查 `/api/host/status`，会议中会拒绝；`--no-idle-guard` 只在确认无会议时人工用）。
- 8002 / 18830 / 8010 可达；8002 音色库含目标音色（见 §2）。
- 空闲窗口内一次跑完，不要和 `scripts/ci.sh gates`、演练、演示并行。
- 隔离端口 8016–8020 空闲（E2E-A 自起实例；`tests/tools/e2e_b_gate.py` 自动挑端口）。

### 3.2 快照（跑前）

`deploy/cache/*.json` 是**被跟踪**的种子；`meeting_host/cache/clips/**` 是**运行时产物，不进 git**（`avatars/fixed_cache_store.py` 顶部：runtime data, excluded from git sync）。所以跑前后 `git status` 不应出现新的 tracked 改动；产物用 tar + meta 清单留证：

```bash
cd /root/kunyu-app
git status --porcelain > /tmp/git-status-before.txt
find meeting_host/cache/clips/tpl_warm_studio_woman -name meta.json | sort \
  | xargs -r sha256sum > /tmp/cache-metas-before.txt
tar -C meeting_host/cache/clips -czf "/tmp/clips-tpl_warm_studio_woman-$(date +%Y%m%d-%H%M%S).tgz" \
  tpl_warm_studio_woman
```

### 3.3 重建（与 #425 同一个入口：`avatars.fixed_cache_prebuild --from seed`）

**必须先 `set -a; . ./.env; set +a`**：`fixed_cache_store` 在 **import 时**读 `KUNYU_RENDER_FPS`（默认 25），而 `load_env()` 在 `main()` 里才执行（`avatars/fixed_cache_prebuild.py:235`）。不 source `.env` 会按 25fps 生成 key，与运行时（`.env` `KUNYU_RENDER_FPS=30`）对不上——dry-run 会把 13 条全报 missing（2026-12-17 实测），跑完也不会被命中。

```bash
cd /root/kunyu-app && set -a && . ./.env && set +a

# 1) 先看计划：应为 4 条 missing / 9 skipped
venv/bin/python -m avatars.fixed_cache_prebuild --from seed \
  --seed-file deploy/cache/seed_wave_m01.json \
  --avatar tpl_warm_studio_woman --voice zh_meet_m01 \
  --cache-dir meeting_host/cache --dry-run > /tmp/xiaotai-plan.json

# 计划摘要：planned 4（缺失） / skipped 9
python3 -c 'import json;d=json.load(open("/tmp/xiaotai-plan.json"));print(len(d["planned"]),[p["kind"] for p in d["planned"]],len(d["skipped"]))'

# 2) 真构建（去掉 --dry-run；写 admin 只允许会议空闲）
venv/bin/python -m avatars.fixed_cache_prebuild --from seed \
  --seed-file deploy/cache/seed_wave_m01.json \
  --avatar tpl_warm_studio_woman --voice zh_meet_m01 \
  --cache-dir meeting_host/cache
```

- `--cache-dir` 必须传 **cache root**（`ClipStore` 自己再拼 `clips/<avatar>/<key>/`）。
- TTS/渲染地址默认取环境：`TTS_SERVER=http://127.0.0.1:8002`、`HOST_RENDER_URL=http://127.0.0.1:18830`、`HOST_SERVER_URL=https://127.0.0.1:8010`；需要覆盖时加 `--tts-server/--render-url/--app-url`。
- `--from seed` 才会按种子**新文案**建 key；`--from cache`（页面「一键预热」`POST /api/show/fixed-cache/prewarm`）只复制缓存里**已有文本**，不能补新文案——本步不能用它。
- 部署机若用 `/srv/kunyu` 状态目录（docker profile），等价入口是 `deploy/agent/deploy.sh prebuild-cache --avatar tpl_warm_studio_woman --voice zh_meet_m01`（默认 avatar 是 `wave_stage_man`，必须显式传；它写 `$STATE_DIR/meeting_host/cache`）。150 现在直接跑仓库 + venv，用上面的模块命令。
- **预计耗时**：预热按条串行（TTS + `/render`）。历史 `build_ms.total_ms`：m01 种子已命中的 9 条合计 **57.9 s**（中位 7.45 s/条、最大 9.6 s）；#425 补 3 条用时 **27.5 s**。本次补 4 条 → **约 30–60 s**，渲染排队时会到 1–2 分钟。

### 3.4 产物与跑后快照

- 产物：`meeting_host/cache/clips/tpl_warm_studio_woman/<key20>/`（`meta.json` + `audio16k.wav` + `video.mp4`），key 见 §1；本次新增 4 个目录（opening + 3×closing）。
- 缓存大小参考：#425 补 3 条时 96M→98M。

```bash
find meeting_host/cache/clips/tpl_warm_studio_woman -name meta.json | sort \
  | xargs -r sha256sum > /tmp/cache-metas-after.txt
diff /tmp/cache-metas-before.txt /tmp/cache-metas-after.txt   # 应只多 4 行
git status --porcelain                                        # 与 before 一致（只可能有原有 ?? .local/）
```

### 3.5 可选：页面当前音色

演示若用页面当前音色（`/api/programme` 的 `zh_spark_yanglan`），同样缺 4 条（dry-run 实测），同一套命令把 `--voice` 换成 `zh_spark_yanglan`（种子文件不变，文案与音色无关）。

## 4. 验收判据

全部满足才算第 3 步完成：

1. **计划归零**：§3.3 的 dry-run 再跑一次 → `planned 0`、`skipped 13`（`zh_spark_yanglan` 若也重建则同样 0/13）。
2. **E2E-A 门禁**（隔离实例，150 空闲；与 `ci.sh gates` 同一入口）：

   ```bash
   cd /root/kunyu-app
   venv/bin/python tests/tools/e2e_b_gate.py --mode hit --id XIAOTAI-CACHE-$(date +%Y%m%d-%H%M%S) \
     --baseline tests/baseline/20261208_t16_30fps \
     --target-final-audio 0.5 --target-opening-audio 0.5
   ```

   - `e2e.opening_audio` **PASS**（`opening_from_feed_s ≤ 0.5`；修前 4.658–8.110）；
   - `e2e.live_final_to_audio` **SKIP**（`no live miss (all cache hits)`）→ 即 `verified_all_cache=true`；
   - `e2e.final_to_audio_p50` < 0.5（#558 后已稳定 0.171–0.241）；
   - `e2e.errors` PASS（无 `OmniTTS synthesize error` 等）。
3. **无 miss 证据**：`grep -c "cache miss" meeting_host/baseline/<id>/e2e/server_log.txt` → `0`（`say` 行与 `cache hit` 行一一对应；动态收尾除外，见下）。
4. **可复跑**：同一命令再跑一次仍全绿（缓存按 key 命中，不随运行翻转）。

**已知代价 / 边界**：

- 若某次运行的收尾落到 `with_conclusion`（带条数「纪要里已经整理了1条结论、2条待办」）或 `risks_only`，那句**设计上不可静态预热**（`host/closing_lines.py` `DYNAMIC_VARIANTS`），仍会现场合成（短句 1 s 档；换 key 后的开场长句见下条实测），`verified_all_cache` 不会为 true。E2E-A 基线实测收尾是 `no_items_with_transcript`（R1 文本「…纪要里已记录讨论过程，没有识别到明确的结论或待办。散会。」），所以验收按这个分支比对。
- 没有缓存时的可见代价：开场那句现场合成，本次实测 `opening_from_feed_s` **4.658–8.110 s**（冷启动 27.755 s），远超 0.5 阈值——这就是本步不能省的原因。
- 本步只重建**固定台词**；动态答案（TTS 现场合成）与 `final_to_audio` 口径不受影响。

## 5. 回滚

1. 种子/配置没有改动 → 无代码回滚；若有人顺手改了种子，`git checkout -- deploy/cache/`。
2. 只撤新 clip（安全，旧 clip 未动）：按 §1 的 key 公式列出本次 4 个新目录并删除。

   ```bash
   cd /root/kunyu-app && set -a && . ./.env && set +a
   venv/bin/python - <<'PY'
   import json
   from pathlib import Path
   from avatars.fixed_cache_store import clip_key
   plan = json.loads(Path("/tmp/xiaotai-plan.json").read_text("utf-8"))  # §3.3 dry-run 的输出
   avatar, voice = "tpl_warm_studio_woman", "zh_meet_m01"
   for item in plan.get("planned") or []:
       key = clip_key(kind=item["kind"], text=item["text"], avatar_id=avatar, voice=voice)
       print("rm -rf", Path("meeting_host/cache/clips") / avatar / key)
   ```

   删除后 `verified_all_cache` 会回到 false、`opening_audio` 回到 5–8 s（可接受的回退状态），不影响其它台词命中。
3. 整目录回滚：`tar -C meeting_host/cache/clips -xzf /tmp/clips-tpl_warm_studio_woman-<ts>.tgz`（先删目标目录再解包，避免新旧混杂）。

## 6. 与 #483 三步的关系

| 步 | 内容 | 状态 |
| --- | --- | --- |
| ① 指标口径 | onset 从首个可听帧起算（#558，`a73c4a4`） | 已合入并部署（main `ed4a166`） |
| ② 音频 drain | tail drain 不在下一句头部回放 | 待单独 PR（A/V + 关键字回读回归） |
| ③ 缓存重录 | 本文 | 待演示后空闲窗口执行 |

完成 ③ 后 E2E-A 才能整体绿（① 解决 p50 边缘、③ 解决 opening/live 红）。
