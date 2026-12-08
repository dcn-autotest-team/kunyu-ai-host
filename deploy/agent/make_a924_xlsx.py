#!/usr/bin/env python3
"""A924 鲲语性能测试报告生成器（专业排版版）。

数据源：deploy/docs/bench-*.json、conc-*.json（或 /tmp 同名文件）。
依赖：openpyxl（可 pip install --target=/tmp/xlsxlib openpyxl 后用 PYTHONPATH 运行）。
用法：PYTHONPATH=/tmp/xlsxlib ./venv/bin/python deploy/agent/make_a924_xlsx.py
"""
import json, os
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.worksheet.properties import PageSetupProperties

ID = "A924"; DATE = "2026-12-08"
FONT = "Microsoft YaHei"
NAVY, BLUE, MID, LIGHT, GREY, WHITE = "1F3864", "2E5C8A", "4472C4", "DDEBF7", "F2F2F2", "FFFFFF"
GREEN, RED, AMBER, PALE_GREEN, PALE_RED, PALE_AMBER = "2E7D32", "C00000", "B26B00", "C6EFCE", "FFC7CE", "FFEB9C"
thin = Side(style="thin", color="BFBFBF")
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)
F_TITLE = Font(name=FONT, size=18, bold=True, color=WHITE)
F_SUB = Font(name=FONT, size=11, color="404040")
F_BAND = Font(name=FONT, size=12, bold=True, color=WHITE)
F_H = Font(name=FONT, size=10, bold=True, color=WHITE)
F_B = Font(name=FONT, size=10)
F_S = Font(name=FONT, size=9, color="595959")
F_KPI_V = Font(name=FONT, size=16, bold=True, color=NAVY)
F_KPI_L = Font(name=FONT, size=9, color="595959")

def P(name):
    here = os.path.dirname(os.path.abspath(__file__))
    for base in (here, os.path.join(here, "..", "docs"), "/tmp"):
        p = os.path.join(base, name)
        if os.path.exists(p):
            return p
    raise SystemExit(f"缺数据文件 {name}")

W = json.load(open(P("bench-w916-20261208.json"), encoding="utf-8"))
R = json.load(open(P("bench-150-20261208.json"), encoding="utf-8"))
CW = json.load(open(P("conc-w916-20261208.json"), encoding="utf-8"))
CR = json.load(open(P("conc-150-20261208.json"), encoding="utf-8"))
PFW = {"4096": (6462, 0.974, 6637.5), "16384": (26007, 2.720, 9584.3), "32768": (52861, 5.770, 9159.0)}
PFR = {"4096": (6564, 0.638, 10290.1), "16384": (27030, 2.707, 9984.9), "32768": (51223, 5.426, 9439.8)}

book = Workbook()

def mk(name, widths, tab=NAVY, landscape=True):
    ws = book.create_sheet(name)
    ws.sheet_properties.tabColor = tab
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 90
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    if landscape:
        ws.page_setup.orientation = "landscape"
        ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0
        ws.print_options.horizontalCentered = True
    ws.oddFooter.center.text = f"{ID} · 鲲语 w916 Qwen4 性能测试报告 · 第 &P / &N 页"
    ws.oddFooter.center.size = 8
    return ws

def band(ws, row, text, span, size=12):
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=span)
    c = ws.cell(row=row, column=1, value=text)
    c.font = F_TITLE if size >= 16 else F_BAND
    c.fill = PatternFill("solid", fgColor=NAVY)
    c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[row].height = 34 if size >= 16 else 24
    return row + 1

def table(ws, row, headers, rows, fmts=None, freeze=False, widths_first=None):
    for j, h in enumerate(headers, 1):
        c = ws.cell(row=row, column=j, value=h)
        c.font = F_H; c.fill = PatternFill("solid", fgColor=BLUE)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = BORDER
    ws.row_dimensions[row].height = 30
    if freeze:
        ws.freeze_panes = ws.cell(row=row + 1, column=2)
    r = row + 1
    for data in rows:
        for j, v in enumerate(data, 1):
            c = ws.cell(row=r, column=j, value=v)
            c.font = F_B; c.border = BORDER
            c.alignment = Alignment(horizontal="center" if j > 1 else "left", vertical="center", wrap_text=True)
            if fmts and j - 1 < len(fmts) and fmts[j - 1]:
                c.number_format = fmts[j - 1]
            if r % 2 == 0:
                c.fill = PatternFill("solid", fgColor=GREY)
        r += 1
    return r

def note(ws, row, text, span, height=None):
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=span)
    c = ws.cell(row=row, column=1, value=text)
    c.font = F_S; c.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True, indent=1)
    if height:
        ws.row_dimensions[row].height = height
    return row + 1

def mark(cell, good):
    cell.fill = PatternFill("solid", fgColor=PALE_GREEN if good else PALE_RED)

def pct(a, b):
    return (a - b) / b if b else None

