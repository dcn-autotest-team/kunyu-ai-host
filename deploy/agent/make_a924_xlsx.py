#!/usr/bin/env python3
"""生成 A924 专业 Excel 性能报告（openpyxl）。"""
import json
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.worksheet.table import Table, TableStyleInfo

ID = "A924"
TITLE = "鲲语 · w916 Qwen4-35B 性能测试报告"
DATE = "2026-12-08"
NAVY = "1F3864"; BLUE = "2E5C8A"; LIGHT = "DDEBF7"; GREY = "F2F2F2"
GREEN = "C6EFCE"; RED = "FFC7CE"; YELLOW = "FFEB9C"
FT_TITLE = Font(name="Microsoft YaHei", size=16, bold=True, color="FFFFFF")
FT_H = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
FT_B = Font(name="Microsoft YaHei", size=10)
FT_S = Font(name="Microsoft YaHei", size=9, color="595959")
FT_BOLD = Font(name="Microsoft YaHei", size=10, bold=True)
thin = Side(style="thin", color="BFBFBF")
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)

def load(p):
    return json.load(open(p, encoding="utf-8"))

W = load("/tmp/bench-w916.json"); R = load("/tmp/bench-150.json")
PW = load("/tmp/prefill-w916.json"); PR = load("/tmp/prefill-150.json")
CW = load("/tmp/conc-w916.json"); CR = load("/tmp/conc-150.json")

book = Workbook()

def sheet(name, widths):
    ws = book.create_sheet(name)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.sheet_view.showGridLines = False
    return ws

def band(ws, row, text, span=8, size=16):
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=span)
    c = ws.cell(row=row, column=1, value=text)
    c.font = Font(name="Microsoft YaHei", size=size, bold=True, color="FFFFFF")
    c.fill = PatternFill("solid", fgColor=NAVY)
    c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[row].height = 30 if size >= 16 else 22
    return row + 1

def table(ws, row, headers, rows, fmts=None, widths=None, highlight_col=None):
    for j, h in enumerate(headers, start=1):
        c = ws.cell(row=row, column=j, value=h)
        c.font = FT_H; c.fill = PatternFill("solid", fgColor=BLUE)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = BORDER
    ws.row_dimensions[row].height = 30
    r = row + 1
    for data in rows:
        for j, v in enumerate(data, start=1):
            c = ws.cell(row=r, column=j, value=v)
            c.font = FT_B; c.border = BORDER
            c.alignment = Alignment(horizontal="center" if j > 1 else "left", vertical="center", wrap_text=True)
            if fmts and j-1 < len(fmts) and fmts[j-1]:
                c.number_format = fmts[j-1]
            if r % 2 == 0:
                c.fill = PatternFill("solid", fgColor=GREY)
        r += 1
    return r

def note(ws, row, text, span=8):
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=span)
    c = ws.cell(row=row, column=1, value=text)
    c.font = FT_S; c.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True, indent=1)
    return row + 1

def pct(a, b):  # w916 相对 150 的变化
    return (a - b) / b if b else None

# ============ 1. 封面与摘要 ============
ws = sheet("1.摘要", [26, 16, 16, 14, 12, 12, 12, 12])
r = band(ws, 1, f"{ID} · {TITLE}")
ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
c = ws.cell(row=r, column=1, value=f"报告编号 {ID}　|　测试日期 {DATE}　|　被测 w916 (192.168.41.54)　|　对照 150 (192.168.41.150)　|　模型 Qwen4-35B-A3B-w4a8　|　卡 910B4 ×4")
c.font = FT_S; c.fill = PatternFill("solid", fgColor=LIGHT)
r += 2

r = band(ws, r, "一、结论摘要", 8, 12)
kpis = [
    ("解码速度（单请求，tok/s）", 106.4, 108.5, "与 150 持平"),
    ("首字延迟 TTFT（短输入，s）", 0.388, 0.266, "w916 慢 0.12s"),
    ("聚合吞吐峰值（32 并发，tok/s）", 857.4, 908.4, "w916 低 5.6%"),
    ("聚合吞吐（64 并发，tok/s）", 539.3, 737.5, "w916 低 27%"),
    ("冷 prefill（52.8k token，tok/s）", 9159.0, 9440.0, "w916 低 3%"),
]
r = table(ws, r, ["指标", "w916", "150（对照）", "差异", "评价"],
          [[k[0], round(k[1], 3), round(k[2], 3), f"{pct(k[1], k[2]) * 100:+.1f}%", k[3]] for k in kpis],
          fmts=["@", "0.000", "0.000", "@", "@"])
