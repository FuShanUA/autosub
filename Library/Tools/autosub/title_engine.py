"""Unified single-pass editorial metadata and multi-platform title engine."""

from __future__ import annotations

import glob
import json
import os
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

TITLE_HARD_BANNED_TERMS: Tuple[str, ...] = (
    "赋能",
    "助力",
    "深度解析",
    "全面解析",
    "一文读懂",
    "底层逻辑",
    "认知升级",
    "新范式",
    "未来已来",
    "无限可能",
    "干货满满",
    "保姆级",
    "颠覆认知",
    "震惊",
    "重磅",
    "必看",
    "这个视频",
    "内容非常丰富",
    "快么服务",
    "集成么服务",
    "么服务",
)

_DANGLING_TITLE_ENDINGS = tuple("的和与及并或把让被向对")
_ADVERBIAL_ONLY_RE = re.compile(
    r"^(?:在|从|自|当|随着|为了|面对|据|按照|根据|围绕|沿着)"
    r"[^，,。！？：:]{1,24}"
    r"(?:中|里|时|期间|方面|看来|来说|前后|之际|之上|之中|当下)$"
)
_GENERIC_TITLE_PLACEHOLDERS = {
    "video",
    "hardsub",
    "video hardsub",
    "output",
    "untitled",
}
_KNOWN_TECH_ACRONYMS = {
    "ai",
    "agi",
    "llm",
    "llms",
    "gpu",
    "gpus",
    "cpu",
    "cpus",
    "api",
    "apis",
    "ceo",
    "cto",
    "cfo",
    "coo",
    "roi",
    "os",
    "vr",
    "ar",
    "3d",
    "2d",
    "b2b",
    "tob",
    "toc",
    "saas",
    "sdk",
    "sim-to-real",
    "nlp",
    "cv",
    "rl",
    "vla",
    "vlm",
    "ml",
    "iot",
    "rgb",
    "fps",
}
_LATIN_STOPWORDS = {
    "a",
    "an",
    "and",
    "as",
    "at",
    "for",
    "in",
    "of",
    "on",
    "or",
    "the",
    "to",
    "with",
}
_KNOWN_ASR_MISSPELLINGS = ("Ermann", "Walkwest")


def _contains_cjk(value: str, min_chars: int = 2) -> bool:
    return len(re.findall(r"[\u3400-\u9fff]", str(value or ""))) >= min_chars


def _comparison_key(value: str) -> str:
    return re.sub(
        r"[^0-9A-Za-z\u3400-\u9fff\uac00-\ud7af]",
        "",
        str(value or ""),
    ).casefold()


def _is_usable_source_title(value: str) -> bool:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return False
    normalized = re.sub(r"[\s_\-]+", " ", text).strip().casefold()
    if normalized in _GENERIC_TITLE_PLACEHOLDERS:
        return False
    if re.fullmatch(r"(?:eng|en|ep|episode|part|p|video)\s*\d+", normalized):
        return False
    return True


def _trim_source_description(raw_desc: str, max_chars: int = 800) -> str:
    """Keep substantive source description lines while dropping sponsorship/URL noise."""
    kept: List[str] = []
    total = 0
    for raw_line in str(raw_desc or "").splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        low = line.casefold()
        if any(
            skip in low
            for skip in (
                "patreon",
                "subscribe",
                "check out",
                "sponsor",
                "follow us",
                "discord.gg",
            )
        ):
            continue
        if re.fullmatch(r"https?://\S+", line):
            continue
        if re.match(r"^\d{1,2}:\d{2}(?::\d{2})?\s+", line):
            # Chapters are formatted separately.
            continue
        line = re.sub(r"https?://\S+", "", line).strip()
        if not line:
            continue
        if total + len(line) > max_chars and kept:
            break
        kept.append(line)
        total += len(line) + 1
    return "\n".join(kept)[:max_chars].strip()