def kpi(ws, row, col, label, value, delta=None, span=2):
    ws.merge_cells(start_row=row, start_column=col, end_row=row, end_column=col + span - 1)
    c = ws.cell(row=row, column=col, value=label)
    c.font = F_KPI_L; c.fill = PatternFill("solid", fgColor=LIGHT)
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws.merge_cells(start_row=row + 1, start_column=col, end_row=row + 1, end_column=col + span - 1)
    v = ws.cell(row=row + 1, column=col, value=value)
    v.font = F_KPI_V; v.fill = PatternFill("solid", fgColor=WHITE)
    v.alignment = Alignment(horizontal="center", vertical="center")
    if delta is not None:
        d = ws.cell(row=row + 2, column=col, value=delta)
        ws.merge_cells(start_row=row + 2, start_column=col, end_row=row + 2, end_column=col + span - 1)
        d.font = Font(name=FONT, size=9, bold=True, color=RED if delta.startswith("+") else GREEN)
        d.fill = PatternFill("solid", fgColor=WHITE)
        d.alignment = Alignment(horizontal="center", vertical="center")
    for rr in range(row, row + (3 if delta is not None else 2)):
        for cc in range(col, col + span):
            ws.cell(row=rr, column=cc).border = BORDER
    return row + (4 if delta is not None else 3)

# ============ 1. 封面 ============
ws = mk("1.封面", [4, 26, 26, 26, 20], tab=NAVY)
ws.row_dimensions[1].height = 30
r = band(ws, 3, "鲲语 · Qwen4-35B-A3B-w4a8 性能测试报告", 4, 18)
ws.row_dimensions[4].height = 8
for cc in range(1, 5):   # 标题下方装饰条
    bar_cell = ws.cell(row=4, column=cc, value=None)
    bar_cell.fill = PatternFill("solid", fgColor=MID)
meta = [
    ("报告编号", ID), ("报告日期", DATE), ("测试类型", "性能基准测试（单请求 / 并发 / 长上下文 / 冷 prefill）"),
    ("被测环境", "w916 · 192.168.41.54 · openEuler 24.03 · 4×910B4"),
    ("对照环境", "150 · 192.168.41.150 · Ubuntu 22.04 · 8×910B4"),
    ("被测模型", "Qwen4-35B-A3B-w4a8（46G / 14 shard，单卡 TP1）"),
    ("推理栈", "vLLM-ascend 0.1.dev7496 / CANN 9.3.0 / 驱动 26.2.rc1"),
    ("数据口径", "temperature=0、关闭思维链、ignore_eos 固定输出、服务端 usage 计数"),
    ("结论摘要", "生成性能与 150 持平（≤2%）；TTFT 与并发吞吐落后，主因 CPU 64 vs 128 核"),
]
r = 6
for k, v in meta:
    ws.cell(row=r, column=2, value=k).font = Font(name=FONT, size=10, bold=True, color=NAVY)
    ws.cell(row=r, column=2).alignment = Alignment(vertical="center")
    ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=4)
    c = ws.cell(row=r, column=3, value=v); c.font = F_B
    c.alignment = Alignment(vertical="center", wrap_text=True)
    for cc in (2, 3, 4):
        ws.cell(row=r, column=cc).border = BORDER
    ws.row_dimensions[r].height = 26
    r += 1
ws.row_dimensions[r].height = 16
r = band(ws, r, "配套文档", 4, 12)
for line in ["Markdown 版：deploy/docs/QWEN4-W916-BENCH-20261208.md",
             "踩坑与部署：deploy/docs/AI-DEPLOY-PLAYBOOK-20261208.md",
             "压测脚本：deploy/agent/bench_qwen4.py · conc_bench.py · prefill_bench.py",
             "原始数据：deploy/docs/bench-*.json · conc-*.json"]:
    r = note(ws, r, line, 4)

# ============ 2. 摘要 ============
ws = mk("2.摘要", [24, 14, 14, 12, 40], tab=MID)
r = band(ws, 1, "一、关键指标（w916 vs 150）", 5, 16)
base = r + 1
kpis = [("解码速度 tok/s", "106.4", "-1.9%", 1), ("TTFT 短输入 s", "0.388", "+45.9%", 2),
        ("32 并发聚合 tok/s", "857", "-5.6%", 3), ("64 并发聚合 tok/s", "539", "-26.9%", 4),
        ("冷 prefill 52.8k", "9,159", "-3.0%", 5), ("KV cache", "25.05 GiB", "一致", 1)]
row2 = r
for i, (l, v, d, col) in enumerate(kpis[:3]):
    kpi(ws, row2, 1 + (i * 5 if False else i * 0 + i * 1), l, v, d) if False else None
# KPI 卡片（3 列一行，占 A/B/C 区）
kpi(ws, row2, 1, kpis[0][0], kpis[0][1], kpis[0][2], span=2)
kpi(ws, row2, 3, kpis[1][0], kpis[1][1], kpis[1][2], span=2)
r2 = row2
row3 = r2 + 4
kpi(ws, row3, 1, kpis[2][0], kpis[2][1], kpis[2][2], span=2)
kpi(ws, row3, 3, kpis[3][0], kpis[3][1], kpis[3][2], span=2)
kpi(ws, row3, 5, kpis[5][0], kpis[5][1], "一致", span=1)
r = row3 + 4
r = band(ws, r, "二、指标对照表", 5, 12)
r = table(ws, r, ["指标", "w916", "150（对照）", "差异", "评价"],
          [["解码速度（中段生成，tok/s）", 106.4, 108.5, "-1.9%", "同一水平（≤2%）"],
           ["TTFT（短问答，s）", 0.388, 0.266, "+45.9%", "w916 慢 0.12s，预热后应收敛"],
           ["TTFT（4k 输入，s）", 0.399, 0.365, "+9.3%", "接近"],
           ["TTFT（16k 输入，s）", 0.431, 0.676, "-36.2%", "w916 更优（缓存命中态）"],
           ["聚合吞吐（16 并发）", 554.3, 623.7, "-11.1%", "CPU 调度差异"],
           ["聚合吞吐（32 并发）", 857.4, 908.4, "-5.6%", "最优工作点"],
           ["聚合吞吐（64 并发）", 539.3, 737.5, "-26.9%", "超 max-num-seqs 后长尾放大"],
           ["冷 prefill（52.8k tok/s）", 9159.0, 9439.8, "-3.0%", "同量级"],
           ["冷 prefill（6.4k tok/s）", 6637.5, 10290.1, "-35.5%", "首形状未热，建议预热复测"],
           ["KV cache", "25.05 GiB", "25.05 GiB", "一致", "参数与显存分配一致"]],
          fmts=["@", "0.0##", "0.0##", "@", "@"], freeze=True)
