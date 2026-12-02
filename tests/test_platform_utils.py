import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "brain"))

import platform_utils


class PlatformUtilsTests(unittest.TestCase):
    def test_ffmpeg_env_override(self):
        with mock.patch.dict(os.environ, {"FFMPEG_PATH": "/custom/ffmpeg"}):
            self.assertEqual(platform_utils.find_ffmpeg(), "/custom/ffmpeg")

    def test_ffmpeg_always_returns_a_string(self):
        with mock.patch.dict(os.environ, {"FFMPEG_PATH": ""}):
            self.assertIsInstance(platform_utils.find_ffmpeg(), str)

    def test_device_override(self):
        try:
            import torch  # noqa: F401
        except ImportError:
            self.skipTest("torch not installed")
        with mock.patch.dict(os.environ, {"EDITH_DEVICE": "cpu"}):
            self.assertEqual(platform_utils.get_torch_device(), "cpu")


if __name__ == "__main__":
    unittest.main()
