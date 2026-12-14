"""#253 回归：分享链接只认显式配置的公网入口，未配置不签发。

server.share_token.public_base_url 纯标准库；本文件不 import aiohttp，
可进免服务静态门。
"""
import os
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import share_token  # noqa: E402


class PublicBaseUrlTest(unittest.TestCase):
    def test_missing_config_returns_none(self):
        self.assertIsNone(share_token.public_base_url({}))
        self.assertIsNone(share_token.public_base_url(
            {share_token.PUBLIC_BASE_ENV: "   "}))
        self.assertIsNone(share_token.public_base_url(
            {share_token.PUBLIC_BASE_ENV: ""}))

    def test_configured_https_base_is_used_verbatim(self):
        base = share_token.public_base_url(
            {share_token.PUBLIC_BASE_ENV: "https://kunyu.example.com/"})
        self.assertEqual(base, "https://kunyu.example.com")
        self.assertNotIn("127.0.0.1", base)

    def test_configured_base_keeps_public_path_prefix(self):
        base = share_token.public_base_url(
            {share_token.PUBLIC_BASE_ENV: "https://kunyu.example.com/kunyu/"})
        self.assertEqual(base, "https://kunyu.example.com/kunyu")

    def test_http_base_is_accepted(self):
        self.assertEqual(
            share_token.public_base_url(
                {share_token.PUBLIC_BASE_ENV: "http://192.168.1.10:8010"}),
            "http://192.168.1.10:8010",
        )

    def test_non_absolute_or_non_http_config_is_rejected(self):
        for bad in ("kunyu.example.com/kunyu", "127.0.0.1:8010",
                    "ftp://kunyu.example.com", "//kunyu.example.com"):
            self.assertIsNone(share_token.public_base_url(
                {share_token.PUBLIC_BASE_ENV: bad}), bad)

    def test_reads_process_environment_when_env_omitted(self):
        old = os.environ.pop(share_token.PUBLIC_BASE_ENV, None)
        try:
            self.assertIsNone(share_token.public_base_url())
            os.environ[share_token.PUBLIC_BASE_ENV] = "https://kunyu.example.com"
            self.assertEqual(share_token.public_base_url(),
                             "https://kunyu.example.com")
        finally:
            os.environ.pop(share_token.PUBLIC_BASE_ENV, None)
            if old is not None:
                os.environ[share_token.PUBLIC_BASE_ENV] = old


if __name__ == "__main__":
    unittest.main()