r += 1
r = band(ws, r, "三、核心判断", 5, 12)
for b in ["① 生成能力达标：解码 88–106 tok/s，与 150 现网差 ≤2%，MTP 投机解码 + Engram CPU offload 正常生效。",
          "② 差距集中在首字与并发：短输入 TTFT +46%；16/32/64 并发聚合吞吐落后 5.6%–27%。",
          "③ 非 NPU 算力问题：两机镜像/vLLM/KV cache/启动参数完全一致，差异来自 CPU（64 vs 128 核）与同机四服务争用。",
          "④ 预热态差异：w916 引擎运行 1 小时、150 已 3 天，解释短输入 TTFT 与 6.4k prefill 首点偏差。",
          "⑤ 业务影响有限：链路预算 TTS 预缓冲 1.92s + render 分片 1.28s，LLM 多 0.12–0.6s 不构成端到端瓶颈。"]:
    r = note(ws, r, b, 5, 30)

# ============ 3. 测试环境 ============
ws = mk("3.测试环境", [22, 34, 34, 16], tab=BLUE)
r = band(ws, 1, "一、主机与硬件环境", 4, 16)
rows = [
    ("主机名 / IP", "localhost.localdomain / 192.168.41.54", "kuntai / 192.168.41.150", ""),
    ("服务器型号", "KunTai 系列（SMBIOS 未烧录，显示 To be filled by O.E.M.）",
     "KunTai R624 K2（Kunpeng 920 平台，2 路 CPU，Hi171x BMC）", "150 已确认，w916 未烧录"),
    ("操作系统", "openEuler 24.03 (LTS-SP2)", "Ubuntu 22.04 LTS", ""),
    ("内核", "6.6.0-98.0.0.103.oe2403sp2.aarch64", "5.15.0-25-generic", ""),
    ("CPU 型号 / 核数", "Kunpeng-920 2.6GHz / 64 核（32 核×2 路）", "Kunpeng-920 / 128 核（64 核×2 路）", "★ 关键差异（核数 1:2）"),
    ("内存", "250 GB（可用 ~175 GB）", "1005 GB", ""),
    ("NPU 板卡型号", "Atlas 300I A2（300IA2），板卡 Part No. IT22PDHC（4 张）",
     "Atlas 300I A2（300IA2），板卡 Part No. IT22PDHC（8 张）", "同型号板卡，数量不同"),
    ("NPU 芯片 / 数量", "Ascend 910B4-1，4 颗（每卡 1 颗，单芯片 HBM 64GB）",
     "Ascend 910B4-1，8 颗（每卡 1 颗，单芯片 HBM 64GB）", "★ 芯片数 4 vs 8"),
    ("NPU 卡序列号（示例）", "10262A590819 / 10262A438147 / 10262A590821 / 10262A438196",
     "1025AC768597 / 1025AC768624 / 1025AC768618 / …（共 8 张）", "均单卡单芯片（lib 侧 8/4 个独立板卡序列号）"),
    ("NPU 健康状态", "4/4 OK，温度 35–36℃，功耗 70–74W", "8/8 OK", ""),
    ("驱动版本", "26.2.rc1", "26.2.rc1", "一致"),
    ("固件版本", "9.2.0.2.200", "9.2.0.2.200", "一致"),
    ("容器运行时", "Docker 25.0.3", "Docker 29.1.3", "版本不同，不影响推理"),
    ("管理网络", "1 GbE（enp125s0f4）", "多口 10/25 GbE", ""),
    ("数据盘", "/data 7.3T（xfs，已写 fstab）", "/mnt/data1 1.8T", ""),
    ("同机其他负载", "TTS / ASR / render 三容器 + 他人业务容器", "现网应用 + 多服务", "★ 影响并发"),
]
r = table(ws, r, ["项目", "w916（被测）", "150（对照）", "差异标注"], rows, fmts=["@", "@", "@", "@"], freeze=True)
for rr in range(r - len(rows), r):
    c = ws.cell(row=rr, column=4)
    if c.value and "★" in str(c.value):
        c.fill = PatternFill("solid", fgColor=PALE_AMBER)
KEYWORDS = ("KunTai R624 K2", "Atlas 300I A2", "Ascend 910B4-1", "Kunpeng-920")
for row_cells in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=4):
    for cell in row_cells:
        if isinstance(cell.value, str) and any(k in cell.value for k in KEYWORDS):
            cell.font = Font(name=FONT, size=10, bold=True, color=NAVY)

