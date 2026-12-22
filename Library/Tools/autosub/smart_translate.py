import os
import sys
import argparse
import math
import time
import re
import json
from typing import Dict, List, Optional, Tuple
import io

# Force UTF-8 for stdout/stderr to handle emojis in logs on Windows (essential for pythonw)
if sys.platform == "win32":
    # If we are running under pythonw.exe, stdout and stderr might be None
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()

    try:
        if hasattr(sys.stdout, 'reconfigure'):
            sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        if hasattr(sys.stderr, 'reconfigure'):
            sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, io.UnsupportedOperation):
        pass

# Configuration
if getattr(sys, 'frozen', False):
    BUNDLE_DIR = getattr(sys, '_MEIPASS', '')
    TOOLS_DIR = os.path.join(BUNDLE_DIR, "Library", "Tools")
    USER_DATA_DIR = os.path.join(os.path.expanduser("~"), "Documents", "AutoSub")
    ENV_PATH = os.path.join(USER_DATA_DIR, ".env")
else:
    TOOLS_DIR = os.environ.get("AUTOSUB_TOOLS_DIR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ENV_PATH = os.path.join(os.path.dirname(os.path.dirname(TOOLS_DIR)), ".env")

sys.path.append(os.path.join(TOOLS_DIR, "subtranslator", "lib"))
sys.path.append(os.path.join(TOOLS_DIR, "common"))
from llm_utils import LLMClient, LLMProvider

try:
    from common_utils import load_terms, rule_table_lines
except ImportError:
    load_terms = None

    def rule_table_lines(content):
        """Degraded fallback for when common_utils is unavailable.

        Strips HTML comments only; the structural header/separator filtering
        lives in the canonical copy in common_utils.
        """
        return re.sub(r"<!--.*?-->", "", content or "", flags=re.DOTALL).splitlines()

    print("Warning: common_utils.load_terms not found; terms.yml glossary will not be loaded.")

try:
    import gemini_utils
except ImportError as e:
    print(f"Warning: gemini_utils not found ({e}). Using llm_utils only.")

try:
    import srt_utils
except ImportError as e:
    print(f"❌ Error: srt_utils is mandatory and was not found: {e}")
    print(f"Current sys.path: {sys.path}")
    sys.exit(1)

try:
    import trace_log
except ImportError:  # imported as Library.Tools.autosub.smart_translate
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))
    import trace_log

try:
    import rules_lib
    DEFAULT_GLOSSARY_DOMAINS = rules_lib.DEFAULT_GLOSSARY_DOMAINS
except ImportError:
    # Without the rules library the glossary cannot be scoped, so fall back to
    # injecting every entry, which is the pre-scoping behaviour.
    rules_lib = None
    DEFAULT_GLOSSARY_DOMAINS = ("general", "business")

try:
    import term_memory
except ImportError:
    term_memory = None

# --- SKILL INTEGRATION ---

def load_skill_rules(tool_name):
    """
    Reads the README/SKILL.md of a tool to extract prompting rules.
    Searches TOOLS_DIR first, then falls back to the parent Library/Tools
    directory so skills that live outside the autosub package (e.g.
    humanizer-zh, which is shared across tools) are still found.
    """
    skill_dir = os.path.join(TOOLS_DIR, tool_name)
    readme_path = os.path.join(skill_dir, "README.md")
    if not os.path.exists(readme_path):
        # Fallback: look in the shared Library/Tools directory one level up
        # from the autosub package's own Library/Tools. This catches skills
        # like humanizer-zh that are installed globally rather than bundled.
        # TOOLS_DIR = .../autosub/Library/Tools. Go up 3 levels to reach
        # the shared .../Library/Tools directory where humanizer-zh lives.
        shared_tools = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(TOOLS_DIR))), tool_name)
        alt_path = os.path.join(shared_tools, "README.md")
        if os.path.exists(alt_path):
            readme_path = alt_path
    content = ""
    if os.path.exists(readme_path):
        with open(readme_path, 'r', encoding='utf-8') as f:
            content = f.read()
    return content

def _extract_rules(content: str) -> str:
    """
    Drop install/setup/usage/license preamble from a skill README so the real
    rules reach the LLM. Previously the prompt did RULES[:1500], which captured
    only the install instructions (npx / git clone / manual setup) and truncated
    the actual de-AI / tone rules sitting further down the file.

    This extractor splits on ALL heading levels (##, ###, ####) and drops
    sections whose titles clearly indicate install/setup/admin preamble.
    The drop pattern uses full-match semantics on the title to avoid
    false positives (e.g. '基本使用方法' contains '方法' but is a rule
    section, while '方法一：通过npx安装' is install preamble).
    """
    if not content:
        return ""
    # Match titles that are CLEARLY install/admin sections.
    # Uses startswith logic so '方法一：...' and '方法三：...' are caught,
    # but '基本使用方法' (a rules section) is not.
    # Titles that indicate install/admin/usage preamble to drop.
    # Uses startswith so "方法一：..." is caught, but "基本使用方法"
    # (a rules section) is not.
    drop_prefixes = (
        "项目简介", "安装", "验证安装", "贡献", "参考资源", "许可",
        "方法一", "方法二", "方法三",
        "使用场景", "基礎用法", "基础用法",
        "install", "setup", "contributing", "license", "reference",
    )
    # Also drop numbered sub-sections that are usage instructions
    drop_patterns = re.compile(r"^(场景|\d+\.)", re.IGNORECASE)
    parts = re.split(r"\n(?=#{1,4}\s)", content)
    kept = []
    for part in parts:
        m = re.match(r"#{1,4}\s+(.+?)(\n|$)", part)
        title = m.group(1).strip() if m else ""
        if title:
            title_lower = title.lower()
            if any(title_lower.startswith(p) for p in drop_prefixes):
                continue
            # Drop "使用" and its sub-sections (how to use the tool, not rules)
            if title_lower.startswith("使用"):
                continue
            if drop_patterns.match(title):
                continue
        kept.append(part)
    cleaned = "\n".join(kept).strip()
    return cleaned or content

# Load rules once at startup
HUMANIZER_RULES = _extract_rules(load_skill_rules("humanizer-zh"))
VERBALIZER_RULES = _extract_rules(load_skill_rules("verbalizer"))
SUBTRANSLATOR_RULES = load_skill_rules("subtranslator")

def _extract_readme_section(content: str, title_prefix: str) -> str:
    """
    Pull a single markdown section (its heading plus body, up to the next
    heading of the same or higher level, so nested ### sub-sections are kept)
    out of a skill README. Used to feed specific rule blocks into the prompt
    without dragging in the whole file.
    """
    if not content:
        return ""
    wanted = title_prefix.strip().lower()
    parts = re.split(r"\n(?=#{1,4}\s)", content)
    kept = []
    level = None
    for part in parts:
        m = re.match(r"(#{1,4})\s+(.+?)(\n|$)", part)
        if level is None:
            if m and m.group(2).strip().lower().startswith(wanted):
                level = len(m.group(1))
                kept.append(part)
            continue
        if m and len(m.group(1)) <= level:
            break
        kept.append(part)
    return "\n".join(kept).strip()

# The subtranslator README holds the spoken-filler rules ("you know" -> 对吧 /
# 是吧 / 嗯...), but the prompt used to inject only its "Domain Knowledge & ASR
# Correction" section, so that guidance never reached the model and "you know"
# came back as a literal 你知道. Extract the section explicitly, and keep a
# built-in copy so the rule still applies if the README heading is renamed.
_FILLER_RULES_FALLBACK = """## Filler Words (虚词/口头禅处理)
- 🚫 **"You know" is a spoken filler in the large majority of subtitle lines. NEVER default to "你知道" / "你知道的".**
  - **Test**: delete "you know" from the English. If the factual content is unchanged, it is a filler — do NOT write 你知道.
  - **Seeking agreement**: "It's hard, you know?" -> "很难，对吧？" / "挺难的，是吧？"
  - **Pause / hedge mid-clause**: "The economy is, you know, bad." -> "经济嘛...挺差的。" Usually best omitted: "to, you know, build pipelines" -> "去搭流水线"
  - **Leading into an explanation**: "You know, I think..." -> "你想啊，我觉得..." / "这么说吧，我觉得..."
  - **Softening a blunt claim**: "You know, that's just not true." -> "说实话，这就不对。"
  - ✅ Keep "你知道的" / "你也知道" ONLY when the speaker really refers to knowledge the listener holds: "You know the numbers better than I do." -> "这些数字你比我清楚。"
- 🚫 **"I mean"**: "其实", "也就是说", "我是说"; omit when it only buys time.
- 🚫 **"Like"**: "像是...", "比如...", "大概"; omit as a pure pause.
- 🚫 **"Actually"**: "其实", "实际上"; **"Literally"**: "真的", "简直"; **"Basically"**: "说白了", "基本上".
- 🚫 **"Right?" / "Yeah?"**: "对吧？", "是吧？", "对不对？"  **"You see"**: "你看", "你想想".
- 🚫 **"Kind of / sort of"**: "有点", "算是"; **"I guess"**: "我猜", "估计", "大概吧".
"""

FILLER_RULES = (
    _extract_readme_section(SUBTRANSLATOR_RULES, "Filler Words")
    or _FILLER_RULES_FALLBACK
)

# Spoken-filler constraints block - shared across all translation prompts
SPOKEN_FILLER_CONSTRAINTS = f"""### STEP 1.5: SPOKEN FILLER WORDS (口头语处理 — HARD RULE)
These markers carry rhythm and stance, not content. Translate the FUNCTION, never the words.
{FILLER_RULES}"""

# Particle budget. The filler rules above say how to render a marker once it is
# kept; they never say how many to keep, so a speaker who says "I think" 60 times
# produced 54 我觉得 in one 28-minute video. Cap the density explicitly.
PARTICLE_BUDGET_CONSTRAINTS = """### STEP 1.6: PARTICLE BUDGET (语气词配额 — HARD RULE)
Spoken particles are seasoning, not structure. Stacking them is the most visible
defect in Chinese subtitles, so treat every one as a cost.
- **"I think" / "I feel like" / "I'd say"**: drop it when it only marks the
  speaker's turn ("I think it's great" -> "这很好"). Across a 20-block batch,
  我觉得 / 我认为 / 我看 / 依我看 / 估计 combined may appear at most 3 times, and
  never in three consecutive blocks.
- **"right?" / "you know?" / "yeah?"**: drop it by default. When the speaker is
  genuinely seeking agreement, use 对吧 / 是不是 / 你说是不是, at most 2 times per
  20-block batch.
- **"actually" / "really" / "basically" / "I mean" / "like"**: drop by default.
  其实 / 真的 / 说白了 / 也就是 may each appear at most 2 times per 20-block batch.
- **Never stack**: one block carries at most one discourse particle. A block that
  opens with 我觉得 and closes with 对吧 is a defect even when both are in the English.
- **Vary the rendering**: when a hedge must stay, rotate 我认为 / 我看 / 依我看 /
  照我看 / 估计 instead of repeating 我觉得.
- **Count before writing**: if a 20-block draft contains more than 3 hedge phrases
  or more than 2 tag questions, delete the extras. The Chinese must still read as
  natural speech after the deletion."""

# Stronger alignment constraints block - shared across all translation prompts
ALIGNMENT_CONSTRAINTS = """### STEP 3.8: SYNCHRONIZATION & ALIGNMENT CONSTRAINTS
- **Strict ID Alignment**: Every input ID in `[ID]` format MUST have its corresponding translated line in the output. Never skip block IDs or merge consecutive blocks into one line.
- **No Content Skipping (CRITICAL)**: The Chinese translation of block N must correspond to the English content of block N. Do NOT skip an English block entirely and translate the NEXT block's content instead. If the English is a partial sentence fragment, translate exactly that fragment - do not jump ahead to translate a later block's content.
- **Sentence-Span Re-segmentation (CRITICAL)**: Subtitle timing splits one English sentence across 2-4 blocks at arbitrary points. Do NOT translate each fragment in isolation and do NOT mirror the English break points. Read the whole sentence span first, write one natural Chinese sentence, then divide that Chinese across the same blocks at natural Chinese clause boundaries. The Chinese break point is allowed to move: block N may carry a few more or fewer characters than its English counterpart, as long as (a) every block still holds part of this same sentence, (b) no block ends with a dangling 的 / 将 / 把 / 被 / 因为 / 如果 / 和 / 与 / 或 / 在 / 对 / 从 / 向 / 为 / 以 / 而 / 但 / 而且 / 然后 / 所以 / 就是 / 一个 / 这种 / 那种 / 更 / 最 / 也 / 都 / 还 / 就 / 才 / 又 / 再, and (c) no content crosses a sentence boundary into a different sentence. A Chinese block that stops mid-phrase is a defect even when it "matches" its English fragment.
- **Sense-For-Sense Over Word-For-Word**: When a speaker is colloquial, halting, or speaks in fragments (incomplete sentences, mid-sentence corrections, run-on trains of thought), translate the MEANING of each fragment, not the individual words. Do not mechanically render each English word into Chinese — understand what the speaker is trying to say at that moment, then express it in natural spoken Chinese. A fragment like "and you can\'t put it back in the / bag" should read "你没法把它 / 塞回袋子里" as one coherent thought across two blocks, not "你收不回来了" + "袋子里". The Chinese fragment should make sense as part of the running sentence, even if each block alone is incomplete.
- **Cross-Block Coherence**: When the same sentence spans 2-3 blocks, translate it as a coherent unit first, then split the Chinese across blocks at natural break points. Each block\'s Chinese should read as a natural continuation of the previous block, not as an isolated translation. The listener reads subtitles sequentially — each block should feel connected to the one before and after it.
- **Natural Reorganization Within Sentences**: When a sentence spans multiple blocks, you may redistribute the Chinese across those blocks in a way that reads naturally. The key constraint is: each CN block must still correspond to roughly the same span of meaning as its EN block. Moving words between adjacent blocks for fluency is acceptable; wholesale replacing block N\'s content with block N+1\'s content is not.
- **Output count rule**: Output exactly the same number of [ID] lines as the input. If the input has 20 blocks, output exactly 20 [ID] lines.
- **Pronoun & Role Accuracy**: In business/interview contexts, pay close attention to who is paying whom, who is the buyer vs. the seller, and who "they/them/you" refers to. A phrase like "the person you're paying a lot of money to" means the vendor/lab you're paying, NOT your customer. Getting the direction of money/value transfer wrong completely reverses the meaning. Always resolve pronoun references against the conversational context before translating.
- **Second-Person Reference Accuracy**: Resolve "you/your" against the actual speaker and addressee. If one guest is being addressed, use "你" or "您", not "你们". If the source refers to an organization, "your company" may become "贵公司", "该公司", or "你们公司"; "this network" may become "贵台" or "你们电视台". If "you" is generic rather than addressed to the on-screen speakers, translate the generic meaning (for example "各方", "企业", "人们") or omit the pronoun when natural. Never default to "你们" merely because a conversation has two sides.
- **Context-Driven Word Sense**: When a word has multiple meanings, choose the sense that fits the speaker's context, not the most common dictionary sense. Examples: "highlighted" in a news segment means "特别指出/重点强调", not "提到"; "pain" for enterprises means "痛苦/困扰", not the business jargon "痛点"; "vulgar" for a blunt business complaint means "直来直去的/不客气的", not "粗俗的"; "world historic figure" means "划时代的人物", not "世界历史意义的人物". Always ask: what does the speaker actually mean here?
- **Proper Noun vs Common Word (CRITICAL)**: Some English words are BOTH a proper noun (company/fund name) and a common word. You MUST distinguish by context. "Conviction" as Sarah Guo\'s venture fund name stays in English ("Conviction内部最大的分歧"); "conviction" as a personal belief/investment thesis is translated as "确信" or "信念" ("leap of conviction" -> "纵身一跃的确信"). "Apple" the company stays "Apple"; "apple" the fruit is "苹果". When a company name appears in a sentence that also uses the same word as a common noun, keep the company name in English and translate the common noun.
- **Established Chinese Names (CRITICAL)**: Do not keep every proper noun in English. If a person, institution, place, or publication has a widely established Chinese name, use it in the subtitle: "Mike Tyson" -> "迈克·泰森", "Andrew Yang" -> "安德鲁·杨", "Standard Chartered" -> "渣打", "HSBC" -> "汇丰", "Silicon Valley" -> "硅谷", "Wharton" -> "沃顿商学院". Keep English only when Chinese subtitles normally retain the brand/entity name, such as Palantir, Figma, Balyasny, Pop Cat, Booking.com, Crocs, or when no consensus translation exists. Never leave a common noun untranslated merely because it sits beside a proper noun: "former Valley ASNI" must not become "前 Valley ASNI" when "Valley" means Silicon Valley.
- **Institution Names Include Their Type (CRITICAL)**: When a proper name contains an institution type, translate the whole institution name, not only the person/brand part: "Reagan Library" -> "里根图书馆", "Reagan Foundation" -> "里根基金会", "Reagan Institute" -> "里根研究所", "Harvard University" -> "哈佛大学", "Library of Congress" -> "国会图书馆". Do not output forms like "Reagan Library" or "Reagan Foundation" in Chinese subtitles.
- **Domain-Idiomatic Collocations (CRITICAL)**: Translate financial/tech phrases with the term Chinese readers actually use. "a layer one crypto currency" is "一条 Layer 1 公链" or "一个 Layer 1 公链项目", never "一条 Layer 1 加密货币". "a data set that got cut off" is "一个数据集的访问权限后来被停掉/我后来拿不到了", not "数据集被切断". "I traded Google and Facebook and Twitter and then I had to advertise things" must preserve the causal business logic: "我交易 Google、Facebook、Twitter 这些广告平台股票，然后就得实际投放广告". Do not produce word-for-word collocations that sound like machine translation.
- **Short Answer Accuracy**: Short replies must preserve the verb and tense of the question. "I did" after "you worked at Palantir" is "做过" or "对，做过", not "去过". "I was" is "是过/曾经是", not a generic "去了".
- **No Dangling Fragments**: When a sentence spans blocks, distribute a complete natural Chinese clause across those blocks. A block may end at a natural pause, but it must not end with a dangling connective such as "我们就像" when the next block continues the same clause. Prefer "我们会说" / "他们的说法是" and carry the remainder into the next block.
- **Idioms, Slang & Cultural References (CRITICAL)**: English idioms and cultural references MUST be translated by their MEANING, not word-for-word, and must NOT be confused with other idioms. "the cat is out of the bag" means "秘密已经泄露了/事情已经公开了" — do NOT confuse it with "the genie is out of the bottle" (which means something similar but is a DIFFERENT idiom — use the correct one). "reverse dog years" means time feels compressed (opposite of dog years where 1 year = 7), translate as "时间过得比狗年还快" or explain the meaning naturally. "leap of faith" -> "纵身一跃的信念". Always: (1) identify the idiom, (2) understand its actual meaning, (3) express that meaning in natural Chinese. Never substitute one English idiom for another in the translation.
- **No Residual English (CRITICAL)**: Every English word in a block MUST be translated into Chinese, with ONLY these exceptions: (1) proper nouns that Chinese subtitles normally keep in English (Palantir, Figma, Balyasny, Pop Cat); (2) widely-used acronyms (AI, LP, VC, GPU, SSO, API); (3) brand/term names with no standard Chinese equivalent (DevCon, WorkOS). Proper nouns with established Chinese names must be translated. Common English words like "hopefully", "creativity", "genie", "actually", "so", "like" must ALWAYS be translated — never leave them embedded in a Chinese sentence. When in doubt about whether a word is a proper noun, translate it rather than keeping it in English."""