r += 1
r = band(ws, r, "二、核心判断", 8, 12)
bullets = [
    "1. 生成能力达标：解码 88–106 tok/s，与 150 现网差距 ≤2%，MTP 投机解码与 Engram CPU offload 均正常生效。",
    "2. 差距集中在“首字与并发”：短输入 TTFT 0.388s vs 0.266s（+46%）；16/32/64 并发的聚合吞吐落后 5.6%–27%。",
    "3. 主要不是 NPU 算力问题：两机模型/镜像/vLLM 版本/KV cache（25.05 GiB）/启动参数完全一致；差异来自宿主 CPU（w916 64 核 vs 150 128 核）与同机四服务（TTS/ASR/render）争用。",
    "4. 引擎预热态差异：w916 为冷启后 1 小时、150 已连续服务 3 天（kernel/形状缓存全热），解释了短输入 TTFT 与 6.4k prefill 首点（−35%）的偏差。",
    "5. 对数字人主持链路影响有限：链路预算为 TTS 预缓冲 1.92s + render 分片 1.28s，LLM 多 0.12–0.6s 不构成端到端瓶颈；仅“多人同时提问”场景需要扩容。",
]
for b in bullets:
    r = note(ws, r, b, 8)

# ============ 2. 环境与配置 ============
ws = sheet("2.环境与配置", [24, 34, 34, 10])
r = band(ws, 1, "测试环境与配置对照")
rows = [
    ("主机", "w916 192.168.41.54", "150 192.168.41.150", ""),
    ("OS / 架构", "openEuler 24.03 (LTS-SP2) / aarch64", "Ubuntu 22.04 / aarch64", ""),
    ("CPU", "Kunpeng-920，64 核（32 核/路）", "128 核（2 路 ×64）", "关键差异"),
    ("内存", "250 GB（可用 ~175GB）", "1005 GB", ""),
    ("NPU", "910B4-1 ×4（64GB/卡）", "910B4-1 ×8（64GB/卡）", ""),
    ("驱动 / 固件", "26.2.rc1 / 9.2.0.2.200", "26.2.rc1 / 9.2.0.2.200", "一致"),
    ("推理镜像", "quay.io/ascend/vllm-ascend:qwen4-35b-a3b", "同左", "一致"),
    ("vLLM 版本", "0.1.dev1+g65ada0c40", "0.1.dev1+g65ada0c40", "一致"),
    ("模型", "Qwen4-35B-A3B-w4a8（46G 权重）", "同左", "一致"),
    ("KV cache", "25.05 GiB", "25.05 GiB", "一致"),
    ("启动参数", "TP1 / max-model-len 131072 / max-num-seqs 32 / util 0.90 / prefix caching / MTP(2) / Engram(cpu_offload) / FULL_DECODE_ONLY / async-scheduling", "同左（w916 额外 HCCL_SOCKET_IFNAME=lo）", "一致"),
    ("LLM 所处卡", "物理卡 0（同机另有 TTS/ASR/render 各占一卡）", "物理卡 9A（同机多服务并存）", ""),
    ("引擎运行时长（测时）", "约 1 小时（冷启 570s 后）", "3 天（12-05 起持续服务）", "关键差异"),
]
r = table(ws, r, ["项目", "w916（被测）", "150（对照）", "备注"], rows, fmts=["@", "@", "@", "@"])
r += 1
r = band(ws, r, "w916 四卡拓扑（部署实测）", 4, 12)
r = table(ws, r, ["服务", "卡 / 端口", "镜像", "关键参数"],
          [["LLM Qwen4-35B-A3B-w4a8", "卡0 / 18010", "vllm-ascend:qwen4-35b-a3b", "131072 / 32 seqs / util 0.90 / MTP2 / Engram"],
           ["TTS Qwen3-TTS-1.7B", "卡1 / 8002", "vllm-omni:v0.20.0", "omni，默认 util，预缓冲 1.92s / IC12"],
           ["ASR Qwen3-ASR-1.7B", "卡2 / 8001", "vllm-ascend:v0.23.0", "util 0.7 / max-model-len 32768"],
           ["render MuseTalk", "卡3 / 18830", "kunyu-render:rehearsal", "BATCH 32 / FPS 30 / source 25"]],
          fmts=["@", "@", "@", "@"])

