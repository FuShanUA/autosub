import argparse
import contextlib
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


if getattr(sys, "frozen", False):
    TOOLS_DIR = os.path.join(getattr(sys, "_MEIPASS", ""), "Library", "Tools")
else:
    TOOLS_DIR = (
        os.environ.get("AUTOSUB_TOOLS_DIR")
        or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
COMMON_DIR = os.path.join(TOOLS_DIR, "common")
if COMMON_DIR not in sys.path:
    sys.path.append(COMMON_DIR)

try:
    import llm_utils
except ImportError:
    llm_utils = None


SOURCE_SUBTITLE_EXTENSIONS = (".srt", ".vtt")
OUTPUT_SUBTITLE_SUFFIXES = (".zh.srt", ".cn.srt", ".bi.srt")
MAX_SUBTITLE_UNITS = 84
MAX_SUBTITLE_DURATION = 7.0


@contextlib.contextmanager
def use_temp_cookies(cookies_path: Optional[str]):
    """Copy cookies so concurrent yt-dlp calls cannot corrupt one file."""
    if not cookies_path or not os.path.exists(cookies_path):
        yield None
        return
    fd, temp_path = tempfile.mkstemp(suffix=".txt", prefix="yt_cookies_")
    os.close(fd)
    try:
        shutil.copy2(cookies_path, temp_path)
        yield temp_path
    finally:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass


def _timestamp_to_seconds(value: str) -> Optional[float]:
    value = str(value or "").strip().split()[0].replace(",", ".")
    parts = value.split(":")
    if len(parts) == 2:
        parts = ["0"] + parts
    if len(parts) != 3:
        return None
    try:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    except (TypeError, ValueError):
        return None


def _format_timestamp(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    whole_seconds = int(seconds % 60)
    milliseconds = int(round((seconds - int(seconds)) * 1000))
    if milliseconds == 1000:
        whole_seconds += 1
        milliseconds = 0
    return f"{hours:02}:{minutes:02}:{whole_seconds:02},{milliseconds:03}"


def _clean_subtitle_text(value: str) -> str:
    text = str(value or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"&amp;", "&", text, flags=re.IGNORECASE)
    text = re.sub(r"&lt;", "<", text, flags=re.IGNORECASE)
    text = re.sub(r"&gt;", ">", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(
        r"^[\[\(]\s*(?:music|laughter|applause|silence|sound|noise|inaudible|"
        r"音乐|笑声|掌声|静音|音效|杂音)\s*[\]\)]\s*[:：-]?\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    if re.fullmatch(
        r"[\[\(]\s*(?:music|laughter|applause|silence|sound|noise|inaudible|"
        r"音乐|笑声|掌声|静音|音效|杂音)\s*[\]\)]",
        text,
        flags=re.IGNORECASE,
    ):
        return ""
    return text


def parse_subtitle_file(path: str) -> List[Dict[str, Any]]:
    """Parse SRT and WebVTT cues, including VTT cue settings and inline tags."""
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
            content = handle.read()
    except OSError:
        return []

    content = content.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\n+", content.strip())
    cues: List[Dict[str, Any]] = []
    timestamp_re = r"(\d{1,2}:\d{2}:\d{2}[.,]\d{3}|\d{2}:\d{2}[.,]\d{3})"

    for block in blocks:
        lines = [line.rstrip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        first = lines[0].strip()
        if first.startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue

        timing_index = next(
            (index for index, line in enumerate(lines) if "-->" in line), None
        )
        if timing_index is None:
            continue
        timing_line = lines[timing_index]
        match = re.search(
            rf"{timestamp_re}\s*-->\s*{timestamp_re}", timing_line
        )
        if not match:
            continue
        start = _timestamp_to_seconds(match.group(1))
        end = _timestamp_to_seconds(match.group(2))
        if start is None or end is None:
            continue
        text = _clean_subtitle_text(" ".join(lines[timing_index + 1 :]))
        if text:
            cues.append({"start": start, "end": end, "text": text})

    return cues


def _same_rolling_text(left: str, right: str) -> bool:
    normalize = re.sub(r"[^\w]+", "", str(left).lower())
    return bool(normalize) and normalize == re.sub(r"[^\w]+", "", str(right).lower())


def normalize_source_cues(cues: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sort cues, remove rolling duplicates, and repair zero-length timing."""
    cleaned: List[Dict[str, Any]] = []
    for cue in cues:
        text = _clean_subtitle_text(cue.get("text", ""))
        if not text:
            continue
        try:
            start = max(0.0, float(cue.get("start", 0)))
            end = max(0.0, float(cue.get("end", 0)))
        except (TypeError, ValueError):
            continue
        if end <= start:
            end = start + max(0.8, len(text) / 14.0)
        item = {"start": start, "end": end, "text": text}
        if cleaned and _same_rolling_text(cleaned[-1]["text"], text):
            cleaned[-1]["end"] = max(cleaned[-1]["end"], end)
            continue
        cleaned.append(item)

    cleaned.sort(key=lambda item: item["start"])
    for index in range(1, len(cleaned)):
        previous = cleaned[index - 1]
        current = cleaned[index]
        if current["start"] < previous["end"]:
            current["start"] = previous["end"]
        if current["end"] <= current["start"]:
            current["end"] = current["start"] + 0.4
    return cleaned


def offset_cues(
    cues: Sequence[Dict[str, Any]], clip_start: float
) -> List[Dict[str, Any]]:
    """Move full-video source cues onto a clipped video timeline."""
    clip_start = max(0.0, float(clip_start or 0))
    if not clip_start:
        return list(cues)
    adjusted = []
    for cue in cues:
        start = float(cue["start"])
        end = float(cue["end"])
        if end <= clip_start:
            continue
        adjusted.append(
            {
                "start": max(0.0, start - clip_start),
                "end": max(0.0, end - clip_start),
                "text": cue["text"],
            }
        )
    return adjusted


def _text_units(text: str) -> int:
    return sum(2 if "\u4e00" <= char <= "\u9fff" else 1 for char in text)


def _split_text(text: str, max_units: int = MAX_SUBTITLE_UNITS) -> List[str]:
    if _text_units(text) <= max_units:
        return [text]

    sentences = re.split(r"(?<=[.!?。！？])\s+", text)
    chunks: List[str] = []
    current = ""
    for sentence in sentences:
        if not sentence:
            continue
        if _text_units(sentence) > max_units:
            if current:
                chunks.append(current.strip())
                current = ""
            words = sentence.split(" ")
            part = ""
            for word in words:
                candidate = f"{part} {word}".strip() if part else word
                if part and _text_units(candidate) > max_units:
                    chunks.append(part.strip())
                    part = word
                else:
                    part = candidate
            if part:
                chunks.append(part.strip())
            continue

        candidate = f"{current} {sentence}".strip() if current else sentence
        if current and _text_units(candidate) > max_units:
            chunks.append(current.strip())
            current = sentence
        else:
            current = candidate
    if current:
        chunks.append(current.strip())

    repaired: List[str] = []
    for chunk in chunks:
        if _text_units(chunk) <= max_units:
            repaired.append(chunk)
            continue
        current = ""
        current_units = 0
        for char in chunk:
            char_units = 2 if "\u4e00" <= char <= "\u9fff" else 1
            if current and current_units + char_units > max_units:
                repaired.append(current.strip())
                current = char
                current_units = char_units
            else:
                current += char
                current_units += char_units
        if current:
            repaired.append(current.strip())
    return repaired


def _allocate_text_timeline(
    start: float, end: float, parts: Sequence[str]
) -> List[Dict[str, Any]]:
    if not parts:
        return []
    total_units = sum(_text_units(part) for part in parts) or 1
    duration = max(0.4, end - start)
    elapsed_units = 0
    result = []
    for index, part in enumerate(parts):
        part_units = _text_units(part)
        segment_start = start + duration * (elapsed_units / total_units)
        if index == len(parts) - 1:
            segment_end = end
        else:
            segment_end = start + duration * (
                (elapsed_units + part_units) / total_units
            )
        if segment_end <= segment_start:
            segment_end = min(end, segment_start + 0.4)
        result.append({"start": segment_start, "end": segment_end, "text": part})
        elapsed_units += part_units
    return result


def deterministic_resegment(
    cues: Sequence[Dict[str, Any]],
    max_units: int = MAX_SUBTITLE_UNITS,
    max_duration: float = MAX_SUBTITLE_DURATION,
) -> List[Dict[str, Any]]:
    """Merge short caption cues and split long text on a bounded timeline."""
    groups: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    current_units = 0

    for cue in cues:
        if current:
            previous = current[-1]
            gap = float(cue["start"]) - float(previous["end"])
            duration = float(cue["end"]) - float(current[0]["start"])
            candidate_units = current_units + 1 + _text_units(cue["text"])
            ends_sentence = bool(re.search(r"[.!?。！？]$", current[-1]["text"]))
            if (
                candidate_units > max_units
                or duration >= max_duration
                or gap > 1.2
                or (ends_sentence and current_units >= 40)
            ):
                groups.append(current)
                current = []
                current_units = 0

        current.append(dict(cue))
        current_units += _text_units(cue["text"])
    if current:
        groups.append(current)

    result: List[Dict[str, Any]] = []
    for group in groups:
        text = " ".join(cue["text"] for cue in group).strip()
        parts = _split_text(text, max_units)
        result.extend(
            _allocate_text_timeline(
                float(group[0]["start"]), float(group[-1]["end"]), parts
            )
        )

    result.sort(key=lambda item: item["start"])
    for index in range(1, len(result)):
        if result[index]["start"] < result[index - 1]["end"]:
            result[index]["start"] = result[index - 1]["end"]
        if result[index]["end"] <= result[index]["start"]:
            result[index]["end"] = result[index]["start"] + 0.4
    return result


def _parse_llm_json(response: str) -> Optional[List[Dict[str, Any]]]:
    text = str(response or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.MULTILINE).strip()
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, list) else None


def _coerce_llm_cues(
    value: Optional[List[Dict[str, Any]]], source_cues: Sequence[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    if not value:
        return []
    lower_bound = float(source_cues[0]["start"]) - 0.5
    upper_bound = float(source_cues[-1]["end"]) + 0.5
    result = []
    for item in value:
        if not isinstance(item, dict):
            continue
        text = _clean_subtitle_text(str(item.get("text", "")))
        try:
            start = float(item.get("start"))
            end = float(item.get("end"))
        except (TypeError, ValueError):
            continue
        if not text or end <= start:
            continue
        start = min(max(start, lower_bound), upper_bound)
        end = min(max(end, start + 0.2), upper_bound)
        result.append({"start": start, "end": end, "text": text})
    return result


def _provider_enum(provider: Optional[str]):
    if not provider or llm_utils is None:
        return None
    try:
        return llm_utils.LLMProvider(str(provider))
    except (AttributeError, ValueError):
        return None


def resegment_source_cues(
    cues: Sequence[Dict[str, Any]],
    model: str = "glm-5.3",
    provider: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Use an LLM to repair caption text, with deterministic timing as fallback."""
    if not cues:
        return []
    disable = os.environ.get("AUTOSUB_DISABLE_SOURCE_SUBTITLE_LLM", "").lower()
    if disable in {"1", "true", "yes", "on"} or llm_utils is None:
        return deterministic_resegment(cues)

    try:
        client = llm_utils.get_client()
    except Exception:
        return deterministic_resegment(cues)

    provider_enum = _provider_enum(provider)
    batch_size = 80
    result: List[Dict[str, Any]] = []
    for offset in range(0, len(cues), batch_size):
        source_batch = list(cues[offset : offset + batch_size])
        prompt_source = json.dumps(
            source_batch, ensure_ascii=False, separators=(",", ":")
        )
        prompt = f"""You are repairing source captions from YouTube or X.
Return ONLY a JSON array. Each item must be {{"start": number, "end": number, "text": string}}.

Rules:
- Use only words present in the input captions; do not translate or add commentary.
- Repair punctuation, capitalization, obvious caption spelling errors, and broken words.
- Remove non-speech markers and duplicate rolling-caption text.
- Merge or split cues into readable subtitles. Aim for 35-80 Latin characters or 18-40 CJK characters.
- Keep each cue under 7 seconds. Start and end times must stay inside the input time range.
- Derive timings from the supplied cues. Do not invent a new timeline.

INPUT:
{prompt_source}
"""
        try:
            response = client.generate_content(
                prompt,
                model_name=model,
                fallback=True,
                provider=provider_enum,
                disable_thinking=True,
            )
            repaired = _coerce_llm_cues(_parse_llm_json(response or ""), source_batch)
            if repaired:
                result.extend(repaired)
                continue
            print("Source-subtitle LLM output was invalid; using deterministic timing.")
        except Exception as exc:
            print(f"Source-subtitle LLM correction failed: {exc}")
        result.extend(deterministic_resegment(source_batch))

    return normalize_source_cues(result)


def _subtitle_candidates(video_path: str, output_dir: Optional[str]) -> List[str]:
    video_path = os.path.abspath(video_path)
    base = os.path.splitext(video_path)[0]
    directories = [os.path.dirname(video_path)]
    if output_dir:
        output_dir = os.path.abspath(output_dir)
        if output_dir not in directories:
            directories.append(output_dir)

    candidates = []
    video_base_name = os.path.basename(base)
    for directory in directories:
        try:
            names = os.listdir(directory)
        except OSError:
            continue
        for name in names:
            normalized = os.path.abspath(os.path.join(directory, name))
            lower = normalized.lower()
            if lower.endswith(OUTPUT_SUBTITLE_SUFFIXES) or normalized in candidates:
                continue
            if not lower.endswith(SOURCE_SUBTITLE_EXTENSIONS):
                continue
            if name == os.path.basename(base + os.path.splitext(name)[1]):
                exact_match = True
            elif name.startswith(video_base_name + "."):
                exact_match = True
            elif name.lower().endswith(
                (".en.srt", ".en.vtt", ".en-orig.srt", ".en-orig.vtt")
            ):
                exact_match = True
            else:
                exact_match = False
            if exact_match and os.path.isfile(normalized) and os.path.getsize(normalized) > 0:
                candidates.append(normalized)

    def priority(path: str) -> Tuple[int, str]:
        lower = path.lower()
        exact = path.startswith(base + ".") or path in {
            base + ext for ext in SOURCE_SUBTITLE_EXTENSIONS
        }
        source_rank = 0 if exact else 1
        if ".en-orig." in lower:
            return (source_rank, 0, path)
        if ".en." in lower:
            return (source_rank, 1, path)
        if lower.endswith(".srt"):
            return (source_rank, 2, path)
        return (source_rank, 3, path)

    candidates.sort(key=priority)
    return candidates


def find_source_subtitle(
    video_path: str, output_dir: Optional[str] = None
) -> Optional[str]:
    candidates = _subtitle_candidates(video_path, output_dir)
    return candidates[0] if candidates else None


def write_srt(cues: Sequence[Dict[str, Any]], path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        for index, cue in enumerate(cues, 1):
            handle.write(
                f"{index}\n"
                f"{_format_timestamp(float(cue['start']))} --> "
                f"{_format_timestamp(float(cue['end']))}\n"
                f"{cue['text']}\n\n"
            )


def process_source_subtitles(
    video_path: str,
    output_dir: str,
    model: str = "glm-5.3",
    provider: Optional[str] = None,
    clip_start: float = 0.0,
) -> Optional[str]:
    """Create the final source SRT, or return None so the caller can fall back."""
    source_path = find_source_subtitle(video_path, output_dir)
    if not source_path:
        print("No source subtitle file found; falling back to transcription.")
        return None

    cues = normalize_source_cues(parse_subtitle_file(source_path))
    if not cues:
        print(f"Source subtitle has no usable cues: {source_path}")
        return None

    print(f"Using source subtitle: {source_path} ({len(cues)} cues)")
    cues = offset_cues(cues, clip_start)
    cues = resegment_source_cues(cues, model=model, provider=provider)
    if not cues:
        print("Source subtitle processing produced no cues; falling back.")
        return None

    video_name = os.path.splitext(os.path.basename(video_path))[0]
    output_path = os.path.join(output_dir, f"{video_name}.srt")
    write_srt(cues, output_path)
    print(f"Source-subtitle transcription complete: {output_path}")
    return output_path


def _find_ytdlp() -> str:
    local = os.path.join(
        TOOLS_DIR,
        "vdown",
        "yt-dlp.exe" if sys.platform == "win32" else "yt-dlp",
    )
    if os.path.exists(local):
        return local
    return shutil.which("yt-dlp") or "yt-dlp"


def fetch_remote_subtitles(
    url: str, output_dir: str, cookies: Optional[str] = None
) -> Optional[str]:
    """Fetch YouTube/X captions without downloading the video again."""
    os.makedirs(output_dir, exist_ok=True)
    command = [
        _find_ytdlp(),
        "--skip-download",
        "--ignore-no-formats-error",
        "--write-auto-subs",
        "--write-subs",
        "--sub-langs",
        "en.*,en-orig",
        "--sub-format",
        "srt/vtt/best",
        "--output",
        os.path.join(output_dir, "source_subs.%(ext)s"),
        url,
    ]
    try:
        with use_temp_cookies(cookies) as temp_cookies:
            if temp_cookies:
                command.extend(["--cookies", temp_cookies])
            subprocess.run(
                command,
                check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if sys.platform == "win32"
                else 0,
            )
    except Exception as exc:
        print(f"Failed to fetch source subtitles: {exc}")
        return None

    candidates = sorted(
        glob.glob(os.path.join(output_dir, "source_subs.*")),
        key=lambda path: (not path.lower().endswith(".srt"), path),
    )
    return candidates[0] if candidates else None


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build a corrected SRT from YouTube/X source subtitles"
    )
    parser.add_argument("url_or_file", help="Video URL or local video file")
    parser.add_argument("--output", required=True, help="Output directory")
    parser.add_argument("--cookies", help="Path to cookies.txt")
    parser.add_argument("--model", default="glm-5.3", help="LLM model")
    parser.add_argument("--provider", default=None, help="LLM provider ID")
    parser.add_argument("--clip-start", type=float, default=0.0)
    parser.add_argument("--no-llm", action="store_true")
    args = parser.parse_args()

    if args.no_llm:
        os.environ["AUTOSUB_DISABLE_SOURCE_SUBTITLE_LLM"] = "1"
    os.makedirs(args.output, exist_ok=True)

    input_path = args.url_or_file
    if input_path.startswith(("http://", "https://")):
        source_path = fetch_remote_subtitles(input_path, args.output, args.cookies)
        if not source_path:
            raise SystemExit(1)
        cues = normalize_source_cues(parse_subtitle_file(source_path))
        cues = offset_cues(cues, args.clip_start)
        cues = resegment_source_cues(cues, model=args.model, provider=args.provider)
        output_name = "source_subs"
    else:
        result = process_source_subtitles(
            input_path,
            args.output,
            model=args.model,
            provider=args.provider,
            clip_start=args.clip_start,
        )
        if not result:
            raise SystemExit(1)
        return

    output_path = os.path.join(args.output, f"{output_name}.srt")
    write_srt(cues, output_path)
    print(f"Source-subtitle transcription complete: {output_path}")


if __name__ == "__main__":
    main()
