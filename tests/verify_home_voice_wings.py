"""Voices are synthetic; verify the private call's controls using Chromium's own hit testing.
Run: CHROMIUM_EXECUTABLE=/path/to/chromium python tests/verify_home_voice_wings.py
"""
import unittest

import verify_home_voice_bargein as barge


class WingInteraction(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.call = barge.VoiceCall()
        await self.call.asyncSetUp()
        self.addAsyncCleanup(self.call.asyncTearDown)
        self.page = self.call.page
        self.dialog = self.page.locator('#homeVoiceChat')
        self.stop = self.dialog.locator('[data-stop]')

    async def test_end_visible_on_rotation_and_small_screens(self):
        for w, h in ((320, 568), (390, 375), (480, 320), (568, 320), (390, 844), (1366, 768)):
            with self.subTest(viewport=(w, h)):
                await self.page.set_viewport_size({'width': w, 'height': h})
                box = await self.stop.bounding_box()
                self.assertLessEqual(box['y'] + box['height'], h)
                self.assertTrue(await self.dialog.evaluate(
                    'd => d.scrollWidth <= d.clientWidth && d.scrollHeight <= d.clientHeight'))

    async def test_wing_itself_interrupts_without_restarting_mic(self):
        before = await self.stop.bounding_box()
        await self.call.question()
        await self.call.phase('reply')
        self.assertEqual(await self.stop.bounding_box(), before)
        # Hit the centre of the graphical wings, NOT the labelled button underneath.
        wing = await self.dialog.locator('.home-voice-wings').bounding_box()
        await self.page.mouse.click(wing['x'] + wing['width']/2, wing['y'] + wing['height']/2)
        self.assertTrue(await self.page.evaluate('!!framesOut[0].stopped'))
        await self.call.phase('listen')
        self.assertEqual(await self.stop.bounding_box(), before)
        self.assertTrue(await self.page.evaluate(
            'tracks.length === 1 && tracks[0].readyState === "live"'))
        await self.stop.click()
        self.assertTrue(await self.page.evaluate('tracks[0].readyState === "ended"'))

    async def test_input_moves_crest_but_respects_reduced_motion(self):
        crest = self.dialog.locator('.hv-crest').first
        self.assertEqual(await crest.count(), 1)
        initial = await crest.evaluate('e => getComputedStyle(e).transform')
        await self.page.evaluate('say(1)')
        await self.page.wait_for_function(
            'start => getComputedStyle(document.querySelector(".hv-crest")).transform !== start', arg=initial)
        await self.page.emulate_media(reduced_motion='reduce')
        self.assertEqual(await crest.evaluate('e => getComputedStyle(e).transform'), 'none')
        self.assertEqual(await self.dialog.evaluate('d => d.getAnimations({subtree:true}).length'), 0)
        await self.page.evaluate('say(3);quiet()')
        await self.call.phase('reply')
        self.assertEqual(await self.dialog.evaluate('d => d.getAnimations({subtree:true}).length'), 0)
        self.assertTrue(await self.dialog.locator('[data-interrupt]').is_visible())


if __name__ == '__main__':
    unittest.main()
