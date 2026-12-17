"""Home voice chat entry gate: pure decision, standard library only.

Runs in the GitHub static job (no aiohttp/torch installed), so it must not
import ``server.home_voice_chat``. Route-level behavior stays in the venv gate.
"""
import unittest

from server.home_chat_entry import (
    ENTRY_ORIGINS_ENV, PUBLIC_BASE_ENV, entry_allowed, entry_origins, http_origin,
)

PUBLIC = "https://entry.example"


class OriginParsing(unittest.TestCase):
    def test_http_origin_normalizes(self):
        self.assertEqual(http_origin("HTTPS://Entry.Example/app?q#f"), "https://entry.example")
        self.assertEqual(http_origin("https://entry.example:443/"), "https://entry.example")
        self.assertEqual(http_origin("http://entry.example:80"), "http://entry.example")
        self.assertEqual(http_origin("http://entry.example:443"), "http://entry.example:443")
        self.assertEqual(http_origin("http://[::1]:8080/a"), "http://[::1]:8080")

    def test_http_origin_rejects_non_origins(self):
        for value in (None, "", "   ", "not-a-url", "ftp://entry.example", "file:///tmp/x",
                      "https://", "https://u:p@entry.example/", "https://entry.example:bad",
                      "//entry.example"):
            self.assertIsNone(http_origin(value), repr(value))

    def test_path_and_query_never_leak_into_match(self):
        self.assertEqual(http_origin("https://entry.example/a/b?q=1"), "https://entry.example")


class EntryOriginsConfig(unittest.TestCase):
    def test_entry_origins_prefer_explicit_config(self):
        env = {ENTRY_ORIGINS_ENV: " https://a.example/ , https://b.example:8443/x ,, not-a-url",
               PUBLIC_BASE_ENV: "https://public.example/kunyu"}
        self.assertEqual(entry_origins(env), ("https://a.example", "https://b.example:8443"))

    def test_entry_origins_fall_back_to_public_base_origin(self):
        self.assertEqual(entry_origins({PUBLIC_BASE_ENV: "https://public.example/kunyu"}),
                         ("https://public.example",))
        self.assertEqual(entry_origins({ENTRY_ORIGINS_ENV: ", ,", PUBLIC_BASE_ENV: "https://p.example"}),
                         ("https://p.example",))

    def test_no_configuration_disables_fallback(self):
        self.assertEqual(entry_origins({}), ())
        self.assertEqual(entry_origins({ENTRY_ORIGINS_ENV: "", PUBLIC_BASE_ENV: ""}), ())
        self.assertEqual(entry_origins({PUBLIC_BASE_ENV: "not-a-url"}), ())


class EntryDecision(unittest.TestCase):
    def allowed(self, *, voice="1", site=None, origin=None, referer=None, cookie=None,
                origins=(PUBLIC,)):
        return entry_allowed(voice_chat=voice, site=site, origin=origin, referer=referer,
                             cookie=cookie, allowed_origins=origins)

    def test_modern_browser_same_origin_is_unchanged(self):
        self.assertTrue(self.allowed(site="same-origin"))
        # The browser asserts same-origin; the Origin value is not re-derived from Host.
        self.assertTrue(self.allowed(site="same-origin", origin="https://elsewhere.example"))

    def test_old_browser_needs_referer_from_a_configured_origin(self):
        self.assertTrue(self.allowed(referer=PUBLIC + "/kunyu/index.html"))
        self.assertTrue(self.allowed(referer="https://entry.example:443/x"))
        self.assertTrue(self.allowed(referer=PUBLIC + "/x", origin=PUBLIC))

    def test_old_browser_fails_closed(self):
        # Compatible shape only when the deployment opted into an allowlist.
        self.assertFalse(self.allowed(referer=PUBLIC + "/x", origins=()))
        # No Referer, or one that does not exactly match the allowlist.
        self.assertFalse(self.allowed())
        self.assertFalse(self.allowed(referer="https://evil.example/x"))
        self.assertFalse(self.allowed(referer="https://entry.example.evil/x"))
        self.assertFalse(self.allowed(referer="https://entry.example:8443/x"))
        self.assertFalse(self.allowed(referer="not-a-url"))
        self.assertFalse(self.allowed(referer="file:///tmp/index.html"))
        self.assertFalse(self.allowed(referer="https://"))
        self.assertFalse(self.allowed(referer="https://u:p@entry.example/x"))
        # A supplied Origin must also match; a valid Referer cannot carry a foreign Origin.
        self.assertFalse(self.allowed(referer=PUBLIC + "/x", origin="https://evil.example"))

    def test_fetch_metadata_present_never_falls_back(self):
        for site in ("cross-site", "same-site", "none", "", "SAME-ORIGIN"):
            self.assertFalse(self.allowed(site=site, referer=PUBLIC + "/x"), repr(site))

    def test_origin_null_and_missing_voice_header_stay_rejected(self):
        for origin in ("null", "NULL", " null "):
            self.assertFalse(self.allowed(site="same-origin", origin=origin))
            self.assertFalse(self.allowed(origin=origin, referer=PUBLIC + "/x"))
        for voice in (None, "", "0", "true"):
            self.assertFalse(self.allowed(voice=voice, site="same-origin"), repr(voice))

    def test_lan_http_referer_can_be_allowlisted_explicitly(self):
        lan = "http://192.168.41.150:8010"
        self.assertTrue(self.allowed(referer=lan + "/index.html", origins=(lan,)))
        self.assertFalse(self.allowed(referer=lan + "/index.html", origins=(PUBLIC,)))

    def test_document_cookie_is_a_third_proof(self):
        # Same-site document cookie proves an earlier visit when Referer is absent.
        self.assertTrue(self.allowed(cookie="1"))
        self.assertFalse(self.allowed(cookie="0"))
        self.assertFalse(self.allowed(cookie="1", site="cross-site"))
        self.assertFalse(self.allowed(cookie="1", origin="https://evil.example"))
        self.assertFalse(self.allowed(cookie="1", origins=()))

if __name__ == "__main__":
    unittest.main()
