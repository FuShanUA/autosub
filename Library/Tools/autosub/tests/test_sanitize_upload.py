"""Desensitized-upload wiring: input discovery, pointer validity, publish choice.

ClipCut itself is never invoked here; the driver call is stubbed so these tests
stay fast and deterministic while still covering the contract the upload path
depends on.
"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

CURRENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

import sanitize_upload as su

AUTOSUB_SCRIPT = os.path.join(CURRENT_DIR, "autosub.py")


def _load_autosub():
    spec = importlib.util.spec_from_file_location(
        "autosub_sanitize_under_test", AUTOSUB_SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class SanitizeInputDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _touch(self, name, content=b"1"):
        path = os.path.join(self.temp_dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def test_source_video_skips_hardsub_and_subdirectories(self):
        self._touch("Talk [abc] [1080p].mp4", b"clean")
        self._touch("Talk [abc] [1080p]_hardsub.mp4", b"burned")
        self._touch("clips/00_CleanCut_net.mp4", b"net")
        self._touch("sanitized/other.mp4", b"san")

        found = su.find_source_video(self.temp_dir)

        self.assertEqual(os.path.basename(found), "Talk [abc] [1080p].mp4")

    def test_bilingual_srt_skips_glossary_overlay(self):
        self._touch("Talk [abc] [1080p].notes.bi.srt", b"notes")
        self._touch("Talk [abc] [1080p].bi.srt", b"bi")
        self._touch("Talk [abc] [1080p].cn.srt", b"cn")

        found = su.find_bilingual_srt(self.temp_dir)

        self.assertEqual(os.path.basename(found), "Talk [abc] [1080p].bi.srt")


class SanitizePointerValidityTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.source_video = self._write("Talk [abc] [1080p].mp4", b"clean-video")
        self.source_srt = self._write("Talk [abc] [1080p].bi.srt", b"cue")
        self.net_video = self._write("clips/net.mp4", b"net-video")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _write(self, relpath, content):
        path = os.path.join(self.temp_dir, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def _write_pointer(self, **overrides):
        pointer = {
            "video_path": self.net_video,
            "cn_srt": "",
            "bi_srt": "",
            "segment_count": 1,
            "source_video": self.source_video,
            "source_subtitle": self.source_srt,
            "source_video_size": os.path.getsize(self.source_video),
            "source_subtitle_sha256": su._sha256(self.source_srt),
        }
        pointer.update(overrides)
        os.makedirs(su.sanitize_dir(self.temp_dir), exist_ok=True)
        with open(su.pointer_path(self.temp_dir), "w", encoding="utf-8") as handle:
            json.dump(pointer, handle, ensure_ascii=False)
        return pointer

    def test_no_pointer_means_not_sanitized(self):
        self.assertFalse(su.sanitized_is_current(self.temp_dir))
        self.assertIsNone(su.find_sanitized_hardsub_video(self.temp_dir))

    def test_matching_pointer_exposes_net_video(self):
        self._write_pointer()

        self.assertTrue(su.sanitized_is_current(self.temp_dir))
        self.assertEqual(
            su.find_sanitized_hardsub_video(self.temp_dir), self.net_video
        )

    def test_changed_subtitle_invalidates_the_net_video(self):
        """Re-translating must never publish a net cut of the old subtitles."""
        self._write_pointer()
        with open(self.source_srt, "wb") as handle:
            handle.write(b"cue rewritten")

        self.assertFalse(su.sanitized_is_current(self.temp_dir))
        self.assertIsNone(su.find_sanitized_hardsub_video(self.temp_dir))

    def test_missing_net_video_invalidates_pointer(self):
        self._write_pointer()
        os.remove(self.net_video)

        self.assertFalse(su.sanitized_is_current(self.temp_dir))
        self.assertIsNone(su.find_sanitized_hardsub_video(self.temp_dir))

    def test_clean_scan_is_current_without_a_net_video(self):
        """Nothing flagged means the original is publishable, not a failure."""
        self._write_pointer(video_path="", segment_count=0)

        self.assertTrue(su.sanitized_is_current(self.temp_dir))
        self.assertIsNone(su.find_sanitized_hardsub_video(self.temp_dir))


class EnsureSanitizedUploadTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.source_video = self._write("Talk [abc] [1080p].mp4", b"clean-video")
        self.source_srt = self._write("Talk [abc] [1080p].bi.srt", b"cue")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _write(self, relpath, content):
        path = os.path.join(self.temp_dir, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def test_disabled_by_default_returns_none(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTOSUB_SANITIZE_UPLOAD", None)
            self.assertFalse(su.sanitize_enabled())
            self.assertIsNone(
                su.ensure_sanitized_upload(self.temp_dir, allow_subprocess=False)
            )

    def test_missing_clipcut_is_reported_not_raised(self):
        logs = []
        with patch.object(su, "sanitize_tool_available", return_value=(False, "没有 ClipCut")):
            result = su.ensure_sanitized_upload(
                self.temp_dir,
                on_log=logs.append,
                allow_subprocess=True,
            )

        self.assertIsNone(result)
        self.assertTrue(any("没有 ClipCut" in line for line in logs))

    def test_driver_failure_returns_none_so_callers_can_block_upload(self):
        with patch.object(su, "sanitize_tool_available", return_value=(True, "")), \
             patch.object(su, "_run_driver", return_value=None):
            result = su.ensure_sanitized_upload(
                self.temp_dir, allow_subprocess=True
            )

        self.assertIsNone(result)
        self.assertFalse(os.path.exists(su.pointer_path(self.temp_dir)))

    def test_success_stamps_freshness_markers(self):
        net_video = self._write("clips/net.mp4", b"net-video")
        payload = {
            "ok": True,
            "video_path": net_video,
            "bi_srt": "",
            "cn_srt": "",
            "report_path": "",
            "segment_count": 2,
            "audio_mute_span_count": 3,
            "source_video": self.source_video,
            "source_subtitle": self.source_srt,
            "project_json": "",
        }
        with patch.object(su, "sanitize_tool_available", return_value=(True, "")), \
             patch.object(su, "_run_driver", return_value=payload):
            pointer = su.ensure_sanitized_upload(
                self.temp_dir,
                allow_subprocess=True,
                action="mask",
                sensitivity="strict",
            )

        self.assertIsNotNone(pointer)
        self.assertEqual(pointer["segment_count"], 2)
        self.assertEqual(pointer["action"], "mask")
        self.assertEqual(pointer["sensitivity"], "strict")
        self.assertEqual(
            pointer["source_subtitle_sha256"], su._sha256(self.source_srt)
        )
        self.assertEqual(
            pointer["source_video_size"], os.path.getsize(self.source_video)
        )
        self.assertTrue(su.sanitized_is_current(self.temp_dir))
        self.assertEqual(
            su.find_sanitized_hardsub_video(self.temp_dir), net_video
        )

    def test_second_call_reuses_without_invoking_the_driver(self):
        net_video = self._write("clips/net.mp4", b"net-video")
        payload = {
            "ok": True,
            "video_path": net_video,
            "segment_count": 1,
            "audio_mute_span_count": 1,
            "source_video": self.source_video,
            "source_subtitle": self.source_srt,
        }
        with patch.object(su, "sanitize_tool_available", return_value=(True, "")), \
             patch.object(su, "_run_driver", return_value=payload) as driver:
            su.ensure_sanitized_upload(self.temp_dir, allow_subprocess=True)
            su.ensure_sanitized_upload(self.temp_dir, allow_subprocess=True)

        self.assertEqual(driver.call_count, 1)


class PublishVideoSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.module = _load_autosub()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)
        sys.modules.pop("autosub_sanitize_under_test", None)

    def test_publish_prefers_sanitized_then_noads_then_hardsub(self):
        with patch.object(
            self.module, "find_sanitized_hardsub_video", return_value="/tmp/net.mp4"
        ), patch.object(
            self.module, "find_noads_hardsub_video", return_value="/tmp/noads.mp4"
        ), patch.object(
            self.module, "find_hardsub_video", return_value="/tmp/full.mp4"
        ):
            self.assertEqual(
                self.module.find_publish_video(self.temp_dir), "/tmp/net.mp4"
            )

        with patch.object(
            self.module, "find_sanitized_hardsub_video", return_value=None
        ), patch.object(
            self.module, "find_noads_hardsub_video", return_value="/tmp/noads.mp4"
        ), patch.object(
            self.module, "find_hardsub_video", return_value="/tmp/full.mp4"
        ):
            self.assertEqual(
                self.module.find_publish_video(self.temp_dir), "/tmp/noads.mp4"
            )

    def test_bili_cmd_uploads_the_sanitized_video(self):
        python = os.path.join(self.temp_dir, "python")
        script = os.path.join(self.temp_dir, "bili_upload.py")
        local = os.path.join(self.temp_dir, "Talk_hardsub.mp4")
        for path in (python, script, local):
            with open(path, "wb") as handle:
                handle.write(b"1")
        net_video = "/tmp/clipcut-output/net.mp4"

        with patch.object(self.module, "BILI_SCRIPT", script), \
             patch.object(self.module, "BILI_PYTHON", python), \
             patch.object(self.module, "find_upload_hardsub_video", return_value=local), \
             patch.object(
                 self.module, "find_sanitized_hardsub_video", return_value=net_video
             ):
            cmd = self.module.build_bili_cmd(self.temp_dir, title="标题")

        self.assertEqual(cmd[3], net_video)

    def test_bili_cmd_falls_back_to_local_hardsub_without_sanitization(self):
        python = os.path.join(self.temp_dir, "python")
        script = os.path.join(self.temp_dir, "bili_upload.py")
        local = os.path.join(self.temp_dir, "Talk_hardsub.mp4")
        for path in (python, script, local):
            with open(path, "wb") as handle:
                handle.write(b"1")

        with patch.object(self.module, "BILI_SCRIPT", script), \
             patch.object(self.module, "BILI_PYTHON", python), \
             patch.object(self.module, "find_upload_hardsub_video", return_value=local), \
             patch.object(
                 self.module, "find_sanitized_hardsub_video", return_value=None
             ):
            cmd = self.module.build_bili_cmd(self.temp_dir, title="标题")

        self.assertEqual(cmd[3], local)


if __name__ == "__main__":
    unittest.main()
