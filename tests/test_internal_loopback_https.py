"""回环调用本服务时必须跟随实际监听协议（HTTPS + 自签证书）。"""
import unittest
from unittest import mock

import host.brain as brain


class LocalPostTest(unittest.TestCase):
    def test_https_loopback_skips_self_signed_verification(self):
        with mock.patch.object(brain, "SERVER", "https://127.0.0.1:8010"):
            with mock.patch.object(brain.requests, "post") as post:
                brain.local_post("/is_speaking", {"sessionid": "x"}, timeout=3)
        url = post.call_args[0][0]
        self.assertEqual(url, "https://127.0.0.1:8010/is_speaking")
        self.assertFalse(post.call_args.kwargs["verify"])

    def test_http_loopback_keeps_verification(self):
        with mock.patch.object(brain, "SERVER", "http://127.0.0.1:8010"):
            with mock.patch.object(brain.requests, "post") as post:
                brain.local_post("/is_speaking", {"sessionid": "x"})
        self.assertEqual(post.call_args[0][0], "http://127.0.0.1:8010/is_speaking")
        self.assertTrue(post.call_args.kwargs["verify"])


if __name__ == "__main__":
    unittest.main()
