"""#358：舞台 WS 的 Origin 判据——中继回环连接上的 X-Forwarded-Host 受信分支。

只构造 aiohttp mocked request；不起服务、不连 8010/8002、不启动浏览器。
判据矩阵：
- peer 回环 + 合法 XFH → Origin 与 XFH 比较（忽略大小写、默认端口 80/443 等价）；
- peer 非回环 → 带的 XFH 一律忽略，退回 Origin netloc == request.host；
- Origin 缺失 → 只有显式声明 ``X-Kunyu-Stage: 1`` 的脚本客户端才放行（#428）；
- Origin: null / 不可解析 → 拒绝。
"""
import unittest
from unittest import mock

from aiohttp.test_utils import make_mocked_request

from server import show_routes

PUBLIC_HOST = "kunyu.yanwh.ggff.net"
PUBLIC_ORIGIN = "https://" + PUBLIC_HOST
UPSTREAM_HOST = "127.0.0.1:8010"
INTERNAL_ORIGIN = "http://" + UPSTREAM_HOST


def make_request(origin=None, forwarded=None, peer="127.0.0.1", host=UPSTREAM_HOST,
                 stage_header=None):
    headers = [("Host", host)]
    if origin is not None:
        headers.append(("Origin", origin))
    if stage_header is not None:
        headers.append(("X-Kunyu-Stage", stage_header))
    if forwarded is not None:
        if isinstance(forwarded, (list, tuple)):
            headers.extend(("X-Forwarded-Host", value) for value in forwarded)
        else:
            headers.append(("X-Forwarded-Host", forwarded))
    transport = None
    if peer is not None:
        transport = mock.Mock()
        transport.get_extra_info.return_value = (peer, 51000)
    return make_mocked_request("GET", "/api/show/ws?role=operator", headers=headers,
                               transport=transport)


class StageWsOriginTrust(unittest.TestCase):
    def assertSameOrigin(self, request):
        self.assertTrue(show_routes._same_origin(request))

    def assertRejected(self, request):
        self.assertFalse(show_routes._same_origin(request))

    def test_loopback_peer_with_matching_forwarded_host_is_trusted(self):
        self.assertSameOrigin(make_request(origin=PUBLIC_ORIGIN, forwarded=PUBLIC_HOST))

    def test_loopback_peer_with_foreign_forwarded_host_is_rejected(self):
        self.assertRejected(make_request(origin=PUBLIC_ORIGIN, forwarded="evil.example"))

    def test_null_origin_is_rejected_even_with_empty_host(self):
        self.assertRejected(make_request(origin="null", forwarded=PUBLIC_HOST, host=""))
        self.assertRejected(make_request(origin="null", forwarded="null"))

    def test_non_loopback_peer_cannot_use_forwarded_host(self):
        # 内网客户端直连 8010 伪造公网 Origin + XFH：XFH 不被采信，判据退回
        # 改写前的 Host（127.0.0.1:8010），因此拒绝。
        self.assertRejected(make_request(origin=PUBLIC_ORIGIN, forwarded=PUBLIC_HOST,
                                         peer="192.168.41.44"))

    def test_non_loopback_peer_keeps_original_same_host_rule(self):
        self.assertSameOrigin(make_request(origin=INTERNAL_ORIGIN,
                                           forwarded=PUBLIC_HOST,
                                           peer="192.168.41.44"))

    def test_no_origin_requires_explicit_stage_header(self):
        # #428：不带 Origin 的请求不再无条件放行；非浏览器客户端须显式声明。
        self.assertRejected(make_request(origin=None, peer="192.168.41.44"))
        self.assertSameOrigin(make_request(origin=None, peer="192.168.41.44",
                                           stage_header="1"))

    def test_internal_direct_same_origin_without_forwarded_host_is_unchanged(self):
        self.assertSameOrigin(make_request(origin=INTERNAL_ORIGIN))

    def test_default_ports_are_equivalent_in_trusted_branch(self):
        self.assertSameOrigin(make_request(origin="https://host.example",
                                           forwarded="host.example:443"))
        self.assertSameOrigin(make_request(origin="https://host.example:443",
                                           forwarded="host.example"))

    def test_trusted_branch_is_case_insensitive(self):
        self.assertSameOrigin(make_request(origin="https://KUNYU.YANWH.GGFF.NET:443",
                                           forwarded="kunyu.yanwh.ggff.net"))

    def test_forwarded_port_must_match_origin_port(self):
        self.assertRejected(make_request(origin="https://host.example:8443",
                                         forwarded="host.example"))
        self.assertRejected(make_request(origin="https://host.example",
                                         forwarded="host.example:8443"))

    def test_malformed_forwarded_host_falls_back_to_original_rule(self):
        for forwarded in ("", "evil.example", "user@host.example",
                          "host.example/path", "host.example:0", "host.example:70000",
                          "host.example:abc"):
            with self.subTest(forwarded=forwarded):
                self.assertRejected(make_request(origin=PUBLIC_ORIGIN, forwarded=forwarded))

    def test_duplicate_forwarded_host_headers_are_not_trusted(self):
        self.assertRejected(make_request(origin=PUBLIC_ORIGIN,
                                         forwarded=[PUBLIC_HOST, PUBLIC_HOST]))

    def test_origin_with_userinfo_or_bad_scheme_is_rejected(self):
        self.assertRejected(make_request(origin="https://user@" + PUBLIC_HOST,
                                         forwarded=PUBLIC_HOST))
        self.assertRejected(make_request(origin="//" + PUBLIC_HOST,
                                         forwarded=PUBLIC_HOST))

    def test_ipv6_loopback_peer_counts_as_loopback(self):
        self.assertSameOrigin(make_request(origin=PUBLIC_ORIGIN, forwarded=PUBLIC_HOST,
                                           peer="::1"))

    def test_other_loopback_like_addresses_do_not_count(self):
        self.assertRejected(make_request(origin=PUBLIC_ORIGIN, forwarded=PUBLIC_HOST,
                                         peer="127.0.0.2"))

    def test_missing_transport_does_not_trust_forwarded_host(self):
        request = make_request(origin=PUBLIC_ORIGIN, forwarded=PUBLIC_HOST)
        request._protocol = None  # 传输已关闭：transport 变成 None，不得采信 XFH
        self.assertRejected(request)


if __name__ == "__main__":
    unittest.main()