LEADER_TITLE_CONSTRAINT = """### CHINESE NATIONAL LEADER NAMING (HARD RULE)
- In Chinese output, never use a full personal name for a Chinese national leader.
- If the source text already provides an official title, preserve that title.
- If the source text uses only a full personal name, replace it with the formal office title (for example, 习主席).
- Never invent a title that is not supported by the source or public office.
"""


# Retrieve API Keys from environment
try:
    from dotenv import load_dotenv
    load_dotenv(ENV_PATH)
except ImportError:
    pass

import llm_utils
client = llm_utils.get_client()

def get_context_window(blocks: List[Dict], index: int, window_size: int = 2) -> Dict:
    """
    Returns context lines (before/after) for a given block index.
    """
    start = max(0, index - window_size)
    end = min(len(blocks), index + window_size + 1)

    prev_text = " ".join([" ".join(b['lines']) for b in blocks[start:index]])
    next_text = " ".join([" ".join(b['lines']) for b in blocks[index+1:end]])

    return {"prev": prev_text, "next": next_text}


def _sample_blocks(blocks: List[Dict], max_blocks: int = 60) -> List[Dict]:
    """Evenly samples a transcript, always retaining its beginning and end."""
    if len(blocks) <= max_blocks:
        return blocks
    positions = sorted({
        round(i * (len(blocks) - 1) / (max_blocks - 1))
        for i in range(max_blocks)
    })
    return [blocks[pos] for pos in positions]


def _quality_deadline_from_env(default_seconds: float = 600.0) -> float:
    """Builds a wall-clock deadline for optional post-translation checks."""
    seconds = default_seconds
    env_value = os.environ.get("LLM_QUALITY_TIMEOUT")
    if env_value:
        try:
            seconds = float(env_value)
        except ValueError:
            print(f"⚠️ Invalid LLM_QUALITY_TIMEOUT value: {env_value}")
    return time.monotonic() + max(0.0, seconds)


def _quality_timeout_for_blocks(blocks: List[Dict]) -> float:
    """Scale optional quality checks with transcript length.

    A fixed ten-minute budget is adequate for short videos, but a 600-block
    transcript can spend most of it in alignment verification and then skip
    residual-English cleanup. Keep the floor high enough for short jobs and
    cap it so a pathological run cannot wait indefinitely.
    """
    return min(3600.0, max(900.0, len(blocks) * 2.5))


def _deadline_expired(deadline: Optional[float]) -> bool:
    return deadline is not None and time.monotonic() >= deadline


def _quality_request_timeout(deadline: Optional[float], cap: int = 120) -> Optional[int]:
    if deadline is None:
        return cap
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    return max(1, min(cap, math.ceil(remaining)))


def detect_conversation_profile(blocks: List[Dict], client, model: str,
                                provider=None, video_title: str = "") -> str:
    """
    Builds a compact speaker/addressee profile for pronoun-sensitive dialogue.
    The result is injected into every translation prompt so retry batches do
    not lose the video-level conversational setting.
    """
    if not blocks:
        return ""

    sample = _sample_blocks(blocks)
    sample_text = "\n".join(
        f"[{b['index']}] {' '.join(b['lines']).strip()}" for b in sample
    )
    title_line = f"VIDEO TITLE: {video_title}\n\n" if video_title else ""

    prompt = f"""Analyze this subtitle transcript sample and identify the conversation setup.
Use only evidence in the sample. Do not invent speaker names or roles.

{title_line}TRANSCRIPT SAMPLE:
{sample_text}

Return exactly these four lines and nothing else:
FORMAT: <interview, panel, presentation, narration, or unknown>
SPEAKERS: <host/interviewer and guest(s), presenter, narrator, or unknown>
SECOND_PERSON: <who is addressed by "you/your", and whether that addressee is singular, plural, an organization, or generic>
NOTES: <one short sentence about speaker changes or ambiguous references>"""

    try:
        result = client.generate_content(
            prompt,
            model_name=model,
            fallback=True,
            provider=provider,
            disable_thinking=True,
            request_timeout=120,
            max_retries=1,
        )
    except Exception as e:
        print(f"⚠️ Conversation profile detection failed: {e}")
        return ""

    if not result:
        return ""

    fields = {}
    for line in result.strip().splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().upper()
        if key in {"FORMAT", "SPEAKERS", "SECOND_PERSON", "NOTES"}:
            fields[key] = value.strip()[:300]

    if "SECOND_PERSON" not in fields:
        return ""

    profile_lines = ["### CONVERSATION PROFILE (speaker and addressee reference)"]
    if video_title:
        profile_lines.append(f"- Video title: {video_title}")
    for key in ("FORMAT", "SPEAKERS", "SECOND_PERSON", "NOTES"):
        if key in fields:
            label = "Second-person guidance" if key == "SECOND_PERSON" else key.title()
            profile_lines.append(f"- {label}: {fields[key]}")
    profile = "\n".join(profile_lines)
    print("👥 Conversation profile detected for pronoun-sensitive translation.")
    return profile


def _target_context_string(source_lines: Dict[str, str], final_blocks: List[Dict],
                           pos: int, window_size: int = 1) -> str:
    """Formats adjacent EN blocks as context without making them translation targets."""
    if pos <= 0:
        prev_en = ""
    else:
        prev_en = source_lines.get(str(final_blocks[pos - 1]['index']), "")
    if pos + 1 >= len(final_blocks):
        next_en = ""
    else:
        next_en = source_lines.get(str(final_blocks[pos + 1]['index']), "")

    context = ""
    if prev_en:
        context += f"PREVIOUS BLOCK (context only, DO NOT translate): {prev_en}\n"
    if next_en:
        context += f"NEXT BLOCK (context only, DO NOT translate): {next_en}\n"
    return context


def _build_retry_context_map(final_blocks: List[Dict], source_lines: Optional[Dict[str, str]],
                             positions: List[int], window_size: int = 1) -> Dict[str, Dict[str, str]]:
    """Builds per-block adjacent context for retry batches."""
    if not source_lines:
        return {}
    context_map = {}
    for pos in positions:
        idx = str(final_blocks[pos]['index'])
        if pos <= 0:
            prev_en = ""
        else:
            prev_en = source_lines.get(str(final_blocks[pos - 1]['index']), "")
        if pos + 1 >= len(final_blocks):
            next_en = ""
        else:
            next_en = source_lines.get(str(final_blocks[pos + 1]['index']), "")
        if prev_en or next_en:
            context_map[idx] = {"prev": prev_en, "next": next_en}
    return context_map


_SECOND_PERSON_SOURCE_RE = re.compile(
    r"\b(?:you|your|yours|yourself|yourselves)\b", re.IGNORECASE
)
_SECOND_PERSON_CN_RE = re.compile(r"[你您]|你们")


