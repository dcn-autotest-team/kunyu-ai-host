"""Local E2E: native fullscreen exit then a real media WS drop, not a control drop."""
from tests.verify_https_stage_recovery import StageMediaRecovery

class FullscreenRecovery(StageMediaRecovery):
    async def exit_native(self):
        await self.page.evaluate("enterBigScreen()")
        await self.page.wait_for_function("document.fullscreenElement===document.documentElement")
        await self.page.wait_for_function("bigscreenVideo.videoWidth===160")
        await self.page.evaluate("document.exitFullscreen()")
        await self.page.wait_for_function("!document.fullscreenElement && bigscreen.hidden")
        self.assertFalse(self.media[-1].closed)
        return self.ctrl, self.media[-1]

    async def test_exit_then_real_media_drop_resumes_only_original(self):
        ctrl, original = await self.exit_native()
        await self.lose(code=1012)  # actual server Media WebSocket close
        await self.live()
        self.assertTrue(original.closed)
        self.assertIs(ctrl,self.ctrl)
        self.assertFalse(ctrl.closed)
        self.assertEqual(len(self.media),2)
        self.assertFalse(self.media[1].closed)
        self.assertEqual(self.offers,0)
        self.assertEqual(self.tickets[1],dict(self.tickets[0],resume="test-programme",resume_only=True))
        self.assertEqual(await self.page.evaluate("[sessionid,video.videoWidth,video.videoHeight]"),
                         ["test-programme",160,90])
        before=await self.page.evaluate("video.getVideoPlaybackQuality().totalVideoFrames")
        await self.page.wait_for_function("n=>video.getVideoPlaybackQuality().totalVideoFrames>n+4",arg=before)
        print("same_sid=test-programme; 160x90 >4 new presented frames; media sockets 1->2; cold /offer=0; control_socket=unchanged",flush=True)

    async def test_manual_stop_after_exit_remains_stopped(self):
        await self.exit_native()
        await self.test_manual_disconnect_cancels_pending_resume()

    async def test_end_after_exit_remains_ended(self):
        await self.exit_native()
        await self.test_console_stop_cancels_recovery_even_after_return_of_network()
