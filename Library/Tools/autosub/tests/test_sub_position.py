"""Subtitle block position (bottom / top / middle) and the note band that follows."""

import os
import re
import subprocess
import sys
import tempfile
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(AUTOSUB_DIR)))
for path in (PROJECT_ROOT, AUTOSUB_DIR, CURRENT_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

try:
    from Library.Tools.hardsubber import srt_to_ass
except ModuleNotFoundError:  # flat checkout layout
    import srt_to_ass

SRT = """1
00:00:00,000 --> 00:00:04,000
第一行中文字幕

2
00:00:04,000 --> 00:00:08,000
第二行中文字幕
"""

NOTES = [{"start": 1.0, "end": 4.0, "text": "FDE：常驻客户现场的工程师"}]
WIDTH, HEIGHT = 480, 852


class SubPositionAssTests(unittest.TestCase):
    def _ass(self, position, notes=None):
        return self._ass_with(position, notes=notes)

    def _ass_with(self, position, notes=None, char_pop=False):
        config = srt_to_ass.TkinterConfig()
        config.mode = "bilingual"
        config.main_lang = "cn"
        config.width = WIDTH
        config.height = HEIGHT
        config.sub_bottom = 3.5
        config.sub_position = position
        config.annotations = list(notes or [])
        config.char_pop = char_pop
        config.char_pop_fade = 120
        with tempfile.TemporaryDirectory() as tmp:
            srt = os.path.join(tmp, "in.srt")
            with open(srt, "w", encoding="utf-8") as handle:
                handle.write(SRT)
            out = os.path.join(tmp, "out.ass")
            srt_to_ass.generate_ass(srt_to_ass.parse_srt(srt), out, config)
            with open(out, encoding="utf-8") as handle:
                return handle.read()

    @staticmethod
    def _style(ass, name):
        row = next(l for l in ass.splitlines() if l.startswith(f"Style: {name},"))
        fields = row.split(",")
        return int(fields[18]), int(fields[21])  # Alignment, MarginV

    @staticmethod
    def _box_y_range(ass):
        ys = []
        for line in ass.splitlines():
            if ",BoxBase," not in line:
                continue
            # Drop the trailing {\p0} first, then keep the drawing commands.
            tail = line.split("{\\p0}")[0].rsplit("}", 1)[-1]
            nums = [int(n) for n in re.findall(r"-?\d+", tail)]
            ys.extend(nums[1::2])
        return min(ys), max(ys)

    def test_alignment_follows_position(self):
        for position, align in (("bottom", 2), ("top", 8), ("middle", 5)):
            ass = self._ass(position)
            for style in ("BoxBase", "TextCN", "TextEN"):
                self.assertEqual(self._style(ass, style)[0], align, f"{position}/{style}")

    def test_middle_drops_the_edge_margin(self):
        edge = int(HEIGHT * 3.5 / 100.0)
        self.assertEqual(self._style(self._ass("bottom"), "TextCN")[1], edge)
        self.assertEqual(self._style(self._ass("top"), "TextCN")[1], edge)
        self.assertEqual(self._style(self._ass("middle"), "TextCN")[1], 0)

    def test_background_box_follows_position(self):
        bottom = self._box_y_range(self._ass("bottom"))
        top = self._box_y_range(self._ass("top"))
        middle = self._box_y_range(self._ass("middle"))
        self.assertGreater(bottom[0], HEIGHT * 0.6)
        self.assertLess(top[1], HEIGHT * 0.4)
        self.assertLess(middle[0], HEIGHT / 2)
        self.assertGreater(middle[1], HEIGHT / 2)

    def test_notes_take_the_opposite_edge(self):
        for position, expect_top in (("bottom", True), ("middle", True), ("top", False)):
            ass = self._ass(position, NOTES)
            line = next(l for l in ass.splitlines() if ",NoteText," in l)
            y = int(line.split("\\pos(")[1].split(")")[0].split(",")[1])
            if expect_top:
                self.assertLess(y, HEIGHT / 2, position)
            else:
                self.assertGreater(y, HEIGHT / 2, position)

    def test_unknown_position_falls_back_to_bottom(self):
        self.assertEqual(self._style(self._ass("sideways"), "TextCN")[0], 2)

    def test_cli_top_anchor_defaults_to_ten_percent(self):
        """Omitting --sub-bottom with the top anchor must clear phone chrome."""
        with tempfile.TemporaryDirectory() as tmp:
            srt = os.path.join(tmp, "in.srt")
            with open(srt, "w", encoding="utf-8") as handle:
                handle.write(SRT)
            out = os.path.join(tmp, "out.ass")
            subprocess.run(
                [
                    sys.executable, SRT2ASS, srt, out,
                    "--layout", "bilingual", "--main-lang", "cn",
                    "--width", str(WIDTH), "--height", str(HEIGHT),
                    "--sub-position", "top",
                ],
                check=True,
                capture_output=True,
            )
            with open(out, encoding="utf-8") as handle:
                ass = handle.read()
        align, margin_v = self._style(ass, "TextCN")
        self.assertEqual(align, 8)
        self.assertEqual(margin_v, int(HEIGHT * 0.10))

    def test_box_fades_in_with_per_character_reveal(self):
        """An empty box must never sit on the opening frame while the first
        character is still invisible."""
        plain = next(l for l in self._ass("top").splitlines() if ",BoxBase," in l)
        self.assertNotIn("\\t(", plain)
        popped = next(
            l for l in self._ass_with("top", char_pop=True).splitlines() if ",BoxBase," in l
        )
        self.assertIn("\\alpha&HFF&\\t(0,120,\\alpha&H", popped)


class SubPositionPreviewTests(unittest.TestCase):
    """The in-app preview must move the block and the note band together."""

    OPTIONS = {
        "mode": "bilingual", "main_lang": "cn",
        "cn_font": "STKaiti", "en_font": "Calibri",
        "cn_size": "64", "en_size": "36",
        "cn_color": "Gold", "en_color": "White",
        "cn_type": "bold", "en_type": "normal",
        "bg_box": True, "bg_opacity": 80, "bg_color": "Black",
        "sub_bottom": 3.5,
        "note_on": True, "note_font": "Yuppy SC", "note_size": "50",
        "note_type": "italic+outline", "note_color": "Red",
        "note_outline_color": "White", "note_box": False, "note_top": 12,
    }

    def _plan(self, position, width=460, height=259):
        from autosub_gui import subtitle_preview_plan
        options = dict(self.OPTIONS, sub_position=position)
        return subtitle_preview_plan(width, height, options)

    def test_preview_block_and_note_follow_position(self):
        height = 259
        for position, expect_note_top in (("bottom", True), ("middle", True), ("top", False)):
            plan = self._plan(position, height=height)
            box_top, box_bottom = plan["box"][1], plan["box"][3]
            note_y = plan["note"]["center_y"]
            if position == "bottom":
                self.assertGreater(box_top, height * 0.6)
            elif position == "top":
                self.assertLess(box_bottom, height * 0.4)
            else:
                self.assertLess(box_top, height / 2)
                self.assertGreater(box_bottom, height / 2)
            if expect_note_top:
                self.assertLess(note_y, height / 2, position)
            else:
                self.assertGreater(note_y, height / 2, position)


if __name__ == "__main__":
    unittest.main()
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
HARDSUBBER_DIR = os.path.join(os.path.dirname(AUTOSUB_DIR), "hardsubber")
SRT2ASS = os.path.join(HARDSUBBER_DIR, "srt_to_ass.py")