r += 1
r = band(ws, r, "二、部署拓扑（w916 四卡）", 4, 12)
ws.print_title_rows = "1:2"
r = note(ws, r, "四张物理卡均为 Atlas 300I A2（板卡 IT22PDHC），每卡 1 颗 Ascend 910B4-1，单芯片 HBM 64GB。", 4, 20)
r = table(ws, r, ["服务", "卡 / 端口", "镜像", "资源占用"],
          [["LLM Qwen4-35B-A3B-w4a8", "卡 0 / 18010", "vllm-ascend:qwen4-35b-a3b", "HBM 58.8 GB / KV 25.05 GiB"],
           ["TTS Qwen3-TTS-1.7B", "卡 1 / 8002", "vllm-omni:v0.20.0", "HBM 24.6 GB"],
           ["ASR Qwen3-ASR-1.7B", "卡 2 / 8001", "vllm-ascend:v0.23.0", "HBM 46.7 GB"],
           ["render MuseTalk", "卡 3 / 18830", "kunyu-render:rehearsal", "HBM 40.2 GB"],
           ["kunyu-app", "8010 (HTTPS)", "宿主 venv（systemd）", "CPU 侧 / 自签证书 SAN=IP"]],
          fmts=["@", "@", "@", "@"])
r += 1
r = band(ws, r, "三、测试约束与说明", 4, 12)
for line in ["· 150 为现网共享机，测试期间可能有其他业务流量；对照数字仅作参考。",
             "· 150 每档并发仅跑 1 轮以减少对现网影响；w916 跑 2 轮。",
             "· 两机 LLM 均开启 prefix caching，场景 A–H 共用前缀，故长输入 TTFT 属缓存命中路径；真实 prefill 见「7.冷prefill」。",
             "· 未测 131072 极限上下文、30 分钟以上长稳、tool-call 路径。"]:
    r = note(ws, r, line, 4, 22)

# ============ 4. 版本信息 ============
ws = mk("4.版本信息", [24, 34, 34, 14], tab=BLUE)
r = band(ws, 1, "一、软件组件版本矩阵", 4, 16)
rows = [
    ("推理镜像（LLM）", "quay.io/ascend/vllm-ascend:qwen4-35b-a3b（ID sha256:0e8b443dc96e，23.7GB）",
     "同镜像（ID sha256:bd18973e7c91，150 侧原始构建）", "同一构建谱系（vllm/torch 版本一致）"),
    ("vLLM", "0.1.dev1+g65ada0c40", "0.1.dev1+g65ada0c40", "一致"),
    ("vLLM-Ascend", "0.1.dev7496+g1557e5b95", "0.1.dev7496+g1557e5b95", "一致"),
    ("transformers", "5.19.0", "5.19.0", "一致"),
    ("torch", "2.10.0+cpu", "2.10.0+cpu", "一致"),
    ("torch_npu", "2.10.0.post7", "2.10.0.post7", "一致"),
    ("CANN（容器内）", "9.3.0（/usr/local/Ascend/cann）", "9.3.0", "一致"),
    ("CANN（宿主 toolkit）", "ascend-toolkit 8.3.RC1", "ascend-toolkit（与容器分离）", "容器自带 CANN，不受宿主影响"),
    ("TTS 镜像", "quay.io/ascend/vllm-omni:v0.20.0（17.1GB）", "同左", "一致"),
    ("ASR 镜像", "quay.io/ascend/vllm-ascend:v0.23.0（17.9GB）", "quay.nju.edu.cn/ascend/vllm-ascend:nightly-main-openeuler", "w916 用 v0.23.0（CANN 9.1，实测可用）"),
    ("render 镜像", "kunyu-render:rehearsal（17.4GB）", "kunyu-render:rehearsal", "一致"),
    ("NPU 板卡 / 芯片", "Atlas 300I A2（IT22PDHC）/ Ascend 910B4-1", "Atlas 300I A2（IT22PDHC）/ Ascend 910B4-1", "同型号板卡与芯片"),
]
r = table(ws, r, ["组件", "w916", "150", "一致性判定"], rows, fmts=["@", "@", "@", "@"], freeze=True)
for rr in range(r - len(rows), r):
    c = ws.cell(row=rr, column=4)
    if c.value != "一致":
        c.fill = PatternFill("solid", fgColor=PALE_AMBER)
r += 1
r = band(ws, r, "二、模型与关键参数", 4, 12)
r = table(ws, r, ["项", "w916", "150", "说明"],
          [["模型目录", "/data/kunyu/models/Qwen4-35B-A3B-w4a8", "/mnt/data1/models/Qwen4-35B-A3B-w4a8", "路径不同，内容一致"],
           ["权重体积 / 分片", "46 GB / 14 个 safetensors", "46 GB / 14 个", "一致"],
           ["TP / 上下文", "tensor-parallel-size 1 / max-model-len 131072", "同左", "单卡即可承载（非 8 卡依赖）"],
           ["并发上限", "max-num-seqs 32 / max-num-batched-tokens 8192", "同左", "64 并发会排队"],
           ["显存利用", "gpu-memory-utilization 0.90", "同左", "KV 25.05 GiB"],
           ["加速项", "MTP speculation(2) / Engram cpu_offload / FULL_DECODE_ONLY / async-scheduling / prefix caching", "同左", "均已生效（日志可见 AscendQwen4ExpMTP）"],
           ["环境补充", "HCCL_SOCKET_IFNAME=lo（本机 L2 端口 DOWN，必需）", "未设置（8 卡机自动选口成功）", "唯一参数差异"]],
          fmts=["@", "@", "@", "@"])
