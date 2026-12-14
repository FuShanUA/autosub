"""Prompt-guided partial download.

ClipCut chooses topic clips after the whole video is already on disk. This
module runs the same semantic selection upstream, against the platform
captions alone, so the downloader only fetches the sections the prompt
actually needs. The prompt and the merge rules mirror ClipCut's by_topic
planner (ClipCut/clipcut/pipeline/topic_clip.py).
"""

from __future__ import annotations

import json
import os
import re
from typing import Callable, Dict, List, Optional, Sequence, Tuple

# A segment shorter than this is treated as a passing mention unless nothing
# longer matched, mirroring ClipCut's min-duration fallback ladder.
DEFAULT_MIN_SECONDS = 30.0
FALLBACK_MIN_SECONDS = 10.0
# Breathing room so a cut never clips the first/last word of a sentence.
EDGE_PAD_SECONDS = 2.0
# Fragments closer than this become one download section and one concat block.
MERGE_GAP_SECONDS = 12.0
CHUNK_LIMIT = 1200
CHUNK_WINDOW = 900
CHUNK_OVERLAP = 60

SYSTEM = """你是顶级专业视频总编与深度语义内容分析师。
你的任务是根据用户指定的「主题条件」，从带编号字幕中精准切出所有语义实质相关的完整对话片段，供下载器只下载这些时间段。
核心原则：
1. 【深层语义理解，绝非机械关键词匹配】：即使某段未出现字面词，只要实质讨论其核心概念、底层技术、代表产品或紧密关联实务，就必须纳入；仅顺带点名一笔带过却在谈无关话题的段落严禁纳入，记入 excluded_mentions 并写明理由。
2. 【复合逻辑与限定条件精确解析】：限定/交集条件（如“X股票相关”）必须同时满足主题实体与限定维度；并集条件（如“A或B”）满足任意分支即纳入。
3. 【完整对话上下文铁律】：片段开头必须包含引出该议题的提问、前提铺垫或话题转折；结尾必须落在该论题的结论、回答收尾之后，不得在论证半截截断。
4. 只输出严格合法的 JSON，不附加 Markdown 围栏或多余文字。"""

_TS_RE = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[.,](\d{1,3})")
_TS_SHORT_RE = re.compile(r"^(\d{1,2}):(\d{1,2})[.,](\d{1,3})$")


def parse_timestamp(value) -> float:
    """Parse an SRT/VTT timestamp (or bare seconds) into seconds."""
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    text = str(value or "").strip()
    m = _TS_RE.search(text)
    if m:
        h, mi, s, ms = m.groups()
        return int(h) * 3600 + int(mi) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000.0
    m = _TS_SHORT_RE.match(text)
    if m:
        mi, s, ms = m.groups()
        return int(mi) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000.0
    try:
        return max(0.0, float(text))
    except (TypeError, ValueError):
        return 0.0


def load_utterances(path) -> List[Dict[str, object]]:
    """Parse an SRT/VTT caption file into numbered utterances."""
    if not path or not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        raw = handle.read()
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    blocks = re.split(r"\n{2,}", raw.strip())
    utterances: List[Dict[str, object]] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        stamp_line = next(
            (ln for ln in lines if "-->" in ln),
            None,
        )
        if not stamp_line:
            continue
        left, _, right = stamp_line.partition("-->")
        start = parse_timestamp(left)
        # The right half may carry VTT position/alignment settings after the stamp.
        end = parse_timestamp(right.strip().split(" ")[0])
        text = " ".join(
            ln for ln in lines
            if ln != stamp_line and not re.fullmatch(r"\d+", ln)
        ).strip()
        if end <= start or not text:
            continue
        utterances.append({
            "id": len(utterances),
            "start": start,
            "end": end,
            "text": text,
        })
    return utterances


def _fmt_ts(sec: float) -> str:
    s = max(0, int(round(sec)))
    h, rem = divmod(s, 3600)
    m, r = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{r:02d}"


def _fmt_srt_ts(sec: float) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _transcript(utterances: Sequence[Dict[str, object]]) -> str:
    return "\n".join(
        f"[u{u['id']:04d} {_fmt_ts(u['start'])}-{_fmt_ts(u['end'])}] {u['text']}"
        for u in utterances
    )


