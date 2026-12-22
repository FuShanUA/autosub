#!/usr/bin/env python3
"""Generate platform-ready video covers from an existing frame or FFmpeg."""

from __future__ import annotations

import functools
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from typing import Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps

try:
    import cv2
except ImportError:  # OpenCV is optional; brightness still works without it.
    cv2 = None

try:
    import numpy as np
except ImportError:
    np = None


COVER_SIZES = {
    "landscape": (1146, 717),
    "wide": (1920, 1080),
    "portrait": (1080, 1440),
    "share": (1080, 810),
}

_PLATFORM_ALIASES = {
    "bilibili": "bili",
    "bili": "bili",
    "wechat": "wechat",
    "weixin": "wechat",
    "wx": "wechat",
}

_COVER_STYLE_VERSION = "kaiti-alliance-lower-safe-v19"
_FONT_FALLBACKS = (
    os.path.join(os.path.dirname(__file__), "fonts", "LXGWWenKai-Medium.ttf"),
    "/Users/shanfu/Library/Fonts/LXGWWenKai-Medium.ttf",
    "/Users/shanfu/Library/Fonts/SourceHanSansSC-Heavy.otf",
    "/System/Library/Fonts/ヒラギノ角ゴシック W9.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W8.ttc",
    "/System/Library/Fonts/Supplemental/Impact.ttf",
    "/System/Library/Fonts/Supplemental/DIN Condensed Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Black.ttf",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
)

_COVER_BACKGROUND = (216, 8, 0)
_COVER_TITLE = (255, 255, 255)
_COVER_SHADOW = (255, 255, 255)
_COVER_DATE_BACKGROUND = (255, 212, 0)
_COVER_DATE_TEXT = (17, 17, 17)
_COVER_DATE_BORDER = (255, 255, 255)
_TITLE_CENTER_Y_RATIO = 0.62
_TITLE_MIN_TOP_RATIO = 0.55
_TITLE_BOTTOM_MARGIN_RATIO = 0.045
_BILI_BADGE_WIDTH_RATIO = 0.18
_MIN_FRAME_BRIGHTNESS = 40.0
_MIN_FALLBACK_FRAME_BRIGHTNESS = 8.0
_SAMPLE_FRAME_COUNT = 24
_DENSE_SAMPLE_FRAME_COUNT = 96
# Host plus every guest is the target; keep sampling until that many
# subjects turn up, then accept the best frame found.
_DENSE_SAMPLE_MIN_SUBJECTS = 3
_FACE_MODEL_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "models",
    "face_detection_yunet_2023mar.onnx",
)
_FACE_DETECTION_CONFIDENCE = 0.6
_COMPOSITION_NONE = 0
_COMPOSITION_SINGLE = 1
_COMPOSITION_PANEL = 2
_COMPOSITION_CONVERSATION = 3
_COMPOSITION_LABELS = {
    _COMPOSITION_NONE: "无主体",
    _COMPOSITION_SINGLE: "单人",
    _COMPOSITION_PANEL: "多人",
    _COMPOSITION_CONVERSATION: "对谈",
}
_MIN_SUBJECT_FACE_AREA = 0.0018
_MIN_SINGLE_FACE_AREA = 0.0035
_SUBJECT_AREA_RATIO_TO_LARGEST = 0.22
# A face covering this share of the frame is fully legible; a larger one
# adds nothing, so a tight close-up and a two-shot of two medium faces
# compare on equal footing.
_FULL_FACE_AREA = 0.05
_MAX_PANEL_SUBJECTS = 5
_MAX_ACCEPTABLE_SUBJECTS = 8


def _normalize_orientation(orientation: str) -> Tuple[str, Tuple[int, int]]:
    key = str(orientation).strip().lower()
    if key in ("bilibili", "bili", "horizontal"):
        key = "landscape"
    if key in ("bilibili_wide", "bili_wide", "16:9", "16x9"):
        key = "wide"
    if key in ("bilibili_4x3", "bili_4x3", "4:3", "4x3"):
        key = "share"
    if key in ("wechat", "weixin", "wx", "vertical", "card"):
        key = "portrait"
    if key in ("wechat_share", "share_card"):
        key = "share"
    if key not in COVER_SIZES:
        raise ValueError(f"Unsupported cover orientation: {orientation}")
    return key, COVER_SIZES[key]


def _default_platform_orientation(platform_key: str) -> str:
    if platform_key == "bili":
        return "wide"
    if platform_key == "wechat":
        return "portrait"
    raise ValueError(f"Unsupported cover platform: {platform_key}")


def cover_output_path(
    video_path: str, platform: str, orientation: Optional[str] = None
) -> str:
    """Return a stable, platform-specific cover path beside a video."""
    key = _PLATFORM_ALIASES.get(str(platform).strip().lower())
    if not key:
        raise ValueError(f"Unsupported cover platform: {platform}")
    orientation_key, _ = _normalize_orientation(
        orientation or _default_platform_orientation(key)
    )
    if key == "bili":
        if orientation_key == "wide":
            suffix = "bili"
        elif orientation_key == "share":
            suffix = "bili.4x3"
        else:
            suffix = f"bili.{orientation_key}"
    elif key == "wechat":
        if orientation_key == "portrait":
            suffix = "wechat"
        elif orientation_key == "share":
            suffix = "wechat.share"
        else:
            suffix = f"wechat.{orientation_key}"
    else:
        suffix = key
    return os.path.splitext(os.path.abspath(video_path))[0] + f".cover.{suffix}.jpg"


def find_existing_frame(video_path: str) -> Optional[str]:
    """Find an existing still image that can seed a generated cover."""
    base = os.path.splitext(os.path.abspath(video_path))[0]
    original_base = base[:-8] if base.endswith("_hardsub") else base
    candidates = [
        base + ".jpg",
        base + ".jpeg",
        base + ".png",
        original_base + ".jpg",
        original_base + ".jpeg",
        original_base + ".png",
        original_base + ".poster.jpg",
    ]
    for candidate in candidates:
        if not os.path.isfile(candidate):
            continue
        try:
            with Image.open(candidate) as image:
                image.verify()
            return candidate
        except Exception:
            continue
    return None


def _normalize_publish_date(value) -> str:
    """Normalize common yt-dlp date fields to YYYY-MM-DD."""
    text = str(value or "").strip()
    if not text:
        return ""
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    if re.fullmatch(r"\d{10}", text):
        try:
            from datetime import datetime

            return datetime.fromtimestamp(int(text)).date().isoformat()
        except Exception:
            return ""
    try:
        from datetime import datetime

        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.date().isoformat()
    except Exception:
        return ""


def _publish_date_from_info(data: dict) -> str:
    if not isinstance(data, dict):
        return ""
    for key in (
        "publish_date",
        "upload_date",
        "release_date",
        "published_date",
    ):
        normalized = _normalize_publish_date(data.get(key))
        if normalized:
            return normalized
    for key in ("timestamp", "release_timestamp"):
        value = data.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            normalized = _normalize_publish_date(int(value))
            if normalized:
                return normalized
    return ""


