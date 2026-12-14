"""E2 lane 页面回归：#200 #209 #210 #211 #215 #216 #217 #220 #221 #229 #230。

纯文件断言，不启服务、不连 8010；行为部分见 PR 里的浏览器 before/after 证据。
"""
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"


def page(name):
    return (WEB / name).read_text(encoding="utf-8")


class TemplateCopyTest(unittest.TestCase):
    """#200：模板库不再把构建术语和失败原因摆给用户。"""

    def test_template_library_has_no_build_or_failure_terms(self):
        html = page("templates.html")
        for term in ("MuseTalk", "人脸检测失败", "01-30-.mp4", "95 帧", "拆分："):
            self.assertNotIn(term, html)
        self.assertIn("仅预览", html)


class AvatarValidationTest(unittest.TestCase):
    """#209：形象名称/ID/img_size 在前端先挡住空值、超长和越界。"""

    def test_chinese_and_english_forms_carry_the_same_limits(self):
        for name in ("manage.html", "avatars-en.html"):
            html = page(name)
            with self.subTest(page=name):
                self.assertIn('maxlength="40"', html)
                self.assertIn('pattern="[a-z0-9_-]{1,64}"', html)
                self.assertIn('min="128"', html)
                self.assertIn('max="1024"', html)
                self.assertIn('maxlength="200"', html)
        self.assertIn("请填写形象名称", page("manage.html"))
        self.assertIn("Please enter an avatar name", page("avatars-en.html"))

    def test_create_flow_rejects_empty_video_and_trimmed_blank_name(self):
        html = page("manage.html")
        self.assertIn("视频文件为空", html)
        self.assertIn("if (!name) problem = '请填写形象名称。'", html)
        self.assertIn("form.name.value = name;", html)


class EnglishEntryTest(unittest.TestCase):
    """#210：英文入口不再是 LiveTalking 调试台；字段/错误态/返回入口对齐中文页。"""

    def test_english_home_has_no_upstream_write_forms(self):
        html = page("index-en.html")
        for endpoint in ("/human", "/humanaudio", "/record", "/set_audiotype"):
            self.assertNotIn(endpoint, html)
        self.assertNotIn("LiveTalking", html)
        self.assertIn("Kunyu AI Meeting Host", html)
        self.assertIn('href="/console.html"', html)
        self.assertIn('href="/manage.html"', html)

    def test_english_admin_has_tts_fields_and_real_error_states(self):
        html = page("admin-en.html")
        for key in ("TTS_SERVER", "omni_tts_task_type", "omni_tts_prebuffer_sec"):
            self.assertIn(key, html)
        for copy in ("Failed to load", "Sessions failed to load", "Retry"):
            self.assertIn(copy, html)
        self.assertNotIn("LiveTalking", html)

    def test_english_avatar_pages_have_back_links_and_brand(self):
        creator = page("avatar-en.html")
        self.assertIn("Back to Home", creator)
        self.assertIn('href="/index-en.html"', creator)
        self.assertNotIn('href="#"', creator)
        manager = page("avatars-en.html")
        self.assertIn("中文管理台", manager)
        self.assertNotIn("LiveTalking", manager)
        tts = page("tts/index-en.html")
        self.assertIn("Kunyu TTS Voice Manager", tts)
        self.assertNotIn("LiveTalking", tts)


class ManageAdminTest(unittest.TestCase):
    """#211：内网探测地址/主机指纹默认折叠且需要管理令牌。"""

    def test_ops_details_are_token_gated(self):
        html = page("manage.html")
        self.assertIn("function opsTokenPresent()", html)
        self.assertIn("需配置管理令牌", html)
        self.assertIn("opsDetail('服务链路探测地址'", html)
        self.assertNotIn('small title="${escapeHtml(link.url || \'\')}"', html)


class KickoffPersistenceTest(unittest.TestCase):
    """#215：刷新恢复模拟上屏与彩排记录，并给恢复提示。"""

    def test_runtime_is_persisted_without_replaying_answers(self):
        js = page("assets/js/kickoff-app.js")
        self.assertIn("runtimeSnapshot()", js)
        self.assertIn("restoredRuntime(cached.runtime", js)
        self.assertIn("已恢复本场彩排状态", js)
        snapshot = js.split("function runtimeSnapshot()", 1)[1].split("}", 1)[0]
        self.assertNotIn("approvedAnswer", snapshot)
        self.assertNotIn("stagedAnswer", snapshot)


class ConsoleTakeBackTest(unittest.TestCase):
    """#216/#217：回切一步即置灰；上屏后来源标签不为空。"""

    def test_back_is_single_step_and_label_has_fallback(self):
        html = page("console-next.html")
        self.assertIn("if(!last)return;pg=last;last=null;", html)
        self.assertIn("（仅一步）", html)
        self.assertIn("无上屏内容", html)
        self.assertIn("'黑屏 · '+title", html)


class MotionDemoLayoutTest(unittest.TestCase):
    """#220：结构与 motion-demo.css 对齐，恢复控制台网格。"""

    def test_shell_and_demo_bar_selectors_exist(self):
        css = page("assets/motion-demo.css")
        self.assertIn("body.motion-demo", css)
        self.assertIn(".demo-bar", css)
        self.assertIn(".demo-shell", css)
        self.assertIn("grid-template-columns", css)
        html = page("motion-demo.html")
        self.assertIn("/assets/motion-demo.css", html)
        self.assertIn('class="shell demo-shell"', html)


class VirtualcamHistoryTest(unittest.TestCase):
    """#221：历史条目不再拼接 onclick，引号不会打断，也不能注入。"""

    def test_history_uses_dataset_and_text_content(self):
        html = page("virtualcam.html")
        self.assertNotIn("onclick=\"replayFromHistory(", html)
        self.assertIn("row.dataset.text = item.text;", html)
        self.assertIn("container.replaceChildren(...rows);", html)
        self.assertIn("引擎未连接", html)


class ConsoleShellTest(unittest.TestCase):
    """#229：入口尊重调用方参数，无 JS 也有静态兜底。"""

    def test_defaults_fill_only_when_absent(self):
        html = page("console.html")
        self.assertIn("params.has('rehearsal')", html)
        self.assertIn("params.has('remote')", html)
        self.assertIn("如果页面没有自动跳转", html)
        self.assertIn("/console-next.html?rehearsal=1&amp;remote=1", html)
        notion = page("console-notion-demo.html")
        self.assertIn("location.replace('/console.html'", notion)
        self.assertNotIn("console-next.html", notion)


class TtsProbeTest(unittest.TestCase):
    """#230：连接测试失败保留音色快照，提示人话，草稿与生效地址分离。"""

    def test_probe_failure_keeps_snapshot_and_explains(self):
        html = page("manage.html")
        self.assertIn("function describeTtsFailure", html)
        self.assertIn("function ttsUrlError", html)
        self.assertIn("这个地址没有返回音色列表（HTTP 404）", html)
        self.assertIn("未保存草稿", html)
        self.assertIn("生效地址", html)
        self.assertIn("function restoreServerUrl", html)
        self.assertNotIn("markVoiceCatalogueOffline(", html)


if __name__ == "__main__":
    unittest.main()
