"""OAuth-backed cloud drive uploads, in the same spirit as the Google Drive
skill: a persisted token per provider, transparent refresh, and a tree upload
that the pipeline calls once the project is finished.

Provider notes
--------------
- onedrive: Microsoft Graph, public client + device code flow (no secret).
  Needs an Azure app client id (env AUTOSUB_ONEDRIVE_CLIENT_ID or
  <token dir>/onedrive_client.json).
- baidu: Baidu PCS OAuth2 authorization code with a loopback redirect.
  Needs an app API key/secret (BAIDU_PCS_API_KEY / BAIDU_PCS_SECRET).
- aliyun: Aliyun Drive open platform OAuth2, loopback redirect.
  Needs ALIYUN_DRIVE_CLIENT_ID / ALIYUN_DRIVE_CLIENT_SECRET.
- quark: Quark has no open OAuth. The session is a web cookie export and the
  upload endpoints are community reverse-engineered, so failures surface the
  server's own message instead of being papered over.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import requests

CLOUD_DRIVES = ("baidu", "aliyun", "onedrive", "quark")

CLOUD_DRIVE_NAMES = {
    "baidu": "百度网盘",
    "aliyun": "阿里云盘",
    "onedrive": "OneDrive",
    "quark": "夸克网盘",
}

# Kept for GUI placeholders / older settings; the value is now a remote dir.
CLOUD_DRIVE_HINTS = {
    "baidu": "/apps/autosub",
    "aliyun": "/AutoSub",
    "onedrive": "/AutoSub",
    "quark": "/AutoSub",
}

LOGIN_TIMEOUT_SECONDS = 300
CHUNK_BYTES = 10 * 1024 * 1024


class DriveError(Exception):
    """A provider refused or could not complete an operation."""


def token_root():
    return os.environ.get(
        "AUTOSUB_DRIVE_TOKEN_DIR",
        os.path.join(os.path.expanduser("~"), ".config", "autosub", "drives"),
    )


def token_path(drive):
    return os.path.join(token_root(), f"{drive}_token.json")


def load_token(drive):
    path = token_path(drive)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def save_token(drive, data):
    os.makedirs(token_root(), exist_ok=True)
    with open(token_path(drive), "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)


def clear_token(drive):
    try:
        os.remove(token_path(drive))
    except OSError:
        pass


def drive_marker(drive):
    """Per-drive 'already went out' marker file inside the project dir."""
    return f".synced_{drive}"


def _creds_from_env_or_file(drive, keys):
    """Credentials from env first, then <token dir>/<drive>_client.json."""
    found = {key: os.environ.get(env, "").strip() for key, env in keys.items()}
    if all(found.values()):
        return found
    path = os.path.join(token_root(), f"{drive}_client.json")
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                stored = json.load(handle)
            for key in found:
                found[key] = found[key] or str(stored.get(key, "")).strip()
        except (OSError, ValueError):
            pass
    return found


class _LoopbackOAuth:
    """Authorization-code flow with a 127.0.0.1 redirect, like the GDrive skill."""

    def __init__(self, authorize_url, params, log=print):
        self.authorize_url = authorize_url
        self.params = params
        self.log = log
        self.code = None
        self.error = None

    def _handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - http.server naming
                query = parse_qs(urlparse(self.path).query)
                outer.code = (query.get("code") or [""])[0]
                outer.error = (query.get("error_description") or query.get("error") or [""])[0]
                body = b"<html><body>Authorization finished, you can close this tab.</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        return Handler

    def run(self):
        server = HTTPServer(("127.0.0.1", 0), self._handler())
        port = server.server_address[1]
        params = dict(self.params)
        params["redirect_uri"] = f"http://127.0.0.1:{port}/"
        url = f"{self.authorize_url}?{urlencode(params)}"
        self.log(f"🔐 打开浏览器完成授权: {url}")
        try:
            webbrowser.open(url)
        except Exception:
            pass
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        thread.join(LOGIN_TIMEOUT_SECONDS)
        server.server_close()
        if not self.code:
            raise DriveError(self.error or "授权超时或被取消")
        return self.code, params["redirect_uri"]


class BaseDrive:
    name = ""
    label = ""

    def __init__(self, log=print):
        self.log = log
        self.token = load_token(self.name) or {}

    # -- credentials / session -------------------------------------------
    def authorized(self):
        return bool(self.token.get("access_token") or self.token.get("cookies"))

    def _persist(self):
        save_token(self.name, self.token)

    def _access(self):
        if not self.authorized():
            raise DriveError(f"{self.label} 未授权，请先在 GUI 或命令行登录")
        return self.token["access_token"]

    # -- operations -------------------------------------------------------
    def login(self):
        raise NotImplementedError

    def ensure_dir(self, remote_dir):
        raise NotImplementedError

    def upload_file(self, local_path, remote_path):
        raise NotImplementedError

    def upload_tree(self, local_dir, remote_dir):
        """Mirror the project folder (minus bookkeeping) into ``remote_dir``."""
        remote_dir = str(remote_dir or "").strip().rstrip("/")
        if not remote_dir:
            remote_dir = CLOUD_DRIVE_HINTS.get(self.name, "/AutoSub")
        folder_name = os.path.basename(os.path.normpath(local_dir))
        root = f"{remote_dir}/{folder_name}"
        self.ensure_dir(root)
        sent = 0
        for dirpath, dirnames, filenames in os.walk(local_dir):
            dirnames[:] = [d for d in dirnames if d != "noads" and not d.startswith(".")]
            for filename in sorted(filenames):
                if filename.startswith("."):
                    continue
                local = os.path.join(dirpath, filename)
                rel = os.path.relpath(local, local_dir).replace(os.sep, "/")
                self.upload_file(local, f"{root}/{rel}")
                sent += 1
        self.log(f"✅ [{self.label}] 已上传 {sent} 个文件到 {root}")
        return sent > 0


class OneDriveDrive(BaseDrive):
    name = "onedrive"
    label = CLOUD_DRIVE_NAMES["onedrive"]
    SCOPE = "Files.ReadWrite offline_access"
    DEVICE_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/devicecode"
    TOKEN_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    GRAPH = "https://graph.microsoft.com/v1.0"

    def _client_id(self):
        creds = _creds_from_env_or_file(
            self.name, {"client_id": "AUTOSUB_ONEDRIVE_CLIENT_ID"}
        )
        return creds["client_id"]

    def login(self):
        client_id = self._client_id()
        if not client_id:
            raise DriveError(
                "缺少 OneDrive 客户端 ID：设置 AUTOSUB_ONEDRIVE_CLIENT_ID 或 "
                f"{os.path.join(token_root(), 'onedrive_client.json')} 的 client_id"
            )
        resp = requests.post(
            self.DEVICE_URL,
            data={"client_id": client_id, "scope": self.SCOPE},
            timeout=30,
        )
        resp.raise_for_status()
        info = resp.json()
        self.log(
            f"🔐 [{self.label}] 打开 {info.get('verification_uri')} "
            f"输入代码 {info.get('user_code')}"
        )
        try:
            webbrowser.open(info.get("verification_uri", ""))
        except Exception:
            pass
        deadline = time.time() + int(info.get("expires_in", 900))
        interval = max(1, int(info.get("interval", 5)))
        while time.time() < deadline:
            time.sleep(interval)
            poll = requests.post(
                self.TOKEN_URL,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "client_id": client_id,
                    "device_code": info["device_code"],
                },
                timeout=30,
            )
            data = poll.json()
            if poll.status_code == 200 and data.get("access_token"):
                data["expires_at"] = time.time() + int(data.get("expires_in", 3600))
                self.token = data
                self._persist()
                self.log(f"✅ [{self.label}] 授权完成")
                return True
            if data.get("error") not in ("authorization_pending", "slow_down"):
                raise DriveError(data.get("error_description") or data.get("error"))
        raise DriveError("设备码授权超时")

    def _access(self):
        if not self.token.get("access_token"):
            raise DriveError(f"{self.label} 未授权，请先登录")
        if time.time() > float(self.token.get("expires_at", 0)) - 60:
            client_id = self._client_id()
            resp = requests.post(
                self.TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "refresh_token": self.token.get("refresh_token", ""),
                },
                timeout=30,
            )
            if resp.status_code != 200:
                raise DriveError(f"{self.label} 令牌刷新失败: {resp.text[:200]}")
            data = resp.json()
            data["expires_at"] = time.time() + int(data.get("expires_in", 3600))
            self.token.update(data)
            self._persist()
        return self.token["access_token"]

    def _headers(self):
        return {"Authorization": f"Bearer {self._access()}"}

    def ensure_dir(self, remote_dir):
        # Graph creates intermediate folders on upload; nothing to pre-create.
        return remote_dir

    def upload_file(self, local_path, remote_path):
        size = os.path.getsize(local_path)
        quoted = requests.utils.quote(remote_path)
        if size <= 4 * 1024 * 1024:
            with open(local_path, "rb") as handle:
                resp = requests.put(
                    f"{self.GRAPH}/me/drive/root:{quoted}:/content",
                    headers=self._headers(),
                    data=handle,
                    timeout=300,
                )
            if resp.status_code not in (200, 201):
                raise DriveError(f"{self.label} 上传失败: {resp.text[:200]}")
            return True
        session = requests.post(
            f"{self.GRAPH}/me/drive/root:{quoted}:/createUploadSession",
            headers=self._headers(),
            json={"item": {"@microsoft.graph.conflictBehavior": "replace"}},
            timeout=60,
        )
        if session.status_code != 200:
            raise DriveError(f"{self.label} 创建上传会话失败: {session.text[:200]}")
        url = session.json()["uploadUrl"]
        with open(local_path, "rb") as handle:
            start = 0
            while start < size:
                chunk = handle.read(CHUNK_BYTES)
                end = start + len(chunk) - 1
                resp = requests.put(
                    url,
                    headers={
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {start}-{end}/{size}",
                    },
                    data=chunk,
                    timeout=600,
                )
                if resp.status_code not in (200, 201, 202):
                    raise DriveError(f"{self.label} 分片上传失败: {resp.text[:200]}")
                start = end + 1
        return True


class BaiduDrive(BaseDrive):
    name = "baidu"
    label = CLOUD_DRIVE_NAMES["baidu"]
    AUTHORIZE_URL = "https://openapi.baidu.com/oauth/2.0/authorize"
    TOKEN_URL = "https://openapi.baidu.com/oauth/2.0/token"
    PCS = "https://d.pcs.baidu.com/rest/2.0/pcs/file"

    def _creds(self):
        return _creds_from_env_or_file(
            self.name,
            {"client_id": "BAIDU_PCS_API_KEY", "client_secret": "BAIDU_PCS_SECRET"},
        )

    def login(self):
        creds = self._creds()
        if not all(creds.values()):
            raise DriveError(
                "缺少百度网盘应用凭证：设置 BAIDU_PCS_API_KEY / BAIDU_PCS_SECRET 或 "
                f"{os.path.join(token_root(), 'baidu_client.json')}"
            )
        flow = _LoopbackOAuth(
            self.AUTHORIZE_URL,
            {
                "response_type": "code",
                "client_id": creds["client_id"],
                "scope": "basic,netdisk",
            },
            log=self.log,
        )
        code, redirect_uri = flow.run()
        resp = requests.post(
            self.TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": creds["client_id"],
                "client_secret": creds["client_secret"],
                "redirect_uri": redirect_uri,
            },
            timeout=30,
        )
        data = resp.json()
        if not data.get("access_token"):
            raise DriveError(data.get("error_description") or resp.text[:200])
        data["expires_at"] = time.time() + int(data.get("expires_in", 2592000))
        self.token = data
        self._persist()
        self.log(f"✅ [{self.label}] 授权完成")
        return True

    def _access(self):
        if not self.token.get("access_token"):
            raise DriveError(f"{self.label} 未授权，请先登录")
        if time.time() > float(self.token.get("expires_at", 0)) - 60:
            creds = self._creds()
            resp = requests.post(
                self.TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": self.token.get("refresh_token", ""),
                    "client_id": creds["client_id"],
                    "client_secret": creds["client_secret"],
                },
                timeout=30,
            )
            data = resp.json()
            if not data.get("access_token"):
                raise DriveError(f"{self.label} 令牌刷新失败: {resp.text[:200]}")
            data["expires_at"] = time.time() + int(data.get("expires_in", 2592000))
            self.token.update(data)
            self._persist()
        return self.token["access_token"]

    def ensure_dir(self, remote_dir):
        parts = [p for p in remote_dir.split("/") if p]
        current = ""
        for part in parts:
            current = f"{current}/{part}"
            resp = requests.get(
                self.PCS,
                params={
                    "method": "mkdirs",
                    "access_token": self._access(),
                    "path": current,
                },
                timeout=60,
            )
            if resp.status_code not in (200, 403):
                # 403 = already exists on some app scopes; anything else is real.
                raise DriveError(f"{self.label} 建目录失败: {resp.text[:200]}")
        return remote_dir

    def upload_file(self, local_path, remote_path):
        with open(local_path, "rb") as handle:
            resp = requests.post(
                self.PCS,
                params={
                    "method": "upload",
                    "access_token": self._access(),
                    "path": remote_path,
                    "overwrite": "true",
                },
                files={"file": (os.path.basename(local_path), handle)},
                timeout=1800,
            )
        if resp.status_code != 200:
            raise DriveError(f"{self.label} 上传失败: {resp.text[:200]}")
        return True


class AliyunDrive(BaseDrive):
    name = "aliyun"
    label = CLOUD_DRIVE_NAMES["aliyun"]
    HOSTS = ("https://openapi.aliyundrive.com", "https://openapi.alipan.com")
    AUTHORIZE_PATH = "/oauth/authorize"
    TOKEN_PATH = "/oauth/access_token"

    def _creds(self):
        return _creds_from_env_or_file(
            self.name,
            {
                "client_id": "ALIYUN_DRIVE_CLIENT_ID",
                "client_secret": "ALIYUN_DRIVE_CLIENT_SECRET",
            },
        )

    def login(self):
        creds = self._creds()
        if not all(creds.values()):
            raise DriveError(
                "缺少阿里云盘开放平台凭证：设置 ALIYUN_DRIVE_CLIENT_ID / "
                f"ALIYUN_DRIVE_CLIENT_SECRET 或 {os.path.join(token_root(), 'aliyun_client.json')}"
            )
        last_error = ""
        for host in self.HOSTS:
            flow = _LoopbackOAuth(
                f"{host}{self.AUTHORIZE_PATH}",
                {
                    "client_id": creds["client_id"],
                    "scope": "user:file",
                    "response_type": "code",
                },
                log=self.log,
            )
            try:
                code, _redirect = flow.run()
            except DriveError as exc:
                last_error = str(exc)
                continue
            resp = requests.post(
                f"{host}{self.TOKEN_PATH}",
                json={
                    "client_id": creds["client_id"],
                    "client_secret": creds["client_secret"],
                    "grant_type": "authorization_code",
                    "code": code,
                },
                timeout=30,
            )
            data = resp.json()
            if not data.get("access_token"):
                last_error = resp.text[:200]
                continue
            data["expires_at"] = time.time() + int(data.get("expires_in", 7200))
            data["host"] = host
            self.token = data
            self._persist()
            self.log(f"✅ [{self.label}] 授权完成")
            return True
        raise DriveError(last_error or "阿里云盘授权失败")

    def _host(self):
        return self.token.get("host") or self.HOSTS[0]

    def _access(self):
        if not self.token.get("access_token"):
            raise DriveError(f"{self.label} 未授权，请先登录")
        if time.time() > float(self.token.get("expires_at", 0)) - 60:
            creds = self._creds()
            resp = requests.post(
                f"{self._host()}{self.TOKEN_PATH}",
                json={
                    "client_id": creds["client_id"],
                    "client_secret": creds["client_secret"],
                    "grant_type": "refresh_token",
                    "refresh_token": self.token.get("refresh_token", ""),
                },
                timeout=30,
            )
            data = resp.json()
            if not data.get("access_token"):
                raise DriveError(f"{self.label} 令牌刷新失败: {resp.text[:200]}")
            data["expires_at"] = time.time() + int(data.get("expires_in", 7200))
            data["host"] = self._host()
            self.token.update(data)
            self._persist()
        return self.token["access_token"]

    def _post(self, path, payload):
        resp = requests.post(
            f"{self._host()}{path}",
            headers={"Authorization": f"Bearer {self._access()}"},
            json=payload,
            timeout=60,
        )
        if resp.status_code != 200 and resp.status_code != 201:
            raise DriveError(f"{self.label} {path} 失败: {resp.text[:200]}")
        return resp.json()

    def _drive_id(self):
        if self.token.get("default_drive_id"):
            return self.token["default_drive_id"]
        data = self._post("/v2/user/get_drive_info", {})
        drive_id = data.get("default_drive_id")
        self.token["default_drive_id"] = drive_id
        self._persist()
        return drive_id

    def ensure_dir(self, remote_dir):
        parent = "root"
        parts = [p for p in remote_dir.split("/") if p]
        for part in parts:
            search = requests.post(
                f"{self._host()}/v2/file/search",
                headers={"Authorization": f"Bearer {self._access()}"},
                json={
                    "drive_id": self._drive_id(),
                    "parent_file_id": parent,
                    "query": f"name = \"{part}\" and type = \"folder\"",
                },
                timeout=60,
            )
            items = (search.json() or {}).get("items") or []
            if items:
                parent = items[0]["file_id"]
                continue
            created = self._post(
                "/v2/file/create",
                {
                    "drive_id": self._drive_id(),
                    "parent_file_id": parent,
                    "name": part,
                    "type": "folder",
                    "check_name_mode": "refuse",
                },
            )
            parent = created.get("file_id") or parent
        return parent

    def upload_file(self, local_path, remote_path, parent_file_id=None):
        size = os.path.getsize(local_path)
        name = os.path.basename(remote_path)
        if parent_file_id is None:
            parent_file_id = self.ensure_dir(
                "/".join(remote_path.split("/")[:-1]) or "/"
            )
        created = self._post(
            "/v2/file/create",
            {
                "drive_id": self._drive_id(),
                "parent_file_id": parent_file_id,
                "name": name,
                "type": "file",
                "size": size,
                "check_name_mode": "overwrite",
                "part_info_list": [
                    {"part_number": i + 1}
                    for i in range(max(1, -(-size // CHUNK_BYTES)))
                ],
            },
        )
        upload_id = created.get("upload_id")
        parts = created.get("part_info_list") or []
        if created.get("rapid_upload"):
            return True
        with open(local_path, "rb") as handle:
            for index, part in enumerate(parts):
                url = part.get("upload_url")
                if not url:
                    continue
                resp = requests.put(
                    url, data=handle.read(CHUNK_BYTES), timeout=1800
                )
                if resp.status_code not in (200, 201):
                    raise DriveError(f"{self.label} 分片上传失败: {resp.text[:200]}")
        self._post(
            "/v2/file/complete",
            {
                "drive_id": self._drive_id(),
                "file_id": created.get("file_id"),
                "upload_id": upload_id,
            },
        )
        return True

    def upload_tree(self, local_dir, remote_dir):
        remote_dir = str(remote_dir or "").strip().rstrip("/") or "/AutoSub"
        folder_name = os.path.basename(os.path.normpath(local_dir))
        root_id = self.ensure_dir(f"{remote_dir}/{folder_name}")
        sent = 0
        for dirpath, dirnames, filenames in os.walk(local_dir):
            dirnames[:] = [d for d in dirnames if d != "noads" and not d.startswith(".")]
            for filename in sorted(filenames):
                if filename.startswith("."):
                    continue
                self.upload_file(
                    os.path.join(dirpath, filename), filename, parent_file_id=root_id
                )
                sent += 1
        self.log(f"✅ [{self.label}] 已上传 {sent} 个文件到 {remote_dir}/{folder_name}")
        return sent > 0


class QuarkDrive(BaseDrive):
    """Cookie-session drive: Quark exposes no open OAuth."""

    name = "quark"
    label = CLOUD_DRIVE_NAMES["quark"]
    COOKIE_FILE = os.path.join(token_root(), "quark_cookies.txt")
    PRE_URL = "https://drive.quark.cn/1/clouddrive/file/upload/pre"
    FINISH_URL = "https://drive.quark.cn/1/clouddrive/file/upload/finish"
    LIST_URL = "https://drive.quark.cn/1/clouddrive/file/sort"

    def _cookies(self):
        raw = self.token.get("cookies") or ""
        if not raw and os.path.isfile(self.COOKIE_FILE):
            try:
                with open(self.COOKIE_FILE, "r", encoding="utf-8") as handle:
                    raw = handle.read().strip()
            except OSError:
                raw = ""
        return raw

    def authorized(self):
        return bool(self._cookies())

    def login(self):
        self.log(
            f"🔐 [{self.label}] 夸克没有开放 OAuth：请在浏览器登录 pan.quark.cn 后，"
            "把 Cookie 字符串整行粘贴保存到 "
            f"{self.COOKIE_FILE}（或环境变量 QUARK_COOKIES）"
        )
        raw = os.environ.get("QUARK_COOKIES", "").strip()
        if raw:
            self.token = {"cookies": raw}
            self._persist()
            return True
        if os.path.isfile(self.COOKIE_FILE):
            self.token = {"cookies": self._cookies()}
            self._persist()
            return True
        raise DriveError(f"{self.label} 缺少 Cookie 会话，见上方说明")

    def _headers(self):
        return {
            "Cookie": self._cookies(),
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
            "Referer": "https://pan.quark.cn/",
        }

    def ensure_dir(self, remote_dir):
        parent = "0"
        for part in [p for p in remote_dir.split("/") if p]:
            resp = requests.get(
                self.LIST_URL,
                headers=self._headers(),
                params={"pdir_fid": parent, "_page": 1, "_size": 100},
                timeout=60,
            )
            items = ((resp.json() or {}).get("data") or {}).get("list") or []
            hit = next(
                (i for i in items if i.get("file_name") == part and i.get("dir")),
                None,
            )
            if hit:
                parent = hit["fid"]
                continue
            create = requests.post(
                "https://drive.quark.cn/1/clouddrive/file",
                headers=self._headers(),
                json={"pdir_fid": parent, "file_name": part, "dir": True},
                timeout=60,
            )
            data = (create.json() or {}).get("data") or {}
            parent = data.get("fid") or parent
        return parent

    def upload_file(self, local_path, remote_path, parent_fid=None):
        if not self.authorized():
            raise DriveError(f"{self.label} 缺少 Cookie 会话，请先登录")
        size = os.path.getsize(local_path)
        name = os.path.basename(remote_path)
        if parent_fid is None:
            parent_fid = self.ensure_dir("/".join(remote_path.split("/")[:-1]) or "/")
        pre = requests.post(
            self.PRE_URL,
            headers=self._headers(),
            json={
                "pdir_fid": parent_fid,
                "file_name": name,
                "size": size,
                "format_type": "application/octet-stream",
                "file_sha1": "",
                "file_md5": "",
            },
            timeout=60,
        )
        data = (pre.json() or {}).get("data") or {}
        upload_url = data.get("upload_url") or (data.get("file_info") or {}).get("upload_url")
        task_id = data.get("task_id") or data.get("upload_id")
        if not upload_url:
            raise DriveError(f"{self.label} 预上传失败: {pre.text[:200]}")
        with open(local_path, "rb") as handle:
            put = requests.put(upload_url, data=handle, timeout=1800)
        if put.status_code not in (200, 201):
            raise DriveError(f"{self.label} 对象上传失败: {put.text[:200]}")
        finish = requests.post(
            self.FINISH_URL,
            headers=self._headers(),
            json={"task_id": task_id, "pdir_fid": parent_fid, "file_name": name},
            timeout=60,
        )
        if (finish.json() or {}).get("code") not in (0, None):
            raise DriveError(f"{self.label} 完成上传失败: {finish.text[:200]}")
        return True

    def upload_tree(self, local_dir, remote_dir):
        remote_dir = str(remote_dir or "").strip().rstrip("/") or "/AutoSub"
        folder_name = os.path.basename(os.path.normpath(local_dir))
        root_fid = self.ensure_dir(f"{remote_dir}/{folder_name}")
        sent = 0
        for dirpath, dirnames, filenames in os.walk(local_dir):
            dirnames[:] = [d for d in dirnames if d != "noads" and not d.startswith(".")]
            for filename in sorted(filenames):
                if filename.startswith("."):
                    continue
                self.upload_file(
                    os.path.join(dirpath, filename), filename, parent_fid=root_fid
                )
                sent += 1
        self.log(f"✅ [{self.label}] 已上传 {sent} 个文件到 {remote_dir}/{folder_name}")
        return sent > 0


PROVIDER_CLASSES = {
    "baidu": BaiduDrive,
    "aliyun": AliyunDrive,
    "onedrive": OneDriveDrive,
    "quark": QuarkDrive,
}


def get_drive(drive, log=print):
    cls = PROVIDER_CLASSES.get(drive)
    if cls is None:
        raise DriveError(f"未知网盘: {drive}")
    return cls(log=log)


def upload_tree(drive, local_dir, remote_dir, log=print):
    """Pipeline entry: mirror one finished project into a drive folder."""
    provider = get_drive(drive, log=log)
    if not provider.authorized():
        log(f"⚠️ [{provider.label}] 未授权，跳过上传（请先在输出页登录）")
        return False
    try:
        return provider.upload_tree(local_dir, remote_dir)
    except DriveError as exc:
        log(f"⚠️ [{provider.label}] {exc}")
        return False
    except requests.RequestException as exc:
        log(f"⚠️ [{provider.label}] 网络错误: {exc}")
        return False


def login_drive(drive, log=print):
    provider = get_drive(drive, log=log)
    try:
        return provider.login()
    except DriveError as exc:
        log(f"⚠️ [{provider.label}] 登录失败: {exc}")
        return False


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="AutoSub cloud drive login")
    parser.add_argument("drive", choices=CLOUD_DRIVES)
    args = parser.parse_args()
    raise SystemExit(0 if login_drive(args.drive) else 1)
