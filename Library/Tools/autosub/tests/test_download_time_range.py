import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

from autosub import (
    download_video,
    parse_time_to_seconds,
    time_range_covers_full_video,
)


class TestDownloadTimeRange(unittest.TestCase):
    def test_parses_supported_time_formats(self):
        self.assertEqual(parse_time_to_seconds("90"), 90.0)
        self.assertEqual(parse_time_to_seconds("01:30"), 90.0)
        self.assertEqual(parse_time_to_seconds("00:01:30"), 90.0)
        self.assertEqual(parse_time_to_seconds("00:01:30,500"), 90.5)

    def test_rejects_invalid_time(self):
        with self.assertRaises(ValueError):
            parse_time_to_seconds("not-a-time")
        with self.assertRaises(ValueError):
            parse_time_to_seconds("-10")

    def test_full_time_range_detection(self):
        self.assertTrue(time_range_covers_full_video(0, 90, 90))
        self.assertTrue(time_range_covers_full_video(0, 89.5, 90))
        self.assertTrue(time_range_covers_full_video(0, None, 90))
        self.assertTrue(time_range_covers_full_video(None, 90, 90))
        self.assertFalse(time_range_covers_full_video(30, 90, 90))
        self.assertFalse(time_range_covers_full_video(0, 60, 90))
        self.assertFalse(time_range_covers_full_video(0, 90, 0))

    @patch("autosub.os.path.getsize")
    @patch("autosub.os.listdir")
    @patch("autosub.subprocess.Popen")
    @patch("autosub.os.path.getmtime")
    def test_url_download_passes_start_and_end(
        self, mock_getmtime, mock_popen, mock_listdir, mock_getsize
    ):
        mock_process = MagicMock()
        mock_process.stdout = []
        mock_process.wait.return_value = 0
        mock_process.returncode = 0
        mock_popen.return_value = mock_process
        mock_listdir.return_value = [
            "full-video.mp4",
            "segment [section 00:01:30-00:03:00].mp4",
        ]
        mock_getsize.return_value = 2 * 1024 * 1024
        mock_getmtime.return_value = 100.0

        with tempfile.TemporaryDirectory() as workdir:
            result = download_video(
                "https://example.com/video",
                workdir,
                start_time="00:01:30",
                end_time="00:03:00",
            )

        self.assertEqual(
            result,
            os.path.join(workdir, "segment [section 00:01:30-00:03:00].mp4"),
        )
        cmd = mock_popen.call_args.args[0]
        self.assertIn("--start", cmd)
        self.assertIn("00:01:30", cmd)
        self.assertIn("--end", cmd)
        self.assertIn("00:03:00", cmd)

    @patch("autosub.get_remote_duration", return_value=90.0)
    @patch("autosub.os.path.getsize")
    @patch("autosub.os.listdir")
    @patch("autosub.subprocess.Popen")
    def test_url_full_range_omits_section_download(
        self, mock_popen, mock_listdir, mock_getsize, _mock_duration
    ):
        mock_process = MagicMock()
        mock_process.stdout = []
        mock_process.wait.return_value = 0
        mock_process.returncode = 0
        mock_popen.return_value = mock_process
        mock_listdir.side_effect = [[], ["full-video.mp4"]]
        mock_getsize.return_value = 2 * 1024 * 1024

        with tempfile.TemporaryDirectory() as workdir:
            result = download_video(
                "https://example.com/video",
                workdir,
                start_time="00:00:00",
                end_time="00:01:30",
            )

        self.assertEqual(result, os.path.join(workdir, "full-video.mp4"))
        cmd = mock_popen.call_args.args[0]
        self.assertNotIn("--start", cmd)
        self.assertNotIn("--end", cmd)


if __name__ == "__main__":
    unittest.main()
