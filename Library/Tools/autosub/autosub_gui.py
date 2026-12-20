
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import subprocess
import threading
import sys
import os
import json
import re
import shutil
import locale
import tempfile
import psutil
import time
import argparse
import io
from collections import deque
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk
import customtkinter as ctk
from ttkbootstrap.style import Style
from cloud_drives import (
    CLOUD_DRIVES,
    CLOUD_DRIVE_HINTS,
    CLOUD_DRIVE_NAMES,
    drive_marker,
    login_drive,
    upload_tree,
)

# Windows hides console windows for child processes with this flag; other
# platforms ignore it.
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

class ProcessTree:
    """Manages cross-platform process suspension and termination."""
    @staticmethod
    def kill(pid):
        if not pid: return
        try:
            parent = psutil.Process(pid)
            for child in parent.children(recursive=True): child.kill()
            parent.kill()
        except: pass

    @staticmethod
    def suspend(pid):
        if not pid: return False
        try:
            parent = psutil.Process(pid)
            for child in parent.children(recursive=True): child.suspend()
            parent.suspend()
            return True
        except Exception:
            return False

    @staticmethod
    def resume(pid):
        if not pid: return False
        try:
            parent = psutil.Process(pid)
            for child in parent.children(recursive=True): child.resume()
            parent.resume()
            return True
        except Exception:
            return False

# --- Paths ---
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
COMMON_DIR = os.path.join(os.path.dirname(CURRENT_DIR), "common")
if COMMON_DIR not in sys.path:
    sys.path.append(COMMON_DIR)

AUTOSUB_SCRIPT = os.path.join(CURRENT_DIR, "autosub.py")
VDOWN_SCRIPT = os.path.join(os.path.dirname(CURRENT_DIR), "vdown", "download.py")
SETTINGS_FILE = os.path.join(CURRENT_DIR, "settings.json")
DEFAULTS_FILE = os.path.join(CURRENT_DIR, "defaults.json")
FFMPEG_EXE = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE_EXE = shutil.which("ffprobe") or "ffprobe"
# Shown in the B站 合集 dropdown when the uploader should pick the season itself.
BILI_SEASON_AUTO = "智能识别 (Auto)"
# Shown in the WeChat collection dropdown when the uploader should pick the
# collection itself, mirroring BILI_SEASON_AUTO.
WECHAT_COLLECTION_AUTO = "智能识别 (Auto)"
# Rows rendered in the history table; scanning keeps the full record list.
HISTORY_VISIBLE_ROWS = 120
HISTORY_FILE = os.path.join(
    os.path.expanduser("~"), ".autosub", "history.json"
)
DEFAULTS = {}
if os.path.exists(DEFAULTS_FILE):
    try:
        with open(DEFAULTS_FILE, "r", encoding="utf-8") as _defaults_file:
            DEFAULTS.update(json.load(_defaults_file))
    except Exception:
        pass

# --- Base Output Directory (mirrors autosub.py logic) ---
_tools_dir = os.path.dirname(CURRENT_DIR)
_tmp_root = os.path.dirname(_tools_dir)
if os.path.basename(_tmp_root).lower() == "library":
    PROJECT_ROOT = os.path.dirname(_tmp_root)
else:
    PROJECT_ROOT = _tmp_root
# Guard: the naive "library" heuristic under-walks when the package is
# nested inside itself (cc/Library/Tools/autosub/Library/Tools/autosub).
# Walk up until we find the real root, identified by CLAUDE.md or AGENTS.md
# (the workspace root signature). We cannot use .env or .agents because the
# autosub package has its own .env and a symlinked .agents.
_walk = PROJECT_ROOT
while True:
    if os.path.exists(os.path.join(_walk, "CLAUDE.md")) or os.path.exists(os.path.join(_walk, "AGENTS.md")):
        PROJECT_ROOT = _walk
        break
    parent = os.path.dirname(_walk)
    if parent == _walk:
        break
    _walk = parent
BASE_OUTPUT_DIR = os.path.join(PROJECT_ROOT, "Projects")
# Video extensions that hardsub files can have (matches download_video in autosub.py)
VIDEO_EXTS = ('.mp4', '.mkv', '.webm', '.mov', '.ts')
SOURCE_SUBTITLE_MODEL_LABEL = "源字幕（如有）"
UI_MODES = ("classic", "studio")
STUDIO_THEMES = ("light", "dark")


def normalize_ui_mode(value):
    """Normalize persisted or CLI UI mode to 'classic' or 'studio'."""
    return "studio" if str(value or "").strip().lower() == "studio" else "classic"


def normalize_studio_theme(value):
    """Normalize Studio appearance theme to 'light' or 'dark'."""
    return "dark" if str(value or "").strip().lower() == "dark" else "light"


def read_saved_ui_mode(settings_path=None):
    """Read the persisted ui_mode from settings.json, defaulting to 'classic'."""
    path = settings_path or SETTINGS_FILE
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return normalize_ui_mode(data.get("ui_mode"))
        except Exception:
            pass
    return "classic"


def resolve_ui_mode(argv=None, settings_path=None):
    """Resolve UI mode from --ui CLI flag first, falling back to settings.json."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--ui", dest="ui", default=None)
    args, _unknown = parser.parse_known_args(list(argv) if argv is not None else [])
    if args.ui is not None:
        return normalize_ui_mode(args.ui)
    return read_saved_ui_mode(settings_path)


def strip_ui_cli_args(argv):
    """Remove --ui / --ui=... from argv so relaunch reads the saved mode."""
    cleaned = []
    skip_next = False
    for token in list(argv or ()):
        if skip_next:
            skip_next = False
            continue
        if token == "--ui":
            skip_next = True
            continue
        if str(token).startswith("--ui="):
            continue
        cleaned.append(token)
    return cleaned


def create_gui(root, ui_mode=None):
    """Instantiate Classic AutoSubGUI or Studio AutoSubStudioGUI for root."""
    mode = normalize_ui_mode(ui_mode if ui_mode is not None else read_saved_ui_mode())
    if mode == "studio":
        from autosub_gui_studio import AutoSubStudioGUI

        return AutoSubStudioGUI(root)
    return AutoSubGUI(root)
TRANSCRIPTION_MODEL_LABELS = {
    SOURCE_SUBTITLE_MODEL_LABEL: "source-subs",
    "MLX large-v3-turbo (Apple Silicon)": "mlx-community/whisper-large-v3-turbo",
    "MLX large-v3 (Apple Silicon)": "mlx-community/whisper-large-v3-mlx",
    "MLX large-v2 (Apple Silicon)": "mlx-community/whisper-large-v2-mlx",
    "云端 OpenAI whisper-1": "openai:whisper-1",
    "云端 OpenAI gpt-4o-transcribe": "openai:gpt-4o-transcribe",
    "云端 OpenAI gpt-4o-mini-transcribe": "openai:gpt-4o-mini-transcribe",
}
LOCAL_FASTER_WHISPER_MODELS = [
    "large-v2",
    "large-v3",
    "medium",
    "small",
    "base",
    "tiny",
]
LOCAL_MLX_MODELS = [
    "MLX large-v3-turbo (Apple Silicon)",
    "MLX large-v3 (Apple Silicon)",
    "MLX large-v2 (Apple Silicon)",
]
LOCAL_TRANSCRIPTION_MODEL_CHOICES = LOCAL_FASTER_WHISPER_MODELS + LOCAL_MLX_MODELS
CLOUD_TRANSCRIPTION_MODEL_CHOICES = [
    "云端 OpenAI whisper-1",
    "云端 OpenAI gpt-4o-transcribe",
    "云端 OpenAI gpt-4o-mini-transcribe",
]
TRANSCRIPTION_MODEL_CHOICES = [
    SOURCE_SUBTITLE_MODEL_LABEL,
    *CLOUD_TRANSCRIPTION_MODEL_CHOICES,
    *LOCAL_TRANSCRIPTION_MODEL_CHOICES,
]
ASR_CATEGORY_LABELS = {
    "local": "本地模型",
    "cloud": "云端模型",
    "source": "源字幕",
    "local_srt": "本地字幕",
}
ASR_LABEL_TO_CATEGORY = {v: k for k, v in ASR_CATEGORY_LABELS.items()}


def transcription_model_value(label):
    return TRANSCRIPTION_MODEL_LABELS.get(str(label), str(label))


def transcription_model_label(value):
    value = str(value or "")
    for label, model in TRANSCRIPTION_MODEL_LABELS.items():
        if value == model:
            return label
    return value


def discover_cached_local_models():
    """Scan local faster-whisper / HF / AutoSub model directories."""
    found = set()
    fw_cache = os.path.join(os.path.expanduser("~"), ".cache", "faster-whisper")
    hf_cache = os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub")
    custom_dirs = [
        os.path.abspath(os.path.join(CURRENT_DIR, "..", "transcriber", "models")),
        os.path.join(os.path.expanduser("~"), "Documents", "AutoSub", "Models"),
    ]
    for root in (fw_cache, hf_cache):
        if not os.path.isdir(root):
            continue
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for entry in entries:
            full = os.path.join(root, entry)
            if not os.path.isdir(full):
                continue
            if entry.startswith("models--Systran--faster-whisper-"):
                found.add(entry.split("models--Systran--faster-whisper-", 1)[1])
            elif entry.startswith("models--mlx-community--"):
                repo = entry.split("models--mlx-community--", 1)[1]
                found.add(f"mlx-community/{repo}")
    for root in custom_dirs:
        if not os.path.isdir(root):
            continue
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for entry in entries:
            full = os.path.join(root, entry)
            if os.path.isdir(full) and (
                os.path.exists(os.path.join(full, "model.bin"))
                or os.path.exists(os.path.join(full, "config.json"))
            ):
                found.add(full)
    return found


def infer_asr_category(model_value, saved_category=None, local_subtitle_path=""):
    if saved_category in ASR_CATEGORY_LABELS:
        return saved_category
    canon = transcription_model_value(model_value).strip()
    lower = canon.lower()
    if lower.startswith("openai:"):
        return "cloud"
    if lower in ("source-subs", "source-subtitles", "source_subtitle"):
        return "source"
    if str(local_subtitle_path or "").strip() and not canon:
        return "local_srt"
    return "local"


def format_cloud_model_value(raw_text):
    canon = transcription_model_value(str(raw_text or "").strip()).strip()
    if not canon:
        return "openai:whisper-1"
    if canon.lower().startswith("openai:"):
        return f"openai:{canon.split(':', 1)[1].strip() or 'whisper-1'}"
    return f"openai:{canon}"


def _read_history_source(workdir):
    """Read the original URL/path recorded at the start of workflow.log."""
    log_path = os.path.join(workdir, "workflow.log")
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as handle:
            head = handle.read(8192)
    except OSError:
        return ""
    # Upload-only runs never reach the "任务启动" line; they log their input
    # on the upload-only banner instead, so both spellings have to be read.
    for pattern in (r"^--- 任务启动: (.+?) ---$", r"^📤 Upload-only mode: (.+)$"):
        match = re.search(pattern, head, re.MULTILINE)
        if match:
            return match.group(1).strip()
    return ""


def _history_video_path(workdir):
    """Full path of the source video inside a project folder, or "".

    The original file is preferred over the burned copy so a resumed run
    re-processes the source instead of a hardsub output.
    """
    try:
        names = os.listdir(workdir)
    except OSError:
        return ""
    original = []
    hardsub = []
    for name in names:
        root, ext = os.path.splitext(name)
        if ext.lower() not in VIDEO_EXTS or name.endswith(".part"):
            continue
        if "hardsub" in root.lower():
            hardsub.append(name)
        else:
            original.append(name)
    for group in (original, hardsub):
        if group:
            group.sort(
                key=lambda item: os.path.getsize(os.path.join(workdir, item)),
                reverse=True,
            )
            return os.path.join(workdir, group[0])
    return ""


def _history_input_value(record):
    """Resolve a history record to a usable pipeline input, or "".

    A record can carry no source at all (upload-only runs), in which case it
    falls back to the project folder. That folder has to be narrowed to the
    video inside it: handing the folder itself to the pipeline makes the
    workdir collapse to its parent and pick up another project's video.
    """
    source = str(record.get("source") or "").strip()
    value = source or str(record.get("workdir") or "").strip()
    if value and os.path.isdir(value):
        return _history_video_path(value)
    return value


def _history_video_name(workdir):
    """Pick the source video name, preferring the original over hardsub."""
    original = ""
    hardsub = ""
    try:
        names = os.listdir(workdir)
    except OSError:
        return ""
    for name in names:
        root, ext = os.path.splitext(name)
        if ext.lower() not in VIDEO_EXTS:
            continue
        if "hardsub" in root.lower():
            if not hardsub:
                hardsub = root
        elif not original:
            original = root
    return original or hardsub or os.path.basename(workdir)


def _history_marker(workdir, marker):
    return os.path.exists(os.path.join(workdir, marker))


def _history_has_subtitle(workdir):
    try:
        names = os.listdir(workdir)
    except OSError:
        return False
    return any(name.lower().endswith((".srt", ".ass")) for name in names)


def _history_has_hardsub(workdir):
    try:
        names = os.listdir(workdir)
    except OSError:
        return False
    return any(
        "hardsub" in os.path.splitext(name)[0].lower()
        and os.path.splitext(name)[1].lower() in VIDEO_EXTS
        for name in names
    )


def _history_timestamp(workdir):
    paths = [os.path.join(workdir, name) for name in ("workflow.log",)]
    try:
        names = os.listdir(workdir)
    except OSError:
        names = []
    paths.extend(
        os.path.join(workdir, name)
        for name in names
        if name in {
            ".burn_complete", ".synced", ".bili_uploaded", ".wechat_uploaded",
            ".xhs_uploaded"
        } or os.path.splitext(name)[1].lower() in VIDEO_EXTS
    )
    latest = 0.0
    for path in paths:
        try:
            latest = max(latest, os.path.getmtime(path))
        except OSError:
            continue
    if not latest:
        return ""
    return datetime.fromtimestamp(latest).strftime("%Y-%m-%d %H:%M")


def scan_task_history(base_dir, limit=300):
    """Build a compact processing history from project folders."""
    base_dir = os.path.abspath(str(base_dir or ""))
    candidates = []
    if _history_has_hardsub(base_dir):
        candidates.append(base_dir)
    try:
        candidates.extend(
            os.path.join(base_dir, name)
            for name in os.listdir(base_dir)
            if os.path.isdir(os.path.join(base_dir, name))
        )
    except OSError:
        return []

    records = []
    for workdir in candidates:
        if not os.path.exists(os.path.join(workdir, "workflow.log")):
            if not _history_has_hardsub(workdir):
                continue
        completed = []
        missing = []
        if _history_has_subtitle(workdir):
            completed.append("字幕")
        else:
            missing.append("字幕")
        if _history_has_hardsub(workdir):
            completed.append("压制")
        else:
            missing.append("压制")
        for label, marker in (
            ("GDrive", ".synced"),
            ("B站", ".bili_uploaded"),
            ("微信", ".wechat_uploaded"),
            ("小红书", ".xhs_uploaded"),
        ):
            if _history_marker(workdir, marker):
                completed.append(label)
            else:
                missing.append(label)
        if os.path.isdir(os.path.join(workdir, "noads")):
            completed.append("去广告")

        if not os.path.exists(os.path.join(workdir, "workflow.log")):
            status = "有产物，无处理日志"
        elif missing[:2] == ["字幕", "压制"]:
            status = "未生成字幕和压制视频"
        elif "字幕" in missing:
            status = "字幕未完成"
        elif "压制" in missing:
            status = "字幕完成，压制未完成"
        elif missing:
            status = "本地完成，上传未完成"
        else:
            status = "全部完成"

        records.append(
            {
                "workdir": os.path.abspath(workdir),
                "name": _history_video_name(workdir),
                "source": _read_history_source(workdir),
                "updated_at": _history_timestamp(workdir),
                "status": status,
                "completed": completed,
                "missing": missing,
            }
        )
    records.sort(key=lambda item: item["updated_at"], reverse=True)
    return records[:limit]


def load_history_index(path=None):
    """Load the persistent history index used across app updates."""
    path = path or HISTORY_FILE
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [record for record in data if isinstance(record, dict)]


def save_history_index(records, path=None):
    """Persist history records in a stable user-level location."""
    path = path or HISTORY_FILE
    directory = os.path.dirname(path)
    try:
        os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(records, handle, indent=2, ensure_ascii=False)
    except OSError:
        pass


def merge_history_records(*record_groups):
    """Merge disk scans and the persistent index by workdir."""
    merged = {}
    for records in record_groups:
        for record in records:
            workdir = str(record.get("workdir") or "")
            if not workdir:
                continue
            previous = merged.get(workdir)
            if previous is None or str(record.get("updated_at") or "") >= str(
                previous.get("updated_at") or ""
            ):
                merged[workdir] = record
    return sorted(
        merged.values(),
        key=lambda item: str(item.get("updated_at") or ""),
        reverse=True,
    )


def find_history_record_for_input(records, input_value):
    """Match a saved input to its project record."""
    value = str(input_value or "").strip()
    if not value:
        return None
    if value.startswith(("http://", "https://")):
        return next((item for item in records if item["source"] == value), None)

    input_path = os.path.abspath(value)
    for item in records:
        source_path = os.path.abspath(item["source"]) if item["source"] else ""
        workdir = item["workdir"]
        if input_path == source_path or input_path == workdir:
            return item
        if input_path.startswith(workdir + os.sep):
            return item
    return None


def is_project_complete(record, requirements):
    """Check core outputs plus only the uploads enabled for this run."""
    if not record:
        return False
    completed = set(record["completed"])
    if not {"字幕", "压制"}.issubset(completed):
        return False
    return all(stage in completed for stage in requirements)


def select_startup_input(records, saved_input, requirements):
    """Return the last attempted input, regardless of task outcome."""
    saved_input = str(saved_input or "").strip()
    return saved_input


_SYSTEM_FONT_CACHE = {}
_SYSTEM_FONT_LABELS = {}
# .app and launchd launches inherit a minimal PATH without Homebrew, where
# shutil.which would miss fc-list and silently degrade to every Tk family.
_FC_LIST_CANDIDATES = (
    "/opt/homebrew/bin/fc-list",
    "/usr/local/bin/fc-list",
    "/opt/local/bin/fc-list",
    "/usr/bin/fc-list",
)


def _fontconfig_executable():
    found = shutil.which("fc-list")
    if found:
        return found
    return next((path for path in _FC_LIST_CANDIDATES if os.path.exists(path)), None)


# Faces whose fontconfig entry carries no localized name of their own.
_FONT_LABEL_ALIASES = {
    # Apple traditional-Chinese faces, simplified Chinese names per the
    # macOS font list (zh.wikipedia.org/wiki/MacOS字体列表).
    "Apple LiGothic": "苹果俪中黑",
    "Apple LiSung": "苹果俪细宋",
    "LiHei Pro": "俪黑 Pro",
    "LiSong Pro": "俪宋 Pro",
    # Apple downloadable CJK faces shipped under bare English names.
    "Hei": "黑体",
    "Kai": "楷体",
    # Sarasa variants whose files omit zh names; derived from the project's
    # own zh-CN family naming (github.com/be5invis/Sarasa-Gothic README.zh_CN).
    "Sarasa Gothic K": "更纱黑体 K",
    "Sarasa UI K": "更纱黑体 UI K",
    "Sarasa Mono K": "等距更纱黑体 K",
    "Sarasa Mono Slab K": "等距更纱黑体 Slab K",
    "Sarasa Term K": "等距更纱黑体 Term K",
    "Sarasa Term SC": "等距更纱黑体 Term SC",
    "Sarasa Term Slab K": "等距更纱黑体 Term Slab K",
    "Sarasa Term Slab SC": "等距更纱黑体 Term Slab SC",
    "Sarasa Fixed K": "等距更纱黑体 Fixed K",
    "Sarasa Fixed SC": "等距更纱黑体 Fixed SC",
    "Sarasa Fixed Slab K": "等距更纱黑体 Fixed Slab K",
    "Sarasa Fixed Slab SC": "等距更纱黑体 Fixed Slab SC",
    # Japanese faces, vendor/Japanese menu names (morisawa.co.jp, Apple).
    "BIZ UDGothic": "BIZ UDゴシック",
    "BIZ UDMincho": "BIZ UD明朝",
    "Osaka": "大阪",
    "STKaiti": "华文楷体",
    "STSong": "华文宋体",
    "STHeiti": "华文黑体",
    "STFangsong": "华文仿宋",
}


def _fontconfig_families(language):
    executable = _fontconfig_executable()
    if not executable:
        return []
    try:
        result = subprocess.run(
            [executable, f":lang={language}", "family"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []

    families = []
    for line in result.stdout.splitlines():
        family = line.split(",", 1)[0].strip().replace("\\-", "-")
        if family:
            families.append(family)
    return sorted(set(families), key=str.casefold)


def _exclusive_families(language):
    """Families covering this language but not the other CJK scripts.

    fontconfig's :lang=en matches every font that can render Latin, including
    CJK faces, so each dropdown would list fonts meant for another track.
    Subtracting the other CJK coverage leaves the families specific to the
    language being styled.
    """
    own = set(_fontconfig_families(language))
    if not own:
        return []
    excluded = set()
    for other in ("zh", "ja"):
        if other != language:
            excluded |= set(_fontconfig_families(other))
    return sorted(own - excluded, key=str.casefold)


def system_font_families(language, preferred=None):
    """Return installed families specific to a language."""
    normalized = {"cn": "zh", "jp": "ja", "ja": "ja", "zh": "zh"}.get(language, language)
    if normalized not in _SYSTEM_FONT_CACHE:
        families = _exclusive_families(normalized) or _fontconfig_families(normalized)
        if not families:
            try:
                from tkinter import font as tkfont
                families = sorted(set(tkfont.families()), key=str.casefold)
            except Exception:
                families = []
        _SYSTEM_FONT_CACHE[normalized] = families

    families = list(_SYSTEM_FONT_CACHE[normalized])
    preferred = str(preferred or "").strip()
    if preferred and preferred not in families:
        families.insert(0, preferred)
    return families


def _fontconfig_family_labels(language):
    """Canonical family -> localized name for this language, where one exists."""
    locales = {"zh": ("zh-cn", "zh-tw", "zh"), "ja": ("ja-jp", "ja")}.get(language)
    if not locales:
        return {}
    executable = _fontconfig_executable()
    if not executable:
        return {}
    try:
        result = subprocess.run(
            [executable, f":lang={language}", "--format", "%{family}\t%{familylang}\n"],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if result.returncode != 0:
        return {}

    labels = {}
    for line in result.stdout.splitlines():
        if "\t" not in line:
            continue
        names, langs = (part.strip() for part in line.split("\t", 1))
        name_list = [n.strip().replace("\\-", "-") for n in names.split(",")]
        lang_list = [lang.strip() for lang in langs.split(",")]
        if not name_list or not name_list[0]:
            continue
        family = name_list[0]
        if family in labels:
            continue
        for want in locales:
            localized = next(
                (n for n, lang in zip(name_list, lang_list) if lang == want and n),
                None,
            )
            if localized:
                labels[family] = localized
                break
    return labels


EN_FONT_AUTO_LABEL = "自动（跟随中文字体）"


def system_font_choices(language, preferred=None):
    """Dropdown labels plus a label->family map for one language's font list."""
    normalized = {"cn": "zh", "jp": "ja", "ja": "ja", "zh": "zh"}.get(language, language)
    if normalized not in _SYSTEM_FONT_LABELS:
        _SYSTEM_FONT_LABELS[normalized] = _fontconfig_family_labels(normalized)
    labels = _SYSTEM_FONT_LABELS[normalized]

    choices, mapping = [], {}
    for family in system_font_families(language, preferred):
        label = labels.get(family) or _FONT_LABEL_ALIASES.get(family) or family
        if label in mapping:
            label = f"{label} ({family})"
        mapping[label] = family
        choices.append(label)
    if normalized == "zh":
        choices = _sorted_by_pinyin(choices)
    return choices, mapping


def _sorted_by_pinyin(labels):
    """Order Chinese labels by pinyin using the zh_CN collation, when present."""
    try:
        previous = locale.setlocale(locale.LC_COLLATE)
        locale.setlocale(locale.LC_COLLATE, "zh_CN.UTF-8")
    except locale.Error:
        return sorted(labels, key=str.casefold)
    try:
        return sorted(labels, key=locale.strxfrm)
    finally:
        try:
            locale.setlocale(locale.LC_COLLATE, previous)
        except locale.Error:
            pass


# --- Subtitle style preview ---
# The preview is drawn from the metrics srt_to_ass.py itself uses, so the box
# padding, line leading and font scaling on screen match the burned result
# instead of being a second, drifting implementation.
STYLE_ROW_PADY = 7
# App-wide standard gap between a label and the control it names. Every row
# uses this instead of a per-widget padx so columns stay aligned.
LABEL_GAP = 6
STYLE_SIZE_WIDTH = 90
STYLE_COLOR_WIDTH = 140
STYLE_COLOR_CHOICES = [
    "White", "Gold", "Yellow", "Orange", "Red", "Pink",
    "Purple", "Blue", "Cyan", "Green", "Gray", "Black",
]
PREVIEW_WIDTH = 460
PREVIEW_HEIGHT = 259
PREVIEW_SAMPLE_CN = "数据要素正在成为新的生产资料"
PREVIEW_SAMPLE_EN = "Data is becoming a factor of production"
PREVIEW_SAMPLE_NOTE = "数据要素：数据作为生产不可或缺的元素"
# Group widths inside a background-box row: checkbox, opacity, colour, offset.
BOX_GROUP_WIDTHS = (48, 268, 100, 100, 288)
# Upload panels: three equal cards whose row shares the style card's right
# edge. Controls keep a fixed requested width so a long collection name cannot
# widen one panel and push the others out of the container.
# Width of the save/test button pair on the model section's right edge; the
# 设为默认 button sits in a frame of the same width so both rows' left-hand
# controls stop at the same distance from the right-hand group.
KEY_GROUP_WIDTH = 206
# Upload panels: three equal cards whose row shares the style card's right
# edge. Controls keep a fixed requested width so a long collection name cannot
# widen one panel and push the others out of the container.
UPLOAD_PANEL_GAP = 8
UPLOAD_LABEL_MIN = 162
UPLOAD_ENTRY_WIDTH = 170
UPLOAD_COMBO_WIDTH = 170
# Task-tab form columns: the three controls of a row share one width and sit
# at a fixed pair gap, so every row reads as one uniform grid. Entries and the
# API key field derive their width from the same columns.
FORM_CONTROL_WIDTH = 150
FORM_PAIR_GAP = 20
VIDEO_PREVIEW_WIDTH = 640
VIDEO_PREVIEW_HEIGHT = 360
VIDEO_TIMELINE_WIDTH = 640
VIDEO_TIMELINE_HEIGHT = 52
# Label for "no border colour" in the box border dropdowns.
BOX_NONE_LABEL = "无"
# Gap between the style matrix and the preview panel.
PREVIEW_GAP = 24
# Left indent of a section title sitting on the card border.
SECTION_TITLE_INDENT = 28
# Column widths of the subtitle style matrix: font, size, type, colour, stroke.
STYLE_MATRIX_WIDTHS = (170, 60, 210, 92, 92)
PREVIEW_BACKDROP_TOP = (0x3B, 0x42, 0x52)
PREVIEW_BACKDROP_BOTTOM = (0x14, 0x16, 0x1C)
PREVIEW_BACKDROPS = {
    "dark": "preview_backdrop_dark.jpg",
    "light": "preview_backdrop_light.jpg",
}
PREVIEW_BACKDROP_LABELS = {"dark": "暗", "light": "亮"}

# --- Task tab field grid ---
# Every section on the task tab places its fields on the same six column grid
# (label, control, label, control, action, action) so the pairs line up across
# sections instead of drifting with each widget's own requested width.
FIELD_ROW_PADY = 4
FIELD_LABEL_MIN = 96
FIELD_CONTROL_MIN = 250
FIELD_PAIR_GAP = 34

# On-screen glossary notes rendered above the subtitle box. "off" disables the
# pass entirely; the other levels trade coverage against on-screen clutter.
NOTES_LEVELS = ["off", "minimal", "standard", "rich"]
NOTES_LEVEL_DEFAULT = "off"

# Dropdown display labels. settings.json and the command line keep the
# canonical English values; only the visible option text is Chinese. Model
# names, font families and file paths are proper nouns and stay untouched.
CHOICE_LABELS = {
    "trans_mode": {"balanced": "平衡", "paraphrase": "意译"},
    "style": {"auto": "智能检测", "casual": "口语", "formal": "正式", "edgy": "犀利"},
    "notes_level": {"off": "关闭", "minimal": "少注", "standard": "常规", "rich": "多注"},
    "quality": {"standard": "标准", "high": "高画质", "lossless": "无损"},
    "ad_detector": {"auto": "自动", "visual": "画面检测", "llm": "大模型检测"},
    "ad_cut_mode": {"auto": "自动", "precise": "精确剪切", "reencode": "重编码", "legacy": "旧版"},
    "sensitive_level": {"strict": "严格", "balanced": "平衡", "loose": "宽松"},
    "layout": {"bilingual": "双语", "cn": "仅中文", "en": "仅英文"},
    "main_lang": {"cn": "中文", "en": "英文"},
    "cookies": {"None": "不使用", "local": "本地文件"},
    "char_pop_mode": {"off": "关闭", "bounce": "弹跳", "fade": "淡入"},
    "sub_position": {"bottom": "底部", "top": "顶部", "middle": "居中"},
}
TYPE_LABELS = {"normal": "正常", "italic": "斜体", "bold": "加粗", "outline": "描边"}
SUBTITLE_TYPE_VALUES = ["normal", "italic", "bold", "outline"]
COLOR_LABELS = {
    "White": "白", "Gold": "金", "Yellow": "黄", "Orange": "橙", "Red": "红",
    "Pink": "粉", "Purple": "紫", "Blue": "蓝", "Cyan": "青", "Green": "绿",
    "Gray": "灰", "Black": "黑",
}
BOX_COLOR_LABELS = {
    "Black": "黑", "Gray": "灰", "Navy": "藏青", "Dark Green": "墨绿", "Dark Red": "暗红",
}
# Distance from the anchored edge, in percent of video height. Kept clear of
# the player chrome that platforms overlay on the very edge of the frame.
NOTE_TOP_MIN = 4
NOTE_TOP_MAX = 30
NOTE_TOP_DEFAULT = 12
SUB_BOTTOM_MIN = 1.0
SUB_BOTTOM_MAX = 15.0
SUB_BOTTOM_DEFAULT = 3.5
SUB_TOP_DEFAULT = 10.0
# Which edge the subtitle block anchors to. Glossary notes take the other one.
SUB_POSITIONS = ("bottom", "top", "middle")
SUB_POSITION_DEFAULT = "bottom"


def _clamp_note_top(value):
    """Coerce a stored top-margin setting into the slider's usable range."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return float(NOTE_TOP_DEFAULT)
    return float(min(NOTE_TOP_MAX, max(NOTE_TOP_MIN, parsed)))


def _clamp_sub_bottom(value):
    """Coerce a stored bottom-margin setting into the slider's usable range."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return float(SUB_BOTTOM_DEFAULT)
    return float(min(SUB_BOTTOM_MAX, max(SUB_BOTTOM_MIN, parsed)))


def normalize_sub_position(value):
    """Coerce a stored subtitle-position setting to a value the burner accepts."""
    text = str(value or "").strip().lower()
    return text if text in SUB_POSITIONS else SUB_POSITION_DEFAULT


def format_preview_time(seconds):
    """Format a timeline position as HH:MM:SS for CLI-compatible inputs."""
    seconds = max(0.0, float(seconds or 0))
    whole = int(seconds)
    return f"{whole // 3600:02d}:{whole % 3600 // 60:02d}:{whole % 60:02d}"


def parse_preview_time(value):
    """Parse the GUI's HH:MM:SS values without importing the pipeline module."""
    text = str(value or "").strip()
    if not text:
        return 0.0
    parts = text.replace(",", ".").split(":")
    if len(parts) == 2:
        parts = ["0"] + parts
    if len(parts) != 3:
        try:
            return max(0.0, float(text))
        except ValueError:
            return 0.0
    try:
        return max(
            0.0,
            int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2]),
        )
    except ValueError:
        return 0.0


class VideoRangeSelector:
    """Horizontal timeline with independent playhead and start/end handles."""

    def __init__(self, master, on_position, on_range, on_toggle=None, on_clear=None,
                 width=VIDEO_TIMELINE_WIDTH, on_extra_pick=None):
        self.master = master
        self.on_position = on_position
        self.on_range = on_range
        self.on_toggle = on_toggle
        self.on_clear = on_clear
        self.on_extra_pick = on_extra_pick
        # Ranges beyond the active one: drawn as bands, edited in the list.
        self.extra_ranges = []
        self.playing = False
        self._press_x = None
        self._moved = False
        self.duration = 0.0
        self.start = 0.0
        self.end = 0.0
        self.position = 0.0
        self.drag_target = None
        self.canvas = tk.Canvas(
            master,
            width=width,
            height=VIDEO_TIMELINE_HEIGHT,
            bg="#FFFFFF",
            highlightthickness=1,
            highlightbackground="#D9D9DE",
            highlightcolor="#D6E4FF",
        )
        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Double-Button-1>", self._on_double)
        self.canvas.bind("<Motion>", self._on_hover)
        self.canvas.bind("<Leave>", lambda _event: self.canvas.configure(cursor="arrow"))
        self._draw()

    def set_playing(self, playing):
        self.playing = bool(playing)
        self._draw()

    def set_ranges(self, ranges, active=0):
        """Show several download sections; ``active`` is the draggable one."""
        cleaned = sorted((float(s), float(e)) for s, e in ranges if float(e) > float(s))
        if not cleaned:
            self.extra_ranges = []
            if self.duration > 0:
                self.set_duration(self.duration, start=0.0, end=0.0)
            else:
                self.start = self.end = 0.0
            self._draw()
            return
        active = max(0, min(int(active), len(cleaned) - 1))
        head = cleaned.pop(active)
        self.extra_ranges = cleaned
        if self.duration > 0:
            self.set_duration(self.duration, start=head[0], end=head[1])
        else:
            self.start, self.end = head
        self._draw()

    def get_ranges(self):
        out = list(self.extra_ranges)
        if self.end > self.start:
            out.append((self.start, self.end))
        return sorted(out)

    def _extra_band_at(self, x):
        if self.duration <= 0:
            return None
        for index, (start, end) in enumerate(self.extra_ranges):
            if self._x_for(start) - 4 <= x <= self._x_for(end) + 4:
                return index
        return None

    @property
    def left(self):
        return 16

    @property
    def right(self):
        return int(self.canvas.cget("width")) - 16

    @property
    def min_range(self):
        return max(0.1, self.duration * 0.002) if self.duration > 0 else 0.1

    def set_duration(self, duration, start=None, end=None):
        self.duration = max(0.0, float(duration or 0))
        if self.duration <= 0:
            self.start = self.end = self.position = 0.0
            self._draw()
            return
        requested_start = self._coerce(start, 0.0)
        requested_end = self._coerce(end, self.duration)
        self.start = min(requested_start, max(0.0, self.duration - self.min_range))
        self.end = min(self.duration, max(self.start + self.min_range, requested_end))
        self.position = min(self.position, self.duration)
        self._draw()

    def set_position(self, seconds):
        if self.duration <= 0:
            return
        self.position = self._coerce(seconds, self.position)
        self._draw()

    def set_range(self, start, end):
        if self.duration <= 0:
            return
        self.start = self._coerce(start, self.start)
        self.end = self._coerce(end, self.end)
        if self.end < self.start + self.min_range:
            self.end = min(self.duration, self.start + self.min_range)
        self.start = min(self.start, max(0.0, self.end - self.min_range))
        self._draw()

    def _coerce(self, value, fallback):
        try:
            return min(self.duration, max(0.0, float(value)))
        except (TypeError, ValueError):
            return fallback

    def _x_for(self, seconds):
        if self.duration <= 0:
            return self.left
        fraction = min(1.0, max(0.0, seconds / self.duration))
        return self.left + fraction * (self.right - self.left)

    def _seconds_for(self, x):
        if self.right <= self.left:
            return 0.0
        fraction = (x - self.left) / (self.right - self.left)
        return min(self.duration, max(0.0, fraction * self.duration))

    def _target_at(self, x):
        hit_radius = 28
        for target, seconds in (
            ("start", self.start),
            ("end", self.end),
            ("position", self.position),
        ):
            if abs(self._x_for(seconds) - x) <= hit_radius:
                return target
        return "position"

    def _on_press(self, event):
        if self.duration <= 0:
            return
        self._press_x = event.x
        self._moved = False
        self.drag_target = self._target_at(event.x)
        if self.drag_target in (None, "position"):
            band = self._extra_band_at(event.x)
            if band is not None and self.on_extra_pick:
                self.drag_target = None
                self.on_extra_pick(band)
                return
        self._apply_drag(event.x)

    def _on_drag(self, event):
        if self.drag_target:
            if self._press_x is not None and abs(event.x - self._press_x) > 3:
                self._moved = True
            self._apply_drag(event.x)

    def _on_release(self, event):
        if self.drag_target == "position" and not self._moved and self.on_toggle:
            self.on_toggle()
        elif self.drag_target == "position":
            self.on_position(self.position)
        elif self.drag_target in ("start", "end"):
            self.on_range(self.start, self.end)
        self.drag_target = None
        self._press_x = None

    def _on_double(self, event):
        if self.duration <= 0 or not self.on_clear:
            return
        if self._x_for(self.start) <= event.x <= self._x_for(self.end):
            self.on_clear()

    def _on_hover(self, event):
        if self.duration <= 0:
            self.canvas.configure(cursor="arrow")
            return
        target = self._target_at(event.x)
        self.canvas.configure(cursor="hand2" if target in ("start", "end") else "arrow")

    def _apply_drag(self, x):
        seconds = self._seconds_for(x)
        if self.drag_target == "start":
            self.start = min(seconds, self.end - self.min_range)
            self.start = max(0.0, self.start)
            self.on_range(self.start, self.end)
        elif self.drag_target == "end":
            self.end = max(seconds, self.start + self.min_range)
            self.end = min(self.duration, self.end)
            self.on_range(self.start, self.end)
        elif self.drag_target == "position":
            self.position = seconds
            self.on_position(self.position)
        self._draw()

    def _draw(self):
        canvas = self.canvas
        canvas.delete("all")
        y = 34
        canvas.create_text(
            self.left, 12, anchor="w", text=format_preview_time(self.position),
            fill="#1D1D1F", font=("Helvetica", 10, "bold"),
        )
        canvas.create_text(
            self.right, 12, anchor="e", text=format_preview_time(self.duration),
            fill="#86868B", font=("Helvetica", 10),
        )
        canvas.create_line(
            self.left, y, self.right, y, fill="#D9D9DE", width=8,
            capstyle="round",
        )
        if self.duration > 0:
            x_start = self._x_for(self.start)
            x_end = self._x_for(self.end)
            for band_start, band_end in self.extra_ranges:
                canvas.create_line(
                    self._x_for(band_start), y, self._x_for(band_end), y,
                    fill="#9CC3FF", width=8, capstyle="round",
                )
            canvas.create_line(
                x_start, y, x_end, y, fill="#007AFF", width=8, capstyle="round",
            )
            x_pos = self._x_for(self.position)
            canvas.create_oval(
                x_pos - 9, y - 9, x_pos + 9, y + 9,
                fill="#34C759", outline="#248A3D", width=2,
            )
            if self.playing:
                canvas.create_rectangle(
                    x_pos - 4, y - 5, x_pos - 1, y + 5, fill="#FFFFFF", outline="",
                )
                canvas.create_rectangle(
                    x_pos + 1, y - 5, x_pos + 4, y + 5, fill="#FFFFFF", outline="",
                )
            else:
                canvas.create_polygon(
                    x_pos - 3, y - 5,
                    x_pos - 3, y + 5,
                    x_pos + 5, y,
                    fill="#FFFFFF", outline="",
                )
            # Handles last so their labels stay readable over the playhead.
            for x, label in ((x_start, "起"), (x_end, "终")):
                canvas.create_oval(
                    x - 12, y - 12, x + 12, y + 12,
                    fill="#FFFFFF", outline="#007AFF", width=3,
                )
                canvas.create_text(
                    x, y, text=label, fill="#1D1D1F",
                    font=("Helvetica", 11, "bold"),
                )