# ============ 3. 单请求性能 ============
ws = sheet("3.单请求延迟", [22, 12, 10, 14, 14, 12, 14, 14, 12, 14, 12])
r = band(ws, 1, "单请求延迟与解码速度（每场景 p50，temperature=0，关闭思维链，ignore_eos 固定输出）")
name_map = {"A_短问答": "A 短问答", "B_中段生成": "B 中段生成", "C_长输出": "C 长输出(1024)",
            "D_长输入4k": "D 长输入 4k", "E_长输入16k": "E 长输入 16k", "H_长输入32k": "H 长输入 32k"}
rows = []
for key, label in name_map.items():
    a = W["scenarios"][key]; b = R["scenarios"][key]
    rows.append([label, a["prompt_tok"], a["out_tok"], a["ttft_s"]["p50"], b["ttft_s"]["p50"],
                 pct(a["ttft_s"]["p50"], b["ttft_s"]["p50"]),
                 a["decode_tps"]["p50"], b["decode_tps"]["p50"],
                 pct(a["decode_tps"]["p50"], b["decode_tps"]["p50"]),
                 a["total_s"]["p50"], b["total_s"]["p50"]])
start = r
r = table(ws, r, ["场景", "输入tok", "输出tok", "w916 TTFT(s)", "150 TTFT(s)", "TTFT 差",
                  "w916 解码(tok/s)", "150 解码(tok/s)", "解码差", "w916 总耗时(s)", "150 总耗时(s)"],
          rows, fmts=["@", "0", "0", "0.000", "0.000", "0.0%", "0.0", "0.0", "0.0%", "0.00", "0.00"])
# 标记差异
for i in range(len(rows)):
    cell = ws.cell(row=start + 1 + i, column=6)
    cell.fill = PatternFill("solid", fgColor=RED if (cell.value or 0) > 0.2 else YELLOW if (cell.value or 0) > 0.05 else GREEN)
    cell2 = ws.cell(row=start + 1 + i, column=9)
    cell2.fill = PatternFill("solid", fgColor=GREEN if abs(cell2.value or 0) < 0.03 else YELLOW)
# 图 1：TTFT 对比
ch = BarChart(); ch.type = "col"; ch.title = "TTFT 对比（秒，越低越好）"; ch.style = 10
ch.y_axis.title = "秒"; ch.height = 8; ch.width = 17
d = Reference(ws, min_col=4, max_col=5, min_row=start, max_row=start + len(rows))
cats = Reference(ws, min_col=1, min_row=start + 1, max_row=start + len(rows))
ch.add_data(d, titles_from_data=True); ch.set_categories(cats)
ws.add_chart(ch, f"A{r + 1}")
# 图 2：解码对比
ch2 = BarChart(); ch2.type = "col"; ch2.title = "解码速度对比（tok/s，越高越好）"; ch2.style = 12
ch2.y_axis.title = "tok/s"; ch2.height = 8; ch2.width = 17
d2 = Reference(ws, min_col=7, max_col=8, min_row=start, max_row=start + len(rows))
ch2.add_data(d2, titles_from_data=True); ch2.set_categories(cats)
ws.add_chart(ch2, f"A{r + 18}")

# ============ 4. 并发吞吐 ============
ws = sheet("4.并发吞吐", [10, 14, 14, 12, 12, 12, 12, 12, 12, 10])
r = band(ws, 1, "并发吞吐测试（固定输出 128 tok / 输入≈180 tok；w916 每档 2 轮，150 每档 1 轮）")
conc_rows = []
# c=1 用单请求场景 B 作基准
b_w = W["scenarios"]["B_中段生成"]; b_r = R["scenarios"]["B_中段生成"]
conc_rows.append([1, b_w["ttft_s"]["p50"], b_r["ttft_s"]["p50"], b_w["decode_tps"]["p50"], b_r["decode_tps"]["p50"],
                  b_w["decode_tps"]["p50"], b_r["decode_tps"]["p50"], b_w["total_s"]["max"], b_r["total_s"]["max"],
                  pct(b_w["decode_tps"]["p50"], b_r["decode_tps"]["p50"])])
for key_a, key_b, conc in (("F_并发4", "F_并发4", 4), ("G_并发8", "G_并发8", 8)):
    a = W["scenarios"][key_a]; b = R["scenarios"][key_b]
    wall_a = a["total_s"]["max"]; wall_b = b["total_s"]["max"]
    agg_a = conc * a["out_tok"] / wall_a; agg_b = conc * b["out_tok"] / wall_b
    conc_rows.append([conc, a["ttft_s"]["p50"], b["ttft_s"]["p50"], a["decode_tps"]["p50"], b["decode_tps"]["p50"],
                      agg_a, agg_b, wall_a, wall_b, pct(agg_a, agg_b)])
