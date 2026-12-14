"""Upload-safe desensitization built on ClipCut's existing compliance pipeline.

AutoSub can already cut sensitive segments out of a video (``remove_ads.py
--remove-sensitive``). This module covers the other deliverable: keep the full
timeline, replace the sensitive words in the burned subtitle with asterisks and
mute the matching audio, then publish that version while the untouched original
stays on disk.

Detection, term extraction, ASS redaction and word-level mute-span resolution
all live in ClipCut and are not reimplemented here. ``clipcut_sanitize_driver.py``
runs under ClipCut's own interpreter and imports those functions directly; this
module only locates the inputs, drives that script, and exposes the resulting
artifacts to the upload path.

Layout mirrors the existing ``noads/`` convention: everything written here lives
under ``<workdir>/sanitized/`` so the original subtitles and video are never
modified in place.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
DRIVER_SCRIPT = os.path.join(CURRENT_DIR, "clipcut_sanitize_driver.py")

SANITIZE_DIRNAME = "sanitized"
POINTER_FILENAME = "upload_manifest.json"
REPORT_FILENAME = "sanitization_report.json"
RESULT_MARKER = "SANITIZE_RESULT "
ERROR_MARKER = '{"ok": false'

VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".ts")
SENSITIVITY_CHOICES = ("strict", "balanced", "loose")
ACTION_CHOICES = ("auto", "delete", "mask", "precise_mask", "substitute")

DEFAULT_CLIPCUT_ROOT = os.path.join(
    os.path.expanduser("~"), "cc", "Projects", "ClipCut"
)
DEFAULT_ACTION = "precise_mask"
DEFAULT_TIMEOUT = 5400


def _env_flag(name, default=False):
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return bool(default)
    return value in {"1", "true", "yes", "on"}


def clipcut_root():
    return os.path.abspath(
        os.path.expanduser(os.environ.get("CLIPCUT_ROOT", "") or DEFAULT_CLIPCUT_ROOT)
    )


def clipcut_python():
    override = os.environ.get("CLIPCUT_PYTHON", "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.join(clipcut_root(), ".venv", "bin", "python")


def sanitize_tool_available():
    """Return ``(ok, reason)`` describing whether ClipCut can actually be driven."""
    root = clipcut_root()
    if not os.path.isdir(os.path.join(root, "clipcut")):
        return False, f"未找到 ClipCut 源码目录: {root}"
    interpreter = clipcut_python()
    if not os.path.isfile(interpreter):
        return False, f"未找到 ClipCut 解释器: {interpreter}"
    if not os.path.isfile(DRIVER_SCRIPT):
        return False, f"未找到脱敏驱动脚本: {DRIVER_SCRIPT}"
    return True, ""


def sanitize_enabled(settings=None):
    """On by default; the env var wins, then an explicit settings.json key.

    Publishing an unredacted cut by accident costs more than the extra compliance
    scan and re-encode, so the default is on and callers opt out explicitly with
    --no-sanitize-upload, AUTOSUB_SANITIZE_UPLOAD=0, or "sanitize_upload": false.
    A settings dict without the key inherits the default rather than disabling it.
    """
    raw = os.environ.get("AUTOSUB_SANITIZE_UPLOAD", "").strip().lower()
    if raw:
        return raw in {"1", "true", "yes", "on"}
    if isinstance(settings, dict) and "sanitize_upload" in settings:
        return bool(settings.get("sanitize_upload"))
    return True


def sanitize_action(settings=None):
    raw = os.environ.get("AUTOSUB_SANITIZE_ACTION", "").strip().lower()
    if raw in ACTION_CHOICES:
        return raw
    if isinstance(settings, dict):
        value = str(settings.get("sanitize_action") or "").strip().lower()
        if value in ACTION_CHOICES:
            return value
    return DEFAULT_ACTION


def sanitize_sensitivity(settings=None):
    """Reuse the existing sensitive_level setting; ClipCut uses the same words."""
    raw = os.environ.get("AUTOSUB_SANITIZE_SENSITIVITY", "").strip().lower()
    if raw in SENSITIVITY_CHOICES:
        return raw
    if isinstance(settings, dict):
        value = str(settings.get("sensitive_level") or "").strip().lower()
        if value in SENSITIVITY_CHOICES:
            return value
    return ""


def _sanitize_timeout():
    try:
        return max(300, int(os.environ.get("AUTOSUB_SANITIZE_TIMEOUT", "") or DEFAULT_TIMEOUT))
    except ValueError:
        return DEFAULT_TIMEOUT


def _list_workdir(workdir):
    try:
        return os.listdir(workdir)
    except OSError:
        return []


def _newest(workdir, names):
    if not names:
        return None
    return os.path.join(
        workdir,
        max(names, key=lambda fn: os.path.getmtime(os.path.join(workdir, fn))),
    )


def find_source_video(workdir):
    """The clean, subtitle-free video ClipCut burns the redacted ASS onto."""
    names = [
        fn
        for fn in _list_workdir(workdir)
        if fn.lower().endswith(VIDEO_EXTS)
        and "_hardsub" not in fn
        and not fn.startswith(".")
    ]
    return _newest(workdir, names)


def find_bilingual_srt(workdir):
    """The bilingual track that feeds both the burn and the compliance scan."""
    names = [
        fn
        for fn in _list_workdir(workdir)
        if fn.endswith(".bi.srt") and not fn.endswith(".notes.bi.srt")
    ]
    return _newest(workdir, names)


def sanitize_inputs_present(workdir):
    """True when there is a clean plate and a bilingual track to desensitize.

    Without both, ClipCut has nothing to re-burn the starred ASS onto. That is a
    structural "not applicable", kept distinct from a scan that ran and failed:
    the latter means safety is unproven and must block publishing, while the
    former only means this project was never a candidate.
    """
    return bool(find_source_video(workdir)) and bool(find_bilingual_srt(workdir))


def sanitize_dir(workdir):
    return os.path.join(workdir, SANITIZE_DIRNAME)


def pointer_path(workdir):
    return os.path.join(sanitize_dir(workdir), POINTER_FILENAME)


def report_path(workdir):
    return os.path.join(sanitize_dir(workdir), REPORT_FILENAME)


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_sanitized_pointer(workdir):
    try:
        with open(pointer_path(workdir), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def load_sanitization_report(workdir):
    try:
        with open(report_path(workdir), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def sanitized_is_current(workdir):
    """True when a completed scan still matches the inputs that produced it.

    A re-run of transcription or translation invalidates the pointer, so a stale
    net version can never be uploaded against fresh subtitles. A clean scan that
    flagged nothing records an empty video_path and counts as current too: it
    means the original was checked and is publishable as-is.
    """
    pointer = load_sanitized_pointer(workdir)
    if not pointer:
        return False
    video = str(pointer.get("video_path") or "")
    if video and not os.path.isfile(video):
        return False
    source_video = str(pointer.get("source_video") or "")
    source_srt = str(pointer.get("source_subtitle") or "")
    if not os.path.isfile(source_video) or not os.path.isfile(source_srt):
        return False
    try:
        if int(pointer.get("source_video_size", -1)) != os.path.getsize(source_video):
            return False
    except (OSError, TypeError, ValueError):
        return False
    expected = str(pointer.get("source_subtitle_sha256") or "")
    if not expected:
        return False
    try:
        return _sha256(source_srt) == expected
    except OSError:
        return False


def find_sanitized_hardsub_video(workdir):
    """The desensitized video public platforms should receive, or None.

    None covers both "nothing was flagged" and "no scan has run"; callers that
    need to tell those apart must check sanitized_is_current as well.
    """
    if not sanitized_is_current(workdir):
        return None
    pointer = load_sanitized_pointer(workdir) or {}
    video = str(pointer.get("video_path") or "")
    return video if video and os.path.isfile(video) else None


def find_sanitized_subtitle(workdir, kind="cn"):
    """The starred subtitle track, so metadata prompts never see raw terms."""
    if not sanitized_is_current(workdir):
        return None
    pointer = load_sanitized_pointer(workdir) or {}
    key = "cn_srt" if str(kind).lower() == "cn" else "bi_srt"
    path = str(pointer.get(key) or "")
    return path if path and os.path.isfile(path) else None


def sanitized_subtitle_text(workdir, kind="cn"):
    path = find_sanitized_subtitle(workdir, kind)
    if not path:
        return ""
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def _child_env():
    """ClipCut runs on its own interpreter and cannot inherit AutoSub's Python."""
    env = os.environ.copy()
    for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
        env.pop(key, None)
    return env


