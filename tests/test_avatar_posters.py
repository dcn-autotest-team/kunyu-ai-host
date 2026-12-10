"""形象展示图 poster / stage 生成的边界回归（server/avatar_posters.py）。"""

import os
import pickle
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from server.avatar_posters import (
    POSTER_NAME,
    STAGE_NAME,
    make_poster,
    make_stage,
    poster_crop,
    stage_crop,
)


class PosterCropTest(unittest.TestCase):
    def test_crop_is_four_by_five_and_keeps_headroom(self):
        frame = (1920, 1080)
        face = (1012, 150, 1232, 447)  # tpl_meeting_room_man 首帧人脸框
        left, top, right, bottom = poster_crop(frame, face)
        width, height = right - left, bottom - top
        self.assertAlmostEqual(width / height, 0.8, places=2)
        self.assertGreaterEqual(top, 0)
        self.assertLessEqual(bottom, frame[1])
        self.assertLessEqual(left, face[0])
        self.assertGreaterEqual(right, face[2])
        # 人脸中心大致落在画面上三分之一，避免大头贴或头顶贴边
        face_center = (face[1] + face[3]) / 2
        self.assertLess((face_center - top) / height, 0.45)

    def test_crop_without_face_uses_centered_portrait(self):
        left, top, right, bottom = poster_crop((1280, 720), None)
        self.assertAlmostEqual((right - left) / (bottom - top), 0.8, places=2)
        self.assertAlmostEqual((left + right) / 2, 640, places=1)


class MakePosterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.avatar_dir = Path(self.tmp.name) / "avatar"
        (self.avatar_dir / "full_imgs").mkdir(parents=True)
        Image.new("RGB", (1920, 1080), (30, 40, 60)).save(
            self.avatar_dir / "full_imgs" / "00000000.jpg", quality=80)
        with open(self.avatar_dir / "coords.pkl", "wb") as f:
            pickle.dump([(1012, 150, 1232, 447)], f)

    def test_make_poster_writes_portrait_and_reuses_it(self):
        path = make_poster(str(self.avatar_dir))
        self.assertEqual(path, str(self.avatar_dir / POSTER_NAME))
        with Image.open(path) as image:
            self.assertEqual(image.size, (640, 800))
        first_mtime = os.path.getmtime(path)
        self.assertEqual(make_poster(str(self.avatar_dir)), path)
        self.assertEqual(os.path.getmtime(path), first_mtime)

    def test_make_poster_returns_none_without_frames(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        self.assertIsNone(make_poster(str(empty)))

    def test_make_stage_writes_wide_cover_and_reuses_it(self):
        path = make_stage(str(self.avatar_dir))
        self.assertEqual(path, str(self.avatar_dir / STAGE_NAME))
        with Image.open(path) as image:
            self.assertEqual(image.size, (1280, 720))
        first_mtime = os.path.getmtime(path)
        self.assertEqual(make_stage(str(self.avatar_dir)), path)
        self.assertEqual(os.path.getmtime(path), first_mtime)

    def test_make_stage_returns_none_without_frames(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        self.assertIsNone(make_stage(str(empty)))


class StageCropTest(unittest.TestCase):
    def test_sixteen_by_nine_frame_is_kept(self):
        self.assertEqual(stage_crop((1920, 1080)), (0, 0, 1920, 1080))

    def test_portrait_frame_is_center_cropped_to_sixteen_by_nine(self):
        left, top, right, bottom = stage_crop((1080, 1920))
        self.assertAlmostEqual((right - left) / (bottom - top), 16 / 9, places=2)
        self.assertEqual(left, 0)
        self.assertEqual(right, 1080)
        self.assertAlmostEqual((top + bottom) / 2, 1920 / 2, places=1)


if __name__ == "__main__":
    unittest.main()
