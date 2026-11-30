import importlib.util
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

CURRENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUTOSUB_SCRIPT = os.path.join(CURRENT_DIR, "autosub.py")


class TestUploadVisibilityDefaults(unittest.TestCase):
    """Both platforms must keep their private/draft default unless the user
    explicitly opts into public publishing."""

    def _load_module(self):
        spec = importlib.util.spec_from_file_location(
            "autosub_visibility_under_test", AUTOSUB_SCRIPT
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return spec, module

    def _fixture(self, temp_dir):
        python = os.path.join(temp_dir, "python")
        script = os.path.join(temp_dir, "upload.py")
        video = os.path.join(temp_dir, "video_hardsub.mp4")
        for path in (python, script, video):
            with open(path, "wb") as handle:
                handle.write(b"1")
        return python, script, video

    def test_bili_stays_private_unless_public_is_requested(self):
        spec, module = self._load_module()
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                python, script, video = self._fixture(temp_dir)
                with patch.object(module, "BILI_SCRIPT", script), \
                     patch.object(module, "BILI_PYTHON", python), \
                     patch.object(module, "find_upload_hardsub_video", lambda _w: video):
                    default_cmd = module.build_bili_cmd(temp_dir)
                    public_cmd = module.build_bili_cmd(temp_dir, public=True)
            self.assertIsNotNone(default_cmd)
            self.assertNotIn("--public", default_cmd)
            self.assertIn("--public", public_cmd)
        finally:
            sys.modules.pop("autosub_visibility_under_test", None)

    def test_wechat_stays_draft_unless_public_is_requested(self):
        spec, module = self._load_module()
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                python, script, video = self._fixture(temp_dir)
                with patch.object(module, "WECHAT_SCRIPT", script), \
                     patch.object(module, "WECHAT_PYTHON", python), \
                     patch.object(module, "find_upload_hardsub_video", lambda _w: video), \
                     patch.object(module, "get_video_duration", lambda _p: 600):
                    default_cmd = module.build_wechat_cmd(temp_dir)
                    public_cmd = module.build_wechat_cmd(temp_dir, public=True)
            self.assertIsNotNone(default_cmd)
            self.assertNotIn("--public", default_cmd)
            self.assertIn("--public", public_cmd)
        finally:
            sys.modules.pop("autosub_visibility_under_test", None)

    def test_xhs_stays_draft_and_caps_the_note_title(self):
        """Xiaohongshu keeps the draft default and the platform's 20-char title."""
        spec, module = self._load_module()
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                python, script, video = self._fixture(temp_dir)
                cookies = os.path.join(temp_dir, "cookies_xhs.json")
                with open(cookies, "wb") as handle:
                    handle.write(b"1")
                with patch.object(module, "XHS_SCRIPT", script), \
                     patch.object(module, "XHS_PYTHON", python), \
                     patch.object(module, "XHS_COOKIES", cookies), \
                     patch.object(module, "find_upload_hardsub_video", lambda _w: video):
                    draft_cmd = module.build_xhs_cmd(
                        temp_dir,
                        title="数据要素市场化的三重逻辑与落地路径选择方法论",
                        tags="数据要素, DCMM、数据治理",
                    )
                    public_cmd = module.build_xhs_cmd(temp_dir, title="标题", public=True)
                    collection_cmd = module.build_xhs_cmd(
                        temp_dir, title="标题", collection="合集A"
                    )
                with patch.object(module, "XHS_SCRIPT", script), \
                     patch.object(module, "XHS_PYTHON", python), \
                     patch.object(module, "XHS_COOKIES", cookies), \
                     patch.object(module, "find_upload_hardsub_video", lambda _w: None):
                    missing_cmd = module.build_xhs_cmd(temp_dir)
            # Positional CLI: video, title, desc, is_publish, is_original.
            self.assertEqual(draft_cmd[3], video)
            self.assertEqual(len(draft_cmd[4]), module.XHS_TITLE_MAX_CHARS)
            self.assertEqual(draft_cmd[5], "#数据要素 #DCMM #数据治理")
            self.assertEqual(draft_cmd[6], "0")
            self.assertEqual(draft_cmd[7], "0")
            self.assertEqual(len(draft_cmd), 8)
            self.assertEqual(public_cmd[6], "1")
            self.assertEqual(collection_cmd[-1], "合集A")
            self.assertIsNone(missing_cmd)
        finally:
            sys.modules.pop("autosub_visibility_under_test", None)


if __name__ == "__main__":
    unittest.main()
