"""#353: the 「立即体验」 menu must land on real pages under any deployment base.

Pure static checks (no server, no browser): every menu href is page-relative,
resolves to an existing file both at the site root and under a relay prefix
such as /kunyu, and the four internal entries stay hidden from visitors.
Run from repo root: PYTHONPATH=. python -m unittest tests.test_index_menu_links
"""
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

REPO = Path(__file__).resolve().parents[1]
INDEX = REPO / "web" / "index.html"
INTERNAL = (
    "/event/preflight.html",
    "/event/rundown.html",
    "/event/recap.html",
    "/docs.html",
)


class MenuParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_menu = 0
        self.links = []
        self._open = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "div" and attrs.get("id") == "manageDropdown":
            self.in_menu = 1
            return
        if not self.in_menu:
            return
        if tag == "div":
            self.in_menu += 1
        if tag == "a" and attrs.get("role") == "menuitem":
            self._open = {"attrs": attrs, "text": ""}
            self.links.append(self._open)

    def handle_endtag(self, tag):
        if not self.in_menu:
            return
        if tag == "div":
            self.in_menu -= 1
        elif tag == "a":
            self._open = None

    def handle_data(self, data):
        if self._open is not None:
            self._open["text"] += data


def menu_links():
    parser = MenuParser()
    parser.feed(INDEX.read_text(encoding="utf-8"))
    return parser.links


def target_file(public_path):
    """Map a served path to the file the app mounts there."""
    if public_path.startswith("/event/"):
        return REPO / "event_host" / "web" / public_path[len("/event/"):]
    return REPO / "web" / public_path.lstrip("/")


class IndexMenuLinks(unittest.TestCase):
    def test_every_entry_is_page_relative(self):
        links = menu_links()
        self.assertEqual(len(links), 11, [link["attrs"].get("href") for link in links])
        for link in links:
            href = link["attrs"].get("href", "")
            with self.subTest(href=href):
                self.assertTrue(href.startswith("./"), href)
                self.assertNotIn("//", href)
                self.assertNotIn(":", href.split("?")[0])

    def test_entries_resolve_at_root_and_under_the_relay_prefix(self):
        links = menu_links()
        for link in links:
            href = link["attrs"]["href"]
            for page in ("http://host/index.html", "http://host/kunyu/index.html",
                         "http://host/kunyu/"):
                resolved = urljoin(page, href)
                path = urlsplit(resolved).path
                if path.startswith("/kunyu/"):
                    path = path[len("/kunyu"):]
                with self.subTest(href=href, page=page):
                    self.assertTrue(target_file(path).is_file(), (path, resolved))

    def test_internal_entries_are_marked_and_hidden(self):
        links = menu_links()
        def path_of(link):
            return urlsplit(urljoin("http://host/index.html", link["attrs"]["href"])).path
        internal = [link for link in links if link["attrs"].get("data-internal") == "1"]
        self.assertEqual(sorted(path_of(link) for link in internal), sorted(INTERNAL))
        for link in internal:
            with self.subTest(href=link["attrs"]["href"]):
                self.assertIn("hidden", link["attrs"])
        visible = [path_of(link) for link in links if "hidden" not in link["attrs"]]
        self.assertEqual(len(visible), 7, visible)
        self.assertFalse(set(visible) & set(INTERNAL), visible)
        # Keyboard opens the menu on its first item: it must stay a visible entry.
        self.assertEqual(links[0]["attrs"]["href"], "./kickoff.html?edit=1")

    def test_step_numbers_have_no_gap(self):
        labels = [link["text"] for link in menu_links()]
        steps = []
        for label in labels:
            for token in label.split():
                if token.isdigit() and "第" in label and "步" in label:
                    steps.append(int(token))
        self.assertEqual(sorted(set(steps)), [1, 2, 3, 5], labels)
        host = next(label for label in labels if label.startswith("会议主持"))
        self.assertIn("辅助", host)
        self.assertIn("不计入主线五步", host)


if __name__ == "__main__":
    unittest.main()
