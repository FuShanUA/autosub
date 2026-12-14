import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import autosub
import cloud_drives
from cloud_drives import (
    DriveError,
    drive_marker,
    load_token,
    save_token,
    upload_tree,
)


class _TokenDir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = patch.dict(
            os.environ, {"AUTOSUB_DRIVE_TOKEN_DIR": self._tmp.name}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _project(self, root, name="Proj A"):
        work = os.path.join(root, name)
        os.makedirs(os.path.join(work, "noads"))
        for rel in ("video.mp4", "subs.srt", "noads/cut.mp4", ".synced"):
            path = os.path.join(work, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("x")
        return work


class TestTokenStore(_TokenDir):
    def test_roundtrip_and_clear(self):
        save_token("baidu", {"access_token": "a"})
        self.assertEqual(load_token("baidu"), {"access_token": "a"})
        cloud_drives.clear_token("baidu")
        self.assertIsNone(load_token("baidu"))

    def test_corrupt_token_is_ignored(self):
        os.makedirs(cloud_drives.token_root(), exist_ok=True)
        with open(cloud_drives.token_path("quark"), "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.assertIsNone(load_token("quark"))


class TestUploadGate(_TokenDir):
    def test_unauthorized_drive_skips_with_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = self._project(tmp)
            logs = []
            self.assertFalse(upload_tree("baidu", work, "/apps/autosub", log=logs.append))
            self.assertTrue(any("未授权" in line for line in logs))

    def test_unknown_drive_raises(self):
        with self.assertRaises(DriveError):
            cloud_drives.get_drive("dropbox")

    def test_post_processing_writes_marker_on_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = self._project(tmp)
            with patch.object(autosub, "upload_tree", return_value=True) as mock:
                autosub.run_post_processing_uploads(work, drive_syncs={"aliyun": "/AutoSub"})
            mock.assert_called_once_with("aliyun", work, "/AutoSub")
            self.assertTrue(os.path.exists(os.path.join(work, drive_marker("aliyun"))))

    def test_post_processing_no_marker_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = self._project(tmp)
            with patch.object(autosub, "upload_tree", return_value=False):
                autosub.run_post_processing_uploads(work, drive_syncs={"aliyun": "/AutoSub"})
            self.assertFalse(os.path.exists(os.path.join(work, drive_marker("aliyun"))))


def _response(status=200, payload=None, text=""):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = payload or {}
    resp.text = text
    return resp


class TestOneDrive(_TokenDir):
    def _drive(self):
        patcher = patch.dict(os.environ, {"AUTOSUB_ONEDRIVE_CLIENT_ID": "cid"})
        patcher.start()
        self.addCleanup(patcher.stop)
        return cloud_drives.OneDriveDrive(log=lambda _m: None)

    def test_device_code_login_polls_until_approved(self):
        drive = self._drive()
        calls = {"n": 0}

        def post(url, **kw):
            if url.endswith("/devicecode"):
                return _response(200, {
                    "device_code": "dc", "user_code": "AB-12",
                    "verification_uri": "https://microsoft.com/link",
                    "interval": 0, "expires_in": 60,
                })
            calls["n"] += 1
            if calls["n"] == 1:
                return _response(400, {"error": "authorization_pending"})
            return _response(200, {
                "access_token": "at", "refresh_token": "rt", "expires_in": 3600,
            })

        with patch.object(cloud_drives.requests, "post", side_effect=post), \
             patch.object(cloud_drives.webbrowser, "open", return_value=False), \
             patch.object(cloud_drives.time, "sleep", lambda _s: None):
            self.assertTrue(drive.login())
        self.assertEqual(load_token("onedrive")["access_token"], "at")

    def test_small_file_uses_simple_upload(self):
        drive = self._drive()
        drive.token = {"access_token": "at", "expires_at": 9e12}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "v.mp4")
            with open(path, "wb") as handle:
                handle.write(b"0" * 1024)
            with patch.object(cloud_drives.requests, "put", return_value=_response(201)) as put:
                self.assertTrue(drive.upload_file(path, "/AutoSub/v.mp4"))
            self.assertIn("/content", put.call_args.args[0])

    def test_large_file_uses_upload_session(self):
        drive = self._drive()
        drive.token = {"access_token": "at", "expires_at": 9e12}
        session = _response(200, {"uploadUrl": "https://upload.example/s"})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "big.mp4")
            with open(path, "wb") as handle:
                handle.write(b"0" * (5 * 1024 * 1024))
            with patch.object(cloud_drives.requests, "post", return_value=session) as post, \
                 patch.object(cloud_drives.requests, "put", return_value=_response(202)) as put:
                self.assertTrue(drive.upload_file(path, "/AutoSub/big.mp4"))
            self.assertIn("createUploadSession", post.call_args.args[0])
            self.assertEqual(put.call_count, 1)
            self.assertEqual(
                put.call_args.kwargs["headers"]["Content-Range"],
                f"bytes 0-{5 * 1024 * 1024 - 1}/{5 * 1024 * 1024}",
            )

    def test_expired_token_refreshes(self):
        drive = self._drive()
        drive.token = {"access_token": "old", "refresh_token": "rt", "expires_at": 0}
        with patch.object(
            cloud_drives.requests, "post",
            return_value=_response(200, {"access_token": "new", "expires_in": 3600}),
        ):
            self.assertEqual(drive._access(), "new")
        self.assertEqual(load_token("onedrive")["access_token"], "new")


class TestBaidu(_TokenDir):
    def _drive(self):
        patcher = patch.dict(os.environ, {
            "BAIDU_PCS_API_KEY": "k", "BAIDU_PCS_SECRET": "s",
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        return cloud_drives.BaiduDrive(log=lambda _m: None)

    def test_upload_posts_multipart_to_pcs(self):
        drive = self._drive()
        drive.token = {"access_token": "at", "expires_at": 9e12}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "v.mp4")
            with open(path, "wb") as handle:
                handle.write(b"x")
            with patch.object(cloud_drives.requests, "post", return_value=_response(200)) as post:
                self.assertTrue(drive.upload_file(path, "/apps/autosub/v.mp4"))
        params = post.call_args.kwargs["params"]
        self.assertEqual(params["method"], "upload")
        self.assertEqual(params["path"], "/apps/autosub/v.mp4")
        self.assertIn("file", post.call_args.kwargs["files"])

    def test_refresh_failure_raises_drive_error(self):
        drive = self._drive()
        drive.token = {"access_token": "old", "refresh_token": "rt", "expires_at": 0}
        with patch.object(cloud_drives.requests, "post", return_value=_response(400, text="bad")):
            with self.assertRaises(DriveError):
                drive._access()


class TestQuark(_TokenDir):
    def test_cookie_login_from_env(self):
        with patch.dict(os.environ, {"QUARK_COOKIES": "a=1; b=2"}):
            drive = cloud_drives.QuarkDrive(log=lambda _m: None)
            self.assertTrue(drive.login())
        self.assertEqual(load_token("quark")["cookies"], "a=1; b=2")

    def test_upload_without_cookie_raises(self):
        drive = cloud_drives.QuarkDrive(log=lambda _m: None)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "v.mp4")
            with open(path, "wb") as handle:
                handle.write(b"x")
            with self.assertRaises(DriveError):
                drive.upload_file(path, "/AutoSub/v.mp4")


class TestAliyun(_TokenDir):
    def test_upload_runs_create_put_complete(self):
        drive = cloud_drives.AliyunDrive(log=lambda _m: None)
        drive.token = {
            "access_token": "at", "expires_at": 9e12,
            "default_drive_id": "d1", "host": "https://openapi.aliyundrive.com",
        }
        created = _response(201, {
            "upload_id": "u1", "file_id": "f1",
            "part_info_list": [{"upload_url": "https://oss.example/p1"}],
        })
        calls = []

        def post(url, **kw):
            calls.append(url)
            if url.endswith("/v2/file/create"):
                return created
            return _response(200, {})

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "v.mp4")
            with open(path, "wb") as handle:
                handle.write(b"x")
            with patch.object(cloud_drives.requests, "post", side_effect=post), \
                 patch.object(cloud_drives.requests, "put", return_value=_response(200)) as put:
                self.assertTrue(drive.upload_file(path, "/AutoSub/v.mp4", parent_file_id="root"))
        self.assertTrue(any(u.endswith("/v2/file/create") for u in calls))
        self.assertTrue(any(u.endswith("/v2/file/complete") for u in calls))
        self.assertEqual(put.call_args.args[0], "https://oss.example/p1")


if __name__ == "__main__":
    unittest.main()
