"""#390 session selector: pure `file=` normalization (stdlib only)."""
import unittest

from host.minutes.doc_ref import normalize_minutes_file


class NormalizeMinutesFileTest(unittest.TestCase):
    def test_accepts_rendered_markdown_basename(self):
        self.assertEqual(normalize_minutes_file("20261212-102255-426573.md"),
                         "20261212-102255-426573.md")
        self.assertEqual(normalize_minutes_file(" 20261212-102255-426573.md "),
                         "20261212-102255-426573.md")

    def test_absent_value_is_rejected_by_the_pure_helper(self):
        for bad in (None, 42, b"x.md"):
            with self.assertRaises(ValueError):
                normalize_minutes_file(bad)

    def test_empty_or_blank_is_rejected(self):
        for bad in ("", "   "):
            with self.assertRaises(ValueError) as ctx:
                normalize_minutes_file(bad)
            self.assertIn("为空", str(ctx.exception))

    def test_paths_and_unsafe_names_are_rejected(self):
        for bad in ("/tmp/x.md", "../x.md", "a\\b.md", "x.txt", "x\n.md",
                    "x\x00.md", "C:/x.md"):
            with self.assertRaises(ValueError):
                normalize_minutes_file(bad)

    def test_length_is_bounded_in_utf8_bytes(self):
        self.assertEqual(normalize_minutes_file("a" * 252 + ".md"),
                         "a" * 252 + ".md")
        with self.assertRaises(ValueError):
            normalize_minutes_file("a" * 253 + ".md")


if __name__ == "__main__":
    unittest.main()
