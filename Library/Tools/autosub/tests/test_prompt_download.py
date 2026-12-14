import json
import os
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

from ttkbootstrap.style import Style

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import autosub
import autosub_gui
import prompt_download
from autosub_gui import AutoSubGUI

SRT = """1
00:00:00,000 --> 00:00:10,000
opening chat

2
00:00:10,000 --> 00:00:20,000
Palantir valuation talk

3
00:00:20,000 --> 00:00:30,000
still on the stock price

4
00:01:00,000 --> 00:01:10,000
unrelated cooking segment

5
00:01:10,000 --> 00:01:20,000
back to Palantir shares

6
00:01:20,000 --> 00:01:30,000
closing remarks on the stock

7
00:01:30,000 --> 00:01:40,000
one last point on the share price
"""

VTT = """WEBVTT

00:00:00.000 --> 00:00:10.000
hello there

00:00:10.000 --> 00:00:20.000
second cue
"""

SEGMENTS_JSON = json.dumps({
    "segments": [
        {"title": "估值讨论", "start_utt": 0, "end_utt": 2},
        {"title": "股份收尾", "start_utt": 4, "end_utt": 6},
    ],
    "excluded_mentions": [],
})


class TestCaptionParsing(unittest.TestCase):
    def test_srt_utterances(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.srt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(SRT)
            utts = prompt_download.load_utterances(path)
        self.assertEqual(len(utts), 7)
        self.assertEqual(utts[0]["start"], 0.0)
        self.assertEqual(utts[3]["start"], 60.0)
        self.assertEqual([u["id"] for u in utts], list(range(7)))

    def test_vtt_utterances(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.vtt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(VTT)
            utts = prompt_download.load_utterances(path)
        self.assertEqual([u["text"] for u in utts], ["hello there", "second cue"])


class TestSelection(unittest.TestCase):
    def _utts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.srt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(SRT)
            return prompt_download.load_utterances(path)

    def test_segments_merge_and_filter(self):
        segments = prompt_download.select_segments(
            self._utts(), "Palantir 股票", generate=lambda _p: SEGMENTS_JSON,
            log=lambda _m: None,
        )
        self.assertEqual(
            [(s["start"], s["end"]) for s in segments], [(0.0, 30.0), (70.0, 100.0)]
        )

    def test_out_of_range_ids_are_clamped(self):
        payload = json.dumps({"segments": [{"start_utt": 1, "end_utt": 99}]})
        segments = prompt_download.select_segments(
            self._utts(), "x", generate=lambda _p: payload, log=lambda _m: None,
        )
        self.assertEqual(segments[0]["start"], 10.0)
        self.assertEqual(segments[0]["end"], 100.0)

    def test_short_segments_fall_back(self):
        payload = json.dumps({"segments": [{"start_utt": 0, "end_utt": 0}]})
        segments = prompt_download.select_segments(
            self._utts(), "x", generate=lambda _p: payload, log=lambda _m: None,
        )
        self.assertEqual([(s["start"], s["end"]) for s in segments], [(0.0, 10.0)])

    def test_merge_ranges_pads_and_fuses(self):
        ranges = prompt_download.merge_ranges(
            [{"start": 10.0, "end": 20.0}, {"start": 28.0, "end": 40.0}],
            pad=2.0, gap=12.0, duration=60.0,
        )
        self.assertEqual(ranges, [(8.0, 42.0)])
        clamped = prompt_download.merge_ranges(
            [{"start": 50.0, "end": 80.0}], pad=2.0, gap=12.0, duration=60.0
        )
        self.assertEqual(clamped, [(48.0, 60.0)])


class TestSubtitleCut(unittest.TestCase):
    def test_cut_shifts_onto_merged_timeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "full.en.srt")
            with open(src, "w", encoding="utf-8") as fh:
                fh.write(SRT)
            out = os.path.join(tmp, "cut.en.srt")
            self.assertTrue(
                prompt_download.cut_subtitle(src, [(10.0, 30.0), (70.0, 100.0)], out)
            )
            cues = prompt_download.load_utterances(out)
        self.assertEqual([c["text"] for c in cues], [
            "Palantir valuation talk",
            "still on the stock price",
            "back to Palantir shares",
            "closing remarks on the stock",
            "one last point on the share price",
        ])
        # Second block starts where the first downloaded range ended.
        self.assertEqual(cues[2]["start"], 20.0)


class TestPlanWiring(unittest.TestCase):
    def test_plan_returns_ranges_from_captions(self):
        with tempfile.TemporaryDirectory() as tmp:
            def fake_fetch(url, workdir, cookies=None, **kw):
                with open(os.path.join(workdir, "v.en.srt"), "w", encoding="utf-8") as fh:
                    fh.write(SRT)
                return True
            with patch.object(autosub, "fetch_captions_only", side_effect=fake_fetch), \
                 patch.object(
                     autosub, "_generate_content_with_timeout",
                     return_value=SEGMENTS_JSON,
                 ):
                ranges = autosub.plan_prompt_download(
                    "https://example.invalid/v", tmp, None, "Palantir 股票",
                )
        self.assertEqual(ranges, [(0.0, 32.0), (68.0, 102.0)])

    def test_plan_falls_back_when_captions_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(autosub, "fetch_captions_only", return_value=False):
                self.assertIsNone(
                    autosub.plan_prompt_download("https://x", tmp, None, "p")
                )


class TestGuiFlag(unittest.TestCase):
    def test_prompt_flag_reaches_the_cli(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(
            autosub_gui, "SETTINGS_FILE", os.path.join(tmp.name, "s.json")
        ):
            root = tk.Tk()
            root.withdraw()
            try:
                with patch.object(AutoSubGUI, "restore_pending_input", lambda _s: None), \
                     patch.object(AutoSubGUI, "fetch_bili_seasons_async", lambda _s: None):
                    gui = AutoSubGUI(root)
                self.assertEqual(gui._prompt_download_args(), [])
                gui.prompt_download_var.set(True)
                self.assertEqual(gui._prompt_download_args(), [])
                gui.prompt_text_var.set("只保留股票部分")
                self.assertEqual(
                    gui._prompt_download_args(),
                    ["--prompt-download", "只保留股票部分"],
                )
            finally:
                root.destroy()
                Style.instance = None


if __name__ == "__main__":
    unittest.main()


class TestMultiRangeUi(unittest.TestCase):
    def _gui(self):
        import autosub_gui
        from autosub_gui import AutoSubGUI
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = patch.object(
            autosub_gui, "SETTINGS_FILE", os.path.join(tmp.name, "s.json")
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.addCleanup(setattr, Style, "instance", None)
        with patch.object(AutoSubGUI, "restore_pending_input", lambda _s: None), \
             patch.object(AutoSubGUI, "fetch_bili_seasons_async", lambda _s: None):
            gui = AutoSubGUI(root)
        return gui

    def test_sections_flag_wins_over_prompt_flag(self):
        gui = self._gui()
        gui.prompt_download_var.set(True)
        gui.prompt_text_var.set("只要股票部分")
        # No preview yet and no slow-path consent: nothing goes to the CLI.
        self.assertEqual(gui._prompt_download_cmd_args(), [])
        gui.prompt_slow_accepted = True
        self.assertEqual(
            gui._prompt_download_cmd_args(), ["--prompt-download", "只要股票部分"]
        )
        gui._set_prompt_ranges([(90, 180), (1500, 1620)])
        self.assertEqual(
            gui._prompt_download_cmd_args(),
            ["--download-sections", "90-180,1500-1620"],
        )

    def test_range_list_edits_and_timeline_sync(self):
        gui = self._gui()
        gui._set_prompt_ranges([(90, 180), (1500, 1620)])
        self.assertEqual(gui.video_range.get_ranges(), [(90.0, 180.0), (1500.0, 1620.0)])
        # The second band is an extra; picking it makes it the draggable one.
        gui._on_timeline_extra_pick(0)
        self.assertEqual(gui.video_range.start, 1500.0)
        self.assertEqual(gui.video_range.end, 1620.0)
        gui._edit_prompt_range(0, "end", "3:10")
        self.assertEqual(gui.prompt_ranges[0][1], 190.0)
        gui._delete_prompt_range(0)
        self.assertEqual(len(gui.prompt_ranges), 1)
        gui._add_prompt_range()
        self.assertEqual(gui.prompt_ranges[-1], [1620.0, 1680.0])

    def test_parse_range_text(self):
        gui = self._gui()
        self.assertEqual(gui._parse_range_text("90"), 90.0)
        self.assertEqual(gui._parse_range_text("1:30"), 90.0)
        self.assertEqual(gui._parse_range_text("00:01:30"), 90.0)
        self.assertIsNone(gui._parse_range_text("abc"))


class TestSectionsCli(unittest.TestCase):
    def test_sections_parse_into_ranges(self):
        import argparse
        parser = argparse.ArgumentParser()
        parser.add_argument("--download-sections", dest="download_sections", default="")
        args = parser.parse_args(["--download-sections", "90-180,1:00-2:00"])
        ranges = []
        for chunk in args.download_sections.split(","):
            left, _, right = chunk.partition("-")
            start = autosub.parse_time_to_seconds(left.strip())
            end = autosub.parse_time_to_seconds(right.strip())
            if end > start:
                ranges.append((start, end))
        self.assertEqual(ranges, [(90.0, 180.0), (60.0, 120.0)])


class TestClipVideo(unittest.TestCase):
    def test_clip_two_ranges(self):
        import subprocess
        ffmpeg = autosub.FFMPEG_EXE
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src.mp4")
            subprocess.run(
                [ffmpeg, "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=10",
                 "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
                 "-c:v", "libx264", "-c:a", "aac", src],
                check=True, capture_output=True,
            )
            out = os.path.join(tmp, "cut.mp4")
            result = prompt_download.clip_video(src, [(1.0, 3.0), (6.0, 8.0)], out, ffmpeg)
            self.assertEqual(result, out)
            dur = autosub.get_video_duration(out)
            self.assertGreater(dur, 3.5)
            self.assertLess(dur, 4.5)


class TestSectionStitching(unittest.TestCase):
    """Multi-section download: parts are concatenated and temps cleaned up."""

    def _make_video(self, path, seconds=10):
        import subprocess
        subprocess.run(
            [autosub.FFMPEG_EXE, "-y",
             "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=10:duration={seconds}",
             "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
             "-c:v", "libx264", "-c:a", "aac", path],
            check=True, capture_output=True,
        )

    def test_download_prompt_sections_concatenates(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = os.path.join(tmp, "proj")
            os.makedirs(work)

            def fake_download(url, workdir, cookies, **kw):
                os.makedirs(workdir, exist_ok=True)
                path = os.path.join(workdir, "part.mp4")
                self._make_video(path, seconds=2)
                return path

            with patch.object(autosub, "download_video", side_effect=fake_download):
                merged = autosub.download_prompt_sections(
                    "https://x", work, None, [(1.0, 3.0), (6.0, 8.0)], title="demo",
                )
            self.assertTrue(merged and os.path.exists(merged))
            self.assertIn("[promptcut].mp4", os.path.basename(merged))
            duration = autosub.get_video_duration(merged)
            self.assertGreater(duration, 3.5)
            self.assertLess(duration, 4.5)
            leftovers = [d for d in os.listdir(work) if d.startswith(".prompt_part_")]
            self.assertEqual(leftovers, [])

    def test_subtitle_cut_parks_the_full_captions(self):
        with tempfile.TemporaryDirectory() as tmp:
            full = os.path.join(tmp, "demo [id].en.srt")
            with open(full, "w", encoding="utf-8") as handle:
                handle.write(SRT)
            video = os.path.join(tmp, "demo [id] [promptcut].mp4")
            open(video, "wb").close()
            out = autosub.apply_prompt_subtitle_cut(tmp, video, [(10.0, 30.0)])
            self.assertTrue(out and os.path.exists(out))
            self.assertTrue(out.endswith("demo [id] [promptcut].en.srt"))
            self.assertTrue(os.path.exists(full + ".full.txt"))
            self.assertFalse(os.path.exists(full))
