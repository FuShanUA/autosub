import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)
COMMON_DIR = os.path.join(os.path.dirname(AUTOSUB_DIR), "common")
if COMMON_DIR not in sys.path:
    sys.path.insert(0, COMMON_DIR)

import tkinter as tk
import smart_translate
import remove_ads
from autosub_gui import AutoSubGUI


class DummyLLMClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []

    def generate_content(self, prompt, **kwargs):
        self.prompts.append((prompt, kwargs))
        if not self.responses:
            return "[]"
        return self.responses.pop(0)


class TestSmartTranslateContentFilter(unittest.TestCase):
    def _make_blocks(self, count=6, gap=0.2, dur=2.0):
        blocks = []
        t = 0.0
        for idx in range(1, count + 1):
            blocks.append({
                "index": idx,
                "start": round(t, 3),
                "end": round(t + dur, 3),
                "lines": [f"Line {idx} text content."],
            })
            t += dur + gap
        return blocks

    def test_detect_ad_segments_preserves_contract_and_adds_metadata(self):
        blocks = self._make_blocks(4)
        client = DummyLLMClient([
            '[{"start": 2, "end": 3, "type": "sponsor", "reason": "Sponsor read"}]'
        ])
        segs = smart_translate.detect_ad_segments(blocks, client, model="glm-5.2")
        self.assertEqual(len(segs), 1)
        seg = segs[0]
        self.assertEqual(seg["start_block"], 2)
        self.assertEqual(seg["end_block"], 3)
        self.assertEqual(seg["type"], "sponsor")
        self.assertEqual(seg["kind"], "ad")
        self.assertTrue(seg["enabled"])
        self.assertEqual(seg["detector"], "llm")
        self.assertIn("Line 2 text content.", seg["quote"])
        self.assertTrue(blocks[1].get("is_ad"))
        self.assertTrue(blocks[2].get("is_ad"))
        self.assertFalse(blocks[0].get("is_ad", False))

    def test_detect_sensitive_segments_strict_balanced_loose_and_chunk_dedup(self):
        # 400 blocks triggers chunked scanning (chunk_size=350, overlap=20)
        blocks = self._make_blocks(400, gap=0.1, dur=1.0)
        chunk1_resp = json.dumps([
            {
                "start": 10,
                "end": 12,
                "subtype": "hard_redline",
                "severity": "high",
                "reason": "涉政红线讨论",
            },
            {
                "start": 335,
                "end": 342,
                "subtype": "geopolitics_confrontation",
                "severity": "medium",
                "reason": "地缘政治对抗",
            },
        ], ensure_ascii=False)
        # Chunk 2 overlaps blocks 331..350 and hits overlapping 340..345
        chunk2_resp = json.dumps([
            {
                "start": 340,
                "end": 345,
                "subtype": "geopolitics_confrontation",
                "severity": "high",
                "reason": "军事威慑推演",
            }
        ], ensure_ascii=False)
        client = DummyLLMClient([chunk1_resp, chunk2_resp])

        segs = smart_translate.detect_sensitive_segments(
            blocks, client, model="glm-5.2", sensitivity="strict"
        )
        self.assertEqual(len(client.prompts), 2)
        self.assertIn("最严格合规标准", client.prompts[0][0])
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0]["kind"], "political_sensitive")
        self.assertEqual((segs[0]["start_block"], segs[0]["end_block"]), (10, 12))
        # Overlapping chunk hits 335..342 and 340..345 must merge cleanly to 335..345
        self.assertEqual((segs[1]["start_block"], segs[1]["end_block"]), (335, 345))
        self.assertEqual(segs[1]["severity"], "high")
        self.assertTrue(blocks[339].get("is_sensitive"))

        # Check balanced and loose prompt variants select the right instructions
        small = self._make_blocks(4)
        c_bal = DummyLLMClient(["[]"])
        smart_translate.detect_sensitive_segments(small, c_bal, model="glm-5.2", sensitivity="balanced")
        self.assertIn("仅对比技术架构", c_bal.prompts[0][0])

        c_loose = DummyLLMClient(["[]"])
        smart_translate.detect_sensitive_segments(small, c_loose, model="glm-5.2", sensitivity="loose")
        self.assertIn("hard_redline", c_loose.prompts[0][0])
        self.assertIn("不要标注普通", c_loose.prompts[0][0])

    def test_detect_content_cut_segments_combines_and_sorts(self):
        blocks = self._make_blocks(10)
        client = DummyLLMClient([
            '[{"start": 7, "end": 9, "type": "outro", "reason": "Outro promo"}]',
            '[{"start": 2, "end": 3, "subtype": "hard_redline", "severity": "high", "reason": "敏感讨论"}]',
        ])
        combined = smart_translate.detect_content_cut_segments(
            blocks, client, model="glm-5.2", detect_ads=True, detect_sensitive=True, sensitivity="strict"
        )
        self.assertEqual([x["id"] for x in combined], ["cut_01", "cut_02"])
        self.assertEqual(combined[0]["kind"], "political_sensitive")
        self.assertEqual(combined[1]["kind"], "ad")