r += 1
r = band(ws, r, "三、被测应用版本", 4, 12)
r = table(ws, r, ["项", "w916", "150", "说明"],
          [["应用代码", "同步自 150 工作区（HEAD 1f8b1e6 + 未提交改动）", "git HEAD 247ef5c（含 A924 文档）", "代码一致，w916 未纳入 git"],
           ["VERSION", "v0.2.0（沿用 150 发布号）", "v0.2.0", "一致"],
           ["启动方式", "systemd kunyu-app.service（日志 journal）", "同左", "SELinux 下不用 append:"],
           ["HTTPS 证书", "自签 SAN=IP:192.168.41.54，有效期至 2029-12-07", "自签 SAN=IP:192.168.41.150", "必须带 SAN"]],
          fmts=["@", "@", "@", "@"])

# ============ 5. 单请求性能 ============
ws = mk("5.单请求性能", [20, 12, 12, 14, 14, 11, 16, 16, 11, 15, 15], tab=MID)
r = band(ws, 1, "单请求延迟与解码速度（p50；temperature=0；关闭思维链；ignore_eos 固定输出）", 11, 16)
name_map = {"A_短问答": "A 短问答", "B_中段生成": "B 中段生成", "C_长输出": "C 长输出(1024)",
            "D_长输入4k": "D 长输入 4k", "E_长输入16k": "E 长输入 16k", "H_长输入32k": "H 长输入 32k"}
rows = []
for k, label in name_map.items():
    a, b = W["scenarios"][k], R["scenarios"][k]
    rows.append([label, a["prompt_tok"], a["out_tok"], round(a["ttft_s"]["p50"], 3), round(b["ttft_s"]["p50"], 3),
                 pct(a["ttft_s"]["p50"], b["ttft_s"]["p50"]), round(a["decode_tps"]["p50"], 1), round(b["decode_tps"]["p50"], 1),
                 pct(a["decode_tps"]["p50"], b["decode_tps"]["p50"]), round(a["total_s"]["p50"], 2), round(b["total_s"]["p50"], 2)])
start = r
r = table(ws, r, ["场景", "输入 tok", "输出 tok", "w916 TTFT(s)", "150 TTFT(s)", "TTFT 差",
                  "w916 解码(tok/s)", "150 解码(tok/s)", "解码差", "w916 总耗时(s)", "150 总耗时(s)"],
          rows, fmts=["@", "0", "0", "0.000", "0.000", "0.0%", "0.0", "0.0", "0.0%", "0.00", "0.00"], freeze=True)
for i in range(len(rows)):
    c1 = ws.cell(row=start + 1 + i, column=6)
    mark(c1, (c1.value or 0) < 0.2)
    c2 = ws.cell(row=start + 1 + i, column=9)
    mark(c2, abs(c2.value or 0) < 0.03)
r += 1
def bar(ws, row, title, c1, c2, ytitle):
    ch = BarChart(); ch.type = "col"; ch.title = title; ch.style = 10
    ch.y_axis.title = ytitle; ch.height = 8.5; ch.width = 18
    ch.dataLabels = DataLabelList(); ch.dataLabels.showVal = True; ch.dataLabels.numFmt = "0.0##"
    ch.legend.position = "b"
    data = Reference(ws, min_col=c1, max_col=c2, min_row=start, max_row=start + 6)
    ch.add_data(data, titles_from_data=True)
    ch.set_categories(Reference(ws, min_col=1, min_row=start + 1, max_row=start + 6))
    for s, color in zip(ch.series, (MID, "A6A6A6")):
        s.graphicalProperties.solidFill = color
    ws.add_chart(ch, f"A{row}")
    return row + 18
r = bar(ws, r, "TTFT 对比（秒，越低越好）", 4, 5, "秒")
r = bar(ws, r, "解码速度对比（tok/s，越高越好）", 7, 8, "tok/s")

# ============ 6. 并发吞吐 ============
ws = mk("6.并发吞吐", [9, 14, 14, 15, 15, 13, 13, 12, 12, 11], tab=MID)
r = band(ws, 1, "并发吞吐（固定输出 128 tok / 输入≈180 tok；w916 2 轮，150 1 轮）", 10, 16)
cref = []
bw_, br_ = W["scenarios"]["B_中段生成"], R["scenarios"]["B_中段生成"]
cref.append([1, round(bw_["ttft_s"]["p50"], 3), round(br_["ttft_s"]["p50"], 3), round(bw_["decode_tps"]["p50"], 1), round(br_["decode_tps"]["p50"], 1),
             round(bw_["decode_tps"]["p50"], 1), round(br_["decode_tps"]["p50"], 1), round(bw_["total_s"]["max"], 2), round(br_["total_s"]["max"], 2), pct(bw_["decode_tps"]["p50"], br_["decode_tps"]["p50"])])
for key, conc in (("F_并发4", 4), ("G_并发8", 8)):
    a, b = W["scenarios"][key], R["scenarios"][key]
    wa, wb_ = a["total_s"]["max"], b["total_s"]["max"]
    aa, ab = conc * a["out_tok"] / wa, conc * b["out_tok"] / wb_
    cref.append([conc, round(a["ttft_s"]["p50"], 3), round(b["ttft_s"]["p50"], 3), round(a["decode_tps"]["p50"], 1), round(b["decode_tps"]["p50"], 1),
                 round(aa, 1), round(ab, 1), round(wa, 2), round(wb_, 2), pct(aa, ab)])
