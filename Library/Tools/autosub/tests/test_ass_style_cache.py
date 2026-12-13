import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import autosub


class TestAssStyleFingerprint(unittest.TestCase):
    def test_fingerprint_tracks_style_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "in.srt")
            open(src, "w", encoding="utf-8").close()
            gold = ["srt_to_ass.py", src, "out.ass", "--cn-color", "Gold"]
            cyan = ["srt_to_ass.py", src, "out.ass", "--cn-color", "Cyan"]
            self.assertNotEqual(
                autosub._ass_style_fingerprint(gold, [src]),
                autosub._ass_style_fingerprint(cyan, [src]),
            )
            self.assertEqual(
                autosub._ass_style_fingerprint(gold, [src]),
                autosub._ass_style_fingerprint(list(gold), [src]),
            )

    def test_fingerprint_tracks_source_edits(self):
        cmd = ["srt_to_ass.py", "in.srt", "out.ass"]
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "in.srt")
            with open(src, "w", encoding="utf-8") as handle:
                handle.write("short")
            before = autosub._ass_style_fingerprint(cmd, [src])
            with open(src, "w", encoding="utf-8") as handle:
                handle.write("a longer subtitle file")
            self.assertNotEqual(before, autosub._ass_style_fingerprint(cmd, [src]))

    def test_unrecorded_cache_counts_as_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            ass = os.path.join(tmp, "out.ass")
            self.assertTrue(autosub._ass_cache_is_stale(ass, "fp"))
            with open(ass, "w", encoding="utf-8") as handle:
                handle.write("[Script Info]\n")
            self.assertTrue(autosub._ass_cache_is_stale(ass, "fp"))
            autosub._record_ass_fingerprint(ass, "fp")
            self.assertFalse(autosub._ass_cache_is_stale(ass, "fp"))
            self.assertTrue(autosub._ass_cache_is_stale(ass, "changed"))


class TestBurnSubtitleAssCache(unittest.TestCase):
    def _burn(self, tmp, cn_color, en_color="White"):
        srt = os.path.join(tmp, "v.srt")
        video = os.path.join(tmp, "v.mp4")
        return autosub.burn_subtitle(
            video, srt, "bi", "en", "STKaiti", "Calibri", "X",
            "64", "36", cn_color, en_color,
        )

    @patch("autosub.get_video_dimensions", return_value=(480, 852))
    @patch("autosub.subprocess.Popen")
    @patch("autosub.subprocess.run")
    def test_colour_change_rebuilds_ass(self, mock_run, mock_popen, _dims):
        def fake_run(cmd, **kwargs):
            # SRT2ASS_CMD is [python, srt_to_ass.py], then srt, then ass.
            ass = next((a for a in cmd if str(a).endswith(".ass")), "")
            if ass:
                with open(ass, "w", encoding="utf-8") as handle:
                    handle.write("[Script Info]\n")
            return MagicMock(returncode=0)

        mock_run.side_effect = fake_run
        proc = MagicMock()
        proc.stdout = []
        proc.wait.return_value = 0
        proc.returncode = 0
        mock_popen.return_value = proc

        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "v.srt"), "w", encoding="utf-8") as handle:
                handle.write("1\n00:00:00,000 --> 00:00:01,000\nhi\n")
            open(os.path.join(tmp, "v.mp4"), "wb").close()

            self._burn(tmp, "Gold")
            self.assertEqual(mock_run.call_count, 1)
            self.assertIn("Gold", mock_run.call_args.args[0])

            mock_run.reset_mock()
            self._burn(tmp, "Cyan")
            self.assertEqual(
                mock_run.call_count, 1,
                "a colour change must regenerate the cached ASS",
            )
            self.assertIn("Cyan", mock_run.call_args.args[0])

            mock_run.reset_mock()
            self._burn(tmp, "Cyan")
            self.assertEqual(
                mock_run.call_count, 0,
                "an unchanged style must reuse the cached ASS",
            )

    @patch("autosub.get_video_dimensions", return_value=(480, 852))
    @patch("autosub.subprocess.Popen")
    @patch("autosub.subprocess.run")
    def test_ass_extra_reaches_generator_without_notes(self, mock_run, mock_popen, _dims):
        """ass_extra used to sit inside `if notes_path`, so switching glossary
        notes off silently dropped the track types and the subtitle position."""
        def fake_run(cmd, **kwargs):
            ass = next((a for a in cmd if str(a).endswith(".ass")), "")
            if ass:
                with open(ass, "w", encoding="utf-8") as handle:
                    handle.write("[Script Info]\n")
            return MagicMock(returncode=0)

        mock_run.side_effect = fake_run
        proc = MagicMock()
        proc.stdout = []
        proc.wait.return_value = 0
        proc.returncode = 0
        mock_popen.return_value = proc

        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "v.srt"), "w", encoding="utf-8") as handle:
                handle.write("1\n00:00:00,000 --> 00:00:01,000\nhi\n")
            open(os.path.join(tmp, "v.mp4"), "wb").close()
            autosub.burn_subtitle(
                os.path.join(tmp, "v.mp4"), os.path.join(tmp, "v.srt"),
                "bilingual", "cn", "STKaiti", "Calibri", "X", "64", "36",
                "Gold", "White",
                notes_path=None,
                ass_extra=["--cn-type", "bold", "--sub-position", "top"],
            )

        cmd = mock_run.call_args.args[0]
        self.assertNotIn("--annotations", cmd)
        self.assertEqual(cmd[cmd.index("--sub-position") + 1], "top")
        self.assertEqual(cmd[cmd.index("--cn-type") + 1], "bold")


if __name__ == "__main__":
    unittest.main()
