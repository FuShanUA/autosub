import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
TRANSCRIBER_DIR = os.path.join(os.path.dirname(AUTOSUB_DIR), "transcriber")
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)
if TRANSCRIBER_DIR not in sys.path:
    sys.path.insert(0, TRANSCRIBER_DIR)

import transcribe_engine
import autosub_gui


class TestTranscriptionEngineRouting(unittest.TestCase):
    def test_routes_by_model_prefix_and_local_dir(self):
        self.assertEqual(
            transcribe_engine._resolve_transcription_engine("large-v3"),
            ("faster-whisper", "large-v3"),
        )
        self.assertEqual(
            transcribe_engine._resolve_transcription_engine("openai:whisper-1"),
            ("openai-cloud", "whisper-1"),
        )
        self.assertEqual(
            transcribe_engine._resolve_transcription_engine("openai:gpt-4o-transcribe"),
            ("openai-cloud", "gpt-4o-transcribe"),
        )
        self.assertEqual(
            transcribe_engine._resolve_transcription_engine("mlx:large-v3-turbo"),
            ("mlx", "large-v3-turbo"),
        )
        self.assertEqual(
            transcribe_engine._resolve_transcription_engine(
                "mlx-community/whisper-large-v3-turbo"
            ),
            ("mlx", "mlx-community/whisper-large-v3-turbo"),
        )

        with tempfile.TemporaryDirectory() as tmp:
            mlx_dir = Path(tmp) / "my_mlx"
            ct2_dir = Path(tmp) / "my_ct2"
            mlx_dir.mkdir()
            ct2_dir.mkdir()
            (mlx_dir / "config.json").write_text("{}", encoding="utf-8")
            (mlx_dir / "weights.safetensors").write_bytes(b"0")
            (ct2_dir / "config.json").write_text("{}", encoding="utf-8")
            (ct2_dir / "model.bin").write_bytes(b"0")

            self.assertEqual(
                transcribe_engine._resolve_transcription_engine(str(mlx_dir)),
                ("mlx", str(mlx_dir)),
            )
            self.assertEqual(
                transcribe_engine._resolve_transcription_engine(str(ct2_dir)),
                ("faster-whisper", str(ct2_dir)),
            )

    def test_cloud_requires_api_key(self):
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("OPENAI_API_KEY", "ASR_API_KEY")
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError):
                transcribe_engine._transcribe_openai_cloud(
                    "/tmp/missing.mp4", "whisper-1", 10.0
                )

    def test_cloud_uses_asr_env_and_supports_gpt4o_json_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_mp3 = Path(tmp) / "chunk.mp3"
            fake_mp3.write_bytes(b"ID3")

            resp_whisper = MagicMock()
            resp_whisper.status_code = 200
            resp_whisper.json.return_value = {
                "segments": [{"start": 0.5, "end": 2.0, "text": "Hello whisper"}]
            }

            resp_4o = MagicMock()
            resp_4o.status_code = 200
            resp_4o.json.return_value = {
                "text": (
                    "First reasonably long English sentence here for verification. "
                    "Second reasonably long English sentence follows right after!"
                )
            }

            with patch.dict(
                os.environ,
                {
                    "ASR_API_KEY": "asr-secret-key",
                    "ASR_API_BASE": "https://relay.example.com/v1/",
                    "OPENAI_API_KEY": "ignored-key",
                },
                clear=False,
            ), patch.object(
                transcribe_engine, "_extract_mp3_for_cloud", side_effect=[str(fake_mp3), str(fake_mp3)]
            ), patch(
                "requests.post", side_effect=[resp_whisper, resp_4o]
            ) as mock_post:
                fake_mp3.write_bytes(b"ID3")
                segs_w = transcribe_engine._transcribe_openai_cloud(
                    "/tmp/demo.mp4", "whisper-1", 10.0
                )
                self.assertEqual(len(segs_w), 1)
                self.assertEqual(segs_w[0]["text"], "Hello whisper")
                call1 = mock_post.call_args_list[0]
                self.assertEqual(call1[0][0], "https://relay.example.com/v1/audio/transcriptions")
                self.assertEqual(call1[1]["headers"]["Authorization"], "Bearer asr-secret-key")
                self.assertEqual(call1[1]["data"]["response_format"], "verbose_json")

                fake_mp3.write_bytes(b"ID3")
                segs_4o = transcribe_engine._transcribe_openai_cloud(
                    "/tmp/demo.mp4", "gpt-4o-transcribe", 10.0
                )
                self.assertGreaterEqual(len(segs_4o), 2)
                call2 = mock_post.call_args_list[1]
                self.assertEqual(call2[1]["data"]["response_format"], "json")
                self.assertNotIn("timestamp_granularities[]", call2[1]["data"])

    def test_gui_labels_map_to_engine_values(self):
        self.assertEqual(
            autosub_gui.transcription_model_value("云端 OpenAI whisper-1"),
            "openai:whisper-1",
        )
        self.assertEqual(
            autosub_gui.transcription_model_value("MLX large-v3-turbo (Apple Silicon)"),
            "mlx-community/whisper-large-v3-turbo",
        )
        self.assertEqual(
            autosub_gui.transcription_model_label("openai:whisper-1"),
            "云端 OpenAI whisper-1",
        )


if __name__ == "__main__":
    unittest.main()