def _run_driver(cmd, on_log):
    """Stream the driver's output and return its parsed SANITIZE_RESULT payload."""
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_child_env(),
            cwd=clipcut_root(),
        )
    except OSError as exc:
        on_log(f"⚠️ [脱敏] 启动 ClipCut 失败: {exc}")
        return None

    deadline = time.monotonic() + _sanitize_timeout()
    payload = None
    tail = []
    try:
        for line in proc.stdout:
            text = line.rstrip("\n")
            if text.startswith(RESULT_MARKER):
                try:
                    parsed = json.loads(text[len(RESULT_MARKER):])
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict) and parsed.get("ok"):
                    payload = parsed
                continue
            if text.startswith(ERROR_MARKER):
                try:
                    on_log(f"⚠️ [脱敏] {json.loads(text).get('error')}")
                except json.JSONDecodeError:
                    on_log(f"⚠️ [脱敏] {text}")
                continue
            tail.append(text)
            if len(tail) > 12:
                tail.pop(0)
            if time.monotonic() > deadline:
                on_log("⚠️ [脱敏] 超过时限，终止 ClipCut")
                proc.kill()
                return None
        proc.wait(timeout=120)
    except Exception as exc:
        try:
            proc.kill()
        except OSError:
            pass
        on_log(f"⚠️ [脱敏] 读取 ClipCut 输出失败: {exc}")
        return None

    if payload is None or proc.returncode != 0:
        on_log(f"⚠️ [脱敏] ClipCut 未产出净版（退出码 {proc.returncode}）")
        for text in tail:
            on_log(f"    {text}")
        return None
    return payload