class TestRemoveAdsUpgrade(unittest.TestCase):
    def test_refine_cut_segments_no_blanket_padding_on_political_sensitive(self):
        # Clean block 1: 0..4, clean block 2: 4.1..8.0, sensitive block 3: 8.1..12.0, clean block 4: 12.1..16.0
        # Ad block 5 with 5s silent gap before it (21.1..25.0)
        blocks = [
            {"index": 1, "start": 0.0, "end": 4.0, "lines": ["clean 1"]},
            {"index": 2, "start": 4.1, "end": 8.0, "lines": ["clean 2"]},
            {"index": 3, "start": 8.1, "end": 12.0, "lines": ["sensitive"]},
            {"index": 4, "start": 12.1, "end": 16.0, "lines": ["clean 4"]},
            {"index": 5, "start": 21.1, "end": 25.0, "lines": ["sponsor"]},
            {"index": 6, "start": 30.0, "end": 34.0, "lines": ["clean 6"]},
        ]
        segments = [
            {"kind": "political_sensitive", "enabled": True, "detector": "llm", "start_time": 8.1, "end_time": 12.0},
            {"kind": "political_sensitive", "enabled": False, "detector": "llm", "start_time": 0.0, "end_time": 4.0},
            {"kind": "ad", "enabled": True, "detector": "llm", "start_time": 21.1, "end_time": 25.0},
        ]
        spans = remove_ads.refine_cut_segments(segments, blocks, media_path=None)
        self.assertEqual(len(spans), 2)
        sens_s, sens_e = spans[0]
        # Sensitive must stay tightly clamped inside neighboring speech (8.0 < sens_s <= 8.1, 12.0 <= sens_e < 12.1)
        self.assertGreaterEqual(sens_s, 8.0)
        self.assertLessEqual(sens_s, 8.1)
        self.assertGreaterEqual(sens_e, 12.0)
        self.assertLessEqual(sens_e, 12.1)
        # LLM ad should absorb >3s silent gap back to 16.0
        ad_s, ad_e = spans[1]
        self.assertLessEqual(ad_s, 16.0)
        self.assertGreaterEqual(ad_e, 25.0)

    def test_cli_detect_only_segments_json_and_auto_reencode_for_sensitive(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            srt_path = os.path.join(tmpdir, "sample.en.srt")
            with open(srt_path, "w", encoding="utf-8") as f:
                f.write(
                    "1\n00:00:00,000 --> 00:00:03,000\nClean start\n\n"
                    "2\n00:00:03,100 --> 00:00:06,000\nSensitive statement\n\n"
                    "3\n00:00:06,100 --> 00:00:09,000\nSponsor ad segment\n\n"
                    "4\n00:00:09,100 --> 00:00:12,000\nClean end\n\n"
                )
            media_path = os.path.join(tmpdir, "sample.mp4")
            hb_path = os.path.join(tmpdir, "sample_hardsub.mp4")
            with open(media_path, "wb") as f:
                f.write(b"0" * 100)
            with open(hb_path, "wb") as f:
                f.write(b"0" * 100)

            fake_client = DummyLLMClient([
                '[{"start": 3, "end": 3, "type": "midroll", "reason": "ad"}]',
                '[{"start": 2, "end": 2, "subtype": "hard_redline", "severity": "high", "reason": "红线"}]',
            ])
            with patch.object(remove_ads, "LLMClient", return_value=fake_client), \
                 patch.object(remove_ads, "detect_visual_ad_segments", return_value=[]), \
                 patch.object(remove_ads, "cut_media") as mock_cut, \
                 patch.object(sys, "argv", ["remove_ads.py", tmpdir, "--remove-sensitive", "--detect-only"]):
                remove_ads.main()

            mock_cut.assert_not_called()
            cut_json = remove_ads.cut_json_path_for(tmpdir, srt_path)
            self.assertTrue(os.path.isfile(cut_json))
            with open(cut_json, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(len(saved), 2)
            self.assertEqual({x["kind"] for x in saved}, {"ad", "political_sensitive"})

            # User disables ad, keeps only sensitive -> auto mode must invoke cut_media with reencode=True on both media and hardsub
            saved[1]["enabled"] = False  # disable ad (at index 1 after sort: 3.1s then 6.1s)
            reviewed_json = os.path.join(tmpdir, "reviewed.json")
            with open(reviewed_json, "w", encoding="utf-8") as f:
                json.dump(saved, f, ensure_ascii=False, indent=2)

            with patch.object(remove_ads, "probe_duration", return_value=12.0), \
                 patch.object(remove_ads, "cut_media") as mock_cut2, \
                 patch.object(sys, "argv", ["remove_ads.py", tmpdir, "--segments-json", reviewed_json, "--cut-mode", "auto"]):
                remove_ads.main()

            self.assertEqual(mock_cut2.call_count, 2)
            for call in mock_cut2.call_args_list:
                self.assertTrue(call.kwargs.get("reencode"), f"Expected reencode=True for sensitive cut: {call}")

    def test_real_ffmpeg_reencode_video_accurate_duration(self):
        ffmpeg = remove_ads.FFMPEG
        if not shutil.which(ffmpeg) and not os.path.exists(ffmpeg):
            self.skipTest("ffmpeg unavailable")
        with tempfile.TemporaryDirectory() as tmpdir:
            src = os.path.join(tmpdir, "in.mp4")
            out = os.path.join(tmpdir, "out.mp4")
            subprocess.run(
                [
                    ffmpeg, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=navy:s=320x240:r=24:d=12",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=12",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", src,
                ],
                check=True,
            )
            # Keep [0, 4.0] and [7.0, 12.0] -> excised 3.0s -> expect ~9.0s
            remove_ads.cut_media(src, [(0.0, 4.0), (7.0, 12.0)], out, reencode=True, cut_mode="reencode")
            self.assertTrue(os.path.isfile(out))
            dur = remove_ads.probe_duration(out)
            self.assertIsNotNone(dur)
            self.assertAlmostEqual(dur, 9.0, delta=0.45)


class TestAutoSubGUIContentCut(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        with patch.object(AutoSubGUI, "restore_pending_input", lambda _self: None):
            self.gui = AutoSubGUI(self.root)

    def tearDown(self):
        self.root.destroy()

    def test_gui_controls_and_command_builder(self):
        self.assertTrue(hasattr(self.gui, "remove_sensitive_var"))
        self.assertTrue(hasattr(self.gui, "sensitive_level_var"))

        # Political-sensitive only (no ads) + balanced + reencode + segments-json
        cmd = self.gui._build_remove_ads_cmd(
            "/tmp/proj",
            py_exe="python3",
            remove_ads=False,
            remove_sensitive=True,
            sensitivity="balanced",
            cut_mode="reencode",
            segments_json="/tmp/proj/cut.json",
            detect_only=True,
        )
        self.assertIn("--no-ads", cmd)
        self.assertIn("--remove-sensitive", cmd)
        self.assertIn("balanced", cmd)
        self.assertIn("reencode", cmd)
        self.assertIn("--segments-json", cmd)
        self.assertIn("/tmp/proj/cut.json", cmd)
        self.assertIn("--detect-only", cmd)

    def test_save_settings_persists_sensitive_options(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = os.path.join(tmpdir, "settings.json")
            self.gui.remove_ads_var.set(True)
            self.gui.remove_sensitive_var.set(True)
            self.gui.sensitive_level_var.set("balanced")
            with patch("autosub_gui.SETTINGS_FILE", settings_path), \
                 patch("autosub_gui.messagebox.showinfo"):
                self.gui.save_settings()
            with open(settings_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertTrue(saved["remove_ads"])
            self.assertTrue(saved["remove_sensitive"])
            self.assertEqual(saved["sensitive_level"], "balanced")


if __name__ == "__main__":
    unittest.main()
