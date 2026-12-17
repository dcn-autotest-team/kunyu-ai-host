"""Home chat entry cookie matrix: pure decision, standard library only.

Runs in the GitHub static job (no aiohttp), so it must not import
``server.home_voice_chat``; route-level behavior stays in the venv gate.
"""
import unittest

from server.home_chat_entry import ENTRY_COOKIE_PROOF, entry_allowed

PUBLIC = "https://entry.example"


class EntryProofSelection(unittest.TestCase):
    def allowed(self, *, voice="1", site=None, origin=None, referer=None, cookie=None,
                origins=(PUBLIC,)):
        return entry_allowed(voice_chat=voice, site=site, origin=origin, referer=referer,
                             cookie=cookie, allowed_origins=origins)

    def test_same_origin_fetch_metadata_passes(self):
        self.assertTrue(self.allowed(site="same-origin"))

    def test_missing_fetch_metadata_with_allowlisted_referer_passes(self):
        self.assertTrue(self.allowed(referer=PUBLIC + "/index.html?from=menu"))

    def test_missing_fetch_metadata_with_document_cookie_passes(self):
        self.assertTrue(self.allowed(cookie=ENTRY_COOKIE_PROOF))

    def test_missing_fetch_metadata_without_referer_or_cookie_is_denied(self):
        self.assertFalse(self.allowed())
        self.assertFalse(self.allowed(cookie="0"))
        self.assertFalse(self.allowed(referer="https://evil.example/index.html"))

    def test_cross_site_fetch_metadata_wins_even_with_cookie(self):
        for site in ("cross-site", "same-site", "none", ""):
            self.assertFalse(self.allowed(site=site, cookie=ENTRY_COOKIE_PROOF), repr(site))

    def test_origin_null_is_denied_even_with_cookie(self):
        for origin in ("null", "NULL", " null "):
            self.assertFalse(self.allowed(origin=origin, cookie=ENTRY_COOKIE_PROOF), repr(origin))

    def test_cookie_fallback_stays_closed_without_configuration(self):
        self.assertFalse(self.allowed(cookie=ENTRY_COOKIE_PROOF, origins=()))

    def test_cookie_fallback_rejects_foreign_origin(self):
        self.assertFalse(self.allowed(cookie=ENTRY_COOKIE_PROOF,
                                      origin="https://evil.example"))

    def test_missing_voice_header_is_denied_with_cookie(self):
        for voice in (None, "", "0", "true"):
            self.assertFalse(self.allowed(voice=voice, cookie=ENTRY_COOKIE_PROOF), repr(voice))


if __name__ == "__main__":
    unittest.main()
