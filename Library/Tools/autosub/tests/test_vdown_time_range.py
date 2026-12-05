import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
TOOLS_DIR = os.path.dirname(AUTOSUB_DIR)
VDOWN_DIR = os.path.join(TOOLS_DIR, "vdown")
if VDOWN_DIR not in sys.path:
    sys.path.insert(0, VDOWN_DIR)

import download as vdown_download


class TestVdownTimeRange(unittest.TestCase):
    @patch("download.write_publish_date_metadata")
    @patch("download.subprocess.Popen")
    def test_section_download_has_unique_output_name(self, mock_popen, _mock_metadata):
        process = MagicMock()
        process.stdout.readline.return_value = ""
        process.wait.return_value = 0
        process.returncode = 0
        mock_popen.return_value = process

        with tempfile.TemporaryDirectory() as out_dir:
            result = vdown_download.download_video(
                "https://example.com/video",
                custom_cookies="NONE",
                out_dir=out_dir,
                start_time="00:01:30",
                end_time="00:03:00",
            )

        self.assertTrue(result)
        cmd = mock_popen.call_args.args[0]
        section_index = cmd.index("--download-sections")
        self.assertEqual(cmd[section_index + 1], "*00:01:30-00:03:00")
        output_index = cmd.index("-o")
        self.assertIn("[section 00:01:30-00:03:00]", cmd[output_index + 1])


if __name__ == "__main__":
    unittest.main()
