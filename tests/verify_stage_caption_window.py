"""Real Chromium line boxes, synthetic playout. No microphone, PA or meeting.
KUNYU_TEST_CHROMIUM=... python tests/verify_stage_caption_window.py
"""
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


WEB = Path(__file__).resolve().parents[1] / 'web'
SPEECH = ('各位来宾、各位同事，大家好。欢迎来到本次年度工作会议。'
          '接下来请大家一起回顾过去一年我们共同完成的重点项目和重要成果。'
          '最后，请大家看第二页。')


class StageCaptionWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = sync_playwright().start()
        cls.addClassCleanup(cls.runtime.stop)
        cls.browser = cls.runtime.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM'))
        cls.addClassCleanup(cls.browser.close)

    @staticmethod
    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith('/api/show/decks/'):
            route.fulfill(content_type='image/svg+xml', body='<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"/>')
        elif (WEB / path.lstrip('/')).is_file():
            route.fulfill(path=WEB / path.lstrip('/'))
        else:
            route.fulfill(status=404, body='')

    def open_stage(self, width):
        page = self.browser.new_page(viewport={'width': width, 'height': 840},
                                     is_mobile=width < 640)
        self.addCleanup(page.close)
        page.route('**/*', self.serve)
        page.route_web_socket('**/*', lambda ws: None)
        page.goto('https://stage.invalid/index.html?show_control=0')
        page.evaluate('() => enterBigScreen()')
        page.evaluate("""text => {
            window.cue = {text, speaker: 'host', _remote_speech_id: 17};
            displaySubtitle({...cue, status: 'start'});
            stopSubtitleReveal();
            // Freeze or advance only the media clock, not the DOM, wrapping or reveal logic.
            window.advanceTo = n => {
                _subPlayed = () => (n + .01) / _subRate;
                subtitleRevealTick();
                stopSubtitleReveal();
            };
        }""", SPEECH)
        return page

    def test_latest_spoken_words_are_inside_two_actual_lines(self):
        for width in (360, 320, 390, 1366, 1920):
            with self.subTest(width=width):
                page = self.open_stage(width)
                # A long DOM string alone is not success: line-clamp kept the old
                # greeting visible while the next sentence was below the clip.
                failures = page.evaluate("""() => {
                    const failures = [];
                    kunyuApplyProgramGraphic({kind: 'deck', id: 'a'.repeat(32), page: 2}, 'avatar_live');
                    let prev = 0;
                    for (const n of KunyuCaption.revealStops(cue.text)) {
                        advanceTo(n);
                        for (const size of ['normal', 'large', 'small']) {
                            localStorage.setItem(CAP_SIZE_KEY, size);
                            applyCaptionSettings();
                            for (const id of ['videoCaption', 'bigscreenCaption', 'programOverlayCaption']) {
                                const el = document.querySelector('#' + id + ' :is(.bc-text,.vc-text)');
                                const box = el.getBoundingClientRect();
                                const lh = parseFloat(getComputedStyle(el).lineHeight);
                                const range = new Range();
                                let visible = '';
                                for (let i = 0; i < el.textContent.length; ++i) {
                                    range.setStart(el.firstChild, i);
                                    range.setEnd(el.firstChild, i + 1);
                                    const r = range.getBoundingClientRect();
                                    const center = r.y + r.height / 2;
                                    if (center >= box.top && center <= box.bottom &&
                                        r.left >= box.left - 1 && r.right <= box.right + 1)
                                        visible += el.textContent[i];
                                }
                                visible = visible.replaceAll('\\n', '');
                                if (box.height > 2 * lh + 1 || !visible.endsWith(cue.text.slice(prev, n))
                                        || !cue.text.slice(0, n).endsWith(visible)) {
                                    failures.push({id, size, n, visible, expected: cue.text.slice(prev, n)});
                                }
                            }
                        }
                        prev = n;
                    }
                    return failures.slice(0, 3);
                }""")
                self.assertEqual(failures, [])
                self.assertEqual(page.locator('#stageDeckPage').get_attribute('src'),
                                 '/api/show/decks/' + 'a' * 32 + '/2.jpg')
                page.close()

    def test_stall_cancel_history_and_desk_ownership(self):
        page = self.open_stage(360)
        page.evaluate("""() => {
            advanceTo(14);
            applyStageCaptionPolicy('desk', false);
            toggleLocalCaptions();
        }""")
        self.assertFalse(page.locator('#bigscreenCaption').is_visible())
        page.evaluate("() => { applyStageCaptionPolicy('desk', true); advanceTo(14); }")
        self.assertEqual(page.locator('#bigscreenCaption .bc-text').text_content(), SPEECH[:14])
        page.evaluate("""() => {
            displaySubtitle({...cue, status: 'end', cancelled: true});
            displaySubtitle({...cue, status: 'end'});
        }""")
        self.assertFalse(page.locator('#bigscreenCaption').is_visible())
        self.assertEqual(page.evaluate('() => _capHistory.length'), 0)
        page.evaluate("""() => {
            const next = {...cue, _remote_speech_id: 18};
            displaySubtitle({...next, status: 'start'});
            advanceTo(cue.text.length);
            displaySubtitle({...next, status: 'end'});
        }""")
        self.assertEqual(page.evaluate('() => _capHistory.map(row => row.text)'), [SPEECH])
        self.assertEqual(page.locator('#captionAnnounce').text_content(), '小泰：' + SPEECH)


if __name__ == '__main__':
    unittest.main()
