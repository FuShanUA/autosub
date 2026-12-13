"""The force-upload switch must override the per-platform "already went out" markers."""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import autosub

METADATA = {"wechat_title": "t", "desc": "d", "cover_title": "c"}


class TestForceUploadMarkers(unittest.TestCase):
    def _run(self, tmp, force):
        calls = {}

        def fake_trigger(workdir, **kwargs):
            calls["workdir"] = workdir
            calls["replace_existing"] = kwargs.get("replace_existing")
            return True

        with patch.object(autosub, "trigger_wechat_upload", fake_trigger), \
             patch.object(
                 autosub, "prepare_wechat_upload_metadata", return_value=dict(METADATA)
             ):
            autosub.run_post_processing_uploads(
                tmp, wechat_upload=True, force_upload=force
            )
        return calls

    def test_marker_blocks_unforced_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, ".wechat_uploaded"), "w", encoding="utf-8") as fh:
                fh.write("1")
            self.assertEqual(self._run(tmp, False), {})

    def test_force_overrides_marker_and_replaces_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, ".wechat_uploaded"), "w", encoding="utf-8") as fh:
                fh.write("1")
            calls = self._run(tmp, True)
            self.assertEqual(calls.get("workdir"), tmp)
            self.assertTrue(
                calls.get("replace_existing"),
                "a forced WeChat re-upload must replace the previous draft",
            )

    def test_no_marker_needs_no_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = self._run(tmp, False)
            self.assertEqual(calls.get("workdir"), tmp)

    def test_per_platform_force_only_touches_listed_platform(self):
        with tempfile.TemporaryDirectory() as tmp:
            for marker in (".wechat_uploaded", ".xhs_uploaded"):
                with open(os.path.join(tmp, marker), "w", encoding="utf-8") as fh:
                    fh.write("1")
            seen = []

            def fake_wechat(workdir, **kwargs):
                seen.append("wechat")
                return True

            def fake_xhs(workdir, **kwargs):
                seen.append("xhs")
                return True

            with patch.object(autosub, "trigger_wechat_upload", fake_wechat), \
                 patch.object(autosub, "trigger_xhs_upload", fake_xhs), \
                 patch.object(
                     autosub, "prepare_wechat_upload_metadata",
                     return_value=dict(METADATA),
                 ):
                autosub.run_post_processing_uploads(
                    tmp,
                    wechat_upload=True,
                    xhs_upload=True,
                    force_upload={"wechat"},
                )
            self.assertEqual(seen, ["wechat"])

    def test_force_upload_targets_helper(self):
        from types import SimpleNamespace
        self.assertFalse(autosub.force_upload_targets(SimpleNamespace()))
        self.assertIs(
            autosub.force_upload_targets(SimpleNamespace(force_upload=[])), True
        )
        self.assertEqual(
            autosub.force_upload_targets(SimpleNamespace(force_upload=["wechat"])),
            {"wechat"},
        )


if __name__ == "__main__":
    unittest.main()
