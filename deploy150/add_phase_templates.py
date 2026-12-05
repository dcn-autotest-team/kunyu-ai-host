"""给六个环节加预填模板（神州鲲泰 2026 年工作总结）
注意：脚本内避免三引号互相嵌套，全部用单引号包裹的普通字符串
"""
import re

HTML = "/root/host-svc/static/index.html"
APP = "/root/host-svc/app.py"

# ── 1. 前端：环节模板 + 点击自动填入 ──
s = open(HTML, encoding="utf-8").read()

if "PHASE_TEMPLATES" in s:
    print("前端已有模板，跳过")
else:
    old_block = (
        '// ---------- 环节切换 ----------\n'
        '$("phases").addEventListener("click", e => {\n'
        '  const c = e.target.closest(".chip"); if (!c) return;\n'
        '  [...$("phases").children].forEach(x => x.classList.remove("on"));\n'
        '  c.classList.add("on"); phase = c.dataset.p;\n'
        '});'
    )
    new_block = (
        '// ---------- 环节切换 ----------\n'
        '// 神州鲲泰 2026 年工作总结 · 六环节预填模板\n'
        '// 依据：2026-09-18 昇腾950/鲲鹏950 新品发布；2026-10-29 8.7 亿 950DT 合同；\n'
        '//       2026-11 中国移动超节点集采（2048 张 950DT）；Token 工厂方案\n'
        'const PHASE_TEMPLATES = {\n'
        '  opening: "各位好，今天做神州鲲泰2026年工作总结。三个议题：产品矩阵、订单与集采、Token工厂。预计六十分钟，每项二十分钟。",\n'
        '  linking: "产品这块先到这里。接下来看订单：十月底我们签了8.7亿的950DT合同，是华为OEM品牌昇腾950DT的第一单。",\n'
        '  timing:  "这一项还剩五分钟。后面还有中国移动集采和Token工厂两块，请加快节奏。",\n'
        '  invite:  "张总，超节点这块您最清楚，PoD2000 A5单节点集成1024卡的技术细节，请您补充一下。",\n'
        '  summary: "刚才确认三件事：昇腾950系列四款产品全部发布、PoD2000 A5千卡MTBF三百小时领先业界25%、8.7亿合同已签。",\n'
        '  closing: "今天总结到这里。2027年重点是Token工厂方案落地和更多超节点集采，纪要我会后发群里。"\n'
        '};\n'
        'const PHASE_CTX = "神州鲲泰2026年工作总结会，约60分钟，20人，含产品/销售/交付三条线";\n'
        'let lastAuto = null;\n'
        '\n'
        '$("phases").addEventListener("click", e => {\n'
        '  const c = e.target.closest(".chip"); if (!c) return;\n'
        '  [...$("phases").children].forEach(x => x.classList.remove("on"));\n'
        '  c.classList.add("on"); phase = c.dataset.p;\n'
        '  const box = $("txt");\n'
        '  const tpl = PHASE_TEMPLATES[phase] || "";\n'
        '  if (!box.value.trim() || box.value === lastAuto) {\n'
        '    box.value = tpl; lastAuto = tpl;\n'
        '  }\n'
        '});\n'
        '\n'
        'window.addEventListener("load", () => {\n'
        '  const box = $("txt");\n'
        '  if (box && !box.value.trim()) {\n'
        '    box.value = PHASE_TEMPLATES.opening; lastAuto = PHASE_TEMPLATES.opening;\n'
        '  }\n'
        '});'
    )
    if old_block in s:
        s = s.replace(old_block, new_block, 1)
        print("前端：环节模板已插入")
    else:
        print("!! 前端锚点未匹配，未修改")

s = s.replace('context: "内部技术会议，约 60 分钟，20 人"', 'context: PHASE_CTX')
s = s.replace('context: "内部技术会议"', 'context: PHASE_CTX')
open(HTML, "w", encoding="utf-8").write(s)

# ── 2. 后端：HOST_SYSTEM 背景 + 安全话术 ──
a = open(APP, encoding="utf-8").read()

if "神州鲲泰" in a:
    print("后端已有神州鲲泰背景，跳过")
else:
    line_old = 'HOST_SYSTEM = """你是会议主持人"小研"，负责主持本次内部技术会议。职责：'
    line_new = 'HOST_SYSTEM = """你是会议主持人"小研"，负责主持【神州鲲泰2026年工作总结会】。职责：'
    if line_old in a:
        a = a.replace(line_old, line_new, 1)
        print("后端：HOST_SYSTEM 标题已改")
    else:
        print("!! HOST_SYSTEM 锚点未匹配")

    duty_old = "1. 开场宣布议题、时长与规则；2. 串场用一两句衔接；3. 到点提醒剩余时间；"
    duty_new = (
        "1. 开场宣布议题、时长与规则；2. 串场用一两句衔接；3. 到点提醒剩余时间；\n"
        "会议背景（神州鲲泰 2026 年，可举例但不要编造其它数字）：\n"
        "- 9月发布昇腾950/鲲鹏950新一代产品矩阵：KunTai R722 K3（鲲鹏950）、KunTai A989 I5（昇腾950DT）、\n"
        "  A989 I5 风冷超节点、KunTai PoD2000 A5 液冷超节点\n"
        "- PoD2000 A5：单节点集成1024卡、256TB统一内存编址、千卡MTBF 300小时（领先业界25%）、TB级NPU互联、3μs RTT\n"
        "- 10月29日：签8.7亿元950DT采购合同，华为OEM品牌昇腾950DT第一单\n"
        "- 11月：发布Token工厂整体解决方案；中标中国移动超节点集采（2048张昇腾950DT）"
    )
    if duty_old in a:
        a = a.replace(duty_old, duty_new, 1)
        print("后端：会议背景已插入")

    safe_new = (
        "SAFE_TEMPLATES = {\n"
        '    "opening": "各位好，今天做神州鲲泰2026年工作总结，三个议题依次进行。",\n'
        '    "linking": "这一项到这里，我们进入下一项。",\n'
        '    "timing": "这个环节还剩几分钟，请大家注意时间。",\n'
        '    "invite": "接下来请下一位发言。",\n'
        '    "summary": "刚才的讨论我记录下来了，会后整理进纪要。",\n'
        '    "closing": "今天总结完成，感谢各位，散会。",\n'
        "}"
    )
    a = re.sub(r"SAFE_TEMPLATES\s*=\s*\{[^}]*\}", safe_new, a, count=1, flags=re.S)
    print("后端：SAFE_TEMPLATES 已换主题")

open(APP, "w", encoding="utf-8").write(a)
print("完成")
