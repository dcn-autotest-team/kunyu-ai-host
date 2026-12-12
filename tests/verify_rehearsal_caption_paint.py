"""Reproduce caption DOM churn during a real local video clip; no stage or model."""
from tests import test_agenda_programme_sync as fixture
from playwright.sync_api import expect
import unittest


class RehearsalCaptionPaint(unittest.TestCase):
    setUpClass = classmethod(fixture.AgendaProgrammeSync.setUpClass.__func__)
    setUp = fixture.AgendaProgrammeSync.setUp
    _preview = fixture.AgendaProgrammeSync._preview
    _video_live = fixture.AgendaProgrammeSync._video_live
    _local_video = fixture.AgendaProgrammeSync._local_video
    _check_output = fixture.AgendaProgrammeSync._check_output

    def test_video_captions_skip_identical_dom_writes_while_scrolling(self):
        p, _ = self.p, self._local_video()
        p.set_viewport_size({'width':390,'height':660})
        p.get_by_role('button', name='开始本机彩排').click()
        self._check_output(False)
        caption=p.locator('#agendaProgrammeCaptionText')
        expect(caption).not_to_have_text('')
        caption.evaluate("""el => {
          window.met = {seen: el.textContent, duplicates:0, changes:0};
          window.observer = new MutationObserver(() => {
            if(window.met.seen === el.textContent) window.met.duplicates++;
            else { window.met.seen = el.textContent; window.met.changes++; }
          });
          window.observer.observe(el, {childList:true, subtree:true, characterData:true});
        }""")
        p.mouse.move(230,460)
        for i in range(3):
            p.mouse.wheel(0, 365 if i%2==0 else -365)
            p.wait_for_timeout(160)
        m=p.evaluate("() => {window.observer.disconnect();return {...window.met,t:agendaProgrammeVideo.currentTime}}")
        print('caption DOM mutations',m)
        self.assertGreater(m['t'], .1)
        self.assertEqual(m['duplicates'],0, m)
        p.locator('[data-a=takeover]').click()
        expect(p.locator('#agendaProgrammeVideo')).to_be_hidden()