for conc in ("16", "32", "64"):
    a = CW["levels"][conc]; b = CR["levels"][conc]; n = int(conc)
    agg_a = n * 128 / a["wall_p50"]; agg_b = n * 128 / b["wall_p50"]
    conc_rows.append([n, a["ttft_p50"], b["ttft_p50"], a["decode_p50"], b["decode_p50"], agg_a, agg_b,
                      a["wall_p50"], b["wall_p50"], pct(agg_a, agg_b)])
start = r
r = table(ws, r, ["并发", "w916 TTFT p50(s)", "150 TTFT p50(s)", "w916 单请求解码(tok/s)", "150 单请求解码(tok/s)",
                  "w916 聚合(tok/s)", "150 聚合(tok/s)", "w916 墙钟(s)", "150 墙钟(s)", "聚合差"],
          conc_rows, fmts=["0", "0.000", "0.000", "0.0", "0.0", "0.0", "0.0", "0.00", "0.00", "0.0%"])
for i in range(len(conc_rows)):
    c = ws.cell(row=start + 1 + i, column=10)
    c.fill = PatternFill("solid", fgColor=RED if (c.value or 0) < -0.2 else YELLOW if (c.value or 0) < -0.05 else GREEN)
note(ws, r, "注：64 并发 > max-num-seqs(32)，进入排队；150 档位仅跑 1 轮以减少对现网影响。聚合吞吐口径 = 并发数 × 128 tok / 单轮墙钟。", 10)
r += 1
ch3 = LineChart(); ch3.title = "TTFT 随并发变化（秒）"; ch3.style = 12; ch3.height = 8; ch3.width = 17
ch3.y_axis.title = "秒"; ch3.x_axis.title = "并发数"
d3 = Reference(ws, min_col=2, max_col=3, min_row=start, max_row=start + len(conc_rows))
ch3.add_data(d3, titles_from_data=True)
ch3.set_categories(Reference(ws, min_col=1, min_row=start + 1, max_row=start + len(conc_rows)))
ws.add_chart(ch3, f"A{r + 1}")
ch4 = LineChart(); ch4.title = "聚合吞吐随并发变化（tok/s，越高越好）"; ch4.style = 12; ch4.height = 8; ch4.width = 17
ch4.y_axis.title = "tok/s"; ch4.x_axis.title = "并发数"
d4 = Reference(ws, min_col=6, max_col=7, min_row=start, max_row=start + len(conc_rows))
ch4.add_data(d4, titles_from_data=True)
ch4.set_categories(Reference(ws, min_col=1, min_row=start + 1, max_row=start + len(conc_rows)))
ws.add_chart(ch4, f"A{r + 18}")

# ============ 5. 冷 prefill ============
ws = sheet("5.冷prefill", [16, 18, 16, 18, 16, 14, 14])
r = band(ws, 1, "真实 prefill 测试（随机前缀绕过 prefix cache）")
rows = []
for k in ("4096", "16384", "32768"):
    a = PW["results"][k]; b = PR["results"][k]
    rows.append([k, a["prompt_tokens"], a["ttft_p50"], b["ttft_p50"], a["prefill_tok_s"], b["prefill_tok_s"],
                 pct(a["prefill_tok_s"], b["prefill_tok_s"])])
start = r
r = table(ws, r, ["目标长度", "实际 prompt tok", "w916 TTFT(s)", "150 TTFT(s)", "w916 prefill(tok/s)", "150 prefill(tok/s)", "差异"],
          rows, fmts=["@", "0", "0.000", "0.000", "0.0", "0.0", "0.0%"])
for i in range(len(rows)):
    c = ws.cell(row=start + 1 + i, column=7)
    c.fill = PatternFill("solid", fgColor=RED if (c.value or 0) < -0.2 else YELLOW if (c.value or 0) < -0.05 else GREEN)
note(ws, r, "说明：6.4k 档 w916 偏低 35%，与短输入 TTFT 偏慢同源，倾向“引擎未充分热身/对应 shape 未编译缓存”，建议预热后复测。", 7)