def _read_publish_date(video_path: str) -> str:
    """Read the publish date saved beside the source or hardsub video."""
    base = os.path.splitext(os.path.abspath(video_path))[0]
    original_base = base[:-8] if base.endswith("_hardsub") else base
    filename_match = re.search(
        r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)",
        os.path.basename(video_path),
    )
    if filename_match:
        normalized = _normalize_publish_date(filename_match.group(1))
        if normalized:
            return normalized
    candidates = []
    for current_base in (base, original_base):
        candidates.extend(
            (
                current_base + ".video_metadata.json",
                current_base + ".info.json",
            )
        )
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                normalized = _normalize_publish_date(data.get("publish_date"))
                if normalized:
                    return normalized
                normalized = _publish_date_from_info(data)
                if normalized:
                    return normalized
        except (OSError, ValueError, json.JSONDecodeError):
            continue
    # Directory names can contain literal [video_id] brackets, which glob()
    # interprets as character classes.
    info_files = [
        os.path.join(os.path.dirname(video_path) or ".", name)
        for name in os.listdir(os.path.dirname(video_path) or ".")
        if name.endswith(".info.json")
    ]
    if len(info_files) == 1:
        try:
            with open(info_files[0], "r", encoding="utf-8") as handle:
                data = json.load(handle)
            normalized = _publish_date_from_info(data)
            if normalized:
                return normalized
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    return ""


def _find_ffmpeg() -> Optional[str]:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for path in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if os.path.isfile(path):
            return path
    return None


def _video_duration_seconds(video_path: str, ffmpeg: str) -> Optional[float]:
    try:
        result = subprocess.run(
            [ffmpeg, "-i", video_path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            timeout=15,
            check=False,
        )
    except Exception:
        return None
    match = re.search(
        r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)", result.stderr or ""
    )
    if not match:
        return None
    return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))


def _frame_brightness(path: str) -> float:
    with Image.open(path) as image:
        gray = image.convert("L").resize((64, 64))
        return sum(gray.getdata()) / (64 * 64)


def _image_brightness(image: Image.Image) -> float:
    gray = image.convert("L").resize((64, 64))
    return sum(gray.getdata()) / (64 * 64)


def _frame_is_usable(path: str) -> bool:
    """Whether a frame is bright enough to be preferred for a cover."""
    try:
        return (
            _frame_is_valid(path)
            and _frame_brightness(path) >= _MIN_FRAME_BRIGHTNESS
        )
    except Exception:
        return False


def _frame_is_valid(path: str) -> bool:
    """Reject corrupt, tiny, and near-black frames before cover generation."""
    try:
        if not os.path.isfile(path) or os.path.getsize(path) < 3000:
            return False
        return _frame_brightness(path) >= _MIN_FALLBACK_FRAME_BRIGHTNESS
    except Exception:
        return False


@functools.lru_cache(maxsize=1)
def _face_cascades():
    if cv2 is None:
        return ()
    cascades = []
    cascade_names = (
        "haarcascade_frontalface_default.xml",
        "haarcascade_frontalface_alt2.xml",
        "haarcascade_profileface.xml",
    )
    for name in cascade_names:
        path = os.path.join(cv2.data.haarcascades, name)
        cascade = cv2.CascadeClassifier(path)
        if not cascade.empty():
            cascades.append((cascade, name == "haarcascade_profileface.xml"))
    return tuple(cascades)


def _boxes_match(first, second) -> bool:
    """Whether two Haar detections describe the same face."""
    x0, y0, w0, h0 = first
    x1, y1, w1, h1 = second
    ix = max(0, min(x0 + w0, x1 + w1) - max(x0, x1))
    iy = max(0, min(y0 + h0, y1 + h1) - max(y0, y1))
    intersection = ix * iy
    if intersection == 0:
        return False
    area0 = w0 * h0
    area1 = w1 * h1
    union = area0 + area1 - intersection
    return intersection / union >= 0.25 or intersection / min(area0, area1) >= 0.55


def _deduplicate_faces(detections):
    unique = []
    for face in detections:
        if not any(_boxes_match(face, existing) for existing in unique):
            unique.append(face)
    return unique


def _face_bboxes(image: Image.Image):
    """Return face boxes; YuNet when its model ships, Haar cascades otherwise."""
    boxes = _yunet_face_boxes(image)
    if boxes is not None:
        return boxes
    return _haar_face_boxes(image)


_yunet_local = threading.local()


def _yunet_detector():
    """Per-thread YuNet detector, or None when OpenCV cannot run it."""
    if cv2 is None or np is None or not hasattr(cv2, "FaceDetectorYN"):
        return None
    if not os.path.isfile(_FACE_MODEL_PATH):
        return None
    detector = getattr(_yunet_local, "detector", None)
    if detector is None:
        try:
            detector = cv2.FaceDetectorYN.create(
                _FACE_MODEL_PATH,
                "",
                (320, 320),
                _FACE_DETECTION_CONFIDENCE,
                0.3,
                5000,
            )
        except Exception:
            detector = None
        _yunet_local.detector = detector
    return detector


def _yunet_face_boxes(image: Image.Image):
    """Detect faces with a small DNN; None means the detector is unavailable.

    Haar cascades mistake microphones and studio props for faces, which
    inflates the subject count of single-camera shots and hides the frames
    that actually show everyone.
    """
    detector = _yunet_detector()
    if detector is None:
        return None
    rgb = image.convert("RGB")
    array = np.asarray(rgb)[:, :, ::-1].copy()
    height, width = array.shape[:2]
    try:
        detector.setInputSize((width, height))
        _, faces = detector.detect(array)
    except Exception:
        return None
    if faces is None or len(faces) == 0:
        return []
    min_size = max(24, int(width * 0.025))
    boxes = []
    for face in np.asarray(faces).reshape(-1, 15):
        x, y, box_width, box_height = (int(round(value)) for value in face[:4])
        confidence = float(face[-1])
        if confidence < _FACE_DETECTION_CONFIDENCE:
            continue
        if min(box_width, box_height) < min_size:
            continue
        boxes.append((x, y, box_width, box_height))
    return boxes


