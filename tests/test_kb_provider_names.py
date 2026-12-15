"""Provider-name validation shared by /api/kb/brief (#385).

Pure logic only: no service, no aiohttp.  The route's 400/200 contract is
covered by tests.test_kb_brief_route; this module pins the allowed-name set
so a newly registered provider cannot be rejected by the route.
"""
import unittest
from unittest.mock import patch

from host.kb import base


class ProviderNamesTest(unittest.TestCase):
    def test_builtin_provider_names(self):
        names = base.provider_names()
        self.assertEqual(names, sorted(set(names)))
        self.assertIn("local", names)
        self.assertIn("openviking", names)
        self.assertTrue(base.is_known_provider("local"))
        self.assertTrue(base.is_known_provider("openviking"))

    def test_registered_provider_is_known(self):
        with patch.dict(base._PROVIDERS, {"beta": lambda: None}):
            self.assertIn("beta", base.provider_names())
            self.assertTrue(base.is_known_provider("Beta"))
        self.assertNotIn("beta", base.provider_names())

    def test_names_are_trimmed_and_case_insensitive(self):
        for value in ("local", " LOCAL ", "Local", "openviking", "OpenViking"):
            self.assertTrue(base.is_known_provider(value), value)
        for value in (None, "", "   ", "nope", "local2"):
            self.assertFalse(base.is_known_provider(value), value)


if __name__ == "__main__":
    unittest.main()