_SRT_TO_ASS = None
_ASS_COLOR_MAP = None
_ASS_BOX_COLOR_MAP = None


def ass_module():
    """Import the burner module that owns the ASS metrics and colour names."""
    global _SRT_TO_ASS
    if _SRT_TO_ASS is None:
        path = os.path.join(os.path.dirname(CURRENT_DIR), "hardsubber", "srt_to_ass.py")
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("autosub_srt_to_ass", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except Exception:
            module = False
        _SRT_TO_ASS = module
    return _SRT_TO_ASS or None


def ass_color_map():
    """Colour names accepted by the burner, mapped to ASS &HBBGGRR literals."""
    global _ASS_COLOR_MAP
    if _ASS_COLOR_MAP is None:
        module = ass_module()
        _ASS_COLOR_MAP = dict(module.TkinterConfig().color_map) if module else {}
    return _ASS_COLOR_MAP


def ass_color_to_rgb(value):
    """Resolve a colour name or ASS literal to an (r, g, b) tuple for Tk."""
    raw = str(ass_color_map().get(str(value).strip(), value)).strip()
    digits = raw.replace("&H", "").replace("&", "")
    if len(digits) == 8:
        digits = digits[2:]
    try:
        if len(digits) != 6:
            raise ValueError(digits)
        blue, green, red = (int(digits[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return (255, 255, 255)
    return (red, green, blue)


def ass_box_color_map():
    """Names accepted for the subtitle background box, as ASS &HBBGGRR bodies."""
    global _ASS_BOX_COLOR_MAP
    if _ASS_BOX_COLOR_MAP is None:
        module = ass_module()
        _ASS_BOX_COLOR_MAP = dict(module.TkinterConfig().box_color_map) if module else {}
    return _ASS_BOX_COLOR_MAP


def ass_box_color_to_rgb(value):
    """Resolve a box colour name or ASS literal to an (r, g, b) tuple."""
    raw = str(ass_box_color_map().get(str(value).strip(), value)).strip()
    digits = raw.replace("&H", "").replace("&", "")
    try:
        if len(digits) != 6:
            raise ValueError(digits)
        blue, green, red = (int(digits[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return (0x10, 0x10, 0x10)
    return (red, green, blue)


def mix_colors(base, overlay, weight):
    """Blend overlay over base; weight 1.0 returns the overlay unchanged."""
    weight = min(max(float(weight), 0.0), 1.0)
    return tuple(
        int(round(bottom + (top - bottom) * weight))
        for bottom, top in zip(base, overlay)
    )


def rgb_to_hex(color):
    return "#%02X%02X%02X" % tuple(int(min(max(c, 0), 255)) for c in color)


def preview_border_rgb(value):
    """(r, g, b) for a box border colour, or None when no border is selected."""
    raw = str(value or "").strip()
    if not raw or raw.lower() in ("none", "null", "无"):
        return None
    return ass_box_color_to_rgb(raw)


def preview_border_width(height):
    """Border ring thickness in preview pixels, scaled from the 1080p design."""
    return max(2, int(round(float(height) * 3.0 / 1080.0)))


def subtitle_preview_plan(width, height, options):
    """Return the subtitle lines and background box for a width x height frame.

    Mirrors generate_ass(): sizes are scaled from the 1080p design height, the
    block is anchored to the edge named by sub_position with sub_bottom as the
    offset from that edge, and the box is sized from the burner's own
    visual-length estimate rather than from Tk font metrics.
    Returns None when the burner module cannot be imported.
    """
    module = ass_module()
    if module is None:
        return None

    config = module.TkinterConfig()
    config.mode = str(options.get("mode") or config.mode)
    config.main_lang = str(options.get("main_lang") or config.main_lang)
    for key in ("cn_font", "en_font", "cn_size", "en_size", "note_font", "note_size"):
        value = str(options.get(key) or "").strip()
        if value:
            setattr(config, key, value)

    # Resolve sizes at the 1080p design resolution, then scale down. Resolving
    # at preview size directly would trip get_metrics' 14px readability floor
    # and hide every font-size change below it.
    config.width, config.height = 1920, 1080
    scale = float(height) / 1080.0
    sizes = {
        lang: max(int(round(config.get_metrics(lang)[0] * scale)), 6)
        for lang in ("cn", "en")
    }
    fonts = {"cn": config.cn_font, "en": config.en_font}
    colors = {"cn": options.get("cn_color"), "en": options.get("en_color")}
    samples = {"cn": PREVIEW_SAMPLE_CN, "en": PREVIEW_SAMPLE_EN}

    if config.mode == "cn":
        order = ["cn"]
    elif config.mode == "en":
        order = ["en"]
    elif config.main_lang == "en":
        order = ["en", "cn"]
    else:
        order = ["cn", "en"]

    tracks = [(samples[key], max(sizes[key], 1), fonts[key], colors[key]) for key in order]
    bands = [int(size * 1.35) for _, size, _, _ in tracks]
    try:
        sub_bottom = float(options.get("sub_bottom", 3.5))
    except (TypeError, ValueError):
        sub_bottom = 3.5
    sub_bottom = min(25.0, max(0.0, sub_bottom))
    position = normalize_sub_position(options.get("sub_position"))
    edge_offset = int(height * sub_bottom / 100.0)
    block_h = sum(bands)
    if position == "top":
        block_top = edge_offset
    elif position == "middle":
        block_top = int((height - block_h) / 2.0)
    else:
        block_top = height - edge_offset - block_h
    types = {key: module.subtitle_type_flags(options.get(f"{key}_type")) for key in ("cn", "en")}

    lines = []
    top = block_top
    for key, (text, size, font, color), band in zip(order, tracks, bands):
        flags = types[key]
        lines.append({
            "text": text,
            "font": font,
            "size": size,
            "color": ass_color_to_rgb(color),
            "center_y": top + band / 2.0,
            "bold": bool(flags["bold"]),
            "italic": bool(flags["italic"]),
            "outline": int(flags["outline"]),
            "outline_color": ass_color_to_rgb(options.get(f"{key}_outline_color") or "Black"),
        })
        top += band

    widest = max(
        (module.get_visual_length(text) * size for text, size, _, _ in tracks),
        default=0,
    )
    box = None
    if options.get("bg_box", True):
        box_width = min(widest + sizes["cn"] * 1.0, width * 0.98)
        box_height = sum(bands) + sizes["cn"] * 0.4
        if position == "top":
            box_top = block_top - sizes["cn"] * 0.30
            box_bottom = box_top + box_height
        elif position == "middle":
            box_top = block_top - sizes["cn"] * 0.20
            box_bottom = box_top + box_height
        else:
            baseline_y = block_top + sum(bands)
            box_top = baseline_y - box_height
            box_bottom = baseline_y + sizes["cn"] * 0.30
        box = (
            int(width / 2 - box_width / 2),
            int(box_top),
            int(width / 2 + box_width / 2),
            int(box_bottom),
        )

    try:
        opacity = float(options.get("bg_opacity", 81))
    except (TypeError, ValueError):
        opacity = 81.0

    # Glossary note band, mirroring _write_note_events(): anchored below the
    # platform chrome, or above the bottom edge when the subtitles sit at the
    # top. Single lane, boxed only when the box is enabled.
    note = None
    note_box = None
    if options.get("note_on"):
        note_flags = module.subtitle_type_flags(
            options.get("note_type"), module.DEFAULT_NOTE_TYPE
        )
        try:
            note_size_cfg = int(str(config.note_size).strip())
        except (TypeError, ValueError):
            note_size_cfg = None
        note_size_1080 = note_size_cfg or max(16, int(config.get_metrics("cn")[0] * 0.52))
        note_size = max(int(round(note_size_1080 * scale)), 6)
        try:
            note_top = float(options.get("note_top", 12))
        except (TypeError, ValueError):
            note_top = 12.0
        note_top = min(40.0, max(0.0, note_top))
        band = note_size * 1.35
        note = {
            "text": PREVIEW_SAMPLE_NOTE,
            "font": config.note_font or config.cn_font,
            "size": note_size,
            "color": ass_color_to_rgb(options.get("note_color") or "White"),
            "outline_color": ass_color_to_rgb(options.get("note_outline_color") or "Black"),
            "center_y": (
                height * note_top / 100.0 + band / 2.0
                if position != "top"
                else height - height * note_top / 100.0 - band / 2.0
            ),
            "bold": bool(note_flags["bold"]),
            "italic": bool(note_flags["italic"]),
            "outline": int(note_flags["outline"]),
        }
        if options.get("note_box"):
            note_width = module.get_visual_length(note["text"]) * note_size + note_size * 1.4
            note_height = band + note_size * 0.7
            note_box = (
                int(width / 2 - note_width / 2),
                int(note["center_y"] - note_height / 2),
                int(width / 2 + note_width / 2),
                int(note["center_y"] + note_height / 2),
            )

    try:
        note_opacity = float(options.get("note_box_opacity", 62))
    except (TypeError, ValueError):
        note_opacity = 62.0

    return {
        "center_x": width / 2.0,
        "box": box,
        "box_opacity": min(max(opacity, 0.0), 100.0) / 100.0,
        "box_color": ass_box_color_to_rgb(options.get("bg_color") or "Black"),
        "box_border": preview_border_rgb(options.get("sub_border_color")),
        "lines": lines,
        "note": note,
        "note_box": note_box,
        "note_box_opacity": min(max(note_opacity, 0.0), 100.0) / 100.0,
        "note_box_color": ass_box_color_to_rgb(options.get("note_box_color") or "Black"),
        "note_box_border": preview_border_rgb(options.get("note_border_color")),
        "border_width": preview_border_width(height),
    }


class AutoSubGUI:
    ui_mode = "classic"
    input_var: tk.StringVar
    output_dir_var: tk.StringVar
    layout_var: tk.StringVar
    main_lang_var: tk.StringVar
    cn_font_var: tk.StringVar
    jp_font_var: tk.StringVar
    en_font_var: tk.StringVar
    cn_size_var: tk.StringVar
    jp_size_var: tk.StringVar
    en_size_var: tk.StringVar
    cn_color_var: tk.StringVar
    en_color_var: tk.StringVar
    bg_opacity_var: tk.DoubleVar
    bili_enabled_var: tk.BooleanVar
    bili_tid_var: tk.StringVar
    bili_tags_var: tk.StringVar
    bili_season_var: tk.StringVar
    wechat_enabled_var: tk.BooleanVar
    wechat_public_var: tk.BooleanVar
    transcription_enabled_var: tk.BooleanVar
    translation_enabled_var: tk.BooleanVar
    burn_enabled_var: tk.BooleanVar
    upload_enabled_var: tk.BooleanVar

    WORKFLOW_STAGE_RANGES = {
        "download": (0.0, 0.10),
        "transcription": (0.10, 0.45),
        "translation": (0.45, 0.80),
        "burn": (0.80, 0.95),
    }
    PROGRESS_STAGE_MARKERS = {
        "download": ("🎬 Downloading",),
        "transcription": ("🎙️ Transcribing",),
        "translation": ("🌍 Smart-translating",),
        "burn": ("🔥 Burning subtitles",),
    }

    def __init__(self, root):
        self.root = root
        self.root.title("AutoSub Pro - 自动视频字幕生成工具")
        self.root.geometry("1720x900")
        ctk.set_appearance_mode("light")
        ctk.set_default_color_theme("blue")

        # Set Window Icon
        icon_name = "autosub_gui_neon.png" if sys.platform == "darwin" else "autosub.ico"
        icon_path = os.path.join(CURRENT_DIR, icon_name)
        if os.path.exists(icon_path):
            try:
                if sys.platform == "darwin":
                    self.icon_img = tk.PhotoImage(file=icon_path)
                    self.root.tk.call('wm', 'iconphoto', self.root._w, '-default', self.icon_img)
                else:
                    self.root.iconbitmap(icon_path)
            except: pass

        self.ui_font = ("PingFang SC", 13) if sys.platform == "darwin" else ("Microsoft YaHei", 11)
        self.log_font = ("Menlo", 12) if sys.platform == "darwin" else ("Consolas", 11)
        self._configure_theme()

        # Vendor Map to LLMProvider Enum values
        self.vendor_map = {
            "Google Vertex AI": "vertex",
            "Google Gemini": "gemini",
            "OpenAI": "openai",
            "DeepSeek": "deepseek",
            "Silicon Flow": "siliconflow",
            "Zhipu (GLM)": "zhipu",
            "Moonshot (Kimi)": "moonshot",
            "Alibaba (Bailian)": "dashscope",
            "MiniMax": "minimax"
        }
        self.vendor_map["自定义 (OpenAI 兼容)"] = "custom"

        # Vendor Env Keys Mapping
        self.vendor_env_keys = {
            "Google Vertex AI": "VERTEX_SA_KEY_PATH",
            "Google Gemini": "GEMINI_API_KEY",
            "OpenAI": "OPENAI_API_KEY",
            "DeepSeek": "DEEPSEEK_API_KEY",
            "Silicon Flow": "SILICONFLOW_API_KEY",
            "Zhipu (GLM)": "ZHIPUAI_API_KEY",
            "Moonshot (Kimi)": "MOONSHOT_API_KEY",
            "Alibaba (Bailian)": "DASHSCOPE_API_KEY",
            "MiniMax": "MINIMAX_API_KEY"
        }
        self.vendor_env_keys["自定义 (OpenAI 兼容)"] = "CUSTOM_API_KEY"

        self.settings = self.load_settings()
        self.studio_theme = normalize_studio_theme(
            self.settings.get("studio_theme", "light")
        )
        self.style_preview_width = PREVIEW_WIDTH
        self.style_preview_height = PREVIEW_HEIGHT
        self.vendor_default_models = self.settings.get("vendor_default_models", {})
        self.key_editor_vendor = self.settings.get(
            "llm_vendor", self.settings.get("vendor", "Google Vertex AI")
        )
        self.key_editor_env_key = self.vendor_env_keys.get(self.key_editor_vendor, "VERTEX_SA_KEY_PATH")
        self.current_processes = []
        self._process_lock = threading.Lock()
        self._upload_abort = threading.Event()
        self.last_was_progress = False
        self.is_paused = False
        self.task_history = []
        # Workdir of the run that just finished in this session. Resuming is
        # limited to it or to a row the user explicitly picked in History.
        self.last_run_workdir = None
        self.progress_stage = None
        self.progress_stage_start = 0.0
        self.progress_stage_end = 1.0
        self.preview_source = None
        self.preview_direct_url = None
        self.preview_duration = 0.0
        self.preview_generation = 0
        self.preview_frame_after = None
        self.preview_photo = None
        self.preview_player_proc = None
        self.preview_playing = False
        self.preview_browser = None
        self.preview_pw = None
        self.preview_play_timer = None
        self.preview_play_base = 0.0
        self.preview_play_started = 0.0
        self._player_proc = None
        self._audio_proc = None
        self._audio_restart_after = None
        self._player_frames = deque()
        try:
            init_vol = max(0.0, min(100.0, float(self.settings.get("preview_volume", 80))))
        except (TypeError, ValueError):
            init_vol = 80.0
        self.preview_volume_var = tk.DoubleVar(value=init_vol)
        self.preview_muted_var = tk.BooleanVar(
            value=bool(self.settings.get("preview_muted", False))
        )
        self._player_displayed = 0
        self._player_eof = True
        self._player_fps = 12
        self._player_restart_after = None
        self._preview_frame_busy = False
        self.preview_view_height = VIDEO_PREVIEW_HEIGHT
        self._preview_load_after = None

        self.setup_ui()
        self.restore_pending_input()
        self._fit_window_to_content()

        if sys.platform == "darwin":
            self.root.update_idletasks()
            self.root.lift()
            self.root.focus_force()

        # Initial async load
        self.root.after(1000, lambda: self.on_vendor_change(None))

    def _fit_window_to_content(self):
        """Size the window so its bottom edge closes on the task tab's last
        control instead of leaving a dead band under the cards."""
        self.root.update_idletasks()
        self.root.minsize(1200, 560)
        self._align_preview_timeline()
        self.root.update_idletasks()
        content = 12 + self.output_tab_wrap.winfo_height()
        # The scrollable body's own height is its content height; the canvas
        # is the real viewport whose chrome offset we need.
        available = self.tab1_body._parent_canvas.winfo_height()
        if available <= 1:
            return
        chrome = self.root.winfo_height() - available
        height = int(chrome + content + 4)
        width = self.root.winfo_width()
        self.root.geometry(f"{width}x{height}")

    def _align_preview_timeline(self):
        """Size the preview frame so the preview card's bottom border closes
        on the video-processing card's bottom border in the left column."""
        content = getattr(self, "video_processing_content", None)
        if content is None:
            return
        left_card = content.master
        right_card = self.preview_image_label.master.master
        delta = (
            left_card.winfo_rooty() + left_card.winfo_height()
        ) - (right_card.winfo_rooty() + right_card.winfo_height())
        new_height = int(self.preview_view_height + delta)
        if 200 <= new_height <= 460 and new_height != self.preview_view_height:
            self.preview_view_height = new_height
            self.preview_image_label.configure(height=new_height)
            self._preview_base_image = None
            self._refresh_preview_overlay()

    def _build_video_preview_section(self, parent, row=1, column=0, rowspan=1, sticky="new"):
        section = self._section_frame(parent, "视频预览", content_pady=(28, 6))
        section.master.grid(
            row=row,
            column=column,
            rowspan=rowspan,
            sticky=sticky,
            pady=(0, 8),
        )
        section.grid_columnconfigure(0, minsize=VIDEO_PREVIEW_WIDTH)

        self.preview_image_label = ctk.CTkLabel(
            section,
            text="",
            width=VIDEO_PREVIEW_WIDTH,
            height=VIDEO_PREVIEW_HEIGHT,
            corner_radius=8,
            fg_color="#14161C",
        )
        self.preview_image_label.grid(row=0, column=0, sticky="ew", pady=(0, 4))

        self.preview_status_var = tk.StringVar(value="")
        self.preview_status_var.trace_add(
            "write", lambda *_a: self._refresh_preview_overlay()
        )
        self._preview_base_image = None
        self.preview_image_label.bind("<Button-1>", self._on_preview_image_click)
        self.preview_image_label.bind("<Motion>", self._on_preview_image_motion)

        self.preview_position_var = tk.StringVar(value="00:00:00")
        self.preview_duration_var = tk.StringVar(value="00:00:00")
        self.video_range = VideoRangeSelector(
            section,
            on_position=self._on_preview_position,
            on_range=self._on_preview_range,
            on_toggle=self.toggle_preview_play,
            on_clear=self.clear_preview_range,
            on_extra_pick=self._on_timeline_extra_pick,
        )
        self.video_range.canvas.grid(row=1, column=0, sticky="ew")

        vol_bar = ctk.CTkFrame(section, fg_color="transparent")
        vol_bar.grid(row=2, column=0, sticky="e", pady=(4, 0))
        self.preview_mute_btn = self._button(
            vol_bar, "声音", self._toggle_preview_mute, width=48, height=24
        )
        self.preview_mute_btn.pack(side="left", padx=(0, 6))
        self.preview_volume_slider = ctk.CTkSlider(
            vol_bar,
            from_=0,
            to=100,
            width=90,
            variable=self.preview_volume_var,
            command=self._on_preview_volume_change,
        )
        self.preview_volume_slider.pack(side="left")
        self.preview_volume_label = ctk.CTkLabel(
            vol_bar, text="80%", width=36, anchor="e", text_color="#86868B"
        )
        self.preview_volume_label.pack(side="left", padx=(4, 0))
        self._sync_preview_volume_ui()

        self.input_var.trace_add("write", self._queue_preview_load)
        # Programmatic restores (startup pending input) must not trigger a
        # network/browser preview load; wait for real user interaction.
        self.input_entry.bind(
            "<FocusIn>",
            lambda _event: setattr(self, "_input_interacted", True),
            add="+",
        )

    def _set_play_state(self, playing):
        self.preview_playing = bool(playing)
        self.video_range.set_playing(self.preview_playing)
        self._refresh_preview_overlay()

    def _on_preview_image_click(self, event):
        self.toggle_preview_play()

    def _on_preview_image_motion(self, event):
        self.preview_image_label.configure(cursor="hand2")

    def _status_font(self):
        font = getattr(self, "_preview_status_font", None)
        if font is not None:
            return font
        candidates = [
            self._font_file_path("PingFang SC"),
            self._font_file_path("Hiragino Sans GB"),
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "C:/Windows/Fonts/msyh.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        ]
        for path in candidates:
            if not path or not os.path.exists(path):
                continue
            try:
                font = ImageFont.truetype(path, 13)
                break
            except Exception:
                continue
        if font is None:
            font = ImageFont.load_default()
        self._preview_status_font = font
        return font

    def _refresh_preview_overlay(self):
        """Composite the play/pause disc and status text onto the frame."""
        size = (VIDEO_PREVIEW_WIDTH, int(self.preview_view_height))
        base = self._preview_base_image
        has_video = bool(
            base is not None
            or getattr(self, "_preview_raw_image", None) is not None
            or self.preview_source
        )
        if base is None or base.size != size:
            base = Image.new("RGB", size, (20, 22, 28))
        frame = base.convert("RGBA")
        overlay = Image.new("RGBA", frame.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        if has_video:
            cx, cy = frame.width // 2, frame.height // 2
            draw.ellipse([cx - 25, cy - 24, cx + 31, cy + 32], fill=(0, 0, 0, 110))
            draw.ellipse([cx - 28, cy - 28, cx + 28, cy + 28], fill=(142, 142, 147, 255))
            if self.preview_playing:
                draw.rectangle([cx - 9, cy - 11, cx - 3, cy + 11], fill=(255, 255, 255, 255))
                draw.rectangle([cx + 3, cy - 11, cx + 9, cy + 11], fill=(255, 255, 255, 255))
            else:
                draw.polygon(
                    [(cx - 8, cy - 12), (cx - 8, cy + 12), (cx + 14, cy)],
                    fill=(255, 255, 255, 255),
                )
        status = self.preview_status_var.get()
        if status:
            draw.text(
                (12, 10), status, font=self._status_font(), fill=(232, 232, 237, 255)
            )
        composed = Image.alpha_composite(frame, overlay).convert("RGB")
        self.preview_photo = ctk.CTkImage(
            light_image=composed, dark_image=composed, size=size
        )
        self.preview_image_label.configure(image=self.preview_photo, text="")

    def _reset_preview_to_black(self):
        self._stop_preview_player()
        self.preview_generation += 1
        self.preview_source = ""
        self.preview_direct_url = None
        self.preview_duration = 0.0
        self._preview_base_image = None
        self._preview_raw_image = None
        self._preview_frame_busy = False
        self.video_range.set_duration(0.0)
        self.preview_position_var.set("00:00:00")
        self.preview_duration_var.set("00:00:00")
        self.preview_status_var.set("")
        self._refresh_preview_overlay()

    def _queue_preview_load(self, *_args):
        after_id = getattr(self, "_preview_load_after", None)
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
            self._preview_load_after = None
        if not self.input_var.get().strip():
            self._reset_preview_to_black()
            return
        self._preview_load_after = self.root.after(800, self._auto_load_preview)

    def _load_startup_preview(self):
        self._preview_load_after = None
        try:
            if not self.root.winfo_exists():
                return
        except tk.TclError:
            return
        value = self.input_var.get().strip()
        if not value:
            self._reset_preview_to_black()
            return
        if value != self.preview_source:
            self.load_video_preview()

    def _auto_load_preview(self):
        self._preview_load_after = None
        try:
            if not self.root.winfo_exists():
                return
        except tk.TclError:
            return
        if not getattr(self, "_input_interacted", False):
            return
        value = self.input_var.get().strip()
        if not value:
            self._reset_preview_to_black()
            return
        if value == self.preview_source:
            return
        self.load_video_preview()

    def load_settings(self):
        # Default fallback values
        defaults = {
            "input": "", "cookies": "chrome", "output_dir": "",
            "download_start": "", "download_end": "",
            "llm_vendor": "Alibaba (Bailian)",
            "llm_model": DEFAULTS.get("llm_model", "glm-5.2"),
            "api_key": "", "model": "large-v2", "style": "auto",
            "custom_base_url": "",
            "trans_mode": "balanced", "quick": False, "remove_ads": False,
            "remove_sensitive": False, "sensitive_level": "strict",
            "ad_detector": "auto", "ad_cut_mode": "auto", "quality": "high",
            "notes_level": NOTES_LEVEL_DEFAULT, "note_top": NOTE_TOP_DEFAULT,
            "cookies_path": "",
            "cn_outline_color": "Black", "en_outline_color": "Black",
            "note_color": "White", "note_outline_color": "Black",
            "note_box_color": "Black", "note_box_opacity": 62,
            "layout": "bilingual", "main_lang": "cn",
            "cn_font": "STKaiti", "en_font": "Calibri",
            "jp_font": "Hiragino Maru Gothic ProN", "jp_size": "36",
            "jp_type": "bold", "jp_color": "White", "jp_outline_color": "Black",
            "cn_size": "60", "en_size": "36",
            "cn_color": "Gold", "en_color": "White",
            "bg_box": True,
            "bg_opacity": 81,
            "sub_position": "bottom",
            "char_pop_mode": "off",
            "char_pop_fade": 120,
            "sync_gdrive": "18iAFFSuHQmZlxVN0dri1Gbje9SmpS96f", "gdrive_enabled": True,
            "force_upload": False,
            "force_bili": False,
            "force_wechat": False,
            "force_xhs": False,
            "transcription_enabled": True,
            "translation_enabled": True,
            "burn_enabled": True,
            "upload_enabled": True,
            "ui_mode": "classic",
            "studio_theme": "light",
            "preview_volume": 80,
            "preview_muted": False,
        }

        # Try loading from existing settings
        for fpath in [DEFAULTS_FILE, SETTINGS_FILE]:
            if os.path.exists(fpath):
                try:
                    with open(fpath, "r", encoding="utf-8") as fs:
                        data = json.load(fs)
                        # [COMPATIBILITY] Handle key mapping differences
                        if "remote_id" in data: data["sync_gdrive"] = data["remote_id"]
                        if "gdrive_sync" in data: data["gdrive_enabled"] = data["gdrive_sync"]
                        # Skip empty cookies settings to preserve the 'chrome' default
                        if "cookies" in data and not data["cookies"]:
                            del data["cookies"]
                        defaults.update(data)
                except: pass
        return defaults

    def setup_ui(self):
        # Font dropdowns show localized labels; these maps translate the picked
        # label back to the canonical family the burner and Tk expect.
        self.font_family_maps = {}
        self.shell = ctk.CTkFrame(self.root, corner_radius=0, fg_color="#F5F5F7")
        self.shell.pack(fill="both", expand=True)

        self.main_area = ctk.CTkFrame(self.shell, corner_radius=0, fg_color="#F5F5F7")
        self.main_area.pack(fill="both", expand=True)

        self.header = ctk.CTkFrame(self.main_area, height=76, corner_radius=0, fg_color="#FFFFFF")
        self.header.pack(side="top", fill="x")
        self.header.pack_propagate(False)
        self._build_header()
        ctk.CTkFrame(self.main_area, height=1, corner_radius=0, fg_color="#E5E5EA").pack(fill="x")

        self.body = ctk.CTkFrame(self.main_area, corner_radius=0, fg_color="#F5F5F7")
        self.body.pack(fill="both", expand=True, padx=18, pady=(16, 10))

        self.notebook = ctk.CTkTabview(
            self.body,
            corner_radius=10,
            border_width=1,
            border_color="#D9D9DE",
            fg_color="#FFFFFF",
            segmented_button_fg_color="#E9E9EB",
            segmented_button_selected_color="#D6E4FF",
            segmented_button_selected_hover_color="#C7D9FF",
            segmented_button_unselected_color="#FFFFFF",
            segmented_button_unselected_hover_color="#F2F2F7",
            segmented_button_font=(self.ui_font[0], 14, "bold"),
            text_color="#1D1D1F",
            anchor="w",
        )
        self.notebook.pack(fill="both", expand=True)

        self.notebook.add("任务")
        self.notebook.add("样式")
        self.notebook.add("输出")
        self.notebook.add("模型")
        self.notebook.add("日志")
        self.notebook.add("历史")
        self.tab1 = self.notebook.tab("任务")
        self.model_tab = self.notebook.tab("模型")
        self.style_tab = self.notebook.tab("样式")
        self.tab2 = self.notebook.tab("输出")
        self.tab3 = self.notebook.tab("日志")
        self.tab4 = self.notebook.tab("历史")
        self.notebook.set("任务")

        self.model_tab_body = ctk.CTkScrollableFrame(
            self.model_tab,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_button_color="#C7C7CC",
            scrollbar_button_hover_color="#AEAEB2",
        )
        self.model_tab_body.pack(fill="both", expand=True)
        ctk.CTkFrame(self.model_tab_body, height=12, corner_radius=0, fg_color="transparent").pack(fill="x")
        self.model_tab_wrap = ctk.CTkFrame(self.model_tab_body, fg_color="transparent")
        self.model_tab_wrap.pack(anchor="w")

        self.style_tab_body = ctk.CTkScrollableFrame(
            self.style_tab,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_button_color="#C7C7CC",
            scrollbar_button_hover_color="#AEAEB2",
        )
        self.style_tab_body.pack(fill="both", expand=True)
        ctk.CTkFrame(self.style_tab_body, height=12, corner_radius=0, fg_color="transparent").pack(fill="x")
        self.style_tab_wrap = ctk.CTkFrame(self.style_tab_body, fg_color="transparent")
        self.style_tab_wrap.pack(anchor="w")

        # Four sections plus the style preview are taller than the minimum
        # window, so this tab scrolls instead of clipping the last section.
        self.tab2_body = ctk.CTkScrollableFrame(
            self.tab2,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_button_color="#C7C7CC",
            scrollbar_button_hover_color="#AEAEB2",
        )
        self.tab2_body.pack(fill="both", expand=True)
        # Room for section legends that straddle the first card's top border.
        ctk.CTkFrame(self.tab2_body, height=12, corner_radius=0, fg_color="transparent").pack(fill="x")

        # The task tab now carries four sections; at the minimum window height
        # the last one would otherwise be clipped, so it scrolls like the
        # output tab does.
        self.tab1_body = ctk.CTkScrollableFrame(
            self.tab1,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_button_color="#C7C7CC",
            scrollbar_button_hover_color="#AEAEB2",
        )
        self.tab1_body.pack(fill="both", expand=True)
        ctk.CTkFrame(self.tab1_body, height=12, corner_radius=0, fg_color="transparent").pack(fill="x")

        # 1. Input Section (Parent: tab1)
        # The task tab's cards live in one fixed-width column so the control
        # pairs keep a readable rhythm instead of spreading to the window edge.
        self.tab1_wrap = ctk.CTkFrame(self.tab1_body, fg_color="transparent")
        self.tab1_wrap.pack(fill="x")
        self.tab1_wrap.grid_columnconfigure(0, minsize=800, weight=1)
        self.tab1_wrap.grid_columnconfigure(1, minsize=24)
        self.tab1_wrap.grid_columnconfigure(2, minsize=VIDEO_PREVIEW_WIDTH + 30)
        # Left column stacks its cards vertically so the preview card's
        # height can align to it without grid rowspan side effects.
        left_stack = ctk.CTkFrame(self.tab1_wrap, fg_color="transparent")
        left_stack.grid(row=0, column=0, sticky="new")

        f1 = self._section_frame(self.tab1_wrap, "影片地址")
        f1 = self._section_frame(left_stack, "影片地址")
        f1.master.pack(fill="x", pady=(0, 14))
        self._form_grid(f1, action_min=112)
        # The browse buttons hug the card's right border, so the entry columns
        # take the leftover width instead of the action column.
        f1.grid_columnconfigure(3, weight=1)
        f1.grid_columnconfigure(1, weight=1)
        self.create_entry_row(f1, "视频/URL", "input_var", 0, self.browse_video)

        ctk.CTkLabel(f1, text="起止时间").grid(row=1, column=0, sticky="e", pady=FIELD_ROW_PADY)
        self.download_start_var = tk.StringVar(
            value=str(self.settings.get("download_start", "")).strip()
        )
        self.download_start_entry = self._entry(
            f1,
            textvariable=self.download_start_var,
            width=150,
            placeholder_text="00:01:30",
        )
        self.download_start_entry.grid(row=1, column=1, sticky="ew", padx=(6, 6), pady=FIELD_ROW_PADY)
        ctk.CTkLabel(f1, text="至", text_color="#86868B").grid(
            row=1, column=2, sticky="e", padx=(6, 6), pady=FIELD_ROW_PADY
        )
        self.download_end_var = tk.StringVar(
            value=str(self.settings.get("download_end", "")).strip()
        )
        self.download_end_entry = self._entry(
            f1,
            textvariable=self.download_end_var,
            width=150,
            placeholder_text="00:03:00",
        )
        self.download_end_entry.grid(row=1, column=3, sticky="ew", padx=(6, 6), pady=FIELD_ROW_PADY)
        self.download_start_var.trace_add("write", self._sync_preview_range_from_inputs)
        self.download_end_var.trace_add("write", self._sync_preview_range_from_inputs)

        # Cookies row: mode dropdown plus a path entry whose right edge shares
        # the anchor line of the browse buttons.
        ctk.CTkLabel(f1, text="Cookies").grid(row=2, column=0, sticky="e", pady=FIELD_ROW_PADY)
        cookies_wrap = ctk.CTkFrame(f1, fg_color="transparent")
        cookies_wrap.grid(row=2, column=1, columnspan=3, sticky="ew", padx=(6, 6), pady=FIELD_ROW_PADY)
        self.cookies_combo = self._choice_combo(
            cookies_wrap,
            "cookies",
            ["None", "chrome", "safari", "firefox", "edge", "local"],
        )
        self.cookies_combo.pack(side="left")
        self.cookies_path_var = tk.StringVar(value=str(self.settings.get("cookies_path", "")))
        self.cookies_path_entry = self._text_entry(cookies_wrap, self.cookies_path_var)
        # _text_entry returns an unmanaged wrapper; pack it so the path box
        # fills the rest of the row and ends on the action column's right edge.
        self.cookies_path_entry.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self._sync_cookies_path_state()
        self.cookies_var.trace_add("write", self._on_cookies_mode_change)

        self._build_video_preview_section(
            self.tab1_wrap,
            row=0,
            column=2,
            sticky="ne",
        )

        # 1.5 Execution Stages (Parent: tab1)
        stage_frame = self._section_frame(left_stack, "执行环节")
        stage_frame.master.pack(fill="x", pady=(0, 14))
        stage_strip = ctk.CTkFrame(stage_frame, fg_color="transparent")
        stage_strip.pack(fill="x")
        self.transcription_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("transcription_enabled", True))
        )
        self._checkbox(stage_strip, "转录", self.transcription_enabled_var).pack(side="left", padx=(0, 24))
        self.translation_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("translation_enabled", True))
        )
        self._checkbox(stage_strip, "翻译", self.translation_enabled_var).pack(side="left", padx=(0, 24))
        self.burn_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("burn_enabled", True))
        )
        self._checkbox(stage_strip, "烧制", self.burn_enabled_var).pack(side="left", padx=(0, 24))
        # Cutting stages sit between 烧制 and 上传: ticking them inserts the
        # clean-cut step before anything is uploaded.
        self.remove_ads_var = tk.BooleanVar(value=bool(self.settings.get("remove_ads", False)))
        self._checkbox(stage_strip, "剪除广告", self.remove_ads_var).pack(side="left", padx=(0, 24))
        self.remove_sensitive_var = tk.BooleanVar(value=bool(self.settings.get("remove_sensitive", False)))
        self._checkbox(stage_strip, "剪除敏感", self.remove_sensitive_var).pack(side="left", padx=(0, 24))
        self.upload_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("upload_enabled", True))
        )
        self._checkbox(stage_strip, "上传", self.upload_enabled_var).pack(side="left")

        # 2. Model configuration (Parent: model tab)
        fm = self._section_frame(self.model_tab_wrap, "模型配置")
        fm.master.grid(row=0, column=0, sticky="new", pady=(0, 36))
        self._form_grid(fm)

        ctk.CTkLabel(fm, text="模型厂商").grid(row=0, column=0, sticky="e", pady=FIELD_ROW_PADY)
        current_vendor = str(
            self.settings.get("llm_vendor", self.settings.get("vendor", ""))
        )
        vendors = list(self.vendor_map.keys())
        if current_vendor not in vendors:
            current_vendor = "Alibaba (Bailian)"

        self.vendor_var = tk.StringVar(value=current_vendor)
        self.vendor_combo = self._combo(fm, variable=self.vendor_var, values=vendors, state="readonly", width=150)
        self.vendor_combo.grid(row=0, column=1, sticky="w", padx=(6, 0), pady=FIELD_ROW_PADY)
        self.vendor_combo.bind("<<ComboboxSelected>>", self.on_vendor_change)

        ctk.CTkLabel(fm, text="选择模型").grid(row=0, column=2, sticky="e", pady=FIELD_ROW_PADY)
        self.llm_model_var = tk.StringVar(value=str(self.settings.get("llm_model", "")))
        self.llm_combo = self._combo(fm, variable=self.llm_model_var, width=150)
        self.llm_combo.grid(row=0, column=3, sticky="ew", padx=(6, 6), pady=FIELD_ROW_PADY)
        self.llm_combo.bind("<<ComboboxSelected>>", self.on_model_select)
        default_wrap = ctk.CTkFrame(fm, fg_color="transparent")
        default_wrap.grid(row=0, column=4, sticky="e", pady=FIELD_ROW_PADY)
        default_wrap.grid_columnconfigure(0, minsize=KEY_GROUP_WIDTH - 100)
        self._button(default_wrap, "设为默认", self.set_llm_model_default, width=100).grid(
            row=0, column=1, sticky="e"
        )

        self.api_key_label = ctk.CTkLabel(fm, text="API Key")
        self.api_key_label.grid(row=1, column=0, sticky="e", pady=FIELD_ROW_PADY)
        self.api_key_var = tk.StringVar()
        api_wrap = self._text_entry(fm, self.api_key_var, show="*")
        self.api_key_entry = api_wrap.entry
        api_wrap.grid(row=1, column=1, columnspan=3, sticky="ew", padx=(6, 6), pady=FIELD_ROW_PADY)
        self.api_key_entry.bind("<FocusOut>", lambda e: self.on_vendor_change(None))
        key_btns = ctk.CTkFrame(fm, fg_color="transparent")
        key_btns.grid(row=1, column=4, sticky="e", pady=FIELD_ROW_PADY)
        self._button(key_btns, "保存密钥", self.save_api_key, width=100).pack(side="left")
        self._button(key_btns, "测试连接", self.test_connection, width=100).pack(side="left", padx=(6, 0))

        ctk.CTkLabel(fm, text="转录引擎").grid(row=2, column=0, sticky="e", pady=FIELD_ROW_PADY)
        self._init_asr_state()
        asr_top = ctk.CTkFrame(fm, fg_color="transparent")
        asr_top.grid(row=2, column=1, columnspan=2, sticky="w", padx=(6, 0), pady=FIELD_ROW_PADY)
        self.classic_asr_cat_var = tk.StringVar(
            value=ASR_CATEGORY_LABELS.get(self.asr_category_var.get(), "本地模型")
        )
        self.classic_asr_seg = ctk.CTkSegmentedButton(
            asr_top,
            values=list(ASR_CATEGORY_LABELS.values()),
            variable=self.classic_asr_cat_var,
            command=self._on_classic_asr_seg_select,
            height=30,
        )
        self.classic_asr_seg.pack(side="left")

        self.multilang_var = tk.BooleanVar(value=bool(self.settings.get("multilang", False)))
        self.classic_multilang_cb = self._checkbox(
            fm, "多语言检测（混合语言视频自动分段检测）", self.multilang_var
        )
        self.classic_multilang_cb.grid(
            row=2, column=3, columnspan=2, sticky="w", padx=(16, 0), pady=FIELD_ROW_PADY
        )

        # Category-specific ASR sub-panel row
        self.classic_asr_detail = ctk.CTkFrame(fm, fg_color="transparent")
        self.classic_asr_detail.grid(row=3, column=1, columnspan=4, sticky="ew", padx=(6, 0), pady=(0, FIELD_ROW_PADY))

        self.classic_asr_panels = {}
        # 1) Local Faster-Whisper / MLX / Custom
        pnl_local = ctk.CTkFrame(self.classic_asr_detail, fg_color="transparent")
        self.whisper_combo = self._combo(
            pnl_local,
            variable=self.local_asr_model_var,
            values=self._local_model_choices(),
            width=260,
        )
        self.whisper_combo.pack(side="left")
        self._button(
            pnl_local, "添加模型...", self._open_add_local_model_dialog, width=88
        ).pack(side="left", padx=(6, 0))
        self.classic_remove_model_btn = self._button(
            pnl_local, "移除", self._remove_custom_local_model, width=54
        )
        self.classic_remove_model_btn.pack(side="left", padx=(6, 0))
        self.local_asr_status_label = ctk.CTkLabel(
            pnl_local, text="", text_color="#86868B"
        )
        self.local_asr_status_label.pack(side="left", padx=(10, 0))
        self.classic_asr_panels["local"] = pnl_local

        # 2) Cloud ASR
        pnl_cloud = ctk.CTkFrame(self.classic_asr_detail, fg_color="transparent")
        self.cloud_asr_combo = self._combo(
            pnl_cloud,
            variable=self.cloud_asr_model_var,
            values=list(CLOUD_TRANSCRIPTION_MODEL_CHOICES),
            width=210,
            state="normal",
        )
        self.cloud_asr_combo.pack(side="left")
        ctk.CTkLabel(pnl_cloud, text="Base URL").pack(side="left", padx=(10, 4))
        self._text_entry(
            pnl_cloud, self.asr_api_base_var, width=170, placeholder_text="默认 OpenAI /v1"
        ).pack(side="left")
        ctk.CTkLabel(pnl_cloud, text="Key").pack(side="left", padx=(8, 4))
        self._text_entry(
            pnl_cloud, self.asr_api_key_var, width=140, show="*", placeholder_text="留空复用 OpenAI Key"
        ).pack(side="left")
        self._button(
            pnl_cloud, "保存", self._save_asr_api_key, width=56
        ).pack(side="left", padx=(6, 0))
        self.classic_asr_panels["cloud"] = pnl_cloud

        # 3) Source Subtitles
        pnl_source = ctk.CTkFrame(self.classic_asr_detail, fg_color="transparent")
        ctk.CTkLabel(pnl_source, text="回退模型").pack(side="left")
        self.source_fallback_combo = self._combo(
            pnl_source,
            variable=self.source_fallback_model_var,
            values=self._local_model_choices(),
            width=220,
        )
        self.source_fallback_combo.pack(side="left", padx=(6, 10))
        ctk.CTkLabel(
            pnl_source,
            text="优先拉取 YouTube/X 自带字幕并用 LLM 纠错，无字幕时自动回退本地模型",
            text_color="#86868B",
        ).pack(side="left")
        self.classic_asr_panels["source"] = pnl_source

        # 4) Local Subtitle File
        pnl_srt = ctk.CTkFrame(self.classic_asr_detail, fg_color="transparent")
        self._text_entry(
            pnl_srt, self.local_subtitle_var, width=360, placeholder_text="选择 .srt / .vtt 字幕文件"
        ).pack(side="left", fill="x", expand=True)
        self._button(
            pnl_srt, "浏览...", self._browse_local_subtitle, width=68
        ).pack(side="left", padx=(6, 8))
        ctk.CTkLabel(
            pnl_srt, text="自动校验语言与布局，已翻译直接裁剪/烧制，未翻译则翻译后烧制", text_color="#86868B"
        ).pack(side="left")
        self.classic_asr_panels["local_srt"] = pnl_srt

        self._render_classic_asr_category()

        ctk.CTkLabel(fm, text="翻译策略").grid(row=4, column=0, sticky="e", pady=FIELD_ROW_PADY)
        self._choice_combo(fm, "trans_mode", ["balanced", "paraphrase"], width=150).grid(row=4, column=1, sticky="w", padx=(6, 0), pady=FIELD_ROW_PADY)
        ctk.CTkLabel(fm, text="内容语气").grid(row=4, column=2, sticky="e", pady=FIELD_ROW_PADY)
        self._choice_combo(fm, "style", ["auto", "casual", "formal", "edgy"], width=FORM_CONTROL_WIDTH).grid(row=4, column=3, sticky="w", padx=(6, 0), pady=FIELD_ROW_PADY)
        notes_wrap = ctk.CTkFrame(fm, fg_color="transparent")
        notes_wrap.grid(row=4, column=4, sticky="e", padx=(FORM_PAIR_GAP, 0), pady=FIELD_ROW_PADY)
        ctk.CTkLabel(notes_wrap, text="术语注释").pack(side="left", padx=(0, 6))
        self._choice_combo(notes_wrap, "notes_level", NOTES_LEVELS, width=150).pack(side="left")

        # Custom OpenAI-compatible endpoint fields, visible only for 自定义.
        self.custom_base_label = ctk.CTkLabel(fm, text="API Base")
        self.custom_base_label.grid(row=5, column=0, sticky="e", pady=FIELD_ROW_PADY)
        self.custom_base_url_var = tk.StringVar(
            value=str(self.settings.get("custom_base_url", "")).strip()
        )
        self.custom_base_wrap = self._text_entry(fm, self.custom_base_url_var, width=320)
        self.custom_base_wrap.grid(row=5, column=1, columnspan=3, sticky="ew", padx=(6, 6), pady=FIELD_ROW_PADY)
        self.custom_base_hint = ctk.CTkLabel(
            fm, text="OpenAI 兼容 /v1", text_color="#86868B"
        )
        self.custom_base_hint.grid(row=5, column=4, sticky="w", padx=(FORM_PAIR_GAP, 0), pady=FIELD_ROW_PADY)
        self.custom_base_url_var.trace_add("write", lambda *_a: self._sync_custom_env())
        self._sync_custom_vendor_visibility()

        # 2.5 Video processing (Parent: tab1)
        fp = self._section_frame(left_stack, "影片处理")
        self.video_processing_content = fp
        fp.master.pack(fill="x")
        self._form_grid(fp)

        ctk.CTkLabel(fp, text="压制画质").grid(row=0, column=0, sticky="e", pady=FIELD_ROW_PADY)
        self._choice_combo(fp, "quality", ["standard", "high", "lossless"], width=150).grid(row=0, column=1, sticky="w", padx=(6, 0), pady=FIELD_ROW_PADY)

        ctk.CTkLabel(fp, text="广告检测").grid(row=1, column=0, sticky="e", pady=FIELD_ROW_PADY)
        self._choice_combo(fp, "ad_detector", ["auto", "visual", "llm"], width=150).grid(row=1, column=1, sticky="w", padx=(6, 0), pady=FIELD_ROW_PADY)
        ctk.CTkLabel(fp, text="政审标准").grid(row=1, column=2, sticky="e", pady=FIELD_ROW_PADY)
        self._choice_combo(fp, "sensitive_level", ["strict", "balanced", "loose"], width=FORM_CONTROL_WIDTH).grid(row=1, column=3, sticky="w", padx=(6, 0), pady=FIELD_ROW_PADY)
        cut_wrap = ctk.CTkFrame(fp, fg_color="transparent")
        cut_wrap.grid(row=1, column=4, sticky="e", padx=(FORM_PAIR_GAP, 0), pady=FIELD_ROW_PADY)
        ctk.CTkLabel(cut_wrap, text="剪切方式").pack(side="left", padx=(0, 6))
        self._choice_combo(cut_wrap, "ad_cut_mode", ["auto", "precise", "reencode", "legacy"], width=150).pack(side="left")

        # Prompt-guided partial download: captions are analysed first and only
        # the matching sections are fetched, so long videos cost a fraction of
        # the download, transcription and storage budget.
        self.prompt_download_var = tk.BooleanVar(
            value=bool(self.settings.get("prompt_download_enabled", False))
        )
        self.prompt_text_var = tk.StringVar(
            value=str(self.settings.get("prompt_download_text", ""))
        )
        pd_wrap = ctk.CTkFrame(fp, fg_color="transparent")
        pd_wrap.grid(row=2, column=0, columnspan=5, sticky="w", pady=FIELD_ROW_PADY)
        self._checkbox(pd_wrap, "按 Prompt 仅下载相关片段", self.prompt_download_var).pack(side="left")
        self._text_entry(
            pd_wrap, self.prompt_text_var, width=520,
            placeholder_text="例：只保留谈论 Palantir 股票与估值的部分",
        ).pack(side="left", padx=(12, 0), fill="x", expand=True)
        self._button(pd_wrap, "预览选段", self._preview_prompt_ranges, width=76).pack(side="left", padx=(8, 0))
        self.prompt_ranges = []
        self._prompt_active = 0
        self.prompt_slow_accepted = False
        # Editable list of the selected sections; the timeline mirrors it.
        self.prompt_range_frame = ctk.CTkFrame(fp, fg_color="transparent")
        self.prompt_range_frame.grid(row=3, column=0, columnspan=5, sticky="w", pady=(0, FIELD_ROW_PADY))
        self.prompt_range_frame.grid_remove()


        # 3. Subtitle Style (Parent: tab2). The style card, preview and the
        # three upload panels share one fixed-width container so their right
        # edges line up.
        cn_choices, cn_map = system_font_choices("cn", self.settings.get("cn_font", "STKaiti"))
        en_choices, en_map = system_font_choices("en", self.settings.get("en_font", "Calibri"))
        en_module = ass_module()
        if en_module is not None:
            # "auto" lets the English track follow the Chinese family's class;
            # the burner resolves it to a concrete face at ASS time.
            en_choices = [EN_FONT_AUTO_LABEL] + list(en_choices)
            en_map = {EN_FONT_AUTO_LABEL: en_module.EN_FONT_AUTO, **en_map}
        jp_choices, jp_map = system_font_choices("jp", self.settings.get("jp_font", "Hiragino Maru Gothic ProN"))
        note_choices, note_map = system_font_choices(
            "cn", self.settings.get("note_font") or self.settings.get("cn_font", "STKaiti")
        )
        color_values = [c for c in STYLE_COLOR_CHOICES if c in ass_color_map()] or list(ass_color_map())
        color_map = {COLOR_LABELS.get(c, c): c for c in color_values}
        color_choices = list(color_map)
        box_values = list(ass_box_color_map()) or ["Black"]
        box_map = {BOX_COLOR_LABELS.get(c, c): c for c in box_values}
        box_choices = [BOX_NONE_LABEL] + list(box_map)
        box_full_map = {BOX_NONE_LABEL: "", **box_map}

        font_width = max(
            self._combo_width(c) for c in (cn_choices, en_choices, jp_choices, note_choices)
        )
        color_width = self._combo_width(color_choices)
        matrix_w = 84 + (font_width + 18) + (76 + 18) + (214 + 18) + (color_width + 18) + color_width
        container_w = 30 + matrix_w + PREVIEW_GAP + PREVIEW_WIDTH

        # Reuse the scroll body's content wrapper; an extra empty CTkFrame
        # would reserve its default 200px height and push the card down.
        style_wrap = self.style_tab_wrap
        style_wrap.grid_columnconfigure(0, minsize=container_w)

        f3 = self._section_frame(style_wrap, "字幕样式", content_pady=(28, 4))
        f3.master.grid(row=0, column=0, sticky="new", pady=(0, 36))
        f3.grid_columnconfigure(0, minsize=84)
        f3.grid_columnconfigure(1, minsize=font_width + 18)
        f3.grid_columnconfigure(2, minsize=76 + 18)
        f3.grid_columnconfigure(3, minsize=214 + 18)
        f3.grid_columnconfigure(4, minsize=color_width + 18)
        f3.grid_columnconfigure(5, minsize=color_width)
        for col, text in enumerate(("字体", "字号", "字型", "字体颜色", "描边颜色"), start=1):
            ctk.CTkLabel(
                f3, text=text, text_color="#86868B",
                font=(self.ui_font[0], self.ui_font[1] - 1, "bold"),
            ).grid(
                row=1, column=col, sticky="w", pady=(0, 2),
                padx=(LABEL_GAP, 0) if col == 1 else 0,
            )
        self._style_track_row(f3, 2, "中文字幕", "cn", cn_choices, cn_map, color_choices, color_map, font_width, color_width)
        self._style_track_row(f3, 3, "英文字幕", "en", en_choices, en_map, color_choices, color_map, font_width, color_width)
        self._style_track_row(f3, 4, "日文字幕", "jp", jp_choices, jp_map, color_choices, color_map, font_width, color_width)
        self._style_track_row(f3, 5, "注释", "note", note_choices, note_map, color_choices, color_map, font_width, color_width)

        # Which edge the subtitle block anchors to. The 垂直位置 sliders below
        # measure from that edge, and glossary notes take the opposite one.
        ctk.CTkLabel(
            f3, text="字幕位置", text_color="#1D1D1F",
            font=(self.ui_font[0], self.ui_font[1], "bold"),
        ).grid(row=6, column=0, sticky="e", pady=STYLE_ROW_PADY)
        pos_map = self._choice_map("sub_position", list(SUB_POSITIONS))
        self._stored_choice_var("sub_position_var", list(pos_map), pos_map)
        self._combo(
            f3, variable=self.sub_position_var, values=list(pos_map),
            state="readonly", width=self._combo_width(list(pos_map)), justify="center",
        ).grid(row=6, column=1, sticky="w", padx=(LABEL_GAP, 0), pady=STYLE_ROW_PADY)

        box_header = ctk.CTkFrame(f3, fg_color="transparent")
        box_header.grid(row=7, column=1, columnspan=5, sticky="w", padx=(LABEL_GAP, 0), pady=(8, 2))
        for col, width in enumerate(BOX_GROUP_WIDTHS):
            box_header.grid_columnconfigure(col, minsize=width)
        for col, text in enumerate(("启用", "不透明度", "背景颜色", "边框颜色", "垂直位置")):
            ctk.CTkLabel(
                box_header, text=text, text_color="#86868B",
                font=(self.ui_font[0], self.ui_font[1] - 1, "bold"),
            ).grid(row=0, column=col, sticky="w", padx=0)
        self.bg_box_var = tk.BooleanVar(value=bool(self.settings.get("bg_box", True)))
        self._style_box_row(
            f3, 8, "字幕背景框", self.bg_box_var, "bg_opacity", 81, "bg_color", box_map,
            border_key="sub_border_color", border_choices=box_choices, border_map=box_full_map,
            margin_key="sub_bottom", margin_suffix="（距边缘）",
            margin_range=(SUB_BOTTOM_MIN, SUB_BOTTOM_MAX),
            margin_clamp=_clamp_sub_bottom, margin_default=SUB_BOTTOM_DEFAULT,
        )
        self.note_box_var = tk.BooleanVar(value=bool(self.settings.get("note_box", False)))
        self._style_box_row(
            f3, 9, "注释背景框", self.note_box_var, "note_box_opacity", 62, "note_box_color", box_map,
            border_key="note_border_color", border_choices=box_choices, border_map=box_full_map,
            margin_key="note_top", margin_suffix="（距边缘）",
            margin_range=(NOTE_TOP_MIN, NOTE_TOP_MAX),
            margin_clamp=_clamp_note_top, margin_default=NOTE_TOP_DEFAULT,
        )
        self._init_sub_offsets()
        self._bind_sub_position_offsets()

        # Per-character reveal: a three-way choice plus the pop duration. The
        # cadence itself follows the cue length, so there is no interval knob.
        # "关闭" keeps generated ASS identical to before.
        if "char_pop_mode" not in self.settings and self.settings.get("char_pop"):
            self.settings["char_pop_mode"] = "bounce"
        ctk.CTkLabel(
            f3, text="逐字特效", text_color="#1D1D1F",
            font=(self.ui_font[0], self.ui_font[1], "bold"),
        ).grid(row=10, column=0, sticky="e", pady=STYLE_ROW_PADY)
        pop_wrap = ctk.CTkFrame(f3, fg_color="transparent")
        pop_wrap.grid(row=10, column=1, columnspan=5, sticky="w", padx=(LABEL_GAP, 0), pady=STYLE_ROW_PADY)
        pop_mode_map = self._choice_map("char_pop_mode", ["off", "bounce", "fade"])
        self._stored_choice_var("char_pop_mode_var", list(pop_mode_map), pop_mode_map)
        self._combo(
            pop_wrap, variable=self.char_pop_mode_var, values=list(pop_mode_map),
            state="readonly", width=self._combo_width(list(pop_mode_map)), justify="center",
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            pop_wrap, text="弹出", text_color="#86868B",
            font=(self.ui_font[0], self.ui_font[1] - 1),
        ).grid(row=0, column=1, sticky="w", padx=(12, 4))
        self.char_pop_fade_var = tk.StringVar(value=str(self.settings.get("char_pop_fade", 120)))
        self._entry(pop_wrap, textvariable=self.char_pop_fade_var, width=52).grid(row=0, column=2, sticky="w")
        ctk.CTkLabel(
            pop_wrap, text="ms", text_color="#86868B",
            font=(self.ui_font[0], self.ui_font[1] - 1),
        ).grid(row=0, column=3, sticky="w", padx=(4, 0))

        self.create_style_row(
            f3, "布局模式", "layout_var", list(self._choice_map("layout", ["bilingual", "cn", "en"])),
            "首选语言", "main_lang_var", list(self._choice_map("main_lang", ["cn", "en"])), 0,
            m1=self._choice_map("layout", ["bilingual", "cn", "en"]),
            m2=self._choice_map("main_lang", ["cn", "en"]),
        )

        # Live preview of the burned subtitle, redrawn whenever a style changes.
        preview_frame = ctk.CTkFrame(f3, fg_color="transparent")
        preview_frame.grid(row=0, column=6, rowspan=11, sticky="ne", padx=(PREVIEW_GAP, 0), pady=STYLE_ROW_PADY)
        self.preview_backdrop_var = tk.StringVar(
            value=str(self.settings.get("preview_backdrop", "dark"))
        )
        if self.preview_backdrop_var.get() not in PREVIEW_BACKDROPS:
            self.preview_backdrop_var.set("dark")
        self.preview_backdrop_switch = ctk.CTkSegmentedButton(
            preview_frame,
            values=list(PREVIEW_BACKDROP_LABELS.values()),
            command=self._on_preview_backdrop_change,
            height=28,
            corner_radius=8,
            selected_color="#D6E4FF",
            selected_hover_color="#C7D9FF",
            unselected_color="#FFFFFF",
            unselected_hover_color="#E8E8ED",
            text_color="#1D1D1F",
            font=self.ui_font,
        )
        self.preview_backdrop_switch.pack(anchor="e", pady=(0, 6))
        self.preview_backdrop_switch.set(
            PREVIEW_BACKDROP_LABELS[self.preview_backdrop_var.get()]
        )
        self.style_preview_canvas = tk.Canvas(
            preview_frame,
            width=PREVIEW_WIDTH,
            height=PREVIEW_HEIGHT,
            highlightthickness=1,
            highlightbackground="#D9D9DE",
            highlightcolor="#D9D9DE",
            bg="#14161C",
        )
        self.style_preview_canvas.pack()
        self._watch_style_preview()
        self._refresh_style_preview()

        # The matrix estimate can undershoot the card's real request by a few
        # pixels; measure the built card so both tabs share one right edge.
        self.root.update_idletasks()
        container_w = max(container_w, f3.master.winfo_reqwidth())
        style_wrap.grid_columnconfigure(0, minsize=container_w)

        tab2_wrap = ctk.CTkFrame(self.tab2_body, fg_color="transparent")
        tab2_wrap.pack(anchor="w")
        tab2_wrap.grid_columnconfigure(0, minsize=container_w)
        self.output_tab_wrap = tab2_wrap

        output_dir_section = self._section_frame(tab2_wrap, "项目根目录")
        output_dir_section.master.grid(row=0, column=0, sticky="new", pady=(0, 16))
        self._form_grid(output_dir_section, action_min=112)
        self.create_entry_row(
            output_dir_section,
            "项目根目录",
            "output_dir_var",
            0,
            self.browse_folder,
        )

        # 4.5 Platform uploads: three equal panels inside the same container.
        upload_row = ctk.CTkFrame(tab2_wrap, fg_color="transparent")
        upload_row.grid(row=1, column=0, sticky="new", pady=(0, 14))
        # Three equal panel columns separated by fixed spacer columns: padding
        # on the cards themselves would make the outer two wider than the middle.
        for col in (0, 2, 4):
            upload_row.grid_columnconfigure(col, weight=1, uniform="upload")
        # Match the style card's requested width so both tabs close on the
        # same right edge.
        panel_col = (container_w - 2 * UPLOAD_PANEL_GAP) // 3
        for col in (0, 2, 4):
            upload_row.grid_columnconfigure(col, minsize=panel_col)
        for col in (1, 3):
            upload_row.grid_columnconfigure(col, minsize=UPLOAD_PANEL_GAP)
        f4_5 = self._section_frame(upload_row, "Bilibili")
        f4_5.master.grid(row=0, column=0, sticky="nsew")
        f4_6 = self._section_frame(upload_row, "微信视频号")
        f4_6.master.grid(row=0, column=2, sticky="nsew")
        f4_7 = self._section_frame(upload_row, "小红书")
        f4_7.master.grid(row=0, column=4, sticky="nsew")
        self.bili_section = f4_5.master
        self.wechat_section = f4_6.master
        self.xhs_section = f4_7.master
        for panel in (f4_5, f4_6, f4_7):
            panel.columnconfigure(0, minsize=UPLOAD_LABEL_MIN)
            panel.columnconfigure(1, weight=1)

        self.bili_enabled_var = tk.BooleanVar(value=bool(self.settings.get("bili_enabled", True)))
        self.bili_public_var = tk.BooleanVar(value=bool(self.settings.get("bili_public", False)))
        # The enable / public switches live in the unified 上传平台 list below,
        # so every destination is ticked in one place; the panel keeps only the
        # form metadata.
        ctk.CTkLabel(f4_5, text="表单标题 (留空自动)").grid(row=0, column=0, padx=0, pady=2, sticky="e")
        self.bili_form_title_var = tk.StringVar(value="")
        self._limit_entry(self.bili_form_title_var, 80)
        self._text_entry(f4_5, self.bili_form_title_var, width=UPLOAD_ENTRY_WIDTH).grid(row=0, column=1, padx=(LABEL_GAP, 0), pady=2, sticky="ew")
        ctk.CTkLabel(f4_5, text="封面标题 (留空自动)").grid(row=1, column=0, padx=0, pady=2, sticky="e")
        self.bili_cover_title_var = tk.StringVar(value="")
        self._text_entry(f4_5, self.bili_cover_title_var, width=UPLOAD_ENTRY_WIDTH).grid(row=1, column=1, padx=(LABEL_GAP, 0), pady=2, sticky="ew")
        ctk.CTkLabel(f4_5, text="标签 (逗号/顿号分隔)").grid(row=2, column=0, padx=0, pady=2, sticky="e")
        self.bili_tags_var = tk.StringVar(value="")
        self._text_entry(f4_5, self.bili_tags_var, width=UPLOAD_ENTRY_WIDTH).grid(row=2, column=1, padx=(LABEL_GAP, 0), pady=2, sticky="ew")
        ctk.CTkLabel(f4_5, text="合集名称 (新建/选择)").grid(row=3, column=0, padx=0, pady=2, sticky="e")
        self.bili_season_var = tk.StringVar(
            value=str(self.settings.get("bili_season", "")).strip() or BILI_SEASON_AUTO
        )
        self.bili_season_combo = self._combo(
            f4_5, variable=self.bili_season_var, values=[BILI_SEASON_AUTO],
            width=UPLOAD_COMBO_WIDTH,
        )
        self.bili_season_combo.grid(row=3, column=1, padx=(LABEL_GAP, 0), pady=2, sticky="w")
        self.bili_tid_var = tk.StringVar(value=str(self.settings.get("bili_tid", "智能识别 (Auto)")))
        bili_partitions = [
            "智能识别 (Auto)",
            "科技-计算机技术 (231)",
            "科技-软件应用 (230)",
            "科技-数码 (95)",
            "知识-科学科普 (201)",
            "知识-财经商业 (207)",
            "知识-职业职场 (209)",
            "知识-社科·法律·心理 (124)",
            "影视-AI影像 (259)",
            "音乐-AI音乐 (265)",
            "生活-日常 (21)"
        ]
        # Three panels share the container width, so 分区 gets its own row
        # instead of sitting beside the collection picker.
        ctk.CTkLabel(f4_5, text="分区").grid(row=4, column=0, padx=0, pady=2, sticky="e")
        self.bili_tid_combo = self._combo(
            f4_5, variable=self.bili_tid_var, values=bili_partitions,
            width=UPLOAD_COMBO_WIDTH,
        )
        self.bili_tid_combo.grid(row=4, column=1, padx=(LABEL_GAP, 0), pady=2, sticky="w")

        self.wechat_enabled_var = tk.BooleanVar(value=bool(self.settings.get("wechat_enabled", False)))
        self.wechat_public_var = tk.BooleanVar(value=bool(self.settings.get("wechat_public", False)))
        ctk.CTkLabel(f4_6, text="表单标题 (留空自动, ≤16字)").grid(row=0, column=0, padx=0, pady=2, sticky="e")
        self.wechat_form_title_var = tk.StringVar(value="")
        self._limit_entry(self.wechat_form_title_var, 16)
        self._text_entry(f4_6, self.wechat_form_title_var, width=UPLOAD_ENTRY_WIDTH).grid(row=0, column=1, padx=(LABEL_GAP, 0), pady=2, sticky="ew")
        ctk.CTkLabel(f4_6, text="封面标题 (留空自动)").grid(row=1, column=0, padx=0, pady=2, sticky="e")
        self.wechat_cover_title_var = tk.StringVar(value="")
        self._text_entry(f4_6, self.wechat_cover_title_var, width=UPLOAD_ENTRY_WIDTH).grid(row=1, column=1, padx=(LABEL_GAP, 0), pady=2, sticky="ew")
        ctk.CTkLabel(f4_6, text="标签 (逗号/顿号分隔)").grid(row=2, column=0, padx=0, pady=2, sticky="e")
        self.wechat_tags_var = tk.StringVar(value="")
        self._text_entry(f4_6, self.wechat_tags_var, width=UPLOAD_ENTRY_WIDTH).grid(row=2, column=1, padx=(LABEL_GAP, 0), pady=2, sticky="ew")
        ctk.CTkLabel(f4_6, text="合集名称 (新建/选择)").grid(row=3, column=0, padx=0, pady=2, sticky="e")
        wx_wrap = ctk.CTkFrame(f4_6, fg_color="transparent")
        wx_wrap.grid(row=3, column=1, padx=(LABEL_GAP, 0), pady=2, sticky="ew")
        self.wechat_collection_var = tk.StringVar(
            value=str(self.settings.get("wechat_collection", "")).strip() or WECHAT_COLLECTION_AUTO
        )
        seeded_collections = [str(c) for c in self.settings.get("wechat_collections", [])]
        if not seeded_collections:
            seeded_collections = self._read_wechat_collections_cache()
        self.wechat_collection_combo = self._combo(
            wx_wrap,
            variable=self.wechat_collection_var,
            values=[WECHAT_COLLECTION_AUTO] + seeded_collections,
            width=UPLOAD_COMBO_WIDTH,
        )
        self.wechat_collection_combo.pack(side="left")
        self.wechat_collection_refresh_btn = self._button(
            wx_wrap, "刷新", self._refresh_wechat_collections, width=64
        )
        self.wechat_collection_refresh_btn.pack(side="left", padx=(6, 0))

        self.xhs_enabled_var = tk.BooleanVar(value=bool(self.settings.get("xhs_enabled", False)))
        self.xhs_public_var = tk.BooleanVar(value=bool(self.settings.get("xhs_public", False)))
        ctk.CTkLabel(f4_7, text="表单标题 (留空自动, ≤20字)").grid(row=0, column=0, padx=0, pady=2, sticky="e")
        self.xhs_form_title_var = tk.StringVar(value="")
        self._limit_entry(self.xhs_form_title_var, 20)
        self._text_entry(f4_7, self.xhs_form_title_var, width=UPLOAD_ENTRY_WIDTH).grid(row=0, column=1, padx=(LABEL_GAP, 0), pady=2, sticky="ew")
        ctk.CTkLabel(f4_7, text="标签 (逗号/顿号分隔)").grid(row=1, column=0, padx=0, pady=2, sticky="e")
        self.xhs_tags_var = tk.StringVar(value="")
        self._text_entry(f4_7, self.xhs_tags_var, width=UPLOAD_ENTRY_WIDTH).grid(row=1, column=1, padx=(LABEL_GAP, 0), pady=2, sticky="ew")


        # Re-upload even when a platform marker says this project already went
        # out. Off by default so a rerun never duplicates a published video.
        force_wrap = ctk.CTkFrame(tab2_wrap, fg_color="transparent")
        force_wrap.grid(row=2, column=0, sticky="w", pady=(0, 14))
        self.force_upload_var = tk.BooleanVar(
            value=bool(self.settings.get("force_upload", False))
        )
        self._checkbox(
            force_wrap, "强制重传全部平台", self.force_upload_var,
        ).pack(side="left")
        # Per-platform switches: the master or a platform's own switch each
        # ignore that platform's "already went out" marker.
        self.force_bili_var = tk.BooleanVar(value=bool(self.settings.get("force_bili", False)))
        self.force_wechat_var = tk.BooleanVar(value=bool(self.settings.get("force_wechat", False)))
        self.force_xhs_var = tk.BooleanVar(value=bool(self.settings.get("force_xhs", False)))
        for text, var in (
            ("Bilibili", self.force_bili_var),
            ("微信视频号", self.force_wechat_var),
            ("小红书", self.force_xhs_var),
        ):
            self._checkbox(force_wrap, text, var).pack(side="left", padx=(18, 0))

        # 4. Upload platforms (Parent: tab2)
        # Every destination's switch lives in this one list, in one uniform
        # row shape, so a drive can no longer be missed in some other card;
        # each row pairs the switch with that destination's key setting.
        # Shares the fixed-width column so its edges line up with the style
        # card and the upload panel row above it.
        f4 = self._section_frame(tab2_wrap, "上传平台")
        f4.master.grid(row=3, column=0, sticky="new", pady=(0, 36))
        self.upload_platform_section = f4.master
        self.gdrive_section = f4.master
        # Trailing spacer: keeps the last card's bottom border inside the
        # scrollable viewport instead of clipped at its edge.
        ctk.CTkFrame(self.tab2_body, height=2, corner_radius=0, fg_color="transparent").pack(fill="x")
        self.gdrive_enabled_var = tk.BooleanVar(value=bool(self.settings.get("gdrive_enabled", True)))
        self.sync_gdrive_var = tk.StringVar(value=str(self.settings.get("sync_gdrive", "")))
        self.drive_enabled_vars = {}
        self.drive_dir_vars = {}
        for drive in CLOUD_DRIVES:
            self.drive_enabled_vars[drive] = tk.BooleanVar(
                value=bool(self.settings.get(f"{drive}_enabled", False))
            )
            self.drive_dir_vars[drive] = tk.StringVar(
                value=str(self.settings.get(f"{drive}_sync_dir", "") or "")
            )
        # Left column configures each destination, right column switches it:
        # a switch never hides inside a config row, and a config row never
        # carries a second meaning.
        f4.grid_columnconfigure(0, weight=1)
        f4.grid_columnconfigure(1, minsize=200)
        config_col = ctk.CTkFrame(f4, fg_color="transparent")
        config_col.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        switch_col = ctk.CTkFrame(f4, fg_color="transparent")
        switch_col.grid(row=0, column=1, sticky="nsew")
        header_font = (self.ui_font[0], self.ui_font[1] - 1, "bold")
        ctk.CTkLabel(
            config_col, text="配置", text_color="#86868B", font=header_font,
        ).grid(row=0, column=0, sticky="w", pady=(0, 2))
        ctk.CTkLabel(
            switch_col, text="开关", text_color="#86868B", font=header_font,
        ).grid(row=0, column=0, sticky="w", pady=(0, 2))
        public_vars = {
            "bili": self.bili_public_var,
            "wechat": self.wechat_public_var,
            "xhs": self.xhs_public_var,
        }
        # Two destination classes, labelled in both columns: publishing
        # platforms and cloud drives ask for very different configuration.
        platform_rows = (
            [("__header__", "社交平台", None)]
            + [("bili", "Bilibili", self.bili_enabled_var),
               ("wechat", "微信视频号", self.wechat_enabled_var),
               ("xhs", "小红书", self.xhs_enabled_var),
               ("__header__", "网盘同步", None),
               ("gdrive", "Google Drive", self.gdrive_enabled_var)]
            + [(d, CLOUD_DRIVE_NAMES[d], self.drive_enabled_vars[d])
               for d in CLOUD_DRIVES]
        )
        for row, (key, name, enabled_var) in enumerate(platform_rows, start=1):
            if key == "__header__":
                for col in (config_col, switch_col):
                    ctk.CTkLabel(
                        col, text=name, text_color="#86868B",
                        font=(self.ui_font[0], self.ui_font[1] - 1, "bold"),
                        anchor="w",
                    ).grid(row=row, column=0, sticky="w", pady=(6, 2))
                continue
            self._checkbox(switch_col, name, enabled_var).grid(
                row=row, column=0, sticky="w", pady=3
            )
            cell = ctk.CTkFrame(config_col, fg_color="transparent")
            cell.grid(row=row, column=0, sticky="ew", pady=3)
            ctk.CTkLabel(
                cell, text=name, width=UPLOAD_LABEL_MIN, anchor="w",
                text_color="#1D1D1F", font=(self.ui_font[0], self.ui_font[1]),
            ).pack(side="left")
            if key in public_vars:
                self._checkbox(cell, "公开发布", public_vars[key]).pack(
                    side="left", padx=(LABEL_GAP, 0)
                )
            elif key == "gdrive":
                self._text_entry(
                    cell, self.sync_gdrive_var, width=UPLOAD_ENTRY_WIDTH,
                    placeholder_text="文件夹 ID",
                ).pack(side="left", padx=(LABEL_GAP, 0), fill="x", expand=True)
            else:
                self._text_entry(
                    cell, self.drive_dir_vars[key], width=UPLOAD_ENTRY_WIDTH,
                    placeholder_text=CLOUD_DRIVE_HINTS[key],
                ).pack(side="left", padx=(LABEL_GAP, 0), fill="x", expand=True)
                self._button(
                    cell, "授权", lambda d=key: self._login_drive(d), width=64,
                ).pack(side="left", padx=(6, 0))


        # 5. Log Area (Parent: tab3)
        f5 = self._section(self.tab3, "执行状态", expand=True)
        f5.master.pack_configure(pady=(12, 36))
        f5.pack(fill="both", expand=True)
        self.progress_var = tk.DoubleVar(value=0)
        self.progress_bar = ctk.CTkProgressBar(
            f5,
            variable=self.progress_var,
            height=8,
            corner_radius=4,
            fg_color="#E5E5EA",
            progress_color="#007AFF",
        )
        self.progress_bar.pack(fill="x", pady=5)
        self.status_label = ctk.CTkLabel(f5, text="等待任务...", text_color="#86868B")
        self.status_label.pack(pady=2)
        log_frame = ctk.CTkFrame(f5, fg_color="transparent")
        log_frame.pack(fill="both", expand=True)
        self.log_text = ctk.CTkTextbox(
            log_frame,
            height=420,
            font=self.log_font,
            corner_radius=8,
            fg_color="#FFFFFF",
            text_color="#1D1D1F",
            border_width=1,
            border_color="#E5E5EA",
            scrollbar_button_color="#C7C7CC",
            scrollbar_button_hover_color="#AEAEB2",
        )
        self._bind_text_editing(self.log_text)
        self.log_text.configure(state="disabled")
        self.log_text.pack(side="left", fill="both", expand=True)

        # 5.5 Task History (Parent: tab4)
        history_frame = ctk.CTkFrame(self.tab4, fg_color="transparent")
        history_frame.pack(fill="both", expand=True, pady=(12, 0))
        history_toolbar = ctk.CTkFrame(history_frame, fg_color="transparent")
        history_toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self._button(
            history_toolbar,
            text="刷新",
            command=self.refresh_history,
        ).pack(side="left", padx=(0, 5))
        self._button(
            history_toolbar,
            text="载入选中输入",
            command=self.load_selected_history_input,
        ).pack(side="left")

        self.history_columns = (
            ("time", "最近更新", 125),
            ("name", "视频名称", 340),
            ("source", "视频URL/输入", 300),
            ("completed", "已完成", 200),
            ("missing", "未完成", 200),
        )
        self._history_col_widths = {col: width for col, (_k, _t, width) in enumerate(self.history_columns)}
        self.history_table = ctk.CTkScrollableFrame(
            history_frame,
            fg_color="#FFFFFF",
            corner_radius=10,
            border_width=1,
            border_color="#E5E5EA",
            scrollbar_button_color="#C7C7CC",
            scrollbar_button_hover_color="#AEAEB2",
        )
        self.history_table.grid(row=1, column=0, sticky="nsew")
        history_frame.rowconfigure(1, weight=1)
        history_frame.columnconfigure(0, weight=1)
        # Content lives in a top-anchored body so rows keep their natural
        # height inside the scrollable frame.
        self.history_body = ctk.CTkFrame(self.history_table, fg_color="transparent")
        self.history_body.pack(fill="x")
        # Even columns carry content, odd columns are 1px vertical rules that
        # separate the columns across header and every row.
        for col, (_key, _text, width) in enumerate(self.history_columns):
            self.history_body.grid_columnconfigure(col * 2, minsize=width, weight=0)
            self.history_body.grid_columnconfigure(col * 2 + 1, minsize=1, weight=0)
        # The last column absorbs leftover width so the table's right border
        # always closes at the view's right edge. The other columns keep
        # weight 0 so dragged widths stay exact.
        self.history_body.grid_columnconfigure(
            (len(self.history_columns) - 1) * 2, weight=1
        )
        self._history_selected = None
        self._history_rows = []
        self._history_row_texts = {}
        self._history_cells = {}
        self._history_clip = ""
        self.root.bind("<Control-c>", self._history_copy_shortcut, add=True)
        self.root.bind("<Command-c>", self._history_copy_shortcut, add=True)
        # Column widths move with drags and window resizes; re-wrap the cells
        # to the width they actually got so wide columns stay on one line.
        self.history_body.bind(
            "<Configure>",
            lambda _e: self.root.after_idle(self._sync_history_wraplengths),
            add=True,
        )
        self._render_history_header()
        self.refresh_history()

        self.footer = ctk.CTkFrame(self.main_area, height=70, corner_radius=0, fg_color="#FFFFFF")
        ctk.CTkFrame(self.main_area, height=1, corner_radius=0, fg_color="#E5E5EA").pack(fill="x")
        self.footer.pack(side="bottom", fill="x")
        self.footer.pack_propagate(False)
        self._build_footer()
        self._watch_scrollbars()
        self.fetch_bili_seasons_async()

    def _configure_theme(self):
        ctk.set_widget_scaling(1.0)
        style = Style(theme="litera")
        style.configure(
            "Treeview",
            background="#FFFFFF",
            fieldbackground="#FFFFFF",
            foreground="#1D1D1F",
            rowheight=34,
            borderwidth=0,
        )
        style.configure(
            "Treeview.Heading",
            background="#F5F5F7",
            foreground="#86868B",
            padding=(10, 8),
            borderwidth=0,
        )
        style.map(
            "Treeview",
            background=[("selected", "#E8F0FF")],
            foreground=[("selected", "#007AFF")],
        )

    def _build_header(self):
        logo_candidates = (
            os.path.join(CURRENT_DIR, "autosub_gui_neon.png"),
        )
        logo_path = next((path for path in logo_candidates if os.path.exists(path)), None)
        if logo_path:
            try:
                self.header_logo_path = logo_path
                logo = Image.open(logo_path).convert("RGBA").resize((40, 40), Image.LANCZOS)
                self.header_logo = ctk.CTkImage(
                    light_image=logo, dark_image=logo, size=(40, 40)
                )
                self.header_brand = ctk.CTkFrame(self.header, fg_color="transparent")
                self.header_brand.pack(side="left", fill="y", padx=(24, 0))
                ctk.CTkLabel(self.header_brand, image=self.header_logo, text="").pack(
                    side="left", padx=(0, 12)
                )
            except Exception:
                pass

        if not hasattr(self, "header_brand"):
            self.header_brand = ctk.CTkFrame(self.header, fg_color="transparent")
            self.header_brand.pack(side="left", fill="y", padx=(24, 0))

        title_box = ctk.CTkFrame(self.header_brand, fg_color="transparent")
        title_box.pack(side="left", fill="y", pady=14)
        self.header_title_box = title_box
        ctk.CTkLabel(title_box, text="AutoSub Pro", text_color="#1D1D1F", font=(self.ui_font[0], 17, "bold")).pack(anchor="w")
        ctk.CTkLabel(title_box, text="视频字幕流水线", text_color="#86868B", font=(self.ui_font[0], 11)).pack(anchor="w")

        self.header_status = ctk.CTkLabel(
            self.header,
            text="空闲",
            fg_color="#E8F0FF",
            text_color="#007AFF",
            padx=12,
            pady=5,
            font=(self.ui_font[0], 10, "bold"),
        )
        self.header_status.pack(side="right", padx=(0, 20))

        self.ui_mode_btn = self._button(
            self.header,
            "切换新版",
            lambda: self._switch_ui_mode("studio"),
            width=88,
            height=28,
            font=(self.ui_font[0], 11, "bold"),
        )
        self.ui_mode_btn.pack(side="right", padx=(0, 10))

    def _build_footer(self):
        left = ctk.CTkFrame(self.footer, fg_color="transparent")
        left.pack(side="left", fill="y", padx=18, pady=14)
        self._button(left, "保存设置", self.save_settings).pack(side="left", padx=(0, 8))

        right = ctk.CTkFrame(self.footer, fg_color="transparent")
        right.pack(side="right", fill="y", padx=18, pady=14)
        # Packed right-to-left: 退出 sits right of 中止, and the merged
        # start/pause button is the leftmost of the three.
        self._button(right, "退出", self.root.destroy, width=120, height=40,
                     font=(self.ui_font[0], 14, "bold")).pack(side="right")
        self.stop_btn = self._button(right, "中止", self.stop_process, state="disabled",
                                     width=120, height=40, font=(self.ui_font[0], 14, "bold"))
        self.stop_btn.pack(side="right", padx=8)
        self.start_btn = self._button(right, "开始", self._run_or_pause,
                                      width=120, height=40, font=(self.ui_font[0], 14, "bold"))
        self.start_btn.pack(side="right", padx=(8, 8))
        self._run_state = "idle"

    def _section(self, parent, title, expand=False):
        content = self._section_frame(parent, title)
        if expand:
            content.master.pack(fill="both", expand=True, pady=(0, 12))
        else:
            content.master.pack(fill="x", pady=(0, 36))
        return content

    def _section_frame(self, parent, title, content_pady=(28, 18)):
        """Section card whose caller decides how the outer frame is placed.

        The card keeps one continuous rounded ring; the title is overlaid on
        the top border with equal padding on both sides, so it reads as a
        fieldset legend without costing vertical space.
        """
        frame = ctk.CTkFrame(
            parent,
            corner_radius=12,
            fg_color="#FFFFFF",
            border_width=1,
            border_color="#E5E5EA",
        )
        inner = getattr(parent, "_parent_frame", None) or getattr(parent, "master", parent)
        legend = ctk.CTkLabel(
            inner,
            text=title,
            text_color="#1D1D1F",
            fg_color="#FFFFFF",
            font=(self.ui_font[0], self.ui_font[1], "bold"),
            height=20,
            padx=10,
            anchor="w",
        )
        # Keep the legend inside the card's top edge: straddling the border
        # made it clip against the scroll viewport on short windows.
        legend.place(in_=frame, x=SECTION_TITLE_INDENT, y=4)
        frame.section_legend = legend
        content = ctk.CTkFrame(frame, fg_color="transparent")
        # Inner padding keeps labels off the card border and clear of the
        # legend that straddles it.
        content.pack(fill="both", expand=True, padx=14, pady=content_pady)
        return content

    def _limit_entry(self, var, limit):
        """Hard-cap an entry's length (platform title limits)."""
        def _sync(*_args):
            value = var.get()
            if len(value) > limit:
                var.set(value[:limit])
        var.trace_add("write", _sync)

    def _selected_wechat_collection(self):
        value = self.wechat_collection_var.get().strip()
        if not value or value == WECHAT_COLLECTION_AUTO:
            return None
        return value

    def _wechat_collections_cache_path(self):
        """Cache file the uploader (and the ClipCut workbench) maintain."""
        try:
            from autosub import WECHAT_BROWSER_DATA_DIR
            base = os.path.realpath(WECHAT_BROWSER_DATA_DIR)
        except Exception:
            base = os.path.realpath(
                os.path.join(CURRENT_DIR, "wechat-channel-uploader", "assets", "browser_data")
            )
        return os.path.join(os.path.dirname(base), "wechat_collections_cache.json")

    def _read_wechat_collections_cache(self):
        try:
            with open(self._wechat_collections_cache_path(), "r", encoding="utf-8") as f:
                payload = json.load(f)
            return [str(c).strip() for c in (payload.get("collections") or []) if str(c).strip()]
        except Exception:
            return []

    def _refresh_wechat_collections(self):
        """Reuse the uploader's read-only collection listing (same source the
        ClipCut workbench control uses) to refill the dropdown."""
        if getattr(self, "_wx_collections_busy", False):
            return
        self._wx_collections_busy = True
        self.wechat_collection_refresh_btn.configure(state="disabled")

        def _work():
            names = []
            error = ""
            try:
                from autosub import WECHAT_PYTHON, WECHAT_SCRIPT
                proc = subprocess.run(
                    [WECHAT_PYTHON, WECHAT_SCRIPT, "--list-collections", "--headless", "--json"],
                    capture_output=True, text=True, timeout=240,
                    creationflags=CREATE_NO_WINDOW,
                )
                for line in (proc.stdout or "").splitlines():
                    line = line.strip()
                    marker = "WECHAT_COLLECTIONS_JSON:"
                    if marker not in line:
                        continue
                    try:
                        payload = json.loads(line.split(marker, 1)[1])
                    except Exception:
                        continue
                    names = [str(c).strip() for c in (payload.get("collections") or []) if str(c).strip()]
                    error = str(payload.get("error") or "")
                    if names:
                        break
                if proc.returncode != 0 and not names:
                    error = error or ((proc.stderr or "").strip().splitlines() or [""])[-1]
            except Exception as e:
                error = str(e)
            if not names:
                names = self._read_wechat_collections_cache()

            def _apply():
                self._wx_collections_busy = False
                try:
                    self.wechat_collection_refresh_btn.configure(state="normal")
                except Exception:
                    pass
                if names:
                    values = [WECHAT_COLLECTION_AUTO] + names
                    self.wechat_collection_combo.configure(values=values)
                    self._retune_combo_width(
                        self.wechat_collection_combo, values, maximum=UPLOAD_COMBO_WIDTH
                    )
                    self.settings["wechat_collections"] = names
                    if self.wechat_collection_var.get() not in values:
                        self.wechat_collection_var.set(WECHAT_COLLECTION_AUTO)
                    self.log(f"💬 [WeChat] 合集列表已刷新：{len(names)} 个")
                elif error:
                    self.log(f"⚠️ [WeChat] 读取合集列表失败：{error}")
                else:
                    self.log("⚠️ [WeChat] 未读取到合集列表，可直接输入新合集名")
            self.root.after(0, _apply)

        threading.Thread(target=_work, daemon=True).start()

    def _form_grid(self, frame, action_min=212):
        """Shared 3-pair column template: one uniform control width per row.

        Columns 1 and 3 carry controls of FORM_CONTROL_WIDTH at a fixed pair
        gap, and column 4 holds the row's third group or action buttons, so
        the three controls of every row line up in equal columns. Entries
        span columns 1-3 and therefore share one derived width."""
        frame.grid_columnconfigure(0, minsize=70)
        frame.grid_columnconfigure(1, minsize=FORM_CONTROL_WIDTH, pad=FORM_PAIR_GAP)
        frame.grid_columnconfigure(2, minsize=70, pad=FORM_PAIR_GAP)
        frame.grid_columnconfigure(3, minsize=FORM_CONTROL_WIDTH, pad=FORM_PAIR_GAP)
        frame.grid_columnconfigure(4, minsize=action_min)
        return frame

    def _field_grid(self, frame):
        """Reserve the shared label/control columns used by every task-tab row."""
        frame.grid_columnconfigure(1, minsize=FIELD_CONTROL_MIN)
        frame.grid_columnconfigure(2, pad=FIELD_PAIR_GAP)
        frame.grid_columnconfigure(3, minsize=FIELD_CONTROL_MIN)
        frame.grid_columnconfigure(4, pad=10)
        return frame

    def _checkbox(self, parent, text, variable):
        return self._checkbox_sized(parent, text, variable)

    def _checkbox_sized(self, parent, text, variable, **kwargs):
        defaults = {
            "checkbox_width": 22,
            "checkbox_height": 22,
            "corner_radius": 6,
            "border_width": 1,
            "fg_color": "#007AFF",
            "hover_color": "#0066D6",
            "border_color": "#D2D2D7",
            "checkmark_color": "#FFFFFF",
            "text_color": "#1D1D1F",
            "font": self.ui_font,
        }
        defaults.update(kwargs)
        return ctk.CTkCheckBox(parent, text=text, variable=variable, **defaults)

    def _entry(self, parent, **kwargs):
        defaults = {
            "corner_radius": 8,
            "border_width": 1,
            "border_color": "#D2D2D7",
            "fg_color": "#FFFFFF",
            "text_color": "#1D1D1F",
            "height": 34,
            "font": self.ui_font,
        }
        defaults.update(kwargs)
        entry = ctk.CTkEntry(parent, **defaults)
        self._bind_text_editing(entry)
        return entry

    def _combo(self, parent, **kwargs):
        defaults = {
            "corner_radius": 8,
            "border_width": 1,
            "border_color": "#D2D2D7",
            "fg_color": "#FFFFFF",
            "text_color": "#1D1D1F",
            "height": 34,
            "button_color": "#E5E5EA",
            "button_hover_color": "#D2D2D7",
            "dropdown_fg_color": "#FFFFFF",
            "dropdown_hover_color": "#E8E8ED",
            "dropdown_text_color": "#1D1D1F",
            "font": self.ui_font,
            "dropdown_font": self.ui_font,
        }
        if "width" not in kwargs and kwargs.get("values"):
            kwargs["width"] = self._combo_width(kwargs["values"])
        defaults.update(kwargs)
        combo = ctk.CTkComboBox(parent, **defaults)
        self._bind_text_editing(combo)
        return combo

    def _combo_width(self, values, minimum=76, maximum=430):
        """Width that fits the longest option plus the dropdown button."""
        import tkinter.font as tkfont
        font = tkfont.Font(family=self.ui_font[0], size=self.ui_font[1])
        widest = max((font.measure(str(v)) for v in values or []), default=40)
        return int(min(maximum, max(minimum, widest + 44)))

    def _retune_combo_width(self, combo, values, maximum=430):
        try:
            combo.configure(width=self._combo_width(values, maximum=maximum))
        except Exception:
            pass

    def _text_entry(self, parent, var, width=320, justify="left", **kwargs):
        """Text entry with a clear (x) button inset at its right end."""
        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        entry = self._entry(wrap, textvariable=var, width=width, justify=justify, **kwargs)
        entry.pack(side="left", fill="x", expand=True)
        clear = self._button(
            wrap, "×", lambda: var.set(""), width=22, height=22,
            fg_color="#FFFFFF", border_width=0,
            hover_color="#E8E8ED", text_color="#86868B",
        )
        clear.place(in_=entry, relx=1.0, x=-6, rely=0.5, anchor="e")
        wrap.entry = entry
        wrap.clear = clear
        return wrap

    def _size_control(self, parent, var, width=56):
        """Centred size entry with +/-1 spinner arrows and a clear button."""
        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        entry = self._entry(wrap, textvariable=var, width=width, justify="center")
        entry.pack(side="left")
        spin = ctk.CTkFrame(wrap, fg_color="transparent")
        spin.pack(side="left", padx=(2, 0))
        for text, delta in (("▲", 1), ("▼", -1)):
            self._button(
                spin, text, lambda d=delta: self._step_size(var, d),
                width=18, height=14, fg_color="#E9E9EB", border_width=0,
                hover_color="#D6D6DB", text_color="#1D1D1F",
                font=(self.ui_font[0], 8),
            ).pack(side="top")
        wrap.entry = entry
        return wrap

    def _step_size(self, var, delta):
        try:
            value = float(var.get())
        except (TypeError, ValueError):
            value = 0.0
        var.set(str(int(round(value)) + delta))

    def _slider_control(self, parent, var, from_, to_, step, fmt):
        """Slider flanked by - / + buttons stepping `step`, with live label."""
        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        minus = self._button(
            wrap, "−", lambda: self._step_var(var, -step, from_, to_),
            width=26, fg_color="#E9E9EB", border_width=0, hover_color="#D6D6DB",
        )
        minus.pack(side="left")
        slider = ctk.CTkSlider(wrap, from_=from_, to=to_, width=110, variable=var)
        slider.pack(side="left", padx=(4, 4))
        plus = self._button(
            wrap, "+", lambda: self._step_var(var, step, from_, to_),
            width=26, fg_color="#E9E9EB", border_width=0, hover_color="#D6D6DB",
        )
        plus.pack(side="left")
        value = ctk.CTkLabel(wrap, text="", width=64, text_color="#86868B")
        value.pack(side="left", padx=(6, 0))

        def _sync(*_args):
            value.configure(text=fmt(var.get()))

        var.trace_add("write", _sync)
        _sync()
        wrap.slider = slider
        wrap.value = value
        return wrap

    def _step_var(self, var, delta, lo, hi):
        try:
            value = float(var.get())
        except (TypeError, ValueError):
            value = lo
        var.set(round(min(hi, max(lo, value + delta)), 4))

    def _bind_text_editing(self, widget):
        """Give native Tk entry/text widgets standard editing shortcuts."""
        for sequence in ("<Control-a>", "<Command-a>", "<Control-c>", "<Command-c>",
                         "<Control-x>", "<Command-x>", "<Control-v>", "<Command-v>"):
            widget.bind(sequence, self._text_editing_shortcut, add=True)
        # Tk on macOS and Windows/X11 can report right-click as different buttons.
        for sequence in ("<Button-2>", "<Button-3>"):
            widget.bind(sequence, self._show_text_context_menu, add=True)

    def _text_editing_shortcut(self, event):
        key = str(getattr(event, "keysym", "")).lower()
        widget = event.widget
        if key == "a":
            return self._select_all_widget(widget)
        if key == "c":
            return self._copy_widget_selection(widget)
        if key == "x":
            return self._cut_widget_selection(widget)
        if key == "v":
            return self._paste_widget_selection(widget)
        return None

    def _widget_is_editable(self, widget):
        try:
            return str(widget.cget("state")).lower() == "normal"
        except Exception:
            return False

    def _widget_selection(self, widget):
        try:
            if isinstance(widget, tk.Entry):
                if not widget.select_present():
                    return ""
                return widget.get(widget.index("sel.first"), widget.index("sel.last"))
            if isinstance(widget, tk.Text):
                return widget.get("sel.first", "sel.last")
        except Exception:
            pass
        return ""

    def _select_all_widget(self, widget):
        if isinstance(widget, tk.Entry):
            widget.select_range(0, "end")
            widget.icursor("end")
        elif isinstance(widget, tk.Text):
            widget.tag_add("sel", "1.0", "end")
        return "break"

    def _copy_widget_selection(self, widget):
        selected = self._widget_selection(widget)
        if selected:
            self.root.clipboard_clear()
            self.root.clipboard_append(selected)
        return "break"

    def _cut_widget_selection(self, widget):
        if not self._widget_is_editable(widget):
            return "break"
        selected = self._widget_selection(widget)
        if selected:
            self._copy_widget_selection(widget)
            if isinstance(widget, tk.Entry):
                widget.delete(widget.index("sel.first"), widget.index("sel.last"))
            elif isinstance(widget, tk.Text):
                widget.delete("sel.first", "sel.last")
        return "break"

    def _paste_widget_selection(self, widget):
        if not self._widget_is_editable(widget):
            return "break"
        try:
            text = self.root.clipboard_get()
        except Exception:
            return "break"
        selected = self._widget_selection(widget)
        if selected and isinstance(widget, tk.Entry):
            widget.delete(widget.index("sel.first"), widget.index("sel.last"))
        elif selected and isinstance(widget, tk.Text):
            widget.delete("sel.first", "sel.last")
        if isinstance(widget, tk.Entry):
            widget.insert(widget.index("insert"), text)
        elif isinstance(widget, tk.Text):
            widget.insert("insert", text)
        return "break"

    def _show_text_context_menu(self, event):
        widget = event.widget
        if not isinstance(widget, (tk.Entry, tk.Text)):
            return None
        menu = tk.Menu(self.root, tearoff=0)
        if isinstance(widget, tk.Text) or not self._widget_is_editable(widget):
            menu.add_command(label="复制", command=lambda: self._copy_widget_selection(widget))
            menu.add_command(label="全选", command=lambda: self._select_all_widget(widget))
        else:
            menu.add_command(label="剪切", command=lambda: self._cut_widget_selection(widget))
            menu.add_command(label="复制", command=lambda: self._copy_widget_selection(widget))
            menu.add_command(label="粘贴", command=lambda: self._paste_widget_selection(widget))
            menu.add_command(label="全选", command=lambda: self._select_all_widget(widget))
        self._text_context_menu = menu
        menu.tk_popup(event.x_root, event.y_root)
        return "break"

    def _button(self, parent, text, command, primary=False, danger=False, **kwargs):
        defaults = {
            "corner_radius": 8,
            "height": 34,
            "text_color": "#1D1D1F",
            "fg_color": "#FFFFFF",
            "hover_color": "#E8E8ED",
            "border_width": 1,
            "border_color": "#D2D2D7",
            "font": self.ui_font,
        }
        if primary:
            defaults.update({
                "fg_color": "#007AFF",
                "hover_color": "#0066D6",
                "text_color": "#FFFFFF",
                "border_width": 0,
            })
        if danger:
            defaults.update({
                "fg_color": "#FF3B30",
                "hover_color": "#D70015",
                "text_color": "#FFFFFF",
                "border_width": 0,
            })
        defaults.update(kwargs)
        return ctk.CTkButton(parent, text=text, command=command, **defaults)

    def create_entry_row(self, p, l, v, r, c):
        ctk.CTkLabel(p, text=l).grid(row=r, column=0, sticky="e", pady=2)
        var = tk.StringVar(value=str(self.settings.get(v.replace("_var", ""), "")))
        setattr(self, v, var)
        wrap = self._text_entry(p, var)
        entry = wrap.entry
        setattr(self, v.replace("_var", "_entry"), entry)
        wrap.grid(row=r, column=1, columnspan=3, sticky="ew", padx=(6, 6), pady=2)
        self._button(p, "选择...", c, width=100).grid(row=r, column=4, sticky="e", pady=2)

    def create_style_row(self, p, l1, v1, val1, l2, v2, val2, r, w1=None, w2=None, m1=None, m2=None):
        """One label/control pair on each half of a subtitle-style row."""
        ctk.CTkLabel(p, text=l1).grid(row=r, column=0, sticky="e", pady=STYLE_ROW_PADY)
        var1 = self._stored_choice_var(v1, val1, m1)
        if val1: self._combo(p, variable=var1, values=val1, **({} if w1 is None else {"width": w1})).grid(row=r, column=1, sticky="w", padx=(LABEL_GAP, 0), pady=STYLE_ROW_PADY)
        else: self._entry(p, textvariable=var1, width=w1 or 120).grid(row=r, column=1, sticky="w", padx=(LABEL_GAP, 0), pady=STYLE_ROW_PADY)
        ctk.CTkLabel(p, text=l2).grid(row=r, column=2, sticky="e", padx=10, pady=STYLE_ROW_PADY)
        var2 = self._stored_choice_var(v2, val2, m2)
        if val2: self._combo(p, variable=var2, values=val2, **({} if w2 is None else {"width": w2})).grid(row=r, column=3, sticky="w", padx=0, pady=STYLE_ROW_PADY)
        else: self._entry(p, textvariable=var2, width=w2 or 120).grid(row=r, column=3, sticky="w", padx=0, pady=STYLE_ROW_PADY)

    def _style_track_row(self, frame, row, label, prefix, font_choices, font_map,
                         color_choices, color_map, font_width=None, color_width=None):
        """One matrix row: font, size, type, text colour and stroke colour."""
        ctk.CTkLabel(frame, text=label, text_color="#1D1D1F", font=(self.ui_font[0], self.ui_font[1], "bold")).grid(row=row, column=0, sticky="e", pady=STYLE_ROW_PADY)
        self._stored_choice_var(prefix + "_font_var", font_choices, font_map)
        if prefix == "en":
            # The auto pairing resolves at burn time, so the resolved face is
            # shown beside the dropdown and follows the Chinese family.
            font_wrap = ctk.CTkFrame(frame, fg_color="transparent")
            font_wrap.grid(row=row, column=1, sticky="w", padx=(LABEL_GAP, 0), pady=STYLE_ROW_PADY)
            self.en_font_hint = ctk.CTkLabel(
                font_wrap, text="", text_color="#86868B",
                font=(self.ui_font[0], self.ui_font[1] - 1),
            )
            # Stacked, not side by side: the matrix column width is shared by
            # every track row, so the hint must not widen it.
            self._combo(font_wrap, variable=getattr(self, prefix + "_font_var"), values=font_choices, width=font_width).pack(side="top", anchor="w")
            self.en_font_hint.pack(side="top", anchor="w")
            self.cn_font_var.trace_add("write", lambda *_a: self._sync_en_font_hint())
            self.en_font_var.trace_add("write", lambda *_a: self._sync_en_font_hint())
            self._sync_en_font_hint()
        else:
            self._combo(frame, variable=getattr(self, prefix + "_font_var"), values=font_choices, width=font_width).grid(row=row, column=1, sticky="w", padx=(LABEL_GAP, 0), pady=STYLE_ROW_PADY)
        stored_size = str(self.settings.get(prefix + "_size", "")).strip()
        if not stored_size and prefix == "note":
            # Show the size the burner would derive instead of an empty box.
            try:
                cn_size = float(self.settings.get("cn_size", 60))
            except (TypeError, ValueError):
                cn_size = 60.0
            stored_size = str(max(16, int(cn_size * 0.52)))
        size_var = tk.StringVar(value=stored_size)
        setattr(self, prefix + "_size_var", size_var)
        self._size_control(frame, size_var).grid(row=row, column=2, sticky="w", padx=0, pady=STYLE_ROW_PADY)
        type_var = tk.StringVar(value=self._normalized_type(prefix))
        setattr(self, prefix + "_type_var", type_var)
        type_wrap = ctk.CTkFrame(frame, fg_color="transparent")
        type_wrap.grid(row=row, column=3, sticky="w", padx=0, pady=STYLE_ROW_PADY)
        type_checks = {}
        for key in SUBTITLE_TYPE_VALUES:
            var = tk.BooleanVar(value=key in type_var.get().split("+"))
            type_checks[key] = var
            self._checkbox_sized(
                type_wrap, TYPE_LABELS[key], var,
                width=52, checkbox_width=14, checkbox_height=14,
                font=(self.ui_font[0], self.ui_font[1] - 1),
                command=lambda changed=key: _recompute_type(changed),
            ).pack(side="left")
        setattr(self, prefix + "_type_checks", type_checks)
        self._stored_choice_var(prefix + "_color_var", color_choices, color_map)
        self._combo(frame, variable=getattr(self, prefix + "_color_var"), values=color_choices, state="readonly", width=color_width, justify="center").grid(row=row, column=4, sticky="w", padx=0, pady=STYLE_ROW_PADY)
        self._stored_choice_var(prefix + "_outline_color_var", color_choices, color_map)
        outline_combo = self._combo(frame, variable=getattr(self, prefix + "_outline_color_var"), values=color_choices, state="readonly", width=color_width, justify="center")
        outline_combo.grid(row=row, column=5, sticky="w", padx=0, pady=STYLE_ROW_PADY)

        def _recompute_type(changed=None):
            """正常 is exclusive with 斜体/加粗; 描边 combines with any of them."""
            if changed == "normal" and type_checks["normal"].get():
                type_checks["italic"].set(False)
                type_checks["bold"].set(False)
            elif changed in ("italic", "bold") and (type_checks["italic"].get() or type_checks["bold"].get()):
                type_checks["normal"].set(False)
            parts = [k for k in ("italic", "bold", "outline") if type_checks[k].get()]
            type_var.set("+".join(parts) if parts else "normal")
            # 正常 is the derived state: no italic and no bold.
            type_checks["normal"].set(not (type_checks["italic"].get() or type_checks["bold"].get()))
            # The stroke colour only means something while 描边 is ticked.
            outline_combo.configure(state="readonly" if type_checks["outline"].get() else "disabled")

        _recompute_type()
        setattr(self, prefix + "_recompute_type", _recompute_type)

    def _sub_offset_key(self, position=None):
        """Which stored offset applies: the top anchor keeps its own value."""
        pos = position or normalize_sub_position(self._choice_value("sub_position_var"))
        return "top" if pos == "top" else "edge"

    def _sync_en_font_hint(self):
        """Show which face the auto English pairing currently resolves to."""
        hint = getattr(self, "en_font_hint", None)
        if hint is None:
            return
        module = ass_module()
        if module is None or self._font_family("en_font_var") != module.EN_FONT_AUTO:
            hint.configure(text="")
            return
        paired = module.pair_en_font(self._font_family("cn_font_var"))
        hint.configure(text=f"自动 → {paired}")

    def _init_sub_offsets(self):
        """Seed the offset slider with the value stored for the active anchor."""
        self._sub_offsets = {
            "edge": _clamp_sub_bottom(self.settings.get("sub_bottom", SUB_BOTTOM_DEFAULT)),
            "top": _clamp_sub_bottom(self.settings.get("sub_top", SUB_TOP_DEFAULT)),
        }
        self._sub_offset_active_key = self._sub_offset_key()
        self.sub_bottom_var.set(self._sub_offsets[self._sub_offset_active_key])

    def _bind_sub_position_offsets(self):
        """Swap the slider's value when the anchor changes, keeping both."""
        def _swap(*_args):
            key = self._sub_offset_key()
            if key == self._sub_offset_active_key:
                return
            self._sub_offsets[self._sub_offset_active_key] = _clamp_sub_bottom(
                self.sub_bottom_var.get()
            )
            self.sub_bottom_var.set(self._sub_offsets[key])
            self._sub_offset_active_key = key

        self.sub_position_var.trace_add("write", _swap)

    def _sub_offset_settings(self):
        """Persisted offsets for both anchors, including the slider's value."""
        self._sub_offsets[self._sub_offset_active_key] = _clamp_sub_bottom(
            self.sub_bottom_var.get()
        )
        return {
            "sub_bottom": float(f"{self._sub_offsets['edge']:g}"),
            "sub_top": float(f"{self._sub_offsets['top']:g}"),
        }

    def _force_upload_value(self):
        """True for every platform, a set of platform keys, or False."""
        if self.force_upload_var.get():
            return True
        targets = set()
        if self.force_bili_var.get():
            targets.add("bilibili")
        if self.force_wechat_var.get():
            targets.add("wechat")
        if self.force_xhs_var.get():
            targets.add("xiaohongshu")
        return targets

    def _style_box_row(self, frame, row, label, box_var, opacity_key, opacity_default,
                       color_key, box_map, margin_key=None, margin_suffix="",
                       margin_range=(0, 100), margin_clamp=None, margin_default=0.0,
                       border_key=None, border_choices=None, border_map=None):
        """One row for a background box: a bare checkbox followed closely by
        opacity, colour and the vertical offset of the band it belongs to.
        The box controls stay visible (showing their defaults) but are only
        editable while the checkbox is ticked. The vertical offset positions the
        text itself, so it stays editable with or without a box."""
        ctk.CTkLabel(frame, text=label, text_color="#1D1D1F", font=(self.ui_font[0], self.ui_font[1], "bold")).grid(row=row, column=0, sticky="e", pady=STYLE_ROW_PADY)
        strip = ctk.CTkFrame(frame, fg_color="transparent")
        strip.grid(row=row, column=1, columnspan=5, sticky="w", padx=(LABEL_GAP, 0), pady=STYLE_ROW_PADY)
        for col, width in enumerate(BOX_GROUP_WIDTHS):
            strip.grid_columnconfigure(col, minsize=width)

        self._checkbox_sized(strip, "", box_var, width=BOX_GROUP_WIDTHS[0] - 6).grid(row=0, column=0, sticky="w")

        opacity_var = tk.DoubleVar(value=float(self.settings.get(opacity_key, opacity_default)))
        setattr(self, opacity_key + "_var", opacity_var)
        opacity_wrap = self._slider_control(
            strip, opacity_var, 0, 100, 0.1, lambda v: f"{v:.1f}%",
        )
        opacity_wrap.grid(row=0, column=1, sticky="w", padx=0)
        setattr(self, opacity_key + "_slider", opacity_wrap.slider)
        setattr(self, opacity_key + "_value", opacity_wrap.value)

        self._stored_choice_var(color_key + "_var", list(box_map), box_map)
        if self._choice_value(color_key + "_var") not in ass_box_color_map():
            getattr(self, color_key + "_var").set(box_map.get("Black", "Black"))
        color_combo = self._combo(
            strip, variable=getattr(self, color_key + "_var"), values=list(box_map),
            state="readonly", justify="center",
        )
        color_combo.grid(row=0, column=2, sticky="w")

        editable = [opacity_wrap.slider, color_combo]
        if border_key:
            self._stored_choice_var(border_key + "_var", border_choices, border_map)
            border_combo = self._combo(
                strip, variable=getattr(self, border_key + "_var"),
                values=border_choices, state="readonly", justify="center",
            )
            # No padx here: the column minsize already spaces it from the fill
            # colour, and the header label above must stay left-aligned.
            border_combo.grid(row=0, column=3, sticky="w")
            editable.append(border_combo)
        if margin_key:
            clamp = margin_clamp or (lambda v: float(v))
            margin_var = tk.DoubleVar(value=clamp(self.settings.get(margin_key, margin_default)))
            setattr(self, margin_key + "_var", margin_var)
            margin_wrap = self._slider_control(
                strip, margin_var, margin_range[0], margin_range[1], 0.1,
                lambda v: f"{clamp(v):.1f}%{margin_suffix}",
            )
            margin_wrap.grid(row=0, column=4, sticky="w")
            setattr(self, margin_key + "_slider", margin_wrap.slider)
            setattr(self, margin_key + "_value", margin_wrap.value)

        def _sync_enabled(*_args):
            state = "normal" if box_var.get() else "disabled"
            for widget in editable:
                widget.configure(state=state)

        box_var.trace_add("write", _sync_enabled)
        _sync_enabled()
        return strip


    def _choice_map(self, key, values):
        """Display label -> canonical value map for one dropdown's options."""
        labels = CHOICE_LABELS.get(key, {})
        return {labels.get(v, v): v for v in values}

    def _stored_choice_var(self, var_name, values, mapping=None):
        """StringVar seeded with the display label of the stored canonical value."""
        key = var_name[:-4] if var_name.endswith("_var") else var_name
        if mapping is None:
            mapping = self._choice_map(key, values or [])
        if mapping:
            self.font_family_maps[var_name] = mapping
        stored = str(self.settings.get(key, ""))
        reverse = {v: k for k, v in mapping.items()}
        display = reverse.get(stored) or mapping.get(stored) or stored
        if not display and values:
            display = values[0]
        var = tk.StringVar(value=display)
        setattr(self, var_name, var)
        return var

    def _choice_value(self, var_name):
        """Canonical value behind a dropdown's current display label."""
        return self._resolve_choice(var_name, getattr(self, var_name).get())

    def _resolve_choice(self, var_name, value):
        """Canonical value for a dropdown label; canonical values pass through."""
        maps = getattr(self, "font_family_maps", None) or {}
        return maps.get(var_name, {}).get(value, value)

    def _normalized_type(self, prefix):
        """Canonical +-joined type string for one track from stored settings."""
        module = ass_module()
        stored = str(self.settings.get(prefix + "_type", "")).strip()
        if module is None:
            return stored or ("italic+outline" if prefix == "note" else "bold")
        default = module.DEFAULT_NOTE_TYPE if prefix == "note" else module.DEFAULT_SUBTITLE_TYPE
        return module.normalize_subtitle_type(stored, default)

    def _choice_combo(self, parent, key, values, readonly=True, **kwargs):
        """Dropdown showing Chinese labels while the var keeps canonical values."""
        var = self._stored_choice_var(key + "_var", values)
        combo = self._combo(
            parent,
            variable=var,
            values=list(self.font_family_maps[key + "_var"]),
            state="readonly" if readonly else "normal",
            **kwargs,
        )
        return combo

    def _style_preview_options(self):
        """Current style settings, in the shape subtitle_preview_plan expects."""
        return {
            "mode": self._choice_value("layout_var"),
            "main_lang": self._choice_value("main_lang_var"),
            "cn_font": self._font_family("cn_font_var"),
            "en_font": self._font_family("en_font_var"),
            "cn_size": self.cn_size_var.get(),
            "en_size": self.en_size_var.get(),
            "cn_color": self._choice_value("cn_color_var"),
            "en_color": self._choice_value("en_color_var"),
            "bg_box": self.bg_box_var.get(),
            "bg_opacity": self.bg_opacity_var.get(),
            "bg_color": self._choice_value("bg_color_var"),
            "cn_type": self._choice_value("cn_type_var"),
            "en_type": self._choice_value("en_type_var"),
            "sub_bottom": self.sub_bottom_var.get(),
            "sub_position": self._choice_value("sub_position_var"),
            "cn_outline_color": self._choice_value("cn_outline_color_var"),
            "en_outline_color": self._choice_value("en_outline_color_var"),
            "note_on": True,
            "note_font": self._font_family("note_font_var"),
            "note_size": self.note_size_var.get().strip(),
            "note_type": self._choice_value("note_type_var"),
            "note_color": self._choice_value("note_color_var"),
            "note_outline_color": self._choice_value("note_outline_color_var"),
            "note_box": self.note_box_var.get(),
            "note_box_opacity": self.note_box_opacity_var.get(),
            "note_box_color": self._choice_value("note_box_color_var"),
            "note_border_color": self._choice_value("note_border_color_var"),
            "sub_border_color": self._choice_value("sub_border_color_var"),
            "note_top": self.note_top_var.get(),
        }

    def _font_family(self, var_name):
        """Canonical family behind a font dropdown's current label."""
        return self._choice_value(var_name)

    def _sync_scrollbar_visibility(self, body):
        try:
            low, high = body._parent_canvas.yview()
        except Exception:
            return
        scrollbar = body._scrollbar
        needed = (high - low) < 0.999
        if needed and not scrollbar.winfo_ismapped():
            scrollbar.grid()
        elif not needed and scrollbar.winfo_ismapped():
            scrollbar.grid_remove()

    def _watch_scrollbars(self):
        for body in (self.tab1_body, self.model_tab_body, self.style_tab_body, self.tab2_body):
            for widget in (body._parent_canvas, body._parent_frame):
                widget.bind(
                    "<Configure>",
                    lambda _event, b=body: self.root.after_idle(self._sync_scrollbar_visibility, b),
                    add=True,
                )
            body.bind(
                "<Configure>",
                lambda _event, b=body: self.root.after_idle(self._sync_scrollbar_visibility, b),
                add=True,
            )
        self.root.after(150, self._resync_scrollbars)
        self.root.bind("<ButtonRelease-1>", lambda _e: self.root.after_idle(self._resync_scrollbars), add=True)

    def _resync_scrollbars(self):
        for body in (self.tab1_body, self.tab2_body):
            self._sync_scrollbar_visibility(body)

    def _watch_style_preview(self):
        self._preview_refresh_pending = False
        for name in ("layout_var", "main_lang_var", "cn_font_var", "cn_size_var",
                     "cn_color_var", "en_font_var", "en_size_var", "en_color_var",
                     "bg_box_var", "bg_opacity_var", "bg_color_var",
                     "cn_type_var", "en_type_var", "sub_bottom_var", "sub_position_var",
                     "cn_outline_color_var", "en_outline_color_var",
                     "note_font_var", "note_size_var", "note_type_var",
                     "note_color_var", "note_outline_color_var",
                     "note_box_var", "note_box_opacity_var", "note_box_color_var",
                     "sub_border_color_var", "note_border_color_var",
                     "note_top_var", "jp_type_var", "jp_color_var",
                     "jp_outline_color_var"):
            getattr(self, name).trace_add("write", self._on_style_setting_change)

    def _on_style_setting_change(self, *_args):
        """Coalesce bursts such as slider drags into one redraw per idle pass."""
        if self._preview_refresh_pending:
            return
        self._preview_refresh_pending = True
        self.root.after_idle(self._run_preview_refresh)

    def _run_preview_refresh(self):
        self._preview_refresh_pending = False
        self._refresh_style_preview()

    def _refresh_style_preview(self):
        canvas = getattr(self, "style_preview_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        pw = getattr(self, "style_preview_width", PREVIEW_WIDTH)
        ph = getattr(self, "style_preview_height", PREVIEW_HEIGHT)
        plan = subtitle_preview_plan(pw, ph, self._style_preview_options())
        canvas.delete("all")
        self._draw_preview_backdrop(canvas, plan)
        if plan is None:
            canvas.create_text(
                pw / 2, ph / 2,
                text="预览不可用", fill="#8E8E93", font=self.ui_font,
            )
            return

        scale = ph / 1080.0
        photos = []
        entries = list(plan["lines"])
        if plan.get("note"):
            entries.append(plan["note"])
        for line in entries:
            outline = int(line.get("outline") or 0)
            photo = self._preview_text_photo(
                canvas,
                line["text"],
                line["font"],
                max(int(round(line["size"])), 6),
                bool(line.get("bold")),
                bool(line.get("italic")),
                line["color"],
                line.get("outline_color") or (0, 0, 0),
                max(1, int(round(outline * scale))) if outline else 0,
            )
            if photo is not None:
                canvas.create_image(plan["center_x"], line["center_y"], image=photo, anchor="center")
                photos.append(photo)
                continue
            # Fallback when the family cannot be resolved to a font file.
            modifiers = " ".join(
                name for name, on in (("bold", line.get("bold")), ("italic", line.get("italic"))) if on
            )
            font = (line["font"], -max(int(round(line["size"])), 1), modifiers or "normal")
            if outline:
                radius = 2 if outline >= 3 else 1
                for dx, dy in ((-radius, 0), (radius, 0), (0, -radius), (0, radius)):
                    canvas.create_text(
                        plan["center_x"] + dx, line["center_y"] + dy, text=line["text"],
                        font=font, fill=rgb_to_hex(line.get("outline_color") or (0, 0, 0)), anchor="center",
                    )
            canvas.create_text(
                plan["center_x"], line["center_y"], text=line["text"],
                font=font, fill=rgb_to_hex(line["color"]), anchor="center",
            )
        # Tk drops photos once the reference goes away.
        self._preview_text_photos = photos

    def _font_file_path(self, family):
        """Resolve a font family to a file so PIL can render it like ASS does."""
        cache = getattr(self, "_font_file_cache", None)
        if cache is None:
            cache = self._font_file_cache = {}
        if family not in cache:
            path = ""
            try:
                out = subprocess.run(
                    ["fc-match", "-f", "%{file}", str(family)],
                    capture_output=True, text=True, timeout=5,
                )
                if out.returncode == 0 and out.stdout.strip():
                    path = out.stdout.strip()
            except Exception:
                path = ""
            cache[family] = path
        return cache[family]

    def _preview_text_photo(self, canvas, text, family, size, bold, italic,
                            fill, outline, outline_width):
        """Render one preview line with PIL: shear for italic, stroke for the
        ASS outline, so the preview matches what libass will burn."""
        path = self._font_file_path(family)
        if not path:
            return None
        try:
            font = ImageFont.truetype(path, max(int(size), 6))
        except Exception:
            return None
        shear = 0.22 if italic else 0.0
        stroke = max(int(outline_width), 0)
        bold_stroke = 1 if bold else 0
        probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
        left, top, right, bottom = probe.textbbox(
            (0, 0), text, font=font, stroke_width=max(stroke, bold_stroke)
        )
        pad = max(stroke, bold_stroke) + 4
        slant = int(abs(shear) * (bottom - top)) + 2
        width = right - left + pad * 2 + slant
        height = bottom - top + pad * 2
        img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        x = pad - left + slant
        y = pad - top
        if stroke:
            draw.text((x, y), text, font=font, fill=(*outline, 255),
                      stroke_width=stroke, stroke_fill=(*outline, 255))
        draw.text((x, y), text, font=font, fill=(*fill, 255),
                  stroke_width=bold_stroke, stroke_fill=(*fill, 255))
        if shear:
            img = img.transform(
                (width, height), Image.AFFINE,
                (1, shear, -shear * (height - pad), 0, 1, 0),
                resample=Image.BICUBIC,
            )
        return ImageTk.PhotoImage(img, master=canvas)

    def _draw_preview_backdrop(self, canvas, plan):
        """Paint an interview frame, compositing the subtitle box with real alpha."""
        pw = getattr(self, "style_preview_width", PREVIEW_WIDTH)
        ph = getattr(self, "style_preview_height", PREVIEW_HEIGHT)
        base = self._preview_backdrop_image(self.preview_backdrop_var.get())
        if base is None:
            steps = 24
            for index in range(steps):
                color = mix_colors(
                    PREVIEW_BACKDROP_TOP, PREVIEW_BACKDROP_BOTTOM, index / (steps - 1)
                )
                top = ph * index // steps
                bottom = ph * (index + 1) // steps + 1
                canvas.create_rectangle(
                    0, top, pw, bottom, width=0, fill=rgb_to_hex(color)
                )
            for rect, color, opacity in self._preview_boxes(plan):
                left, top, right, bottom = rect
                backdrop = mix_colors(
                    PREVIEW_BACKDROP_TOP, PREVIEW_BACKDROP_BOTTOM,
                    ((top + bottom) / 2.0) / ph,
                )
                canvas.create_rectangle(
                    left, top, right, bottom, width=0,
                    fill=rgb_to_hex(mix_colors(backdrop, color, opacity)),
                )
            for rect, color, ring in self._preview_borders(plan):
                canvas.create_rectangle(
                    *rect, outline=rgb_to_hex(color), width=ring, fill=""
                )
            return

        frame = base.convert("RGBA")
        for rect, color, opacity in self._preview_boxes(plan):
            overlay = Image.new("RGBA", frame.size, (0, 0, 0, 0))
            ImageDraw.Draw(overlay).rectangle(
                rect,
                fill=(*color, int(round(opacity * 255))),
            )
            frame = Image.alpha_composite(frame, overlay)
        borders = self._preview_borders(plan)
        if borders:
            edge = Image.new("RGBA", frame.size, (0, 0, 0, 0))
            edge_draw = ImageDraw.Draw(edge)
            for rect, color, ring in borders:
                edge_draw.rectangle(rect, outline=(*color, 255), width=ring)
            frame = Image.alpha_composite(frame, edge)
        # Kept alive on self: Tk drops the image once the reference goes away.
        self._preview_photo = ImageTk.PhotoImage(frame.convert("RGB"), master=canvas)
        canvas.create_image(0, 0, anchor="nw", image=self._preview_photo)

    def _preview_boxes(self, plan):
        """(rect, rgb, opacity) for every translucent box the preview shows."""
        if not plan:
            return []
        boxes = []
        if plan.get("box"):
            boxes.append((
                plan["box"],
                plan.get("box_color", (16, 16, 16)),
                plan.get("box_opacity", 0.81),
            ))
        if plan.get("note_box"):
            boxes.append((
                plan["note_box"],
                plan.get("note_box_color", (16, 16, 16)),
                plan.get("note_box_opacity", 0.62),
            ))
        return boxes

    def _preview_borders(self, plan):
        """(rect, rgb, width) for every box the preview should ring."""
        if not plan:
            return []
        ring = max(1, int(plan.get("border_width") or 2))
        inset = ring / 2.0
        borders = []
        for rect_key, color_key in (("box", "box_border"), ("note_box", "note_box_border")):
            rect, color = plan.get(rect_key), plan.get(color_key)
            if rect and color:
                borders.append((
                    (rect[0] + inset, rect[1] + inset, rect[2] - inset, rect[3] - inset),
                    color,
                    ring,
                ))
        return borders

    def _preview_backdrop_image(self, mode):
        pw = getattr(self, "style_preview_width", PREVIEW_WIDTH)
        ph = getattr(self, "style_preview_height", PREVIEW_HEIGHT)
        key = (mode, pw, ph)
        cache = getattr(self, "_preview_backdrop_cache", None)
        if cache is None:
            cache = self._preview_backdrop_cache = {}
        if key not in cache:
            path = os.path.join(
                CURRENT_DIR, PREVIEW_BACKDROPS.get(mode, PREVIEW_BACKDROPS["dark"])
            )
            try:
                cache[key] = Image.open(path).convert("RGB").resize(
                    (pw, ph), Image.LANCZOS
                )
            except Exception:
                cache[key] = None
        return cache[key]

    def _on_preview_backdrop_change(self, label):
        mode = next(
            (key for key, text in PREVIEW_BACKDROP_LABELS.items() if text == label),
            "dark",
        )
        self.preview_backdrop_var.set(mode)
        self._refresh_style_preview()

    def _pipeline_stage_flags(self):
        """Return CLI flags for stages disabled in the GUI.

        With every production stage unticked and 上传 still on, the run is an
        upload-only retry. Emit --upload-only so autosub.py jumps straight to
        the existing hardsub video; the per-stage --skip-* flags alone still
        walk the downloader and every preflight check before the GUI reaches
        its own upload phase.
        """
        cutting_on = any(
            bool(getattr(self, name, None) and getattr(self, name).get())
            for name in ("remove_ads_var", "remove_sensitive_var")
        )
        production_on = (
            self.transcription_enabled_var.get()
            or self.translation_enabled_var.get()
            or self.burn_enabled_var.get()
            or cutting_on
        )
        upload_on = bool(
            getattr(self, "upload_enabled_var", None)
            and self.upload_enabled_var.get()
        )
        if not production_on and upload_on:
            return ["--upload-only"]
        flags = []
        if not self.transcription_enabled_var.get():
            flags.append("--skip-transcription")
        if not self.translation_enabled_var.get():
            flags.append("--skip-translation")
        if not self.burn_enabled_var.get():
            flags.append("--skip-burn")
        return flags

    def _history_requirements(self):
        if not self.upload_enabled_var.get():
            return []
        requirements = []
        if self.gdrive_enabled_var.get():
            requirements.append("GDrive")
        if self.bili_enabled_var.get():
            requirements.append("B站")
        if self.wechat_enabled_var.get():
            requirements.append("微信")
        return requirements

    def _persist_input_value(self, value):
        """Persist only the input field, without showing a dialog."""
        data = {}
        if os.path.exists(SETTINGS_FILE):
            try:
                with open(SETTINGS_FILE, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
            except Exception:
                data = {}
        data["input"] = value
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=4, ensure_ascii=False)
        except Exception:
            pass

    def restore_pending_input(self):
        """Leave the input box empty when the saved task is fully complete."""
        saved_input = self.input_var.get().strip()
        startup_input = select_startup_input(
            self.task_history,
            saved_input,
            self._history_requirements(),
        )
        if startup_input != self.input_var.get():
            self.input_var.set(startup_input)
        self._persist_input_value(startup_input)
        after_id = getattr(self, "_preview_load_after", None)
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
            self._preview_load_after = None
        if startup_input:
            self._preview_load_after = self.root.after(200, self._load_startup_preview)
        else:
            self._reset_preview_to_black()

    def _update_input_after_run(self, input_video):
        """Retain the attempted input for the next startup."""
        current_input = self.input_var.get().strip()
        if current_input and current_input != str(input_video):
            return
        self._persist_input_value(str(input_video))

    def _render_history_header(self):
        for col, (_key, text, _width) in enumerate(self.history_columns):
            ctk.CTkLabel(
                self.history_body,
                text=text,
                text_color="#86868B",
                font=(self.ui_font[0], self.ui_font[1] - 1, "bold"),
                anchor="w",
            ).grid(row=0, column=col * 2, sticky="ew", padx=(6, 8), pady=(8, 6))
            if col:
                # Native frame: a CTkFrame would request 200px of height and
                # stretch every row. Doubles as the column resize handle.
                rule = tk.Frame(
                    self.history_body, width=1, bg="#E5E5EA",
                    highlightthickness=0, bd=0, cursor="sb_h_double_arrow",
                )
                rule.grid(row=0, column=col * 2 - 1, sticky="ns")
                self._bind_history_rule(rule, col)
        ctk.CTkFrame(
            self.history_body, height=1, corner_radius=0, fg_color="#E5E5EA",
        ).grid(row=1, column=0, columnspan=len(self.history_columns) * 2, sticky="ew")

    def _bind_history_rule(self, rule, col):
        rule.bind("<Button-1>", lambda event, c=col: self._history_resize_start(event, c))
        rule.bind("<B1-Motion>", self._history_resize_motion)
        rule.bind("<ButtonRelease-1>", self._history_resize_stop)

    def _history_resize_start(self, event, col):
        # The rule left of column `col` resizes the column on its left, the
        # way spreadsheet and table borders behave.
        self._history_resize_col = max(0, col - 1)
        self._history_resize_x = event.x_root
        configured = self.history_body.grid_columnconfigure(self._history_resize_col * 2)["minsize"]
        self._history_resize_base = int(
            configured or self._history_col_widths.get(self._history_resize_col, 120)
        )
        # Grab so motion keeps arriving even once the pointer leaves the 1px
        # rule; released on ButtonRelease.
        try:
            event.widget.grab_set()
        except Exception:
            pass

    def _history_resize_motion(self, event):
        col = getattr(self, "_history_resize_col", None)
        if col is None:
            return
        delta = event.x_root - self._history_resize_x
        width = max(70, self._history_resize_base + delta)
        width = min(width, self._history_max_width(col))
        self.history_body.grid_columnconfigure(col * 2, minsize=width)
        self._history_col_widths[col] = width
        self.root.after_idle(self._sync_history_wraplengths)

    def _sync_history_wraplengths(self):
        """Wrap each cell to its column's real width: one line while the
        column is wide enough, wrapping only once the text no longer fits."""
        for col, cells in self._history_cells.items():
            if not cells:
                continue
            try:
                width = cells[0].winfo_width()
            except Exception:
                continue
            if width <= 1:
                continue
            wrap = max(60, width - 14)
            for cell in cells:
                if int(cell.cget("wraplength")) != wrap:
                    cell.configure(wraplength=wrap)

    def _history_max_width(self, col):
        """Cap a dragged column so the stretchy last column keeps its minimum
        and the table's right border stays on the canvas edge."""
        last = len(self.history_columns) - 1
        if col == last:
            return 10 ** 6
        try:
            available = self.history_body.winfo_width()
        except Exception:
            available = 0
        if available <= 1:
            return 10 ** 6
        others = sum(
            self._history_col_widths.get(index, 120)
            for index in range(len(self.history_columns))
            if index not in (col, last)
        )
        rules = len(self.history_columns) - 1
        keep = self.history_columns[last][2]
        return max(70, available - others - rules - keep)

    def _history_resize_stop(self, event):
        self._history_resize_col = None
        try:
            event.widget.grab_release()
        except Exception:
            pass

    def _render_history_row(self, row, record):
        values = (
            record["updated_at"],
            record["name"],
            record["source"] or record["workdir"],
            "、".join(record["completed"]) or "无",
            "、".join(record["missing"]) or "无",
        )
        self._history_row_texts[row] = values
        cells = []
        for col, value in enumerate(values):
            label = ctk.CTkLabel(
                self.history_body,
                text=str(value),
                text_color="#1D1D1F",
                font=self.ui_font,
                anchor="nw",
                justify="left",
                wraplength=max(60, self._history_col_widths.get(col, 120) - 14),
            )
            label.grid(row=row, column=col * 2, sticky="ew", padx=(6, 8), pady=5)
            cells.append(label)
            self._history_cells.setdefault(col, []).append(label)
            if col:
                rule = tk.Frame(
                    self.history_body, width=1, bg="#EFEFF2",
                    highlightthickness=0, bd=0, cursor="sb_h_double_arrow",
                )
                rule.grid(row=row, column=col * 2 - 1, sticky="ns")
                self._bind_history_rule(rule, col)
        for col, cell in enumerate(cells):
            text = str(values[col])
            cell.bind("<Button-1>", lambda _e, r=row, t=text: self._select_history_row(r, t))
            cell.bind("<Button-3>", lambda e, r=row, t=text: self._history_right_click(e, r, t))
            cell.bind("<Control-c>", lambda _e, t=text: self._copy_to_clipboard(t))
            cell.bind("<Command-c>", lambda _e, t=text: self._copy_to_clipboard(t))
        # Internal grid line closing the row, matching the header separator.
        ctk.CTkFrame(
            self.history_body, height=1, corner_radius=0, fg_color="#EFEFF2",
        ).grid(row=row + 1, column=0, columnspan=len(self.history_columns) * 2, sticky="ew")
        self._history_rows.append((row, cells))

    def _build_history_menu(self, row, text):
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="复制单元格", command=lambda: self._copy_to_clipboard(text))
        menu.add_command(
            label="复制整行",
            command=lambda: self._copy_to_clipboard(" | ".join(self._history_row_texts.get(row, ()))),
        )
        menu.add_command(label="载入选中输入", command=self.load_selected_history_input)
        return menu

    def _history_right_click(self, event, row, text):
        self._select_history_row(row, text)
        menu = self._build_history_menu(row, text)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _copy_to_clipboard(self, text):
        value = str(text)
        self._history_clip = value
        self.root.clipboard_clear()
        self.root.clipboard_append(value)

    def _history_copy_shortcut(self, _event=None):
        focus = self.root.focus_get()
        if focus is not None and focus.__class__.__name__ in ("Entry", "Text", "CTkEntry", "CTkComboBox"):
            return None
        if self.notebook.get() != "历史":
            return None
        if getattr(self, "_history_clip", None):
            self.root.clipboard_clear()
            self.root.clipboard_append(self._history_clip)
        return "break"

    def _select_history_row(self, row, text=None):
        self._history_selected = (row - 2) // 2
        if text is not None:
            self._history_clip = str(text)
        for target, cells in self._history_rows:
            fill = "#E8F0FF" if target == row else "#FFFFFF"
            for cell in cells:
                cell.configure(fg_color=fill)

    def refresh_history(self):
        base_dirs = [
            BASE_OUTPUT_DIR,
            os.path.join(CURRENT_DIR, "Projects"),
            os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(CURRENT_DIR))),
                "Projects",
            ),
        ]
        custom_output = self.output_dir_var.get().strip()
        if custom_output:
            custom_output = os.path.abspath(custom_output)
            base_dirs.append(custom_output)
        base_dirs = list(dict.fromkeys(base_dirs))

        scanned_records = []
        for base_dir in base_dirs:
            scanned_records.extend(scan_task_history(base_dir))

        self.task_history = merge_history_records(
            load_history_index(),
            scanned_records,
        )[:300]
        save_history_index(self.task_history)

        for child in self.history_body.winfo_children():
            child.destroy()
        self._history_rows = []
        self._history_row_texts = {}
        self._history_cells = {}
        self._history_selected = None
        for col, width in self._history_col_widths.items():
            self.history_body.grid_columnconfigure(col * 2, minsize=width)
        self._render_history_header()
        # Rendering is widget-per-cell, so cap the visible rows; the full
        # record list stays available for selection and export.
        visible = self.task_history[:HISTORY_VISIBLE_ROWS]
        for index, record in enumerate(visible):
            # Data rows and their closing grid lines alternate, so each record
            # owns two grid rows.
            self._render_history_row(2 + 2 * index, record)
        if not visible:
            ctk.CTkLabel(
                self.history_body,
                text="暂无历史记录",
                text_color="#86868B",
                font=self.ui_font,
                anchor="w",
            ).grid(row=2, column=0, columnspan=len(self.history_columns) * 2, sticky="w", padx=10, pady=18)
        if len(self.task_history) > len(visible):
            ctk.CTkLabel(
                self.history_body,
                text=f"仅显示最近 {len(visible)} 条，共 {len(self.task_history)} 条记录",
                text_color="#86868B",
                font=(self.ui_font[0], self.ui_font[1] - 1),
                anchor="w",
            ).grid(
                row=2 + 2 * len(visible), column=0,
                columnspan=len(self.history_columns) * 2, sticky="w", padx=10, pady=6,
            )
        self.root.after_idle(self._sync_history_wraplengths)

    def load_selected_history_input(self):
        index = self._history_selected
        if index is None or index >= len(self.task_history):
            return
        record = self.task_history[index]
        value = _history_input_value(record)
        if not value:
            messagebox.showwarning(
                "找不到源视频",
                "这条历史记录没有记录原始输入，项目文件夹里也没有视频文件。\n"
                "请重新选择视频文件后再运行。",
            )
            return
        self._input_interacted = True
        self.input_var.set(value)
        self._persist_input_value(value)
        self.notebook.select(self.tab1)
        return value

    def browse_video(self):
        f = filedialog.askopenfilename()
        if f:
            self._input_interacted = True
            self.input_var.set(f)
            self._queue_preview_load()

    def _browse_transcription_model(self):
        """Pick a local faster-whisper / MLX model directory as a custom model."""
        path = filedialog.askdirectory(title="选择本地 Whisper / MLX 模型目录")
        if path:
            self._add_custom_local_model(path)
            self.whisper_var.set(path)

    def _init_asr_state(self):
        if getattr(self, "_asr_state_initialized", False):
            return
        self._asr_state_initialized = True
        self._syncing_asr_vars = False

        configured_model = str(self.settings.get("model", "large-v2") or "large-v2").strip()
        if self.settings.get("quick") and configured_model != "source-subs":
            configured_model = "source-subs"

        saved_custom = self.settings.get("custom_transcription_models") or []
        self.custom_transcription_models = []
        for item in saved_custom:
            val = str(item or "").strip()
            if val and val not in self.custom_transcription_models:
                self.custom_transcription_models.append(val)

        self.cached_local_models = discover_cached_local_models()
        self.local_subtitle_var = tk.StringVar(
            value=str(self.settings.get("local_subtitle_path", "")).strip()
        )
        self.asr_api_base_var = tk.StringVar(
            value=str(self.settings.get("asr_api_base", "")).strip()
        )
        self.asr_api_key_var = tk.StringVar(
            value=self.load_api_key("ASR", env_key="ASR_API_KEY")
        )

        saved_cat = self.settings.get("asr_category")
        init_cat = infer_asr_category(
            configured_model, saved_cat, self.local_subtitle_var.get()
        )
        self.asr_category_var = tk.StringVar(value=init_cat)

        fallback_raw = str(self.settings.get("source_fallback_model", "large-v2") or "large-v2").strip()
        self.source_fallback_model_var = tk.StringVar(
            value=transcription_model_label(fallback_raw)
        )

        cloud_raw = str(self.settings.get("cloud_asr_model", "") or "").strip()
        if not cloud_raw and transcription_model_value(configured_model).lower().startswith("openai:"):
            cloud_raw = configured_model
        cloud_lbl = transcription_model_label(cloud_raw or "openai:whisper-1")
        if not cloud_lbl:
            cloud_lbl = "云端 OpenAI whisper-1"
        self.cloud_asr_model_var = tk.StringVar(value=cloud_lbl)

        local_raw = str(self.settings.get("local_asr_model", "") or "").strip()
        if not local_raw and infer_asr_category(configured_model) == "local":
            local_raw = configured_model
        local_lbl = transcription_model_label(local_raw or "large-v2")
        if local_lbl and local_lbl not in LOCAL_TRANSCRIPTION_MODEL_CHOICES:
            if local_lbl not in self.custom_transcription_models:
                self.custom_transcription_models.append(local_lbl)
        self.local_asr_model_var = tk.StringVar(value=local_lbl or "large-v2")

        self.whisper_var = tk.StringVar(value=transcription_model_label(configured_model))
        self._sync_effective_whisper_var()

        self.asr_category_var.trace_add("write", self._on_structured_asr_change)
        self.local_asr_model_var.trace_add("write", self._on_structured_asr_change)
        self.cloud_asr_model_var.trace_add("write", self._on_structured_asr_change)
        self.source_fallback_model_var.trace_add("write", self._on_structured_asr_change)
        self.local_subtitle_var.trace_add("write", self._on_structured_asr_change)
        self.asr_api_base_var.trace_add("write", lambda *_a: self._sync_asr_env())
        self.asr_api_key_var.trace_add("write", lambda *_a: self._refresh_asr_status_labels())
        self.whisper_var.trace_add("write", self._on_legacy_whisper_write)

    def _local_model_choices(self):
        choices = list(LOCAL_TRANSCRIPTION_MODEL_CHOICES)
        for item in getattr(self, "custom_transcription_models", []):
            lbl = transcription_model_label(item)
            if lbl and lbl not in choices:
                choices.append(lbl)
        cur = getattr(self, "local_asr_model_var", None)
        cur_val = cur.get().strip() if cur else ""
        if cur_val and cur_val not in choices:
            choices.append(cur_val)
        return choices

    def _sync_effective_whisper_var(self):
        if getattr(self, "_syncing_asr_vars", False):
            return
        self._syncing_asr_vars = True
        try:
            cat = self.asr_category_var.get()
            if cat == "cloud":
                eff = transcription_model_label(
                    format_cloud_model_value(self.cloud_asr_model_var.get())
                )
            elif cat == "source":
                eff = SOURCE_SUBTITLE_MODEL_LABEL
            else:
                eff = self.local_asr_model_var.get().strip() or "large-v2"
            if self.whisper_var.get() != eff:
                self.whisper_var.set(eff)
        finally:
            self._syncing_asr_vars = False

    def _on_structured_asr_change(self, *_args):
        self._sync_effective_whisper_var()
        self._refresh_asr_status_labels()
        if hasattr(self, "classic_asr_cat_var"):
            target_lbl = ASR_CATEGORY_LABELS.get(self.asr_category_var.get(), "本地模型")
            if self.classic_asr_cat_var.get() != target_lbl:
                self.classic_asr_cat_var.set(target_lbl)
            self._render_classic_asr_category()

    def _on_legacy_whisper_write(self, *_args):
        if getattr(self, "_syncing_asr_vars", False):
            return
        self._syncing_asr_vars = True
        try:
            raw = self.whisper_var.get().strip()
            cat = infer_asr_category(raw)
            if cat == "cloud":
                self.asr_category_var.set("cloud")
                self.cloud_asr_model_var.set(transcription_model_label(raw))
            elif cat == "source":
                self.asr_category_var.set("source")
            else:
                self.asr_category_var.set("local")
                lbl = transcription_model_label(raw) or "large-v2"
                if lbl not in LOCAL_TRANSCRIPTION_MODEL_CHOICES and lbl not in self.custom_transcription_models:
                    self.custom_transcription_models.append(lbl)
                    self._refresh_local_model_combos()
                self.local_asr_model_var.set(lbl)
        finally:
            self._syncing_asr_vars = False
        self._refresh_asr_status_labels()

    def _local_model_status_text(self, label_or_val):
        canon = transcription_model_value(str(label_or_val or "").strip()).strip()
        lower = canon.lower()
        is_mlx = lower.startswith("mlx:") or lower.startswith("mlx-community/") or (
            os.path.isdir(canon)
            and os.path.exists(os.path.join(canon, "config.json"))
            and not os.path.exists(os.path.join(canon, "model.bin"))
        )
        engine_label = "MLX Apple Silicon" if is_mlx else "Faster-Whisper"
        cached = (
            canon in getattr(self, "cached_local_models", set())
            or os.path.isdir(canon)
        )
        cache_state = "已缓存于本机" if cached else "首次运行自动下载"
        return f"{cache_state} · {engine_label}"

    def _cloud_asr_key_status_text(self):
        key = self.asr_api_key_var.get().strip() if hasattr(self, "asr_api_key_var") else ""
        if key:
            return "已配置独立 ASR API Key"
        openai_key = self.load_api_key("OpenAI", env_key="OPENAI_API_KEY")
        if openai_key:
            return "留空：将自动复用已保存的 OpenAI API Key"
        return "未配置 API Key，请在此填写或先配置 OpenAI API Key"

    def _refresh_asr_status_labels(self):
        if hasattr(self, "local_asr_status_label"):
            try:
                self.local_asr_status_label.configure(
                    text=self._local_model_status_text(self.local_asr_model_var.get())
                )
            except Exception:
                pass
        if hasattr(self, "cloud_asr_status_label"):
            try:
                self.cloud_asr_status_label.configure(
                    text=self._cloud_asr_key_status_text()
                )
            except Exception:
                pass
        cur_local = self.local_asr_model_var.get().strip()
        is_custom = cur_local in getattr(self, "custom_transcription_models", [])
        for btn_name in ("classic_remove_model_btn", "studio_remove_model_btn"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                try:
                    btn.configure(state="normal" if is_custom else "disabled")
                except Exception:
                    pass

    def _refresh_local_model_combos(self):
        values = self._local_model_choices()
        for combo_name in ("whisper_combo", "source_fallback_combo"):
            combo = getattr(self, combo_name, None)
            if combo is not None:
                try:
                    combo.configure(values=values)
                except Exception:
                    pass

    def _add_custom_local_model(self, raw_spec, engine_hint="auto"):
        spec = str(raw_spec or "").strip()
        if not spec:
            return False
        if (
            engine_hint == "mlx"
            and not spec.lower().startswith(("mlx:", "mlx-community/"))
            and not os.path.isdir(spec)
        ):
            spec = f"mlx:{spec}"
        lbl = transcription_model_label(spec)
        if lbl not in LOCAL_TRANSCRIPTION_MODEL_CHOICES and lbl not in self.custom_transcription_models:
            self.custom_transcription_models.append(lbl)
        self.cached_local_models = discover_cached_local_models()
        self._refresh_local_model_combos()
        self.asr_category_var.set("local")
        self.local_asr_model_var.set(lbl)
        self._refresh_asr_status_labels()
        return True

    def _remove_custom_local_model(self):
        cur = self.local_asr_model_var.get().strip()
        if cur in self.custom_transcription_models:
            self.custom_transcription_models.remove(cur)
            self._refresh_local_model_combos()
            self.local_asr_model_var.set("large-v2")
            self._refresh_asr_status_labels()
            return True
        return False

    def _open_add_local_model_dialog(self):
        dlg = ctk.CTkToplevel(self.root)
        dlg.title("添加本地模型")
        dlg.geometry("460x240")
        dlg.transient(self.root)
        dlg.grab_set()

        wrap = ctk.CTkFrame(dlg, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=18, pady=16)

        ctk.CTkLabel(wrap, text="模型目录路径 或 HuggingFace 模型 ID：").pack(anchor="w")
        path_var = tk.StringVar()
        row = ctk.CTkFrame(wrap, fg_color="transparent")
        row.pack(fill="x", pady=(6, 10))
        entry = self._text_entry(
            row, path_var, width=320, placeholder_text="例如 mlx-community/whisper-small-mlx 或本地目录"
        )
        entry.pack(side="left", fill="x", expand=True)

        def _pick_dir():
            picked = filedialog.askdirectory(
                parent=dlg, title="选择本地 CTranslate2 / MLX 模型目录"
            )
            if picked:
                path_var.set(picked)

        self._button(row, "浏览目录...", _pick_dir, width=92).pack(side="left", padx=(8, 0))

        ctk.CTkLabel(wrap, text="推理后端：").pack(anchor="w")
        engine_var = tk.StringVar(value="自动识别 / Faster-Whisper")
        engine_combo = self._combo(
            wrap,
            variable=engine_var,
            values=["自动识别 / Faster-Whisper", "MLX (Apple Silicon)"],
            width=260,
        )
        engine_combo.pack(anchor="w", pady=(6, 12))

        btns = ctk.CTkFrame(wrap, fg_color="transparent")
        btns.pack(fill="x", side="bottom")

        def _confirm():
            val = path_var.get().strip()
            if not val:
                messagebox.showwarning("提示", "请先输入模型 ID 或选择本地模型目录", parent=dlg)
                return
            hint = "mlx" if "MLX" in engine_var.get() else "auto"
            self._add_custom_local_model(val, engine_hint=hint)
            dlg.destroy()

        self._button(btns, "取消", dlg.destroy, width=80).pack(side="right")
        self._button(btns, "添加", _confirm, width=90).pack(side="right", padx=(0, 8))

    def _browse_local_subtitle(self):
        picked = filedialog.askopenfilename(
            title="选择本地字幕文件",
            filetypes=[("字幕文件", "*.srt *.vtt"), ("所有文件", "*.*")],
        )
        if picked:
            self.asr_category_var.set("local_srt")
            self.local_subtitle_var.set(picked)

    def _save_asr_api_key(self):
        new_val = self.asr_api_key_var.get().strip() if hasattr(self, "asr_api_key_var") else ""
        if not new_val:
            messagebox.showwarning("警告", "请输入有效的云端 ASR API Key")
            return
        if re.match(r"^\*+$", new_val):
            messagebox.showinfo("信息", "ASR API Key 未改变，无需保存")
            return
        env_path = self.get_project_env_path()
        try:
            content = ""
            if os.path.exists(env_path):
                with open(env_path, "r", encoding="utf-8") as f:
                    content = f.read()
            regex = re.compile(r"^ASR_API_KEY=.*", re.M)
            if regex.search(content):
                new_content = regex.sub(f"ASR_API_KEY={new_val}", content)
            else:
                prefix = "\n" if content and not content.endswith("\n") else ""
                new_content = content + f"{prefix}ASR_API_KEY={new_val}"
            os.makedirs(os.path.dirname(env_path), exist_ok=True)
            with open(env_path, "w", encoding="utf-8") as f:
                f.write(new_content.strip() + "\n")
            os.environ["ASR_API_KEY"] = new_val
            self._refresh_asr_status_labels()
            messagebox.showinfo("成功", "云端 ASR API Key 已保存至统一 .env 文件")
        except Exception as e:
            messagebox.showerror("错误", f"保存 ASR API Key 失败: {e}")

    def _sync_asr_env(self):
        base_val = self.asr_api_base_var.get().strip() if hasattr(self, "asr_api_base_var") else ""
        if base_val:
            os.environ["ASR_API_BASE"] = base_val
        else:
            os.environ.pop("ASR_API_BASE", None)
        key_val = self.asr_api_key_var.get().strip() if hasattr(self, "asr_api_key_var") else ""
        if key_val and not re.match(r"^\*+$", key_val):
            os.environ["ASR_API_KEY"] = key_val
        elif not os.environ.get("ASR_API_KEY") and not os.environ.get("OPENAI_API_KEY"):
            fallback_openai = self.load_api_key("OpenAI", env_key="OPENAI_API_KEY")
            if fallback_openai:
                os.environ["OPENAI_API_KEY"] = fallback_openai

    def _on_classic_asr_seg_select(self, label):
        cat = ASR_LABEL_TO_CATEGORY.get(label, "local")
        if self.asr_category_var.get() != cat:
            self.asr_category_var.set(cat)
        self._render_classic_asr_category()

    def _render_classic_asr_category(self):
        if not hasattr(self, "classic_asr_panels"):
            return
        cat = self.asr_category_var.get()
        for key, panel in self.classic_asr_panels.items():
            if key == cat:
                if panel.winfo_manager() != "pack":
                    panel.pack(fill="x", expand=True)
            elif panel.winfo_manager() == "pack":
                panel.pack_forget()
        if hasattr(self, "classic_multilang_cb"):
            if cat in ("local", "source"):
                if self.classic_multilang_cb.winfo_manager() != "grid":
                    self.classic_multilang_cb.grid(
                        row=2, column=3, columnspan=2, sticky="w", padx=(16, 0), pady=FIELD_ROW_PADY
                    )
            elif self.classic_multilang_cb.winfo_manager() == "grid":
                self.classic_multilang_cb.grid_remove()
        self._refresh_asr_status_labels()

    def _download_time_args(self):
        """Return the persisted start/end values as autosub.py CLI flags."""
        args = []
        start = self.download_start_var.get().strip()
        end = self.download_end_var.get().strip()
        if start:
            args.extend(["--start", start])
        if end:
            args.extend(["--end", end])
        return args

    def _on_preview_position(self, seconds):
        self.preview_position_var.set(format_preview_time(seconds))
        if self.preview_playing and self._player_proc is not None:
            self._queue_player_restart(seconds)
            return
        if self.preview_playing and self.preview_play_timer is not None:
            self.preview_play_base = seconds
        self._queue_preview_frame(seconds)

    def _on_preview_range(self, start, end):
        self.download_start_var.set(format_preview_time(start))
        self.download_end_var.set(format_preview_time(end))

    def clear_preview_range(self):
        self.download_start_var.set("")
        self.download_end_var.set("")
        if self.preview_duration > 0:
            self.video_range.set_range(0.0, self.preview_duration)
        self.preview_status_var.set("区间已清空")

    def _sync_preview_range_from_inputs(self, *_args):
        if self.preview_duration <= 0:
            return
        start = parse_preview_time(self.download_start_var.get())
        end = parse_preview_time(self.download_end_var.get())
        if end <= 0:
            end = self.preview_duration
        self.video_range.set_range(start, end)

    def toggle_preview_play(self):
        if "c-span.org" in (self.preview_source or "").lower():
            proc = self.preview_player_proc
            if proc is not None and proc.poll() is None:
                if self.preview_playing:
                    if ProcessTree.suspend(proc.pid):
                        self._set_play_state(False)
                        self.preview_status_var.set("已暂停")
                else:
                    if ProcessTree.resume(proc.pid):
                        self._set_play_state(True)
                        self.preview_status_var.set("播放中")
                return
            if not self.preview_source:
                messagebox.showwarning("警告", "请先载入视频预览")
                return
            self.preview_status_var.set("启动播放")
            threading.Thread(
                target=self._start_cspan_player_worker,
                daemon=True,
            ).start()
            return

        if not self.preview_source or self.preview_duration <= 0:
            messagebox.showwarning("警告", "请先载入视频预览")
            return
        if self.preview_playing:
            self._pause_preview_playback()
        else:
            self._start_preview_playback()

    def _pause_preview_playback(self):
        if self.preview_play_timer is not None:
            try:
                self.root.after_cancel(self.preview_play_timer)
            except Exception:
                pass
        self.preview_play_timer = None
        self.preview_play_base = self.video_range.position
        self._player_kill()
        self._set_play_state(False)
        self.preview_status_var.set("已暂停")

    def _start_preview_playback(self):
        base = self.video_range.position
        if base >= self.preview_duration - 0.2:
            base = 0.0
            self.video_range.set_position(base)
        self.preview_play_base = base
        self._player_launch(base)
        self._set_play_state(True)
        self.preview_status_var.set("播放中")

    def _player_launch(self, position):
        """One ffmpeg process streaming MJPEG frames keeps playback smooth."""
        if self.preview_play_timer is not None:
            try:
                self.root.after_cancel(self.preview_play_timer)
            except Exception:
                pass
            self.preview_play_timer = None
        self._player_kill()
        height = int(self.preview_view_height) // 2 * 2
        cmd = [
            FFMPEG_EXE,
            "-hide_banner",
            "-loglevel", "error",
            "-ss", f"{position:.3f}",
            "-i", self.preview_direct_url or self.preview_source,
            "-vf", f"scale={VIDEO_PREVIEW_WIDTH}:{height},fps={self._player_fps}",
            "-f", "image2pipe",
            "-vcodec", "mjpeg",
            "-q:v", "4",
            "-",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as exc:
            self.preview_status_var.set("播放失败")
            self.log(f"⚠️ 视频播放失败: {exc}")
            return
        self._player_proc = proc
        self._audio_launch(self.preview_direct_url or self.preview_source, position)
        self._player_frames = deque()
        self._player_displayed = 0
        self._player_current = None
        self.preview_play_started = time.monotonic()
        self._player_eof = False
        threading.Thread(
            target=self._player_reader, args=(proc,), daemon=True
        ).start()
        self._schedule_display_tick()

    def _player_reader(self, proc):
        buffer = b""
        try:
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    break
                buffer += chunk
                while True:
                    start = buffer.find(b"\xff\xd8")
                    if start < 0:
                        buffer = b""
                        break
                    end = buffer.find(b"\xff\xd9", start)
                    if end < 0:
                        buffer = buffer[start:]
                        break
                    self._player_frames.append((self._player_displayed_reader(), buffer[start:end + 2]))
                    buffer = buffer[end + 2:]
        except Exception:
            pass
        finally:
            self._player_eof = True

    def _schedule_display_tick(self):
        self.preview_play_timer = self.root.after(
            int(1000 / self._player_fps), self._display_tick
        )

    def _display_tick(self):
        self.preview_play_timer = None
        if not self.preview_playing:
            return
        elapsed = time.monotonic() - self.preview_play_started
        position = min(self.preview_duration - 0.05, self.preview_play_base + elapsed)
        target = int(elapsed * self._player_fps)
        frames = self._player_frames
        current = self._player_current
        while frames and frames[0][0] <= target:
            current = frames.popleft()
        if current is not None and current is not self._player_current:
            self._player_current = current
            self._show_player_frame(current[1])
        self.video_range.set_position(position)
        self.preview_position_var.set(format_preview_time(position))
        if position >= self.preview_duration - 0.1:
            self._player_finished()
            return
        if self._player_eof and not frames and current is None:
            self._player_finished()
            self.preview_status_var.set("播放失败")
            return
        self._schedule_display_tick()

    def _player_displayed_reader(self):
        self._player_displayed += 1
        return self._player_displayed - 1

    def _show_player_frame(self, data):
        try:
            with Image.open(io.BytesIO(data)) as image:
                image = image.convert("RGB")
                image.load()
                self._preview_base_image = image
                self.preview_photo = ctk.CTkImage(
                    light_image=image,
                    dark_image=image,
                    size=image.size,
                )
            self.preview_image_label.configure(image=self.preview_photo, text="")
        except Exception:
            pass

    def _player_finished(self):
        self._player_kill()
        self._set_play_state(False)
        self.preview_status_var.set("")

    def _current_preview_playback_position(self):
        if self.preview_playing and self.preview_duration > 0:
            elapsed = max(0.0, time.monotonic() - self.preview_play_started)
            return min(max(0.0, self.preview_duration - 0.05), self.preview_play_base + elapsed)
        return max(0.0, float(self.video_range.position))

    def _sync_preview_volume_ui(self):
        muted = bool(self.preview_muted_var.get())
        try:
            vol = max(0.0, min(100.0, float(self.preview_volume_var.get())))
        except (TypeError, ValueError):
            vol = 80.0
        eff_muted = muted or vol <= 0.5
        btn = getattr(self, "preview_mute_btn", None)
        if btn is not None:
            btn.configure(text="静音" if eff_muted else "声音")
        lbl = getattr(self, "preview_volume_label", None)
        if lbl is not None:
            lbl.configure(text="0%" if muted else f"{int(round(vol))}%")

    def _toggle_preview_mute(self):
        self.preview_muted_var.set(not bool(self.preview_muted_var.get()))
        self._sync_preview_volume_ui()
        if self.preview_playing:
            self._restart_audio_at_current()

    def _on_preview_volume_change(self, value):
        try:
            vol = max(0.0, min(100.0, float(value)))
        except (TypeError, ValueError):
            vol = 80.0
        if abs(float(self.preview_volume_var.get()) - vol) > 0.01:
            self.preview_volume_var.set(vol)
        if vol > 0.5 and self.preview_muted_var.get():
            self.preview_muted_var.set(False)
        self._sync_preview_volume_ui()
        if self.preview_playing:
            after_id = getattr(self, "_audio_restart_after", None)
            if after_id is not None:
                try:
                    self.root.after_cancel(after_id)
                except Exception:
                    pass
            self._audio_restart_after = self.root.after(150, self._restart_audio_at_current)

    def _restart_audio_at_current(self):
        self._audio_restart_after = None
        self._audio_kill()
        if not self.preview_playing:
            return
        source = self.preview_direct_url or self.preview_source
        self._audio_launch(source, self._current_preview_playback_position())

    def _audio_launch(self, source, position):
        """Play audio via macOS CoreAudio (FFmpeg audiotoolbox) alongside MJPEG frames."""
        muted = bool(self.preview_muted_var.get())
        try:
            vol = max(0.0, min(100.0, float(self.preview_volume_var.get())))
        except (TypeError, ValueError):
            vol = 80.0
        if sys.platform != "darwin" or not source or muted or vol <= 0.5:
            self._audio_kill()
            return
        cmd = [
            FFMPEG_EXE,
            "-hide_banner",
            "-loglevel", "error",
            "-ss", f"{position:.3f}",
            "-i", source,
            "-vn",
            "-af", f"volume={vol / 100.0:.3f}",
            "-ac", "2",
            "-ar", "44100",
            "-f", "audiotoolbox",
            "-",
        ]
        try:
            self._audio_proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception:
            self._audio_proc = None

    def _audio_kill(self):
        after_id = getattr(self, "_audio_restart_after", None)
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
            self._audio_restart_after = None
        proc = getattr(self, "_audio_proc", None)
        self._audio_proc = None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass

    def _player_kill(self):
        self._audio_kill()
        proc = getattr(self, "_player_proc", None)
        self._player_proc = None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass

    def _queue_player_restart(self, seconds):
        if self._player_restart_after is not None:
            try:
                self.root.after_cancel(self._player_restart_after)
            except Exception:
                pass
        self._player_restart_after = self.root.after(
            250, lambda: self._restart_player_at(seconds)
        )

    def _restart_player_at(self, seconds):
        self._player_restart_after = None
        if not self.preview_playing:
            return
        self.preview_play_base = seconds
        self._player_launch(seconds)

    def _start_cspan_player_worker(self):
        """C-SPAN HLS rejects ffmpeg/ffplay, so play it in a Chrome window."""
        try:
            from playwright.sync_api import sync_playwright

            pw = sync_playwright().start()
            browser = pw.chromium.launch(headless=False, channel="chrome")
            page = browser.new_page()
            for pattern in (
                "**redirector.gvt1.com**",
                "**googleads**",
                "**doubleclick**",
            ):
                page.route(pattern, lambda route: route.abort())
            page.goto(self.preview_source, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(6000)
            try:
                page.get_by_role("button", name="Accept Cookies").click(timeout=5000)
            except Exception:
                pass
            page.wait_for_timeout(2000)
            page.locator(".jwplayer").first.click()
            position = max(0.0, min(self.preview_duration, self.video_range.position))
            if position > 1:
                try:
                    page.evaluate(
                        "(t) => window.jwplayer && jwplayer().seek(t)", position
                    )
                except Exception:
                    pass
            proc = getattr(browser, "process", None)
            self.root.after(
                0,
                lambda: self._cspan_player_ready(pw, browser, proc),
            )
            while browser.is_connected():
                time.sleep(1)
            self.root.after(0, lambda: self._cspan_player_closed(browser))
        except Exception as exc:
            message = str(exc)
            self.root.after(0, lambda: self._cspan_player_failed(message))

    def _cspan_player_ready(self, pw, browser, proc):
        self.preview_pw = pw
        self.preview_browser = browser
        self.preview_player_proc = proc
        if proc is not None:
            self._register_process(proc)
        self._set_play_state(True)
        self.preview_status_var.set("播放中")

    def _cspan_player_closed(self, browser):
        if getattr(self, "preview_browser", None) is browser:
            self._stop_preview_player()

    def _cspan_player_failed(self, message):
        self.preview_status_var.set("播放失败")
        self.log(f"⚠️ 视频播放失败: {message}")

    def _stop_preview_player(self):
        if self.preview_play_timer is not None:
            try:
                self.root.after_cancel(self.preview_play_timer)
            except Exception:
                pass
        self.preview_play_timer = None
        self._player_kill()
        self._player_frames.clear()
        self._player_eof = True
        proc = self.preview_player_proc
        browser = getattr(self, "preview_browser", None)
        pw = getattr(self, "preview_pw", None)
        self.preview_player_proc = None
        self.preview_browser = None
        self.preview_pw = None
        self._set_play_state(False)
        if proc is not None and proc.poll() is None:
            try:
                ProcessTree.kill(proc.pid)
            except Exception:
                pass
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        if pw is not None:
            try:
                pw.stop()
            except Exception:
                pass

    def load_video_preview(self):
        self._stop_preview_player()
        source = self.input_var.get().strip()
        if not source:
            messagebox.showwarning("警告", "请输入视频 URL 或文件")
            return
        self.preview_generation += 1
        generation = self.preview_generation
        cookies = self._choice_value("cookies_var").strip()
        if cookies == "local":
            cookies = self.cookies_path_var.get().strip()
        self.preview_status_var.set("载入中")
        threading.Thread(
            target=self._load_preview_worker,
            args=(source, cookies, generation),
            daemon=True,
        ).start()

    def _load_preview_worker(self, source, cookies, generation):
        try:
            if source.startswith(("http://", "https://")):
                duration_text = self._vdown_output(source, cookies, "--get-duration")
                duration = self._parse_duration_text(duration_text)
                try:
                    direct_url = self._vdown_output(source, cookies, "--get-preview-url")
                    if not direct_url.startswith(("http://", "https://")):
                        direct_url = source
                except Exception:
                    direct_url = source
            else:
                if not os.path.isfile(source):
                    raise ValueError("视频文件不存在")
                duration = self._local_video_duration(source)
                direct_url = None
            if duration <= 0:
                raise ValueError("无法读取视频时长")
            self.root.after(
                0,
                lambda: self._preview_source_loaded(
                    source, direct_url, duration, generation
                ),
            )
        except Exception as exc:
            message = str(exc)
            self.root.after(
                0,
                lambda: self._preview_load_failed(message, generation),
            )

    def _vdown_output(self, source, cookies, flag):
        cmd = [
            sys.executable,
            VDOWN_SCRIPT,
            source,
            cookies or "",
            "",
            flag,
        ]
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=55,
            creationflags=CREATE_NO_WINDOW,
        )
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if result.returncode != 0 or not lines:
            error = (result.stderr or result.stdout or "").strip().splitlines()
            raise ValueError(error[-1] if error else "读取视频信息失败")
        return lines[-1]

    def _parse_duration_text(self, text):
        value = str(text or "").strip()
        try:
            return max(0.0, float(value))
        except ValueError:
            parts = value.split(":")
            if len(parts) in (2, 3):
                if len(parts) == 2:
                    parts = ["0"] + parts
                try:
                    return max(
                        0.0,
                        int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2]),
                    )
                except ValueError:
                    pass
        return 0.0

    def _local_video_duration(self, path):
        result = subprocess.run(
            [
                FFPROBE_EXE,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
        if result.returncode != 0:
            return 0.0
        try:
            return max(0.0, float(result.stdout.strip()))
        except ValueError:
            return 0.0

    def _preview_source_loaded(self, source, direct_url, duration, generation):
        if generation != self.preview_generation:
            return
        self.preview_source = source
        self.preview_direct_url = direct_url
        self.preview_duration = duration
        start = parse_preview_time(self.download_start_var.get())
        end = parse_preview_time(self.download_end_var.get()) or duration
        self.video_range.set_duration(duration, start=start, end=end)
        # Prompt sections survive a (re)load of the preview timeline.
        if getattr(self, "prompt_ranges", None):
            self.video_range.set_ranges(self.prompt_ranges, self._prompt_active)
        self.preview_position_var.set(format_preview_time(self.video_range.position))
        self.preview_duration_var.set(format_preview_time(duration))
        self.preview_status_var.set("")
        self._queue_preview_frame(self.video_range.position)

    def _preview_load_failed(self, message, generation):
        if generation != self.preview_generation:
            return
        self.preview_status_var.set("载入失败")
        self.log(f"⚠️ 视频预览载入失败: {message}")

    def _queue_preview_frame(self, seconds):
        if self.preview_frame_after is not None:
            try:
                self.root.after_cancel(self.preview_frame_after)
            except Exception:
                pass
        self.preview_frame_after = self.root.after(
            180,
            lambda: self._render_preview_frame(seconds),
        )

    def _render_preview_frame(self, seconds):
        if not self.preview_source or self.preview_duration <= 0:
            return
        if self._preview_frame_busy:
            return
        self._preview_frame_busy = True
        position = min(self.preview_duration - 0.05, max(0.0, float(seconds)))
        source = self.preview_direct_url or self.preview_source
        self.preview_generation += 1
        generation = self.preview_generation
        if "c-span.org" in self.preview_source.lower():
            threading.Thread(
                target=self._render_cspan_preview_frame_worker,
                args=(position, generation),
                daemon=True,
            ).start()
            return
        threading.Thread(
            target=self._render_preview_frame_worker,
            args=(source, position, generation),
            daemon=True,
        ).start()

    def _render_cspan_preview_frame_worker(self, position, generation):
        frame_path = None
        try:
            from playwright.sync_api import sync_playwright

            fd, frame_path = tempfile.mkstemp(prefix="autosub_preview_", suffix=".jpg")
            os.close(fd)
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=False, channel="chrome")
                page = browser.new_page(viewport={"width": 640, "height": 360})
                for pattern in (
                    "**redirector.gvt1.com**",
                    "**googleads**",
                    "**doubleclick**",
                ):
                    page.route(pattern, lambda route: route.abort())
                page.goto(self.preview_source, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(8000)
                try:
                    page.get_by_role("button", name="Accept Cookies").click(timeout=5000)
                except Exception:
                    pass
                page.wait_for_timeout(3000)
                player = page.locator(".jwplayer").first
                player.click()
                page.wait_for_timeout(8000)
                player.screenshot(path=frame_path)
                browser.close()
            if not os.path.getsize(frame_path):
                raise ValueError("C-SPAN screenshot is empty")
            self.root.after(
                0,
                lambda: self._display_preview_frame(frame_path, generation),
            )
        except Exception as exc:
            message = str(exc)
            if frame_path and os.path.exists(frame_path):
                try:
                    os.remove(frame_path)
                except OSError:
                    pass
            self.root.after(
                0,
                lambda: self._preview_frame_failed(message, generation),
            )

    def _render_preview_frame_worker(self, source, position, generation):
        frame_path = None
        try:
            fd, frame_path = tempfile.mkstemp(prefix="autosub_preview_", suffix=".jpg")
            os.close(fd)
            cmd = [
                FFMPEG_EXE,
                "-hide_banner",
                "-loglevel", "error",
                "-y",
                "-ss", f"{position:.3f}",
                "-i", source,
                "-frames:v", "1",
                "-vf", f"scale={VIDEO_PREVIEW_WIDTH}:-2",
                "-q:v", "2",
                "-update", "1",
                frame_path,
            ]
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=35,
                creationflags=CREATE_NO_WINDOW,
            )
            if result.returncode != 0 or not os.path.getsize(frame_path):
                raise ValueError("抽帧失败")
            self.root.after(
                0,
                lambda: self._display_preview_frame(frame_path, generation),
            )
        except Exception as exc:
            message = str(exc)
            self._preview_frame_busy = False
            if frame_path and os.path.exists(frame_path):
                try:
                    os.remove(frame_path)
                except OSError:
                    pass
            self.root.after(
                0,
                lambda: self._preview_frame_failed(message, generation),
            )
            return
        self._preview_frame_busy = False

    def _display_preview_frame(self, frame_path, generation):
        if generation != self.preview_generation:
            self._remove_preview_frame(frame_path)
            return
        try:
            with Image.open(frame_path) as image:
                image = ImageOps.exif_transpose(image).convert("RGB")
                image = ImageOps.contain(image, (VIDEO_PREVIEW_WIDTH, self.preview_view_height))
                image = ImageOps.pad(
                    image,
                    (VIDEO_PREVIEW_WIDTH, self.preview_view_height),
                    color=(20, 22, 28),
                )
                image.load()
                self._preview_base_image = image
            self._refresh_preview_overlay()
            self.preview_status_var.set("")
        except Exception as exc:
            self.preview_status_var.set("画面失败")
            self.log(f"⚠️ 视频画面显示失败: {exc}")
        finally:
            self._remove_preview_frame(frame_path)

    def _remove_preview_frame(self, frame_path):
        if frame_path and os.path.exists(frame_path):
            try:
                os.remove(frame_path)
            except OSError:
                pass

    def _preview_frame_failed(self, message, generation):
        if generation != self.preview_generation:
            return
        self.preview_status_var.set("画面失败")
        self.log(f"⚠️ 视频画面读取失败: {message}")

    def _sync_cookies_path_state(self):
        local = self._choice_value("cookies_var") == "local"
        state = "normal" if local else "disabled"
        self.cookies_path_entry.entry.configure(state=state)
        self.cookies_path_entry.clear.configure(state=state)

    def _on_cookies_mode_change(self, *_args):
        if self._choice_value("cookies_var") == "local" and not self.cookies_path_var.get():
            path = filedialog.askopenfilename(title="选择 cookies.txt")
            if path:
                self.cookies_path_var.set(path)
        self._sync_cookies_path_state()
    def browse_folder(self): f = filedialog.askdirectory(); self.output_dir_var.set(f) if f else None

    def _login_drive(self, drive):
        """Run a provider's OAuth login off the UI thread, streaming to the log."""
        def run():
            ok = login_drive(drive, log=lambda m: self.root.after(0, self.log, m))
            mark = "✅" if ok else "⚠️"
            self.root.after(
                0, self.log, f"{mark} [{CLOUD_DRIVE_NAMES[drive]}] 登录流程结束"
            )
        threading.Thread(target=run, daemon=True).start()

    def get_project_env_path(self):
        return os.path.abspath(os.path.join(CURRENT_DIR, "..", "..", ".env"))

    def load_api_key(self, vendor, env_key=None):
        if not env_key:
            env_key = self.vendor_env_keys.get(vendor)
        if not env_key:
            return ""

        # 1. Try reading from project .env
        env_path = self.get_project_env_path()
        if os.path.exists(env_path):
            try:
                with open(env_path, 'r', encoding='utf-8') as f:
                    content = f.read()
                match = re.search(rf'^{env_key}=(.*)', content, re.M)
                if match:
                    val = match.group(1).strip().strip("'").strip('"')
                    if val: return val
            except:
                pass

        # 2. Fallback to ~/.baoyu-skills/.env
        backup_env = os.path.expanduser("~/.baoyu-skills/.env")
        if os.path.exists(backup_env):
            try:
                with open(backup_env, 'r', encoding='utf-8') as f:
                    content = f.read()
                match = re.search(rf'^{env_key}=(.*)', content, re.M)
                if match:
                    val = match.group(1).strip().strip("'").strip('"')
                    if val: return val
            except:
                pass

        return os.environ.get(env_key, "")

    def update_api_key_ui(self):
        key_val = self.load_api_key(self.key_editor_vendor, self.key_editor_env_key)
        if key_val:
            self.api_key_var.set("*" * 16)
        else:
            self.api_key_var.set("")

    def update_key_editor(self, vendor_name, env_key):
        self.key_editor_vendor = vendor_name
        self.key_editor_env_key = env_key
        self.api_key_label.configure(text="API Key")
        self.update_api_key_ui()

    def save_api_key(self):
        vendor = self.key_editor_vendor
        env_key = self.key_editor_env_key
        if not env_key:
            messagebox.showerror("错误", f"未找到厂商 {vendor} 对应的环境变量配置")
            return

        new_val = self.api_key_var.get().strip()
        if not new_val:
            messagebox.showwarning("警告", "请输入有效的 API Key")
            return

        if re.match(r'^\*+$', new_val):
            messagebox.showinfo("信息", "API Key 未改变，无需保存")
            return

        env_path = self.get_project_env_path()
        try:
            content = ""
            if os.path.exists(env_path):
                with open(env_path, 'r', encoding='utf-8') as f:
                    content = f.read()

            def set_env_val(key, val, current):
                regex = re.compile(rf'^{key}=.*', re.M)
                if regex.search(current):
                    return regex.sub(f'{key}={val}', current)
                prefix = "\n" if current and not current.endswith("\n") else ""
                return current + f'{prefix}{key}={val}'

            new_content = set_env_val(env_key, new_val, content)
            
            os.makedirs(os.path.dirname(env_path), exist_ok=True)
            with open(env_path, 'w', encoding='utf-8') as f:
                f.write(new_content.strip() + '\n')
            
            os.environ[env_key] = new_val

            messagebox.showinfo("成功", f"{vendor} 的 API Key 已保存并同步至统一 .env 文件")
            self.api_key_var.set("*" * 16)
        except Exception as e:
            messagebox.showerror("错误", f"保存 API Key 失败: {e}")

    def set_llm_model_default(self):
        vendor = self.vendor_var.get()
        model = self.llm_model_var.get()
        if not model or model in ["正在获取...", "正在获取模型列表...", "未发现可用模型", "无模型", "错误", "获取失败"]:
            messagebox.showerror("错误", "请先选择一个有效的模型")
            return
        self.vendor_default_models[vendor] = model
        self.save_settings()
        messagebox.showinfo("成功", f"已将 {model} 设为 {vendor} 的默认模型")

    def on_vendor_change(self, event=None):
        v_name = self.vendor_var.get()
        self._sync_custom_env()
        self._sync_custom_vendor_visibility()
        threading.Thread(target=self.fetch_models_async, args=(v_name,), daemon=True).start()
        env_key = self.vendor_env_keys.get(v_name, "GEMINI_API_KEY")
        self.update_key_editor(v_name, env_key)

    def _sync_custom_env(self):
        """Expose the custom endpoint to llm_utils via process environment."""
        base = getattr(self, "custom_base_url_var", None)
        base_value = base.get().strip() if base else ""
        if base_value:
            os.environ["CUSTOM_API_BASE"] = base_value

    def _sync_custom_vendor_visibility(self):
        show = self.vendor_var.get() == "自定义 (OpenAI 兼容)"
        for widget in (self.custom_base_label, self.custom_base_wrap, self.custom_base_hint):
            if show:
                widget.grid()
            else:
                widget.grid_remove()

    def on_model_select(self, event=None):
        """Prevent selecting separator rows in the model dropdown."""
        selected = self.llm_model_var.get()
        if selected.startswith("─"):
            prev = getattr(self, "_prev_model", "")
            self.llm_model_var.set(prev)
        else:
            self._prev_model = selected

    def _selected_bili_season(self):
        """None means bili_upload.py picks (or creates) the 合集 itself."""
        value = self.bili_season_var.get().strip()
        if not value or value == BILI_SEASON_AUTO:
            return None
        return value

    def fetch_bili_seasons_async(self):
        """Fill the 合集 dropdown from the B站 account without blocking startup."""
        def _worker():
            try:
                from autosub import BILI_PYTHON, BILI_SCRIPT
                if not (os.path.exists(BILI_SCRIPT) and os.path.exists(BILI_PYTHON)):
                    return
                proc = subprocess.run(
                    [BILI_PYTHON, "-u", BILI_SCRIPT, "--list-seasons"],
                    capture_output=True, text=True, timeout=90,
                )
                names = []
                for line in (proc.stdout or "").splitlines():
                    match = re.search(r"ep=\d+\s+(.+)$", line.strip())
                    if match and match.group(1).strip():
                        names.append(match.group(1).strip())
                if not names:
                    self.root.after(0, lambda: self.log(
                        "⚠️ 未读取到B站合集列表，合集栏可手动输入名称"))
                    return
                values = [BILI_SEASON_AUTO] + names
                self.root.after(
                    0,
                    lambda: (
                        self.bili_season_combo.configure(values=values),
                        self._retune_combo_width(
                            self.bili_season_combo, values, maximum=UPLOAD_COMBO_WIDTH
                        ),
                    ),
                )
                if self.bili_season_var.get().strip() not in values:
                    self.root.after(0, lambda: self.bili_season_var.set(BILI_SEASON_AUTO))
            except Exception as exc:
                self.root.after(0, lambda: self.log(f"⚠️ 读取B站合集列表失败: {exc}"))
        threading.Thread(target=_worker, daemon=True).start()

    def fetch_models_async(self, v_name):
        try:
            from llm_utils import LLMProvider, LLMClient
            v_id_str = self.vendor_map.get(v_name, "gemini")
            provider = LLMProvider(v_id_str)

            is_custom = v_id_str == "custom"
            if is_custom:
                self._sync_custom_env()

            # Show loading state
            if not is_custom:
                self.root.after(0, lambda: self.llm_combo.configure(values=["正在获取模型列表..."]))
                self.root.after(0, lambda: self.llm_model_var.set("正在获取..."))

            client = LLMClient()
            # Pass the API key from the GUI if it exists, but ONLY if not masked asterisks!
            gui_key = self.api_key_var.get().strip()
            if gui_key and not re.match(r'^\*+$', gui_key):
                client.set_provider_key(provider, gui_key)

            models = client.list_models_by_provider(provider)
            if models:
                self.root.after(0, lambda: self.llm_combo.configure(values=models))
                
                # Check default model linkage
                default_model = self.vendor_default_models.get(v_name)
                if default_model and default_model in models:
                    self.root.after(0, lambda: self.llm_model_var.set(default_model))
                elif self.llm_model_var.get() not in models:
                    self.root.after(0, lambda: self.llm_model_var.set(models[0]))
            else:
                if is_custom:
                    # Custom endpoints may not expose /models; keep free input.
                    self.root.after(0, lambda: self.llm_combo.configure(values=[]))
                else:
                    self.root.after(0, lambda: self.llm_combo.configure(values=["未发现可用模型"]))
                    self.root.after(0, lambda: self.llm_model_var.set("无模型"))
                    self.root.after(0, lambda: self.log(f"⚠️ 厂商 {v_name} 未返回任何模型，请检查 API Key 或网络"))
        except Exception as e:
            import traceback
            err_msg = f"获取模型失败 ({v_name}): {str(e)}"
            self.root.after(0, lambda: self.log(f"❌ {err_msg}"))
            if self.vendor_map.get(v_name, "gemini") != "custom":
                self.root.after(0, lambda: self.llm_combo.configure(values=["获取失败"]))
                self.root.after(0, lambda: self.llm_model_var.set("错误"))
            print(traceback.format_exc())

    def test_connection(self):
        v_name = self.vendor_var.get()
        m_name = self.llm_model_var.get()
        api_key = self.api_key_var.get().strip()

        self.log(f"🧪 正在测试 {v_name} ({m_name}) 的连接...")
        threading.Thread(target=self.run_connection_test, args=(v_name, m_name, api_key), daemon=True).start()

    def run_connection_test(self, v_name, m_name, api_key):
        self._sync_custom_env()
        try:
            from llm_utils import LLMProvider, LLMClient
            v_id_str = self.vendor_map.get(v_name, "gemini")
            provider = LLMProvider(v_id_str)

            client = LLMClient()
            if api_key and not re.match(r'^\*+$', api_key):
                client.set_provider_key(provider, api_key)

            # Match the updated LLMClient.generate_content_with_provider API
            success, response = client.generate_content_with_provider(
                "Ping",
                provider=provider,
                model_name=m_name,
                fallback=False
            )

            if success:
                # Capture current values for the lambda
                final_resp = response
                self.root.after(0, lambda r=final_resp: self.log(f"✅ 连接成功! 响应: {r[:50]}..."))
                self.root.after(0, lambda r=final_resp: messagebox.showinfo("测试成功", f"与 {v_name} 的连接正常！\n\n响应内容:\n{r[:100]}..."))
            else:
                final_err = response
                self.root.after(0, lambda r=final_err: self.log(f"❌ 连接失败: {r}"))
                self.root.after(0, lambda r=final_err: messagebox.showerror("连接失败", f"无法连接到 {v_name}。\n\n详情:\n{r}"))
        except Exception as e:
            err_str = str(e)
            self.root.after(0, lambda es=err_str: self.log(f"❌ 测试过程出错: {es}"))

    def log(self, msg):
        self.log_text.configure(state="normal")
        is_p = "Progress:" in msg or "%" in msg
        if is_p and self.last_was_progress: self.log_text.delete("end-2l", "end-1c")
        # Smart scroll: only jump to bottom if user is already near the bottom.
        at_bottom = self.log_text.yview()[1] > 0.95
        self.log_text.insert("end", msg + "\n")
        if at_bottom:
            self.log_text.see("end")
        self.log_text.configure(state="disabled")
        self.last_was_progress = is_p
        self._update_progress_from_log(msg)
        if any(e in msg for e in ["🎬", "🎙️", "🌍", "🔥"]): self.status_label.configure(text=msg.strip())

    def _reset_progress(self, stage=None):
        self.progress_stage = None
        self.progress_stage_start = 0.0
        self.progress_stage_end = 1.0
        self.progress_var.set(0.0)
        if stage:
            self._enter_progress_stage(stage)

    def _enter_progress_stage(self, stage):
        current = min(1.0, max(0.0, float(self.progress_var.get())))
        if stage == "upload":
            start, end = current, 1.0
        else:
            fixed_start, fixed_end = self.WORKFLOW_STAGE_RANGES[stage]
            start = max(current, fixed_start)
            end = max(fixed_end, start)
        self.progress_stage = stage
        self.progress_stage_start = start
        self.progress_stage_end = end
        self.progress_var.set(start)

    def _finish_progress(self, ok=True):
        """Terminal transition once a worker thread ends; ok flags success.

        Stage markers only ever move the timeline forward, so the last stage
        of a run has no later stage to close it out and would otherwise stay
        pinned at "in progress" after the worker returns.
        """
        self.progress_stage = None

    def _set_stage_progress(self, percent):
        if self.progress_stage is None:
            return
        stage_percent = min(100.0, max(0.0, float(percent)))
        overall = self.progress_stage_start + (
            self.progress_stage_end - self.progress_stage_start
        ) * stage_percent / 100.0
        current = min(1.0, max(0.0, float(self.progress_var.get())))
        if overall >= current:
            self.progress_var.set(overall)

    def _update_upload_progress(self, percent):
        if self.progress_stage != "upload":
            self._enter_progress_stage("upload")
        self._set_stage_progress(percent)

    def _update_progress_from_log(self, msg):
        message = str(msg)
        for stage, markers in self.PROGRESS_STAGE_MARKERS.items():
            if any(marker in message for marker in markers):
                self._enter_progress_stage(stage)
                return
        if "开始上传" in message:
            self._enter_progress_stage("upload")
            return
        if "✅ 全部完成" in message:
            self.progress_var.set(1.0)
            return

        match = re.search(
            r"(?:Progress:\s*|\[download\]\s+)(\d+(?:\.\d+)?)%",
            message,
            re.IGNORECASE,
        )
        if match:
            self._set_stage_progress(float(match.group(1)))

    def _register_process(self, proc):
        with self._process_lock:
            self.current_processes.append(proc)

    def _unregister_process(self, proc):
        with self._process_lock:
            if proc in self.current_processes:
                self.current_processes.remove(proc)

    def _running_processes(self):
        with self._process_lock:
            return [proc for proc in self.current_processes if proc.poll() is None]

    def _prune_finished_processes(self):
        with self._process_lock:
            self.current_processes = [
                proc for proc in self.current_processes if proc.poll() is None
            ]

    def start_process(self):
        v = self.input_var.get().strip()
        if not v: return messagebox.showwarning("警告", "请输入视频 URL 或文件")

        asr_cat = (
            self.asr_category_var.get()
            if hasattr(self, "asr_category_var")
            else infer_asr_category(self.whisper_var.get())
        )
        local_sub_path = (
            self.local_subtitle_var.get().strip()
            if hasattr(self, "local_subtitle_var")
            else ""
        )
        if asr_cat == "local_srt" and (
            not local_sub_path or not os.path.isfile(local_sub_path)
        ):
            messagebox.showwarning("缺少本地字幕", "请先选择有效的本地 .srt 或 .vtt 字幕文件")
            return
        
        self.notebook.set("日志")

        # Reset UI state
        self._set_run_state("running")
        self._reset_progress()
        self.status_label.configure(text="🚀 正在启动任务...")
        self.log_text.configure(state="normal"); self.log_text.delete(1.0, tk.END); self.log_text.configure(state="disabled")
        
        # Ensure any previous process is truly gone
        for proc in self._running_processes():
            try: ProcessTree.kill(proc.pid)
            except Exception: pass
        self._upload_abort.clear()

        # Dropdowns display Chinese labels; the pipeline needs canonical values.
        t_mode = self._choice_value("trans_mode_var")
        s_style = self._choice_value("style_var")

        py_exe = sys.executable
        venv_py = os.path.join(CURRENT_DIR, ".venv", "bin", "python" if sys.platform != "win32" else "python.exe")
        if os.path.exists(venv_py):
            py_exe = venv_py
        cmd = [py_exe, AUTOSUB_SCRIPT, v, "--headless"]
        self._sync_custom_env()
        self._sync_asr_env()
        asr_cat = (
            self.asr_category_var.get()
            if hasattr(self, "asr_category_var")
            else infer_asr_category(self.whisper_var.get())
        )
        if asr_cat == "local_srt":
            sub_path = self.local_subtitle_var.get().strip() if hasattr(self, "local_subtitle_var") else ""
            if not sub_path or not os.path.isfile(sub_path):
                messagebox.showwarning("缺少本地字幕", "请先选择有效的本地 .srt 或 .vtt 字幕文件")
                self._set_run_state("idle")
                return
            effective_model = transcription_model_value(self.local_asr_model_var.get())
            cmd.extend(["--model", effective_model, "--subtitle-file", sub_path])
        elif asr_cat == "source":
            fallback_val = (
                transcription_model_value(self.source_fallback_model_var.get())
                if hasattr(self, "source_fallback_model_var")
                else "large-v2"
            )
            cmd.extend(["--model", "source-subs", "--fallback-model", fallback_val or "large-v2"])
        elif asr_cat == "cloud":
            cloud_val = (
                format_cloud_model_value(self.cloud_asr_model_var.get())
                if hasattr(self, "cloud_asr_model_var")
                else transcription_model_value(self.whisper_var.get())
            )
            cmd.extend(["--model", cloud_val])
        else:
            local_val = (
                transcription_model_value(self.local_asr_model_var.get())
                if hasattr(self, "local_asr_model_var")
                else transcription_model_value(self.whisper_var.get())
            )
            cmd.extend(["--model", local_val])
        cmd.extend([
            "--llm-model",
            self.llm_model_var.get(),
        ])
        cmd.extend(self._pipeline_stage_flags())
        v_id_str = self.vendor_map.get(self.vendor_var.get(), "")
        if v_id_str:
            cmd.extend(["--llm-provider", v_id_str])
        
        cmd.extend(["--style", s_style, "--trans-mode", t_mode, "--quality", self._choice_value("quality_var")])
        cmd.extend(["--layout", self._choice_value("layout_var"), "--main-lang", self._choice_value("main_lang_var")])
        cmd.extend([
            "--cn-font", self._font_family("cn_font_var"),
            "--en-font", self._font_family("en_font_var"),
        ])
        cmd.extend(["--ja-font", self._font_family("jp_font_var")])
        if self._choice_value("jp_type_var"):
            cmd.extend(["--ja-type", self._choice_value("jp_type_var")])
        if self._choice_value("jp_color_var"):
            cmd.extend(["--ja-color", self._choice_value("jp_color_var")])
        if self._choice_value("jp_outline_color_var"):
            cmd.extend(["--ja-outline-color", self._choice_value("jp_outline_color_var")])
        cmd.extend(["--cn-size", self.cn_size_var.get(), "--en-size", self.en_size_var.get()])
        cmd.extend(["--ja-size", self.jp_size_var.get()])
        if not self.bg_box_var.get(): cmd.append("--no-bg-box")
        cmd.extend(["--bg-opacity", str(int(round(self.bg_opacity_var.get())))])
        cmd.extend(["--bg-color", self._choice_value("bg_color_var")])
        quick_var = getattr(self, "quick_var", None)
        if quick_var is not None and quick_var.get(): cmd.append("--quick")
        if self.multilang_var.get(): cmd.append("--multilang")
        notes_level = self._choice_value("notes_level_var")
        if notes_level not in NOTES_LEVELS:
            notes_level = NOTES_LEVEL_DEFAULT
        cmd.extend(["--notes-level", notes_level, "--note-top", str(int(round(_clamp_note_top(self.note_top_var.get()))))])
        if self.note_box_var.get():
            cmd.append("--note-box")
        cmd.extend([
            "--cn-type", self._choice_value("cn_type_var"),
            "--en-type", self._choice_value("en_type_var"),
            "--note-type", self._choice_value("note_type_var"),
            "--sub-bottom", f"{_clamp_sub_bottom(self.sub_bottom_var.get()):g}",
            "--sub-position", normalize_sub_position(self._choice_value("sub_position_var")),
        ])
        note_font = self._font_family("note_font_var")
        if note_font:
            cmd.extend(["--note-font", note_font])
        note_size = self.note_size_var.get().strip()
        if note_size:
            cmd.extend(["--note-size", note_size])
        cmd.extend([
            # The fill colours were the only style pair never forwarded, so the
            # burner always fell back to defaults.json (Gold / White) no matter
            # what the matrix dropdowns showed. batch_pro passes both.
            "--cn-color", self._choice_value("cn_color_var"),
            "--en-color", self._choice_value("en_color_var"),
            "--cn-outline-color", self._choice_value("cn_outline_color_var"),
            "--en-outline-color", self._choice_value("en_outline_color_var"),
            "--note-color", self._choice_value("note_color_var"),
            "--note-outline-color", self._choice_value("note_outline_color_var"),
            "--note-box-color", self._choice_value("note_box_color_var"),
            "--note-box-opacity", str(int(round(self.note_box_opacity_var.get()))),
            "--sub-border-color", self._choice_value("sub_border_color_var"),
            "--note-border-color", self._choice_value("note_border_color_var"),
        ])
        pop_mode = self._choice_value("char_pop_mode_var")
        if pop_mode not in ("off", "bounce", "fade"):
            pop_mode = "off"
        if pop_mode != "off":
            cmd.extend([
                "--char-pop-mode", pop_mode,
                "--char-pop-fade", str(max(1, self._pop_ms(self.char_pop_fade_var, 120))),
            ])
        c_val = self._choice_value("cookies_var").strip()
        if c_val == "local":
            c_val = self.cookies_path_var.get().strip()
        if c_val:
            cmd.extend(["--cookies", c_val])
        force = self._force_upload_value()
        if force is True:
            cmd.append("--force-upload")
        elif force:
            cmd.extend(["--force-upload", *sorted(force)])
        if self.output_dir_var.get(): cmd.extend(["--output-dir", self.output_dir_var.get()])
        cmd.extend(self._download_time_args())
        cmd.extend(self._prompt_download_cmd_args())
        # GDrive sync runs in parallel with Bilibili upload after the pipeline
        # finishes (see run_worker), so we no longer pass --sync-gdrive here.
        gdrive_folder = self.sync_gdrive_var.get().strip() if self.gdrive_enabled_var.get() else ""
        drive_folders = self._selected_drive_folders()

        print(f"🚀 [GUI] Launching: {' '.join(cmd)}")
        self._persist_input_value(v)
        threading.Thread(
            target=self.run_worker,
            args=(cmd, v, self.output_dir_var.get(), gdrive_folder, py_exe, drive_folders),
            daemon=True,
        ).start()

    def _selected_drive_folders(self):
        """Enabled cloud drives with a configured sync folder."""
        return {
            drive: self.drive_dir_vars[drive].get().strip()
            for drive in CLOUD_DRIVES
            if self.drive_enabled_vars[drive].get()
            and self.drive_dir_vars[drive].get().strip()
        }

    def _prompt_download_args(self):
        """CLI flags for prompt-guided partial download, when enabled."""
        if not getattr(self, "prompt_download_var", None) or not self.prompt_download_var.get():
            return []
        text = self.prompt_text_var.get().strip()
        return ["--prompt-download", text] if text else []

    def _prompt_download_cmd_args(self):
        """Sections win over re-planning: the user already saw and edited them."""
        if not self._prompt_download_args():
            return []
        if getattr(self, "prompt_ranges", None):
            return [
                "--download-sections",
                ",".join(f"{s:.0f}-{e:.0f}" for s, e in self.prompt_ranges),
            ]
        if getattr(self, "prompt_slow_accepted", False):
            return self._prompt_download_args()
        return []

    @staticmethod
    def _parse_range_text(value):
        text = str(value or "").strip()
        if not text:
            return None
        if ":" in text:
            total = 0.0
            for chunk in text.split(":"):
                try:
                    total = total * 60 + float(chunk)
                except ValueError:
                    return None
            return total
        try:
            return float(text)
        except ValueError:
            return None

    def _set_prompt_ranges(self, ranges, active=0):
        self.prompt_ranges = [
            [float(s), float(e)] for s, e in ranges if float(e) > float(s)
        ]
        self._prompt_active = (
            max(0, min(int(active), len(self.prompt_ranges) - 1))
            if self.prompt_ranges else 0
        )
        self._render_prompt_ranges()
        selector = getattr(self, "video_range", None)
        if selector is not None:
            selector.set_ranges(self.prompt_ranges, self._prompt_active)

    def _on_timeline_extra_pick(self, band):
        """Clicking a non-active band on the timeline makes it the active one."""
        selector = getattr(self, "video_range", None)
        if selector is None or not self.prompt_ranges:
            return
        ordered = sorted(tuple(r) for r in self.prompt_ranges)
        active_value = ordered[self._prompt_active] if self._prompt_active < len(ordered) else None
        extras = [r for r in ordered if r != active_value]
        if band < len(extras):
            self._prompt_active = ordered.index(extras[band])
            selector.set_ranges(self.prompt_ranges, self._prompt_active)
            self._render_prompt_ranges()

    def _activate_prompt_range(self, index):
        self._prompt_active = index
        selector = getattr(self, "video_range", None)
        if selector is not None:
            selector.set_ranges(self.prompt_ranges, index)
        self._render_prompt_ranges()

    def _add_prompt_range(self):
        last_end = max((r[1] for r in self.prompt_ranges), default=0.0)
        self.prompt_ranges.append([last_end, last_end + 60.0])
        self._set_prompt_ranges(self.prompt_ranges, len(self.prompt_ranges) - 1)

    def _delete_prompt_range(self, index):
        if 0 <= index < len(self.prompt_ranges):
            self.prompt_ranges.pop(index)
        self._set_prompt_ranges(
            self.prompt_ranges,
            min(self._prompt_active, max(0, len(self.prompt_ranges) - 1)),
        )

    def _edit_prompt_range(self, index, which, value):
        secs = self._parse_range_text(value)
        if secs is None or index >= len(self.prompt_ranges):
            return
        start, end = self.prompt_ranges[index]
        if which == "start":
            start = min(secs, end - 0.1)
        else:
            end = max(secs, start + 0.1)
        self.prompt_ranges[index] = [start, end]
        selector = getattr(self, "video_range", None)
        if selector is not None:
            selector.set_ranges(self.prompt_ranges, self._prompt_active)

    def _range_button(self, parent, text, command, width):
        return self._button(parent, text, command, width=width)

    def _range_entry(self, parent, var, width):
        return self._text_entry(parent, var, width=width)

    def _range_label(self, parent, text):
        return ctk.CTkLabel(
            parent, text=text, text_color="#86868B",
            font=(self.ui_font[0], self.ui_font[1] - 1),
        )

    def _render_prompt_ranges(self):
        frame = getattr(self, "prompt_range_frame", None)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        if not self.prompt_ranges:
            if frame.winfo_manager() == "grid":
                frame.grid_remove()
            else:
                frame.pack_forget()
            return
        if frame.winfo_manager() == "":
            if getattr(frame, "_pack_opts", None):
                frame.pack(**frame._pack_opts)
            else:
                frame.grid()
        for index, (start, end) in enumerate(self.prompt_ranges):
            row = ctk.CTkFrame(frame, fg_color="transparent")
            row.pack(fill="x", pady=(0, 2))
            self._range_button(
                row, f"片段 {index + 1}",
                lambda i=index: self._activate_prompt_range(i), 64,
            ).pack(side="left")
            start_var = tk.StringVar(value=format_preview_time(start))
            end_var = tk.StringVar(value=format_preview_time(end))
            start_var.trace_add(
                "write",
                lambda *_a, i=index, v=start_var: self._edit_prompt_range(i, "start", v.get()),
            )
            end_var.trace_add(
                "write",
                lambda *_a, i=index, v=end_var: self._edit_prompt_range(i, "end", v.get()),
            )
            self._range_entry(row, start_var, 70).pack(side="left", padx=(8, 0))
            self._range_label(row, "→").pack(side="left", padx=(4, 4))
            self._range_entry(row, end_var, 70).pack(side="left")
            self._range_label(row, format_preview_time(end - start)).pack(
                side="left", padx=(8, 0)
            )
            self._range_button(
                row, "删除", lambda i=index: self._delete_prompt_range(i), 52,
            ).pack(side="left", padx=(8, 0))
        self._range_button(frame, "＋ 添加片段", self._add_prompt_range, 96).pack(
            side="left", pady=(2, 0)
        )

    def _preview_prompt_ranges(self):
        """Probe captions, then let the LLM pick sections before anything heavy runs."""
        url = self.input_var.get().strip()
        if not url.startswith("http"):
            messagebox.showwarning("Prompt 下载", "请先填入视频链接")
            return
        if not self.prompt_text_var.get().strip():
            messagebox.showwarning("Prompt 下载", "请先填写 Prompt")
            return
        self.status_label.configure(text="🧭 正在检查平台字幕...")

        def run():
            import shutil
            import tempfile
            import prompt_download
            from autosub import (
                _prompt_download_generate,
                fetch_captions_only,
                get_remote_duration,
                probe_caption_languages,
                usable_caption_languages,
            )
            def log(message):
                self.root.after(0, self.log, message)
            langs = usable_caption_languages(probe_caption_languages(url, None, log=log))
            duration = get_remote_duration(url, None) or 0
            if not langs:
                self.root.after(0, lambda: self._prompt_slow_confirm(duration))
                return
            tmp = tempfile.mkdtemp(prefix="autosub_prompt_")
            try:
                fetch_captions_only(url, tmp, None, log=log)
                sub = next(
                    (
                        os.path.join(tmp, name)
                        for name in sorted(os.listdir(tmp))
                        if name.endswith((".en.srt", ".en.vtt", ".en-orig.srt", ".en-orig.vtt"))
                    ),
                    None,
                )
                utterances = prompt_download.load_utterances(sub or "")
                segments = (
                    prompt_download.select_segments(
                        utterances,
                        self.prompt_text_var.get().strip(),
                        generate=_prompt_download_generate(
                            self.llm_model_var.get(),
                            self.vendor_map.get(self.vendor_var.get(), ""),
                        ),
                        log=log,
                    )
                    if utterances else []
                )
                ranges = prompt_download.merge_ranges(segments, duration=duration or None)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            self.root.after(0, lambda: self._apply_prompt_preview(ranges, langs, duration))

        threading.Thread(target=run, daemon=True).start()

    def _apply_prompt_preview(self, ranges, langs, duration):
        if not ranges:
            self._prompt_slow_confirm(duration)
            return
        total = sum(e - s for s, e in ranges)
        share = (
            f"（全片 {format_preview_time(duration)} 的 {total / duration * 100:.0f}%）"
            if duration else ""
        )
        self.log(
            f"✂️ [Prompt 选段] 命中 {len(ranges)} 段，共 {format_preview_time(total)}{share}，"
            "可在下方清单调整"
        )
        self.status_label.configure(text=f"✂️ 已选 {len(ranges)} 段 / {format_preview_time(total)}")
        self._set_prompt_ranges(ranges)

    def _prompt_slow_confirm(self, duration):
        eta = f"预计按全片 {format_preview_time(duration)} 处理" if duration else "预计按全片时长处理"
        answer = messagebox.askyesno(
            "Prompt 下载",
            "该平台没有可用字幕（或字幕抓取失败）。\n"
            "Prompt 切片只能改为：整片下载 → 全片转录 → 按 Prompt 剪裁，"
            f"{eta}。\n\n仍要继续吗？",
        )
        self.prompt_slow_accepted = bool(answer)
        self.prompt_ranges = []
        self._render_prompt_ranges()
        self.status_label.configure(
            text="⚠️ 无平台字幕：整片下载后剪裁" if answer else "已取消 Prompt 切片"
        )

    def run_worker(self, cmd, input_video, output_dir, gdrive_folder="", py_exe=None, drive_folders=None):
        import glob
        drive_folders = dict(drive_folders or {})
        upload_enabled = bool(
            getattr(self, "upload_enabled_var", None)
            and self.upload_enabled_var.get()
        )
        if not upload_enabled:
            gdrive_folder = ""
            drive_folders = {}
        # Post-pipeline upload logs are opened after the real project workdir is
        # resolved. A local input may live in Downloads while autosub.py copies
        # and burns the video under Projects.
        _log_path = None
        _log_file = None
        run_ok = False

        def _persist(msg):
            """Write a message to both the GUI log panel and workflow.log."""
            self.root.after(0, self.log, msg)
            if _log_file:
                try:
                    _log_file.write(msg + "\n")
                    _log_file.flush()
                except Exception:
                    pass

        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', bufsize=1)
            self._register_process(proc)
            self.root.after(0, lambda: self._set_run_state("running"))
            if proc.stdout:
                for line in proc.stdout: self.root.after(0, self.log, line.strip())
            ret_code = proc.wait()
            # Keep the pause/stop controls alive for GD/BI/WX post-processing.
            self._unregister_process(proc)
            if ret_code != 0:
                self.root.after(0, lambda r=ret_code: self.status_label.configure(text="❌ 失败"))
            else:
                # --- Parallel post-processing uploads ---
                # GDrive sync and Bilibili upload only READ the finished hardsub
                # video, so running them concurrently is safe; launch both at once.
                from autosub import find_hardsub_video
                base_out = output_dir or BASE_OUTPUT_DIR
                # Resolve the job workdir: the folder actually holding the
                # hardsub output for THIS run. For local inputs the workdir is
                # the input file's directory when the input lives under base_out.
                # For HTTP/X inputs the pipeline derives the folder from the video
                # title (get_video_folder_name) which the GUI does not capture, so
                # fall back to the most recently modified subfolder of base_out
                # that contains a hardsub file (the pipeline just finished, so
                # this run's workdir is newest).
                workdir = None
                if not str(input_video).startswith("http"):
                    vid_dir = os.path.dirname(input_video)
                    if vid_dir and os.path.isdir(vid_dir):
                        workdir = vid_dir
                # If the local input dir has no hardsub, the pipeline copied the
                # video to a project folder under base_out and burned there.
                # Fall through to the subfolder search to find the real workdir.
                if workdir is not None and not find_hardsub_video(workdir):
                    workdir = None
                if workdir is None:
                    self.root.after(0, self.log, f"🔍 在目录中搜索 hardsub 视频: {base_out}")
                    candidate_dirs = []
                    try:
                        for item in os.listdir(base_out):
                            ip = os.path.join(base_out, item)
                            if os.path.isdir(ip):
                                candidate_dirs.append(ip)
                    except OSError:
                        pass
                    candidate_dirs.append(base_out)  # flat layout fallback
                    best = None
                    best_mtime = -1.0
                    for cd in candidate_dirs:
                        hv = find_hardsub_video(cd)
                        if hv:
                            try:
                                mt = os.path.getmtime(hv)
                            except OSError:
                                continue
                            if mt > best_mtime:
                                best_mtime = mt
                                best = cd
                    workdir = best
                # Locate the hardsub inside the resolved workdir.
                newest_video = find_hardsub_video(workdir) if workdir else None
                if workdir:
                    self.root.after(
                        0, lambda w=workdir: setattr(self, "last_run_workdir", w)
                    )
                if newest_video:
                    self.root.after(0, self.log, f"📺 定位到本任务 hardsub: {os.path.basename(newest_video)}")
                else:
                    self.root.after(0, self.log, "⚠️ 未找到本任务对应的 hardsub 视频文件，跳过上传。")
                # sync_dir is the workdir holding the hardsub; passed to GDrive
                # sync and as the workdir arg to build_bili_cmd.
                sync_dir = workdir if newest_video else None
                _log_dir = sync_dir
                if _log_dir is None and not str(input_video).startswith("http"):
                    _log_dir = os.path.dirname(input_video)
                if _log_dir is None:
                    _log_dir = output_dir or BASE_OUTPUT_DIR
                try:
                    _log_path = os.path.join(_log_dir, "workflow.log")
                    _log_file = open(_log_path, "a", encoding="utf-8", errors="replace")
                    _log_file.write("\n--- 后续上传阶段 ---\n")
                    _log_file.flush()
                except Exception as log_error:
                    self.root.after(0, self.log, f"⚠️ 无法写入上传日志: {log_error}")

                # Cut ads / political-sensitive segments before building upload jobs.
                # BI/WX must not publish the raw version when the user requested filtered output.
                ad_removal_ok = True
                _want_ads = bool(getattr(self, "remove_ads_var", None) and self.remove_ads_var.get())
                _want_sens = bool(getattr(self, "remove_sensitive_var", None) and self.remove_sensitive_var.get())
                if (_want_ads or _want_sens) and sync_dir:
                    _label_parts = []
                    if _want_ads:
                        _label_parts.append("广告")
                    if _want_sens:
                        _label_parts.append("政治敏感")
                    _persist(f"📱 主流程完成，开始剪除{' + '.join(_label_parts)}片段...")
                    _ra_cmd = self._build_remove_ads_cmd(
                        sync_dir,
                        py_exe=py_exe,
                        remove_ads=_want_ads,
                        remove_sensitive=_want_sens,
                        sensitivity=(self.sensitive_level_var.get() if getattr(self, "sensitive_level_var", None) else "strict"),
                        cut_mode=self.ad_cut_mode_var.get(),
                    )
                    _ra_proc = None
                    try:
                        _ra_proc = subprocess.Popen(_ra_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1)
                        self._register_process(_ra_proc)
                        if _ra_proc.stdout:
                            for _ra_line in _ra_proc.stdout:
                                _persist(f"📱 [CleanCut] {_ra_line.strip()}")
                        _ra_proc.wait()
                        ad_removal_ok = _ra_proc.returncode == 0
                    except Exception as _ra_e:
                        ad_removal_ok = False
                        _persist(f"❌ 内容剪除异常: {_ra_e}")
                    finally:
                        if _ra_proc is not None:
                            self._unregister_process(_ra_proc)
                    if not ad_removal_ok:
                        _persist("⚠️ 内容剪除失败，Bilibili/微信上传已停止；Google Drive 仍同步完整版。")

                upload_results = {}
                upload_threads = []
                upload_results_lock = threading.Lock()

                def run_upload(label, ucmd, marker):
                    _persist(f"{label} 开始上传...")
                    proc = None
                    upload_ok = False
                    output_lines = []

                    def on_log(line):
                        stripped = str(line).strip()
                        if not stripped:
                            return
                        output_lines.append(stripped)
                        if len(output_lines) > 300:
                            output_lines.pop(0)
                        _persist(f"{label} {stripped}")

                    def on_progress(pct):
                        self.root.after(
                            0,
                            lambda p=pct: self._update_upload_progress(p),
                        )

                    def register_upload_process(child):
                        nonlocal proc
                        proc = child
                        self._register_process(child)

                    try:
                        if marker == ".bili_uploaded":
                            from autosub import run_bili_cmd
                            upload_ok = run_bili_cmd(
                                ucmd,
                                on_progress=on_progress,
                                on_log=on_log,
                                abort_flag=self._upload_abort.is_set,
                                on_process_start=register_upload_process,
                                on_process_end=self._unregister_process,
                            )
                        elif marker == ".wechat_uploaded":
                            from autosub import run_wechat_cmd
                            upload_ok = run_wechat_cmd(
                                ucmd,
                                on_progress=on_progress,
                                on_log=on_log,
                                abort_flag=self._upload_abort.is_set,
                                on_process_start=register_upload_process,
                                on_process_end=self._unregister_process,
                            )
                        elif marker == ".xhs_uploaded":
                            from autosub import run_xhs_cmd
                            upload_ok = run_xhs_cmd(
                                ucmd,
                                on_progress=on_progress,
                                on_log=on_log,
                                abort_flag=self._upload_abort.is_set,
                                on_process_start=register_upload_process,
                                on_process_end=self._unregister_process,
                            )
                        else:
                            proc = subprocess.Popen(
                                ucmd,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                                text=True,
                                encoding="utf-8",
                                errors="replace",
                                bufsize=1,
                            )
                            self._register_process(proc)
                            if proc.stdout:
                                for line in proc.stdout:
                                    on_log(line)
                            proc.wait()
                            upload_ok = proc.returncode == 0

                        exit_code = proc.returncode if proc is not None else (0 if upload_ok else 1)
                        mark = "✅" if upload_ok else "⚠️"
                        _persist(f"{label} {mark} 上传结束 (code={exit_code})")
                        if not upload_ok:
                            from autosub import get_upload_login_failure_hint
                            login_hint = get_upload_login_failure_hint(
                                label,
                                "\n".join(output_lines),
                            )
                            if login_hint:
                                _persist(login_hint)
                        if upload_ok and marker and sync_dir:
                            try:
                                marker_path = os.path.join(sync_dir, marker)
                                with open(marker_path, "w", encoding="utf-8") as marker_file:
                                    marker_file.write("1")
                            except Exception as marker_error:
                                _persist(f"{label} ⚠️ 写入上传标记失败: {marker_error}")
                    except Exception as ue:
                        _persist(f"{label} ❌ 异常: {ue}")
                    finally:
                        if proc is not None:
                            self._unregister_process(proc)
                    with upload_results_lock:
                        upload_results[label] = upload_ok
                    return upload_ok

                def start_upload_job(label, ucmd, marker):
                    self.root.after(
                        0,
                        lambda: self.status_label.configure(text=f"📤 {label} 上传中..."),
                    )
                    thread = threading.Thread(
                        target=run_upload,
                        args=(label, ucmd, marker),
                        daemon=True,
                    )
                    upload_threads.append(thread)
                    thread.start()

                def start_drive_job(label, drive, folder, marker):
                    """Hand the project to a drive client's sync folder."""
                    self.root.after(
                        0,
                        lambda: self.status_label.configure(text=f"📤 {label} 上传中..."),
                    )

                    def run_drive():
                        upload_ok = upload_tree(drive, sync_dir, folder, log=_persist)
                        if upload_ok and sync_dir:
                            try:
                                marker_path = os.path.join(sync_dir, marker)
                                with open(marker_path, "w", encoding="utf-8") as marker_file:
                                    marker_file.write("1")
                            except Exception as marker_error:
                                _persist(f"{label} ⚠️ 写入上传标记失败: {marker_error}")
                        with upload_results_lock:
                            upload_results[label] = upload_ok
                        return upload_ok

                    thread = threading.Thread(target=run_drive, daemon=True)
                    upload_threads.append(thread)
                    thread.start()

                force_upload = self._force_upload_value()

                def _forced(key):
                    return force_upload is True or key in force_upload

                bili_pending = upload_enabled and self.bili_enabled_var.get() and (
                    _forced("bilibili")
                    or not (sync_dir and os.path.exists(os.path.join(sync_dir, ".bili_uploaded")))
                )
                wechat_pending = upload_enabled and self.wechat_enabled_var.get() and (
                    _forced("wechat")
                    or not (sync_dir and os.path.exists(os.path.join(sync_dir, ".wechat_uploaded")))
                )
                xhs_pending = upload_enabled and self.xhs_enabled_var.get() and (
                    _forced("xiaohongshu")
                    or not (sync_dir and os.path.exists(os.path.join(sync_dir, ".xhs_uploaded")))
                )
                if not ad_removal_ok:
                    bili_pending = False
                    wechat_pending = False
                    xhs_pending = False
                login_failures = []
                metadata_failures = []
                if bili_pending:
                    from autosub import (
                        check_bili_login,
                        get_bili_login_command,
                        get_bili_login_skip_reason,
                    )
                    login_reason = get_bili_login_skip_reason()
                    if login_reason:
                        _persist(f"📱 [Bilibili] 上传跳过：{login_reason}")
                        _persist(f"📱 [Bilibili] 请先执行: {get_bili_login_command()}")
                        bili_pending = False
                        login_failures.append("📱 [Bilibili]")
                    else:
                        login_ok, login_detail = check_bili_login()
                        if login_ok:
                            _persist("📱 [Bilibili] 登录态有效")
                        elif login_ok is False:
                            _persist(f"📱 [Bilibili] 上传跳过：{login_detail}")
                            _persist(f"📱 [Bilibili] 请先执行: {get_bili_login_command()}")
                            bili_pending = False
                            login_failures.append("📱 [Bilibili]")
                        elif login_detail:
                            _persist(f"⚠️ {login_detail}")
                if wechat_pending:
                    from autosub import (
                        get_wechat_login_command,
                        get_wechat_login_skip_reason,
                    )
                    login_reason = get_wechat_login_skip_reason()
                    if login_reason:
                        _persist(f"💬 [WeChat] 上传跳过：{login_reason}")
                        _persist(f"💬 [WeChat] 请先执行: {get_wechat_login_command()}")
                        wechat_pending = False
                        login_failures.append("💬 [WeChat]")
                    else:
                        _persist("💬 [WeChat] 已找到持久化浏览器配置，登录态将在上传时验证")
                if xhs_pending:
                    from autosub import XHS_COOKIES, get_xhs_login_command
                    if not os.path.isfile(XHS_COOKIES):
                        _persist(f"📕 [XHS] 上传跳过：未找到小红书登录凭证 {XHS_COOKIES}")
                        _persist(f"📕 [XHS] 请先执行: {get_xhs_login_command()}")
                        xhs_pending = False
                        login_failures.append("📕 [XHS]")
                    else:
                        _persist("📕 [XHS] 已找到登录凭证，登录态将在上传时验证")
                bili_metadata = None
                if sync_dir and bili_pending:
                    from autosub import prepare_bili_upload_metadata
                    self.root.after(
                        0,
                        lambda: self.status_label.configure(
                            text="🧠 [MG] 生成B站标题和摘要..."
                        ),
                    )
                    bili_metadata = prepare_bili_upload_metadata(
                        sync_dir,
                        explicit_cover_title=None,
                        llm_model=self.llm_model_var.get(),
                        llm_provider=self.vendor_map.get(self.vendor_var.get(), ""),
                        on_log=_persist,
                    )
                    if not bili_metadata:
                        _persist("⚠️ Bilibili上传跳过：B站元数据生成失败或不完整。")
                        bili_pending = False
                        metadata_failures.append("📱 [Bilibili]")
                # 1) Google Drive sync (mirrors autosub.py trigger_sync headless branch)
                if gdrive_folder and sync_dir:
                    if os.path.exists(os.path.join(sync_dir, ".synced")):
                        _persist("☁️ [GDrive] 已上传过 (跳过)")
                    else:
                        sync_script = os.path.join(PROJECT_ROOT, ".agents", "skills", "google-drive-sync", "scripts", "sync.py")
                        creds_path = os.path.join(PROJECT_ROOT, ".agents", "skills", "google-drive-sync", "credentials.json")
                        token_path = os.path.join(PROJECT_ROOT, ".agents", "skills", "google-drive-sync", "token.json")
                        sync_py = py_exe or sys.executable
                        if os.path.exists(sync_script) and os.path.exists(creds_path):
                            gdrive_cmd = [
                                sync_py, sync_script,
                                "--local-dir", sync_dir,
                                "--remote-id", gdrive_folder,
                                "--credentials", creds_path,
                                "--token", token_path,
                                "--wrap-folder",
                                "--exclude", "noads",
                                "--headless",
                            ]
                            start_upload_job("☁️ [GDrive]", gdrive_cmd, ".synced")
                        else:
                            _persist(f"⚠️ 找不到 GDrive 同步脚本或凭证，跳过 Drive 同步: {sync_script}")
                # 1b) Cloud drives: OAuth uploads over each provider's own API,
                #     mirroring the Google Drive sync above.
                for drive in CLOUD_DRIVES:
                    folder = drive_folders.get(drive, "")
                    if not folder or not sync_dir:
                        continue
                    marker = drive_marker(drive)
                    label = f"☁️ [{CLOUD_DRIVE_NAMES[drive]}]"
                    if not _forced(drive) and os.path.exists(os.path.join(sync_dir, marker)):
                        _persist(f"{label} 已上传过 (跳过)")
                        continue
                    start_drive_job(label, drive, folder, marker)
                # 2) Bilibili upload (cmd built by the canonical autosub.build_bili_cmd,
                #    shared with the CLI and batch engine)
                if upload_enabled and self.bili_enabled_var.get():
                    if not _forced("bilibili") and sync_dir and os.path.exists(os.path.join(sync_dir, ".bili_uploaded")):
                        _persist("📱 [Bilibili] 已上传过 (跳过)")
                    elif not bili_pending:
                        pass
                    elif bili_pending and sync_dir:
                        bili_tid_str = self.bili_tid_var.get().strip()
                        bili_tid = bili_category = None
                        if bili_tid_str and bili_tid_str != "智能识别 (Auto)":
                            m = re.search(r'\((\d+)\)', bili_tid_str)
                            if m:
                                bili_tid = m.group(1)
                            else:
                                bili_category = bili_tid_str
                        from autosub import build_bili_cmd
                        bili_cmd = build_bili_cmd(
                            sync_dir,
                            tid=bili_tid,
                            category_name=bili_category,
                            tags=self.bili_tags_var.get().strip() or None,
                            season=self._selected_bili_season(),
                            title=self.bili_form_title_var.get().strip() or bili_metadata["title"],
                            desc=bili_metadata["desc"],
                            cover_title=self.bili_cover_title_var.get().strip() or bili_metadata["cover_title"],
                            public=self.bili_public_var.get(),
                            llm_model=self.llm_model_var.get(),
                            llm_provider=self.vendor_map.get(self.vendor_var.get(), ""),
                            require_complete_metadata=True,
                        )
                        if bili_cmd:
                            _persist(f"📱 找到上传视频: {os.path.basename(bili_cmd[2])}")
                            start_upload_job(
                                "📱 [Bilibili]",
                                bili_cmd,
                                ".bili_uploaded",
                            )
                        elif newest_video:
                            _persist("⚠️ Bilibili 上传跳过（未找到上传脚本或虚拟环境）。")
                        else:
                            _persist("⚠️ 未找到生成的 hardsub 视频文件，跳过 Bilibili 上传。")
                wechat_metadata = None
                if sync_dir and wechat_pending:
                    from autosub import prepare_wechat_upload_metadata
                    self.root.after(
                        0,
                        lambda: self.status_label.configure(
                            text="🧠 [MG] 生成微信标题..."
                        ),
                    )
                    wechat_metadata = prepare_wechat_upload_metadata(
                        sync_dir,
                        explicit_cover_title=self.wechat_cover_title_var.get().strip() or None,
                        llm_model=self.llm_model_var.get(),
                        llm_provider=self.vendor_map.get(self.vendor_var.get(), ""),
                        on_log=_persist,
                    )
                    if not wechat_metadata:
                        _persist("⚠️ 微信视频号上传跳过：微信标题生成失败或不完整。")
                        wechat_pending = False
                        metadata_failures.append("💬 [WeChat]")
                # 3) WeChat Channels upload (default: draft; public requires explicit checkbox)
                if upload_enabled and self.wechat_enabled_var.get():
                    if not _forced("wechat") and sync_dir and os.path.exists(os.path.join(sync_dir, ".wechat_uploaded")):
                        _persist("💬 [WeChat] 已上传过 (跳过)")
                    elif not wechat_pending:
                        pass
                    elif wechat_pending and sync_dir:
                        from autosub import build_wechat_cmd, get_wechat_upload_skip_reason
                        skip_reason = get_wechat_upload_skip_reason(sync_dir)
                        if skip_reason:
                            _persist(f"⚠️ 微信视频号上传跳过: {skip_reason}")
                        else:
                            wechat_cmd = build_wechat_cmd(
                                sync_dir,
                                public=self.wechat_public_var.get(),
                                title=self.wechat_form_title_var.get().strip() or wechat_metadata["wechat_title"],
                                desc=wechat_metadata["desc"],
                                cover_title=self.wechat_cover_title_var.get().strip() or wechat_metadata["cover_title"],
                                tags=self.wechat_tags_var.get().strip() or None,
                                collection=self._selected_wechat_collection(),
                                llm_model=self.llm_model_var.get(),
                                llm_provider=self.vendor_map.get(self.vendor_var.get(), ""),
                                require_complete_metadata=True,
                                replace_existing=_forced("wechat"),
                            )
                            if wechat_cmd:
                                _persist(f"💬 找到上传视频: {os.path.basename(wechat_cmd[2])}")
                                start_upload_job(
                                    "💬 [WeChat]",
                                    wechat_cmd,
                                    ".wechat_uploaded",
                                )
                            elif newest_video:
                                _persist("⚠️ 微信视频号上传命令构建失败。")
                            else:
                                _persist("⚠️ 未找到生成的 hardsub 视频文件，跳过微信视频号上传。")
                # 4) Xiaohongshu upload (default: draft; public needs the checkbox)
                if upload_enabled and self.xhs_enabled_var.get():
                    if not _forced("xiaohongshu") and sync_dir and os.path.exists(os.path.join(sync_dir, ".xhs_uploaded")):
                        _persist("📕 [XHS] 已上传过 (跳过)")
                    elif not xhs_pending:
                        pass
                    elif sync_dir:
                        from autosub import build_xhs_cmd, get_xhs_upload_skip_reason
                        skip_reason = get_xhs_upload_skip_reason(sync_dir)
                        if skip_reason:
                            _persist(f"⚠️ 小红书上传跳过: {skip_reason}")
                        else:
                            # Reuse whichever platform metadata this run already
                            # generated; the note title falls back to the filename.
                            meta = wechat_metadata or bili_metadata or {}
                            xhs_cmd = build_xhs_cmd(
                                sync_dir,
                                title=(
                                    self.xhs_form_title_var.get().strip()
                                    or meta.get("wechat_title")
                                    or meta.get("title")
                                ),
                                desc=meta.get("desc") or meta.get("description"),
                                tags=self.xhs_tags_var.get().strip() or None,
                                public=self.xhs_public_var.get(),
                            )
                            if xhs_cmd:
                                _persist(f"📕 找到上传视频: {os.path.basename(xhs_cmd[3])}")
                                start_upload_job("📕 [XHS]", xhs_cmd, ".xhs_uploaded")
                            elif newest_video:
                                _persist("⚠️ 小红书上传命令构建失败。")
                            else:
                                _persist("⚠️ 未找到生成的 hardsub 视频文件，跳过小红书上传。")
                if not upload_enabled:
                    _persist("⏭️ 上传阶段已关闭")
                elif upload_threads:
                    for upload_thread in upload_threads:
                        upload_thread.join()
                else:
                    _persist("⚠️ 没有可执行的上传任务。")
                failed_uploads = login_failures + metadata_failures + [
                    label for label, upload_ok in upload_results.items() if not upload_ok
                ]
                if failed_uploads:
                    _persist("⚠️ 上传未全部完成: " + ", ".join(failed_uploads))
                    self.root.after(0, lambda: self.status_label.configure(text="⚠️ 部分上传失败"))
                else:
                    _persist("✅ 全部完成！")
                    self.root.after(0, lambda: self.status_label.configure(text="✅ 完成！"))
                    run_ok = True
        except Exception as e:
            _persist(f"错误: {str(e)}")
            self.root.after(0, self.log, f"错误: {str(e)}")
        finally:
            if _log_file:
                try: _log_file.close()
                except: pass
            self._prune_finished_processes()
            self.root.after(0, lambda ok=run_ok: self._finish_progress(ok))
            self.root.after(0, lambda: self._set_run_state("idle"))
            self.root.after(0, self.refresh_history)
            self.root.after(0, lambda: self._update_input_after_run(input_video))
            self._upload_abort.clear()
            self.is_paused = False

    def _set_run_state(self, state):
        """One footer button drives start/pause/resume; 中止 follows the state."""
        self._run_state = state
        if state == "idle":
            self.start_btn.configure(
                state="normal", text="开始", fg_color="#FFFFFF", hover_color="#E8E8ED",
                text_color="#1D1D1F", border_width=1, border_color="#D2D2D7",
            )
            self.stop_btn.configure(state="disabled")
        else:
            # Running/paused: the filled accent marks the active state clearly.
            self.start_btn.configure(
                state="normal",
                text="继续" if state == "paused" else "暂停",
                fg_color="#007AFF", hover_color="#0066D6",
                text_color="#FFFFFF", border_width=0,
            )
            self.stop_btn.configure(state="normal")
        mode_btn = getattr(self, "ui_mode_btn", None)
        if mode_btn is not None:
            mode_btn.configure(state="normal" if state == "idle" else "disabled")
        header_status = getattr(self, "header_status", None)
        if header_status is not None:
            status_map = {"idle": "空闲", "running": "运行中", "paused": "已暂停"}
            header_status.configure(text=status_map.get(state, "空闲"))

    def _run_or_pause(self):
        if getattr(self, "_run_state", "idle") == "idle":
            self.start_process()
        else:
            self.toggle_pause()

    def toggle_pause(self):
        processes = self._running_processes()
        if not processes:
            self.root.after(0, self.log, "⚠️ 没有正在运行的进程，无法暂停/继续")
            return
        if self.is_paused:
            resumed = [
                proc.pid for proc in processes if ProcessTree.resume(proc.pid)
            ]
            if resumed:
                self.is_paused = False
                self.root.after(0, lambda: self._set_run_state("running"))
                self.root.after(
                    0,
                    lambda count=len(resumed): self.log(f"▶️ 已继续 {count} 个进程"),
                )
            else:
                self.root.after(0, self.log, "⚠️ 继续失败，进程可能已结束")
        else:
            suspended = [
                proc.pid for proc in processes if ProcessTree.suspend(proc.pid)
            ]
            if suspended:
                self.is_paused = True
                self.root.after(0, lambda: self._set_run_state("paused"))
                self.root.after(
                    0,
                    lambda count=len(suspended): self.log(f"⏸️ 已暂停 {count} 个进程"),
                )
            else:
                self.root.after(0, self.log, "⚠️ 暂停失败，进程可能已结束")

    def stop_process(self):
        self._upload_abort.set()
        self._reset_progress()
        processes = self._running_processes()
        if processes:
            try:
                for proc in processes:
                    ProcessTree.kill(proc.pid)
            except Exception:
                pass
            self._prune_finished_processes()
            self.root.after(
                0,
                lambda count=len(processes): self.log(f"⛔ 已停止 {count} 个进程"),
            )
        self.root.after(0, lambda: self.status_label.configure(text="已停止"))
        self.root.after(0, lambda: self._set_run_state("idle"))
        self.is_paused = False


    @staticmethod
    def _format_cut_time(seconds):
        try:
            s = max(0.0, float(seconds))
        except (TypeError, ValueError):
            s = 0.0
        h = int(s // 3600)
        m = int((s % 3600) // 60)
        rem = s - h * 3600 - m * 60
        if h > 0:
            return f"{h:d}:{m:02d}:{rem:05.2f}"
        return f"{m:02d}:{rem:05.2f}"

    @staticmethod
    def _parse_cut_time(raw_text):
        text = str(raw_text or "").strip().replace(",", ".")
        if not text:
            return None
        parts = text.split(":")
        try:
            if len(parts) == 1:
                return max(0.0, float(parts[0]))
            if len(parts) == 2:
                return max(0.0, int(parts[0]) * 60 + float(parts[1]))
            if len(parts) == 3:
                return max(0.0, int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2]))
        except ValueError:
            return None
        return None

    def _resolve_cut_python(self):
        py_exe = sys.executable
        venv_py = os.path.join(CURRENT_DIR, ".venv", "bin", "python" if sys.platform != "win32" else "python.exe")
        if os.path.exists(venv_py):
            py_exe = venv_py
        return py_exe

    def _build_remove_ads_cmd(
        self,
        target,
        *,
        py_exe=None,
        remove_ads=True,
        remove_sensitive=False,
        sensitivity="strict",
        cut_mode=None,
        segments_json=None,
        detect_only=False,
        redetect=False,
    ):
        script = os.path.join(CURRENT_DIR, "remove_ads.py")
        model = self.llm_model_var.get() or "glm-5.2"
        provider_id = self.vendor_map.get(self.vendor_var.get(), "")
        eff_py = py_exe or self._resolve_cut_python()
        eff_cut_mode = self._resolve_choice("ad_cut_mode_var", cut_mode or self.ad_cut_mode_var.get())
        cmd = [eff_py, script, target, "--model", model]
        if provider_id:
            cmd += ["--provider", provider_id]
        cmd += [
            "--detector", self._resolve_choice("ad_detector_var", self.ad_detector_var.get()),
            "--cut-mode", eff_cut_mode,
        ]
        if not remove_ads:
            cmd.append("--no-ads")
        if remove_sensitive:
            cmd += [
                "--remove-sensitive",
                "--sensitivity",
                self._resolve_choice("sensitive_level_var", sensitivity or "strict"),
            ]
        if segments_json:
            cmd += ["--segments-json", segments_json]
        if detect_only:
            cmd.append("--detect-only")
        if redetect:
            cmd.append("--redetect")
        return cmd

    def _find_project_cut_json(self, target):
        try:
            import remove_ads as ra
            srt = ra.find_main_srt(target) if os.path.isdir(target) else target
            if srt:
                c_json = ra.cut_json_path_for(target if os.path.isdir(target) else os.path.dirname(target), srt)
                a_json = ra.ad_json_path_for(target if os.path.isdir(target) else os.path.dirname(target), srt)
                if os.path.isfile(c_json):
                    return c_json, c_json
                if os.path.isfile(a_json):
                    return c_json, a_json
                return c_json, None
        except Exception:
            pass
        fallback = os.path.join(target if os.path.isdir(target) else os.path.dirname(target), "cut_segments.json")
        return fallback, (fallback if os.path.isfile(fallback) else None)

    def cut_ads_now(self):
        """Standalone button: open interactive review modal for ad & political-sensitive cuts."""
        v = self.input_var.get().strip()
        if not v:
            return messagebox.showwarning("警告", "请在输入源填入项目目录或已完成视频的文件路径")
        if v.startswith("http"):
            return messagebox.showwarning("警告", "剪除广告与政治敏感内容需要本地项目目录。请先处理视频，再对已完成的项目执行。")
        target = v if os.path.isdir(v) else os.path.dirname(v)
        if not target or not os.path.isdir(target):
            return messagebox.showwarning("警告", f"找不到项目目录: {target}")
        self._open_content_cut_dialog(target)

    def _open_content_cut_dialog(self, target):
        """Interactive modal to AI-scan, toggle, edit boundaries, and cut ads / political-sensitive spans."""
        cut_json_out, existing_json = self._find_project_cut_json(target)
        segments_state = []
        if existing_json and os.path.isfile(existing_json):
            try:
                with open(existing_json, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, list):
                    for idx, seg in enumerate(loaded, 1):
                        if not isinstance(seg, dict):
                            continue
                        item = dict(seg)
                        item.setdefault("id", f"cut_{idx:02d}")
                        item.setdefault("kind", "ad")
                        item.setdefault("enabled", True)
                        item.setdefault("detector", "llm")
                        segments_state.append(item)
            except Exception:
                pass

        win = ctk.CTkToplevel(self.root)
        win.title(f"广告与政治敏感内容审核 - {os.path.basename(target)}")
        win.geometry("920x620")
        win.transient(self.root)
        try:
            win.grab_set()
        except Exception:
            pass

        default_ads = bool(self.remove_ads_var.get())
        default_sens = bool(self.remove_sensitive_var.get())
        if not default_ads and not default_sens:
            default_ads, default_sens = True, True
        want_ads = tk.BooleanVar(value=default_ads)
        want_sens = tk.BooleanVar(value=default_sens)
        sens_lvl = tk.StringVar(value=self.sensitive_level_var.get() or "严格")
        cut_mode = tk.StringVar(value=self.ad_cut_mode_var.get() or "自动")

        top = ctk.CTkFrame(win, fg_color="#FFFFFF", corner_radius=8)
        top.pack(fill="x", padx=14, pady=(12, 8))

        self._checkbox(top, "广告", want_ads).pack(side="left", padx=(10, 8), pady=8)
        self._checkbox(top, "政治敏感", want_sens).pack(side="left", padx=8, pady=8)
        ctk.CTkLabel(top, text="标准").pack(side="left", padx=(10, 4))
        self._combo(top, variable=sens_lvl, values=list(self.font_family_maps.get("sensitive_level_var", {})) or ["严格", "平衡", "宽松"], state="readonly").pack(side="left", padx=4)
        ctk.CTkLabel(top, text="剪切").pack(side="left", padx=(10, 4))
        self._combo(top, variable=cut_mode, values=list(self.font_family_maps.get("ad_cut_mode_var", {})) or ["自动", "精确剪切", "重编码", "旧版"], state="readonly").pack(side="left", padx=4)

        summary_var = tk.StringVar(value="")
        row_bindings = []

        list_frame = ctk.CTkScrollableFrame(win, fg_color="#F8F9FA", corner_radius=8)
        list_frame.pack(fill="both", expand=True, padx=14, pady=6)

        def _sync_from_widgets():
            for item, en_var, kind_var, s_var, e_var in row_bindings:
                item["enabled"] = bool(en_var.get())
                item["kind"] = kind_var.get()
                ps = self._parse_cut_time(s_var.get())
                pe = self._parse_cut_time(e_var.get())
                if ps is not None:
                    item["start_time"] = ps
                if pe is not None:
                    item["end_time"] = pe

        def _update_summary(*_):
            _sync_from_widgets()
            enabled_items = [x for x in segments_state if x.get("enabled", True)]
            ad_n = sum(1 for x in enabled_items if x.get("kind") != "political_sensitive")
            se_n = sum(1 for x in enabled_items if x.get("kind") == "political_sensitive")
            tot_s = sum(max(0.0, float(x.get("end_time", 0)) - float(x.get("start_time", 0))) for x in enabled_items)
            summary_var.set(f"共 {len(segments_state)} 段 · 已勾选 {len(enabled_items)} 段（广告 {ad_n} / 政治敏感 {se_n}）· 预计剪除 {self._format_cut_time(tot_s)}")

        def _render_rows():
            row_bindings.clear()
            for child in list_frame.winfo_children():
                child.destroy()
            if not segments_state:
                ctk.CTkLabel(
                    list_frame,
                    text="暂无候选片段。点击右上角「AI 扫描」自动检测广告与政治敏感内容，或手动添加片段。",
                    text_color="#6E6E73",
                ).pack(pady=36)
                _update_summary()
                return

            for idx, item in enumerate(segments_state):
                card = ctk.CTkFrame(list_frame, fg_color="#FFFFFF", corner_radius=8, border_width=1, border_color="#E5E5EA")
                card.pack(fill="x", padx=6, pady=4)

                en_var = tk.BooleanVar(value=bool(item.get("enabled", True)))
                kind_var = tk.StringVar(value=str(item.get("kind") or "ad"))
                s_var = tk.StringVar(value=self._format_cut_time(item.get("start_time", item.get("start", 0))))
                e_var = tk.StringVar(value=self._format_cut_time(item.get("end_time", item.get("end", 0))))
                en_var.trace_add("write", _update_summary)
                kind_var.trace_add("write", _update_summary)

                head = ctk.CTkFrame(card, fg_color="transparent")
                head.pack(fill="x", padx=8, pady=(6, 2))
                self._checkbox(head, "", en_var).pack(side="left", padx=(0, 4))
                self._combo(head, variable=kind_var, values=["ad", "political_sensitive"], state="readonly").pack(side="left", padx=4)
                ctk.CTkLabel(head, text="起", text_color="#6E6E73").pack(side="left", padx=(6, 2))
                s_entry = self._entry(head, textvariable=s_var, width=84)
                s_entry.pack(side="left", padx=2)
                s_entry.bind("<FocusOut>", lambda _e: _update_summary())
                ctk.CTkLabel(head, text="止", text_color="#6E6E73").pack(side="left", padx=(6, 2))
                e_entry = self._entry(head, textvariable=e_var, width=84)
                e_entry.pack(side="left", padx=2)
                e_entry.bind("<FocusOut>", lambda _e: _update_summary())

                reason_txt = str(item.get("reason") or "").strip()
                det_txt = str(item.get("detector") or "llm")
                ctk.CTkLabel(head, text=f"[{det_txt}] {reason_txt}", text_color="#1D1D1F").pack(side="left", padx=10, fill="x", expand=True)

                def _delete_row(i=idx):
                    _sync_from_widgets()
                    segments_state.pop(i)
                    _render_rows()

                self._button(head, "删除", _delete_row, width=56).pack(side="right", padx=2)

                quote_txt = str(item.get("quote") or "").strip()
                if quote_txt:
                    ctk.CTkLabel(
                        card,
                        text=f"原文: {quote_txt}",
                        text_color="#6E6E73",
                        anchor="w",
                        justify="left",
                        wraplength=820,
                    ).pack(fill="x", padx=38, pady=(0, 6))

                row_bindings.append((item, en_var, kind_var, s_var, e_var))
            _update_summary()

        def _add_manual():
            _sync_from_widgets()
            segments_state.append({
                "id": f"cut_{len(segments_state) + 1:02d}",
                "kind": "political_sensitive" if want_sens.get() else "ad",
                "enabled": True,
                "detector": "manual",
                "start_time": 0.0,
                "end_time": 10.0,
                "reason": "人工手动添加屏蔽区间",
                "quote": "",
            })
            _render_rows()

        scan_btn_ref = {}

        def _run_scan():
            if not want_ads.get() and not want_sens.get():
                messagebox.showwarning("提示", "请至少勾选「广告」或「政治敏感」之一", parent=win)
                return
            scan_btn_ref["btn"].configure(state="disabled", text="AI 扫描中...")
            summary_var.set("正在调用 AI 全片扫描，请稍候...")
            cmd = self._build_remove_ads_cmd(
                target,
                remove_ads=want_ads.get(),
                remove_sensitive=want_sens.get(),
                sensitivity=sens_lvl.get(),
                cut_mode=cut_mode.get(),
                detect_only=True,
                redetect=True,
            )

            def _worker():
                err_msg = ""
                try:
                    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
                    if proc.returncode != 0:
                        err_msg = (proc.stderr or proc.stdout or f"exit {proc.returncode}")[-300:]
                except Exception as exc:
                    err_msg = str(exc)

                def _finish():
                    if not win.winfo_exists():
                        return
                    scan_btn_ref["btn"].configure(state="normal", text="AI 扫描")
                    if err_msg:
                        summary_var.set(f"扫描失败: {err_msg}")
                        messagebox.showerror("扫描失败", err_msg, parent=win)
                        return
                    _, new_json = self._find_project_cut_json(target)
                    segments_state.clear()
                    if new_json and os.path.isfile(new_json):
                        with open(new_json, "r", encoding="utf-8") as f:
                            loaded = json.load(f)
                        if isinstance(loaded, list):
                            for idx, seg in enumerate(loaded, 1):
                                if isinstance(seg, dict):
                                    it = dict(seg)
                                    it.setdefault("id", f"cut_{idx:02d}")
                                    it.setdefault("kind", "ad")
                                    it.setdefault("enabled", True)
                                    segments_state.append(it)
                    _render_rows()

                self.root.after(0, _finish)

            threading.Thread(target=_worker, daemon=True).start()

        def _confirm_cut():
            _sync_from_widgets()
            enabled_items = [x for x in segments_state if x.get("enabled", True)]
            if not enabled_items:
                messagebox.showwarning("提示", "当前没有勾选任何要剪除的片段", parent=win)
                return
            os.makedirs(os.path.dirname(cut_json_out), exist_ok=True)
            with open(cut_json_out, "w", encoding="utf-8") as f:
                json.dump(segments_state, f, ensure_ascii=False, indent=2)
            self.ad_cut_mode_var.set(cut_mode.get())
            self.sensitive_level_var.set(sens_lvl.get())
            win.destroy()
            self.run_remove_ads(
                target,
                segments_json=cut_json_out,
                cut_mode=cut_mode.get(),
                remove_ads=want_ads.get(),
                remove_sensitive=want_sens.get(),
                sensitivity=sens_lvl.get(),
            )

        scan_btn = self._button(top, "AI 扫描", _run_scan, primary=True, width=96)
        scan_btn.pack(side="right", padx=8, pady=6)
        scan_btn_ref["btn"] = scan_btn
        self._button(top, "+ 手动添加", _add_manual, width=96).pack(side="right", padx=4, pady=6)

        foot = ctk.CTkFrame(win, fg_color="#FFFFFF", corner_radius=8)
        foot.pack(fill="x", padx=14, pady=(6, 12))
        ctk.CTkLabel(foot, textvariable=summary_var, text_color="#1D1D1F").pack(side="left", padx=12, pady=10)
        self._button(foot, "确认剪除（输出到 noads/）", _confirm_cut, primary=True, width=190).pack(side="right", padx=10, pady=8)
        self._button(foot, "取消", win.destroy, width=80).pack(side="right", padx=4, pady=8)

        _render_rows()

    def run_remove_ads(
        self,
        target,
        *,
        segments_json=None,
        cut_mode=None,
        remove_ads=None,
        remove_sensitive=None,
        sensitivity=None,
    ):
        """Launch remove_ads.py in a background thread, streaming logs to tab3."""
        try:
            self.notebook.select(self.tab3)
        except Exception:
            pass
        self._reset_progress()
        self.status_label.configure(text="📺 正在识别并剪除指定片段...")
        self.log_text.configure(state="normal"); self.log_text.delete(1.0, tk.END); self.log_text.configure(state="disabled")
        eff_ads = self.remove_ads_var.get() if remove_ads is None else bool(remove_ads)
        eff_sens = self.remove_sensitive_var.get() if remove_sensitive is None else bool(remove_sensitive)
        if not eff_ads and not eff_sens:
            eff_ads = True
        eff_lvl = sensitivity or (self.sensitive_level_var.get() if getattr(self, "sensitive_level_var", None) else "strict")
        cmd = self._build_remove_ads_cmd(
            target,
            remove_ads=eff_ads,
            remove_sensitive=eff_sens,
            sensitivity=eff_lvl,
            cut_mode=cut_mode or self.ad_cut_mode_var.get(),
            segments_json=segments_json,
        )
        print(f"📺 [GUI] Launching remove_ads: {' '.join(cmd)}")
        self._set_run_state("running")
        threading.Thread(target=self._remove_ads_worker, args=(cmd,), daemon=True).start()

    def _remove_ads_worker(self, cmd):
        proc = None
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', bufsize=1)
            self._register_process(proc)
            self.root.after(0, lambda: self._set_run_state("running"))
            if proc.stdout:
                for line in proc.stdout:
                    self.root.after(0, self.log, line.strip())
            ret = proc.wait()
            if ret == 0:
                self.root.after(0, lambda: self.status_label.configure(text="✅ 净版剪除完成"))
                self.root.after(0, lambda: self._finish_progress(True))
            else:
                self.root.after(0, lambda: self.status_label.configure(text="❌ 净版剪除失败"))
                self.root.after(0, lambda: self._finish_progress(False))
        except Exception as e:
            self.root.after(0, lambda: self.log(f"❌ 净版剪除异常: {e}"))
            self.root.after(0, lambda: self._finish_progress(False))
        finally:
            if proc is not None:
                self._unregister_process(proc)
            self._prune_finished_processes()
            self.root.after(0, lambda: self._set_run_state("idle"))

    def _pop_ms(self, var, default):
        """Parse a pop-in timing entry; fall back to the default on garbage."""
        try:
            return max(0, int(float(str(var.get()).strip())))
        except (TypeError, ValueError):
            return default

    def save_settings(self, silent=False):
        data = {
            "input": self.input_var.get(),
            "output_dir": self.output_dir_var.get(),
            "custom_base_url": self.custom_base_url_var.get().strip(),
            "download_start": self.download_start_var.get().strip(),
            "download_end": self.download_end_var.get().strip(),
            "vendor": self.vendor_var.get(),
            "llm_vendor": self.vendor_var.get(),
            "llm_model": self.llm_model_var.get(),
            "model": transcription_model_value(self.whisper_var.get()),
            "asr_category": (
                self.asr_category_var.get()
                if hasattr(self, "asr_category_var")
                else "local"
            ),
            "local_asr_model": transcription_model_value(
                self.local_asr_model_var.get()
                if hasattr(self, "local_asr_model_var")
                else self.whisper_var.get()
            ),
            "cloud_asr_model": transcription_model_value(
                self.cloud_asr_model_var.get()
                if hasattr(self, "cloud_asr_model_var")
                else "openai:whisper-1"
            ),
            "source_fallback_model": transcription_model_value(
                self.source_fallback_model_var.get()
                if hasattr(self, "source_fallback_model_var")
                else "large-v2"
            ),
            "local_subtitle_path": (
                self.local_subtitle_var.get().strip()
                if hasattr(self, "local_subtitle_var")
                else ""
            ),
            "asr_api_base": (
                self.asr_api_base_var.get().strip()
                if hasattr(self, "asr_api_base_var")
                else ""
            ),
            "custom_transcription_models": list(
                getattr(self, "custom_transcription_models", [])
            ),
            "trans_mode": self._choice_value("trans_mode_var"),
            "quality": self._choice_value("quality_var"),
            "layout": self._choice_value("layout_var"),
            "main_lang": self._choice_value("main_lang_var"),
            "cn_font": self._font_family("cn_font_var"),
            "jp_font": self._font_family("jp_font_var"),
            "jp_size": self.jp_size_var.get(),
            "en_font": self._font_family("en_font_var"),
            "cn_size": self.cn_size_var.get(),
            "en_size": self.en_size_var.get(),
            "cn_color": self._choice_value("cn_color_var"),
            "en_color": self._choice_value("en_color_var"),
            "bg_box": self.bg_box_var.get(),
            "bg_opacity": int(round(self.bg_opacity_var.get())),
            "bg_color": self._choice_value("bg_color_var"),
            "char_pop_mode": self._choice_value("char_pop_mode_var"),
            "char_pop_fade": self._pop_ms(self.char_pop_fade_var, 120),
            "preview_backdrop": self.preview_backdrop_var.get(),
            "api_key": self.api_key_var.get(),
            "multilang": self.multilang_var.get(),
            "remove_ads": self.remove_ads_var.get(),
            "remove_sensitive": self.remove_sensitive_var.get(),
            "sensitive_level": self._choice_value("sensitive_level_var"),
            "ad_detector": self._choice_value("ad_detector_var"),
            "ad_cut_mode": self._choice_value("ad_cut_mode_var"),
            "notes_level": self._choice_value("notes_level_var"),
            "note_top": int(round(_clamp_note_top(self.note_top_var.get()))),
            "note_box": self.note_box_var.get(),
            "note_type": self._choice_value("note_type_var"),
            "note_font": self._font_family("note_font_var"),
            "note_size": self.note_size_var.get().strip(),
            "cn_type": self._choice_value("cn_type_var"),
            "en_type": self._choice_value("en_type_var"),
            **self._sub_offset_settings(),
            "sub_position": normalize_sub_position(self._choice_value("sub_position_var")),
            "note_box_opacity": int(round(self.note_box_opacity_var.get())),
            "cookies": self._choice_value("cookies_var"),
            "cookies_path": self.cookies_path_var.get(),
            "note_box_color": self._choice_value("note_box_color_var"),
            "note_color": self._choice_value("note_color_var"),
            "note_outline_color": self._choice_value("note_outline_color_var"),
            "cn_outline_color": self._choice_value("cn_outline_color_var"),
            "en_outline_color": self._choice_value("en_outline_color_var"),
            "jp_type": self._choice_value("jp_type_var"),
            "jp_color": self._choice_value("jp_color_var"),
            "jp_outline_color": self._choice_value("jp_outline_color_var"),
            "sync_gdrive": self.sync_gdrive_var.get(),
            "force_upload": bool(self.force_upload_var.get()),
            "force_bili": bool(self.force_bili_var.get()),
            "force_wechat": bool(self.force_wechat_var.get()),
            "force_xhs": bool(self.force_xhs_var.get()),
            "gdrive_enabled": self.gdrive_enabled_var.get(),
            **{f"{d}_enabled": self.drive_enabled_vars[d].get() for d in CLOUD_DRIVES},
            **{f"{d}_sync_dir": self.drive_dir_vars[d].get() for d in CLOUD_DRIVES},
            "transcription_enabled": self.transcription_enabled_var.get(),
            "translation_enabled": self.translation_enabled_var.get(),
            "burn_enabled": self.burn_enabled_var.get(),
            "upload_enabled": self.upload_enabled_var.get(),
            "prompt_download_enabled": bool(self.prompt_download_var.get()),
            "prompt_download_text": self.prompt_text_var.get(),
            "wechat_enabled": self.wechat_enabled_var.get(),
            "wechat_public": self.wechat_public_var.get(),
            "bili_public": self.bili_public_var.get(),
            "xhs_enabled": self.xhs_enabled_var.get(),
            "xhs_public": self.xhs_public_var.get(),
            "sub_border_color": self._choice_value("sub_border_color_var"),
            "note_border_color": self._choice_value("note_border_color_var"),
            "wechat_collection": self._selected_wechat_collection() or "",
            "wechat_collections": [str(c) for c in self.settings.get("wechat_collections", [])],
            "vendor_default_models": self.vendor_default_models,
            "ui_mode": normalize_ui_mode(
                getattr(self, "ui_mode", self.settings.get("ui_mode", "classic"))
            ),
            "studio_theme": normalize_studio_theme(
                getattr(self, "studio_theme", self.settings.get("studio_theme", "light"))
            ),
            "preview_volume": int(
                round(max(0.0, min(100.0, float(self.preview_volume_var.get()))))
            ),
            "preview_muted": bool(self.preview_muted_var.get()),
        }
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4, ensure_ascii=False)
            self.settings = data
            if not silent:
                messagebox.showinfo("成功", "当前配置已保存为默认设置。")
            return True
        except Exception as e:
            if not silent:
                messagebox.showerror("错误", f"保存失败: {str(e)}")
            return False

    def _switch_ui_mode(self, target_mode):
        """Persist target UI mode and relaunch seamlessly when idle."""
        if getattr(self, "_run_state", "idle") != "idle" or self._running_processes():
            messagebox.showwarning("提示", "任务运行中，请先等待完成或中止后再切换界面模式。")
            return False
        self._stop_preview_player()
        target = normalize_ui_mode(target_mode)
        self.ui_mode = target
        self.settings["ui_mode"] = target
        if not self.save_settings(silent=True):
            return False
        self._relaunch_app()
        return True

    def _relaunch_app(self):
        """Replace current process so the requested UI mode boots cleanly."""
        clean_args = strip_ui_cli_args(sys.argv[1:])
        script_path = os.path.abspath(__file__)
        try:
            self.root.destroy()
        except Exception:
            pass
        os.execv(sys.executable, [sys.executable, script_path, *clean_args])

if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    _ui_mode = resolve_ui_mode(sys.argv[1:])
    root = tk.Tk()
    # Set app icon early (before any widgets) so Cmd+Tab switcher picks it up
    try:
        from mac_icon import set_macos_app_icon
        _icon_name = "autosub_gui_neon.png" if sys.platform == "darwin" else "autosub.ico"
        set_macos_app_icon(root, os.path.join(CURRENT_DIR, _icon_name))
    except Exception:
        pass
    app = create_gui(root, ui_mode=_ui_mode)
    root.mainloop()
