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

    @patch("download.write_publish_date_metadata")
    @patch("download.subprocess.Popen")
    def test_twitter_retry_keeps_executable_first(self, mock_popen, _mock_metadata):
        """Retry options must follow the yt-dlp path, not precede it."""
        failed = MagicMock()
        failed.stdout.readline.return_value = ""
        failed.wait.return_value = 1
        failed.returncode = 1
        succeeded = MagicMock()
        succeeded.stdout.readline.return_value = ""
        succeeded.wait.return_value = 0
        succeeded.returncode = 0
        mock_popen.side_effect = [failed, succeeded]

        with tempfile.TemporaryDirectory() as out_dir:
            result = vdown_download.download_video(
                "https://x.com/user/status/1/video/1",
                custom_cookies="NONE",
                out_dir=out_dir,
            )

        self.assertTrue(result)
        self.assertEqual(mock_popen.call_count, 2)
        retry_cmd = mock_popen.call_args_list[1].args[0]
        self.assertEqual(retry_cmd[0], vdown_download.YTDLP_EXE)
        self.assertIn("--extractor-args", retry_cmd)
        self.assertEqual(retry_cmd[retry_cmd.index("--extractor-args") + 1],
                         "twitter:api=syndication")
        self.assertIn("--no-continue", retry_cmd)

    @patch("download.urllib.request.getproxies")
    def test_system_proxy_env_forwards_http_proxies(self, mock_getproxies):
        mock_getproxies.return_value = {
            "http": "http://127.0.0.1:7890",
            "https": "http://127.0.0.1:7890",
            "socks": "http://127.0.0.1:7890",
        }
        env = vdown_download.system_proxy_env()
        self.assertEqual(env["http_proxy"], "http://127.0.0.1:7890")
        self.assertEqual(env["https_proxy"], "http://127.0.0.1:7890")
        self.assertNotIn("socks_proxy", env)

    @patch("download.urllib.request.getproxies")
    def test_system_proxy_env_empty_without_proxy(self, mock_getproxies):
        mock_getproxies.return_value = {}
        self.assertEqual(vdown_download.system_proxy_env(), {})

    def test_checkout_root_stops_at_git_marker(self):
        with tempfile.TemporaryDirectory() as outer:
            repo = os.path.join(outer, "repo")
            deep = os.path.join(repo, "Library", "Tools", "vdown")
            os.makedirs(deep)
            os.makedirs(os.path.join(repo, ".git"))
            self.assertEqual(vdown_download._checkout_root(deep), repo)
            self.assertEqual(vdown_download._checkout_root(repo), repo)

    def test_cookie_candidates_stay_inside_checkout(self):
        module_dir = os.path.dirname(os.path.abspath(vdown_download.__file__))
        root = vdown_download._checkout_root(module_dir)
        self.assertIsNotNone(root)
        downloads = os.path.join(os.path.expanduser("~"), "Downloads", "cookies.txt")
        for path in vdown_download._cookie_file_candidates():
            if path == downloads:
                continue
            self.assertTrue(
                path.startswith(root + os.sep),
                f"{path} escapes checkout root {root}",
            )

    @patch("download.write_publish_date_metadata")
    @patch("download.subprocess.Popen")
    def test_rejected_cookies_retry_anonymously(self, mock_popen, _mock_metadata):
        """An expired cookies.txt must fall back to guest access, not fail."""
        def make_proc(lines, code):
            proc = MagicMock()
            proc.stdout.readline.side_effect = lines + [""]
            proc.wait.return_value = code
            proc.returncode = code
            return proc

        auth_error = ("ERROR: [twitter] 1: Error(s) while querying API: "
                      "Could not authenticate you")
        mock_popen.side_effect = [
            make_proc([auth_error], 1),
            make_proc([auth_error], 1),
            make_proc(["[info] Writing video metadata"], 0),
        ]

        with tempfile.TemporaryDirectory() as out_dir:
            cookie_file = os.path.join(out_dir, "cookies.txt")
            with open(cookie_file, "w", encoding="utf-8") as handle:
                handle.write("# Netscape HTTP Cookie File\n")
            result = vdown_download.download_video(
                "https://x.com/user/status/1/video/1",
                custom_cookies=cookie_file,
                out_dir=out_dir,
            )

        self.assertTrue(result)
        self.assertEqual(mock_popen.call_count, 3)
        first_cmd = mock_popen.call_args_list[0].args[0]
        self.assertIn("--cookies", first_cmd)
        final_cmd = mock_popen.call_args_list[2].args[0]
        self.assertNotIn("--cookies", final_cmd)
        self.assertNotIn("--cookies-from-browser", final_cmd)

    @patch("download.write_publish_date_metadata")
    @patch("download.subprocess.Popen")
    def test_youtube_safari_failure_retries_default_clients(
        self, mock_popen, _mock_metadata
    ):
        """A bad web_safari response must not leave only storyboard formats."""
        def make_proc(lines, code):
            proc = MagicMock()
            proc.stdout.readline.side_effect = lines + [""]
            proc.wait.return_value = code
            proc.returncode = code
            return proc

        failure_lines = [
            "WARNING: [youtube] The provided YouTube account cookies are no longer valid.",
            "WARNING: Only images are available for download. use --list-formats",
            "ERROR: [youtube] Requested format is not available.",
        ]
        mock_popen.side_effect = [
            make_proc(failure_lines, 1),
            make_proc(["[info] Writing video metadata"], 0),
        ]

        with tempfile.TemporaryDirectory() as out_dir:
            result = vdown_download.download_video(
                "https://www.youtube.com/watch?v=drOg1MMECHI",
                custom_cookies="chrome",
                out_dir=out_dir,
            )

        self.assertTrue(result)
        self.assertEqual(mock_popen.call_count, 2)
        first_cmd = mock_popen.call_args_list[0].args[0]
        retry_cmd = mock_popen.call_args_list[1].args[0]
        self.assertIn("--cookies-from-browser", first_cmd)
        self.assertIn("youtube:player_client=web_safari", first_cmd)
        self.assertNotIn("--cookies-from-browser", retry_cmd)
        self.assertNotIn("--extractor-args", retry_cmd)

    @patch("download.write_publish_date_metadata")
    @patch("download.subprocess.Popen")
    def test_child_env_carries_system_proxy(self, mock_popen, _mock_metadata):
        process = MagicMock()
        process.stdout.readline.return_value = ""
        process.wait.return_value = 0
        process.returncode = 0
        mock_popen.return_value = process

        with patch.dict(os.environ, {}, clear=True), \
                patch("download.urllib.request.getproxies",
                      return_value={"http": "http://127.0.0.1:7890"}):
            with tempfile.TemporaryDirectory() as out_dir:
                vdown_download.download_video(
                    "https://example.com/video",
                    custom_cookies="NONE",
                    out_dir=out_dir,
                )

        child_env = mock_popen.call_args.kwargs["env"]
        self.assertEqual(child_env["http_proxy"], "http://127.0.0.1:7890")


if __name__ == "__main__":
    unittest.main()
