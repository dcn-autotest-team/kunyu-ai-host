"""EdgeTTS must close the private event loop it creates for every sentence."""
import unittest
from unittest.mock import patch

from tts import edge


class _Opt:
    fps = 25
    REF_FILE = "zh-CN-YunxiaNeural"


class _Parent:
    def __init__(self):
        self.chunks = 0

    def put_audio_frame(self, chunk, ep):
        self.chunks += 1


def _no_wait(coro, timeout=None):
    """Stand-in for asyncio.wait_for that closes the wrapped coroutine."""
    coro.close()

    async def _done():
        return None

    return _done()


class _FakeLoop:
    def __init__(self):
        self.ran = False
        self.closed = False

    def run_until_complete(self, coro):
        self.ran = True
        coro.close()  # 不真正执行网络合成，只要不留下未 await 的 coroutine

    def close(self):
        self.closed = True


class EdgeLoopLeakTest(unittest.TestCase):
    def test_loop_is_closed_after_synthesis(self):
        loop = _FakeLoop()
        with patch.object(edge.asyncio, "new_event_loop", return_value=loop), \
                patch.object(edge.asyncio, "wait_for", _no_wait):
            tts = edge.EdgeTTS(_Opt(), _Parent())
            tts.txt_to_audio(("测试。", {}))
        self.assertTrue(loop.ran)
        self.assertTrue(loop.closed)

    def test_decode_failure_clears_stale_buffer(self):
        loop = _FakeLoop()
        with patch.object(edge.asyncio, "new_event_loop", return_value=loop), \
                patch.object(edge.asyncio, "wait_for", _no_wait):
            tts = edge.EdgeTTS(_Opt(), _Parent())
            tts.input_stream.write(b"RIFF-not-really-audio")
            with patch.object(edge.sf, "read", side_effect=RuntimeError("bad wav")):
                with self.assertRaises(RuntimeError):
                    tts.txt_to_audio(("测试。", {}))
        # 解码失败后的残 audio 不能留到下一句（否则会重复/串音播放）。
        self.assertEqual(tts.input_stream.getbuffer().nbytes, 0)


if __name__ == "__main__":
    unittest.main()
