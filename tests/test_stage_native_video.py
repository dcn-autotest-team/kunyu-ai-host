"""A muted-only video track may autoplay; the native audio bridge must not pause it."""
import unittest

from tests import test_console_rehearsal as fixture


@unittest.skipIf(fixture.async_playwright is None, "Playwright required")
class StageNativeVideo(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.RehearsalAgainstRealState.asyncSetUp

    async def test_first_play_without_gesture_and_manual_pause(self):
        # An init script, not page.evaluate(), preserves the lack of user activation.
        context = await self.browser.new_context(is_mobile=True, has_touch=True,
                                                 viewport={"width": 390, "height": 844})
        self.addAsyncCleanup(context.close)
        self.page = await context.new_page()
        self.page.set_default_timeout(5000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await context.add_init_script("""window.addEventListener('load', async () => {
            const video = document.querySelector('#video');
            const canvas = document.createElement('canvas');
            const ctx = canvas.getContext('2d');
            let frame = 0;
            setInterval(() => {
                ctx.fillStyle = (++frame % 2) ? 'red' : 'blue';
                ctx.fillRect(0, 0, 160, 90);
                if (frame > 10 && !video.dataset.observed) {
                    video.dataset.observed = JSON.stringify({
                        activated: navigator.userActivation.hasBeenActive,
                        paused: video.paused, muted: video.muted,
                        frames: video.getVideoPlaybackQuality().totalVideoFrames
                    });
                    console.info("motion-observed");
                }
            }, 60);
            video.srcObject = canvas.captureStream(15);
            await video.play();
        });""")
        async with self.page.expect_event("console", predicate=lambda m: m.text == "motion-observed"):
            await self.page.goto(self.base + "/index.html")
        video = self.page.locator("#video")
        first = await video.evaluate("v => JSON.parse(v.dataset.observed)")
        self.assertFalse(first["activated"])
        self.assertFalse(first["paused"])
        self.assertTrue(first["muted"])
        self.assertGreater(first["frames"], 2)
        # The fix may not restart a deliberate native pause, even on state refresh.
        await video.press("Space")
        await self.page.locator("#audioHint").filter(has_text="画面已暂停").wait_for()
        await self.page.evaluate("applyViewerAudio()")
        self.assertTrue(await video.evaluate("v => v.paused"))
        await video.press("Space")
        await self.page.locator("#audioHint").filter(has_text="画面已暂停").wait_for(state="hidden")
        self.assertFalse(await video.evaluate("v => v.paused"))
        self.assertEqual(self.errors, [])

