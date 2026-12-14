import os
import sys
import tempfile
import unittest
from unittest.mock import patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(AUTOSUB_DIR)))
for path in (AUTOSUB_DIR, REPO_ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

from Library.Tools.hardsubber import srt_to_ass


SRT = "1\n00:00:00,000 --> 00:00:05,000\n周四，你好\nHello world again\n\n"
SRT_MIXED = "1\n00:00:00,000 --> 00:00:05,000\n周四， Anthropic 首席谈本体\n\n"


def _generate(config, srt_text=SRT):
    with tempfile.TemporaryDirectory() as tmp:
        srt = os.path.join(tmp, "in.srt")
        ass = os.path.join(tmp, "out.ass")
        with open(srt, "w", encoding="utf-8") as handle:
            handle.write(srt_text)
        srt_to_ass.generate_ass(srt_to_ass.parse_srt(srt), ass, config)
        with open(ass, "r", encoding="utf-8") as handle:
            return handle.read()


class TestFamilyResolution(unittest.TestCase):
    def setUp(self):
        srt_to_ass._FAMILY_CACHE.clear()
        self.addCleanup(srt_to_ass._FAMILY_CACHE.clear)

    def _config(self, **kw):
        config = srt_to_ass.TkinterConfig()
        config.mode = "cn"
        config.char_pop_mode = "off"
        config.char_pop = False
        for key, value in kw.items():
            setattr(config, key, value)
        return config

    def test_missing_family_is_written_as_its_substitute(self):
        config = self._config(en_font="Calibri")
        with patch.object(
            srt_to_ass, "_coretext_substitute_family",
            side_effect=lambda name: "Helvetica" if name == "Calibri" else name,
        ):
            out = _generate(config, SRT_MIXED)
        self.assertIn("Style: TextEN,Helvetica,", out)
        # The CN track's inline English override carries the same face.
        self.assertIn(r"{\fnHelvetica}", out)
        self.assertNotIn("Calibri", out)

    def test_installed_family_passes_through(self):
        config = self._config(en_font="Calibri")
        with patch.object(
            srt_to_ass, "_coretext_substitute_family", side_effect=lambda name: name
        ):
            out = _generate(config)
        self.assertIn("Style: TextEN,Calibri,", out)
        self.assertNotIn("Helvetica", out)

    def test_probe_failure_keeps_configured_family(self):
        config = self._config(en_font="Calibri")
        with patch.object(
            srt_to_ass, "_coretext_substitute_family",
            side_effect=OSError("no CoreText here"),
        ):
            out = _generate(config)
        self.assertIn("Style: TextEN,Calibri,", out)

    def test_non_macos_keeps_configured_family(self):
        config = self._config(en_font="Calibri")
        with patch.object(srt_to_ass.sys, "platform", "linux"):
            out = _generate(config)
        self.assertIn("Style: TextEN,Calibri,", out)

    def test_pop_widths_are_measured_in_the_resolved_family(self):
        config = self._config(cn_font="STKaiti", en_font="Calibri")
        config.mode = "bilingual"
        config.char_pop_mode = "bounce"
        config.char_pop = True
        seen = []

        def record(text, family, size, bold=False):
            seen.append(family)
            return 10.0 * len(text)

        with patch.object(
            srt_to_ass, "_coretext_substitute_family",
            side_effect=lambda name: "Helvetica" if name == "Calibri" else name,
        ), patch.object(srt_to_ass, "_coretext_width", side_effect=record):
            _generate(config)
        self.assertIn("Helvetica", seen)
        self.assertNotIn("Calibri", seen)


class TestEnFontPairing(unittest.TestCase):
    def test_categories(self):
        self.assertEqual(srt_to_ass.cn_font_category("HanziPen SC"), "hand")
        self.assertEqual(srt_to_ass.cn_font_category("Wawati SC"), "brush")
        self.assertEqual(srt_to_ass.cn_font_category("STKaiti"), "kai")
        self.assertEqual(srt_to_ass.cn_font_category("Songti SC"), "serif")
        self.assertEqual(srt_to_ass.cn_font_category("Yuanti SC"), "round")
        self.assertEqual(srt_to_ass.cn_font_category("PingFang SC"), "sans")
        self.assertEqual(srt_to_ass.cn_font_category("Mystery Font"), "sans")

    def test_pair_prefers_first_installed_in_class(self):
        installed = {"Bradley Hand", "Georgia"}
        self.assertEqual(
            srt_to_ass.pair_en_font("Hannotate TC", installed=lambda f: f in installed),
            "Bradley Hand",
        )
        self.assertEqual(
            srt_to_ass.pair_en_font("STKaiti", installed=lambda f: f in installed),
            "Georgia",
        )

    def test_pair_falls_back_to_last_candidate(self):
        self.assertEqual(
            srt_to_ass.pair_en_font("PingFang SC", installed=lambda f: False),
            "Arial",
        )

    def test_resolve_auto_and_passthrough(self):
        with patch.object(
            srt_to_ass, "_family_installed", side_effect=lambda f: f == "Noteworthy"
        ):
            self.assertEqual(
                srt_to_ass.resolve_en_font("auto", "HanziPen SC"), "Noteworthy"
            )
        self.assertEqual(srt_to_ass.resolve_en_font("Calibri", "HanziPen SC"), "Calibri")
        self.assertEqual(srt_to_ass.resolve_en_font("", "HanziPen SC"), "")


if __name__ == "__main__":
    unittest.main()