for conc in ("16", "32", "64"):
    a, b = CW["levels"][conc], CR["levels"][conc]; n = int(conc)
    aa, ab = n * 128 / a["wall_p50"], n * 128 / b["wall_p50"]
    cref.append([n, round(a["ttft_p50"], 3), round(b["ttft_p50"], 3), round(a["decode_p50"], 1), round(b["decode_p50"], 1),
                 round(aa, 1), round(ab, 1), round(a["wall_p50"], 2), round(b["wall_p50"], 2), pct(aa, ab)])
start = r
r = table(ws, r, ["并发", "w916 TTFT p50(s)", "150 TTFT p50(s)", "w916 单请求(tok/s)", "150 单请求(tok/s)",
                  "w916 聚合(tok/s)", "150 聚合(tok/s)", "w916 墙钟(s)", "150 墙钟(s)", "聚合差"],
          cref, fmts=["0", "0.000", "0.000", "0.0", "0.0", "0.0", "0.0", "0.00", "0.00", "0.0%"], freeze=True)
for i in range(len(cref)):
    c = ws.cell(row=start + 1 + i, column=10)
    mark(c, (c.value or 0) > -0.05)
    if cref[i][0] == 32:
        for j in range(1, 11):
            ws.cell(row=start + 1 + i, column=j).font = Font(name=FONT, size=10, bold=True, color=NAVY)
    if cref[i][0] == 64:
        ws.cell(row=start + 1 + i, column=1).fill = PatternFill("solid", fgColor=PALE_AMBER)
r += 1
r = note(ws, r, "注：64 并发 > max-num-seqs(32)，进入排队与抢占；150 每档 1 轮以减少现网影响。聚合吞吐 = 并发数 × 128 tok / 单轮墙钟。32 并发为最优工作点（加粗行）。", 10, 30)
r += 1
ch = LineChart(); ch.title = "TTFT 随并发变化（秒，越低越好）"; ch.style = 12; ch.height = 8.5; ch.width = 18
ch.y_axis.title = "秒"; ch.x_axis.title = "并发数"; ch.legend.position = "b"
ch.add_data(Reference(ws, min_col=2, max_col=3, min_row=start, max_row=start + len(cref)), titles_from_data=True)
ch.set_categories(Reference(ws, min_col=1, min_row=start + 1, max_row=start + len(cref)))
for s, color in zip(ch.series, (MID, "A6A6A6")):
    s.graphicalProperties.line.solidFill = color; s.smooth = False
ws.add_chart(ch, f"A{r}")
ch2 = LineChart(); ch2.title = "聚合吞吐随并发变化（tok/s，越高越好）"; ch2.style = 12; ch2.height = 8.5; ch2.width = 18
ch2.y_axis.title = "tok/s"; ch2.x_axis.title = "并发数"; ch2.legend.position = "b"
ch2.add_data(Reference(ws, min_col=6, max_col=7, min_row=start, max_row=start + len(cref)), titles_from_data=True)
ch2.set_categories(Reference(ws, min_col=1, min_row=start + 1, max_row=start + len(cref)))
for s, color in zip(ch2.series, (MID, "A6A6A6")):
    s.graphicalProperties.line.solidFill = color; s.smooth = False
ws.add_chart(ch2, f"A{r + 19}")

# ============ 7. 冷 prefill ============
ws = mk("7.冷prefill", [16, 18, 16, 16, 20, 20, 12], tab=MID)
r = band(ws, 1, "真实 prefill（随机前缀绕过 prefix cache，每次请求前缀唯一）", 7, 16)
rows = []
for k in ("4096", "16384", "32768"):
    pw, pr = PFW[k], PFR[k]
    rows.append([f"~{k}", pw[0], round(pw[1], 3), round(pr[1], 3), round(pw[2], 1), round(pr[2], 1), pct(pw[2], pr[2])])
start = r
r = table(ws, r, ["目标长度", "实际 prompt tok", "w916 TTFT(s)", "150 TTFT(s)", "w916 prefill(tok/s)", "150 prefill(tok/s)", "差异"],
          rows, fmts=["@", "0", "0.000", "0.000", "0.0", "0.0", "0.0%"], freeze=True)
for i in range(len(rows)):
    c = ws.cell(row=start + 1 + i, column=7); mark(c, (c.value or 0) > -0.08)
r += 1
r = note(ws, r, "解读：26k 与 52.8k 档两机差距仅 3–4%（同量级）；6.4k 档 w916 低 35.5%，与短输入 TTFT 偏慢同源，指向“引擎未充分预热/首形状未进缓存”，建议正式启用前预热后复测。", 7, 34)

