import os
import sys
import tempfile
import unittest
from pathlib import Path

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import autosub


class TestLocalSubtitlePipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workdir = os.path.join(self.tmp.name, "proj")
        os.makedirs(self.workdir, exist_ok=True)
        self.base = "demo"

    def _write(self, name, content):
        path = Path(self.tmp.name) / name
        path.write_text(content, encoding="utf-8")
        return str(path)

    def test_bilingual_srt_with_bilingual_layout_ready_for_burn(self):
        src = self._write(
            "bi.srt",
            "1\n00:00:01,000 --> 00:00:03,000\n你好世界\nHello world\n\n"
            "2\n00:00:04,000 --> 00:00:06,000\nSecond line\n第二行\n",
        )
        plan = autosub.prepare_local_subtitle(
            src, self.workdir, self.base, layout="bilingual", main_lang="en"
        )
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["detected_kind"], "bilingual")
        self.assertTrue(plan["ready_for_burn"])
        self.assertFalse(plan["needs_translation"])
        self.assertFalse(plan["needs_spellcheck"])
        self.assertTrue(plan["final_srt"].endswith("demo.bi.srt"))
        content = Path(plan["final_srt"]).read_text(encoding="utf-8")
        self.assertIn("Hello world\n你好世界", content)
        self.assertIn("Second line\n第二行", content)

    def test_bilingual_srt_with_cn_layout_strips_english(self):
        src = self._write(
            "bi_cn.srt",
            "1\n00:00:01,000 --> 00:00:03,000\n中文一句\nEnglish one\n\n"
            "2\n00:00:04,000 --> 00:00:06,000\n中文二句\nEnglish two\n",
        )
        plan = autosub.prepare_local_subtitle(
            src, self.workdir, self.base, layout="cn"
        )
        self.assertTrue(plan["ok"])
        self.assertTrue(plan["ready_for_burn"])
        self.assertEqual(plan["burn_layout"], "cn")
        self.assertTrue(plan["final_srt"].endswith("demo.cn.srt"))
        content = Path(plan["final_srt"]).read_text(encoding="utf-8")
        self.assertIn("中文一句", content)
        self.assertNotIn("English", content)

    def test_bilingual_srt_with_en_layout_strips_chinese(self):
        src = self._write(
            "bi_en.srt",
            "1\n00:00:01,000 --> 00:00:03,000\n中文一句\nEnglish one\n",
        )
        plan = autosub.prepare_local_subtitle(
            src, self.workdir, self.base, layout="en"
        )
        self.assertTrue(plan["ok"])
        self.assertTrue(plan["ready_for_burn"])
        self.assertEqual(plan["burn_layout"], "en")
        self.assertTrue(plan["final_srt"].endswith("demo.en.srt"))
        content = Path(plan["final_srt"]).read_text(encoding="utf-8")
        self.assertIn("English one", content)
        self.assertNotIn("中文", content)

    def test_cn_only_srt_with_cn_or_bilingual_layout_skips_translation(self):
        src = self._write(
            "cn.srt",
            "1\n00:00:01,000 --> 00:00:03,000\n纯中文字幕一行\n\n"
            "2\n00:00:04,000 --> 00:00:06,000\n纯中文字幕二行\n",
        )
        plan_cn = autosub.prepare_local_subtitle(
            src, self.workdir, self.base, layout="cn"
        )
        self.assertTrue(plan_cn["ok"])
        self.assertEqual(plan_cn["detected_kind"], "cn")
        self.assertTrue(plan_cn["ready_for_burn"])
        self.assertFalse(plan_cn["needs_translation"])

        plan_bi = autosub.prepare_local_subtitle(
            src, self.workdir, self.base, layout="bilingual"
        )
        self.assertTrue(plan_bi["ok"])
        self.assertTrue(plan_bi["ready_for_burn"])
        self.assertFalse(plan_bi["needs_translation"])
        self.assertTrue(plan_bi["final_srt"].endswith("demo.cn.srt"))

        plan_en = autosub.prepare_local_subtitle(
            src, self.workdir, self.base, layout="en"
        )
        self.assertTrue(plan_en["ok"])
        self.assertEqual(plan_en["burn_layout"], "cn")

    def test_english_only_srt_translates_for_bilingual_and_cn_skips_for_en(self):
        src = self._write(
            "en.srt",
            "1\n00:00:01,000 --> 00:00:03,000\nFirst English sentence.\n\n"
            "2\n00:00:04,000 --> 00:00:06,000\nSecond English sentence.\n",
        )
        for layout in ("bilingual", "cn"):
            plan = autosub.prepare_local_subtitle(
                src, self.workdir, self.base, layout=layout
            )
            self.assertTrue(plan["ok"])
            self.assertEqual(plan["detected_kind"], "foreign")
            self.assertFalse(plan["ready_for_burn"])
            self.assertTrue(plan["needs_translation"])
            self.assertTrue(plan["needs_spellcheck"])

        plan_en = autosub.prepare_local_subtitle(
            src, self.workdir, self.base, layout="en"
        )
        self.assertTrue(plan_en["ok"])
        self.assertTrue(plan_en["ready_for_burn"])
        self.assertFalse(plan_en["needs_translation"])
        self.assertTrue(plan_en["final_srt"].endswith("demo.en.srt"))

    def test_vtt_and_clip_start_offset_are_handled(self):
        src = self._write(
            "clip.vtt",
            "WEBVTT\n\n"
            "00:01.000 --> 00:03.000 align:start\nBefore clip\n\n"
            "00:12.000 --> 00:15.500\nKept <c>caption</c>\n",
        )
        plan = autosub.prepare_local_subtitle(
            src, self.workdir, self.base, layout="en", clip_start=10.0
        )
        self.assertTrue(plan["ok"])
        self.assertTrue(plan["ready_for_burn"])
        content = Path(plan["final_srt"]).read_text(encoding="utf-8")
        self.assertNotIn("Before clip", content)
        self.assertIn("00:00:02,000 --> 00:00:05,500", content)
        self.assertIn("Kept caption", content)

    def test_missing_or_malformed_subtitle_returns_error(self):
        missing = autosub.prepare_local_subtitle(
            os.path.join(self.tmp.name, "missing.srt"),
            self.workdir,
            self.base,
            layout="bilingual",
        )
        self.assertFalse(missing["ok"])

        bad = self._write("bad.srt", "not a valid subtitle file\njust random text\n")
        res = autosub.prepare_local_subtitle(
            bad, self.workdir, self.base, layout="bilingual"
        )
        self.assertFalse(res["ok"])


if __name__ == "__main__":
    unittest.main()