def build_prompt(
    utterances: Sequence[Dict[str, object]],
    query: str,
    title: str = "",
    chunk_idx: int = 0,
    total_chunks: int = 1,
) -> str:
    lo = int(utterances[0]["id"])
    hi = int(utterances[-1]["id"])
    chunk_note = (
        f"当前为第 {chunk_idx + 1}/{total_chunks} 分块（字幕编号 u{lo:04d} ~ u{hi:04d}）。"
        if total_chunks > 1
        else f"全片字幕编号 u{lo:04d} ~ u{hi:04d}。"
    )
    return f"""请围绕用户指定主题对以下视频字幕进行深度语义分析，切出需要下载的时间段。

【用户指定主题条件（topic_query）】
{query}

【视频元信息】
- 原标题: {title or '未知'}

【分析与选片要求】
1. {chunk_note}
2. 遍历 u{lo:04d} ~ u{hi:04d}，把所有符合语义逻辑与限定条件的完整对话段落写入 segments（建议每段时长 >= {int(DEFAULT_MIN_SECONDS)} 秒；确属完整紧凑的高密度讨论也可保留）；仅顺带点名或只满足一半限定条件的段落记入 excluded_mentions。
3. start_utt / end_utt 必须使用字幕行首的编号整数（不含 u 前缀）。

【输出 JSON Schema】
{{
  "segments": [
    {{
      "title": "中文主题标题（<=22字）",
      "start_utt": {lo},
      "end_utt": {min(hi, lo + 12)},
      "reason": "入选与边界理由"
    }}
  ],
  "excluded_mentions": [
    {{
      "start_utt": {lo},
      "end_utt": {lo},
      "reason": "排除理由"
    }}
  ]
}}

【字幕全文】
{_transcript(utterances)}"""


def _extract_json(text: str) -> Dict:
    if not text:
        return {}
    cleaned = re.sub(r"```(?:json)?", "", str(text)).strip()
    try:
        data = json.loads(cleaned)
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(cleaned[start:end + 1])
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _parse_utt_int(value, fallback: int) -> int:
    if isinstance(value, bool):
        return fallback
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value or "").strip().lower().lstrip("u")
    return int(text) if text.isdigit() else fallback


def _chunks(utterances: Sequence[Dict[str, object]]) -> List[List[Dict[str, object]]]:
    if len(utterances) <= CHUNK_LIMIT:
        return [list(utterances)]
    out: List[List[Dict[str, object]]] = []
    pos = 0
    while pos < len(utterances):
        end = min(len(utterances), pos + CHUNK_WINDOW)
        out.append(list(utterances[pos:end]))
        if end >= len(utterances):
            break
        pos = max(pos + 1, end - CHUNK_OVERLAP)
    return out


def select_segments(
    utterances: Sequence[Dict[str, object]],
    query: str,
    *,
    title: str = "",
    generate: Optional[Callable[..., Optional[str]]] = None,
    min_seconds: float = DEFAULT_MIN_SECONDS,
    log: Callable[[str], None] = print,
) -> List[Dict[str, object]]:
    """Semantic selection of caption ranges relevant to ``query``.

    ``generate`` is the LLM entry point (prompt -> raw text); the caller
    injects its own client so model/vendor policy stays with the pipeline.
    """
    if not utterances or not str(query or "").strip():
        return []
    utterances = list(utterances)
    total = len(utterances)
    raw: List[Dict[str, object]] = []
    chunks = _chunks(utterances)
    for idx, chunk in enumerate(chunks):
        prompt = build_prompt(
            chunk, query, title=title, chunk_idx=idx, total_chunks=len(chunks)
        )
        answer = generate(prompt) if generate else None
        data = _extract_json(answer or "")
        lo = int(chunk[0]["id"])
        hi = int(chunk[-1]["id"])
        for seg in data.get("segments") or []:
            if not isinstance(seg, dict):
                continue
            su = _parse_utt_int(seg.get("start_utt"), -1)
            eu = _parse_utt_int(seg.get("end_utt"), su)
            if su < 0:
                continue
            if eu < su:
                su, eu = eu, su
            raw.append({
                "start_utt": max(lo, min(su, hi)),
                "end_utt": max(lo, min(eu, hi)),
                "title": str(seg.get("title") or "").strip(),
            })
    if not raw:
        return []
    raw.sort(key=lambda s: (int(s["start_utt"]), int(s["end_utt"])))
    merged: List[Dict[str, object]] = []
    for seg in raw:
        su = max(0, min(int(seg["start_utt"]), total - 1))
        eu = max(su, min(int(seg["end_utt"]), total - 1))
        if merged and su <= int(merged[-1]["end_utt"]):
            merged[-1]["end_utt"] = max(int(merged[-1]["end_utt"]), eu)
            if seg["title"] and not merged[-1]["title"]:
                merged[-1]["title"] = seg["title"]
        else:
            merged.append({"start_utt": su, "end_utt": eu, "title": seg["title"]})

    def span(seg):
        return float(utterances[int(seg["end_utt"])]["end"]) - float(
            utterances[int(seg["start_utt"])]["start"]
        )

    qualifying = [seg for seg in merged if span(seg) >= min_seconds]
    if not qualifying:
        qualifying = [seg for seg in merged if span(seg) >= FALLBACK_MIN_SECONDS]
    if not qualifying:
        qualifying = [max(merged, key=span)]
    segments = []
    for idx, seg in enumerate(qualifying, 1):
        segments.append({
            "start": float(utterances[int(seg["start_utt"])]["start"]),
            "end": float(utterances[int(seg["end_utt"])]["end"]),
            "title": seg["title"] or f"{query} #{idx:02d}",
        })
    log(
        f"🧠 [Prompt 选段] 命中 {len(segments)} 段: "
        + ", ".join(f"{_fmt_ts(s['start'])}-{_fmt_ts(s['end'])}" for s in segments)
    )
    return segments