# ============ 8. 根因分析 ============
ws = mk("8.根因分析", [26, 28, 46], tab=AMBER)
r = band(ws, 1, "差异根因分析（现象 → 归因 → 证据）", 3, 16)
rows = [
    ("解码速度差 ≤2%", "算力/量化路径一致", "镜像、vLLM(-ascend)、transformers、torch_npu、KV cache、启动参数完全相同；MTP 草稿模型 AscendQwen4ExpMTP 与 Engram offload 均生效"),
    ("短输入 TTFT +46%", "CPU 调度能力 + 引擎冷态", "w916 64 核 Kunpeng vs 150 128 核；w916 引擎运行 1 小时 vs 150 连续 3 天（kernel/形状缓存全热）"),
    ("并发 16/32 吞吐 −11%/−5.6%", "批处理与调度（CPU 侧）", "单请求解码持平（50.5 vs 50.2 / 42.2 vs 41.9），仅聚合落后，说明瓶颈不在 NPU 算力"),
    ("并发 64：p95 +50%、吞吐 −27%", "越过 max-num-seqs=32 的排队与抢占", "TTFT p95 11.41s vs 7.61s；单轮墙钟 15.19s vs 11.11s；两机同参数，仅 CPU 不同"),
    ("冷 prefill 6.4k −35%、长档 −3~4%", "首形状 JIT / 冷缓存", "26k、52.8k 档已收敛到 −3~4%，差距随预热收敛"),
    ("同机资源争用", "TTS/ASR/render 常驻抢 CPU", "w916 四服务同机（HBM 24.6/46.7/40.2GB），150 虽多服务但 128 核余量更大"),
]
r = table(ws, r, ["现象", "归因", "证据"], rows, fmts=["@", "@", "@"])
r += 1
r = band(ws, r, "对业务链路的影响测算（数字人主持场景）", 3, 12)
r = table(ws, r, ["链路环节", "预算 / 实测", "说明"],
          [["TTS 预缓冲", "1.92s（omni_tts_prebuffer_sec）", "固定配置，两机一致"],
           ["render 首片", "1.28s 分片，热态 0.88s 出 46 帧", "w916 卡 3 独占，实测优于 150 demo 记录"],
           ["LLM TTFT", "w916 0.388s / 150 0.266s", "占链路预算 <10%，差 0.12s 不构成瓶颈"],
           ["LLM 生成速度", "88–106 tok/s", "与 150 持平，长句生成时间一致"],
           ["并发承载", "≤32 并发健康（聚合 857 tok/s）", "实际主持为单路音视频 + 少量问答，余量充足"]],
          fmts=["@", "@", "@"])

# ============ 9. 执行记录 ============
ws = mk("9.执行记录", [10, 40, 22, 30], tab=AMBER)
r = band(ws, 1, "测试执行与验收记录（2026-12-08）", 4, 16)
rows = [
    ["1", "部署验收：五端点探活", "app 8010 / asr 8001 / tts 8002 / render 18830 / llm 18010", "全部 HTTP 200"],
    ["2", "TTS 真实合成（zh_meet_m01）", "POST /v1/audio/speech", "200，80,684 B wav（冷 48s / 热 4.9s）"],
    ["3", "render 真实出帧", "POST /render（用第 2 步音频）", "200，42 帧 / 1.68s 音频，热态 0.88s"],
    ["4", "LLM 问答（本地 Qwen4）", "POST /v1/chat/completions", "200，热态 0.83–1.0s"],
    ["5", "单请求基准 6 场景", "bench_qwen4.py", "全部成功，无错误"],
    ["6", "并发 4/8/16/32/64", "conc_bench.py + bench_qwen4.py", "全部成功，0 失败；64 并发出现排队"],
    ["7", "冷 prefill 3 档", "prefill_bench.py（随机前缀）", "全部成功"],
    ["8", "压测后服务健康复检", "五端点 + 日志异常扫描", "全 200；LLM 日志 0 异常（无 OOM/引擎重启）"],
    ["9", "150 对照（同脚本）", "150 现网 LLM 18010", "全部成功，作为性能基线"],
]
r = table(ws, r, ["#", "测试项", "方法/接口", "结果"], rows, fmts=["@", "@", "@", "@"], freeze=True)
for rr in range(r - len(rows), r):
    ws.cell(row=rr, column=4).fill = PatternFill("solid", fgColor=PALE_GREEN)

# ============ 10. 结论与建议 ============
ws = mk("10.结论与建议", [8, 34, 32, 26, 14], tab=GREEN)
r = band(ws, 1, "一、验收判定", 5, 16)
rows = [["生成性能", "通过", "解码 88–106 tok/s，与 150 差距 ≤2%", "—"],
        ["单请求延迟", "有条件通过", "TTFT 0.388s（150 0.266s）；预热后应可收敛", "预热 + 复测"],
        ["并发（≤32）", "通过", "聚合 857 tok/s，单请求解码 42 tok/s 健康", "—"],
        ["并发（64）", "不通过（需扩容）", "p95 11.4s、聚合 539 tok/s（−27% vs 150）", "max-num-seqs 或加卡"],
        ["长上下文", "通过", "52.8k token prefill 5.77s，KV 25.05GiB 与 150 相同", "—"]]
r = table(ws, r, ["维度", "判定", "依据", "后续动作"], rows, fmts=["@", "@", "@", "@"])
for rr in range(r - len(rows), r):
    c = ws.cell(row=rr, column=2)
    c.fill = PatternFill("solid", fgColor=PALE_GREEN if c.value == "通过" else PALE_AMBER if "有条件" in str(c.value) else PALE_RED)
