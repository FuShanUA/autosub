import os
import re
import sys
import tempfile
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
# The burner lives under <repo>/Library/Tools/hardsubber, so the import root
# is four levels above this file.
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(AUTOSUB_DIR)))
for path in (AUTOSUB_DIR, REPO_ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

from Library.Tools.hardsubber import srt_to_ass


def _spans(out, tag):
    return [(int(a), int(b))
            for a, b in re.findall(r"\\t\((\d+),(\d+),\\" + tag + r"\)", out)]


def _pop_rows(out):
    """(style, x, y, text) for every absolutely positioned pop event."""
    rows = []
    for line in out.splitlines():
        if not line.startswith("Dialogue: 1,"):
            continue
        fields = line.split(",", 9)
        text = fields[9]
        m = re.search(r"\\an5\\pos\((-?\d+),(-?\d+)\)", text)
        if not m:
            continue
        rows.append((fields[3], int(m.group(1)), int(m.group(2)),
                     text[text.rfind("}") + 1:]))
    return rows

class TestCharPopContent(unittest.TestCase):
    """Fade mode: a sequential alpha reveal inside one shared line."""

    def test_cadence_follows_the_cue(self):
        # Four glyphs over 5s own a 1250ms slot each; the fade is capped by it.
        out = srt_to_ass._char_pop_content(r"{\fnX}AB{\r}\NCD", 5000.0, 200)
        self.assertIn(r"{\fnX}", out)
        self.assertIn(r"{\r}", out)
        self.assertIn(r"\N", out)
        self.assertIn(r"{\alpha&HFF&\t(0,200,\alpha&H00&)}A", out)
        self.assertIn(r"{\alpha&HFF&\t(1250,1450,\alpha&H00&)}B", out)
        self.assertIn(r"{\alpha&HFF&\t(2500,2700,\alpha&H00&)}C", out)
        self.assertIn(r"{\alpha&HFF&\t(3750,3950,\alpha&H00&)}D", out)

    def test_reveals_never_overlap(self):
        out = srt_to_ass._char_pop_content("我用这最后两分钟问大家", 4000.0, 110)
        spans = _spans(out, "alpha&H00&")
        self.assertEqual(len(spans), 11)
        for (_ps, prev_end), (next_start, _e) in zip(spans, spans[1:]):
            self.assertLessEqual(prev_end, next_start, spans)

    def test_last_glyph_lands_as_the_cue_ends(self):
        out = srt_to_ass._char_pop_content("ABCD", 300.0, 200)
        ends = [b for _a, b in _spans(out, "alpha&H00&")]
        self.assertTrue(ends, out)
        self.assertLessEqual(abs(max(ends) - 300), 1)

    def test_whitespace_is_not_animated(self):
        out = srt_to_ass._char_pop_content("A B", 5000.0, 200)
        self.assertIn(r"{\alpha&HFF&\t(0,200,\alpha&H00&)}A", out)
        self.assertIn(r"{\alpha&HFF&\t(2500,2700,\alpha&H00&)}B", out)
        self.assertNotIn(r"\alpha&H00&)} ", out)

    def test_text_without_glyphs_is_unchanged(self):
        self.assertEqual(srt_to_ass._char_pop_content(r"{\fnX}\N", 5000.0, 120),
                         r"{\fnX}\N")


class TestCharPopAssOutput(unittest.TestCase):
    SRT = (
        "1\n"
        "00:00:00,000 --> 00:00:05,000\n"
        "你好世界 hello\n\n"
    )

    def _generate(self, mode):
        with tempfile.TemporaryDirectory() as tmp:
            srt = os.path.join(tmp, "in.srt")
            ass = os.path.join(tmp, "out.ass")
            with open(srt, "w", encoding="utf-8") as handle:
                handle.write(self.SRT)
            config = srt_to_ass.TkinterConfig()
            config.mode = "cn"
            config.char_pop_mode = mode
            config.char_pop = mode != "off"
            srt_to_ass.generate_ass(srt_to_ass.parse_srt(srt), ass, config)
            with open(ass, "r", encoding="utf-8") as handle:
                return handle.read()

    def test_bounce_emits_one_positioned_event_per_unit(self):
        out = self._generate("bounce")
        # CJK glyphs pop individually, the Latin run pops as one word.
        self.assertEqual(out.count("\\an5\\pos("), 5)
        self.assertIn(r"\fscy115", out)

    def test_bounce_reveal_spans_the_cue(self):
        out = self._generate("bounce")
        ends = [int(b) for _a, b in
                re.findall(r"\\t\((\d+),(\d+),\\fscx100\\fscy100\)", out)]
        self.assertTrue(ends)
        # Five units over 5s: the last pop must still be landing near the end.
        self.assertGreater(max(ends), 4000)
        self.assertLessEqual(max(ends), 5000)

    def test_bounce_units_keep_left_to_right_order(self):
        out = self._generate("bounce")
        xs = [int(m) for m in re.findall(r"\\pos\((\d+),", out)]
        self.assertEqual(xs, sorted(xs))

    def test_fade_mode_reveals_without_scaling(self):
        out = self._generate("fade")
        self.assertIn(r"\t(", out)
        self.assertNotIn(r"\fscy", out)
        self.assertNotIn(r"\an5\pos(", out)

    def test_off_mode_has_no_reveal(self):
        out = self._generate("off")
        self.assertNotIn(r"\t(", out)
        self.assertNotIn(r"\an5\pos(", out)


class TestBounceBilingualStyles(unittest.TestCase):
    """Bounce in bilingual mode: each language keeps its own track styling.

    Popping every line through one shared style used to draw the secondary
    language in the primary language's font, size and colour, while the
    anchors stayed measured for the real ones, so the glyphs also piled up.
    """

    SRT = (
        "1\n"
        "00:00:00,000 --> 00:00:05,000\n"
        "你好世界\n"
        "Hello world\n\n"
    )
    # The two cue lines as the pop layout sees them, keyed by track style.
    LINES = {"TextCN": "你好世界", "TextEN": "Hello world"}

    def _pops(self, main_lang):
        with tempfile.TemporaryDirectory() as tmp:
            srt = os.path.join(tmp, "in.srt")
            ass = os.path.join(tmp, "out.ass")
            with open(srt, "w", encoding="utf-8") as handle:
                handle.write(self.SRT)
            config = srt_to_ass.TkinterConfig()
            config.mode = "bilingual"
            config.main_lang = main_lang
            config.char_pop_mode = "bounce"
            config.char_pop = True
            srt_to_ass.generate_ass(srt_to_ass.parse_srt(srt), ass, config)
            with open(ass, "r", encoding="utf-8") as handle:
                return _pop_rows(handle.read()), config

    def test_each_language_pops_in_its_own_style(self):
        for main_lang in ("cn", "en"):
            rows, _config = self._pops(main_lang)
            styles = {text: style for style, _x, _y, text in rows}
            self.assertEqual(styles["Hello"], "TextEN", main_lang)
            self.assertEqual(styles["world"], "TextEN", main_lang)
            for glyph in "你好世界":
                self.assertEqual(styles[glyph], "TextCN", main_lang)

    def test_line_span_is_measured_in_the_rendering_style(self):
        # The anchors only line up with what libass draws when the measuring
        # face and size are the ones the style actually renders in.
        rows, config = self._pops("cn")
        metrics = {
            "TextCN": (config.cn_font, config.get_metrics("cn")[0]),
            "TextEN": (config.en_font, config.get_metrics("en")[0]),
        }
        by_style = {}
        for style, x, _y, text in rows:
            by_style.setdefault(style, []).append((x, text))
        self.assertEqual(set(by_style), set(self.LINES))
        for style, units in by_style.items():
            family, size = metrics[style]
            units.sort()
            first_x, first_t = units[0]
            last_x, last_t = units[-1]
            span = (last_x - first_x) + (
                srt_to_ass._pop_width(first_t, family, size)
                + srt_to_ass._pop_width(last_t, family, size)
            ) / 2.0
            want = srt_to_ass._pop_width(self.LINES[style], family, size)
            # Centres are written as whole pixels; allow a pixel per edge.
            self.assertLessEqual(abs(span - want), 2.0, style)

    def test_bilingual_lines_do_not_share_a_row(self):
        rows, config = self._pops("cn")
        fs_cn = config.get_metrics("cn")[0]
        fs_en = config.get_metrics("en")[0]
        ys = {style: {y for s, _x, y, _t in rows if s == style}
              for style in ("TextCN", "TextEN")}
        gap = abs(max(ys["TextCN"]) - min(ys["TextEN"]))
        # Centred glyphs reach half a font size each way, so the two rows need
        # at least the mean of the two sizes between them.
        self.assertGreaterEqual(gap, (fs_cn + fs_en) / 2.0)


if __name__ == "__main__":
    unittest.main()