def merge_ranges(
    segments: Sequence[Dict[str, object]],
    *,
    pad: float = EDGE_PAD_SECONDS,
    gap: float = MERGE_GAP_SECONDS,
    duration: Optional[float] = None,
) -> List[Tuple[float, float]]:
    """Pad, sort and fuse segment times into download sections."""
    ranges: List[Tuple[float, float]] = []
    for seg in sorted(segments, key=lambda s: float(s["start"])):
        start = max(0.0, float(seg["start"]) - pad)
        end = float(seg["end"]) + pad
        if duration:
            end = min(end, float(duration))
        if end <= start:
            continue
        if ranges and start - ranges[-1][1] <= gap:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], end))
        else:
            ranges.append((start, end))
    return ranges


def cut_subtitle(
    src_path: str,
    ranges: Sequence[Tuple[float, float]],
    out_path: str,
) -> bool:
    """Trim captions to the downloaded ranges and shift them onto the merged
    timeline, so source-subtitle models stay in sync with the cut video."""
    cues = load_utterances(src_path)
    if not cues or not ranges:
        return False
    out_cues = []
    offset = 0.0
    for start, end in ranges:
        for cue in cues:
            c_start = float(cue["start"])
            c_end = float(cue["end"])
            if c_end <= start or c_start >= end:
                continue
            out_cues.append((
                max(c_start, start) - start + offset,
                min(c_end, end) - start + offset,
                str(cue["text"]),
            ))
        offset += end - start
    if not out_cues:
        return False
    blocks = []
    for idx, (start, end, text) in enumerate(out_cues, 1):
        blocks.append(f"{idx}\n{_fmt_srt_ts(start)} --> {_fmt_srt_ts(end)}\n{text}")
    with open(out_path, "w", encoding="utf-8") as handle:
        handle.write("\n\n".join(blocks) + "\n")
    return True


def clip_video(video_path, ranges, out_path, ffmpeg_exe, log=print):
    """Cut a local video down to ``ranges`` (full-download fallback path).

    Each range is re-encoded so cuts land on exact frames, then the pieces are
    concatenated without a second transcode.
    """
    import subprocess
    parts = []
    for idx, (start, end) in enumerate(ranges):
        part = f"{out_path}.part{idx}.mp4"
        proc = subprocess.run(
            [
                ffmpeg_exe, "-y",
                "-ss", f"{start:.3f}", "-to", f"{end:.3f}",
                "-i", video_path,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                "-c:a", "aac", "-b:a", "192k",
                part,
            ],
            capture_output=True, text=True,
        )
        if proc.returncode != 0 or not os.path.exists(part):
            log(f"⚠️ [Prompt 剪裁] 第 {idx + 1} 段切取失败: {(proc.stderr or '')[-200:]}")
            for p in parts:
                os.remove(p)
            if os.path.exists(part):
                os.remove(part)
            return None
        parts.append(part)
    if len(parts) == 1:
        os.replace(parts[0], out_path)
        return out_path
    list_path = f"{out_path}.concat.txt"
    with open(list_path, "w", encoding="utf-8") as handle:
        for part in parts:
            handle.write(f"file '{part}'\n")
    proc = subprocess.run(
        [ffmpeg_exe, "-y", "-f", "concat", "-safe", "0", "-i", list_path,
         "-c", "copy", out_path],
        capture_output=True, text=True,
    )
    os.remove(list_path)
    for part in parts:
        try:
            os.remove(part)
        except OSError:
            pass
    if proc.returncode != 0 or not os.path.exists(out_path):
        log(f"⚠️ [Prompt 剪裁] 拼接失败: {(proc.stderr or '')[-200:]}")
        return None
    return out_path


def parse_list_subs(output):
    """Language codes yt-dlp --list-subs reports (manual + automatic)."""
    langs = set()
    section = None
    for line in str(output or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("Available subtitles") or stripped.startswith(
            "Available automatic captions"
        ):
            section = stripped
            continue
        if stripped.startswith("[info]") or stripped.startswith("Language"):
            continue
        if not section:
            continue
        code = stripped.split()[0] if stripped.split() else ""
        if code and re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]*", code):
            langs.add(code)
    return langs


def estimate_minutes(seconds):
    return f"{seconds / 60.0:.1f} 分钟"