r += 1
r = band(ws, r, "二、后续建议（按性价比排序）", 5, 12)
rows = [["1", "正式启用前做一次引擎预热（覆盖 1/4/8/16/32 并发各若干轮）", "让 cudagraph 与 kernel 缓存全命中", "TTFT 收敛至 150 水平（0.27s 级）", "低（10 分钟）"],
        ["2", "默认维持 max-num-seqs=32；若要扛 64 并发改为 64", "KV 25.05 GiB，128 tok/请求下内存充足", "消除排队长尾，p95 显著下降；单请求 TPOT 略升", "低（改一行+冷启 10 分钟）"],
        ["3", "高并发/多路主持：加第二张卡起第二个 LLM 实例", "现四卡为 LLM/TTS/ASR/render 各一", "聚合吞吐近线性提升，单请求延迟不退化", "中（需一张空卡）"],
        ["4", "长期：换 128 核机型（对齐 150）", "CPU 是当前唯一结构性差异", "TTFT 与聚合吞吐同时收敛", "高（硬件）"],
        ["5", "避免 LLM 与 TTS/ASR/render 挤在 CPU 紧张的同一台机", "四服务常驻占 CPU", "减少并发长尾", "中"],
        ["6", "不要改动：131072 / util 0.90 / MTP(2) / Engram / prefix caching / FULL_DECODE_ONLY", "已与 150 表现一致", "避免引入回归", "—"]]
r = table(ws, r, ["序", "建议", "依据", "预期收益", "成本"], rows, fmts=["@", "@", "@", "@", "@"])

# ============ 11. 原始数据 ============
ws = mk("11.原始数据", [8, 16, 11, 11, 12, 12, 12, 12, 14, 14], tab=GREY)
r = band(ws, 1, "一、单请求场景明细（含 p50/p95/min/max）", 10, 16)
rows = []
for host, D in (("w916", W), ("150", R)):
    for k, v in D["scenarios"].items():
        rows.append([host, k, v["prompt_tok"], v["out_tok"], round(v["ttft_s"]["p50"], 3), round(v["ttft_s"]["p95"], 3),
                     round(v["ttft_s"]["min"], 3), round(v["ttft_s"]["max"], 3), round(v["decode_tps"]["p50"], 1), round(v["total_s"]["p50"], 2)])
ws.print_title_rows = "1:2"
r = table(ws, r, ["主机", "场景", "输入tok", "输出tok", "TTFT p50", "TTFT p95", "TTFT min", "TTFT max", "解码 p50(tok/s)", "总耗时 p50(s)"],
          rows, fmts=["@", "@", "0", "0", "0.000", "0.000", "0.000", "0.000", "0.0", "0.00"], freeze=True)
r += 1
r = band(ws, r, "二、并发明细（含单请求 TTFT 采样）", 10, 12)
rows = []
for host, D in (("w916", CW), ("150", CR)):
    for conc, v in D["levels"].items():
        pts = v["per_request_ttft"]
        rows.append([host, int(conc), v["n_ok"], round(v["ttft_p50"], 3), round(v["ttft_p95"], 3), round(v["decode_p50"], 1),
                     round(v["wall_p50"], 2), round(min(pts), 3) if pts else None, round(max(pts), 3) if pts else None,
                     " ".join(f"{x:.2f}" for x in pts[:8]) + (" …" if len(pts) > 8 else "")])
r = table(ws, r, ["主机", "并发", "成功数", "TTFT p50", "TTFT p95", "解码 p50", "墙钟(s)", "TTFT min", "TTFT max", "TTFT 采样(前8)"],
          rows, fmts=["@", "0", "0", "0.000", "0.000", "0.0", "0.00", "0.000", "0.000", "@"], freeze=True)

# ============ 12. 口径与复现 ============
ws = mk("12.口径与复现", [20, 96], tab=GREY)
r = band(ws, 1, "测试口径、复现方式与局限", 2, 16)
rows = [["指标定义", "TTFT = 首字节到首个非空 delta 的耗时；解码 tok/s = completion_tokens /（总耗时 − TTFT）；聚合吞吐 = 并发数 × 128 tok / 单轮墙钟（多轮取平均）"],
        ["请求参数", "temperature=0（贪心）、enable_thinking=false（关闭思维链）、ignore_eos=true（固定输出长度，避免提前 EOS 失真）、stream_options.include_usage=true（取服务端真实 token 计数）"],
        ["每档轮次", "单请求：A 5 轮 / B 3 轮 / C 2 轮 / D–H 1–2 轮；并发：w916 2 轮、150 1 轮（减少现网影响）"],
        ["前缀缓存", "两机均开 --enable-prefix-caching；场景 A–H 共用前缀，长输入 TTFT 属缓存命中路径；真实 prefill 由随机前缀脚本单独测量（表 7）"],
        ["口径修正", "初版聚合吞吐把多轮 token 累计到单轮墙钟（虚高约 2 倍），已改为“每轮 token / 每轮墙钟，多轮取平均”；比例结论不变，本报告为修正后数值"],
        ["复现命令", "BASE=http://127.0.0.1:18010/v1 python3 deploy/agent/bench_qwen4.py；CONC_LEVELS=16,32,64 python3 deploy/agent/conc_bench.py；python3 deploy/agent/prefill_bench.py"],
        ["数据文件", "deploy/docs/bench-w916-20261208.json、bench-150-20261208.json、conc-w916-20261208.json、conc-150-20261208.json"],
        ["局限", "未测 131072 极限上下文；未测 30 分钟以上长稳与内存增长；未压测 tool-call 路径；150 为现网共享机，数字仅作参考"]]
r = table(ws, r, ["项", "内容"], rows, fmts=["@", "@"])
r += 2
r = note(ws, r, f"{ID} · 生成于 {DATE} · 生成器 deploy/agent/make_a924_xlsx.py", 2)

book.remove(book["Sheet"])
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "A924-QWEN4-W916-BENCH-20261208.xlsx")
book.save(os.path.abspath(out))
print("saved", os.path.abspath(out))