def _haar_face_boxes(image: Image.Image):
    """Return deduplicated Haar face boxes, including profile-facing faces."""
    cascades = _face_cascades()
    if not cascades or np is None:
        return []

    rgb = image.convert("RGB")
    detection_widths = {image.width}
    if image.width > 640:
        detection_widths.add(640)

    detections = []
    for detection_width in sorted(detection_widths, reverse=True):
        if detection_width == image.width:
            candidate_image = rgb
            scale = 1.0
        else:
            detection_height = max(
                1, round(image.height * detection_width / image.width)
            )
            candidate_image = rgb.resize(
                (detection_width, detection_height), Image.Resampling.BILINEAR
            )
            scale = image.width / detection_width

        array = np.asarray(candidate_image)
        frame = cv2.cvtColor(array, cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray_variants = [gray]
        if float(np.mean(gray)) < 80.0:
            clahe = cv2.createCLAHE(
                clipLimit=2.5, tileGridSize=(8, 8)
            )
            gray_variants.append(clahe.apply(gray))

        min_size = (
            max(24, int(candidate_image.width * 0.025)),
            max(24, int(candidate_image.height * 0.025)),
        )

        for detection_gray in gray_variants:
            for cascade, detect_flipped_profile in cascades:
                target_gray = (
                    cv2.flip(detection_gray, 1)
                    if detect_flipped_profile
                    else detection_gray
                )
                faces = cascade.detectMultiScale(
                    target_gray,
                    scaleFactor=1.1,
                    minNeighbors=5,
                    minSize=min_size,
                )
                if faces is None or len(faces) == 0:
                    continue
                for face in np.asarray(faces).reshape(-1, 4):
                    x, y, width, height = map(int, face)
                    if detect_flipped_profile:
                        x = candidate_image.width - x - width
                    detections.append(
                        (
                            int(x * scale),
                            int(y * scale),
                            int(width * scale),
                            int(height * scale),
                        )
                    )

    return _deduplicate_faces(detections)


def _largest_face_bbox(image: Image.Image):
    faces = _face_bboxes(image)
    return max(faces, key=lambda face: face[2] * face[3]) if faces else None


def _face_geometry(
    image_width: int,
    image_height: int,
    faces: Sequence[Tuple[int, int, int, int]],
):
    """Normalize face boxes into area ratios and center coordinates."""
    image_area = max(1, image_width * image_height)
    width_denominator = max(1, image_width)
    height_denominator = max(1, image_height)
    geometry = []
    for x, y, width, height in faces:
        area = (width * height) / image_area
        center_x = (x + width / 2) / width_denominator
        center_y = (y + height / 2) / height_denominator
        geometry.append((area, center_x, center_y))
    return geometry


def _subject_faces(
    image_width: int,
    image_height: int,
    faces: Sequence[Tuple[int, int, int, int]],
):
    """Split detections into likely subjects and background/audience faces."""
    geometry = _face_geometry(image_width, image_height, faces)
    if not geometry:
        return [], []
    largest_area = max(item[0] for item in geometry)
    threshold = max(
        _MIN_SUBJECT_FACE_AREA,
        largest_area * _SUBJECT_AREA_RATIO_TO_LARGEST,
    )
    subjects = [item for item in geometry if item[0] >= threshold]
    background = [item for item in geometry if item[0] < threshold]
    return subjects, background


def _center_is_in_frame(center_x: float, center_y: float) -> bool:
    return 0.06 <= center_x <= 0.94 and 0.08 <= center_y <= 0.92


def _is_conversation_pair(subjects) -> bool:
    """Whether two prominent faces look like an interview/conversation frame."""
    if len(subjects) != 2:
        return False
    (area_a, x_a, y_a), (area_b, x_b, y_b) = subjects
    largest_area = max(area_a, area_b)
    smallest_area = min(area_a, area_b)
    if largest_area <= 0 or smallest_area / largest_area < 0.40:
        return False
    if area_a + area_b < 0.008:
        return False
    horizontal_distance = abs(x_a - x_b)
    vertical_distance = abs(y_a - y_b)
    return (
        0.10 <= horizontal_distance <= 0.85
        and vertical_distance <= 0.30
        and all(_center_is_in_frame(x, y) for _, x, y in subjects)
    )


def _is_panel_group(subjects) -> bool:
    """Whether several prominent faces form a panel or multi-guest frame."""
    if not 3 <= len(subjects) <= _MAX_PANEL_SUBJECTS:
        return False
    areas = [area for area, _, _ in subjects]
    largest_area = max(areas)
    smallest_area = min(areas)
    if largest_area <= 0 or smallest_area / largest_area < 0.30:
        return False
    if sum(areas) < 0.012:
        return False
    xs = [x for _, x, _ in subjects]
    ys = [y for _, _, y in subjects]
    if max(xs) - min(xs) < 0.15:
        return False
    if max(ys) - min(ys) > 0.35:
        return False
    return all(_center_is_in_frame(x, y) for _, x, y in subjects)


def _composition_metrics(
    image_width: int,
    image_height: int,
    faces: Sequence[Tuple[int, int, int, int]],
):
    """Classify a frame as conversation, panel, single subject, or no subject."""
    subjects, background = _subject_faces(image_width, image_height, faces)
    subject_count = len(subjects)
    background_count = len(background)
    if subject_count == 0:
        return _COMPOSITION_NONE, subjects, background_count
    if subject_count == 1:
        area, center_x, center_y = subjects[0]
        if (
            area >= _MIN_SINGLE_FACE_AREA
            and background_count <= 4
            and _center_is_in_frame(center_x, center_y)
        ):
            return _COMPOSITION_SINGLE, subjects, background_count
        return _COMPOSITION_NONE, subjects, background_count
    if subject_count == 2:
        if _is_conversation_pair(subjects):
            return _COMPOSITION_CONVERSATION, subjects, background_count
        return _COMPOSITION_SINGLE, subjects, background_count
    if subject_count <= _MAX_PANEL_SUBJECTS:
        if _is_panel_group(subjects):
            return _COMPOSITION_PANEL, subjects, background_count
        return _COMPOSITION_SINGLE, subjects, background_count
    if subject_count <= _MAX_ACCEPTABLE_SUBJECTS:
        return _COMPOSITION_SINGLE, subjects, background_count
    return _COMPOSITION_NONE, subjects, background_count


def _face_score(
    image: Image.Image,
    faces: Sequence[Tuple[int, int, int, int]],
    brightness: float,
) -> float:
    """Score a frame by conversational composition, not raw face count."""
    if cv2 is None or np is None or not faces:
        return 2.0 * brightness

    gray = cv2.cvtColor(
        cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR), cv2.COLOR_BGR2GRAY
    )
    sharpness = min(1.0, cv2.Laplacian(gray, cv2.CV_64F).var() / 300.0)
    composition, subjects, background_count = _composition_metrics(
        image.width, image.height, faces
    )
    base_scores = {
        _COMPOSITION_NONE: 0.0,
        _COMPOSITION_SINGLE: 220.0,
        _COMPOSITION_PANEL: 420.0,
        _COMPOSITION_CONVERSATION: 500.0,
    }
    subject_areas = [area for area, _, _ in subjects]
    total_subject_area = sum(subject_areas)
    largest_subject_area = max(subject_areas) if subject_areas else 0.0

    score = base_scores[composition]
    score += 100.0 * min(1.0, total_subject_area / 0.10)
    score += 60.0 * min(1.0, largest_subject_area / 0.05)
    score += 4.0 * sharpness
    score += 2.0 * brightness
    if subjects:
        average_center_distance = sum(
            abs(center_x - 0.5) for _, center_x, _ in subjects
        ) / len(subjects)
        score -= 20.0 * average_center_distance
        largest_subject_area = max(area for area, _, _ in subjects)
        if largest_subject_area > 0.22:
            score -= 220.0 * min(1.0, largest_subject_area / 0.45)
        for _, _, center_y in subjects:
            if center_y > 0.68:
                score -= 120.0 * min(1.0, (center_y - 0.68) / 0.24)
                break
    score -= 18.0 * background_count
    score -= 35.0 * max(0, len(subjects) - _MAX_PANEL_SUBJECTS)
    if composition == _COMPOSITION_NONE:
        score -= 8.0 * len(faces)
    return score


def _frame_face_score(path: str) -> float:
    """Prefer conversation/panel composition, then subject area and clarity."""
    with Image.open(path) as image:
        rgb = image.convert("RGB")
        brightness = _frame_brightness(path) / 255.0
        faces = _face_bboxes(rgb)
        return _face_score(rgb, faces, brightness)


def _visible_subjects(subjects) -> float:
    """Count how many people a frame shows legibly.

    Each subject face counts proportionally up to _FULL_FACE_AREA. A wide
    shot where everyone is small therefore loses to a close-up of the
    speaker, while a split-screen or panel where every face is clear keeps
    the lead over any single-person frame.
    """
    return sum(min(1.0, area / _FULL_FACE_AREA) for area, _, _ in subjects)