def audit_second_person_references(final_blocks: List[Dict], source_lines: Dict[str, str],
                                   client, model: str, conversation_profile: str = "",
                                   provider=None,
                                   deadline: Optional[float] = None) -> List[Dict]:
    """
    Conservative second-person audit. It only reviews blocks whose source and
    translation both contain second-person language, then re-translates clear
    person/number errors with adjacent context.
    """
    candidates = []
    for pos, block in enumerate(final_blocks):
        idx = str(block['index'])
        en = source_lines.get(idx, "")
        cn = " ".join(block.get('lines', []))
        if _SECOND_PERSON_SOURCE_RE.search(en) and _SECOND_PERSON_CN_RE.search(cn):
            candidates.append((pos, idx))

    if not candidates:
        print("✅ Second-person reference check passed: no candidate blocks.")
        return final_blocks

    if deadline is None:
        deadline = _quality_deadline_from_env()
    if _deadline_expired(deadline):
        print("⏰ Quality-check deadline reached before second-person audit.")
        print("Progress: 99.0% (Quality deadline reached; skipping second-person audit)", flush=True)
        return final_blocks

    BATCH_SIZE = 12
    total_audit_batches = math.ceil(len(candidates) / BATCH_SIZE)
    tasks = []
    print(
        f"🔍 Second-person reference check: auditing {len(candidates)} "
        f"candidate block(s) in {total_audit_batches} batch(es)..."
    )
    for start in range(0, len(candidates), BATCH_SIZE):
        items = candidates[start:start + BATCH_SIZE]
        audit_text = ""
        for item_no, (pos, idx) in enumerate(items, 1):
            prev_en = source_lines.get(str(final_blocks[pos - 1]['index']), "") if pos > 0 else ""
            next_en = source_lines.get(str(final_blocks[pos + 1]['index']), "") if pos + 1 < len(final_blocks) else ""
            audit_text += f"ITEM {item_no} | BLOCK {idx}\n"
            if prev_en:
                audit_text += f"  PREVIOUS EN: {prev_en}\n"
            audit_text += f"  TARGET EN: {source_lines.get(idx, '')}\n"
            audit_text += f"  CURRENT CN: {' '.join(final_blocks[pos].get('lines', []))}\n"
            if next_en:
                audit_text += f"  NEXT EN: {next_en}\n"

        profile_section = conversation_profile or "CONVERSATION PROFILE: unavailable; infer only from the supplied context."
        prompt = f"""You audit second-person reference accuracy in bilingual subtitles.

{profile_section}

For each item, decide whether the Chinese second-person form matches the English
speaker/addressee and meaning. Be conservative: flag an item only when the error is clear.

FLAG an item when:
- The English addresses one person, but the Chinese uses "你们".
- The English "you" is generic, but the Chinese binds it to the visible dialogue participants.
- The English refers to an institution in a way that requires a specific institutional reference, and the Chinese changes that meaning.

Do NOT flag:
- "your company" translated as "贵公司", "该公司", or "你们公司".
- "this network" translated as "贵台" or "你们电视台".
- Natural Chinese that omits the pronoun or uses "你/您" appropriately.

ITEMS:
{audit_text}
Output exactly "ALL_OK" if every item is acceptable. Otherwise output only:
FLAG: <item numbers separated by commas>"""

        tasks.append({'chunk_idx': start // BATCH_SIZE, 'prompt': prompt, 'items': items})

    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print("⏰ Quality-check deadline reached before second-person audit batch.")
            print("Progress: 99.0% (Quality deadline reached; skipping second-person audit)", flush=True)
            return final_blocks

        def report_audit_progress(done: int, batch_total: int) -> None:
            fraction = done / batch_total if batch_total else 1.0
            progress = 98.5 + fraction * 0.5
            print(
                f"Progress: {progress:.1f}% "
                f"(Second-person audit: {done}/{batch_total} batches)",
                flush=True,
            )

        results = client.generate_batch(
            tasks,
            model,
            fallback=False,
            provider=provider,
            progress_callback=report_audit_progress,
            request_timeout=_quality_request_timeout(deadline, cap=180),
            max_retries=1,
            batch_timeout=remaining,
        )
    except Exception as e:
        print(f"⚠️ Second-person audit failed: {e}")
        return final_blocks

    flagged_positions = []
    for res in results:
        result_text = (res.get('result') or "").strip()
        items = res.get('items', [])
        if not result_text or "ALL_OK" in result_text.upper():
            continue
        match = re.search(r"\bFLAG(?:GED)?\s*:\s*([0-9,\s]+)", result_text, re.IGNORECASE)
        if not match:
            continue
        for number in re.findall(r"\d+", match.group(1)):
            item_no = int(number)
            if 1 <= item_no <= len(items):
                flagged_positions.append(items[item_no - 1][0])

    flagged_positions = sorted(set(flagged_positions))
    if not flagged_positions:
        print("✅ Second-person reference check passed: no clear person/number errors.")
        return final_blocks

    print(f"⚠️ Second-person reference check: {len(flagged_positions)} block(s) need correction. "
          f"Re-translating: {[final_blocks[pos]['index'] for pos in flagged_positions]}")

    for pos in flagged_positions:
        if _deadline_expired(deadline):
            print("⏰ Quality-check deadline reached during second-person corrections.")
            break
        idx = str(final_blocks[pos]['index'])
        en_src = source_lines.get(idx, "")
        if not en_src:
            continue
        context_str = _target_context_string(source_lines, final_blocks, pos)
        profile_section = conversation_profile or "CONVERSATION PROFILE: unavailable; infer only from the supplied context."
        prompt = f"""You are correcting one subtitle translation into Simplified Chinese.
Resolve the second-person reference against the conversation profile and adjacent blocks.
Translate ONLY the TARGET BLOCK. The PREVIOUS and NEXT blocks are context only.
If the target is a partial sentence, translate exactly that fragment.

{profile_section}

{context_str}TARGET BLOCK (translate ONLY this): {en_src}

Reply with ONLY the corrected Chinese translation, nothing else."""
        try:
            corrected = client.generate_content(
                prompt,
                model_name=model,
                provider=provider,
                request_timeout=_quality_request_timeout(deadline),
                max_retries=1,
            )
            corrected = (corrected or "").strip()
            if corrected and re.search(r"[\u4e00-\u9fff]", corrected):
                final_blocks[pos]['lines'] = [corrected]
                print(f"   ✔ block {idx}: second-person reference corrected")
            else:
                print(f"   ✗ block {idx}: correction failed validation, kept current translation")
        except Exception as e:
            print(f"   ✗ block {idx}: correction error {e}, kept current translation")

    return final_blocks

def detect_translation_style(blocks: List[Dict], model_name: str, provider=None) -> str:
    """
    Analyzes the English subtitle blocks to determine the best translation style.
    Returns: 'casual', 'formal', or 'edgy'.
    """
    print("🔍 Auto-detecting subtitle language style...")
    if not blocks:
        print("⚠️ No subtitle blocks found. Defaulting to CASUAL.")
        return "casual"
    # Sample blocks evenly across the entire transcript to avoid bias
    # from intro ads/promos that only appear at the start
    total = len(blocks)
    if total <= 60:
        sample_blocks = blocks
    else:
        step = max(1, total // 50)
        sample_blocks = blocks[::step][:50]
    sample_text = "\n".join([" ".join(b['lines']).strip() for b in sample_blocks])
    
    prompt = f"""Analyze the following English video subtitle transcript and classify its tone/genre into exactly one of these three categories:
1. `casual`: Conversational, informal speech. Often contains filler words ("you know", "like", "well"), colloquial phrasing, personal anecdotes, or relaxed banter. (Typical of podcasts, casual discussions, vlogs).
2. `formal`: Structured, written, or academic speech. Grammatically precise, lacks filler words, uses professional terminology, or presents structured arguments. (Typical of presentations, formal lectures, business reports, documentaries).
3. `edgy`: Short, punchy, high-impact language. Very short sentences or fragments designed to grab attention. (Typical of TikToks, reels, ads, or high-energy marketing).

Respond with ONLY the category name (`casual`, `formal`, or `edgy`) as a single word in lowercase. Do not include formatting, punctuation, or any other explanation.

### TRANSCRIPT SAMPLE:
{sample_text}
"""
    try:
        # Use fallback=True to ensure robust cascading if Vertex/primary provider fails
        detected = client.generate_content(
            prompt,
            model_name=model_name,
            fallback=True,
            provider=provider,
            disable_thinking=True,
            request_timeout=120,
            max_retries=1,
        )
        detected = detected.strip().lower() if detected else "casual"
        if detected not in ["casual", "formal", "edgy"]:
            # Clean up if model added markdown or formatting
            for style in ["casual", "formal", "edgy"]:
                if style in detected:
                    detected = style
                    break
            else:
                detected = "casual"
        print(f"🎯 Auto-detected style: {detected.upper()}")
        return detected
    except Exception as e:
        print(f"⚠️ Style detection failed ({e}). Defaulting to CASUAL.")
        return "casual"

def _block_excerpt(blocks: List[Dict], start_pos: int, end_pos: int, max_chars: int = 160) -> str:
    """Build a short human-readable excerpt across inclusive block list slice [start_pos, end_pos]."""
    if not blocks or start_pos > end_pos:
        return ""
    texts = [
        " ".join(b.get("lines", [])).strip()
        for b in blocks[max(0, start_pos): min(len(blocks), end_pos + 1)]
    ]
    joined = " ".join(t for t in texts if t)
    if len(joined) <= max_chars:
        return joined
    head = joined[: max_chars // 2 - 2].rstrip()
    tail = joined[-(max_chars // 2 - 2):].lstrip()
    return f"{head} ... {tail}"


def _extract_json_array(raw: Optional[str]) -> List[Dict]:
    if not raw:
        return []
    m = re.search(r"\[.*\]", raw, re.DOTALL)
    if not m:
        return []
    parsed = json.loads(m.group(0))
    return parsed if isinstance(parsed, list) else []


def detect_ad_segments(blocks: List[Dict], client, model: str, provider=None) -> List[Dict]:
    """
    Scans the FULL transcript to locate advertising / promotional segments
    (intro sponsors, mid-roll ads, outro plugs). Unlike style detection,
    this needs the whole transcript because ads are continuous spans that
    can appear anywhere — sampling the head would miss mid-roll/outro ads.

    Returns a list of segments, each with block range + timecodes:
      {'start_block', 'end_block', 'start_time', 'end_time', 'type', 'reason', ...}
    Also mutates blocks in-place to set b['is_ad'] = True for ad blocks,
    so downstream steps (translation, slicing) can skip/handle them.
    """
    if not blocks:
        return []

    # Build an index-tagged transcript so the LLM can cite block numbers.
    lines = []
    for b in blocks:
        text = " ".join(b.get('lines', [])).strip()
        lines.append(f"[{b['index']}] {text}")
    transcript = "\n".join(lines)

    prompt = f"""Analyze the following subtitle transcript and identify any advertising or promotional segments.

Look for:
- "sponsor" — sponsor reads / brand integrations ("this video is sponsored by", "thanks to X for sponsoring")
- "midroll" — promotional content inserted in the middle, unrelated to the main content
- "outro" — end-of-video call-to-action, merchandise, Patreon/channel plugs
- "intro" — pre-roll promotions before the main content starts

Return ONLY a JSON array (no markdown fences, no explanation). Each element:
{{"start": <first block index>, "end": <last block index>, "type": "sponsor"|"midroll"|"outro"|"intro", "reason": "<short reason>"}}
If no ads are found, return [].

### TRANSCRIPT:
{transcript}
"""
    try:
        raw = client.generate_content(
            prompt,
            model_name=model,
            fallback=True,
            provider=provider,
            disable_thinking=True,
            request_timeout=120,
            max_retries=1,
        )
        segs_raw = _extract_json_array(raw)
        if not segs_raw:
            return []
    except Exception as e:
        print(f"⚠️ Ad detection failed ({e}). Skipping.")
        return []

    idx_map = {str(b['index']): b for b in blocks}
    pos_map = {str(b['index']): pos for pos, b in enumerate(blocks)}
    ad_segments: List[Dict] = []
    ad_block_ids = set()
    for seg in segs_raw:
        try:
            s = str(seg.get("start"))
            e = str(seg.get("end"))
            if s not in idx_map or e not in idx_map:
                continue
            sp = pos_map[s]
            ep = pos_map[e]
            if ep < sp:
                sp, ep = ep, sp
                s, e = e, s
            sb = blocks[sp]
            eb = blocks[ep]
            ad_segments.append({
                'kind': 'ad',
                'enabled': True,
                'detector': 'llm',
                'start_block': sb['index'],
                'end_block': eb['index'],
                'start_time': sb.get('start', 0),
                'end_time': eb.get('end', 0),
                'type': seg.get('type', 'unknown'),
                'reason': seg.get('reason', ''),
                'quote': _block_excerpt(blocks, sp, ep),
            })
            # Mark every block in the inclusive range
            for p_idx in range(sp, ep + 1):
                ad_block_ids.add(str(blocks[p_idx]['index']))
        except Exception:
            continue

    # Mutate blocks in-place so translation / slicing can consult b['is_ad']
    for b in blocks:
        if str(b['index']) in ad_block_ids:
            b['is_ad'] = True

    return ad_segments


def _build_sensitive_prompt(transcript: str, sensitivity: str = "strict") -> str:
    level = (sensitivity or "strict").lower()
    if level == "loose":
        scope = """仅标注明确触及硬性红线的内容（"hard_redline"）：
- 对中国国家领导人、执政党、政治体制、政权的直接批评、讽刺、影射或政权更迭言论；
- 台湾/香港/新疆/西藏/南海主权与分裂议题；
- 中国敏感政治历史事件、违禁组织或敏感人物；
- 明确的反华政治宣传、意识形态攻击或颠覆性表述。
不要标注普通的商业竞争、芯片技术对比、开源模型讨论或一般宏观经济评论。"""
    elif level == "balanced":
        scope = """请按中国大陆主流视频平台审核标准识别需删除片段，覆盖两类：
1. "hard_redline"：中国领导人/执政党/政治体制/政权评论或影射；台湾/香港/新疆/西藏/南海主权问题；敏感历史事件；意识形态攻击与敏感人物/组织；
2. "geopolitics_confrontation"：涉华军事威慑、台海或地区军事冲突推演、中美政治与制裁脱钩对抗言论；涉华审查/监控/人权指责（"policy_sensitive"）。
仅对比技术架构、开源生态、产品商业化而不涉及上述政治或军事对抗的段落可保留。"""
    else:
        scope = """请按中国大陆视频号 / B站 / 小红书【最严格合规标准（宁严勿漏）】审查并标出所有政治敏感或高风险争议片段，供人工复核勾选删除：
1. "hard_redline"（硬性红线）：
   - 中国领导人、执政党、政治体制、意识形态、政权稳定性相关评论、批评或影射；
   - 台湾、香港、新疆、西藏、南海主权或民族宗教敏感议题（哪怕只是顺带提及台海风险或把台湾视作独立实体）；
   - 敏感政治历史事件、违禁组织或政治敏感人物；
2. "geopolitics_confrontation"（地缘政治与军事对抗）：
   - 涉华军事威慑、国防军工针对中国部署、台海/太平洋军事冲突推演；
   - 中美政治制度对抗、意识形态阵营站队、涉华芯片制裁/出口管制中的政治定性或恶意攻击表述（纯技术/商业竞争客观分析若不涉政治对抗与站队攻击可不标，但只要夹带政治定性或威慑论述一律标出）；
3. "policy_sensitive"（涉华治理/舆论/人权指责）：
   - 涉华审查制度、言论自由、政府监控、人权或敏感国内社会政治事件指责。"""

    return f"""你是专注中国大陆视频平台（微信视频号、B站、小红书）内容合规的资深政审剪辑师。请逐句审查下列带有方括号编号 `[index]` 的字幕文本，精确找出需要剪除的政治敏感或高风险合规片段。

{scope}

【精确剪辑原则（极其重要）】：
- 政治敏感发言往往出现在正常访谈对话中，前后紧挨正常技术/商业讨论！
- `start` 必须精确指向进入该敏感话题/论证的第一句字幕编号，`end` 必须精确指向结束该敏感段落、即将切回安全话题的最后一句字幕编号；同一段连续敏感讨论请合并为一个起止区间，不要切碎成大量相邻小段，也不要把前后正常对话包进来。
- 返回简短中文 `reason` 说明触发合规风险的具体点（便于审片人一眼判断保留或删除）。

请仅返回纯 JSON 数组（不要 Markdown 代码块、不要多余解释），每个元素格式：
{{"start": <起始整数编号>, "end": <结束整数编号>, "subtype": "hard_redline"|"geopolitics_confrontation"|"policy_sensitive", "severity": "high"|"medium", "reason": "<简短中文风险说明>"}}
若本段完全安全合规，返回 []。

### TRANSCRIPT:
{transcript}
"""


def detect_sensitive_segments(
    blocks: List[Dict],
    client,
    model: str,
    provider=None,
    sensitivity: str = "strict",
) -> List[Dict]:
    """
    Scan subtitle blocks for politically sensitive / compliance-risk spans
    under Chinese platform standards (strict / balanced / loose).
    Handles long transcripts via chunking with block overlap and deduplicates overlaps.
    Mutates matched blocks in-place to set b['is_sensitive'] = True.
    """
    if not blocks:
        return []

    chunk_size = 350
    overlap = 20
    chunks: List[List[Dict]] = []
    if len(blocks) <= 380:
        chunks.append(blocks)
    else:
        step = max(1, chunk_size - overlap)
        for start_i in range(0, len(blocks), step):
            chunk = blocks[start_i: start_i + chunk_size]
            if chunk:
                chunks.append(chunk)
            if start_i + chunk_size >= len(blocks):
                break

    pos_map = {str(b['index']): pos for pos, b in enumerate(blocks)}
    raw_hits: List[Dict] = []

    for chunk in chunks:
        lines = []
        for b in chunk:
            text = " ".join(b.get("lines", [])).strip()
            lines.append(f"[{b['index']}] {text}")
        transcript = "\n".join(lines)
        prompt = _build_sensitive_prompt(transcript, sensitivity=sensitivity)
        try:
            raw = client.generate_content(
                prompt,
                model_name=model,
                fallback=True,
                provider=provider,
                disable_thinking=True,
                request_timeout=150,
                max_retries=1,
            )
            segs_raw = _extract_json_array(raw)
        except Exception as e:
            print(f"⚠️ Sensitive detection chunk failed ({e}). Continuing.")
            continue

        chunk_ids = {str(b['index']) for b in chunk}
        for seg in segs_raw:
            if not isinstance(seg, dict):
                continue
            s = str(seg.get("start"))
            e = str(seg.get("end"))
            if s not in chunk_ids or e not in chunk_ids:
                if s not in pos_map or e not in pos_map:
                    continue
            sp = pos_map[s]
            ep = pos_map[e]
            if ep < sp:
                sp, ep = ep, sp
            subtype = str(seg.get("subtype") or seg.get("type") or "hard_redline").strip()
            if subtype not in ("hard_redline", "geopolitics_confrontation", "policy_sensitive"):
                subtype = "hard_redline"
            severity = str(seg.get("severity") or "high").strip().lower()
            if severity not in ("high", "medium", "low"):
                severity = "high"
            raw_hits.append({
                "sp": sp,
                "ep": ep,
                "subtype": subtype,
                "severity": severity,
                "reason": str(seg.get("reason") or "涉政或合规风险").strip(),
            })

    if not raw_hits:
        return []

    # Merge overlapping hits across chunk overlaps (keep adjacent only if overlapping or gap <= 1 block).
    raw_hits.sort(key=lambda x: (x["sp"], x["ep"]))
    merged_hits: List[Dict] = []
    for hit in raw_hits:
        if merged_hits and hit["sp"] <= merged_hits[-1]["ep"] + 1:
            prev = merged_hits[-1]
            prev["ep"] = max(prev["ep"], hit["ep"])
            if hit["subtype"] == "hard_redline":
                prev["subtype"] = "hard_redline"
            if hit["severity"] == "high":
                prev["severity"] = "high"
            if hit["reason"] and hit["reason"] not in prev["reason"]:
                prev["reason"] = f"{prev['reason']}；{hit['reason']}"[:160]
        else:
            merged_hits.append(dict(hit))

    results: List[Dict] = []
    sens_block_ids = set()
    for hit in merged_hits:
        sp, ep = hit["sp"], hit["ep"]
        sb = blocks[sp]
        eb = blocks[ep]
        results.append({
            "kind": "political_sensitive",
            "enabled": True,
            "detector": "llm",
            "start_block": sb["index"],
            "end_block": eb["index"],
            "start_time": sb.get("start", 0),
            "end_time": eb.get("end", 0),
            "type": hit["subtype"],
            "subtype": hit["subtype"],
            "severity": hit["severity"],
            "reason": hit["reason"],
            "quote": _block_excerpt(blocks, sp, ep),
        })
        for p_idx in range(sp, ep + 1):
            sens_block_ids.add(str(blocks[p_idx]["index"]))

    for b in blocks:
        if str(b["index"]) in sens_block_ids:
            b["is_sensitive"] = True

    return results


def detect_content_cut_segments(
    blocks: List[Dict],
    client,
    model: str,
    provider=None,
    *,
    detect_ads: bool = True,
    detect_sensitive: bool = False,
    sensitivity: str = "strict",
) -> List[Dict]:
    """Unified detector combining ad segments and optional political-sensitive segments."""
    combined: List[Dict] = []
    if detect_ads:
        for seg in detect_ad_segments(blocks, client, model=model, provider=provider):
            seg.setdefault("kind", "ad")
            seg.setdefault("enabled", True)
            seg.setdefault("detector", "llm")
            combined.append(seg)
    if detect_sensitive:
        for seg in detect_sensitive_segments(
            blocks, client, model=model, provider=provider, sensitivity=sensitivity
        ):
            combined.append(seg)

    combined.sort(key=lambda x: (float(x.get("start_time", 0)), float(x.get("end_time", 0))))
    for idx, seg in enumerate(combined, 1):
        seg["id"] = f"cut_{idx:02d}"
    return combined


def smart_translate_chunk(chunk_blocks: List[Dict], style: str = "casual", model_name: str = "glm-5.3") -> List[Dict]:
    """
    Translates a chunk of subtitle blocks using context-aware prompting.
    """
    # Construct the Prompt
    input_text = ""
    for i, block in enumerate(chunk_blocks):
        # We simplify the input to line format: [ID] Text
        text = " ".join(block['lines']).replace("\n", " ")

        # Apply terminology scrubbing to fix ASR errors (claw -> OpenClaw) before LLM sees it
        scrubbed_text = humanize_text(text, is_source=True)
        if not scrubbed_text.strip() and text.strip():
            # Fallback if scrubbing accidentally wiped everything
            scrubbed_text = text.strip()

        input_text += f"[{block['index']}] {scrubbed_text}\n"

    prompt = f"""
You are an expert subtitle translator and editor.
Translate the following subtitles into Simplified Chinese.
The source language may be English, Japanese, Korean, or a mix of them.

### STEP 1: VERBALIZATION (Tone & Persona)
{VERBALIZER_RULES}
TARGET STYLE: {style}
- "Casual": Natural, spoken Chinese. Use "其实", "也就是说".
- "Tech": Accurate terminology. "Code" -> "代码", "Agent" -> "智能体".
- "Edgy": Short, punchy, impactful.

### STEP 2: HUMANIZATION (De-AI)
{HUMANIZER_RULES}
- NO "translationese".
- NO "此外", "意味着", "不可或缺".
- NO long dashes "——".
- Vary sentence length.

### CORE REQUIREMENTS:
1. **Timing & Rhythm (Highest Priority)**: Maintain strict alignment with the time-axis. The Chinese text should match the rhythm of the English speech.
2. **Context-Driven Meaning**: Use the 'Context Lines' to understand the full sentence, but only translate the specific 'Target Line'.
3. **Synchronization Constraint (CRITICAL)**: Do not significantly restructure sentences across time boundaries. Ensure the meaning of each segment is self-contained enough to be understood at that specific moment. NEVER merge the content of consecutive blocks or skip block IDs in your output. Every input ID in `[ID]` format MUST have its exact corresponding translated line in the output. If a sentence spans across block boundaries (e.g., block N ends with a conjunction and block N+1 starts a clause), translate the fragments strictly into their corresponding blocks to prevent timeline shifts.
4. **Glossary Consistency**: Strictly follow the terms provided in the 'ARTICLE ANALYSIS'.
    - NOTE: Pre-translated terms like "前线部署工程师" (person) and "前线部署模式" (concept) may already appear in the input. When "前线部署模式" is used in a verbal/active context (e.g. "doing 前线部署模式 for X"), naturally adjust to "前线部署" for fluent Chinese.

INPUT BLOCK:
{input_text}

OUTPUT FORMAT:
[ID] Translated Text
...
"""

    try:
        translated_text = client.generate_content(prompt, model_name=model_name)
        if not translated_text:
            return chunk_blocks

        # Parse the Output
        translated_map = {}
        for line in translated_text.split('\n'):
            match = re.match(r'\[(\d+)\]\s*(.*)', line.strip())
            if match:
                idx = match.group(1)
                content = match.group(2).strip()
                if content:  # guard: reject empty translations
                    translated_map[idx] = content

        # Apply translations back to blocks
        translated_blocks = []
        for block in chunk_blocks:
            new_block = block.copy()
            idx = str(block['index']) # Ensure string comparison
            if idx in translated_map:
                new_block['lines'] = [translated_map[idx]]
            else:
                # Fallback: keep original if translation missing (better than empty)
                print(f"Warning: Missing translation for block {idx}")
                new_block['lines'] = block['lines']
            translated_blocks.append(new_block)

        return translated_blocks

    except Exception as e:
        print(f"Error translating chunk: {e}")
        return chunk_blocks # Return original on failure


STYLE_GUIDE_PATH = os.path.join(TOOLS_DIR, "common", "HARD_CONSTRAINTS.md")

def _rule_id(description: str, pattern: str, used: set) -> str:
    """Derive a stable, readable id from a rule table's Description cell.

    The trace and the rules lint both need to name a rule, and a bare
    (pattern, replacement) pair is unreadable in a log and shifts position
    whenever a row is added above it.
    """
    def slug(value: str) -> str:
        return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", (value or "").strip().lower()).strip("_")

    base = slug(description) or slug(pattern)[:40] or "rule"
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def load_regex_rules(filepath):
    """
    Loads regex rules from HARD_CONSTRAINTS.md and auto-classifies each rule:
    - "asr": Section 1 rules whose replacement contains NO CJK (English→English ASR correction).
             Safe for pre-LLM source text scrubbing.
    - "term": Section 1 rules whose replacement CONTAINS CJK (English→Chinese terminology).
              Post-LLM only — must never touch source text before LLM sees it.
    - "cleanup": Sections 2+ (text cleanup, compliance). Post-LLM only.

    Rows inside <!-- ... --> blocks are skipped. Retired rules are parked in such
    blocks, and parsing them anyway loaded duplicates whose replacements
    conflicted with the live row for the same pattern.

    Table header and separator rows are skipped too, so column names such as
    "Replacement" and "Notes" never become a substitution rule.

    Each rule is returned as ``(pattern, replacement, rule_type, rule_id)``.
    """
    rules = []
    used_ids = set()
    if os.path.exists(filepath):
        is_section1 = True  # Section 1 = Terminology/Glossary
        with open(filepath, 'r', encoding='utf-8') as f:
            for line in rule_table_lines(f.read()):
                line = line.strip()
                if "## 2. Text Cleanup" in line:
                    is_section1 = False
                if line.startswith("|") and not line.startswith("| Rule") and not line.startswith("| description") and not line.startswith("|---"):
                    # Split by pipe but IGNORE escaped pipes \|
                    parts = [p.strip() for p in re.split(r'(?<!\\)\|', line)]
                    # Remove empty parts from start/end
                    if parts[0] == "": parts.pop(0)
                    if parts and parts[-1] == "": parts.pop()

                    if len(parts) >= 2:
                        pattern = parts[1].strip('`').replace(r'\|', '|') # Unescape pipe for regex engine
                        replacement = parts[2].strip('`').replace(r'\|', '|') if len(parts) > 2 else ""
                        if is_section1:
                            has_cjk = bool(re.search(r'[\u4e00-\u9fff]', replacement))
                            rule_type = "term" if has_cjk else "asr"
                        else:
                            rule_type = "cleanup"
                        rule_id = _rule_id(parts[0].strip('` '), pattern, used_ids)
                        rules.append((pattern, replacement, rule_type, rule_id))
    return rules

REGEX_RULES = load_regex_rules(STYLE_GUIDE_PATH)

PREBUILT_GLOSSARY_PATH = os.path.join(TOOLS_DIR, "common", "glossary_prebuilt.md")


def load_prebuilt_glossary(filepath: str = PREBUILT_GLOSSARY_PATH) -> str:
    """Load the always-applied glossary that used to be an inline string literal.

    The leading newline reproduces the original literal byte for byte, so the
    prompt the model receives is unchanged. A missing file degrades to an empty
    glossary rather than failing the run.
    """
    try:
        with open(filepath, "r", encoding="utf-8") as handle:
            content = handle.read()
    except OSError:
        print(f"Warning: pre-built glossary not found at {filepath}", file=sys.stderr)
        return ""
    marker = "-->\n\n"
    if content.startswith("<!--") and marker in content:
        content = content.split(marker, 1)[1]
    return ("\n" + content) if content else ""


PREBUILT_GLOSSARY = load_prebuilt_glossary()


def load_protected_annotations() -> Tuple[List[str], Optional[re.Pattern]]:
    """Bracketed glossary terms that the cleanup stage must not delete.

    ``terms.yml`` asks for ``技能 (Skills)`` while ``Remove Parentheses (En)``
    strips any English-only bracket, so the two stores contradicted each other on
    every video. Masking the annotations the glossaries actually ask for keeps
    the bracket rule working on stage directions and translator asides.
    """
    if rules_lib is None:
        return [], None
    try:
        annotations = rules_lib.protected_annotations()
    except Exception:
        return [], None
    if not annotations:
        return [], None
    return annotations, re.compile(
        "|".join(re.escape(a) for a in annotations)
    )


PROTECTED_ANNOTATIONS, PROTECTED_ANNOTATION_RE = load_protected_annotations()

def humanize_text(text: str, is_source: bool = False, trace: Optional[List[str]] = None) -> str:
    """
    Applies configured Regex rules and basic Humanizer cleanup.

    is_source=True:  Pre-LLM ASR correction ONLY (English→English, no CJK injected).
                     This ensures the LLM always receives clean English source text.
    is_source=False: Post-LLM full pipeline (ASR + terminology translation + cleanup).

    trace: optional list that receives the rule_id of every rule that actually
    changed the text, in application order. Pass None for the old behaviour.
    """
    original_text = text

    # Mask bracketed glossary terms before the cleanup rules run, so a rule
    # meant for stage directions cannot delete an annotation the glossary asked
    # for. Post-LLM only: the pre-LLM pass runs ASR fixes, which do not touch
    # brackets, and keeping it byte-identical is worth more than uniformity.
    masked: List[str] = []
    if not is_source and PROTECTED_ANNOTATION_RE is not None:
        def _mask(match, _sink=masked):
            _sink.append(match.group(0))
            return f"\x00A{len(_sink) - 1}\x00"
        text = PROTECTED_ANNOTATION_RE.sub(_mask, text)

    def _unmask(value: str) -> str:
        for position, annotation in enumerate(masked):
            value = value.replace(f"\x00A{position}\x00", annotation)
        return value

    # 0. Apply Regex Rules from STYLE_GUIDE.md
    for pattern, replacement, rule_type, rule_id in REGEX_RULES:
        if is_source and rule_type != "asr":
            continue  # Pre-LLM: only English→English ASR correction
        try:
            rewritten = re.sub(pattern, replacement, text)
        except Exception:
            continue
        if rewritten != text:
            text = rewritten
            if trace is not None:
                trace.append(rule_id)

    if is_source:
        # Safety guard: ASR correction must never introduce CJK into source text.
        # If this triggers, an ASR-classified rule has a CJK replacement — fix the rule.
        if re.search(r'[\u4e00-\u9fff]', text):
            print(f"⚠️  WARNING: humanize_text(is_source=True) introduced CJK: {text[:80]}", file=sys.stderr)
        return text.strip()

    # 1. Remove common AI connectors (Hardcoded fallbacks)
    text = text.replace("此外，", "另外，")
    text = text.replace("总而言之，", "简单说，")
    text = text.replace("不可或缺", "很重要")
    text = text.replace("意味着", "说明")

    # 2. Fix punctuation
    text = text.replace(",", "，").replace("?", "？").replace("!", "！")

    # 3. Trim extra spaces
    text = re.sub(r'\s+', ' ', text).strip()

    # A cleanup rule must never turn a Chinese translation into an English-only
    # proper noun. If that happens, keep the pre-cleanup translation instead.
    if re.search(r'[\u4e00-\u9fff]', original_text) and not re.search(r'[\u4e00-\u9fff]', text):
        return _unmask(original_text).strip()

    return _unmask(text)


def is_untranslated(block: Dict) -> bool:
    """
    Returns True if a block has not been successfully translated.
    Detects: empty lines, known marker tags, predominantly English text, and
    untranslated Japanese/Korean text. Blocks containing Chinese characters are
    considered translated unless another source script dominates the line.
    """
    text = " ".join(block.get('lines', [])).strip()
    if not text:
        return True
    if srt_utils.is_non_speech_marker(text):
        return False
    markers = ['[UNTRANSLATED]', '[TRANSLATION_FAILED]']
    if any(m in text for m in markers):
        return True
    # Japanese kana detection: hiragana + katakana are uniquely Japanese.
    # If present, the block is untranslated Japanese, not Chinese.
    if re.search(r'[\u3040-\u30ff\u31f0-\u31ff]', text):
        return True
    korean_chars = len(re.findall(r'[\uac00-\ud7af]', text))
    if re.search(r'[\u4e00-\u9fff]', text):
        chinese_chars = len(re.findall(r'[\u4e00-\u9fff]', text))
        ordinary_text = _strip_spelled_out_url(_URL_OR_DOMAIN_RE.sub(" ", text))
        english_words = len(re.findall(r'[a-zA-Z]+', ordinary_text))
        english_tokens = re.findall(r"\b[A-Za-z][A-Za-z0-9'-]*\b", ordinary_text)
        # A translated list of products can legitimately contain many English
        # proper nouns/acronyms. Those letters must not make the whole block
        # look untranslated, while ordinary English words remain a failure.
        non_proper_english = [
            token for token in english_tokens
            if not (token.isupper() or token[0].isupper())
        ]
        # Korean source text can survive without kana or ASCII. Treat it as
        # untranslated when Hangul outnumbers Chinese (a Chinese translation may
        # legitimately retain a short Korean proper noun).
        if korean_chars and korean_chars > chinese_chars:
            return True
        # Credit lines can retain several English names plus one mixed-case
        # brand such as iHeart. Once the Chinese body is substantial, that is
        # a translation, not an untranslated source block.
        if chinese_chars >= 8 and len(non_proper_english) <= 1:
            return False
        # Partially translated: mostly English with a few Chinese chars
        # (typically from terminology pre-replacement that injected Chinese).
        # Check both absolute count AND ratio: if English words outnumber CJK
        # chars, or if English is >60% of the text, it's likely untranslated.
        if (
            english_words >= 3
            and not (not non_proper_english and chinese_chars >= 2)
            and (
                chinese_chars < english_words
                or english_chars_ratio_excluding_urls(text) > 0.6
            )
        ):
            return True
        return False
    alpha = [c for c in text if c.isalpha()]
    if not alpha:
        return False
    if korean_chars:
        return True
    ascii_ratio = sum(1 for c in alpha if ord(c) < 128) / len(alpha)
    # Lowered from 8 to 2 alpha chars to catch short untranslated fragments
    # (e.g. "Yeah.", "OK.", "So.") that were previously slipping through.
    return ascii_ratio > 0.7 and len(alpha) >= 2


def english_chars_ratio(text: str) -> float:
    """Returns the ratio of ASCII alpha chars to total alpha chars."""
    alpha = [c for c in text if c.isalpha()]
    if not alpha:
        return 0.0
    return sum(1 for c in alpha if ord(c) < 128) / len(alpha)


_URL_OR_DOMAIN_RE = re.compile(
    r"\b(?:https?://|www\.)?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
    r"(?:/[^\s，。；）)]*)?",
    re.IGNORECASE,
)


# Ad reads dictate a URL letter by letter ("D-E-E-L dot com slash sorcery").
# A faithful Chinese translation has to keep those Latin letters, so neither
# the spelled-out letters nor the dictation words are evidence that the block
# was left untranslated.
_SPELLED_OUT_LETTERS_RE = re.compile(r"\b[A-Za-z](?:[\s\-]+[A-Za-z]\b)+")
_URL_DICTATION_RE = re.compile(
    r"\b(?:dot|slash|colon|https?|www|com|net|org|io|dotcom)\b",
    re.IGNORECASE,
)


def _strip_spelled_out_url(text: str) -> str:
    """Removes dictated URL fragments so they do not count as English prose."""
    return _URL_DICTATION_RE.sub(" ", _SPELLED_OUT_LETTERS_RE.sub(" ", text))


def english_chars_ratio_excluding_urls(text: str) -> float:
    """Measure ordinary English without counting URLs or domain names."""
    return english_chars_ratio(
        _strip_spelled_out_url(_URL_OR_DOMAIN_RE.sub(" ", text))
    )


def parse_translated_lines(result_text: str) -> Dict[str, str]:
    """Parse an LLM response into an ID-to-translation map."""
    translations: Dict[str, str] = {}
    if not result_text:
        return translations
    for raw_line in result_text.splitlines():
        match = re.match(r'\[(\d+)\]\s*(.*)', raw_line.strip())
        if not match:
            continue
        content = match.group(2).strip()
        if content:
            translations[match.group(1)] = content
    return translations


def apply_translated_lines(blocks: List[Dict], translations: Dict[str, str]) -> List[Dict]:
    """Apply parsed translations while preserving unmatched source blocks."""
    output: List[Dict] = []
    for block in blocks:
        new_block = block.copy()
        idx = str(block['index'])
        if idx in translations:
            new_block['lines'] = [translations[idx]]
        output.append(new_block)
    return output


def merge_processed_blocks(base_blocks: List[Dict], processed_blocks: List[Dict]) -> List[Dict]:
    """Merge translated blocks back by ID without dropping cached blocks."""
    processed_by_id = {
        str(block['index']): block for block in processed_blocks
    }
    return [
        processed_by_id.get(str(block['index']), block)
        for block in base_blocks
    ]


def translate_blocks(blocks: List[Dict], client, model: str, style: str,
                     verbalizer_snippet: str, humanizer_snippet: str,
                     knowledge_snippet: str, trans_mode_snippet: str = "",
                     provider=None, progress_callback=None,
                     context_lines: Optional[Dict[str, Dict[str, str]]] = None,
                     request_timeout: Optional[int] = None,
                     max_retries: Optional[int] = None,
                     batch_timeout: Optional[float] = None,
                     fallback: bool = False) -> List[Dict]:
    """
    Translates a list of blocks (may be any size) using generate_batch.
    Returns the blocks with translations applied. Does NOT apply humanize_text.
    Original text is kept as fallback for any block whose translation is missing/empty.
    """
    BATCH = 20
    total = len(blocks)
    tasks = []

    for i in range(0, total, BATCH):
        chunk = blocks[i:i + BATCH]
        input_text = ""
        for block in chunk:
            text = " ".join(block['lines']).replace("\n", " ").strip()
            # Apply terminology scrubbing to fix ASR errors (claw -> OpenClaw) before LLM sees it
            scrubbed_text = humanize_text(text, is_source=True)
            if not scrubbed_text.strip() and text.strip():
                scrubbed_text = text
            input_text += f"[{block['index']}] {scrubbed_text}\n"

        context_text = ""
        if context_lines:
            context_text += "\n### SURROUNDING SOURCE CONTEXT (context only, DO NOT translate)\n"
            for block in chunk:
                idx = str(block['index'])
                context = context_lines.get(idx)
                if not context:
                    continue
                before = context.get('prev', '')
                after = context.get('next', '')
                if before:
                    context_text += f"- Before [{idx}]: {before}\n"
                if after:
                    context_text += f"- After [{idx}]: {after}\n"

        prompt = f"""You are an expert subtitle translator and editor.
Translate the following subtitles into Simplified Chinese.
The source language may be English, Japanese, Korean, or a mix of them.

### STEP 1: VERBALIZATION (Tone & Persona)
{verbalizer_snippet}...
TARGET STYLE: {style}

{SPOKEN_FILLER_CONSTRAINTS}
{PARTICLE_BUDGET_CONSTRAINTS}

### STEP 2: DOMAIN KNOWLEDGE & ASR CORRECTION
{knowledge_snippet}

### STEP 3: HUMANIZATION (De-AI)
{humanizer_snippet}...
{trans_mode_snippet}

{ALIGNMENT_CONSTRAINTS}

### STEP 4: CONTEXT AWARENESS
INPUT BLOCK:
{input_text}
{context_text}

OUTPUT FORMAT (STRICT — one line per segment, no extra text):
[ID] Translated Text
...
"""
        tasks.append({'index': i // BATCH, 'chunk': chunk, 'prompt': prompt})

    results = client.generate_batch(
        tasks,
        model,
        fallback=fallback,
        provider=provider,
        progress_callback=progress_callback,
        request_timeout=request_timeout,
        max_retries=max_retries,
        batch_timeout=batch_timeout,
    )
    results.sort(key=lambda x: x['index'])

    # Build a map of all translations
    translated_map = {}
    for res in results:
        translated_map.update(parse_translated_lines(res.get('result')))

    return apply_translated_lines(blocks, translated_map)


def postprocess_retry_loop(final_blocks: List[Dict], client, model: str, style: str,
                            verbalizer_snippet: str, humanizer_snippet: str,
                            knowledge_snippet: str, trans_mode_snippet: str = "",
                            max_iterations: int = 5, provider=None,
                            progress_start: float = 96.0,
                            progress_end: float = 97.0,
                            source_lines: Optional[Dict[str, str]] = None,
                            deadline_seconds: Optional[float] = None) -> List[Dict]:
    """
    Iteratively re-translates any untranslated/empty blocks until all are done
    (or max_iterations is reached). Returns final_blocks with all translations filled.
    Does NOT apply humanize_text — that is done in a single pass after this function.
    """
    if deadline_seconds is None:
        env_deadline = os.environ.get("LLM_POSTPROCESS_TIMEOUT")
        if env_deadline:
            try:
                deadline_seconds = float(env_deadline)
            except ValueError:
                print(f"⚠️ Invalid LLM_POSTPROCESS_TIMEOUT value: {env_deadline}")
    initial_untranslated = sum(1 for block in final_blocks if is_untranslated(block))
    if deadline_seconds is None:
        # A fixed ten-minute cap is too small for a cached run that still has
        # dozens of missing blocks. Scale by the 20-block retry batches, while
        # the no-progress check below prevents an empty wait from consuming it.
        retry_batches = math.ceil(max(1, initial_untranslated) / 20)
        deadline_seconds = max(600.0, retry_batches * 300.0)

    deadline = time.monotonic() + max(0.0, deadline_seconds)
    last_reported_progress = progress_start
    still_missed: List[int] = []

    def report_progress(value: float, detail: str) -> None:
        nonlocal last_reported_progress
        clamped = min(progress_end, max(progress_start, value))
        if clamped < last_reported_progress:
            return
        last_reported_progress = clamped
        print(f"Progress: {clamped:.1f}% ({detail})", flush=True)

    for iteration in range(1, max_iterations + 1):
        missed_positions = [i for i, b in enumerate(final_blocks) if is_untranslated(b)]
        if not missed_positions:
            print(f"✅ Post-processing complete after {iteration - 1} extra pass(es). All segments translated.")
            report_progress(progress_end, "Post-processing complete")
            break

        remaining_seconds = deadline - time.monotonic()
        if remaining_seconds <= 0:
            print("⏰ Post-processing deadline reached before another retry pass.")
            report_progress(progress_end, "Post-processing deadline reached")
            still_missed = missed_positions
            break

        print(f"🔄 Post-processing pass {iteration}/{max_iterations}: "
              f"{len(missed_positions)} untranslated segment(s) detected. Re-translating...")

        missed_blocks = [final_blocks[i] for i in missed_positions]
        missed_before = len(missed_positions)
        retry_context = _build_retry_context_map(final_blocks, source_lines, missed_positions)

        def report_batch_progress(done: int, batch_total: int) -> None:
            pass_fraction = done / batch_total if batch_total else 1.0
            attempted_fraction = (
                (iteration - 1 + pass_fraction) / max_iterations
            )
            report_progress(
                progress_start + attempted_fraction * (progress_end - progress_start),
                f"Post-processing: pass {iteration}/{max_iterations}, "
                f"{done}/{batch_total} batches in this pass, {missed_before} segment(s) being retried",
            )

        retranslated = translate_blocks(
            missed_blocks, client, model, style,
            verbalizer_snippet, humanizer_snippet, knowledge_snippet, trans_mode_snippet,
            provider=provider,
            progress_callback=report_batch_progress,
            context_lines=retry_context,
            request_timeout=max(1, min(180, int(remaining_seconds))),
            max_retries=1,
            batch_timeout=remaining_seconds,
            fallback=True,
        )

        # Re-insert results at original positions
        for pos, new_block in zip(missed_positions, retranslated):
            final_blocks[pos] = new_block

        # Report remaining
        still_missed = [i for i, b in enumerate(final_blocks) if is_untranslated(b)]
        resolved = len(missed_positions) - len(still_missed)
        print(f"   ✔ Resolved: {resolved} | Still untranslated: {len(still_missed)}")
        resolution_fraction = (
            (initial_untranslated - len(still_missed)) / initial_untranslated
            if initial_untranslated else 1.0
        )
        attempted_fraction = iteration / max_iterations
        progress_fraction = max(resolution_fraction, attempted_fraction)
        report_progress(
            progress_start + progress_fraction * (progress_end - progress_start),
            f"Post-processing: pass {iteration}/{max_iterations} complete, "
            f"{len(still_missed)} segment(s) left",
        )

        if resolved == 0:
            print("⚠️ No segments were resolved in this pass. Stopping repeated batch retries.")
            report_progress(progress_end, "Post-processing made no progress")
            break

    still_missed = [i for i, b in enumerate(final_blocks) if is_untranslated(b)]
    if still_missed:
        # Final naked-prompt fallback: the batch prompt (with large
        # verbalizer/humanizer rule blocks) sometimes makes the LLM return
        # malformed [ID] lines for tricky fragments (e.g. a bare list of
        # proper nouns). Keep it inside the same wall-clock deadline so a bad
        # network path cannot turn this loop into a multi-hour wait.
        print("🔄 Naked-prompt fallback for remaining stuck block(s)...")
        for pos in still_missed:
            remaining_seconds = deadline - time.monotonic()
            if remaining_seconds <= 0:
                print("⏰ Post-processing deadline reached; stopping naked-prompt fallback.")
                report_progress(progress_end, "Post-processing deadline reached")
                break

            blk = final_blocks[pos]
            idx = str(blk['index'])
            src = " ".join(blk.get('lines', [])).replace("\n", " ").strip()
            if not src:
                continue
            context_str = _target_context_string(source_lines or {}, final_blocks, pos)
            naked = (f"Translate this ONE subtitle fragment into Simplified Chinese. "
                     f"Keep only brands/acronyms normally retained in Chinese; translate proper nouns with established Chinese names. "
                     f"The Chinese must form a readable fragment, not only a list of English names. "
                     f"Render spoken fillers by function, not word-for-word: \"you know\" becomes "
                     f"对吧/是吧/嗯... or is omitted, almost never 你知道. "
                     f"Use adjacent blocks only to resolve references. "
                     f"Reply with ONLY one line in this exact format: [{idx}] <translation>\n\n"
                     f"{context_str}"
                     f"[{idx}] {src}\n")
            try:
                out = client.generate_content(
                    naked,
                    model_name=model,
                    provider=provider,
                    request_timeout=max(1, min(120, int(remaining_seconds))),
                    max_retries=1,
                    fallback=True,
                )
                if out:
                    m = re.search(r'\[%s\]\s*(.+)' % re.escape(idx), out)
                    if m:
                        cn = m.group(1).strip()
                        if cn and not is_untranslated({"lines": [cn]}):
                            final_blocks[pos]['lines'] = [cn]
                            print(f"   ✔ block {idx}: naked fallback succeeded")
                            continue
                print(f"   ✗ block {idx}: naked fallback failed, keeping original")
            except Exception as e:
                print(f"   ✗ block {idx}: naked fallback error {e}")

    return final_blocks

def _en_distinctive_tokens(text: str) -> set:
    """Extract proper-noun/acronym tokens (kept as-is in CN) for alignment checks."""
    # All-caps acronyms len>=2 (CTOL, eVTOL, AI, US) and Capitalized words len>=3.
    toks = set(re.findall(r"\b[A-Z]{2,}[0-9A-Za-z]*\b", text))
    toks |= set(re.findall(r"\b[A-Z][A-Za-z0-9]{2,}\b", text))
    return {t.lower() for t in toks}


def scan_source_terminology(blocks: List[Dict], client, model: str, provider=None,
                            settled: Optional[List[str]] = None) -> str:
    """
    Scans source subtitle text for domain-specific key phrases and asks the LLM
    to produce a glossary of preferred translations. This catches terms like
    "Primacy of Winning" or "Forward Deployed Engineer" that need specific
    translations rather than literal renderings.

    ``settled`` carries the terms the curated glossaries already fixed, as
    "term: rendering" lines. Without it the scan re-derives them from the source
    text alone and regularly disagrees: on a real Palantir transcript it returned
    "Shyam -> 沙姆" and "Karp -> 卡普" while terms.yml asks for the English forms,
    and both blocks reached the same prompt.
    """
    # Collect all source text, after the pre-LLM ASR fixes. The chunk workers
    # scrub each block before translating, but `blocks` still holds the raw
    # transcript here, so scanning it unscrubbed proposes glossary entries for
    # ASR errors: a run produced "Cloud Code -> Cloud Code" and stored it in the
    # term memory alongside real terms.
    all_text = " ".join(
        humanize_text(" ".join(b['lines']), is_source=True) for b in blocks
    )
    # Extract capitalized runs. Single-word entities are included only when
    # repeated, which avoids turning every sentence-initial word into a term.
    candidates = re.findall(
        r'\b[A-Z][A-Za-z0-9]*(?:\s+[A-Z][A-Za-z0-9]*){0,4}\b', all_text
    )
    from collections import Counter
    counts = Counter(candidates)
    ordinary_sentence_words = {
        "I", "You", "It", "The", "And", "So", "But", "That", "What",
        "Right", "Okay", "Yeah", "Oh", "Well", "Like", "Now", "Then",
        "When", "Where", "How", "Why", "This", "They", "We", "He", "She",
        "If", "Because", "Maybe", "Actually", "Basically", "Literally",
    }
    top_phrases = [
        phrase
        for phrase, count in counts.most_common(80)
        if (len(phrase.split()) > 1 or count >= 2)
        and not all(word in ordinary_sentence_words for word in phrase.split())
    ][:30]
    if not top_phrases:
        return ""

    phrases_str = "\n".join(f"{i+1}. {p}" for i, p in enumerate(top_phrases))
    settled_section = ""
    if settled:
        settled_section = (
            "Already-settled terms. These renderings are fixed by the curated\n"
            "glossaries and are injected into the translation prompt separately.\n"
            "Do not propose a different rendering for any of them, and do not\n"
            "repeat them in your output:\n"
            + "\n".join(f"- {line}" for line in settled)
            + "\n"
        )
    prompt = f"""You are preparing a terminology glossary for a video subtitle translation.
Below are key phrases extracted from the source text. For each phrase, provide the
preferred Simplified Chinese translation.

Proper-noun policy:
- If a person, institution, place, or publication has a widely established Chinese
  translation, use it (for example, Mike Tyson -> 迈克·泰森, Andrew Yang -> 安德鲁·杨,
  Standard Chartered -> 渣打, HSBC -> 汇丰, Silicon Valley -> 硅谷).
- Institution names containing Library, Foundation, Institute, University, College,
  Museum, Court, or Congress must be translated as complete institution names
  (for example, Reagan Library -> 里根图书馆, Reagan Foundation -> 里根基金会).
- If the entity is normally kept in English in Chinese business/tech subtitles, keep it
  in English (for example, Palantir, Figma, Balyasny, Pop Cat, Booking.com).
- If the phrase looks like an ASR error, output the most plausible corrected entity
  only when context and pronunciation both support it; otherwise keep the source form.
- For conceptual phrases, provide a concise, natural Chinese translation that fits a
  subtitle context (short, punchy). Use domain-idiomatic collocations such as
  "Layer 1 crypto currency" -> "Layer 1 公链", not "一条 Layer 1 加密货币".

Phrases:
{phrases_str}

Exclude ordinary sentence-initial words. For entities, use the general Chinese
viewer as the familiarity baseline, not a Silicon Valley or finance insider.

{settled_section}
Output format (one per line):
Phrase -> Translation
"""

    try:
        result = client.generate_content(
            prompt,
            model_name=model,
            fallback=True,
            provider=provider,
            disable_thinking=True,
            request_timeout=120,
            max_retries=1,
        )
        if not result:
            return ""
        glossary_lines = []
        for line in result.strip().split('\n'):
            if '->' in line:
                parts = line.split('->', 1)
                en_term = parts[0].strip()
                cn_term = parts[1].strip()
                if cn_term and en_term:
                    glossary_lines.append(f"- {en_term}: {cn_term}")
        if glossary_lines:
            glossary_str = "\n### DYNAMIC GLOSSARY (from source text analysis)\n" + "\n".join(glossary_lines)
            print(f"📖 Built dynamic glossary with {len(glossary_lines)} terms.")
            return glossary_str
    except Exception as e:
        print(f"⚠️ Terminology scan failed: {e}")
    return ""


# --- On-screen glossary notes ---
# Levels trade coverage against clutter: how many source blocks one LLM window
# covers, the hard cap on notes per video, and the minimum on-screen gap (in
# seconds) between two consecutive notes.
NOTES_BUDGETS = {
    "minimal": {"window": 90, "max_notes": 10, "min_gap": 240.0},
    "standard": {"window": 60, "max_notes": 30, "min_gap": 100.0},
    "rich": {"window": 40, "max_notes": 50, "min_gap": 45.0},
}
NOTES_MIN_DISPLAY = 2.5
NOTES_MAX_NOTE_CHARS = 34


def _build_notes_prompt(
    transcript: str,
    level: str,
    translated_lines: Optional[Dict[str, str]] = None,
    video_context: str = "",
    glossary: str = "",
) -> str:
    density = {
        "minimal": "只注释真正生僻、不解释观众会看不懂的词",
        "standard": "注释大多数观众不熟悉的词",
        "rich": "尽量多注释，包括略有门槛的词",
    }.get(level, "注释大多数观众不熟悉的词")
    context_section = ""
    if video_context:
        context_section = f"""
### 全片主题（用于判断观众已知信息）
{video_context}
"""
    glossary_section = ""
    if glossary:
        glossary_section = f"""
### 术语表（注释措辞必须与之一致）
{glossary}
"""

    return f"""你是字幕术语注释编辑。下面每行包含源文和当前译文，格式为
[块编号] EN || CN。你的任务是判断哪些内容必须另加屏幕注释。

{context_section}
{glossary_section}
找出中文观众大概率不认识、且译文没有解释清楚的内容，包括：
- 国外专有名词：人名、机构、产品、地名、奖项、法案等，译名不常见或首次出现的；
- 复杂或生僻的专业概念、行业黑话、缩写；
- 化用、引用或戏仿了知名作品台词、历史事件、公共人物名言的说法，以及双关、
  政治梗、只有本地观众懂的笑点。这类内容通常是一个短语而不是单个词，字面读起来
  完全通顺，但中文观众看不出它在套用某个出处，话里的分量或笑点就丢了。例如
  "one company to rule them all" 化用《魔戒》的 "One Ring to rule them all"，
  应注释点明出处；这类一律用 kind="reference"。只在确有把握认出出处时才标注，
  认不出就不要凭猜测附会；
- 译文只给出名称但缺少背景，导致观众无法理解因果或笑点的内容。
- 译文中保留的陌生缩写、项目代号或机构简称；如果观众无法从上下文推断
  它是什么，应注释（AI、CEO、CFO 这类常识缩写除外）。

不要注释：
- 全片主题里已经反复出现、观众显然已知的核心对象（例如视频主题公司的名字）；
- 常识词汇（如 AI、Google、总统、美元）；
- 疑似 ASR 转写错误、发音不确定或拼写不确定的词；
- 译文已经给出直白中文、照着字幕读一遍就懂的词。这一条优先于上面所有"要注释"
  的情形：判断标准不是这个词是否专业，而是观众读完这行中文字幕之后是否还缺背景，
  不缺就不注释。例如 intel and defense 译作"情报和国防"、DOD budget 译作
  "国防部预算"，字面即懂，都不该注释。只有特别的概念、文化梗、典故，
  或者中文确实说不清的术语才例外。注意字面通顺不等于看得懂出处，典故和化用
  不适用本条；
- 有共识中文译名且应在正文中翻译的常识人名/机构（例如 Mike Tyson、HSBC）。

实体判断使用“普通中文观众”基线，不使用硅谷/金融从业者基线。
除全片核心对象和极常见的全球常识对象外，首次出现且没有背景的公司、基金、
产品、项目、人物默认应注释。不要因为科技或金融圈内熟悉就跳过；例如
Figma、Balyasny、Crocs、Kimberly Clark、Murad 这类名称对普通观众仍可能
缺少背景。
主要面向专业圈层的公司（如设计工具、对冲基金、咨询公司）不能视为常识。
人名如果没有身份说明，也不能只因为英文观众熟悉就跳过。

判断原则：能在正文中自然翻译或解释的，不单独注释；正文无法自然解释、
观众又需要背景才能理解的，才单独注释。{density}。
缩写词的注释要先给出完整中文译名，再说它做什么；术语表里已有译名的直接采用
术语表的写法，不要另造说法，也不要只写半截（例如 FDE 写"前线部署工程师"，
不要写成"现场部署工程师"或"部署工程师"）。
每条解释控制在 {NOTES_MAX_NOTE_CHARS} 个汉字以内，直接说明它是什么，口语化，不写"指的是""即"这类套话，也不重复词语本身。
同一个词全片只注释第一次出现。
仅返回 JSON 数组（不要 markdown 围栏、不要解释），元素格式：
{{"index": <块编号>, "term": "<原文词语或短语>", "note": "<中文一句话解释>", "kind": "proper_noun|concept|reference", "should_annotate": true, "is_asr_error": false, "already_explained": false}}
kind 取值：proper_noun 是人名机构产品地名等专有名词，concept 是专业概念或行业
黑话，reference 是典故、化用、双关这类需要点明出处的内容。
没有需要解释的内容时返回 []。

### 字幕：
{transcript}
"""


def _normalize_note(item: Dict, idx_map: Dict[str, Dict]) -> Optional[Dict]:
    """Validate one LLM note record against the source blocks."""
    try:
        block = idx_map.get(str(item.get("index")))
        term = str(item.get("term") or "").strip()
        note = str(item.get("note") or "").strip()
        if not block or not term or not note:
            return None
        note = re.sub(r"\s+", " ", note)
        if len(note) > NOTES_MAX_NOTE_CHARS:
            note = note[: NOTES_MAX_NOTE_CHARS - 1].rstrip() + "…"
        kind = str(item.get("kind") or "concept")
        if kind not in ("proper_noun", "concept", "reference"):
            kind = "concept"
        return {
            "index": block["index"],
            "start": float(block.get("start", 0.0)),
            "end": float(block.get("end", 0.0)),
            "term": term,
            "note": note,
            "kind": kind,
        }
    except Exception:
        return None


def _note_term_key(term: str) -> str:
    """Dedup key for an on-screen gloss term.

    Casefolds and collapses whitespace, and treats a plural acronym as the same
    term as its singular so FDE and FDEs are glossed once instead of twice.
    Only an all-caps stem with a lowercase plural "s" is stemmed, so AWS stays
    AWS and ordinary English plurals keep their own meaning.
    """
    stripped = term.strip()
    key = re.sub(r"\s+", " ", stripped).casefold()
    if len(stripped) >= 3 and re.fullmatch(r"[A-Z0-9]+s", stripped):
        key = key[:-1]
    return key


def detect_annotation_terms(source_lines: Dict[str, str], blocks: List[Dict],
                            client, model: str, provider=None,
                            level: str = "standard",
                            translated_lines: Optional[Dict[str, str]] = None,
                            video_context: str = "",
                            glossary: str = "") -> List[Dict]:
    """Flag source terms that need a one-line Chinese gloss on screen.

    Scans the SOURCE transcript in windows (timings come from the source
    blocks, so notes stay aligned with the burned subtitle track) and returns
    notes sorted by start time, deduplicated and spaced out per level budget.
    """
    budget = NOTES_BUDGETS.get(level)
    if not budget or not blocks:
        return []
    idx_map = {str(b["index"]): b for b in blocks}
    ordered = [b for b in blocks if str(b["index"]) in source_lines]
    raw: List[Dict] = []
    window = budget["window"]
    for i in range(0, len(ordered), window):
        chunk = ordered[i:i + window]
        rows = []
        for b in chunk:
            idx = str(b["index"])
            cn = (translated_lines or {}).get(idx, "")
            rows.append(f"[{idx}] {source_lines[idx]} || {cn}")
        transcript = "\n".join(rows)
        if not transcript.strip():
            continue
        try:
            res = client.generate_content(
                _build_notes_prompt(
                    transcript,
                    level,
                    translated_lines=translated_lines,
                    video_context=video_context,
                    glossary=glossary,
                ),
                model_name=model,
                fallback=True,
                provider=provider,
                disable_thinking=True,
                request_timeout=120,
                max_retries=1,
            )
            raw.extend(_extract_json_array(res))
        except Exception as e:
            print(f"⚠️ Annotation scan failed for window {i // window + 1}: {e}")

    notes: List[Dict] = []
    seen_terms = set()
    source_text = " ".join(source_lines.values()).casefold()
    video_context_lower = video_context.casefold()
    for item in raw:
        note = _normalize_note(item, idx_map)
        if not note:
            continue
        if item.get("should_annotate") is False:
            continue
        if item.get("is_asr_error") is True or item.get("already_explained") is True:
            continue
        key = _note_term_key(note["term"])
        term_tokens = note["term"].split()
        # A lowercase single-letter token is the signature of an ASR word split
        # ("cofounder s", "financial s"). A capitalised one is how real names and
        # nicknames are written ("Captain D", "Gen Z"), so it must survive; the
        # old length-only test silently dropped every gloss containing one.
        if len(term_tokens) > 1 and any(
            re.fullmatch(r"[a-z]", re.sub(r"[^A-Za-z0-9]", "", token))
            for token in term_tokens
        ):
            continue
        if key in video_context_lower and source_text.count(key) >= 3:
            continue
        if key in seen_terms:
            continue
        seen_terms.add(key)
        notes.append(note)
    notes.sort(key=lambda n: n["start"])

    # Enforce the on-screen rhythm. Concepts remain spaced out, while proper
    # nouns/references may cluster in pairs because the ASS renderer has two
    # note lanes; a third note inside the same window is still dropped.
    spaced: List[Dict] = []
    last_start = -1e9
    for note in notes:
        gap = note["start"] - last_start
        if gap < budget["min_gap"]:
            recent_count = sum(
                1
                for kept in spaced
                if note["start"] - kept["start"] < budget["min_gap"]
            )
            if note["kind"] == "concept" or recent_count >= 2:
                continue
        spaced.append(note)
        last_start = note["start"]
        if len(spaced) >= budget["max_notes"]:
            break
    return spaced


def _srt_timestamp(seconds: float) -> str:
    total_ms = int(round(max(0.0, float(seconds)) * 1000))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_annotation_outputs(notes: List[Dict], base_path: str) -> Optional[str]:
    """Persist notes as JSON plus a timed .notes.srt the burner can overlay."""
    if not notes:
        return None
    json_path = base_path + ".annotations.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(notes, f, ensure_ascii=False, indent=2)
    srt_path = base_path + ".notes.srt"
    with open(srt_path, "w", encoding="utf-8") as f:
        for i, note in enumerate(notes, 1):
            end = max(note["end"], note["start"] + NOTES_MIN_DISPLAY)
            f.write(f"{i}\n{_srt_timestamp(note['start'])} --> {_srt_timestamp(end)}\n")
            f.write(f"{note['term']}：{note['note']}\n\n")
    return srt_path


CN_TERMINAL_PUNCT = "。！？…"
EN_TERMINAL_PUNCT = ".!?…"

# Endings that cannot close a Chinese clause. A block stopping here while the
# English sentence is still running was split at the wrong place: the reader
# hits "就是真正" and the noun only arrives in the next block.
DANGLING_CN_ENDINGS = (
    "的", "地", "得", "将", "把", "被", "让", "使", "给", "跟", "和", "与",
    "或", "在", "对", "从", "向", "为", "以", "而", "但", "并", "且", "就",
    "才", "也", "都", "还", "又", "再", "更", "最", "会", "能", "要", "想",
    "可以", "应该", "必须", "可能", "因为", "所以", "如果", "虽然", "但是",
    "而且", "然后", "并且", "或者", "以及", "就是", "一个", "这种", "那种",
    "非常", "十分", "相当", "越来越", "更加", "关于", "通过", "根据", "按照",
    "不过", "只是", "了", "着",
)

# Openings that cannot start a Chinese clause: they only continue the previous
# block. "...就是真正" + "的加速" is the same defect seen from the other side.
CONTINUATION_CN_OPENINGS = (
    "的", "地", "得", "而", "且", "以及", "或者", "并且", "而且", "然后",
    "所以", "但是", "不过", "只是", "因为", "如果", "虽然", "即使", "尽管",
    "无论", "不管", "只要", "只有", "除非", "以便", "从而", "进而", "否则",
    "来说", "来讲", "而言",
)


def _cn_ends_dangling(cn_text: str) -> bool:
    """True when a Chinese block stops on a word that cannot end a clause."""
    value = (cn_text or "").strip()
    if not value or value[-1] in CN_TERMINAL_PUNCT:
        return False
    return any(value.endswith(token) for token in DANGLING_CN_ENDINGS)


# The subset that unambiguously cannot close a clause. Used to decide whether a
# span is worth an LLM repair call; the wider list above only feeds reporting.
STRONG_DANGLING_CN_ENDINGS = (
    "的", "地", "得", "将", "把", "被", "让", "使", "因为", "所以", "如果",
    "虽然", "但是", "而且", "然后", "并且", "或者", "以及", "就是", "一个",
    "这种", "那种", "关于", "通过", "根据", "按照", "和", "与", "或", "在",
    "对", "从", "向", "为", "以", "而", "但",
)


def _cn_ends_strongly_dangling(cn_text: str) -> bool:
    value = (cn_text or "").strip()
    if not value or value[-1] in CN_TERMINAL_PUNCT:
        return False
    return any(value.endswith(token) for token in STRONG_DANGLING_CN_ENDINGS)


# Discourse markers that read as filler when they appear in most blocks. The
# budget is per 100 cues so it scales with transcript length.
PARTICLE_BUDGET = {
    "hedges": (("我觉得", "我认为", "我看", "依我看", "照我看", "估计"), 15),
    "tag_questions": (("对吧", "是吧", "是不是", "对不对"), 8),
    "fillers": (("其实", "真的", "说白了", "也就是", "就是", "你知道", "你懂的"), 20),
}


def particle_density(blocks: List[Dict]) -> Dict[str, float]:
    """Count each particle family per 100 cues. Pure function, no LLM."""
    total = max(1, len(blocks))
    text = " ".join(" ".join(b.get("lines", [])) for b in blocks)
    return {
        name: round(sum(text.count(word) for word in words) * 100.0 / total, 2)
        for name, (words, _) in PARTICLE_BUDGET.items()
    }


def particle_budget_violations(blocks: List[Dict]) -> List[str]:
    """Return human-readable reasons when a transcript exceeds the particle budget."""
    density = particle_density(blocks)
    reasons = []
    for name, (_, limit) in PARTICLE_BUDGET.items():
        if density[name] > limit:
            reasons.append(
                f"{name} {density[name]:.1f}/100 cues exceeds budget {limit}/100"
            )
    return reasons


def _cn_opens_continuation(cn_text: str) -> bool:
    """True when a Chinese block can only continue the previous block."""
    value = (cn_text or "").strip()
    if not value:
        return False
    return any(value.startswith(token) for token in CONTINUATION_CN_OPENINGS)


def _en_sentence_continues(en_text: str) -> bool:
    """True when the English block does not close its sentence."""
    value = (en_text or "").rstrip()
    return bool(value) and value[-1] not in EN_TERMINAL_PUNCT


def _repeats_neighbour_head(cn_text: str, next_cn: str) -> bool:
    """Detect a word duplicated across a block boundary ("...被社会或经济" / "立即的话")."""
    head = (next_cn or "").strip()
    tail = (cn_text or "").strip()
    if len(head) < 2 or len(tail) < 2:
        return False
    if tail[-2:] == head[:2]:
        return True
    # Longer duplication: "...我的预测可能是错的，" / "可能是错的，那就是..."
    probe = head[:6]
    return len(probe) >= 4 and probe in tail[-12:]


def detect_fragmented_spans(final_blocks: List[Dict],
                            source_lines: Dict[str, str]) -> List[Tuple[int, int]]:
    """
    Return (start, end) positions of block runs whose Chinese is split at a
    non-clause boundary. A run is grown from each defective block to the full
    English sentence so the repair prompt can re-segment the whole sentence
    instead of patching one fragment in isolation.
    """
    spans: List[Tuple[int, int]] = []
    total = len(final_blocks)
    for pos, block in enumerate(final_blocks):
        idx = str(block["index"])
        cn = " ".join(block.get("lines", [])).strip()
        en = source_lines.get(idx, "")
        if not re.search(r"[\u4e00-\u9fff]", cn):
            continue
        broken = _cn_ends_strongly_dangling(cn) and _en_sentence_continues(en)
        if not broken and pos + 1 < total:
            next_cn = " ".join(final_blocks[pos + 1].get("lines", [])).strip()
            # A continuation word only matters when this block did not already
            # close its sentence; "然后" starting a fresh sentence is normal.
            if cn and cn[-1] not in CN_TERMINAL_PUNCT:
                broken = (
                    next_cn.startswith(("的", "地", "得"))
                    or _repeats_neighbour_head(cn, next_cn)
                )
        if not broken:
            continue

        start = pos
        while start > 0 and _en_sentence_continues(
            source_lines.get(str(final_blocks[start - 1]["index"]), "")
        ):
            start -= 1
        end = pos
        while end + 1 < total and _en_sentence_continues(
            source_lines.get(str(final_blocks[end]["index"]), "")
        ):
            end += 1
        # Keep the repair prompt small enough to stay reliable.
        start = max(start, pos - 3)
        end = min(end, pos + 3)
        if spans and start <= spans[-1][1]:
            continue
        spans.append((start, end))
    return spans


def _merge_spans_into_windows(spans: List[Tuple[int, int]],
                              max_blocks: int = 8) -> List[Tuple[int, int]]:
    """Group nearby defective spans so one repair call covers several of them."""
    windows: List[Tuple[int, int]] = []
    for start, end in spans:
        if windows and start - windows[-1][1] <= 2 and end - windows[-1][0] + 1 <= max_blocks:
            windows[-1] = (windows[-1][0], max(windows[-1][1], end))
            continue
        windows.append((start, end))
    return windows


def _span_repair_block(span: List[Dict], source_lines: Dict[str, str]) -> str:
    return "\n".join(
        f"[{b['index']}] EN: {source_lines.get(str(b['index']), '')}\n"
        f"    CN: {' '.join(b.get('lines', []))}"
        for b in span
    )


def _validate_repaired_span(span: List[Dict], parsed: Dict[str, str]) -> Optional[str]:
    """Return a rejection reason, or None when the repaired span is usable."""
    expected = {str(b["index"]) for b in span}
    if set(parsed) != expected:
        return f"expected {len(expected)} lines, got {len(parsed)}"
    if any(not re.search(r"[\u4e00-\u9fff]", text) for text in parsed.values()):
        return "non-Chinese output"
    if any(text.lstrip()[:1] in "，。！？；：、" for text in parsed.values()):
        return "block starts with punctuation"
    if any(_cn_ends_strongly_dangling(text) for text in parsed.values()):
        return "still ends on a dangling word"
    if any(text.lstrip().startswith((
        "将", "把", "被", "让", "使", "的", "地", "得", "而", "且",
        "以及", "或者", "并且", "而且",
    )) for text in parsed.values()):
        return "block starts with a continuation word"
    return None


def repair_fragmented_spans(final_blocks: List[Dict], source_lines: Dict[str, str],
                            client, model: str, provider=None,
                            conversation_profile: str = "",
                            deadline: Optional[float] = None) -> List[Dict]:
    """
    Re-translate sentence spans whose Chinese broke at a non-clause boundary.

    All spans go out in ONE request. An earlier version issued one request per
    span, which turned a 20-span transcript into 20 sequential round trips and
    made the stage the slowest part of the pipeline.
    """
    if deadline is None:
        deadline = _quality_deadline_from_env()
    spans = [
        (start, end)
        for start, end in _merge_spans_into_windows(
            detect_fragmented_spans(final_blocks, source_lines)
        )
        if end - start >= 1
    ]
    if not spans:
        return final_blocks

    print(f"\U0001f9f9 Fragmentation check: re-segmenting {len(spans)} sentence span(s) "
          f"in one batch.")
    groups = []
    for number, (start, end) in enumerate(spans, start=1):
        span = final_blocks[start:end + 1]
        groups.append(
            f"### SPAN {number} ({len(span)} blocks)\n"
            f"{_span_repair_block(span, source_lines)}"
        )
    prompt = f"""You are repairing Simplified Chinese subtitles that were split at the wrong
place. Each SPAN below is a run of consecutive timing slices of ONE running English
sentence. In the current Chinese a block stops mid-phrase: it ends on a dangling word
such as 真正的 / 将 / 把 / 被 / 因为 / 如果 / 和 / 与 / 或 / 在 / 对 / 从 / 向 / 为 / 而 / 但,
or repeats a word across the boundary.

For each SPAN: rewrite the Chinese for the WHOLE sentence first, as one natural
spoken Chinese sentence. Then divide that sentence across the SAME blocks at natural
Chinese clause boundaries. The Chinese break points do NOT have to match the English
break points: move a few characters between adjacent blocks so that no block ends on a
dangling word and no block repeats its neighbour's opening.

Hard rules:
- Output every ID from every SPAN, one line per block, in the original order.
  Never merge, drop, or reorder IDs, and never mix IDs from different SPANs.
- Keep every block anchored to its own English meaning; do not move content across
  a sentence boundary into a different sentence.
- Never start a block with punctuation. A comma or full stop belongs at the END of
  the block that finishes the clause, never at the start of the next one.
- Every block must end at a natural Chinese pause: either a clause boundary with
  its own punctuation, or a complete phrase. No block may end on 的 / 将 / 把 /
  被 / 因为 / 如果 / 和 / 与 / 或 / 在 / 对 / 从 / 向 / 为 / 而 / 但.
- Every block must also be able to START a clause. No block may begin with 将 /
  把 / 被 / 让 / 使 / 的 / 地 / 得 / 而 / 且 / 以及 / 或者 / 并且 / 而且.
- Do not add discourse particles. No 我觉得 / 对吧 / 其实 unless the English has it.
- No em-dashes. No residual English except brand names and acronyms.

{conversation_profile}

{chr(10).join(groups)}

Output format, one line per block, all SPANs in order:
[ID] Chinese text
"""
    try:
        out = client.generate_content(
            prompt,
            model_name=model,
            provider=provider,
            request_timeout=_quality_request_timeout(deadline, cap=300),
            max_retries=1,
        )
    except Exception as exc:
        print(f"   ✗ fragmentation repair failed: {exc}")
        return final_blocks
    if not out:
        return final_blocks

    parsed = parse_translated_lines(out)
    repaired = 0
    for start, end in spans:
        span = final_blocks[start:end + 1]
        expected = {str(b["index"]) for b in span}
        chunk = {idx: text for idx, text in parsed.items() if idx in expected}
        reason = _validate_repaired_span(span, chunk)
        if reason:
            print(f"   ✗ span {span[0]['index']}-{span[-1]['index']}: {reason}; kept original")
            continue
        for b in span:
            b["lines"] = [chunk[str(b["index"])]]
        repaired += 1
    print(f"   ✔ re-segmented {repaired}/{len(spans)} span(s)")
    return final_blocks


def detect_misaligned_blocks(final_blocks: List[Dict], source_lines: Dict[str, str],
                            client, model: str, style: str, verbalizer_snippet: str,
                            humanizer_snippet: str, knowledge_snippet: str,
                            trans_mode_snippet: str = "",
                            provider=None, conversation_profile: str = "",
                            deadline: Optional[float] = None) -> List[Dict]:
    """
    Desync backstop. The translation LLM sometimes merges content from EN
    block N+1 (or later) into the CN translation of block N, so the Chinese
    runs ahead of the English on the timeline. Detect this by finding
    distinctive proper-noun/acronym tokens that appear in a CN block but
    whose EN source lives in a LATER block, then re-translate those blocks
    one-at-a-time with a strict single-fragment prompt that cannot absorb
    adjacent content.

    Additionally, an LLM-based alignment verification pass catches general
    content shifts that the token-based heuristic misses (e.g. when the LLM
    skips a block and shifts all subsequent translations forward by one).
    """
    if deadline is None:
        deadline = _quality_deadline_from_env()
    if _deadline_expired(deadline):
        print("⏰ Quality-check deadline reached before alignment backstop.")
        print("Progress: 98.5% (Quality deadline reached; skipping alignment backstop)", flush=True)
        return final_blocks

    # Build per-block EN distinctive-token sets.
    en_tokens = {}
    for b in final_blocks:
        idx = str(b['index'])
        en_tokens[idx] = _en_distinctive_tokens(source_lines.get(idx, ""))

    # CN blocks may keep acronyms/proper nouns verbatim; find forward-absorbed ones.
    misaligned = []
    for i, b in enumerate(final_blocks):
        idx = str(b['index'])
        cn_text = " ".join(b.get('lines', []))
        cn_tokens = _en_distinctive_tokens(cn_text)
        if not cn_tokens:
            continue
        own_en = en_tokens.get(idx, set())
        # tokens in CN that are NOT in this block's own EN but ARE in a later EN block
        forward = cn_tokens - own_en
        absorbed = set()
        for j in range(i + 1, min(i + 4, len(final_blocks))):  # look ahead up to 3 blocks
            later_idx = str(final_blocks[j]['index'])
            absorbed |= (forward & en_tokens.get(later_idx, set()))
        if absorbed:
            misaligned.append((i, idx, sorted(absorbed)))

    if misaligned:
        print(f"\u26a0\ufe0f Token-based alignment check: {len(misaligned)} block(s) absorb later content. "
              f"Re-translating individually: {[(idx, toks) for _, idx, toks in misaligned]}")
        final_blocks = _retranslate_misaligned(
            final_blocks, misaligned, source_lines, client, model,
            provider=provider, conversation_profile=conversation_profile,
            deadline=deadline
        )

    # LLM-based alignment verification: catches general content shifts that
    # the token-based heuristic misses (e.g. the LLM skipped an EN block and
    # shifted all subsequent CN translations forward by one position).
    final_blocks = _llm_alignment_check(
        final_blocks, source_lines, client, model, style,
        verbalizer_snippet, humanizer_snippet, knowledge_snippet, trans_mode_snippet,
        provider=provider, conversation_profile=conversation_profile,
        deadline=deadline
    )

    return final_blocks


def _retranslate_misaligned(final_blocks, misaligned, source_lines, client, model,
                            provider=None, conversation_profile: str = "",
                            deadline: Optional[float] = None):
    """Re-translate blocks that absorbed later content, using a strict single-fragment prompt."""
    for pos, idx, toks in misaligned:
        if _deadline_expired(deadline):
            print("⏰ Quality-check deadline reached during alignment corrections.")
            break
        en_src = source_lines.get(idx, "")
        if not en_src:
            continue
        context_str = _target_context_string(source_lines, final_blocks, pos)
        profile_section = conversation_profile or ""
        strict_prompt = f"""You are translating ONE subtitle fragment. Translate ONLY the
TARGET BLOCK below into Simplified Chinese. Adjacent blocks are context only; do NOT
include their content. The target is a partial sentence \u2014 translate exactly that fragment,
even if it is incomplete, so it aligns with this one subtitle block on the timeline.
These tokens must NOT appear unless they are in the source fragment: {', '.join(toks)}.

{profile_section}
{context_str}TARGET BLOCK: {en_src}

Reply with ONLY the Chinese translation, nothing else."""
        try:
            corrected = client.generate_content(
                strict_prompt,
                model_name=model,
                provider=provider,
                request_timeout=_quality_request_timeout(deadline),
                max_retries=1,
            )
            corrected = (corrected or "").strip()
            if corrected and re.search(r"[\u4e00-\u9fff]", corrected):
                final_blocks[pos]['lines'] = [corrected]
                print(f"   \u2714 block {idx}: re-translated (was absorbing {toks})")
            else:
                print(f"   \u2717 block {idx}: re-translation failed validation, kept original")
        except Exception as e:
            print(f"   \u2717 block {idx}: re-translation error {e}, kept original")
    return final_blocks


def _llm_alignment_check(final_blocks: List[Dict], source_lines: Dict[str, str],
                         client, model: str, style: str, verbalizer_snippet: str,
                         humanizer_snippet: str, knowledge_snippet: str,
                         trans_mode_snippet: str = "",
                         provider=None, conversation_profile: str = "",
                         deadline: Optional[float] = None) -> List[Dict]:
    """
    LLM-based alignment verification. Sends batches of consecutive (EN, CN)
    pairs to the LLM and asks it to identify pairs where the Chinese does NOT
    correspond to the English source (e.g. the CN translates content from an
    adjacent block). Re-translates flagged blocks with a strict single-fragment
    prompt that includes surrounding context but forbids absorbing it.
    """
    if deadline is None:
        deadline = _quality_deadline_from_env()
    if _deadline_expired(deadline):
        print("⏰ Quality-check deadline reached before LLM alignment check.")
        print("Progress: 98.5% (Quality deadline reached; skipping LLM alignment check)", flush=True)
        return final_blocks

    # Smaller batches plus adjacent-source context make block-shift errors
    # much easier for the model to see than a long list of isolated pairs.
    BATCH_SIZE = 5
    total = len(final_blocks)
    tasks = []

    for i in range(0, total, BATCH_SIZE):
        chunk = final_blocks[i:min(i + BATCH_SIZE, total)]
        pairs_str = ""
        for j, b in enumerate(chunk):
            seq = j + 1
            idx = str(b['index'])
            en = source_lines.get(idx, " ".join(b.get('lines', [])))
            cn = " ".join(b.get('lines', []))
            prev_en = source_lines.get(str(final_blocks[i + j - 1]['index']), "") if i + j > 0 else ""
            next_en = source_lines.get(str(final_blocks[i + j + 1]['index']), "") if i + j + 1 < len(final_blocks) else ""
            # Skip blocks that are still untranslated English (no CJK)
            if not re.search(r'[\u4e00-\u9fff]', cn):
                pairs_str += f"[{seq}] PREVIOUS EN: {prev_en}\n    EN: {en}\n    NEXT EN: {next_en}\n    CN: [UNTRANSLATED]\n"
            else:
                pairs_str += f"[{seq}] PREVIOUS EN: {prev_en}\n    EN: {en}\n    NEXT EN: {next_en}\n    CN: {cn}\n"

        prompt = f"""You are a bilingual subtitle alignment checker. For each pair below,
determine if the Chinese (CN) translation corresponds to the English (EN) source text.

A pair is ALIGNED (OK) if the CN translates the same meaning as the EN, even if:
  - The EN is a partial sentence fragment (e.g., "And I think that kind of opens the door to a")
  - The CN is also a fragment (e.g., "我觉得这为更广泛的")
  - The CN reorganizes word order for natural Chinese flow

A pair is MISALIGNED (flag it) ONLY if the CN is clearly translating DIFFERENT content
than the EN - for example:
  - The EN says "How do I get more builders?" but the CN says "我觉得这打开了大门" (translating a different block)
  - The CN seems to be translating the NEXT or PREVIOUS block's English instead of its own
  - The CN and EN share no common meaning at all
  - The CN silently drops a whole clause or sentence of its OWN EN while the rest
    matches. Example: EN "It's not your friend who doesn't want to join, it's your
    friend who's 10 IQ" with CN "你那些智商高出10分、" drops the "not your friend who
    doesn't want to join" half; EN "The single biggest thing is not absolute
    aptitude. It's the management of the" with CN "最重要的事对天资的管理，" drops the
    "is not absolute aptitude" half. A fragment EN may produce a fragment CN, but
    every clause the EN contains must be represented in the CN.

Be conservative about wording differences, but do NOT be conservative about block order.
For every pair, compare the CN with its own EN and with the PREVIOUS/NEXT EN.
If the CN translates an adjacent block's content better than its own EN, flag it.
Also flag a run of pairs where the CN is consistently one block ahead or behind.

Pairs:
{pairs_str}

Output: List ONLY the misaligned pair numbers (e.g. "3" or "3,7"), one per line.
If ALL pairs are correctly aligned, output exactly: ALL_ALIGNED"""

        tasks.append({'chunk_idx': i // BATCH_SIZE, 'prompt': prompt, 'chunk': chunk, 'start_pos': i})

    if not tasks:
        return final_blocks

    print(f"\U0001f50d LLM alignment check: verifying {total} blocks in {len(tasks)} batches...")
    print(f"Progress: 97.5% (LLM alignment check: {len(tasks)} batches)", flush=True)

    def report_alignment_progress(done: int, batch_total: int) -> None:
        fraction = done / batch_total if batch_total else 1.0
        progress = 97.5 + fraction * 1.0
        print(
            f"Progress: {progress:.1f}% "
            f"(LLM alignment check: {done}/{batch_total} batches)",
            flush=True,
        )

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        print("⏰ Quality-check deadline reached before LLM alignment batch.")
        print("Progress: 98.5% (Quality deadline reached; skipping LLM alignment check)", flush=True)
        return final_blocks

    results = client.generate_batch(
        tasks,
        model,
        fallback=False,
        provider=provider,
        progress_callback=report_alignment_progress,
        request_timeout=_quality_request_timeout(deadline, cap=180),
        max_retries=1,
        batch_timeout=remaining,
    )

    print(f"   📋 Analyzing alignment results from {len(results)} batches...", flush=True)

    misaligned_positions = []
    for res in results:
        result_text = res.get('result')
        chunk = res.get('chunk', [])
        start_pos = res.get('start_pos', 0)
        if not result_text:
            continue
        result_text = result_text.strip()
        if result_text.upper() == "ALL_ALIGNED":
            continue
        # Parse misaligned pair numbers
        for line in result_text.split('\n'):
            line = line.strip()
            nums = re.findall(r'\d+', line)
            for n in nums:
                seq = int(n)
                if 1 <= seq <= len(chunk):
                    pos = start_pos + seq - 1
                    misaligned_positions.append(pos)

    if not misaligned_positions:
        print(f"\u2705 LLM alignment check passed: all blocks aligned.")
        return final_blocks

    # Deduplicate
    misaligned_positions = sorted(set(misaligned_positions))
    print(f"\u26a0\ufe0f LLM alignment check: {len(misaligned_positions)} block(s) misaligned. "
          f"Re-translating: {[final_blocks[p]['index'] for p in misaligned_positions]}")

    for pos in misaligned_positions:
        if _deadline_expired(deadline):
            print("⏰ Quality-check deadline reached during LLM alignment corrections.")
            break
        b = final_blocks[pos]
        idx = str(b['index'])
        en_src = source_lines.get(idx, "")
        if not en_src:
            continue

        # Build context from adjacent blocks for better translation quality,
        # but instruct the LLM to translate ONLY the target block's content.
        prev_en = source_lines.get(str(final_blocks[pos-1]['index']), "") if pos > 0 else ""
        next_en = source_lines.get(str(final_blocks[pos+1]['index']), "") if pos < len(final_blocks)-1 else ""

        context_str = ""
        if prev_en:
            context_str += f"PREVIOUS BLOCK (for context only, DO NOT translate): {prev_en}\n"
        context_str += f"TARGET BLOCK (translate ONLY this): {en_src}\n"
        if next_en:
            context_str += f"NEXT BLOCK (for context only, DO NOT translate): {next_en}\n"

        strict_prompt = f"""You are translating ONE subtitle fragment into Simplified Chinese.
The fragment below is marked as TARGET BLOCK. Translate ONLY that block's text.
The PREVIOUS and NEXT blocks are provided for context only \u2014 do NOT translate them and
do NOT include their content in your translation. The target may be a partial sentence;
translate exactly that fragment so it aligns with this one subtitle block on the timeline.
Translate EVERY clause the TARGET BLOCK contains: never drop a clause, a negation or a
contrast from it, even when the fragment is short.
Resolve second-person references against the conversation profile when provided.

{conversation_profile}

{context_str}

Reply with ONLY the Chinese translation of the TARGET BLOCK, nothing else."""
        try:
            corrected = client.generate_content(
                strict_prompt,
                model_name=model,
                provider=provider,
                request_timeout=_quality_request_timeout(deadline),
                max_retries=1,
            )
            corrected = (corrected or "").strip()
            if corrected and re.search(r"[\u4e00-\u9fff]", corrected):
                final_blocks[pos]['lines'] = [corrected]
                print(f"   \u2714 block {idx}: re-translated (was misaligned)")
            else:
                print(f"   \u2717 block {idx}: re-translation failed validation, kept original")
        except Exception as e:
            print(f"   \u2717 block {idx}: re-translation error {e}, kept original")

    return final_blocks


def clean_untranslated_english(final_blocks: List[Dict], source_lines: Dict[str, str],
                              client, model: str, style: str, verbalizer_snippet: str,
                              humanizer_snippet: str, knowledge_snippet: str,
                              trans_mode_snippet: str = "", provider=None,
                              conversation_profile: str = "",
                              deadline: Optional[float] = None) -> List[Dict]:
    """
    Strip residual untranslated English words from mostly-Chinese blocks (the
    'actually' / 'you know' issue). A block that has CJK but also >=2 lowercase
    English words (excluding proper nouns/acronyms/numbers) is partially
    untranslated and gets re-translated with a no-residual-English instruction.
    """
    if deadline is None:
        deadline = _quality_deadline_from_env()
    if _deadline_expired(deadline):
        print("⏰ Quality-check deadline reached before residual-English cleanup.")
        print("Progress: 99.0% (Quality deadline reached; skipping residual-English cleanup)", flush=True)
        return final_blocks

    # Common English filler words that leak through as untranslated.
    filler = set("""actually basically literally basically really just like you know
    so anyway though however well right okay okay yeah yes no oh um ah
    i mean kind of sort of""".split())

    def _residual_en(text: str) -> list:
        if not re.search(r"[\u4e00-\u9fff]", text):  # only flag mixed (CN+EN) blocks
            return []
        words = re.findall(r"\b[a-z]{2,}\b", text)
        # drop filler we explicitly allow-list as low-risk? no — filler is the target.
        return [w for w in words if w in filler or len(w) >= 3]

    flagged = [(i, str(b['index'])) for i, b in enumerate(final_blocks)
                if len(_residual_en(" ".join(b.get('lines', [])))) >= 1]
    if not flagged:
        print("✅ Residual-English check passed: no partially-translated blocks.")
        return final_blocks

    print(f"⚠️ Residual-English check: {len(flagged)} block(s) have untranslated English. "
          f"Re-translating: {[idx for _, idx in flagged]}")

    for pos, idx in flagged:
        if _deadline_expired(deadline):
            print("⏰ Quality-check deadline reached during residual-English corrections.")
            break
        en_src = source_lines.get(idx, "")
        if not en_src:
            continue
        context_str = _target_context_string(source_lines, final_blocks, pos)
        clean_prompt = f"""Translate this ONE subtitle fragment into Simplified Chinese.
The output must be fully Chinese except for brands/acronyms that Chinese subtitles
normally keep in English. Translate proper nouns that have established Chinese names.
Do NOT leave common English words like "actually", "you know",
"so" untranslated. If the fragment is a partial sentence, translate just that part.
Adjacent blocks are context only; translate only the TARGET BLOCK and resolve
second-person references against the conversation profile when provided.

{conversation_profile}

{context_str}TARGET BLOCK: {en_src}

Reply with ONLY the Chinese translation."""
        try:
            corrected = client.generate_content(
                clean_prompt,
                model_name=model,
                provider=provider,
                request_timeout=_quality_request_timeout(deadline),
                max_retries=1,
            )
            corrected = (corrected or "").strip()
            if corrected and re.search(r"[\u4e00-\u9fff]", corrected):
                final_blocks[pos]['lines'] = [corrected]
                print(f"   ✔ block {idx}: re-translated (residual English removed)")
            else:
                print(f"   ✗ block {idx}: re-translation failed, kept original")
        except Exception as e:
            print(f"   ✗ block {idx}: re-translation error {e}, kept original")

    return final_blocks


_PROPER_NOUN_ASR_CORRECTIONS = {
    "Ermann": "Ermon",
    "Walkwest": "Wahlquist",
}


def _correct_known_asr_proper_nouns(blocks: List[Dict]) -> List[Dict]:
    """Correct high-confidence ASR name errors before they enter the cache."""
    for block in blocks:
        corrected_lines = []
        for line in block.get("lines", []):
            value = str(line)
            for wrong, right in _PROPER_NOUN_ASR_CORRECTIONS.items():
                value = re.sub(
                    rf"(?<![A-Za-z]){re.escape(wrong)}(?![A-Za-z])",
                    right,
                    value,
                )
            corrected_lines.append(value)
        block["lines"] = corrected_lines
    return blocks


def main():
    parser = argparse.ArgumentParser(description="Smart Translation with Context & Style")
    parser.add_argument("input", help="Input English SRT file")
    parser.add_argument("--style", default="auto", choices=["auto", "casual", "formal", "edgy"])
    default_model = os.environ.get("GOOGLE_GENAI_MODEL") or "glm-5.3"
    parser.add_argument("--model", default=default_model, help="LLM Model to use for translation")
    parser.add_argument("--provider", default="dashscope", help="Explicit LLM Provider")
    parser.add_argument("--chunk-size", type=int, default=50, help="Number of blocks per batch")
    parser.add_argument("--trans-mode", default="balanced", choices=["paraphrase", "balanced"], help="Translation Mode")
    parser.add_argument(
        "--notes-level",
        default=os.environ.get("AUTOSUB_NOTES_LEVEL", "off"),
        choices=["off", "minimal", "standard", "rich"],
        help="On-screen glossary note density (off/minimal/standard/rich)",
    )
    parser.add_argument(
        "--glossary-domain",
        default=os.environ.get(
            "AUTOSUB_GLOSSARY_DOMAIN",
            ",".join(DEFAULT_GLOSSARY_DOMAINS),
        ),
        help=(
            "Comma-separated glossary domains to inject from terms.yml. "
            "Entries scoped to a domain outside this set are dropped, so "
            "data-governance senses such as Owner->数据主人 no longer reach "
            "unrelated material. Use '*' for every entry, or set "
            "AUTOSUB_GLOSSARY_SCOPE=0 to disable filtering entirely."
        ),
    )

    args = parser.parse_args()

    input_path = os.path.abspath(args.input)
    if not os.path.exists(input_path):
        print(f"File not found: {input_path}")
        return

    print(f"🚀 Starting Smart Translation for: {os.path.basename(input_path)}")
    print(f"Progress: 0.1% (Analyzing subtitle chunks...)", flush=True)

    # 1. Parse Input
    blocks = srt_utils.parse_srt(input_path)
    if not blocks:
        print("Error parsing SRT file.")
        return
    blocks = _correct_known_asr_proper_nouns(blocks)

    # Snapshot the English source text per block BEFORE translation/cache overwrite.
    # Needed later by detect_misaligned_blocks / clean_untranslated_english to
    # compare the CN output against its EN source fragment.
    source_lines = {str(b['index']): " ".join(b['lines']).replace("\n", " ").strip() for b in blocks}

    # Durable record of what produced this run. The translation cache is deleted
    # on success, so without a trace there is no way to attribute a subtitle line
    # to a model, a rule set or a glossary once the run is over.
    trace_base = (
        input_path[:-7] if input_path.lower().endswith(".en.srt")
        else os.path.splitext(input_path)[0]
    )
    trace = trace_log.TraceWriter(trace_base)
    trace.event(
        "run_start",
        input=os.path.basename(input_path),
        block_count=len(blocks),
        model=args.model,
        provider=getattr(args, "provider", None),
        style=args.style,
        notes_level=getattr(args, "notes_level", "off"),
        rules=trace_log.rules_fingerprint(TOOLS_DIR),
    )

    # 1.5 Auto style detection
    effective_style = args.style
    
    provider_enum = None
    if args.provider:
        try:
            provider_enum = LLMProvider(args.provider)
        except ValueError:
            pass

    # --- Early cache check: skip expensive pre-translation LLM scans when
    # most blocks are already cached from a previous run. These scans
    # (style detection, ad detection, terminology scan) each make an LLM
    # call that can hang for 15+ minutes if the network routes through a
    # proxy. When >50% of blocks are cached, the style and terminology
    # were already determined in the previous run.
    cache_path = os.path.join(os.path.dirname(input_path), os.path.splitext(os.path.basename(input_path))[0] + ".translation_cache.json")
    _early_cached_count = 0
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                _early_cache = json.load(f)
            _early_cached_count = len(_early_cache)
        except:
            pass
    _cache_ratio = _early_cached_count / len(blocks) if blocks else 0
    _skip_pre_scan = _cache_ratio > 0.5

    conversation_profile = ""
    if not _skip_pre_scan and any(is_untranslated(block) for block in blocks):
        conversation_profile = detect_conversation_profile(
            blocks,
            client,
            args.model,
            provider=provider_enum,
            video_title=os.path.basename(input_path),
        )

    if args.style == "auto":
        if _skip_pre_scan:
            effective_style = "casual"
            print(f"⏩ {_early_cached_count}/{len(blocks)} blocks cached — skipping style detection (defaulting to {effective_style}).")
        else:
            effective_style = detect_translation_style(blocks, args.model, provider=provider_enum)
    print(f"   Style: {effective_style} (Configured: {args.style}) | Chunk Size: {args.chunk_size}")

    # 1.6 Ad / sponsor segment detection (full-transcript scan)
    # Identifies ad spans so they can be skipped during translation and
    # excluded when slicing clips. Result is also persisted to
    # <name>.ad_segments.json for downstream tools (e.g. clipcraft).
    if _skip_pre_scan:
        print(f"⏩ Skipping ad detection (cached run).")
        ad_segments = []
    else:
        print("📺 Detecting ad / sponsor segments...")
        ad_segments = detect_ad_segments(blocks, client, args.model, provider=provider_enum)
    if ad_segments:
        ad_json_path = os.path.join(
            os.path.dirname(input_path),
            os.path.splitext(os.path.basename(input_path))[0] + ".ad_segments.json",
        )
        with open(ad_json_path, "w", encoding="utf-8") as f:
            json.dump(ad_segments, f, ensure_ascii=False, indent=2)
        ad_block_count = sum(1 for b in blocks if b.get('is_ad'))
        print(f"   Found {len(ad_segments)} ad segment(s) covering {ad_block_count} blocks -> {os.path.basename(ad_json_path)}")
    else:
        print("   No ad segments detected.")

    translated_map = {}
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                translated_map = json.load(f)
            print(f"🔄 Loaded {len(translated_map)} cached translations.")
        except: pass

    # Apply cache to initial blocks
    for block in blocks:
        idx = str(block['index'])
        if idx in translated_map:
            block['lines'] = [translated_map[idx]]
    blocks = _correct_known_asr_proper_nouns(blocks)

    final_blocks = []

    # Identify untranslated blocks
    untranslated_blocks = [b for b in blocks if is_untranslated(b)]
    if not untranslated_blocks:
        print("✅ All blocks already translated (from cache).")
        final_blocks = blocks
    else:
        print(f"🚀 Translating {len(untranslated_blocks)} remaining segments...")
        processed_blocks: List[Dict] = []

        # 2. Process Chunks Concurrently
        tasks = []
        chunk_size = args.chunk_size
        total_chunks = math.ceil(len(untranslated_blocks) / chunk_size)
        print(f"   Untranslated Blocks: {len(untranslated_blocks)} -> {total_chunks} Chunks")

    # Initialize default snippets for safety
    target_model = args.model
    verbalizer_snippet = VERBALIZER_RULES if VERBALIZER_RULES else "Translate naturally."
    humanizer_snippet = HUMANIZER_RULES if HUMANIZER_RULES else "Do not sound robotic."
    knowledge_snippet = ""
    trans_mode_snippet = ""
    # Terminology only, kept separate from knowledge_snippet because the notes
    # prompt must not inherit the translation-stage constraints. Glosses need
    # the established Chinese wording (FDE -> 前线部署工程师), not the style rules.
    notes_glossary = ""

    if untranslated_blocks:
        # Pre-load rules for efficiency
        verbalizer_snippet = VERBALIZER_RULES if VERBALIZER_RULES else "Translate naturally."
        humanizer_snippet = HUMANIZER_RULES if HUMANIZER_RULES else "Do not sound robotic."
        knowledge_snippet = ""
        if SUBTRANSLATOR_RULES:
            # Extract Domain Knowledge if present, or just use relevant parts
            match = re.search(r'(## Domain Knowledge & ASR Correction.*)', SUBTRANSLATOR_RULES, re.DOTALL)
            if match:
                knowledge_snippet = match.group(1).strip()
            else:
                # Fallback to general constraints if section not found (or just empty)
                pass

        # Both glossaries are filtered by the same domain set, so resolve it once
        # here, above the two injection points.
        scope_on = os.environ.get("AUTOSUB_GLOSSARY_SCOPE", "1").strip().lower() not in {
            "0", "false", "no", "off",
        }
        active_domains = getattr(args, "glossary_domain", None) if scope_on else None

        # Pre-built glossary for common AI/tech terms that LLMs frequently
        # mistranslate or leave in English. Injected before the dynamic scan so
        # it always reaches the LLM. The text lives in common/glossary_prebuilt.md
        # and is loaded once at import as the module-level PREBUILT_GLOSSARY, so
        # the rules lint can read it and a review surface can append to it.
        # Same domain filter as terms.yml. An entry whose own text declares a
        # context ("telemetry ... in enterprise context means operational data")
        # is scoped in glossary_scope.yml so it stops applying everywhere.
        prebuilt_glossary = PREBUILT_GLOSSARY
        prebuilt_dropped: List[Dict] = []
        if scope_on and rules_lib is not None:
            try:
                filtered = rules_lib.filter_glossary_block(
                    PREBUILT_GLOSSARY,
                    active_domains,
                )
                prebuilt_glossary = filtered["text"]
                prebuilt_dropped = filtered["dropped"]
            except Exception:
                prebuilt_glossary = PREBUILT_GLOSSARY
        knowledge_snippet = (knowledge_snippet or "") + prebuilt_glossary
        notes_glossary = prebuilt_glossary
        if prebuilt_dropped:
            skipped = ", ".join(d["term"] for d in prebuilt_dropped)
            print(f"📖 Pre-built glossary: out-of-domain skipped: {skipped}")
        trace.event(
            "prebuilt_glossary_scope",
            domains=active_domains,
            dropped=prebuilt_dropped,
        )
        knowledge_snippet = knowledge_snippet + "\n" + LEADER_TITLE_CONSTRAINT
        if conversation_profile:
            knowledge_snippet = knowledge_snippet + "\n" + conversation_profile

        # Load user-maintained terms.yml glossary (same file used by PostOS).
        # This ensures names like 黄仁勋 and business terms like alpha are
        # consistently translated across all videos.
        glossary_scope = None
        terms_glossary = ""
        if scope_on and rules_lib is not None:
            glossary_scope = rules_lib.render_terms_glossary(
                active_domains
            )
            terms_glossary = glossary_scope["text"]
        elif load_terms:
            terms_glossary = load_terms()
        if terms_glossary:
            knowledge_snippet = knowledge_snippet + "\n" + terms_glossary
            notes_glossary = (notes_glossary + "\n" + terms_glossary).strip()
            if glossary_scope and glossary_scope["dropped"]:
                skipped = ", ".join(d["term"] for d in glossary_scope["dropped"])
                print(
                    f"📖 Loaded terms.yml glossary into translation prompt "
                    f"({glossary_scope['term_count']} terms, domains "
                    f"{','.join(glossary_scope['domains'] or [])}, "
                    f"out-of-domain skipped: {skipped})"
                )
            else:
                print(f"📖 Loaded terms.yml glossary into translation prompt.")
        if glossary_scope:
            trace.event(
                "glossary_scope",
                domains=glossary_scope["domains"],
                term_count=glossary_scope["term_count"],
                dropped=glossary_scope["dropped"],
                terms_file=glossary_scope["terms_file"],
            )

        # Dynamic terminology scan: detect domain-specific phrases in the source
        # text and build a per-video glossary. This prevents mistranslations of
        # terms like "Primacy of Winning" -> "赢的首要地位" (too literal).
        # Skip when most blocks are cached — the glossary was already built
        # in the previous run and the PREBUILT_GLOSSARY above covers key terms.
        if not _skip_pre_scan:
            print("📖 Scanning source text for domain-specific terminology...")
            # Tell the scan what the curated glossaries already settled, so it
            # stops proposing renderings that contradict them in the same prompt.
            settled = []
            if rules_lib is not None:
                try:
                    settled = rules_lib.settled_terms(
                        glossary_scope["domains"] if glossary_scope else None
                    )
                except Exception:
                    settled = []
            dynamic_glossary = scan_source_terminology(
                blocks, client, target_model, provider=provider_enum, settled=settled,
            )
            if dynamic_glossary:
                knowledge_snippet = (knowledge_snippet or "") + dynamic_glossary
                notes_glossary = (notes_glossary + "\n" + dynamic_glossary).strip()
            # The per-video scan used to be discarded here. Recording it lets a
            # term that several videos agreed on be reused instead of re-derived,
            # and lets a term they disagreed on be surfaced instead of silently
            # re-randomised on every run.
            if term_memory is not None:
                video_id = os.path.basename(trace_base)
                added = term_memory.record_glossary(video_id, dynamic_glossary or "")
                scanned_terms = [
                    pair["term"] for pair in term_memory.parse_glossary(dynamic_glossary or "")
                ]
                recurring_block = term_memory.render_recurring(
                    exclude=scanned_terms,
                )
                # Read the injected terms back out of the rendered block rather
                # than recomputing the exclusion, so the trace cannot drift from
                # what actually reached the prompt.
                injected_terms = [
                    pair["term"] for pair in term_memory.parse_glossary(recurring_block)
                ]
                conflicts = [
                    {"term": r.term, "variants": r.variants}
                    for r in term_memory.inconsistent()
                ]
                trace.event(
                    "term_memory",
                    video=video_id,
                    recorded=added,
                    scanned=scanned_terms,
                    injected=injected_terms,
                    inconsistent=conflicts,
                )
                if recurring_block:
                    knowledge_snippet = (knowledge_snippet or "") + recurring_block
                    notes_glossary = (notes_glossary + "\n" + recurring_block).strip()
                    print(
                        f"📖 Injected {len(injected_terms)} recurring term(s) "
                        f"agreed by earlier videos."
                    )
                if added:
                    print(f"🧠 Term memory: recorded {added} term(s) from this video.")
                if conflicts:
                    names = ", ".join(c["term"] for c in conflicts[:6])
                    print(
                        f"⚠️ Term memory: {len(conflicts)} term(s) translated "
                        f"inconsistently across videos: {names}"
                    )
                    print("   Settle them with: python term_memory.py list --inconsistent")
        else:
            print("⏩ Skipping terminology scan (cached run).")

        if args.trans_mode == "balanced":
            trans_mode_snippet = """
    ### STEP 3.5: TRANSLATION BALANCE (SENSE-FOR-SENSE)
    - **Understand First, Then Compress**: Read 3-5 consecutive blocks as a unit to understand the speaker\'s full thought, then express it in concise, natural Chinese. Do NOT translate word-by-word or block-by-block in isolation — each block\'s Chinese should flow into the next.
    - **Fluency Over Brevity**: Control length so subtitles are readable in their on-screen time, but never sacrifice fluency for brevity. A translation that reads naturally and is a few characters longer is better than a telegraphic one that feels robotic. Do not mechanically drop pronouns or conjunctions if removing them makes the Chinese sound abrupt or disconnected.
    - **Example Constraint**: "As Anurag said, this is our fifth DevCon in about 15 months, and momentum is palpable, I think." -> "正如 Anurag 所说，15个月内第五届 DevCon，势头非常迅猛。"
    - **Proper-Noun Policy**: Keep only brand/product names that Chinese subtitles normally retain in English. Translate people, institutions, and places with established Chinese names.
    - **Metaphors & Terms**: Keep proper nouns and brand names in English (e.g., "DevCon" not "开发者大会", "Gastown", "Ralph Wiggum"). BUT English idioms, slang, and cultural references MUST be translated by their MEANING, not literally. "the cat is out of the bag" -> "秘密已经泄露了" (NOT "猫从袋子里出来了" and NOT confused with genie/bottle). "reverse dog years" -> "时间过得比狗年还快". "leap of faith" -> "纵身一跃的信念". Identify the idiom, understand its actual meaning, and express it in natural Chinese. Never substitute one English idiom for another.
    - **Context Injection**: Strictly forbidden. Do not add any explanatory background.
    """
        else:
            trans_mode_snippet = """
    ### STEP 3.5: TRANSLATION PARAPHRASE
    - Focus on sense-for-sense paraphrasing. Explain metaphors and add cultural/contextual background if it helps the domestic audience understand the subtext.
    """

        tasks = []
        chunks_with_untranslated = 0
        block_positions = {
            str(block["index"]): position
            for position, block in enumerate(blocks)
        }
        for i in range(total_chunks):
            start = i * args.chunk_size
            end = min((i + 1) * args.chunk_size, len(untranslated_blocks))
            chunk = untranslated_blocks[start:end]
            chunks_with_untranslated += 1

            # Construct Prompt string here in main loop to be thread-safe/independent
            input_text = ""
            for block in chunk:
                text = " ".join(block['lines']).replace("\n", " ").strip()
                input_text += f"[{block['index']}] {text}\n"

            context_text = ""
            for block in chunk:
                position = block_positions.get(str(block["index"]), 0)
                context_text += _target_context_string(
                    source_lines, blocks, position
                )

            prompt = f"""
    You are an expert subtitle translator and editor.
    Translate the following subtitles into Simplified Chinese.
    The source language may be English, Japanese, Korean, or a mix of them.

    ### STEP 1: VERBALIZATION (Tone & Persona)
    {verbalizer_snippet}...
    TARGET STYLE: {effective_style}

    {SPOKEN_FILLER_CONSTRAINTS}
    {PARTICLE_BUDGET_CONSTRAINTS}

    ### STEP 2: DOMAIN KNOWLEDGE & ASR CORRECTION
    {knowledge_snippet}

    ### STEP 3: HUMANIZATION (De-AI)
    {humanizer_snippet}...
    {trans_mode_snippet}

    {ALIGNMENT_CONSTRAINTS}

    ### STEP 4: CONTEXT AWARENESS
    INPUT BLOCK:
    {input_text}
            {context_text}

    ### OUTPUT FORMAT:
    [ID] Translated Text
    ...
    """
            tasks.append({
                'index': i,
                'chunk': chunk,
                'prompt': prompt
            })
        print(
            f"📦 Preparing {chunks_with_untranslated}/{total_chunks} chunk(s) "
            "that still contain untranslated blocks..."
        )

        # Execute Batch
        try:
            # Use user-specified model, or default to the main AutoSub model.
            target_model = args.model
            print(f"🚀 Using LLM: {target_model}...")

            # Progress tracker: prints real progress based on completed
            # chunks instead of a fake time-based estimate. Reasoning
            # models (glm-5.2 with thinking) can take 2-10 min per batch.
            import threading
            sim_done = False
            def sim_worker():
                start_time = time.time()
                last_print = 0
                while not sim_done:
                    time.sleep(2.0)
                    if sim_done: break
                    elapsed = time.time() - start_time
                    # Slow crawl to 95% based on elapsed time; the last 5%
                    # jumps when generate_batch returns.
                    # Crawl to 90% based on elapsed time; the remaining 10%
                    # is covered by post-processing Progress prints.
                    pct = min(90.0, (elapsed / max(10.0, len(tasks) * 30)) * 100)
                    if pct > last_print + 2:
                        last_print = round(pct, 1)
                        print(f"Progress: {last_print}% (Translating {len(tasks)} chunks...)", flush=True)
            t_sim = threading.Thread(target=sim_worker)
            t_sim.daemon = True
            t_sim.start()

            results = client.generate_batch(tasks, target_model, fallback=False, provider=provider_enum)
            sim_done = True

            # If every chunk failed, the LLM provider is down — abort now
            # instead of silently writing English as "translation".
            total_failed = sum(1 for r in results if r.get('result') is None)
            if total_failed == len(results) and results:
                errors = [r.get('error', 'unknown') for r in results if r.get('error')]
                err_detail = errors[0][:200] if errors else "No error details captured."
                print(
                    f"\n❌ FATAL: All {len(results)} translation chunks failed — "
                    f"LLM provider is unreachable. Falling back to smaller retries.\n   Error: {err_detail}",
                    flush=True,
                )

            # Sort results by index to ensure correct subtitle order
            results.sort(key=lambda x: x['index'])

            for res in results:
                result_text = res.get('result')
                chunk = res['chunk']

                translated_chunk_blocks = []

                if result_text:
                    translated_map_chunk = parse_translated_lines(result_text)

                    # Detect missing blocks: LLM returned fewer [ID] lines than input.
                    # Immediately retry the missing blocks with a single-block prompt
                    # instead of relying solely on the post-processing loop.
                    missing_ids = [str(b['index']) for b in chunk if str(b['index']) not in translated_map_chunk]
                    if missing_ids:
                        print(f"⚠️ Chunk {res['index'] + 1}: LLM skipped {len(missing_ids)} block(s) {missing_ids}. Retrying individually...", flush=True)
                        for block in chunk:
                            idx_str = str(block['index'])
                            if idx_str not in translated_map_chunk:
                                src = " ".join(block['lines']).replace("\n", " ").strip()
                                if not src:
                                    continue
                                block_positions = {
                                    str(source_block['index']): source_pos
                                    for source_pos, source_block in enumerate(blocks)
                                }
                                context_str = _target_context_string(
                                    source_lines,
                                    blocks,
                                    block_positions.get(idx_str, 0),
                                )
                                retry_prompt = (f"Translate this ONE subtitle fragment into Simplified Chinese. "
                                                f"Use natural spoken Chinese, not written prose. "
                                                f"No translationese. No em-dashes. "
                                                f"Keep only brands/acronyms normally retained in Chinese; translate proper nouns with established Chinese names. "
                                                f"Use adjacent blocks only to resolve references. "
                                                f"Reply with ONLY one line in this exact format: [{idx_str}] <translation>\n\n"
                                                f"{conversation_profile}\n\n"
                                                f"{context_str}"
                                                f"[{idx_str}] {src}\n")
                                try:
                                    retry_out = client.generate_content(
                                        retry_prompt,
                                        model_name=target_model,
                                        provider=provider_enum,
                                        request_timeout=180,
                                        max_retries=1,
                                        fallback=True,
                                    )
                                    if retry_out:
                                        m = re.search(r'\[%s\]\s*(.+)' % re.escape(idx_str), retry_out)
                                        if m:
                                            cn = m.group(1).strip()
                                            if cn and not is_untranslated({"lines": [cn]}):
                                                translated_map_chunk[idx_str] = cn
                                                print(f"   ✔ block {idx_str}: single retry succeeded", flush=True)
                                                continue
                                    print(f"   ✗ block {idx_str}: single retry failed, will retry in post-processing", flush=True)
                                except Exception as e:
                                    print(f"   ✗ block {idx_str}: single retry error {e}", flush=True)

                    translated_chunk_blocks = apply_translated_lines(
                        chunk, translated_map_chunk
                    )
                else:
                    print(f"❌ Chunk {res['index']} failed completely. Will retry in post-processing.")
                    translated_chunk_blocks = chunk  # keep original for retry

                processed_blocks.extend(translated_chunk_blocks)

                # Update Cache (we use translated_map from line 375)
                for b in translated_chunk_blocks:
                    if not is_untranslated(b):
                        translated_map[str(b['index'])] = " ".join(b['lines'])

                with open(cache_path, "w", encoding="utf-8") as f:
                    json.dump(translated_map, f, ensure_ascii=False, indent=2)

                # Suppress rapid-fire chunk progress prints to avoid launcher UI jumping
                print(f"DEBUG: Chunk {res['index'] + 1}/{total_chunks} processed successfully.", flush=True)

            # Merge by ID so single-block retries and cached blocks survive the
            # rebuild. Re-parsing the raw LLM response here previously discarded
            # successful retries and caused a large false 96% retry phase.
            final_blocks = merge_processed_blocks(blocks, processed_blocks)

        except Exception as e:
            print(f"❌ Parallel execution failed: {e}")
            import traceback
            traceback.print_exc()
            return

    # 3. Post-Processing: retry all still untranslated segments
    untranslated_count = sum(1 for b in final_blocks if is_untranslated(b))
    if untranslated_count > 0:
        print(f"\n🔍 Post-processing: {untranslated_count} untranslated segment(s) found. Starting retry loop...")
        print(f"Progress: 96.0% (Post-processing: retrying {untranslated_count} untranslated segments)", flush=True)
        final_blocks = postprocess_retry_loop(
            final_blocks, client, target_model, effective_style,
            verbalizer_snippet, humanizer_snippet, knowledge_snippet, trans_mode_snippet,
            provider=provider_enum,
            source_lines=source_lines
        )
        # Final Cache update
        for b in final_blocks:
            if not is_untranslated(b):
                translated_map[str(b['index'])] = " ".join(b['lines'])
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(translated_map, f, ensure_ascii=False, indent=2)
    else:
        print("\n✅ All segments translated. Skipping post-processing.", flush=True)

   # 3.5 Desync backstop: detect blocks whose CN absorbed later EN content,
   #     and strip residual untranslated English. Both use source_lines snapshot.
    # Skip the expensive desync backstop when most blocks came from cache —
    # they already passed alignment checks in the previous run. Only run
    # the backstop on freshly translated blocks (the ones NOT in the
    # cache before this run started).
    quality_deadline = _quality_deadline_from_env(
        _quality_timeout_for_blocks(final_blocks)
    )
    if _skip_pre_scan:
        print("⏩ Skipping alignment backstop & residual-English check (cached run).", flush=True)
        print("Progress: 99.0% (Skipping post-processing — cached run)", flush=True)
    else:
        print(f"Progress: 97.0% (Alignment check & cleanup)", flush=True)
        final_blocks = detect_misaligned_blocks(
            final_blocks, source_lines, client, target_model, effective_style,
            verbalizer_snippet, humanizer_snippet, knowledge_snippet, trans_mode_snippet,
            provider=provider_enum,
            conversation_profile=conversation_profile,
            deadline=quality_deadline
        )
        final_blocks = clean_untranslated_english(
            final_blocks, source_lines, client, target_model, effective_style,
            verbalizer_snippet, humanizer_snippet, knowledge_snippet, trans_mode_snippet,
            provider=provider_enum,
            conversation_profile=conversation_profile,
            deadline=quality_deadline
        )
        final_blocks = audit_second_person_references(
            final_blocks, source_lines, client, target_model,
            conversation_profile=conversation_profile,
            provider=provider_enum,
            deadline=quality_deadline
        )
        final_blocks = repair_fragmented_spans(
            final_blocks, source_lines, client, target_model,
            provider=provider_enum,
            conversation_profile=conversation_profile,
            deadline=quality_deadline
        )
   # Persist any re-translated blocks from the backstop into the cache.
    for b in final_blocks:
        if not is_untranslated(b):
            translated_map[str(b['index'])] = " ".join(b['lines'])
    if os.path.exists(os.path.dirname(cache_path)):
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(translated_map, f, ensure_ascii=False, indent=2)

    # 4. Final Style-Guide Humanization (single pass over all blocks)
    print("\n✨ Applying style guide and humanization to all blocks...")
    print(f"Progress: 99.0% (Applying style guide & humanization)", flush=True)
    trace_rows = []
    for block in final_blocks:
        new_lines = []
        block_id = str(block.get("index", ""))
        cn_pre_humanize = " ".join(block.get("lines", []))
        post_rules: List[str] = []
        for l in block['lines']:
            line_rules: List[str] = []
            h = humanize_text(l, is_source=False, trace=line_rules)
            post_rules.extend(line_rules)
            if not h.strip() and l.strip():
                # Safety: if humanize_text wipes everything, fallback to original
                new_lines.append(l)
            else:
                new_lines.append(h)
        block['lines'] = new_lines

        # The pre-LLM scrub already happened inside the chunk workers, which have
        # no handle on the writer. It is a pure function of the raw source text
        # and the rule set, so recomputing it here reproduces exactly what the
        # model was shown.
        src_raw = source_lines.get(block_id, "")
        pre_rules: List[str] = []
        src_scrubbed = humanize_text(src_raw, is_source=True, trace=pre_rules) if src_raw else ""
        trace_rows.append({
            "block": block_id,
            "src_raw": src_raw,
            "src_scrubbed": src_scrubbed,
            "pre_rules": pre_rules,
            "cn_pre_humanize": cn_pre_humanize,
            "cn_final": " ".join(new_lines),
            "post_rules": post_rules,
        })

    trace.blocks("block_translation", trace_rows)

    # 5. Final validation: check if there are any untranslated blocks remaining
    untranslated_count = sum(1 for b in final_blocks if is_untranslated(b))
    if untranslated_count > 0:
        stuck = [str(b['index']) for b in final_blocks if is_untranslated(b)]
        print(
            f"\n❌ Translation failed validation: {untranslated_count} segment(s) "
            f"still have no Simplified Chinese: {stuck}",
            flush=True,
        )
        print("No .cn.srt output was written. Reset TL to retry these blocks.", flush=True)
        trace.event(
            "run_end",
            status="failed_validation",
            untranslated=stuck,
            rules_fired_pre=trace_log.summarize_rules_fired(trace_rows, "pre_rules"),
            rules_fired_post=trace_log.summarize_rules_fired(trace_rows, "post_rules"),
        )
        sys.exit(1)

    # 5.5 Particle density report. Deterministic, so it costs nothing and gives
    # every run a comparable number instead of relying on the prompt alone.
    density = particle_density(final_blocks)
    print(
        "📊 Particle density per 100 cues: "
        + ", ".join(f"{name}={value}" for name, value in density.items()),
        flush=True,
    )
    for reason in particle_budget_violations(final_blocks):
        print(f"⚠️ Particle budget exceeded: {reason}", flush=True)

    # 6. Save Output
    if input_path.lower().endswith(".en.srt"):
        output_path = input_path[:-7] + ".cn.srt"
    else:
        output_path = input_path.replace(".srt", ".cn.srt")


    def get_versioned_filename(filepath):
        if not os.path.exists(filepath): return filepath
        base, ext = os.path.splitext(filepath)
        match = re.search(r'_v(\d+)$', base)
        if match:
            version = int(match.group(1)); base = base[:match.start()]
        else: version = 0
        while True:
            version += 1
            new_path = f"{base}_v{version}{ext}"
            if not os.path.exists(new_path): return new_path

    output_path = get_versioned_filename(output_path)

    srt_utils.write_srt(final_blocks, output_path)
    print(f"Progress: 100.0% (Translation successfully completed)", flush=True)
    print(f"✅ Translation Saved to: {output_path}", flush=True)

    trace.event(
        "run_end",
        status="ok",
        output=os.path.basename(output_path),
        block_count=len(final_blocks),
        rules=trace_log.rules_fingerprint(
            TOOLS_DIR,
            extra={
                "prebuilt_glossary": PREBUILT_GLOSSARY,
                "glossary_injected": notes_glossary,
                "knowledge_snippet": knowledge_snippet,
            },
        ),
        rules_fired_pre=trace_log.summarize_rules_fired(trace_rows, "pre_rules"),
        rules_fired_post=trace_log.summarize_rules_fired(trace_rows, "post_rules"),
        trace_events=trace.count,
    )

    # 6.5 On-screen glossary notes. Timings come from the source blocks, so
    # this runs independently of the translation cache: a cached re-run with
    # --notes-level still produces the overlay the burner expects.
    notes_level = getattr(args, "notes_level", "off")
    if notes_level in NOTES_BUDGETS:
        if input_path.lower().endswith(".en.srt"):
            notes_base = input_path[:-7]
        else:
            notes_base = os.path.splitext(input_path)[0]
        notes_srt = notes_base + ".notes.srt"
        if os.path.exists(notes_srt) and os.path.getsize(notes_srt) > 0:
            print(f"⏩ Reusing existing glossary notes: {os.path.basename(notes_srt)}")
        else:
            print("📚 Scanning source for terms that need on-screen glosses...")
            translated_lines = {
                str(block["index"]): " ".join(block.get("lines", []))
                for block in final_blocks
            }
            video_context = " ".join(
                part
                for part in (
                    os.path.basename(os.path.dirname(input_path)),
                    os.path.basename(input_path),
                )
                if part
            )
            notes = detect_annotation_terms(
                source_lines, blocks, client, args.model,
                provider=provider_enum, level=notes_level,
                translated_lines=translated_lines,
                video_context=video_context,
                glossary=notes_glossary,
            )
            written = write_annotation_outputs(notes, notes_base)
            if written:
                print(f"   {len(notes)} note(s) -> {os.path.basename(written)}")
            else:
                print("   No glossary notes needed.")

    # Cleanup cache on success
    if os.path.exists(cache_path):
        try: os.remove(cache_path)
        except: pass

if __name__ == "__main__":
    main()
