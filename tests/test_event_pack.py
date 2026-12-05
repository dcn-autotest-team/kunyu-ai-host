"""事件包 schema 与文件存储单元测试（unittest，无第三方依赖）。"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from event_host import store
from event_host.schema import (
    SCHEMA_ID,
    PackValidationError,
    validate_name,
    validate_pack,
)


def make_pack(pack_id="demo", title="示例大会", agenda=None, **extra):
    pack = {
        "schema": SCHEMA_ID,
        "id": pack_id,
        "title": title,
        "date": "2026-12-05",
        "meeting_id": pack_id,
        "start_at_index": 0,
        "operator": {"allow_voice_close": True},
        "agenda": agenda if agenda is not None else [
            {"id": "01", "title": "开场与致辞", "minutes": 10, "status": "pending"},
            {"id": "02", "title": "主题分享", "minutes": 5, "status": "pending"},
        ],
    }
    pack.update(extra)
    return pack


class SchemaValidationTest(unittest.TestCase):
    def test_minimal_pack_is_accepted_and_status_defaults(self):
        pack = {
            "schema": SCHEMA_ID,
            "id": "demo_1",
            "title": "Demo",
            "agenda": [{"title": "开场", "minutes": 10}],
        }
        out = validate_pack(pack)
        self.assertEqual(out["agenda"][0]["status"], "pending")
        # 可选结构缺失不拒绝，也不强行补全
        self.assertNotIn("stage", out)
        self.assertNotIn("start_at_index", out)

    def test_optional_extensions_are_preserved(self):
        pack = {
            "schema": SCHEMA_ID,
            "id": "demo",
            "title": "示例大会",
            "start_at_index": 2,
            "operator": {"allow_voice_close": False, "wake_word_required": True},
            "custom_top": {"keep": "me"},
            "agenda": [
                {"title": "开场", "minutes": 10, "custom_item": {"x": [1, 2]}},
            ],
        }
        out = validate_pack(pack)
        self.assertEqual(out["start_at_index"], 2)
        self.assertIs(out["operator"]["allow_voice_close"], False)
        self.assertEqual(out["custom_top"], {"keep": "me"})
        self.assertEqual(out["agenda"][0]["custom_item"], {"x": [1, 2]})
        # deepcopy：不改调用方对象
        self.assertNotIn("status", pack["agenda"][0])

    def test_schema_and_id_are_required(self):
        with self.assertRaises(PackValidationError):
            validate_pack({**make_pack(), "schema": "other"})
        no_schema = make_pack()
        del no_schema["schema"]
        with self.assertRaises(PackValidationError):
            validate_pack(no_schema)

        for bad_id in ("", "../evil", "a/b", ".hidden", "a b", "x" * 65, 123, None):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(PackValidationError):
                    validate_pack({**make_pack(), "id": bad_id})

    def test_title_must_be_non_empty(self):
        for title in ("", "   ", None, 123):
            with self.subTest(title=title):
                with self.assertRaises(PackValidationError):
                    validate_pack({**make_pack(), "title": title})

    def test_agenda_count_bounds(self):
        with self.assertRaises(PackValidationError):
            validate_pack(make_pack(agenda=[]))
        with self.assertRaises(PackValidationError):
            validate_pack(make_pack(agenda=[
                {"title": f"项{i}", "minutes": 5} for i in range(51)
            ]))
        out = validate_pack(make_pack(agenda=[
            {"title": f"项{i}", "minutes": 5} for i in range(50)
        ]))
        self.assertEqual(len(out["agenda"]), 50)

    def test_agenda_item_rules(self):
        bad_items = [
            {"minutes": 5},
            {"title": "   ", "minutes": 5},
            {"title": "x", "minutes": 0},
            {"title": "x", "minutes": 241},
            {"title": "x", "minutes": 1.5},
            {"title": "x", "minutes": True},
            {"title": "x", "minutes": "abc"},
            {"title": "x", "minutes": 5, "status": "unknown"},
        ]
        for item in bad_items:
            with self.subTest(item=item):
                with self.assertRaises(PackValidationError):
                    validate_pack(make_pack(agenda=[item]))

        out = validate_pack(make_pack(agenda=[
            {"title": "x", "minutes": "10", "status": "skipped"},
        ]))
        self.assertEqual(out["agenda"][0]["minutes"], 10)
        self.assertEqual(out["agenda"][0]["status"], "skipped")

    def test_validate_name_rejects_path_traversal(self):
        for bad in ("..", "../evil", "a/b", "a\\b", ".hidden", "", "x" * 65):
            with self.subTest(bad=bad):
                with self.assertRaises(PackValidationError):
                    validate_name(bad)
        self.assertEqual(validate_name("sample-conference_20261205"), "sample-conference_20261205")


class EventStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_env = os.environ.get("EVENT_PACK_DIR")
        os.environ["EVENT_PACK_DIR"] = os.path.join(self.tmp.name, "events")
        self.directory = Path(os.environ["EVENT_PACK_DIR"])

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop("EVENT_PACK_DIR", None)
        else:
            os.environ["EVENT_PACK_DIR"] = self._old_env
        self.tmp.cleanup()

    def _pack_file(self, pack_id):
        return self.directory / f"{pack_id}.json"

    def test_atomic_save_and_load(self):
        pack = make_pack("demo")
        meta = store.save_pack(pack)
        path = self._pack_file("demo")
        self.assertTrue(path.is_file())
        self.assertEqual(meta["id"], "demo")
        self.assertEqual(meta["title"], "示例大会")
        self.assertGreater(meta["size"], 0)
        self.assertTrue(meta["updated_at"])

        loaded = store.load_pack("demo")
        self.assertEqual(loaded["id"], "demo")
        self.assertEqual(loaded["start_at_index"], 0)
        self.assertFalse(list(self.directory.glob(".*.tmp")))

    def test_invalid_save_does_not_touch_existing_file(self):
        store.save_pack(make_pack("demo"))
        before = self._pack_file("demo").read_text(encoding="utf-8")
        bad = make_pack("demo", title="   ")
        with self.assertRaises(PackValidationError):
            store.save_pack(bad)
        self.assertEqual(self._pack_file("demo").read_text(encoding="utf-8"), before)
        self.assertFalse(list(self.directory.glob(".*.tmp")))

    def test_replace_failure_keeps_original_and_cleans_temp(self):
        store.save_pack(make_pack("demo"))
        before = self._pack_file("demo").read_text(encoding="utf-8")
        with patch("event_host.store.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                store.save_pack(make_pack("demo", title="新标题"))
        self.assertEqual(self._pack_file("demo").read_text(encoding="utf-8"), before)
        self.assertFalse(list(self.directory.glob(".*.tmp")))

    def test_list_metadata_and_duplicate(self):
        store.save_pack(make_pack("alpha", title="A"))
        store.save_pack(make_pack("beta", title="B"))
        items = store.list_packs()
        self.assertEqual({item["id"] for item in items}, {"alpha", "beta"})
        for item in items:
            self.assertEqual(
                set(item), {"id", "title", "date", "updated_at", "size"}
            )
            self.assertEqual(item["date"], "2026-12-05")
            self.assertGreater(item["size"], 0)

        meta = store.duplicate_pack("alpha", "gamma")
        self.assertEqual(meta["id"], "gamma")
        copied = store.load_pack("gamma")
        self.assertEqual(copied["id"], "gamma")
        self.assertEqual(copied["title"], "A")
        self.assertEqual(len(store.list_packs()), 3)
        with self.assertRaises(store.PackConflict):
            store.duplicate_pack("alpha", "gamma")

    def test_delete(self):
        store.save_pack(make_pack("demo"))
        self.assertTrue(store.delete_pack("demo"))
        self.assertFalse(self._pack_file("demo").exists())
        with self.assertRaises(store.PackNotFound):
            store.load_pack("demo")
        self.assertFalse(store.delete_pack("demo"))

    def test_path_traversal_rejected(self):
        for bad in ("..", "../evil", "a/b", "a\\b", ".hidden", "", "x" * 65, "a.json"):
            with self.subTest(bad=bad):
                with self.assertRaises(PackValidationError):
                    store.load_pack(bad)
        # 不许在目录外创建任何文件
        self.assertFalse((self.directory.parent / "evil.json").exists())
        with self.assertRaises(PackValidationError):
            store.save_pack(make_pack("../evil"))
        self.assertFalse((self.directory.parent / "evil.json").exists())

    def test_unknown_fields_roundtrip(self):
        pack = make_pack(
            subtitle="AI 联合主持",
            venue="北京·国家会议中心",
            stage={"captions": "host_only", "future_flag": True},
            qa={"mode": "strict", "faq": [{"q": "?", "a": "!"}]},
            operator={"allow_voice_close": False},
            unknown_top={"a": [1, {"b": 2}]},
        )
        pack["agenda"][0]["speaker"] = "张伟"
        pack["agenda"][0]["unknown_item"] = {"cue": "灯光"}
        store.save_pack(pack)
        loaded = store.load_pack("demo")
        for key in ("subtitle", "venue", "stage", "qa", "unknown_top"):
            self.assertEqual(loaded[key], pack[key])
        self.assertEqual(loaded["operator"]["allow_voice_close"], False)
        self.assertEqual(loaded["agenda"][0]["speaker"], "张伟")
        self.assertEqual(loaded["agenda"][0]["unknown_item"], {"cue": "灯光"})

    def test_empty_dir_seeds_inline_default_when_sample_missing(self):
        missing = Path(self.tmp.name) / "no-sample.json"
        with patch("event_host.store.SAMPLE_PACK_PATH", missing):
            items = store.list_packs()
        self.assertEqual(len(items), 1)
        seeded = store.load_pack(store.DEFAULT_PACK_ID)
        validate_pack(seeded)
        self.assertEqual(seeded["id"], store.DEFAULT_PACK_ID)

    def test_empty_dir_seeds_from_sample_file(self):
        sample = Path(self.tmp.name) / "sample_conference.json"
        sample_pack = make_pack("sample-conference-20261205", title="2026 神州鲲泰生态大会")
        sample.write_text(json.dumps(sample_pack, ensure_ascii=False), encoding="utf-8")
        with patch("event_host.store.SAMPLE_PACK_PATH", sample):
            items = store.list_packs()
        self.assertEqual([item["id"] for item in items], ["sample-conference-20261205"])
        self.assertEqual(store.load_pack("sample-conference-20261205")["title"],
                         "2026 神州鲲泰生态大会")
        self.assertTrue(self._pack_file("sample-conference-20261205").is_file())

    def test_seed_does_not_run_when_any_pack_exists(self):
        store.save_pack(make_pack("existing", title="已有"))
        sample = Path(self.tmp.name) / "sample_conference.json"
        sample.write_text(json.dumps(make_pack("should-not-appear")), encoding="utf-8")
        with patch("event_host.store.SAMPLE_PACK_PATH", sample):
            items = store.list_packs()
        self.assertEqual({item["id"] for item in items}, {"existing"})

    def test_list_skips_corrupt_files(self):
        store.save_pack(make_pack("good"))
        (self._pack_file("broken")).write_text("{not json", encoding="utf-8")
        items = store.list_packs()
        self.assertEqual([item["id"] for item in items], ["good"])

    def test_default_pack_is_valid(self):
        validate_pack(store.default_pack())


if __name__ == "__main__":
    unittest.main()
