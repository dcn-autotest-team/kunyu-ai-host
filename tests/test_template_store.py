"""#338 会议模板存储：stdlib-only（进 scripts/ci_static_modules.txt）。

覆盖服务端生成 id、严格 uuid4 校验、name/agenda/64KB 上限、agenda 元素校验、
原子写入（无临时文件残留）与 0600 权限，以及损坏文件不拖垮列表。
"""
import json
import os
import stat
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import template_store  # noqa: E402


def agenda_item(title="环节", minutes=5, goal="要点"):
    return {"title": title, "minutes": minutes, "goal": goal}


class TemplateStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "templates"
        self.store = template_store.TemplateStore(self.root)

    def test_create_list_and_get_use_server_generated_uuid4(self):
        record = self.store.create({"name": "周会模板",
                                    "agenda": [agenda_item("开场", 5, "确认上周行动"),
                                               agenda_item("议题", 30, "两项决策")]})
        self.assertRegex(record["id"], template_store.ID_RE)
        self.assertEqual(uuid.UUID(record["id"]).version, 4)
        self.assertEqual(record["name"], "周会模板")
        self.assertEqual(record["agenda"][1]["goal"], "两项决策")

        items = self.store.list()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["item_count"], 2)
        self.assertEqual(items[0]["duration_minutes"], 35)
        self.assertEqual(self.store.get(record["id"]), record)

    def test_client_id_and_unknown_fields_are_rejected(self):
        for payload in (
            {"id": str(uuid.uuid4()), "name": "x", "agenda": []},
            {"name": "x", "agenda": [], "owner": "someone"},
            {"name": "x", "agenda": [{"title": "a", "minutes": 5, "goal": "", "note": "x"}]},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(template_store.TemplateInvalid):
                    self.store.create(payload)
        self.assertFalse(self.root.exists())

    def test_strict_uuid_format_and_no_path_join(self):
        for value in ("../x", "..", "x/../../etc/passwd", "", "not-a-uuid",
                      str(uuid.uuid4()).upper()):
            with self.subTest(value=value):
                with self.assertRaises(template_store.TemplateInvalid):
                    self.store.path_for(value)
                with self.assertRaises(template_store.TemplateInvalid):
                    self.store.get(value)

        missing = str(uuid.uuid4())
        with self.assertRaises(template_store.TemplateNotFound):
            self.store.get(missing)
        self.assertFalse(os.path.exists(os.path.join(self.root, missing + ".json")))

    def test_limits_name_agenda_and_json_bytes(self):
        self.store.create({"name": "字" * template_store.NAME_MAX, "agenda": []})
        for name in ("字" * (template_store.NAME_MAX + 1), "   ", 42, None):
            with self.subTest(name=name):
                with self.assertRaises(template_store.TemplateInvalid):
                    self.store.create({"name": name, "agenda": []})

        full = {"name": "满", "agenda": [agenda_item(f"环节 {i}") for i in range(template_store.AGENDA_MAX)]}
        self.assertEqual(len(self.store.create(full)["agenda"]), template_store.AGENDA_MAX)
        too_many = {"name": "超", "agenda": [agenda_item(f"环节 {i}") for i in range(template_store.AGENDA_MAX + 1)]}
        with self.assertRaises(template_store.TemplateInvalid):
            self.store.create(too_many)

        huge = {"name": "大", "agenda": [agenda_item("x", 5, "字" * 70000)]}
        with self.assertRaises(template_store.TemplateInvalid):
            self.store.create(huge)

    def test_agenda_item_validation_and_empty_agenda(self):
        for item in (
            {"title": 5, "minutes": 5, "goal": ""},
            {"title": "a", "minutes": "5", "goal": ""},
            {"title": "a", "minutes": 0, "goal": ""},
            {"title": "a", "minutes": -1, "goal": ""},
            {"title": "a", "minutes": 1.5, "goal": ""},
            {"title": "a", "minutes": True, "goal": ""},
            {"title": "a", "minutes": 5, "goal": 3},
            {"title": "a", "minutes": 5},
            [],
        ):
            with self.subTest(item=item):
                with self.assertRaises(template_store.TemplateInvalid):
                    self.store.create({"name": "x", "agenda": [item]})

        empty = self.store.create({"name": "空模板", "agenda": []})
        self.assertEqual(empty["agenda"], [])
        summary = self.store.list()[0]
        self.assertEqual((summary["item_count"], summary["duration_minutes"]), (0, 0))

    def test_minutes_null_is_allowed(self):
        record = self.store.create({"name": "待定时长", "agenda": [agenda_item("讨论", None, "议题")]})
        self.assertIsNone(record["agenda"][0]["minutes"])
        self.assertEqual(self.store.list()[0]["duration_minutes"], 0)

    def test_atomic_write_leaves_no_temp_file_and_mode_0600(self):
        record = self.store.create({"name": "原子", "agenda": [agenda_item()]})
        path = Path(self.store.path_for(record["id"]))
        self.assertTrue(path.is_file())
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), record)
        leftovers = [name for name in os.listdir(self.root) if name.startswith(".tmp-")]
        self.assertEqual(leftovers, [])
        if os.name != "nt":  # Windows 不实现 POSIX 权限位；150/Linux 是发布环境。
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o777, 0o600)

    def test_list_ignores_corrupt_and_unknown_files(self):
        good = self.store.create({"name": "正常", "agenda": []})
        os.makedirs(self.root, exist_ok=True)
        (self.root / "not-a-uuid.json").write_text("{}", encoding="utf-8")
        corrupt_id = str(uuid.uuid4())
        (self.root / (corrupt_id + ".json")).write_text('{"id": "other"}', encoding="utf-8")
        self.assertEqual([item["id"] for item in self.store.list()], [good["id"]])
        with self.assertRaises(template_store.TemplateCorrupt):
            self.store.get(corrupt_id)

    def test_name_length_counts_code_points_not_bytes(self):
        emoji = template_store.NAME_MAX * "会"
        self.assertEqual(len(emoji), template_store.NAME_MAX)
        record = self.store.create({"name": emoji, "agenda": []})
        self.assertEqual(record["name"], emoji)