# ============ 6. 分析 ============
ws = sheet("6.根因分析", [26, 26, 40])
r = band(ws, 1, "差异根因分析（现象 → 归因 → 证据）")
rows = [
    ("解码速度差 ≤2%", "算力与量化路径一致", "两机镜像/vLLM 版本/KV cache/启动参数完全相同，MTP+Engram 均生效"),
    ("短输入 TTFT +46%", "CPU 调度 + 引擎冷态", "w916 64 核 vs 150 128 核；w916 引擎运行 1 小时 vs 150 3 天"),
    ("并发 16/32 吞吐 −11%/−5.6%", "CPU 侧批处理能力", "单请求解码持平（50.5 vs 50.2、42.2 vs 41.9），聚合才落后 → 调度而非 NPU"),
    ("并发 64：p95 +50%、吞吐 −27%", "超过 max-num-seqs 后排队+抢占", "TTFT p95 11.41s vs 7.61s，墙钟 15.2s vs 11.1s；两机同参数，仅 CPU 不同"),
    ("冷 prefill 6.4k −35%，长档 −3~4%", "首形状 JIT/冷缓存", "26k/52.8k 档已收敛到 −3~4%，说明差距随预热收敛"),
    ("同机资源争用", "TTS(24.6G)/ASR(46.7G)/render(40.2G) 常驻", "w916 四服务同机；150 亦多服务并存但 128 核余量更大"),
]
r = table(ws, r, ["现象", "归因", "证据"], rows, fmts=["@", "@", "@"])
r += 1
r = band(ws, r, "对业务链路的影响测算（主持场景）", 3, 12)
r = table(ws, r, ["链路环节", "预算 / 实测", "说明"],
          [["TTS 预缓冲", "1.92s（omni_tts_prebuffer_sec）", "固定配置，两机一致"],
           ["render 首片", "1.28s 分片，热态 0.88s/46 帧", "w916 卡3 独占，实测优于 150 demo 记录"],
           ["LLM TTFT", "w916 0.388s / 150 0.266s", "占链路预算 <10%，差值 0.12s 不构成瓶颈"],
           ["LLM 生成", "88–106 tok/s", "与 150 持平，长句生成时间一致"]],
          fmts=["@", "@", "@"])

# ============ 7. 结论与建议 ============
ws = sheet("7.结论与建议", [10, 34, 30, 22, 12])
r = band(ws, 1, "结论与后续建议（按性价比排序）")
rows = [
    ("1", "正式启用前做一次引擎预热（覆盖 1/4/8/16/32 并发各打若干轮）", "让 cudagraph 与 kernel 缓存全命中", "预计 TTFT 收敛到 150 水平（0.27s 级）", "低（10 分钟）"),
    ("2", "维持 max-num-seqs=32 作为默认；如要扛 64 并发改为 64", "KV 25.05GiB，128 tok/请求下内存充足", "消除排队长尾，p95 由 11.4s 显著下降；单请求 TPOT 略升", "低（改一行 + 冷启 10 分钟）"),
    ("3", "高并发或多路主持：加第二张卡起第二个 LLM 实例", "需重新分配四卡（现为 LLM/TTS/ASR/render 各一张）", "聚合吞吐近线性提升，单请求延迟不退化", "中（需一张空卡）"),
    ("4", "长期方案：换 128 核机型（对齐 150）", "CPU 是当前唯一结构性差异", "TTFT 与聚合吞吐同时收敛", "高（硬件）"),
    ("5", "不要把 render/ASR/TTS 与 LLM 挤在同一台 CPU 资源紧张的机器上", "四服务常驻会与 LLM 抢 CPU", "减少并发下的长尾", "中"),
    ("6", "不要改动的参数", "max-model-len 131072 / util 0.90 / MTP(2) / Engram / prefix caching / FULL_DECODE_ONLY", "这些组合已与 150 表现一致，改动风险大于收益", "—"),
]
r = table(ws, r, ["序", "建议", "依据", "预期收益", "成本"], rows, fmts=["@", "@", "@", "@", "@"])
r += 1
r = band(ws, r, "验收判定（当前状态下）", 5, 12)
r = table(ws, r, ["维度", "判定", "依据"],
          [["生成性能", "通过", "解码 88–106 tok/s，与 150 差距 ≤2%"],
           ["单请求延迟", "有条件通过", "TTFT 0.388s（150 0.266s），预热后应可收敛"],
           ["并发（≤32）", "通过", "聚合 857 tok/s，单请求解码 42 tok/s 健康"],
           ["并发（64）", "不通过（需扩容）", "p95 11.4s、吞吐 539 tok/s，−27% vs 150"],
           ["长上下文", "通过", "52.8k token prefill 5.77s，KV 25.05GiB 与 150 相同"]],
          fmts=["@", "@", "@"])

