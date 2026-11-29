import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path


def _load_quick_transcribe():
    path = (
        Path(__file__).resolve().parents[2]
        / "transcriber"
        / "quick_transcribe.py"
    )
    spec = importlib.util.spec_from_file_location("quick_transcribe_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class TestSourceSubtitleModel(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.old_disable = os.environ.get("AUTOSUB_DISABLE_SOURCE_SUBTITLE_LLM")
        os.environ["AUTOSUB_DISABLE_SOURCE_SUBTITLE_LLM"] = "1"

    def tearDown(self):
        if self.old_disable is None:
            os.environ.pop("AUTOSUB_DISABLE_SOURCE_SUBTITLE_LLM", None)
        else:
            os.environ["AUTOSUB_DISABLE_SOURCE_SUBTITLE_LLM"] = self.old_disable

    def test_parses_vtt_cue_settings_and_inline_tags(self):
        module = _load_quick_transcribe()
        path = Path(self.temp_dir.name) / "source.vtt"
        path.write_text(
            "WEBVTT\n\n"
            "00:00:01.000 --> 00:00:02.000 line:0\n"
            "Hello <c>world</c>\n\n"
            "00:00:02.500 --> 00:00:04.000 align:start\n"
            "[Music] Next line\n",
            encoding="utf-8",
        )

        cues = module.parse_subtitle_file(str(path))

        self.assertEqual(cues[0]["start"], 1.0)
        self.assertEqual(cues[0]["end"], 2.0)
        self.assertEqual(cues[0]["text"], "Hello world")
        self.assertEqual(cues[1]["text"], "Next line")

    def test_prefers_language_tagged_source_over_plain_srt(self):
        module = _load_quick_transcribe()
        video = Path(self.temp_dir.name) / "video.mp4"
        video.write_bytes(b"video")
        (Path(self.temp_dir.name) / "video.srt").write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nplain\n",
            encoding="utf-8",
        )
        (Path(self.temp_dir.name) / "video.en.srt").write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nenglish\n",
            encoding="utf-8",
        )

        source = module.find_source_subtitle(str(video), self.temp_dir.name)

        self.assertEqual(Path(source).name, "video.en.srt")

    def test_falls_back_to_same_directory_subtitle_when_height_differs(self):
        module = _load_quick_transcribe()
        video = Path(self.temp_dir.name) / "video [1080p].mp4"
        video.write_bytes(b"video")
        source = Path(self.temp_dir.name) / "video [1440p].en.srt"
        source.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nheight mismatch\n",
            encoding="utf-8",
        )

        found = module.find_source_subtitle(str(video), self.temp_dir.name)

        self.assertEqual(Path(found).name, "video [1440p].en.srt")

    def test_offset_cues_for_clipped_video(self):
        module = _load_quick_transcribe()
        cues = [
            {"start": 1.0, "end": 2.0, "text": "before"},
            {"start": 4.0, "end": 6.0, "text": "kept"},
        ]

        adjusted = module.offset_cues(cues, 3.0)

        self.assertEqual(adjusted, [
            {"start": 1.0, "end": 3.0, "text": "kept"},
        ])

    def test_deterministic_resegment_splits_long_cues_without_overlap(self):
        module = _load_quick_transcribe()
        text = (
            "This is a deliberately long source caption that must be split "
            "into readable subtitle blocks while preserving the source timing."
        )
        cues = [{"start": 2.0, "end": 6.0, "text": text}]

        result = module.deterministic_resegment(cues)

        self.assertGreater(len(result), 1)
        self.assertLessEqual(max(module._text_units(item["text"]) for item in result), 84)
        self.assertEqual(result[0]["start"], 2.0)
        self.assertEqual(result[-1]["end"], 6.0)
        for previous, current in zip(result, result[1:]):
            self.assertGreaterEqual(current["start"], previous["end"])

    def test_deterministic_resegment_limits_cjk_length_by_display_units(self):
        module = _load_quick_transcribe()
        cues = [
            {
                "start": 0.0,
                "end": 4.0,
                "text": "这是一个很长的中文源字幕需要按照显示宽度切分成多条可读字幕" * 2,
            }
        ]

        result = module.deterministic_resegment(cues)

        self.assertGreater(len(result), 1)
        self.assertLessEqual(
            max(module._text_units(item["text"]) for item in result), 84
        )

    def test_processes_local_source_subtitle_without_llm(self):
        module = _load_quick_transcribe()
        video = Path(self.temp_dir.name) / "video.mp4"
        video.write_bytes(b"video")
        source = Path(self.temp_dir.name) / "video.en.srt"
        source.write_text(
            "1\n00:00:00,000 --> 00:00:02,000\nHello world.\n\n"
            "2\n00:00:02,100 --> 00:00:04,000\nThis is the second cue.\n",
            encoding="utf-8",
        )

        output = module.process_source_subtitles(
            str(video),
            self.temp_dir.name,
            model="test-model",
            clip_start=0.0,
        )

        self.assertEqual(Path(output).name, "video.srt")
        content = Path(output).read_text(encoding="utf-8")
        self.assertIn("Hello world.", content)
        self.assertIn("This is the second cue.", content)

    def test_llm_resegment_uses_valid_json_and_keeps_timing_bounds(self):
        module = _load_quick_transcribe()
        os.environ.pop("AUTOSUB_DISABLE_SOURCE_SUBTITLE_LLM", None)

        class FakeClient:
            def generate_content(self, prompt, **kwargs):
                self.kwargs = kwargs
                return (
                    "```json\n"
                    '[{"start": 0.2, "end": 1.4, "text": "Hello corrected world."}]'
                    "\n```"
                )

        client = FakeClient()
        module.llm_utils = type(
            "FakeLLMUtils",
            (),
            {"get_client": staticmethod(lambda: client)},
        )
        cues = [{"start": 0.0, "end": 2.0, "text": "hello corrected world"}]

        result = module.resegment_source_cues(
            cues,
            model="test-model",
            provider=None,
        )

        self.assertEqual(result, [
            {"start": 0.2, "end": 1.4, "text": "Hello corrected world."}
        ])
        self.assertEqual(client.kwargs["model_name"], "test-model")
        self.assertTrue(client.kwargs["fallback"])
        self.assertTrue(client.kwargs["disable_thinking"])


if __name__ == "__main__":
    unittest.main()