def ensure_sanitized_upload(
    workdir,
    on_log=None,
    force=False,
    action=None,
    sensitivity=None,
    title=None,
    remove_ads=False,
    allow_subprocess=None,
    settings=None,
):
    """Produce or reuse the desensitized upload deliverable for one project.

    Returns the pointer dict on success, or None when desensitization is off,
    unavailable, or failed. Callers must treat None as "publish nothing" rather
    than falling back to the unredacted video.
    """
    _log = on_log or (lambda msg: print(msg, flush=True))

    if allow_subprocess is None:
        allow_subprocess = sanitize_enabled(settings)
    if not allow_subprocess:
        return load_sanitized_pointer(workdir) if sanitized_is_current(workdir) else None

    available, reason = sanitize_tool_available()
    if not available:
        _log(f"⚠️ [脱敏] {reason}，本次不生成上传净版")
        return None

    if not force and sanitized_is_current(workdir):
        pointer = load_sanitized_pointer(workdir) or {}
        _log(f"♻️ [脱敏] 复用已有净版: {pointer.get('video_path')}")
        return pointer

    source_video = find_source_video(workdir)
    bi_srt = find_bilingual_srt(workdir)
    if not source_video or not bi_srt:
        # Without a clean plate there is nothing to re-burn the starred ASS onto,
        # so this project cannot be desensitized at all. Say what to do rather
        # than leaving a bare warning above a blocked upload.
        _log(
            "⚠️ [脱敏] 缺少未压字幕的原始视频或 .bi.srt，无法生成净版；"
            "这一支确实要发布时用 --no-sanitize-upload 显式跳过脱敏"
        )
        return None

    effective_action = str(action or sanitize_action(settings))
    effective_sensitivity = str(sensitivity or sanitize_sensitivity(settings))

    cmd = [
        clipcut_python(),
        DRIVER_SCRIPT,
        "--clipcut-root", clipcut_root(),
        "--video", source_video,
        "--subtitle", bi_srt,
        "--workdir", os.path.abspath(workdir),
        "--action", effective_action,
    ]
    if effective_sensitivity:
        cmd.extend(["--sensitivity", effective_sensitivity])
    if title:
        cmd.extend(["--title", str(title)])
    if remove_ads:
        cmd.append("--remove-ads")
    if force:
        cmd.append("--force")

    _log(
        "⏳ [脱敏] 调用 ClipCut 生成上传净版"
        f"（{effective_action}/{effective_sensitivity or 'config'}）..."
    )
    result = _run_driver(cmd, _log)
    if not result:
        return None

    pointer = dict(result)
    pointer["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    pointer["action"] = effective_action
    pointer["sensitivity"] = effective_sensitivity
    try:
        pointer["source_video_size"] = os.path.getsize(source_video)
    except OSError:
        pointer["source_video_size"] = -1
    try:
        pointer["source_subtitle_sha256"] = _sha256(bi_srt)
    except OSError:
        pointer["source_subtitle_sha256"] = ""

    os.makedirs(sanitize_dir(workdir), exist_ok=True)
    with open(pointer_path(workdir), "w", encoding="utf-8") as handle:
        json.dump(pointer, handle, ensure_ascii=False, indent=2)

    segments = int(pointer.get("segment_count") or 0)
    mutes = int(pointer.get("audio_mute_span_count") or 0)
    if segments:
        _log(
            f"✅ [脱敏] 命中 {segments} 段敏感内容，字幕打星号并静音 {mutes} 处"
        )
        _log(f"    净版视频: {pointer.get('video_path')}")
    else:
        _log("✅ [脱敏] 扫描完成，未命中敏感内容，原版可直接发布")
    _log(f"    审计报告: {report_path(workdir)}")
    return pointer


def sanitized_upload_gate(
    workdir,
    on_log=None,
    force=False,
    action=None,
    sensitivity=None,
    title=None,
    remove_ads=False,
    allow_subprocess=None,
    settings=None,
):
    """Run desensitization and decide whether public uploads may proceed.

    Returns ``(allow_public_upload, pointer)``:

    * ``(True, pointer)`` a net version is ready, or the scan flagged nothing and
      the original is publishable as-is.
    * ``(False, None)`` ClipCut is installed but the scan or render failed, so
      nothing can be proven safe to publish.
    * ``(True, None)`` desensitization is switched off, or ClipCut is not
      installed here, so the feature does not apply to this run.

    That last case matters now that desensitization defaults to on: a machine
    without ClipCut must not have every upload blocked by a feature it cannot
    run. A present-but-failing ClipCut is the opposite situation, where publishing
    the unredacted cut is exactly what the default is meant to prevent.
    """
    _log = on_log or (lambda msg: print(msg, flush=True))

    if allow_subprocess is None:
        allow_subprocess = sanitize_enabled(settings)
    if not allow_subprocess:
        pointer = (
            load_sanitized_pointer(workdir)
            if sanitized_is_current(workdir)
            else None
        )
        return True, pointer

    available, reason = sanitize_tool_available()
    if not available:
        _log(f"⚠️ [脱敏] {reason}，本机无法脱敏，按原版上传")
        return True, None

    if not sanitize_inputs_present(workdir):
        _log(
            "⚠️ [脱敏] 缺少未压字幕的原始视频或 .bi.srt，这一支无法脱敏，按原版上传"
        )
        return True, None

    pointer = ensure_sanitized_upload(
        workdir,
        on_log=_log,
        force=force,
        action=action,
        sensitivity=sensitivity,
        title=title,
        remove_ads=remove_ads,
        allow_subprocess=True,
        settings=settings,
    )
    if pointer is not None:
        return True, pointer

    _log(
        "❌ [脱敏] ClipCut 已安装但扫描或渲染失败，无法确认内容安全，"
        "已停止公开平台上传；本地原版保持不变。"
        "确认这一支无需脱敏时可用 --no-sanitize-upload 跳过。"
    )
    return False, None