def _frame_face_rank(path: str) -> Tuple[int, float, int, int, float]:
    """Return composition, score, face count, subject count, visible people."""
    with Image.open(path) as image:
        rgb = image.convert("RGB")
        faces = _face_bboxes(rgb)
        brightness = _frame_brightness(path) / 255.0
        score = _face_score(rgb, faces, brightness)
        composition, subjects, _ = _composition_metrics(
            rgb.width, rgb.height, faces
        )
        return (
            composition,
            score,
            len(faces),
            len(subjects),
            _visible_subjects(subjects),
        )


def _rank_key(
    composition: int, score: float, subject_count: int, visible: float
) -> Tuple[float, int, float]:
    """Order frames so the one showing the most legible people wins.

    A brief cutaway that adds one more small face must not outrank the
    speaker's own close-up, so faces are weighted by size rather than
    counted. Crowds beyond the acceptable limit score zero, keeping
    audience shots below any frame with a real subject; composition and
    score then break ties.
    """
    if subject_count > _MAX_ACCEPTABLE_SUBJECTS:
        visible = 0.0
    return (
        visible,
        composition,
        score,
    )


def _frame_rank_key(rank: Tuple[int, float, int, int, float]) -> Tuple[float, int, float]:
    """Rank key for a tuple returned by _frame_face_rank."""
    composition, score, _, subject_count, visible = rank
    return _rank_key(composition, score, subject_count, visible)


def _ranked_candidate(frame: str, timestamp: float):
    """Bundle a sampled frame with the values extract_best_frame ranks on."""
    composition, score, face_count, subject_count, visible = _frame_face_rank(frame)
    return (
        score,
        composition,
        face_count,
        subject_count,
        visible,
        frame,
        timestamp,
    )


