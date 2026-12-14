# 引擎托管与就绪核对（#193 / #233）

## 问题

- ASR/TTS/LLM/SenseVoice 里有一部分挂在 SSH 登录会话的 `session-*.scope`，
  会话结束或机器重启就消失；容器 `restart=no` 也不会自愈。8010 仍在，
  `/api/host/status` 仍 200，但字幕/声音/问答全没了。
- `/api/admin/health/ready` 的 ASR 探针写死 `HOST_ASR_URL`（18800
  SenseVoice），`HOST_ASR_BACKEND=qwen3` 时探错后端：8001 挂了 `ready` 仍 true。
- `/api/show/preflight` 的引擎项已由 #203 以“缓存链路状态”方式接入编导台；
  本次补托管与统一探针实现。

## 本 PR 提供

1. `deploy/systemd/kunyu-sensevoice.service`：18800 的 host 进程改由 systemd
   托管（`Restart=always`、`WantedBy=multi-user.target`，日志落
   `/var/log/kunyu-sensevoice.log`）。路径可用
   `/etc/kunyu-engines/sensevoice.env` 的 `SENSEVOICE_PYTHON/SERVER` 覆盖。
2. `deploy/systemd/kunyu-engines.{service,timer}`：开机 2 分钟后跑一次
   `scripts/engines_reconcile.py --apply --probe`：
   - 对现网的 `prod-asr / prod-tts / kunyu-qwen4-prod` 执行
     `docker update --restart unless-stopped`（2026-12-14 只读核对：三个都是
     `restart=no`）；
   - 容器未运行则 `docker start`；`llm35b` 是已退场的旧容器（exited），脚本
     **拒绝启动**它——否则会与真正占着 18010 的 `kunyu-qwen4-prod` 抢端口；
   - 用 `host.engine_health` 探一遍 ASR/TTS/LLM/渲染。
   **不会** `docker restart prod-tts`；TTS 容器 entrypoint 是 `sleep infinity`，
   vLLM 不在时只报错并给出人工步骤（见 PITFALLS）。
3. `host/engine_health.py`：按 `HOST_ASR_BACKEND` 选地址的统一实现
   （`qwen3 → HOST_QWEN_ASR_URL`，`kuntai → HOST_ASR_URL`），`detail` 带
   “生效后端”。`scripts/engines_reconcile.py` 与运维 CLI 共用。
4. `/api/show/preflight`（#203）与 `/api/admin/health/ready` 的共用接线：
   **本 PR 未改 `server/*.py`**，需要协调（见下）。

## 只读核对（150）

```bash
# 进程归属：session-*.scope = 会随 SSH 会话消失
for p in $(ss -lntp | grep -E ':8001|:8002|:18010|:18800' | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u); do
  echo "--- $p"; cat /proc/$p/cgroup | head -3; tr '\0' ' ' < /proc/$p/cmdline; echo
done

# 容器策略
docker inspect -f '{{.Name}} {{.State.Status}} {{.HostConfig.RestartPolicy.Name}}' \
  prod-asr prod-tts kunyu-qwen4-prod llm35b 2>/dev/null

# 引擎可达性（按生效后端；只读）
cd /root/kunyu-app && venv/bin/python -I scripts/engines_reconcile.py --probe --json
cd /root/kunyu-app && venv/bin/python -m host.engine_health --json
```

## 执行（在批准窗口；不碰 8010）

bash /root/kunyu-app/scripts/install-ops-units.sh --dry-run
install -d /etc/kunyu-engines
install -m 600 /root/kunyu-app/deploy/systemd/engines.env.example /etc/kunyu-engines/engines.env
bash /root/kunyu-app/scripts/install-ops-units.sh --engines
systemctl status kunyu-sensevoice.service
systemctl list-timers kunyu-engines.timer
systemctl is-enabled kunyu-sensevoice.service   # --engines 会 enable（开机自启）
# 首轮核对（显式执行一次；只改容器策略/启动缺失容器，不重启 8010）
systemctl start kunyu-engines.service
journalctl -u kunyu-engines.service -n 50
```

注意：`--engines` 只 `enable` 不 `start`。若 18800 当前有人手工跑着，先停手工
进程或等下次开机由 systemd 接管；不要两套同端口并存。TTS 的 vLLM 仍需按
PITFALLS 的 `/root/prod/start_all.sh` 人工恢复；本脚本只把容器策略改成
`unless-stopped`。

## 回滚

```bash
systemctl disable --now kunyu-engines.timer kunyu-sensevoice.service
docker update --restart=no prod-asr prod-tts kunyu-qwen4-prod  # 恢复原策略（若原来如此）
```

回滚不删除容器、不改变镜像，不影响 8010。

## 需要协调（server 探针，不属本 lane 文件锁）

`server/admin_metrics.py` 的 `_link_specs()` 需要改成按生效后端选 URL/eval：

```python
from host.engine_health import asr_backend
spec = asr_backend()
{"key": "asr", "name": "ASR 语音识别", "hint": spec["label"],
 "url": _join(spec["url"], spec["path"]),
 "eval": _eval_llm if spec["eval"] == "models" else _eval_asr}
```

这样 `/api/admin/health/ready` 与 `/api/show/preflight` 都在同一个后端上判，
8001 挂掉时 `ready=false`。`host/engine_health.py` 已有回归
`tests/test_engine_health.py`，接线后不需要再写判据。

同一个 `asr_backend()` 也应被 `/api/show/preflight` 的引擎项复用；#159 的
`kb` 门禁由 `scripts/preflight_kb.py` 先行覆盖会前检查（见
`OPS-PREFLIGHT-KB-20261214.md`）。
