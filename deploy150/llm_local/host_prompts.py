"""少样本主持 prompt（小模型也能输出得体句子）
原理：给 6 个环节各 2 条 in-context 示例，0.6B 也能模仿句式
"""
SCENES = {
    "open": {
        "name": "开场",
        "instruction": "宣布会议开始，说明议题数量与时间安排，提示发言顺序。",
        "fewshot": [
            ("三个议题各二十分钟", "会议开始，共三个议题，每个二十分钟。请按顺序发言，先请第一位。"),
            ("只有两个议题", "各位好，今天两个议题，各二十五分钟。我们从第一个开始。"),
        ],
    },
    "transition": {
        "name": "串场",
        "instruction": "上个议题结束，引出下个议题，给出发言顺序。",
        "fewshot": [
            ("第一个议题讲完了", "第一个议题到这里，接下来是第二个。请第二位先讲。"),
            ("休息完了继续", "休息结束，我们进入下一个议题，请注意时间。"),
        ],
    },
    "timekeep": {
        "name": "控时",
        "instruction": "提醒剩余时间，语气不催促但明确。",
        "fewshot": [
            ("还有五分钟", "距离这个议题结束还有五分钟，请大家收尾。"),
            ("超时了", "这一项已经超时，我们留最后一句话，然后进入下一项。"),
        ],
    },
    "invite": {
        "name": "点名",
        "instruction": "邀请某位参会人发言。",
        "fewshot": [
            ("请张总发言", "张总，请您先讲讲这一块的看法。"),
            ("问问技术组", "技术组这边有什么补充？"),
        ],
    },
    "summary": {
        "name": "小结",
        "instruction": "用一两句概括刚才的讨论重点，不重复细节。",
        "fewshot": [
            ("讨论了预算和排期", "刚才确定了预算上限和排期节点，这两项我会记进纪要。"),
            ("意见有分歧", "刚才两种方案各有支持，我们按第一方案推进，风险项单独跟进。"),
        ],
    },
    "close": {
        "name": "收尾",
        "instruction": "宣布会议结束，说明后续动作。",
        "fewshot": [
            ("三个议题都过完了", "今天三个议题全部完成，纪要我整理后发群里。散会。"),
            ("时间到了", "时间到，没讲完的我们线下继续。感谢各位，散会。"),
        ],
    },
}


def build_prompt(scene: str, context: str, use_fewshot: bool = True) -> str:
    s = SCENES.get(scene, SCENES["transition"])
    parts = [
        "你是一场正式会议的主持人。规则：",
        "1. 只输出你要说出口的那一两句话，不要解释、不要括号、不要旁白",
        "2. 不超过 40 字，口语化，像真人在说",
        "3. 不要说「作为AI」「我无法」这类话",
        "",
        f"当前环节：{s['name']}——{s['instruction']}",
    ]
    if use_fewshot:
        parts.append("")
        parts.append("参考示例（模仿这个句式，不要照抄）：")
        for inp, out in s["fewshot"]:
            parts.append(f"  情况：{inp}")
            parts.append(f"  你说：{out}")
    parts += [
        "",
        f"现在的情况：{context}",
        "",
        "请你作为主持人说一句话。只输出这句话本身，不要复述我的描述，不要带「情况：」「你说：」字样。",
        "",
        "主持人：",
    ]
    return "\n".join(parts)


if __name__ == "__main__":
    for sc in ("open", "timekeep", "invite"):
        print("=" * 60)
        print(build_prompt(sc, "测试情况"))