def _format_timestamp(seconds: float) -> str:
    sec = max(0, int(round(float(seconds or 0.0))))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def load_source_video_context(
    video_path: str,
    explicit_source_title: Optional[str] = None,
) -> Dict[str, Any]:
    """Load publisher title, channel, chapters, and description from info.json or filename."""
    path = str(video_path or "")
    directory = os.path.dirname(path) or "."
    base = os.path.splitext(os.path.basename(path))[0]
    base = re.sub(r"_hardsub$", "", base)

    explicit = re.sub(r"\s+", " ", str(explicit_source_title or "")).strip()
    if not _is_usable_source_title(explicit):
        explicit = ""

    info_data: Dict[str, Any] = {}
    info_candidates = [os.path.join(directory, base + ".info.json")]
    info_candidates.extend(sorted(glob.glob(os.path.join(directory, "*.info.json"))))
    seen_paths = set()
    for info_path in info_candidates:
        norm_p = os.path.abspath(info_path)
        if norm_p in seen_paths or not os.path.isfile(norm_p):
            continue
        seen_paths.add(norm_p)
        try:
            with open(norm_p, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                info_data = loaded
                break
        except (OSError, ValueError, json.JSONDecodeError):
            continue

    info_title = re.sub(r"\s+", " ", str(info_data.get("title") or "")).strip()
    if not _is_usable_source_title(info_title):
        info_title = ""

    filename_title = base
    for _ in range(2):
        filename_title = re.sub(r"\s*\[[^\]]+\]\s*$", "", filename_title).strip()
    filename_title = re.sub(r"\s+", " ", filename_title.replace("_", " ")).strip()
    if not _is_usable_source_title(filename_title):
        filename_title = ""

    source_title = explicit or info_title or filename_title
    channel = re.sub(
        r"\s+",
        " ",
        str(info_data.get("channel") or info_data.get("uploader") or ""),
    ).strip()

    chapters: List[str] = []
    for raw_ch in (info_data.get("chapters") or [])[:30]:
        if not isinstance(raw_ch, dict):
            continue
        ch_title = re.sub(r"\s+", " ", str(raw_ch.get("title") or "")).strip()
        if not ch_title:
            continue
        start_s = raw_ch.get("start_time", raw_ch.get("start_s"))
        if start_s is not None:
            try:
                chapters.append(f"{_format_timestamp(float(start_s))} {ch_title}")
                continue
            except (TypeError, ValueError):
                pass
        chapters.append(ch_title)

    source_description = _trim_source_description(info_data.get("description") or "")

    return {
        "source_title": source_title,
        "channel": channel,
        "chapters": chapters,
        "source_description": source_description,
    }


def format_clipcut_context(plan: Optional[Dict[str, Any]]) -> str:
    """Format an existing ClipCut project.json passively as structural context."""
    if not isinstance(plan, dict) or not plan.get("topic_map"):
        return ""
    metadata = plan.get("metadata") or {}
    lines: List[str] = ["【ClipCut 全片话题参考（如存在，仅用于把握全片主线）】"]
    theme_zh = re.sub(r"\s+", " ", str(metadata.get("original_theme_zh") or "")).strip()
    if theme_zh:
        lines.append(f"核心中文主题：{theme_zh[:120]}")
    primary_topics = [
        str(item).strip()
        for item in (plan.get("primary_topics") or [])
        if str(item).strip()
    ]
    if primary_topics:
        lines.append("核心实体/话题：" + "、".join(primary_topics[:6]))
    full_summary = re.sub(r"\s+", " ", str(metadata.get("full_summary_zh") or "")).strip()
    if full_summary:
        lines.append(f"全片概览：{full_summary[:260]}")

    topic_lines: List[str] = []
    for topic in (plan.get("topic_map") or [])[:25]:
        if not isinstance(topic, dict) or topic.get("is_filler"):
            continue
        t_title = re.sub(r"\s+", " ", str(topic.get("title") or "")).strip()
        t_sum = re.sub(r"\s+", " ", str(topic.get("summary") or "")).strip()
        if not t_title:
            continue
        topic_lines.append(f"- {t_title[:50]}：{t_sum[:100]}")
    if topic_lines:
        lines.append("主要话题段落：")
        lines.extend(topic_lines)
    return "\n".join(lines) + "\n\n" if len(lines) > 1 else ""


def prepare_transcript_for_metadata(
    chinese_subtitle: str,
    max_chars: int = 22000,
) -> str:
    """Keep full transcript under budget, or sample head/mid/tail preserving macro coverage."""
    lines = [
        re.sub(r"\s+", " ", raw).strip()
        for raw in str(chinese_subtitle or "").splitlines()
        if re.sub(r"\s+", " ", raw).strip()
    ]
    if not lines:
        return ""
    joined = "\n".join(lines)
    if max_chars <= 0 or len(joined) <= max_chars:
        return joined

    head_budget = int(max_chars * 0.20)
    tail_budget = int(max_chars * 0.15)
    mid_budget = max(500, max_chars - head_budget - tail_budget - 60)

    head_lines: List[str] = []
    head_len = 0
    head_idx = 0
    while head_idx < len(lines):
        line = lines[head_idx]
        if head_len + len(line) + 1 > head_budget and head_lines:
            break
        head_lines.append(line)
        head_len += len(line) + 1
        head_idx += 1

    tail_lines: List[str] = []
    tail_len = 0
    tail_idx = len(lines) - 1
    while tail_idx >= head_idx:
        line = lines[tail_idx]
        if tail_len + len(line) + 1 > tail_budget and tail_lines:
            break
        tail_lines.append(line)
        tail_len += len(line) + 1
        tail_idx -= 1
    tail_lines.reverse()

    middle_pool = lines[head_idx : tail_idx + 1]
    mid_lines: List[str] = []
    if middle_pool:
        total_mid_chars = sum(len(x) + 1 for x in middle_pool)
        if total_mid_chars <= mid_budget:
            mid_lines = middle_pool
        else:
            step = max(2, int(round(total_mid_chars / max(1, mid_budget))))
            mid_len = 0
            for idx in range(0, len(middle_pool), step):
                line = middle_pool[idx]
                if mid_len + len(line) + 1 > mid_budget and mid_lines:
                    break
                mid_lines.append(line)
                mid_len += len(line) + 1

    parts = list(head_lines)
    if mid_lines:
        parts.append("...（中段均匀采样）...")
        parts.extend(mid_lines)
    if tail_lines:
        parts.append("...（后段收束）...")
        parts.extend(tail_lines)
    return "\n".join(parts)[:max_chars].strip()


def sanitize_editorial_title(title: object) -> str:
    """Clean whitespace, outer quotes, and trailing sentence-ending periods."""
    value = re.sub(r"\s+", " ", str(title or "")).strip()
    while len(value) >= 2 and (
        (value[0] == '"' and value[-1] == '"')
        or (value[0] == "'" and value[-1] == "'")
        or (value[0] == "“" and value[-1] == "”")
        or (value[0] == "「" and value[-1] == "」")
        or (value[0] == "『" and value[-1] == "』")
    ):
        value = value[1:-1].strip()
    value = value.rstrip(" 。.；;，,")
    return re.sub(r"\s+", " ", value).strip()


def sanitize_wechat_editorial_title(title: object) -> str:
    """Apply WeChat punctuation normalization WITHOUT truncating length."""
    value = sanitize_editorial_title(title)
    if not value:
        return ""
    value = value.replace("？", "?").replace(":", "：")
    value = value.replace(",", " ").replace("，", " ")
    value = re.sub(
        r"[^0-9A-Za-z\u3400-\u4dbf\u4e00-\u9fff《》：:+?%℃ ]",
        " ",
        value,
    )
    return re.sub(r"\s+", " ", value).strip()


def validate_editorial_title(
    title: object,
    *,
    min_chars: int = 8,
    max_chars: int = 48,
    source_title: str = "",
    require_chinese: bool = True,
    is_wechat: bool = False,
) -> Tuple[bool, str]:
    """Validate hard editorial defects without rejecting natural Chinese phrasing."""
    value = (
        sanitize_wechat_editorial_title(title)
        if is_wechat
        else sanitize_editorial_title(title)
    )
    if not value:
        return False, "标题为空"
    if len(value) < min_chars:
        return False, f"标题少于 {min_chars} 字"
    if len(value) > max_chars:
        return False, f"标题超过 {max_chars} 字"
    if require_chinese and not _contains_cjk(value, 2):
        return False, "缺少有效中文内容"

    comp_value = _comparison_key(value)
    comp_source = _comparison_key(source_title)
    if comp_value and comp_source and (
        comp_value == comp_source or comp_source.startswith(comp_value)
    ):
        return False, "标题直接照抄原标题"

    if "..." in value or "……" in value or "。" in value:
        return False, "标题包含省略号或句中句号"

    for term in TITLE_HARD_BANNED_TERMS:
        if term in value:
            return False, f"包含禁止营销/残缺词: {term}"

    if value[-1] in _DANGLING_TITLE_ENDINGS:
        return False, "标题以虚词或残缺词结尾"

    if _ADVERBIAL_ONLY_RE.match(value):
        return False, "仅含状语短语，缺少核心谓语"

    return True, ""


def validate_description(
    desc: object,
    *,
    require_chinese: bool = True,
    allowed_context_text: str = "",
) -> Tuple[bool, str]:
    """Validate description completeness and basic proper-noun sanity."""
    value = re.sub(r"\s+", " ", str(desc or "")).strip()
    if not value:
        return False, "简介为空"
    if len(value) < 40:
        return False, "简介过短"
    if len(value) > 380:
        return False, "简介过长"
    if require_chinese and not _contains_cjk(value, 8):
        return False, "简介缺少有效中文内容"
    for frag in ("快么服务", "集成么服务", "么服务"):
        if frag in value:
            return False, f"简介包含截断残词: {frag}"
    for wrong in _KNOWN_ASR_MISSPELLINGS:
        if re.search(rf"(?<![A-Za-z]){re.escape(wrong)}(?![A-Za-z])", value):
            return False, f"包含已知ASR错拼: {wrong}"

    if allowed_context_text:
        allowed_norm = re.sub(
            r"[^a-z0-9'\- ]+",
            " ",
            allowed_context_text.casefold(),
        )
        allowed_tokens = set(allowed_norm.split())
        tokens = re.findall(
            r"(?<![A-Za-z0-9])[A-Z][A-Za-z0-9'-]*(?![A-Za-z0-9])",
            value,
        )
        unsupported = []
        for tok in tokens:
            norm = tok.casefold().strip("'-")
            if not norm or norm in _LATIN_STOPWORDS or norm in _KNOWN_TECH_ACRONYMS:
                continue
            if norm not in allowed_tokens and not any(
                norm == part for tok_full in allowed_tokens for part in tok_full.split("-")
            ):
                unsupported.append(tok)
        if unsupported:
            return False, "包含未在字幕或原元数据中出现的英文专名: " + ", ".join(unsupported[:5])

    return True, ""


def _title_tokens(value: str) -> set[str]:
    norm = re.sub(r"\s+", " ", str(value or "")).strip().casefold()
    tokens = {
        tok
        for tok in re.findall(r"[a-z][a-z0-9_-]*", norm)
        if tok not in _LATIN_STOPWORDS
    }
    fn_chars = set("的是了着在和与把被给对向就都很也又再")
    for run in re.findall(r"[\u3400-\u9fff]+", norm):
        compact = "".join(ch for ch in run if ch not in fn_chars)
        if len(compact) == 1:
            tokens.add(compact)
        tokens.update(compact[i : i + 2] for i in range(max(0, len(compact) - 1)))
    return tokens


def _title_overlap_ratio(left: str, right: str) -> float:
    cl = _comparison_key(left)
    cr = _comparison_key(right)
    if not cl or not cr:
        return 0.0
    if cl == cr:
        return 1.0
    tl = _title_tokens(left)
    tr = _title_tokens(right)
    if not tl or not tr:
        return 0.0
    return len(tl & tr) / len(tl)


def _extract_json_payload(raw: object) -> Dict[str, Any]:
    text = str(raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        loaded = json.loads(text)
        if isinstance(loaded, dict):
            return loaded
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        raise ValueError("LLM 输出不是合法 JSON 对象")
    loaded = json.loads(match.group(0))
    if not isinstance(loaded, dict):
        raise ValueError("LLM JSON 顶层必须是对象")
    return loaded


def _build_unified_prompt(
    *,
    transcript_excerpt: str,
    source_context: Dict[str, Any],
    clipcut_context: str,
    bili_max_chars: int,
    wechat_max_chars: int,
    cover_max_chars: int,
    existing_meta: Optional[Dict[str, Any]] = None,
) -> str:
    source_title = str(source_context.get("source_title") or "").strip()
    channel = str(source_context.get("channel") or "").strip()
    chapters = source_context.get("chapters") or []
    source_desc = str(source_context.get("source_description") or "").strip()

    meta_lines: List[str] = ["【视频源元数据】"]
    if source_title:
        meta_lines.append(f"- 原标题：{source_title}")
    if channel:
        meta_lines.append(f"- 频道/作者：{channel}")
    if chapters:
        meta_lines.append("- 官方章节脉络：\n  " + "\n  ".join(chapters[:25]))
    if source_desc:
        meta_lines.append(f"- 原简介摘录：{source_desc[:500]}")
    meta_block = "\n".join(meta_lines) if len(meta_lines) > 1 else ""

    existing_hints = ""
    if existing_meta:
        parts = []
        if existing_meta.get("description"):
            parts.append(f"已有简介：{existing_meta['description']}")
        if existing_meta.get("title"):
            parts.append(f"已有B站标题：{existing_meta['title']}")
        if parts:
            existing_hints = "\n【已有有效字段（请保持主题一致，只补充或优化缺失字段）】\n" + "\n".join(parts) + "\n"

    return (
        "你是顶级中文科技与商业内容总编。请通读下面的视频源元数据（原标题、频道、官方章节）"
        "与完整/全片采样中文字幕，一次性提炼全片简介与多平台标题。\n\n"
        "【核心编辑准则】\n"
        "1. 宏观主线优先（防开头劫持）：先看官方章节分布和全片后半段，提炼贯穿整场的核心命题（main_thesis）。"
        "严禁把开场 2~3 分钟的寒暄、产品版本播报或单个支线细节当成整片标题。\n"
        "2. 专有名词严谨：英文人名、公司名、技术术语必须严格与字幕或视频源元数据一致；"
        "遇到疑似语音识别错字或陌生缩写（如字幕里偶现的误识别人名/平台名）时直接跳过或用中文泛称替代，绝不硬塞进标题；"
        "公众熟知的英文人名（如黄仁勋、马斯克、大本）优先使用通行中文名以节省字数。\n"
        "3. 各平台标题分工明确（全部使用自然流畅的现代汉语，禁止任何「深度解析/赋能/颠覆认知/未来已来/震惊」等AI套话，禁止末尾句号「。」）：\n"
        f"   - description（视频简介）：120~200字简体中文，清晰交代背景/人物、核心议题与关键观点结论，不要废话。\n"
        f"   - bili_titles（B站标题，给 4 个按质量从高到低排列）：完整自然短句，概括全片主线+核心判断/亮点；理想 18~36 字符，硬上限 {bili_max_chars} 字符（英文字母逐字符计数）。\n"
        f"   - wechat_titles（视频号短标题，给 5 个按质量从高到低排列，覆盖 10~15 字符）："
        f"严格不超过 {wechat_max_chars} 个字符（每个汉字、英文字母、空格、标点都算 1 个字符！宁可 12~15 字也绝不超 {wechat_max_chars} 字）；"
        "不用逗号，可用「：」或「?」；要有钩子或明确判断，不可写得像目录标签。\n"
        f"   - cover_titles（封面大字钩子，给 4 个按质量从高到低排列）："
        f"14~28 字符（上限 {cover_max_chars} 字符），必须与 B站/视频号标题明显不同，"
        "从全片中提炼最有画面感、反常识对比或锋利金句，让观众 3 秒看懂核心冲突或反差，禁止空泛口号。\n\n"
        "只输出合法 JSON，格式如下：\n"
        "{\n"
        '  "main_thesis": "一句话概括贯穿全片的核心主线",\n'
        '  "description": "120-200字简体中文简介",\n'
        '  "bili_titles": ["候选1", "候选2", "候选3", "候选4"],\n'
        '  "wechat_titles": ["短标题1", "短标题2", "短标题3", "短标题4", "短标题5"],\n'
        '  "cover_titles": ["封面钩子1", "封面钩子2", "封面钩子3", "封面钩子4"]\n'
        "}\n\n"
        f"{meta_block}\n\n"
        f"{clipcut_context}"
        f"{existing_hints}"
        f"【视频中文字幕】\n{transcript_excerpt}"
    )


def _select_best_bili_title(
    candidates: Sequence[str],
    *,
    max_chars: int,
    source_title: str,
    require_chinese: bool,
) -> Tuple[Optional[str], List[str]]:
    errors: List[str] = []
    valid: List[Tuple[float, str]] = []
    min_chars = min(10, max_chars)
    for idx, raw in enumerate(candidates):
        cleaned = sanitize_editorial_title(raw)
        ok, reason = validate_editorial_title(
            cleaned,
            min_chars=min_chars,
            max_chars=max_chars,
            source_title=source_title,
            require_chinese=require_chinese,
            is_wechat=False,
        )
        if not ok:
            if cleaned:
                errors.append(f"{cleaned}: {reason}")
            continue
        score = 10.0 - idx * 0.6
        if 18 <= len(cleaned) <= min(38, max_chars):
            score += 2.5
        elif len(cleaned) < 15:
            score -= 1.5
        valid.append((score, cleaned))
    if not valid:
        return None, errors
    return max(valid, key=lambda item: item[0])[1], errors


def _select_best_wechat_title(
    candidates: Sequence[str],
    *,
    max_chars: int,
    source_title: str,
    require_chinese: bool,
) -> Tuple[Optional[str], List[str]]:
    errors: List[str] = []
    valid: List[Tuple[float, str]] = []
    min_chars = min(8, max_chars)
    for idx, raw in enumerate(candidates):
        cleaned = sanitize_wechat_editorial_title(raw)
        ok, reason = validate_editorial_title(
            cleaned,
            min_chars=min_chars,
            max_chars=max_chars,
            source_title=source_title,
            require_chinese=require_chinese,
            is_wechat=True,
        )
        if not ok:
            if cleaned:
                errors.append(f"{cleaned}: {reason}")
            continue
        score = 10.0 - idx * 0.5
        if 11 <= len(cleaned) <= max_chars:
            score += 2.5
        valid.append((score, cleaned))
    if not valid:
        return None, errors
    return max(valid, key=lambda item: item[0])[1], errors


def _select_best_cover_title(
    candidates: Sequence[str],
    *,
    max_chars: int,
    source_title: str,
    bili_title: str,
    wechat_title: str,
    require_chinese: bool,
) -> Tuple[Optional[str], List[str]]:
    errors: List[str] = []
    valid: List[Tuple[float, float, str]] = []
    min_chars = min(10, max_chars)
    for idx, raw in enumerate(candidates):
        cleaned = sanitize_editorial_title(raw)
        ok, reason = validate_editorial_title(
            cleaned,
            min_chars=min_chars,
            max_chars=max_chars,
            source_title=source_title,
            require_chinese=require_chinese,
            is_wechat=False,
        )
        if not ok:
            if cleaned:
                errors.append(f"{cleaned}: {reason}")
            continue
        overlap = max(
            _title_overlap_ratio(cleaned, bili_title),
            _title_overlap_ratio(cleaned, wechat_title),
        )
        score = 10.0 - idx * 0.6
        if 14 <= len(cleaned) <= min(30, max_chars):
            score += 2.0
        if overlap >= 0.75:
            score -= 6.0
        valid.append((overlap < 0.75, score, -overlap, cleaned))  # type: ignore[arg-type]
    if not valid:
        return None, errors
    best = max(valid, key=lambda item: (item[0], item[1], item[2]))
    return best[3], errors


def _as_str_list(value: object) -> List[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(x) for x in value if str(x or "").strip()]
    return []


def _build_repair_prompt(
    *,
    main_thesis: str,
    description: str,
    bili_title: str,
    missing_fields: Sequence[str],
    failure_reasons: Dict[str, List[str]],
    bili_max_chars: int,
    wechat_max_chars: int,
    cover_max_chars: int,
) -> str:
    reason_lines = []
    for field in missing_fields:
        errs = failure_reasons.get(field) or ["未生成有效候选"]
        reason_lines.append(f"- {field}: {'；'.join(errs[:3])}")
    return (
        "上一轮 JSON 中部分字段未通过字数或格式校验，请仅重写下面缺失的字段并输出合法 JSON：\n"
        + "\n".join(reason_lines)
        + f"\n\n参考主线：{main_thesis or description[:100]}\n"
        + (f"参考简介：{description}\n" if description else "")
        + (f"参考B站标题：{bili_title}\n" if bili_title else "")
        + "\n硬性要求：\n"
        + f"- 若需 bili_titles：给 4 个，18~36字，上限 {bili_max_chars} 字符。\n"
        + f"- 若需 wechat_titles：给 5 个，每个严格 ≤ {wechat_max_chars} 字符（含英文字母和标点，无逗号，可写10~15字，例如「物理AI为何比大模型更难」13字）。\n"
        + f"- 若需 cover_titles：给 4 个，14~28字，上限 {cover_max_chars} 字符，勿与B站标题重复，聚焦具体反差或核心金句。\n"
        + "只输出包含所需字段的 JSON 对象。"
    )


def generate_unified_metadata(
    *,
    sub_text: str,
    full_sub_text: Optional[str],
    video_path: str,
    llm_client: Any,
    model_candidates: Sequence[str],
    provider: Any = None,
    source_context: Optional[Dict[str, Any]] = None,
    clipcut_plan: Optional[Dict[str, Any]] = None,
    bili_max_chars: int = 48,
    wechat_max_chars: int = 16,
    cover_max_chars: int = 38,
    existing_meta: Optional[Dict[str, Any]] = None,
    include_wechat: bool = True,
    generate_fn: Optional[Callable[..., str]] = None,
    on_log: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Generate description, Bilibili title, WeChat title, and cover title in a single LLM pass."""
    _log = on_log or (lambda msg: print(msg, flush=True))
    if not sub_text or llm_client is None:
        return {}

    ctx = source_context or load_source_video_context(video_path)
    source_title = str(ctx.get("source_title") or "").strip()
    require_chinese = _contains_cjk(sub_text, 4)

    allowed_context_parts = [
        str(full_sub_text or sub_text or ""),
        os.path.basename(str(video_path or "")),
        source_title,
        str(ctx.get("channel") or ""),
        " ".join(ctx.get("chapters") or []),
        str(ctx.get("source_description") or ""),
    ]
    allowed_context_text = " ".join(part for part in allowed_context_parts if part)

    transcript_excerpt = prepare_transcript_for_metadata(sub_text, max_chars=22000)
    clipcut_context = format_clipcut_context(clipcut_plan)

    existing = dict(existing_meta or {})
    result: Dict[str, str] = {}
    for key in ("description", "title", "wechat_title", "cover_title"):
        val = str(existing.get(key) or "").strip()
        if val:
            result[key] = val

    required_fields = ["description", "title", "cover_title"]
    if include_wechat:
        required_fields.append("wechat_title")

    if all(result.get(k) for k in required_fields):
        return result

    call_llm = generate_fn
    if call_llm is None:
        def _default_call(prompt_text: str, model_name: str) -> str:
            return llm_client.generate_content(
                prompt_text,
                model_name=model_name,
                provider=provider,
                disable_thinking=True,
            )
        call_llm = _default_call

    models = [str(m).strip() for m in (model_candidates or []) if str(m).strip()][:3]
    if not models:
        models = ["glm-5.2"]

    t0 = time.monotonic()
    _log("⏳ [MetaGen] 开始一站式提炼简介与多平台标题...")

    prompt = _build_unified_prompt(
        transcript_excerpt=transcript_excerpt,
        source_context=ctx,
        clipcut_context=clipcut_context,
        bili_max_chars=bili_max_chars,
        wechat_max_chars=wechat_max_chars,
        cover_max_chars=cover_max_chars,
        existing_meta=result,
    )

    main_thesis = ""
    generation_errors: List[str] = []
    for candidate_model in models:
        try:
            raw = call_llm(prompt, candidate_model)
            payload = _extract_json_payload(raw)
        except Exception as exc:
            _log(f"⚠️ [MetaGen] 一站式生成失败 ({candidate_model}): {exc}")
            generation_errors.append(str(exc))
            continue

        main_thesis = re.sub(r"\s+", " ", str(payload.get("main_thesis") or main_thesis)).strip()
        failure_reasons: Dict[str, List[str]] = {}

        if not result.get("description"):
            desc = re.sub(r"\s+", " ", str(payload.get("description") or "")).strip()
            ok, reason = validate_description(
                desc,
                require_chinese=require_chinese,
                allowed_context_text=allowed_context_text,
            )
            if ok:
                result["description"] = desc
            else:
                failure_reasons["description"] = [reason]

        if not result.get("title"):
            bili, bili_errs = _select_best_bili_title(
                _as_str_list(payload.get("bili_titles") or payload.get("title")),
                max_chars=bili_max_chars,
                source_title=source_title,
                require_chinese=require_chinese,
            )
            if bili:
                result["title"] = bili
            else:
                failure_reasons["bili_titles"] = bili_errs or ["未返回合格B站标题"]

        if not result.get("wechat_title"):
            wx, wx_errs = _select_best_wechat_title(
                _as_str_list(payload.get("wechat_titles") or payload.get("wechat_title")),
                max_chars=wechat_max_chars,
                source_title=source_title,
                require_chinese=require_chinese,
            )
            if wx:
                result["wechat_title"] = wx
            elif include_wechat:
                failure_reasons["wechat_titles"] = wx_errs or ["未返回合格视频号标题"]

        if not result.get("cover_title"):
            cov, cov_errs = _select_best_cover_title(
                _as_str_list(payload.get("cover_titles") or payload.get("cover_title")),
                max_chars=cover_max_chars,
                source_title=source_title,
                bili_title=result.get("title", ""),
                wechat_title=result.get("wechat_title", ""),
                require_chinese=require_chinese,
            )
            if cov:
                result["cover_title"] = cov
            else:
                failure_reasons["cover_titles"] = cov_errs or ["未返回合格封面标题"]

        missing_for_repair = [
            f
            for f in ("bili_titles", "wechat_titles", "cover_titles")
            if f in failure_reasons
        ]
        if missing_for_repair and result.get("description") and "description" not in failure_reasons:
            repair_prompt = _build_repair_prompt(
                main_thesis=main_thesis,
                description=result.get("description", ""),
                bili_title=result.get("title", ""),
                missing_fields=missing_for_repair,
                failure_reasons=failure_reasons,
                bili_max_chars=bili_max_chars,
                wechat_max_chars=wechat_max_chars,
                cover_max_chars=cover_max_chars,
            )
            try:
                repair_raw = call_llm(repair_prompt, candidate_model)
                repair_payload = _extract_json_payload(repair_raw)
                if not result.get("title") and "bili_titles" in missing_for_repair:
                    bili, _ = _select_best_bili_title(
                        _as_str_list(repair_payload.get("bili_titles")),
                        max_chars=bili_max_chars,
                        source_title=source_title,
                        require_chinese=require_chinese,
                    )
                    if bili:
                        result["title"] = bili
                if not result.get("wechat_title") and "wechat_titles" in missing_for_repair:
                    wx, _ = _select_best_wechat_title(
                        _as_str_list(repair_payload.get("wechat_titles")),
                        max_chars=wechat_max_chars,
                        source_title=source_title,
                        require_chinese=require_chinese,
                    )
                    if wx:
                        result["wechat_title"] = wx
                if not result.get("cover_title") and "cover_titles" in missing_for_repair:
                    cov, _ = _select_best_cover_title(
                        _as_str_list(repair_payload.get("cover_titles")),
                        max_chars=cover_max_chars,
                        source_title=source_title,
                        bili_title=result.get("title", ""),
                        wechat_title=result.get("wechat_title", ""),
                        require_chinese=require_chinese,
                    )
                    if cov:
                        result["cover_title"] = cov
            except Exception as exc:
                _log(f"⚠️ [MetaGen] 定向修复失败 ({candidate_model}): {exc}")

        if all(result.get(k) for k in required_fields):
            elapsed = time.monotonic() - t0
            _log(f"✅ [MetaGen] 元数据提炼完成 ({candidate_model}, {elapsed:.1f}s)")
            if result.get("description"):
                _log(f">>> [MetaGen] 简介: {result['description'][:60]}...")
            if result.get("title"):
                _log(f">>> [MetaGen] B站标题: {result['title']}")
            if result.get("wechat_title"):
                _log(f">>> [MetaGen] 视频号标题: {result['wechat_title']}")
            if result.get("cover_title"):
                _log(f">>> [MetaGen] 封面标题: {result['cover_title']}")
            return result

    if generation_errors and not all(result.get(k) for k in required_fields):
        result["metadata_generation_error"] = "; ".join(generation_errors)
    return result
