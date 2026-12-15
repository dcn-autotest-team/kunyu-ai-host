"""Real minutes extraction, without a microphone, LLM, biometrics or network."""
import unittest

from host.minutes import schema, summarizer
from host.minutes.extractor import Extractor


class MinutesOwnerTest(unittest.TestCase):
    def local(self, text):
        turn = {"turn_id": 7, "text": text}
        raw, = Extractor(enabled=False).local_items([turn], {})
        item, error = schema.build_item(raw, {"7": turn})
        self.assertIsNone(error)
        self.assertEqual(item["evidence"][0]["quote"], text)
        return item

    def test_unresolved_names_do_not_become_assignees(self):
        for text in (
            "我来跟进测试。", "这项我来负责。", "我们来负责。", "你来跟进。",
            "不要让小林负责明天的签到。", "不是由小徐负责。", "请不要让李娜负责。",
            "小林不负责签到。", "别让张三负责。", "暂时不由张三负责。",
            "负责人不是小林。", "是否由小陈负责？", "小陈负责吗？",
            "今天继续跟进。", "会后继续跟进。", "需要跟进。", "小王还是小李负责？",
            "张三负责场地，还是李四负责场地？", "小林说小王负责。", "小王和小李负责。",
            "并非由小王负责。", "禁止让李明负责。", "避免让小陈负责。",
            "由部门负责人审核。", "由项目负责人统一跟进。", "负责人没定。", "负责人：暂无。",
            "小王负责还是小李负责", "小王负责，还是小李负责。", "小王负责或者小李负责。",
            "小王负责或小李负责。", "小王负责吗，确认一下。", "请小李负责吧，暂定。", "项目负责人已确认。",
            "请安排专人跟进。", "这个问题请悉心跟进。", "请张三协助李四完成任务。",
            "小王负责场地验收或者负责人另定。", "小王负责，人选待确认。",
            "负责人：暂定。", "小王负责的要求已撤回。", "请张三负责的任务被取消。",
            "分工由谁负责？", "后续继续跟进。", "小王负责吧。",
            "建议由小陈负责。", "张三负责场地，李四负责设备。",
        ):
            with self.subTest(text=text):
                item = self.local(text)
                self.assertEqual(item["owner"], "待确认")
                self.assertIn("｜负责人：待确认", summarizer.item_lines([item], item["type"])[0])

    def test_positive_assignment_keeps_exact_name_and_role(self):
        for text, owner in (
            ("请张三负责会场布置。", "张三"), ("张伟负责跟进接口，周三前完成。", "张伟"),
            ("张伟继续跟进接口。", "张伟"), ("小王来负责测试。", "小王"),
            ("由李娜来负责安排。", "李娜"), ("请研发组安排测试。", "研发组"),
            ("小林负责会场或者线上服务。", "小林"),
            ("麻烦张三负责一下。", "张三"), ("请安排张三负责此事。", "张三"),
            ("请小李负责整理设备表或会议纪要。", "小李"),
            ("张伟负责整理已撤回的报告。", "张伟"),
            ("负责人是李娜。", "李娜"), ("项目负责人为小明。", "小明"),
            ("负责人是小林。", "小林"), ("负责人：小陈。", "小陈"),
            ("不要让小林负责，改由小王负责。", "小王"),
            ("李娜负责处理未完成的任务。", "李娜"), ("请张三明天提交材料。", "张三"),
            ("请王伟负责人员安排。", "王伟"), ("安排小王负责。", "小王"),
            ("小王会继续跟进测试。", "小王"), ("张老师负责测试。", "张老师"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.local(text)["owner"], owner)

    def test_model_cannot_drop_negation_from_the_quote_or_take_a_mention(self):
        for text, quote, proposed, expected in (
            ("不要让小林负责签到。", "小林负责签到", "小林", "待确认"),
            ("请张三不要跟进设备。", "张三不要跟进", "张三", "待确认"),
            ("小王负责吗？", "小王负责", "小王", "待确认"),
            ("我来负责。", "我来负责", "我来", "待确认"),
            ("小林负责会场。不要让小林负责签到。", "小林负责签到", "小林", "待确认"),
            ("小林负责会场。不要让小林负责签到。", "小林负责", "小林", "待确认"),
            ("不要让小林负责签到。小林负责会场。", "小林负责签到。", "小林", "待确认"),
            ("张三在周三前完成跟进。", "张三在周三前完成", "张三", "张三"),
            ("小王负责场地，还是小陈负责设备？", "小王负责场地", "小王", "待确认"),
            ("由部门负责人审核。", "负责人审核", "审核", "待确认"),
            ("由项目负责人统一跟进。", "负责人统一跟进", "统一跟进", "待确认"),
            ("小王负责还是小李负责", "小王负责", "小王", "待确认"),
            ("小王负责，还是小李负责。", "小王负责", "小王", "待确认"),
            ("小王负责吗，确认一下。", "小王负责", "小王", "待确认"),
            ("负责人没定。", "负责人没定", "没定", "待确认"),
            ("小王负责场地验收或者负责人另定。", "小王负责场地验收", "小王", "待确认"),
            ("小王负责，负责人暂定。", "小王负责", "小王", "待确认"),
            ("小王负责的要求已撤回。", "小王负责", "小王", "待确认"),
            ("小林已到会。我来跟进。", "我来跟进", "小林", "待确认"),
            ("不要让小林负责，改由小王负责。", "改由小王负责", "小王", "小王"),
            ("张伟继续跟进接口。", "张伟继续跟进", "张伟", "张伟"),
            ("由王强负责安排。", "王强负责", "王强（运维）", "王强"),
            ("请 Alice 负责记录。", "Alice 负责记录", "Alice", "Alice"),
        ):
            with self.subTest(text=text):
                raw = {"type": "action", "text": "记录事项", "owner": proposed,
                       "evidence": [{"turn_id": 7, "quote": quote}]}
                item, error = schema.build_item(raw, {"7": {"turn_id": 7, "text": text}})
                self.assertIsNone(error)
                self.assertEqual(item["owner"], expected)
                self.assertEqual(item["evidence"][0]["quote"], quote)