# ============ 8. 原始数据 ============
ws = sheet("8.原始数据", [18, 12, 12, 12, 12, 12, 12, 12, 12, 14])
r = band(ws, 1, "原始结果（每场景 p50/p95/min/max）")
rows = []
for host, D in (("w916", W), ("150", R)):
    for k, v in D["scenarios"].items():
        rows.append([host, k, v["prompt_tok"], v["out_tok"],
                     round(v["ttft_s"]["p50"], 3), round(v["ttft_s"]["p95"], 3),
                     round(v["ttft_s"]["min"], 3), round(v["ttft_s"]["max"], 3),
                     round(v["decode_tps"]["p50"], 1), round(v["total_s"]["p50"], 2)])
r = table(ws, r, ["主机", "场景", "输入tok", "输出tok", "TTFT p50", "TTFT p95", "TTFT min", "TTFT max", "解码 p50(tok/s)", "总耗时 p50(s)"],
          rows, fmts=["@", "@", "0", "0", "0.000", "0.000", "0.000", "0.000", "0.0", "0.00"])
r += 1
r = band(ws, r, "并发明细（每档 p50/p95 与单请求 TTFT 采样）", 10, 12)
rows = []
for host, D in (("w916", CW), ("150", CR)):
    for conc, v in D["levels"].items():
        pts = v["per_request_ttft"]
        rows.append([host, int(conc), v["n_ok"], round(v["ttft_p50"], 3), round(v["ttft_p95"], 3),
                     round(v["decode_p50"], 1), round(v["wall_p50"], 2),
                     round(min(pts), 3) if pts else None, round(max(pts), 3) if pts else None,
                     " ".join(f"{x:.2f}" for x in pts[:8]) + (" …" if len(pts) > 8 else "")])
r = table(ws, r, ["主机", "并发", "成功数", "TTFT p50", "TTFT p95", "解码 p50", "墙钟(s)", "TTFT min", "TTFT max", "TTFT 采样(前8)"],
          rows, fmts=["@", "0", "0", "0.000", "0.000", "0.0", "0.00", "0.000", "0.000", "@"])

# ============ 9. 口径与复现 ============
ws = sheet("9.口径与复现", [22, 70])
r = band(ws, 1, "测试口径、复现方式与局限")
items = [
    ("指标定义", "TTFT = 首字节到首个非空 delta 的耗时；解码 tok/s = completion_tokens /（总耗时 − TTFT）；聚合吞吐 = 并发数 × 128 tok / 单轮墙钟"),
    ("请求参数", "temperature=0（贪心）、enable_thinking=false（关闭思维链）、ignore_eos=true（固定输出长度，避免提前 EOS 失真）、stream_options.include_usage=true（取服务端真实 token 计数）"),
    ("每档轮次", "单请求场景 A 5 轮 / B 3 轮 / C 2 轮 / D–H 1–2 轮；并发场景 w916 2 轮、150 1 轮"),
    ("前缀缓存", "两机均开 --enable-prefix-caching；场景 A–H 共用前缀，故其长输入 TTFT 为缓存命中路径；真实 prefill 由随机前缀脚本单独测量"),
    ("数据文件", "bench-w916/150-20261208.json（单请求+并发 4/8）、conc-w916/150-20261208.json（并发 16/32/64）、prefill 结果内联于 5.冷prefill 表"),
    ("复现命令", "BASE=http://127.0.0.1:18010/v1 TAG=w916 python3 deploy/agent/bench_qwen4.py；CONC_LEVELS=16,32,64 python3 deploy/agent/conc_bench.py；python3 deploy/agent/prefill_bench.py"),
    ("局限", "未测 131072 极限上下文；未测 30 分钟以上长稳；未压测 tool-call 路径；150 为现网共享机，测试瞬间可能有其他负载，对照数字仅作参考"),
    ("口径修正", "初版聚合吞吐把多轮 token 累计到单轮墙钟（虚高约 2 倍），已改为“每轮 token / 每轮墙钟，多轮取平均”，本报告全部为修正后数值"),
]
r = table(ws, r, ["项", "内容"], [list(i) for i in items], fmts=["@", "@"])

book.remove(book["Sheet"])
out = "/root/kunyu-app/deploy/docs/A924-QWEN4-W916-BENCH-20261208.xlsx"
book.save(out)
print("saved", out)