def _sample_video_frames(
    video_path: str,
    temp_dir: str,
    ffmpeg: str,
    duration: Optional[float],
    frame_count: Optional[int] = None,
) -> list[Tuple[float, str]]:
    """Sample a bounded set of timestamps instead of scanning the whole video.

    A whole-video low-fps scan can exceed its timeout on long files. Seeking a
    fixed number of timestamps keeps runtime bounded. Dim but visible frames
    are retained so dark videos can still get a subject-aware cover.
    """
    sample_count = max(2, int(frame_count or _SAMPLE_FRAME_COUNT))
    if duration and duration > 0:
        start = duration * 0.05
        end = duration * 0.95
        timestamps = [
            start + (end - start) * index / (sample_count - 1)
            for index in range(sample_count)
        ]
    else:
        timestamps = [
            1.0,
            5.0,
            10.0,
            20.0,
            30.0,
            45.0,
            60.0,
            90.0,
        ][:sample_count]

    frames = []
    for index, timestamp in enumerate(timestamps, start=1):
        candidate = os.path.join(temp_dir, f"sample-{index:04d}.jpg")
        try:
            subprocess.run(
                [
                    ffmpeg,
                    "-ss",
                    f"{max(0.0, timestamp):.3f}",
                    "-i",
                    video_path,
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=640:-2",
                    "-q:v",
                    "3",
                    candidate,
                    "-y",
                    "-update",
                    "1",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
        except Exception:
            continue
        if _frame_is_valid(candidate):
            frames.append((max(0.0, timestamp), candidate))
    return frames


def extract_best_frame(video_path: str, output_path: str) -> str:
    """Extract a subject-aware, non-blank frame from a video."""
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found for cover frame extraction")

    duration = _video_duration_seconds(video_path, ffmpeg)
    os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)
    candidates = []
    with tempfile.TemporaryDirectory(prefix="autosub-cover-") as temp_dir:
        sampled_frames = _sample_video_frames(
            video_path, temp_dir, ffmpeg, duration
        )
        for timestamp, frame in sampled_frames:
            candidates.append(_ranked_candidate(frame, timestamp))

        # Multi-person layouts are often brief cutaways between single-camera
        # shots, so a sparse pass that has not yet found the host with every
        # guest is weak evidence that no such frame exists.
        if candidates and max(item[3] for item in candidates) < _DENSE_SAMPLE_MIN_SUBJECTS:
            dense_frames = _sample_video_frames(
                video_path,
                temp_dir,
                ffmpeg,
                duration,
                frame_count=_DENSE_SAMPLE_FRAME_COUNT,
            )
            existing_timestamps = {item[6] for item in candidates}
            for timestamp, frame in dense_frames:
                if timestamp in existing_timestamps:
                    continue
                candidates.append(_ranked_candidate(frame, timestamp))

        if not candidates:
            raise RuntimeError(
                "ffmpeg could not extract a bright enough cover frame"
            )

        ranked = sorted(
            candidates,
            key=lambda item: _rank_key(item[1], item[0], item[3], item[4]),
            reverse=True,
        )
        validated = []
        selected = None
        for rank, (
            sample_score,
            sample_composition,
            sample_face_count,
            sample_subject_count,
            sample_visible,
            sample_path,
            timestamp,
        ) in enumerate(
            ranked[:8], start=1
        ):
            full_frame = os.path.join(temp_dir, f"validated-{rank}.jpg")
            extracted = False
            try:
                subprocess.run(
                    [
                        ffmpeg,
                        "-ss",
                        f"{timestamp:.3f}",
                        "-i",
                        video_path,
                        "-frames:v",
                        "1",
                        "-q:v",
                        "2",
                        full_frame,
                        "-y",
                        "-update",
                        "1",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=25,
                    check=False,
                )
                extracted = _frame_is_valid(full_frame)
            except Exception:
                extracted = False

            if not extracted:
                continue
            (
                full_composition,
                full_score,
                full_face_count,
                full_subject_count,
                full_visible,
            ) = _frame_face_rank(full_frame)
            validated.append(
                (
                    full_score,
                    full_composition,
                    full_face_count,
                    full_subject_count,
                    full_visible,
                    full_frame,
                    timestamp,
                )
            )
            # The frame must still show the same people at full resolution; a
            # low-resolution false positive usually does not survive this.
            if (
                full_visible >= sample_visible * 0.8
                and full_score >= max(5.0, sample_score * 0.6)
            ):
                selected = (
                    full_score,
                    full_composition,
                    full_face_count,
                    full_subject_count,
                    full_visible,
                    full_frame,
                    timestamp,
                )
                break

        if selected is None and validated:
            selected = max(
                validated,
                key=lambda item: _rank_key(item[1], item[0], item[3], item[4]),
            )
        if selected is None:
            raise RuntimeError("ffmpeg could not extract a bright enough cover frame")

        (
            best_score,
            best_composition,
            best_face_count,
            best_subject_count,
            best_visible,
            best,
            timestamp,
        ) = selected
        shutil.copy2(best, output_path)
        composition_label = _COMPOSITION_LABELS.get(best_composition, "未知")
        print(
            f">>> 封面选帧: {timestamp:.2f}s "
            f"(构图: {composition_label}, 人脸: {best_face_count}, "
            f"主体: {best_subject_count}, 可见: {best_visible:.2f}, "
            f"评分: {best_score:.2f})"
        )
    return output_path


@functools.lru_cache(maxsize=1)
def _find_kaiti_font() -> Optional[Tuple[str, int]]:
    """Find a bold Kai face on macOS without depending on one asset hash."""
    paths = []
    fc_match = shutil.which("fc-match")
    if fc_match:
        try:
            result = subprocess.run(
                [fc_match, "-f", "%{file}", "Kaiti SC:style=Black"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                errors="replace",
                timeout=5,
                check=False,
            )
            matched = result.stdout.strip()
            if matched and os.path.isfile(matched):
                paths.append(matched)
        except Exception:
            pass

    paths.extend(
        glob.glob(
            "/System/Library/AssetsV2/com_apple_MobileAsset_Font8/*/AssetData/Kaiti.ttc"
        )
    )

    for wanted_style in ("Black", "Bold"):
        for path in paths:
            for index in range(12):
                try:
                    font = ImageFont.truetype(path, size=16, index=index)
                except Exception:
                    break
                family, style = font.getname()
                if (
                    family in ("Kaiti SC", "Kaiti TC", "STKaiti")
                    and style == wanted_style
                ):
                    return path, index
    return None


@functools.lru_cache(maxsize=1)
def _find_alliance_font() -> Optional[Tuple[str, int]]:
    """Find an authorized Alliance No. 2 face without accepting fc-match fallbacks."""
    paths = []
    fc_list = shutil.which("fc-list")
    if fc_list:
        try:
            result = subprocess.run(
                [fc_list, "Alliance No. 2", "file"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                errors="replace",
                timeout=5,
                check=False,
            )
            paths.extend(line.strip() for line in result.stdout.splitlines() if line.strip())
        except Exception:
            pass

    paths.extend(
        glob.glob("/Users/shanfu/Library/Fonts/*Alliance*No*2*")
        + glob.glob("/Library/Fonts/*Alliance*No*2*")
        + glob.glob(os.path.join(os.path.dirname(__file__), "fonts", "*Alliance*No*2*"))
    )

    for path in paths:
        if not os.path.isfile(path):
            continue
        for index in range(16):
            try:
                font = ImageFont.truetype(path, size=16, index=index)
            except Exception:
                break
            family, _style = font.getname()
            normalized_family = family.lower().replace(" ", "")
            if normalized_family and "allianceno.2" in normalized_family:
                return path, index
    return None


@functools.lru_cache(maxsize=1)
def _find_latin_font() -> Tuple[str, int]:
    """Use Alliance No. 2 when installed, otherwise a close system grotesque."""
    alliance = _find_alliance_font()
    if alliance:
        return alliance
    if os.path.isfile("/System/Library/Fonts/HelveticaNeue.ttc"):
        return "/System/Library/Fonts/HelveticaNeue.ttc", 1
    for candidate in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
    ):
        if os.path.isfile(candidate):
            return candidate, 0
    return os.path.join(os.path.dirname(__file__), "fonts", "LXGWWenKai-Medium.ttf"), 0


def _load_title_fonts(size: int) -> Tuple[object, object]:
    kaiti = _find_kaiti_font()
    if kaiti:
        cjk_path, cjk_index = kaiti
    else:
        cjk_path, cjk_index = _FONT_FALLBACKS[0], 0

    latin_path, latin_index = _find_latin_font()
    try:
        cjk_font = ImageFont.truetype(cjk_path, size=size, index=cjk_index)
    except Exception:
        cjk_font = ImageFont.load_default()
    try:
        latin_font = ImageFont.truetype(latin_path, size=size, index=latin_index)
    except Exception:
        latin_font = ImageFont.load_default()
    return cjk_font, latin_font


def _is_cjk_character(character: str) -> bool:
    codepoint = ord(character)
    return (
        0x2E80 <= codepoint <= 0x9FFF
        or 0x3000 <= codepoint <= 0x303F
        or 0x3040 <= codepoint <= 0x30FF
        or 0x31F0 <= codepoint <= 0x31FF
        or 0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0xF900 <= codepoint <= 0xFAFF
        or 0xFE30 <= codepoint <= 0xFE4F
        or 0xFF00 <= codepoint <= 0xFFEF
    )


def _script_segments(text: str) -> Sequence[str]:
    segments = []
    current = ""
    current_cjk = None
    for character in text:
        is_cjk = _is_cjk_character(character)
        if current_cjk is None or is_cjk == current_cjk:
            current += character
            current_cjk = is_cjk
        else:
            segments.append(current)
            current = character
            current_cjk = is_cjk
    if current:
        segments.append(current)
    return segments


def _font_for_segment(segment: str, fonts: Tuple[object, object]):
    return fonts[0] if any(_is_cjk_character(c) for c in segment) else fonts[1]


def _line_metrics(line: str, fonts: Tuple[object, object]) -> Tuple[int, int, int]:
    width = 0
    ascent = 0
    descent = 0
    for segment in _script_segments(line):
        font = _font_for_segment(segment, fonts)
        width += font.getlength(segment)
        segment_ascent, segment_descent = font.getmetrics()
        ascent = max(ascent, segment_ascent)
        descent = max(descent, segment_descent)
    return int(width), ascent, descent


def _title_tokens(title: str) -> Sequence[str]:
    return re.findall(r"[A-Za-z0-9]+(?:['-][A-Za-z0-9]+)*[,.!?;:]*|\s+|.", title)


def _wrap_title(title: str, fonts: Tuple[object, object], max_width: int) -> Sequence[str]:
    title = re.sub(r"\s+", " ", str(title)).strip() or "未命名视频"
    if _line_metrics(title, fonts)[0] <= max_width:
        return [title]

    tokens = _title_tokens(title)
    candidates = []
    for split in range(1, len(tokens)):
        first = "".join(tokens[:split]).strip()
        second = "".join(tokens[split:]).strip()
        if not first or not second:
            continue
        first_width, _, _ = _line_metrics(first, fonts)
        second_width, _, _ = _line_metrics(second, fonts)
        if first_width > max_width or second_width > max_width:
            continue
        score = abs(first_width - second_width)
        if len(first.replace(" ", "")) <= 2 or len(second.replace(" ", "")) <= 2:
            score += max_width
        candidates.append((score, first, second))

    if candidates:
        _, first, second = min(candidates, key=lambda item: item[0])
        return [first, second]

    # Extremely long single tokens cannot be split sensibly yet; the fitter will
    # shrink them and add an ellipsis if they still do not fit.
    return [title]


def _truncate_line(line: str, fonts: Tuple[object, object], max_width: int) -> str:
    if _line_metrics(line, fonts)[0] <= max_width:
        return line
    while line and _line_metrics(line + "...", fonts)[0] > max_width:
        line = line[:-1]
    return (line + "...").strip()


def _fit_font(title: str, width: int, start_size: int) -> Tuple[Tuple[object, object], Sequence[str]]:
    # Sentence-style headlines may span nearly the full cover. Keep a small
    # margin for the card padding and the hard shadow.
    max_width = int(width * 0.88)
    size = start_size
    while size >= 30:
        fonts = _load_title_fonts(size)
        lines = _wrap_title(title, fonts, max_width)
        if all(_line_metrics(line, fonts)[0] <= max_width for line in lines):
            return fonts, lines
        size -= 3

    fonts = _load_title_fonts(30)
    lines = _wrap_title(title, fonts, max_width)
    return fonts, [_truncate_line(line, fonts, max_width) for line in lines]


def _title_box_y(
    height: int,
    box_height: int,
    face_bbox: Optional[Tuple[int, int, int, int]],
) -> int:
    """Place the card in the lower band; never move it above a subject."""
    bottom_margin = max(24, int(height * _TITLE_BOTTOM_MARGIN_RATIO))
    desired = height - bottom_margin - box_height
    minimum_top = int(height * _TITLE_MIN_TOP_RATIO)
    y = max(desired, minimum_top)

    if face_bbox:
        _, face_y, _, face_height = face_bbox
        face_bottom = face_y + face_height
        margin = max(24, int(box_height * 0.12))
        y = max(y, face_bottom + margin)

    return max(0, min(height - box_height, y))


def _title_layout(
    title: str,
    width: int,
    height: int,
    start_size: int,
    face_bbox: Optional[Tuple[int, int, int, int]],
    orientation: str,
):
    """Fit a readable title card into the lower safe area.

    Bilibili overlays video duration in the bottom-right corner. Keeping the
    wide and 4:3 cards left of that reserve prevents the badge from covering
    the headline. The font is reduced before the card is allowed to overlap a
    detected face.
    """
    reserve_badge = orientation in ("wide", "share")
    max_width_ratio = 0.80 if reserve_badge else 0.88
    bottom_margin = max(24, int(height * _TITLE_BOTTOM_MARGIN_RATIO))
    minimum_top = int(height * _TITLE_MIN_TOP_RATIO)
    available_height = height - bottom_margin - minimum_top
    if face_bbox:
        _, face_y, _, face_height = face_bbox
        face_bottom = face_y + face_height
        available_height = min(
            available_height,
            height - bottom_margin - (face_bottom + max(24, int(height * 0.03))),
        )
    available_height = max(80, available_height)

    size = start_size
    while size >= 48:
        fonts = _load_title_fonts(size)
        max_text_width = int(width * max_width_ratio)
        lines = _wrap_title(title, fonts, max_text_width)
        metrics = [_line_metrics(line, fonts) for line in lines]
        line_heights = [ascent + descent for _, ascent, descent in metrics]
        line_gap = max(10, int(size * 0.16))
        vertical_padding = max(20, int(size * 0.34))
        box_height = (
            sum(line_heights)
            + line_gap * (len(lines) - 1)
            + vertical_padding * 2
        )
        line_widths = [metric[0] for metric in metrics]
        if (
            all(line_width <= max_text_width for line_width in line_widths)
            and box_height <= available_height
        ):
            return fonts, lines, metrics, line_heights, line_gap, box_height
        size -= 2

    max_text_width = int(width * max_width_ratio)
    fonts = _load_title_fonts(48)
    lines = _wrap_title(title, fonts, max_text_width)
    lines = [_truncate_line(line, fonts, max_text_width) for line in lines]
    metrics = [_line_metrics(line, fonts) for line in lines]
    line_heights = [ascent + descent for _, ascent, descent in metrics]
    line_gap = max(10, int(48 * 0.16))
    vertical_padding = max(20, int(48 * 0.34))
    box_height = (
        sum(line_heights)
        + line_gap * (len(lines) - 1)
        + vertical_padding * 2
    )
    return fonts, lines, metrics, line_heights, line_gap, box_height


def _draw_title(
    image: Image.Image,
    title: str,
    orientation: str,
    face_bbox: Optional[Tuple[int, int, int, int]] = None,
) -> None:
    width, height = image.size
    if orientation == "portrait":
        font_size = 84
    elif orientation == "share":
        font_size = 74
    elif orientation == "wide":
        font_size = 94
    else:
        font_size = 78

    (
        fonts,
        lines,
        metrics,
        line_heights,
        line_gap,
        box_height,
    ) = _title_layout(
        title, width, height, font_size, face_bbox, orientation
    )
    text_width = max(item[0] for item in metrics)

    horizontal_padding = max(34, int(fonts[0].size * 0.58))
    compact_title_length = len(re.sub(r"\s+", "", str(title)))
    reserve_badge = orientation in ("wide", "share")
    box_min_ratio = 0.62 if compact_title_length >= 14 else 0.50
    max_box_ratio = 0.78 if reserve_badge else 0.94
    box_width = min(
        int(width * max_box_ratio),
        max(int(width * box_min_ratio), text_width + horizontal_padding * 2),
    )
    if reserve_badge:
        box_x = max(24, int(width * 0.035))
    else:
        box_x = (width - box_width) // 2
    box_y = _title_box_y(height, box_height, face_bbox)
    corner_radius = max(24, int(box_height * 0.24))
    shadow_offset = max(10, int(box_height * 0.12))

    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (
            box_x + shadow_offset,
            box_y + shadow_offset,
            box_x + box_width + shadow_offset,
            box_y + box_height + shadow_offset,
        ),
        radius=corner_radius,
        fill=_COVER_SHADOW,
    )
    draw.rounded_rectangle(
        (box_x, box_y, box_x + box_width, box_y + box_height),
        radius=corner_radius,
        fill=_COVER_BACKGROUND,
    )

    y = box_y + max(20, int(fonts[0].size * 0.34))
    for line, (_, ascent, _), line_height in zip(lines, metrics, line_heights):
        line_width = _line_metrics(line, fonts)[0]
        x = box_x + (box_width - line_width) / 2
        baseline = y + ascent
        for segment in _script_segments(line):
            font = _font_for_segment(segment, fonts)
            segment_ascent, _ = font.getmetrics()
            draw.text(
                (x, baseline - segment_ascent),
                segment,
                font=font,
                fill=_COVER_TITLE,
            )
            x += font.getlength(segment)
        y += line_height + line_gap


def _draw_publish_date_badge(
    image: Image.Image,
    publish_date: str,
    orientation: str,
) -> None:
    """Draw a compact, high-contrast source publish date in the top-right."""
    normalized = _normalize_publish_date(publish_date)
    if not normalized:
        return

    width, height = image.size
    font_size = 42 if orientation in ("portrait", "wide") else 38
    fonts = _load_title_fonts(font_size)
    text = _publish_date_badge_text(normalized)
    text_width, ascent, descent = _line_metrics(text, fonts)
    text_height = ascent + descent
    horizontal_padding = max(12, int(font_size * 0.42))
    vertical_padding = max(7, int(font_size * 0.28))
    box_width = text_width + horizontal_padding * 2
    box_height = text_height + vertical_padding * 2
    margin = max(24, int(width * 0.028))
    x1 = width - margin
    y0 = margin
    x0 = x1 - box_width
    y1 = y0 + box_height
    radius = min(10, box_height // 3)
    border_width = max(2, font_size // 14)

    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (x0, y0, x1, y1),
        radius=radius,
        fill=_COVER_DATE_BACKGROUND,
        outline=_COVER_DATE_BORDER,
        width=border_width,
    )
    baseline = y0 + vertical_padding + ascent
    x = x0 + horizontal_padding
    for segment in _script_segments(text):
        font = _font_for_segment(segment, fonts)
        segment_ascent, _ = font.getmetrics()
        draw.text(
            (x, baseline - segment_ascent),
            segment,
            font=font,
            fill=_COVER_DATE_TEXT,
        )
        x += font.getlength(segment)


def _publish_date_badge_text(publish_date: str) -> str:
    """Return the user-facing source publish-date label."""
    normalized = _normalize_publish_date(publish_date)
    if not normalized:
        return ""
    return (
        f"原视频发布时间：{normalized[:4]}年-"
        f"{normalized[5:7]}月-{normalized[8:10]}日"
    )


def _centering_for_face(
    source_size: Tuple[int, int],
    target_size: Tuple[int, int],
    face_bbox: Optional[Tuple[int, int, int, int]],
) -> Tuple[float, float]:
    """Keep the dominant face inside the platform crop."""
    if not face_bbox:
        return (0.5, 0.5)

    source_width, source_height = source_size
    target_width, target_height = target_size
    face_x, face_y, face_width, face_height = face_bbox
    source_ratio = source_width / source_height
    target_ratio = target_width / target_height

    if source_ratio > target_ratio:
        crop_width = round(source_height * target_ratio)
        max_left = max(0, source_width - crop_width)
        desired_left = face_x + face_width / 2 - crop_width / 2
        left = max(0, min(max_left, desired_left))
        center_x = left / max_left if max_left else 0.5
        return (center_x, 0.5)

    crop_height = round(source_width / target_ratio)
    max_top = max(0, source_height - crop_height)
    desired_top = face_y + face_height / 2 - crop_height / 2
    top = max(0, min(max_top, desired_top))
    center_y = top / max_top if max_top else 0.5
    return (0.5, center_y)


def _subject_face_boxes(
    source_width: int,
    source_height: int,
    faces: Sequence[Tuple[int, int, int, int]],
):
    """Boxes of likely subjects; every box when none reaches subject size."""
    geometry = _face_geometry(source_width, source_height, faces)
    if not geometry:
        return []
    largest = max(item[0] for item in geometry)
    threshold = max(
        _MIN_SUBJECT_FACE_AREA,
        largest * _SUBJECT_AREA_RATIO_TO_LARGEST,
    )
    subjects = [box for box, item in zip(faces, geometry) if item[0] >= threshold]
    return subjects or list(faces)


def _centering_for_faces(
    source_size: Tuple[int, int],
    target_size: Tuple[int, int],
    faces: Sequence[Tuple[int, int, int, int]],
) -> Tuple[float, float]:
    """Crop to keep subjects in frame, never decapitating the main face.

    A window that only clips the largest subject face (a half body with no
    head, typical for 3:4 crops of a wide two-shot) must lose to a window that
    contains that face whole, even when the latter sits off centre.
    """
    if not faces:
        return (0.5, 0.5)

    source_width, source_height = source_size
    target_width, target_height = target_size
    source_ratio = source_width / source_height
    target_ratio = target_width / target_height

    scored = _subject_face_boxes(source_width, source_height, faces)
    areas = [width * height for _, _, width, height in scored]
    largest_index = max(range(len(scored)), key=lambda i: areas[i]) if scored else 0

    if source_ratio > target_ratio:
        crop_width = round(source_height * target_ratio)
        max_left = max(0, source_width - crop_width)
        if max_left == 0:
            return (0.5, 0.5)

        best_left = 0
        best_key = (-1.0, -1, -1.0, 0.0)
        for left in range(max_left + 1):
            full_count = 0
            visible_area = 0.0
            largest_visible = 0.0
            for index, (x, _, width, height) in enumerate(scored):
                visible_width = max(
                    0, min(x + width, left + crop_width) - max(x, left)
                )
                visible_area += visible_width * height
                if visible_width == width:
                    full_count += 1
                if index == largest_index:
                    largest_visible = visible_width / max(1, width)
            center_bonus = -abs(left + crop_width / 2 - source_width / 2)
            key = (largest_visible, full_count, visible_area, center_bonus)
            if key > best_key:
                best_key = key
                best_left = left
        return (best_left / max_left, 0.5)

    crop_height = round(source_width / target_ratio)
    max_top = max(0, source_height - crop_height)
    if max_top == 0:
        return (0.5, 0.5)

    best_top = 0
    best_key = (-1.0, -1, -1.0, 0.0)
    for top in range(max_top + 1):
        full_count = 0
        visible_area = 0.0
        largest_visible = 0.0
        for index, (_, y, width, height) in enumerate(scored):
            visible_height = max(
                0, min(y + height, top + crop_height) - max(y, top)
            )
            visible_area += visible_height * width
            if visible_height == height:
                full_count += 1
            if index == largest_index:
                largest_visible = visible_height / max(1, height)
        center_bonus = -abs(top + crop_height / 2 - source_height / 2)
        key = (largest_visible, full_count, visible_area, center_bonus)
        if key > best_key:
            best_key = key
            best_top = top
    return (0.5, best_top / max_top)


def _subject_group_fits_crop(
    source_size: Tuple[int, int],
    target_size: Tuple[int, int],
    faces: Sequence[Tuple[int, int, int, int]],
) -> bool:
    """Whether any crop window can keep every subject face whole.

    A portrait cover taken from a wide two-shot cannot hold both people;
    cropping then silently drops one of them. The caller letterboxes instead.
    """
    source_width, source_height = source_size
    target_width, target_height = target_size
    geometry = _face_geometry(source_width, source_height, faces)
    if len(geometry) < 2:
        return True
    largest = max(area for area, _, _ in geometry)
    threshold = max(
        _MIN_SUBJECT_FACE_AREA,
        largest * _SUBJECT_AREA_RATIO_TO_LARGEST,
    )
    subjects = [
        box for box, item in zip(faces, geometry) if item[0] >= threshold
    ]
    if len(subjects) < 2:
        return True

    if source_width / source_height > target_width / target_height:
        crop_span = round(source_height * target_width / target_height)
        group_span = max(x + width for x, _, width, _ in subjects) - min(
            x for x, _, _, _ in subjects
        )
    else:
        crop_span = round(source_width * target_height / target_width)
        group_span = max(y + height for _, y, _, height in subjects) - min(
            y for _, y, _, _ in subjects
        )
    return group_span <= crop_span


def _letterbox_frame(source: Image.Image, size: Tuple[int, int]) -> Image.Image:
    """Scale the whole frame into the canvas and fill the rest with black."""
    canvas = Image.new("RGB", size, (0, 0, 0))
    scale = min(size[0] / source.width, size[1] / source.height)
    fitted = source.resize(
        (max(1, round(source.width * scale)), max(1, round(source.height * scale))),
        resample=Image.Resampling.LANCZOS,
    )
    canvas.paste(
        fitted,
        ((size[0] - fitted.width) // 2, (size[1] - fitted.height) // 2),
    )
    return canvas


def _choose_source_frame(
    video_path: str,
    source_path: Optional[str],
    temporary_path: str,
) -> str:
    """Use an explicit still, or pick the better of an existing and new frame."""
    if source_path and os.path.isfile(source_path):
        return source_path

    existing = find_existing_frame(video_path)
    if existing and not _frame_is_valid(existing):
        existing = None
    extract_best_frame(video_path, temporary_path)
    if existing:
        existing_rank = _frame_face_rank(existing)
        extracted_rank = _frame_face_rank(temporary_path)
        if _frame_rank_key(existing_rank) >= _frame_rank_key(extracted_rank):
            return existing
    return temporary_path


def _load_source_frame(video_path: str, source_path: Optional[str]) -> Image.Image:
    temporary_dir = None
    if not source_path or not os.path.isfile(source_path):
        temporary_dir = tempfile.TemporaryDirectory(prefix="autosub-cover-")
        temporary_path = os.path.join(temporary_dir.name, "source-frame.jpg")
        frame_path = _choose_source_frame(video_path, source_path, temporary_path)
    else:
        frame_path = source_path

    try:
        with Image.open(frame_path) as frame:
            return ImageOps.exif_transpose(frame).convert("RGB")
    finally:
        if temporary_dir is not None:
            temporary_dir.cleanup()


def _cover_cache_marker(
    title: str,
    orientation: str,
    publish_date: str = "",
) -> bytes:
    title_digest = hashlib.sha256(str(title).encode("utf-8")).hexdigest()
    metadata = {
        "app": "autosub",
        "type": "cover",
        "style_version": _COVER_STYLE_VERSION,
        "orientation": orientation,
        "title": str(title),
        "title_sha256": title_digest,
    }
    normalized_date = _normalize_publish_date(publish_date)
    if normalized_date:
        metadata["publish_date"] = normalized_date
    return json.dumps(
        metadata,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _legacy_cover_cache_marker(title: str, orientation: str) -> bytes:
    title_digest = hashlib.sha256(str(title).encode("utf-8")).hexdigest()
    return (
        f"autosub-cover-style:{_COVER_STYLE_VERSION}:{orientation}:{title_digest}"
    ).encode("utf-8")


def _decode_cover_comment(comment) -> Optional[dict]:
    if isinstance(comment, str):
        comment = comment.encode("utf-8")
    if not comment:
        return None
    try:
        value = json.loads(comment.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def read_cover_metadata(path: str) -> Optional[dict]:
    """Read the title and style metadata embedded in a generated cover."""
    try:
        with Image.open(path) as image:
            metadata = _decode_cover_comment(image.info.get("comment", b""))
            if metadata is not None:
                return metadata
            legacy = image.info.get("comment", b"")
            if isinstance(legacy, str):
                legacy = legacy.encode("utf-8")
            if legacy.startswith(b"autosub-cover-style:"):
                parts = legacy.split(b":", 3)
                if len(parts) == 4:
                    return {
                        "app": "autosub",
                        "type": "cover",
                        "style_version": parts[1].decode("utf-8", "replace"),
                        "orientation": parts[2].decode("utf-8", "replace"),
                        "title": None,
                        "title_sha256": parts[3].decode("ascii", "replace"),
                        "legacy_marker": True,
                    }
    except Exception:
        pass
    return None


def _cover_style_matches(
    path: str,
    title: str,
    orientation: str,
    publish_date: str = "",
) -> bool:
    requested_date = _normalize_publish_date(publish_date)
    try:
        with Image.open(path) as image:
            comment = image.info.get("comment", b"")
            metadata = _decode_cover_comment(comment)
            if metadata is not None:
                title_digest = hashlib.sha256(str(title).encode("utf-8")).hexdigest()
                return (
                    metadata.get("style_version") == _COVER_STYLE_VERSION
                    and metadata.get("orientation") == orientation
                    and metadata.get("title_sha256") == title_digest
                    and (
                        not requested_date
                        or metadata.get("publish_date", "") == requested_date
                    )
                )
            if isinstance(comment, str):
                comment = comment.encode("utf-8")
            return comment == _legacy_cover_cache_marker(title, orientation)
    except Exception:
        return False


def cover_style_matches(path: str, title: str, orientation: str) -> bool:
    """Public cache check used by uploaders before sending a cover upstream."""
    return _cover_style_matches(path, title, orientation)


def generate_cover(
    video_path: str,
    output_path: str,
    title: str,
    orientation: str = "landscape",
    source_path: Optional[str] = None,
    overwrite: bool = False,
    publish_date: Optional[str] = None,
) -> str:
    """Generate a video-frame cover with a hard-shadowed red title card."""
    orientation_key, size = _normalize_orientation(orientation)
    normalized_date = _normalize_publish_date(publish_date)
    if not normalized_date:
        normalized_date = _read_publish_date(video_path)
    output_path = os.path.abspath(output_path)
    if (
        os.path.isfile(output_path)
        and not overwrite
        and _cover_style_matches(
            output_path,
            title,
            orientation_key,
            normalized_date,
        )
    ):
        print(f">>> 复用已有封面: {os.path.basename(output_path)}")
        return output_path

    source = _load_source_frame(video_path, source_path)
    if _image_brightness(source) < _MIN_FALLBACK_FRAME_BRIGHTNESS:
        raise RuntimeError("cover source frame is too dark")
    faces = _face_bboxes(source)
    if _subject_group_fits_crop(source.size, size, faces):
        centering = _centering_for_faces(source.size, size, faces)
        cover = ImageOps.fit(
            source,
            size,
            method=Image.Resampling.LANCZOS,
            centering=centering,
        )
    else:
        print(">>> 多人镜头超出裁切范围，封面改为留黑边")
        cover = _letterbox_frame(source, size)
    _draw_title(
        cover,
        title,
        orientation_key,
        face_bbox=_largest_face_bbox(cover),
    )
    _draw_publish_date_badge(cover, normalized_date, orientation_key)
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    cover.save(
        output_path,
        "JPEG",
        quality=92,
        optimize=True,
        comment=_cover_cache_marker(title, orientation_key, normalized_date),
    )
    print(f">>> 已生成封面: {os.path.basename(output_path)} ({size[0]}x{size[1]})")
    return output_path


def generate_platform_cover(
    video_path: str,
    platform: str,
    title: str,
    source_path: Optional[str] = None,
    overwrite: bool = False,
    publish_date: Optional[str] = None,
) -> str:
    """Generate the default cover shape for a supported platform."""
    key = _PLATFORM_ALIASES.get(str(platform).strip().lower())
    if not key:
        raise ValueError(f"Unsupported cover platform: {platform}")
    orientation = _default_platform_orientation(key)
    return generate_cover(
        video_path,
        cover_output_path(video_path, platform, orientation),
        title,
        orientation=orientation,
        source_path=source_path,
        overwrite=overwrite,
        publish_date=publish_date,
    )


def generate_platform_covers(
    video_path: str,
    platform: str,
    title: str,
    source_path: Optional[str] = None,
    overwrite: bool = False,
    publish_date: Optional[str] = None,
) -> Tuple[str, ...]:
    """Generate every cover shape used by a platform from one source frame."""
    key = _PLATFORM_ALIASES.get(str(platform).strip().lower())
    if not key:
        raise ValueError(f"Unsupported cover platform: {platform}")
    orientations = ("wide", "share") if key == "bili" else ("portrait", "share")

    source = source_path if source_path and os.path.isfile(source_path) else None
    temporary_source = None
    if not source:
        temporary_source = tempfile.NamedTemporaryFile(
            prefix="autosub-cover-frame-", suffix=".jpg", delete=False
        )
        temporary_source.close()
        source = _choose_source_frame(
            video_path, source_path, temporary_source.name
        )

    try:
        return tuple(
            generate_cover(
                video_path,
                cover_output_path(video_path, platform, orientation),
                title,
                orientation=orientation,
                source_path=source,
                overwrite=overwrite,
                publish_date=publish_date,
            )
            for orientation in orientations
        )
    finally:
        if temporary_source:
            try:
                os.remove(temporary_source.name)
            except OSError:
                pass
