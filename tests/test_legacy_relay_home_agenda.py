"""Keep homepage/agenda boot paths usable during staggered public relay updates."""
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest
from urllib.parse import urljoin, urlsplit

from deploy.relay.kunyu_path_proxy import rewrite_text


WEB = Path(__file__).resolve().parents[1] / "web"
# Only the path tokens this fixture exercises. Old relays prefixed these tokens
# even inside a document-relative "./..." reference.
OLD = re.compile(r"(?<!kunyu)(/minutes\.html|/docs\.html|/console\.html|/assets/|/api/)")


def resolve(value, mount):
    if mount == "old":
        value = OLD.sub(lambda m: "/kunyu" + m.group(), value)
    elif mount == "current":
        value = rewrite_text(value.encode(), "/kunyu", "text/plain", "https://example.test/kunyu").decode()
    base = "https://example.test" + ("" if mount == "root" else "/kunyu") + "/index.html"
    return urlsplit(urljoin(base, value)).path


class Markup(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.tags = []
        self.feed((WEB / page).read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class HomepageAgendaCompat(unittest.TestCase):
    def verify(self, value, path):
        for mount in ("root", "old", "current"):
            with self.subTest(mount=mount, path=path):
                self.assertEqual(resolve(value, mount), ("" if mount == "root" else "/kunyu") + "/" + path)

    def test_home_menu(self):
        entries = [a["href"] for tag, a in Markup("index.html").tags
                   if tag == "a" and a.get("role") == "menuitem"]
        for name in ("docs.html", "minutes.html"):
            (value,) = [href for href in entries if href.split("?")[0].endswith("/" + name) or href == name]
            self.verify(value, name)

    def test_english_template_library(self):
        (link,) = [a["href"] for tag, a in Markup("index-en.html").tags
                   if tag == "a" and urlsplit(a.get("href", "")).path.endswith("templates.html")]
        self.verify(link, "templates.html")

    def test_agenda_boot_and_back(self):
        tags = Markup("meeting-agenda.html").tags
        assets = [a["src"] for tag, a in tags if tag == "script" and "src" in a]
        assets.extend(a["href"] for tag, a in tags if tag == "link" and a.get("rel") == "stylesheet")
        self.assertTrue(any("meeting-agenda-page.js" in src for src in assets))
        for value in assets:
            path = urlsplit(value).path.lstrip("./")
            self.assertTrue((WEB / path).is_file(), path)
            self.verify(value, path)
        (back,) = [a["href"] for tag, a in tags if tag == "a" and "console.html" in a.get("href", "")]
        self.verify(back, "console.html")

    def test_agenda_plan_lazy_load_and_endpoint(self):
        page = (WEB / "assets/js/meeting-agenda-page.js").read_text(encoding="utf-8")
        plan = re.search(r"script\.src\s*=\s*'([^']+rehearsal-plan-client\.js[^']*)'", page)
        self.assertIsNotNone(plan)
        self.verify(plan[1], "assets/js/rehearsal-plan-client.js")
        client = (WEB / "assets/js/rehearsal-plan-client.js").read_text(encoding="utf-8")
        endpoint = re.search(r"const BASE\s*=\s*'([^']+)'", client)
        self.assertIsNotNone(endpoint)
        self.verify(endpoint[1], "api/show/rehearsal-plan")

