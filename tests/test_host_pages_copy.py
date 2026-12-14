"""首页/主持页的文案一致性契约（#198/#218/#231）。

同一功能统一叫「会议资料」；「屏幕资料」「资料和文档」「演示文稿」不再
出现在这两页。状态词收敛为：
- 接管：未接管 / 已接管
- 会议：未开始 / 进行中 / 已结束
- 连接：未连接 / 正在连接 / 已连接 / 连接失败

内部验收页不再从主持页页头提供入口；/event/ 的三个高频现场页在首页
「管理工作台」下拉里有入口。
"""
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"

BANNED_COPY = (
    "屏幕资料",      # 已被「会议资料 · 大屏展示」取代
    "资料和文档",    # 编导台内部术语
    "演示文稿",      # 编导台内部术语
    "画面未打开",    # 连接状态改用未连接/已连接
    "本场尚未开始",  # 会议状态改用未开始
    "本页未接管",    # 接管状态统一写未接管
    "上场已结束",    # 会议状态统一写已结束
    "缺少会议查看参数",  # 客户页不得暴露参数名（#228）
)


class _VisibleText(HTMLParser):
    """收集文本节点与标题/说明属性，跳过注释和 script/style 内容。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        for key, value in attrs:
            if key in ("aria-label", "title", "alt", "placeholder") and value:
                self.parts.append(value)

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)

    @property
    def text(self):
        return "\n".join(self.parts)


def _visible_text(name):
    parser = _VisibleText()
    parser.feed((WEB / name).read_text(encoding="utf-8"))
    parser.close()
    return parser.text


def _value(html, node_id):
    match = re.search(r'id="%s"[^>]*>([^<]*)<' % re.escape(node_id), html)
    return match.group(1).strip() if match else None


class HostPagesCopyTest(unittest.TestCase):
    def test_no_internal_or_legacy_terms_in_visible_copy(self):
        for name in ("index.html", "host.html"):
            text = _visible_text(name)
            for banned in BANNED_COPY:
                with self.subTest(page=name, copy=banned):
                    self.assertNotIn(banned, text)

    def test_material_panel_is_the_unified_meeting_material(self):
        index = (WEB / "index.html").read_text(encoding="utf-8")
        host = (WEB / "host.html").read_text(encoding="utf-8")
        for name, html in (("index.html", index), ("host.html", host)):
            with self.subTest(page=name):
                self.assertIn('<span class="ss-title">会议资料</span>', html)
                self.assertIn("大屏展示 · 自动同步", html)
        self.assertIn('aria-label="会议资料（大屏展示）"', index)
        self.assertIn("会议资料已更新", index)
        self.assertIn("会议资料已更新", host)

    def test_primary_state_nodes_use_the_allowed_words(self):
        index = (WEB / "index.html").read_text(encoding="utf-8")
        host = (WEB / "host.html").read_text(encoding="utf-8")
        self.assertEqual(_value(index, "captionClock"), "未开始")
        self.assertEqual(_value(host, "sessionBadgeText"), "画面未连接")
        self.assertEqual(_value(host, "stageLiveText"), "未连接")
        self.assertEqual(_value(host, "runStatus"), "会议未开始")
        self.assertEqual(_value(host, "soundSummary"), "收音：未开启")
        for label in ("画面未连接", "画面已连接", "正在连接画面",
                      "画面连接失败", "未接管", "会议进行中", "会议未开始"):
            self.assertIn(label, host)

    def test_internal_baseline_page_has_no_host_header_entry(self):
        text = (WEB / "host.html").read_text(encoding="utf-8")
        header = text.split('<header class="kt-header">', 1)[1].split("</header>", 1)[0]
        self.assertNotIn("baseline", header)
        self.assertNotIn('id="baselineEntry"', text)
        self.assertNotIn(">测试<", header)
        # 回归页自己仍要有返回主持页的出口，供显式 ?baseline=1 的内网使用者退出。
        self.assertIn('id="baselineExit"', text)

    def test_event_pages_are_reachable_from_the_management_menu(self):
        index = (WEB / "index.html").read_text(encoding="utf-8")
        for path in ("/event/preflight.html", "/event/rundown.html", "/event/recap.html"):
            with self.subTest(path=path):
                self.assertIn('href="%s"' % path, index)


if __name__ == "__main__":
    unittest.main()
