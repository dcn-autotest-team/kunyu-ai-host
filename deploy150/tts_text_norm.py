"""中文 TTS 文本规范化 v2（修正位数判定，先处理百分数/摄氏度再处理单位）"""
import re

ZH_DIGITS = "零一二三四五六七八九"
ZH_UNITS = ["", "十", "百", "千"]
ZH_BIG = ["", "万", "亿", "兆"]


def _int_to_zh(n: int) -> str:
    """整数 → 中文读法。40→四十，15→十五，2011 不走这里"""
    if n == 0:
        return "零"
    if n < 0:
        return "负" + _int_to_zh(-n)

    s = str(n)
    groups = []
    while s:
        groups.append(s[-4:])
        s = s[:-4]

    parts = []
    for gi in range(len(groups) - 1, -1, -1):
        g = groups[gi]
        gnum = int(g)
        if gnum == 0:
            if parts and not parts[-1].endswith("零"):
                parts.append("零")
            continue

        L = len(g)
        seg = ""
        for i, ch in enumerate(g):
            d = int(ch)
            pos = L - 1 - i            # ★ 修正：按该 4 位组的实际长度算位权
            if d == 0:
                if seg and not seg.endswith("零"):
                    seg += "零"
                continue
            # 10~19 读作「十几」（仅最高位组且十位起头）
            if pos == 1 and d == 1 and seg == "" and gi == 0 and L <= 2:
                seg += "十"
            else:
                seg += ZH_DIGITS[d] + ZH_UNITS[pos]
        seg = seg.rstrip("零")
        if seg:
            parts.append(seg + ZH_BIG[gi])
    return "".join(parts).rstrip("零") or "零"


def _num_to_zh(tok: str) -> str:
    if "." in tok:
        ip, fp = tok.split(".", 1)
        left = _int_to_zh(int(ip)) if ip else "零"
        right = "".join(ZH_DIGITS[int(c)] for c in fp if c.isdigit())
        return f"{left}点{right}"
    return _int_to_zh(int(tok))


YEAR_RE = re.compile(r"(?:19|20)(\d\d)年")
PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[%％]")
CELS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*℃")
UNIT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*"
    r"(分钟|小时|秒|天|周|月|年|万元|亿元|元|万|亿|个|位|次|项|条|份|人|点|倍|度|楼|层|号|米|公里|公斤|吨|台|页|字|句|章|节|步|轮|档|版|期|届|场|局|分)"
)
SPELL_RE = re.compile(r"\b(KPI|API|AI|CEO|CTO|CFO|OKR|ROI)\b")
SYMBOL_RE = re.compile(r"：|；|——|—|…|·|\"|\u3000")


def normalize(text: str) -> str:
    if not text:
        return text

    # ① 年份逐位：「2011年」→「二零一一年」
    text = YEAR_RE.sub(lambda m: "".join(ZH_DIGITS[int(c)] for c in m.group(0)[:-1]) + "年", text)

    # ② 百分数：「85%」→「百分之八十五」（语序要在数字前）
    text = PCT_RE.sub(lambda m: "百分之" + _num_to_zh(m.group(1)), text)

    # ③ 摄氏度
    text = CELS_RE.sub(lambda m: _num_to_zh(m.group(1)) + "摄氏度", text)

    # ④ 英文缩写按字母读
    text = SPELL_RE.sub(lambda m: " ".join(m.group(1)), text)

    # ⑤ 全角标点 → 逗号（实测 OOV 坑）
    text = SYMBOL_RE.sub("，", text)

    # ⑥ 数字 + 单位
    text = UNIT_RE.sub(lambda m: _num_to_zh(m.group(1)) + m.group(2), text)

    # ⑦ 剩下的裸数字（长串逐位读）
    def bare(m):
        t = m.group(0)
        if len(t.replace(".", "")) > 6:
            return "".join(ZH_DIGITS[int(c)] for c in t if c.isdigit())
        return _num_to_zh(t)
    text = re.sub(r"\d+(?:\.\d+)?", bare, text)

    text = re.sub(r"，{2,}", "，", text)
    return re.sub(r"\s+", " ", text).strip()


if __name__ == "__main__":
    cases = [
        "今天有三个议题：进度、风险、交付；每个议题留五分钟。",
        "预计40分钟，其中14分钟讲进度。",
        "第三季度营收达到1.2亿元，同比增长15%。",
        "该项目于2011年8月完工，桥下垂直净空15米。",
        "温度25℃，湿度60％。",
        "本周KPI达成率85%，比预期高5个点。",
        "还有5分钟。",
        "第3项议题，12个人，每人2次发言。",
    ]
    for c in cases:
        print(f"{c}\n  → {normalize(c)}\n")
