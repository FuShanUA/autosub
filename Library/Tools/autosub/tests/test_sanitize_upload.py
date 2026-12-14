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

    def test_enabled_by_default(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTOSUB_SANITIZE_UPLOAD", None)
            self.assertTrue(su.sanitize_enabled())
            self.assertTrue(su.sanitize_enabled({}))

    def test_settings_and_env_can_opt_out(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTOSUB_SANITIZE_UPLOAD", None)
            self.assertFalse(su.sanitize_enabled({"sanitize_upload": False}))
            self.assertTrue(su.sanitize_enabled({"sanitize_upload": True}))
            os.environ["AUTOSUB_SANITIZE_UPLOAD"] = "0"
            try:
                self.assertFalse(su.sanitize_enabled())
                self.assertFalse(su.sanitize_enabled({"sanitize_upload": True}))
            finally:
                os.environ.pop("AUTOSUB_SANITIZE_UPLOAD", None)

    def test_disabled_run_does_not_invoke_the_driver(self):
        with patch.object(su, "_run_driver") as driver:
            result = su.ensure_sanitized_upload(
                self.temp_dir, allow_subprocess=False
            )

        self.assertIsNone(result)
        driver.assert_not_called()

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


class SanitizedUploadGateTests(unittest.TestCase):
    """The gate decides whether a public upload may proceed.

    Desensitization is on by default now, so the distinction that matters is
    between "ClipCut cannot run here" (upload the original) and "ClipCut ran and
    failed" (publish nothing, because safety is unproven).
    """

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

    def test_missing_clipcut_allows_the_original_upload(self):
        logs = []
        with patch.object(
            su, "sanitize_tool_available", return_value=(False, "没有 ClipCut")
        ), patch.object(su, "_run_driver") as driver:
            allow, pointer = su.sanitized_upload_gate(
                self.temp_dir, on_log=logs.append, allow_subprocess=True
            )

        self.assertTrue(allow)
        self.assertIsNone(pointer)
        driver.assert_not_called()
        self.assertTrue(any("按原版上传" in line for line in logs))

    def test_missing_clean_plate_is_not_applicable_and_allows_upload(self):
        """A project with only a hardsub cannot be re-burned, so do not brick it.

        This is deliberately different from a scan that ran and failed: nothing
        here was checked, but nothing could have been, so the upload proceeds
        with a loud warning instead of silently stopping the pipeline.
        """
        hardsub_only = tempfile.mkdtemp()
        self.addCleanup(
            lambda: __import__("shutil").rmtree(hardsub_only, ignore_errors=True)
        )
        with open(os.path.join(hardsub_only, "Talk_hardsub.mp4"), "wb") as handle:
            handle.write(b"burned")

        logs = []
        with patch.object(su, "sanitize_tool_available", return_value=(True, "")), \
             patch.object(su, "_run_driver") as driver:
            allow, pointer = su.sanitized_upload_gate(
                hardsub_only, on_log=logs.append, allow_subprocess=True
            )

        self.assertTrue(allow)
        self.assertIsNone(pointer)
        driver.assert_not_called()
        self.assertTrue(any("无法脱敏" in line for line in logs))

    def test_inputs_present_requires_both_plate_and_bilingual_track(self):
        self.assertTrue(su.sanitize_inputs_present(self.temp_dir))
        os.remove(self.source_srt)
        self.assertFalse(su.sanitize_inputs_present(self.temp_dir))

    def test_failed_scan_blocks_public_upload(self):
        logs = []
        with patch.object(su, "sanitize_tool_available", return_value=(True, "")), \
             patch.object(su, "_run_driver", return_value=None):
            allow, pointer = su.sanitized_upload_gate(
                self.temp_dir, on_log=logs.append, allow_subprocess=True
            )

        self.assertFalse(allow)
        self.assertIsNone(pointer)
        self.assertTrue(any("已停止公开平台上传" in line for line in logs))

    def test_successful_scan_allows_upload_and_returns_pointer(self):
        net_video = self._write("clips/net.mp4", b"net-video")
        payload = {
            "ok": True,
            "video_path": net_video,
            "segment_count": 1,
            "audio_mute_span_count": 2,
            "source_video": self.source_video,
            "source_subtitle": self.source_srt,
        }
        with patch.object(su, "sanitize_tool_available", return_value=(True, "")), \
             patch.object(su, "_run_driver", return_value=payload):
            allow, pointer = su.sanitized_upload_gate(
                self.temp_dir, allow_subprocess=True
            )

        self.assertTrue(allow)
        self.assertIsNotNone(pointer)
        self.assertEqual(pointer["video_path"], net_video)
        self.assertEqual(
            su.find_sanitized_hardsub_video(self.temp_dir), net_video
        )

    def test_switched_off_never_invokes_clipcut(self):
        with patch.object(su, "_run_driver") as driver:
            allow, pointer = su.sanitized_upload_gate(
                self.temp_dir, allow_subprocess=False
            )

        self.assertTrue(allow)
        self.assertIsNone(pointer)
        driver.assert_not_called()

    def test_default_resolution_happens_inside_the_gate(self):
        """allow_subprocess=None must consult the env/settings default."""
        with patch.object(su, "sanitize_enabled", return_value=False) as enabled, \
             patch.object(su, "_run_driver") as driver:
            allow, _pointer = su.sanitized_upload_gate(self.temp_dir)

        self.assertTrue(allow)
        enabled.assert_called_once()
        driver.assert_not_called()


class PublishVideoSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.module = _load_autosub()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)
        sys.modules.pop("autosub_sanitize_under_test", None)

    def test_publish_prefers_sanitized_then_noads_then_hardsub(self):
        with patch.object(self.module, "sanitize_enabled", return_value=True), \
             patch.object(
            self.module, "find_sanitized_hardsub_video", return_value="/tmp/net.mp4"
        ), patch.object(
            self.module, "find_noads_hardsub_video", return_value="/tmp/noads.mp4"
        ), patch.object(
            self.module, "find_hardsub_video", return_value="/tmp/full.mp4"
        ):
            self.assertEqual(
                self.module.find_publish_video(self.temp_dir), "/tmp/net.mp4"
            )

        with patch.object(self.module, "sanitize_enabled", return_value=True), \
             patch.object(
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
             patch.object(self.module, "sanitize_enabled", return_value=True), \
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
             patch.object(self.module, "sanitize_enabled", return_value=True), \
             patch.object(self.module, "find_upload_hardsub_video", return_value=local), \
             patch.object(
                 self.module, "find_sanitized_hardsub_video", return_value=None
             ):
            cmd = self.module.build_bili_cmd(self.temp_dir, title="标题")

        self.assertEqual(cmd[3], local)

    def test_switched_off_publishes_original_even_if_a_net_version_exists(self):
        """--no-sanitize-upload must win over a net version left by an earlier run.

        Otherwise the flag looks broken: the user asks for the original and still
        gets the starred cut, with no way to tell why.
        """
        python = os.path.join(self.temp_dir, "python")
        script = os.path.join(self.temp_dir, "bili_upload.py")
        local = os.path.join(self.temp_dir, "Talk_hardsub.mp4")
        for path in (python, script, local):
            with open(path, "wb") as handle:
                handle.write(b"1")

        with patch.object(self.module, "BILI_SCRIPT", script), \
             patch.object(self.module, "BILI_PYTHON", python), \
             patch.object(self.module, "sanitize_enabled", return_value=False), \
             patch.object(self.module, "find_upload_hardsub_video", return_value=local), \
             patch.object(
                 self.module,
                 "find_sanitized_hardsub_video",
                 return_value="/tmp/leftover-net.mp4",
             ):
            cmd = self.module.build_bili_cmd(self.temp_dir, title="标题")

        self.assertEqual(cmd[3], local)


if __name__ == "__main__":
    unittest.main()
