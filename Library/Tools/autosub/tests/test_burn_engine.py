import unittest
import tempfile
import os
from unittest.mock import MagicMock, patch

from Library.Tools.hardsubber import burn_engine
from Library.Tools.hardsubber import srt_to_ass


class BurnEncoderTests(unittest.TestCase):
    def test_videotoolbox_does_not_pin_h264_level(self):
        """Non-standard widths need the encoder to select its own H.264 level."""
        result = MagicMock(returncode=0)
        with patch.object(burn_engine.subprocess, "run", return_value=result):
            encoder, options = burn_engine.get_optimized_encoder(
                burn_engine.FFMPEG_PATH,
                quality="high",
                original_bitrate=2_278_000,
                source_codec="h264",
            )

        self.assertEqual(encoder, "h264_videotoolbox")
        self.assertNotIn("-level", options)


class SrtToAssTests(unittest.TestCase):
    def test_bilingual_ass_accepts_non_chinese_first_block(self):
        """A Korean-only first block must render in bilingual ASS output."""
        parsed = [
            {
                "s": "0:00:00.00",
                "e": "0:00:02.00",
                "cn": "",
                "en": "한국어 자막",
            }
        ]
        config = srt_to_ass.TkinterConfig()

        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = os.path.join(temp_dir, "output.ass")
            srt_to_ass.generate_ass(parsed, output_path, config)
            with open(output_path, encoding="utf-8") as handle:
                content = handle.read()

        self.assertIn("한국어 자막", content)

    def test_box_border_draws_a_ring_around_the_fill(self):
        """A border colour adds a ring event; empty keeps the single flat rect."""
        parsed = [
            {"s": "0:00:01.00", "e": "0:00:03.00", "cn": "数据要素", "en": "Data"}
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            plain_path = os.path.join(temp_dir, "plain.ass")
            srt_to_ass.generate_ass(parsed, plain_path, srt_to_ass.TkinterConfig())
            with open(plain_path, encoding="utf-8") as handle:
                plain_boxes = self._drawings(handle.read(), "BoxBase")

            config = srt_to_ass.TkinterConfig()
            config.sub_border_color = "White"
            config.note_box = True
            config.note_border_color = "Gray"
            config.annotations = [{"start": 1.0, "end": 4.0, "text": "数据要素：生产要素"}]
            bordered_path = os.path.join(temp_dir, "bordered.ass")
            srt_to_ass.generate_ass(parsed, bordered_path, config)
            with open(bordered_path, encoding="utf-8") as handle:
                bordered = handle.read()

        self.assertEqual(len(plain_boxes), 1)
        sub_boxes = self._drawings(bordered, "BoxBase")
        note_boxes = self._drawings(bordered, "NoteBox")
        # Ring first (four edge quads), then the inset fill.
        self.assertEqual(len(sub_boxes), 2)
        self.assertIn("\\c&HFFFFFF&", sub_boxes[0])
        self.assertEqual(sub_boxes[0].count("m "), 4)
        self.assertIn("\\c&H101010&", sub_boxes[1])
        self.assertEqual(sub_boxes[1].count("m "), 1)
        self.assertEqual(len(note_boxes), 2)
        self.assertIn("\\c&H404040&", note_boxes[0])
        self.assertIn("\\c&H101010&", note_boxes[1])

    @staticmethod
    def _drawings(content, style):
        """Drawing payloads written for one box style, in file order."""
        return [
            line.split(",,", 1)[1]
            for line in content.splitlines()
            if line.startswith("Dialogue:") and f",{style}," in line
        ]


if __name__ == "__main__":
    unittest.main()
