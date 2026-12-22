"""Compiled view of every rule source, plus a lint for rule conflicts.

The pipeline reads its rules from six places: the tables in
``common/HARD_CONSTRAINTS.md``, the pre-built glossary, ``terms.yml``, and three
skill READMEs scraped at import time. Nothing in the pipeline can see them
together, so a rule added to one store can silently undo a rule in another. This
module compiles all of them into one list of records and lints the result.

It is an analysis tool. The pipeline still loads rules through
``smart_translate.load_regex_rules``; the ``id_drift`` check below fails if the
two views ever disagree, which is what keeps this honest.

Usage::

    python rules_lib.py lint                     # human-readable report
    python rules_lib.py lint --json              # machine-readable
    python rules_lib.py lint --corpus ~/cc/Projects   # measure real hit rates
    python rules_lib.py compile -o rules/compiled_rules.json
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.environ.get("AUTOSUB_TOOLS_DIR") or os.path.dirname(CURRENT_DIR)
COMMON_DIR = os.path.join(TOOLS_DIR, "common")
SHARED_TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.dirname(TOOLS_DIR)))

if COMMON_DIR not in sys.path:
    sys.path.insert(0, COMMON_DIR)

try:
    from common_utils import rule_table_lines
except ImportError:  # pragma: no cover - degraded standalone use
    def rule_table_lines(content):
        return re.sub(r"<!--.*?-->", "", content or "", flags=re.DOTALL).splitlines()


# Which passes a rule runs in. "pre" rewrites the English source before the model
# sees it, so a false positive there corrupts the input rather than the output.
STAGE_PASSES = {
    "asr": ("pre", "post"),
    "term": ("post",),
    "cleanup": ("post",),
    "glossary": ("prompt",),
    "prompt_text": ("prompt",),
}

HEADER_CELLS = {"description", "pattern", "replacement", "notes", "rule",
                "original (regex or string)"}
PLACEHOLDER_MARKERS = ("...", "禁止", "不得", "视语境而定")

# Single words that reach the dynamic glossary only because they were capitalised
# at the start of a sentence. They are discourse, not terminology.
DYNAMIC_NOISE_WORDS = {
    "look", "listen", "well", "so", "actually", "basically", "literally",
    "obviously", "essentially", "honestly", "seriously", "exactly",
    "absolutely", "definitely", "interesting", "important", "different",
    "thing", "things", "stuff", "guys", "people", "today", "yeah", "okay",
    "right", "sure", "mean", "guess", "hope", "think", "know", "see",
}

@dataclass
class Rule:
    id: str
    stage: str
    pattern: str
    replacement: str
    source: str
    line: int = 0
    description: str = ""
    notes: str = ""
    scope: str = "global"
    origin: str = "manual"
    status: str = "active"
    passes: Tuple[str, ...] = field(default_factory=tuple)
    hits: int = 0
    hit_samples: List[str] = field(default_factory=list)

    def __post_init__(self):
        if not self.passes:
            self.passes = STAGE_PASSES.get(self.stage, ("post",))


@dataclass
class Finding:
    code: str
    severity: str          # error | warning | info
    message: str
    rule_ids: List[str] = field(default_factory=list)
    evidence: List[str] = field(default_factory=list)


def _slug(value: str, fallback: str = "") -> str:
    slug = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", (value or "").strip().lower()).strip("_")
    return slug or re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", fallback)[:40].strip("_") or "rule"


def _unique(slug: str, used: set) -> str:
    candidate, n = slug, 2
    while candidate in used:
        candidate = f"{slug}_{n}"
        n += 1
    used.add(candidate)
    return candidate


def _split_row(line: str) -> List[str]:
    parts = [p.strip() for p in re.split(r"(?<!\\)\|", line.strip())]
    if parts and parts[0] == "":
        parts.pop(0)
    if parts and parts[-1] == "":
        parts.pop()
    return parts


def _read(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return None


def compile_hard_constraints(path: str, used: set) -> List[Rule]:
    """Parse the regex tables, mirroring smart_translate.load_regex_rules."""
    content = _read(path)
    if content is None:
        return []
    rules: List[Rule] = []
    is_section1 = True
    for offset, line in enumerate(rule_table_lines(content)):
        stripped = line.strip()
        if "## 2. Text Cleanup" in stripped:
            is_section1 = False
        if not stripped.startswith("|"):
            continue
        if stripped.startswith(("| Rule", "| description", "|---")):
            continue
        parts = _split_row(stripped)
        if len(parts) < 2:
            continue
        cells = [c.strip().lower() for c in parts]
        if cells and all(c in HEADER_CELLS for c in cells):
            continue
        if all(re.fullmatch(r":?-{2,}:?", c) for c in parts if c):
            continue

        pattern = parts[1].strip("`").replace(r"\|", "|")
        replacement = parts[2].strip("`").replace(r"\|", "|") if len(parts) > 2 else ""
        if is_section1:
            stage = "term" if re.search(r"[\u4e00-\u9fff]", replacement) else "asr"
        else:
            stage = "cleanup"
        description = parts[0].strip("` ")
        notes = parts[3].strip() if len(parts) > 3 else ""
        rules.append(Rule(
            id=_unique(_slug(description, pattern), used),
            stage=stage,
            pattern=pattern,
            replacement=replacement,
            source=os.path.basename(path),
            line=offset + 1,
            description=description,
            notes=notes,
        ))
    return rules


GLOSSARY_LINE_RE = re.compile(r"^-\s*(?P<term>[^:：]+)[:：]\s*(?P<value>.+)$")


def compile_glossary_markdown(path: str, used: set, origin: str,
                              scopes: Optional[Dict[str, List[str]]] = None) -> List[Rule]:
    """Parse ``- Term: translation`` lines from a glossary markdown file."""
    content = _read(path)
    if content is None:
        return []
    # The file opens with an HTML comment explaining how it is loaded. Drop it
    # rather than stopping at it.
    content = re.sub(r"<!--.*?-->", "", content, flags=re.DOTALL)
    rules: List[Rule] = []
    for offset, line in enumerate(content.splitlines()):
        match = GLOSSARY_LINE_RE.match(line.strip())
        if not match:
            continue
        term = match.group("term").strip()
        value = match.group("value").strip()
        scope = (scopes or {}).get(term)
        rules.append(Rule(
            id=_unique(_slug(f"glossary_{term}", term), used),
            stage="glossary",
            pattern=term,
            replacement=value,
            source=os.path.basename(path),
            line=offset + 1,
            description=term,
            origin=origin,
            scope=f"domain:{','.join(scope)}" if scope else "global",
        ))
    return rules


def compile_terms_yml(path: str, used: set,
                      scopes: Optional[Dict[str, List[str]]] = None) -> List[Rule]:
    """Parse the user-maintained terms.yml glossary.

    Uses the same yaml.safe_load call as common_utils.load_terms, which is what
    actually reaches the prompt. A regex parser disagrees with it on trailing
    comments that themselves contain quote characters.
    """
    content = _read(path)
    if content is None:
        return []
    try:
        import yaml
        terms = yaml.safe_load(content)
    except Exception:
        return []
    if not isinstance(terms, dict):
        return []

    # Line numbers for evidence only; yaml does not report them.
    line_of: Dict[str, int] = {}
    for offset, line in enumerate(content.splitlines()):
        match = re.match(r'^\s*"?([^":#]+?)"?\s*:', line)
        if match:
            line_of.setdefault(match.group(1).strip(), offset + 1)

    rules: List[Rule] = []
    for term, value in terms.items():
        term = str(term)
        scope = (scopes or {}).get(term)
        rules.append(Rule(
            id=_unique(_slug(f"terms_{term}", term), used),
            stage="glossary",
            pattern=term,
            replacement=str(value),
            source=os.path.basename(path),
            line=line_of.get(term, 0),
            description=term,
            origin="terms_yml",
            scope=f"domain:{','.join(scope)}" if scope else "global",
        ))
    return rules


def compile_prompt_texts(used: set) -> List[Rule]:
    """Record the declarative prompt sources as single opaque rules.

    These are prose, not rows, so they cannot be linted individually. Recording
    them keeps the compiled view complete and lets the lint report divergence
    between copies of the same skill README.
    """
    candidates = (
        ("writing_style", os.path.join(SHARED_TOOLS_DIR, "WritingStyle", "README.md")),
        ("humanizer_zh", os.path.join(SHARED_TOOLS_DIR, "humanizer-zh", "README.md")),
        ("verbalizer", os.path.join(TOOLS_DIR, "verbalizer", "README.md")),
        ("subtranslator", os.path.join(TOOLS_DIR, "subtranslator", "README.md")),
    )
    rules: List[Rule] = []
    for label, path in candidates:
        content = _read(path)
        if content is None:
            continue
        rules.append(Rule(
            id=_unique(label, used),
            stage="prompt_text",
            pattern=path,
            replacement=f"{len(content)} chars",
            source=os.path.basename(path),
            description=label,
            origin="skill_readme",
        ))
    return rules


def terms_yml_candidates() -> List[str]:
    home = os.path.expanduser("~")
    return [
        os.path.join(TOOLS_DIR, "config", "terms.yml"),
        os.path.join(home, "cc", "config", "terms.yml"),
    ]


def resolve_terms_file() -> Optional[str]:
    """The same terms.yml the pipeline reads, resolved the same way."""
    try:
        import common_utils
        found = common_utils.find_terms_file()
        if found:
            return str(found)
    except Exception:
        pass
    for candidate in terms_yml_candidates():
        if os.path.exists(candidate):
            return candidate
    return None


DEFAULT_GLOSSARY_DOMAINS = ("general", "business")


def normalize_domains(value) -> Optional[frozenset]:
    """Turn a --glossary-domain value into a set, or None for no filtering."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.split(",")
    domains = {str(v).strip() for v in value if str(v).strip()}
    if not domains or "*" in domains:
        return None
    return frozenset(domains)


def load_glossary_scopes() -> Dict[str, List[str]]:
    """Map glossary term -> domain, from the sidecar scope file.

    A file next to terms.yml wins over the shipped default, so the mapping can
    be adjusted without editing the tool. Terms absent from both are global.
    """
    candidates: List[str] = []
    terms_file = resolve_terms_file()
    if terms_file:
        candidates.append(os.path.join(os.path.dirname(terms_file), "glossary_scope.yml"))
    candidates.append(os.path.join(COMMON_DIR, "glossary_scope.yml"))

    merged: Dict[str, List[str]] = {}
    for path in reversed(candidates):
        content = _read(path)
        if content is None:
            continue
        try:
            import yaml
            data = yaml.safe_load(content)
        except Exception:
            continue
        scopes = (data or {}).get("scopes") if isinstance(data, dict) else None
        if isinstance(scopes, dict):
            for key, value in scopes.items():
                if isinstance(value, str):
                    value = [value]
                merged[str(key)] = [str(v) for v in (value or [])]
    return merged


TERMS_GLOSSARY_HEADER = (
    "### TERMINOLOGY GLOSSARY (专有名词对照表)\n"
    "在翻译或重写过程中，必须严格遵守以下术语定义，不得根据上下文随意更改：\n\n"
)


def render_terms_glossary(domains=None,
                          scopes: Optional[Dict[str, List[str]]] = None) -> Dict:
    """Build the terms.yml prompt block, optionally dropping out-of-domain entries.

    ``domains`` is a collection or comma string of active domains; an entry is
    kept when its scope intersects that set, or when it has no scope at all.
    With ``domains`` falsy the output is byte-identical to
    ``common_utils.load_terms()``, which is what makes turning filtering on safe
    to verify. Returns a dict so the caller can trace what was dropped.
    """
    active = normalize_domains(domains)
    result = {"text": "", "dropped": [],
              "domains": sorted(active) if active else None,
              "terms_file": None,
              "term_count": 0}
    terms_file = resolve_terms_file()
    result["terms_file"] = terms_file
    if not terms_file:
        return result
    content = _read(terms_file)
    if content is None:
        return result
    try:
        import yaml
        terms = yaml.safe_load(content)
    except Exception:
        return result
    if not terms:
        return result

    if scopes is None:
        scopes = load_glossary_scopes()

    lines: List[str] = []
    for source, target in terms.items():
        key = str(source)
        scope = scopes.get(key)
        if active and scope and not (set(scope) & active):
            result["dropped"].append({"term": key, "scope": scope})
            continue
        value = target if isinstance(target, str) else str(target)
        lines.append(f"- **{source}**: {value}\n")

    result["text"] = TERMS_GLOSSARY_HEADER + "".join(lines) + "\n"
    result["term_count"] = len(lines)
    return result


def compile_rules(tools_dir: Optional[str] = None) -> List[Rule]:
    """Compile every rule source into one list."""
    global TOOLS_DIR, COMMON_DIR, SHARED_TOOLS_DIR
    if tools_dir:
        TOOLS_DIR = tools_dir
        COMMON_DIR = os.path.join(TOOLS_DIR, "common")
        SHARED_TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.dirname(TOOLS_DIR)))

    used: set = set()
    rules: List[Rule] = []
    rules += compile_hard_constraints(os.path.join(COMMON_DIR, "HARD_CONSTRAINTS.md"), used)
    scopes = load_glossary_scopes()
    rules += compile_glossary_markdown(
        os.path.join(COMMON_DIR, "glossary_prebuilt.md"), used, "prebuilt_glossary",
        scopes,
    )
    for candidate in terms_yml_candidates():
        if os.path.exists(candidate):
            rules += compile_terms_yml(candidate, used, scopes)
            break
    rules += compile_prompt_texts(used)
    return rules


MAX_PROTECTED_TERM_LEN = 40


def protected_annotations(rules: Optional[Sequence[Rule]] = None) -> List[str]:
    """Bracketed forms of glossary terms that cleanup must not delete.

    ``Remove Parentheses (En)`` and its full-width twin exist to strip stage
    directions and translator asides such as ``(Music)`` or ``(English comment)``.
    A bracketed original term is a different thing: ``terms.yml`` asks for
    ``技能 (Skills)`` and the cleanup stage was deleting the ``(Skills)``, so the
    glossary and the rules contradicted each other on every video.

    Only ASCII terms are protected, and only in bracketed form, so ordinary
    English asides still get removed.

    Deliberately not filtered by domain. Whether a term is injected into the
    prompt is a separate question from whether a bracketed annotation of it may
    be deleted from the output: a cached translation or a manual edit can carry
    one either way, and stripping it is wrong in both cases.
    """
    if rules is None:
        rules = compile_rules()

    out: List[str] = []
    seen = set()
    for rule in rules:
        if rule.stage != "glossary":
            continue
        term = rule.pattern.strip()
        if not term or len(term) > MAX_PROTECTED_TERM_LEN:
            continue
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .+'-]*", term):
            continue
        for form in (f"({term})", f"（{term}）"):
            if form not in seen:
                seen.add(form)
                out.append(form)
    # Longest first, so a multi-word term is masked before its own substring.
    out.sort(key=len, reverse=True)
    return out
def settled_terms(domains=None, max_entries: int = 120) -> List[str]:
    """The curated glossary as ``term: rendering`` lines.

    Handed to ``scan_source_terminology`` so the per-video scan stops proposing
    renderings that contradict a glossary the pipeline already injects. Capped
    because it goes into a prompt.
    """
    lines: List[str] = []
    seen = set()

    rendered = render_terms_glossary(domains)
    for line in rendered["text"].splitlines():
        match = re.match(r"^-\s*\*\*(?P<term>.+?)\*\*:\s*(?P<cn>.+)$", line.strip())
        if not match:
            continue
        term = match.group("term").strip()
        cn = match.group("cn").split("#", 1)[0].strip()
        if term and cn and term.lower() not in seen:
            seen.add(term.lower())
            lines.append(f"{term}: {cn}")

    for rule in compile_rules():
        if rule.origin != "prebuilt_glossary":
            continue
        term = rule.pattern.strip()
        if term and term.lower() not in seen:
            seen.add(term.lower())
            lines.append(f"{term}: {rule.replacement.strip()}")

    return lines[:max_entries]


def filter_glossary_block(text: str, domains=None,
                          scopes: Optional[Dict[str, List[str]]] = None) -> Dict:
    """Drop out-of-domain lines from a ``- Term: value`` glossary block.

    Used for the pre-built glossary, which is injected verbatim rather than
    rebuilt from terms.yml. With ``domains`` falsy the text comes back unchanged,
    byte for byte.
    """
    active = normalize_domains(domains)
    result = {
        "text": text or "",
        "dropped": [],
        "domains": sorted(active) if active else None,
    }
    if not active or not text:
        return result
    if scopes is None:
        scopes = load_glossary_scopes()
    if not scopes:
        return result

    kept: List[str] = []
    for line in text.splitlines(keepends=True):
        match = re.match(r"^-\s*([^:：]+)[:：]", line.strip())
        if match:
            term = match.group(1).strip()
            scope = scopes.get(term)
            if scope and not (set(scope) & active):
                result["dropped"].append({"term": term, "scope": scope})
                continue
        kept.append(line)
    result["text"] = "".join(kept)
    return result


# --------------------------------------------------------------------------
# corpus measurement
# --------------------------------------------------------------------------

# Which file a stage actually sees. Pre-LLM rules rewrite the raw transcript, so
# measuring them against an already-scrubbed file undercounts. Post-LLM rules
# rewrite the translation, which is exactly the content of the .cn.srt. Bilingual
# files are skipped so nothing is counted twice.
STAGE_CORPUS = {
    "asr": ("raw",),
    "term": ("cn",),
    "cleanup": ("cn",),
}


def _classify(path: str) -> Optional[str]:
    base = os.path.basename(path)
    if base.endswith(".notes.srt") or base.endswith(".bi.srt"):
        return None
    if base.endswith(".cn.srt"):
        return "cn"
    if base.endswith(".en.srt"):
        return "raw"
    if base.endswith(".srt"):
        return "raw"
    return None


def iter_corpus_lines(roots: Sequence[str]) -> Iterable[Tuple[str, str, str]]:
    """Yield (path, kind, line) for real subtitle lines under ``roots``."""
    seen: set = set()
    for root in roots:
        for path in sorted(glob.glob(os.path.join(root, "**", "*.srt"), recursive=True)):
            kind = _classify(path)
            if kind is None or path in seen:
                continue
            seen.add(path)
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    text = handle.read()
            except OSError:
                continue
            for block in text.split("\n\n"):
                for line in block.split("\n"):
                    line = line.strip()
                    if not line or "-->" in line or line.isdigit():
                        continue
                    yield path, kind, line


def measure(rules: Sequence[Rule], roots: Sequence[str], max_samples: int = 3) -> Dict[str, int]:
    """Fill in hits/hit_samples by running every regex rule over a real corpus.

    Returns how many lines of each kind were scanned. A dead-rule report without
    that is misleading: an ASR rule written for one speaker's videos looks dead
    if the corpus contains none of them.
    """
    compiled = []
    for rule in rules:
        if rule.stage not in STAGE_CORPUS:
            continue
        try:
            compiled.append((rule, re.compile(rule.pattern)))
        except re.error:
            continue

    scanned = {"raw": 0, "cn": 0}
    for path, kind, line in iter_corpus_lines(roots):
        scanned[kind] = scanned.get(kind, 0) + 1
        for rule, regex in compiled:
            if kind not in STAGE_CORPUS[rule.stage]:
                continue
            try:
                if regex.search(line):
                    rule.hits += 1
                    if len(rule.hit_samples) < max_samples:
                        rule.hit_samples.append(f"{os.path.basename(path)}: {line[:80]}")
            except re.error:
                continue
    return scanned


# --------------------------------------------------------------------------
# lint
# --------------------------------------------------------------------------

def _apply_cleanup(text: str, rules: Sequence[Rule]) -> str:
    for rule in rules:
        if rule.stage != "cleanup":
            continue
        try:
            text = re.sub(rule.pattern, rule.replacement, text)
        except re.error:
            continue
    return text


def lint(
    rules: Sequence[Rule],
    corpus_roots: Optional[Sequence[str]] = None,
    check_drift: bool = True,
) -> List[Finding]:
    """Lint a compiled rule list.

    ``check_drift`` cross-checks against what the pipeline actually loads. Pass
    False when linting a synthetic list, which by definition will not match.
    """
    findings: List[Finding] = []

    def add(code, severity, message, rule_ids=(), evidence=()):
        findings.append(Finding(code, severity, message, list(rule_ids), list(evidence)))

    regex_rules = [r for r in rules if r.stage in ("asr", "term", "cleanup")]

    for rule in regex_rules:
        try:
            re.compile(rule.pattern)
        except re.error as exc:
            add("compile_error", "error",
                f"{rule.id}: pattern does not compile ({exc})", [rule.id], [rule.pattern])

    for rule in regex_rules:
        greedy = ".*" in rule.pattern or ".+" in rule.pattern
        destructive = rule.replacement == "" or any(m in rule.replacement for m in PLACEHOLDER_MARKERS)
        if greedy and destructive:
            add("greedy_delete", "error",
                f"{rule.id}: a greedy wildcard combined with an empty or placeholder "
                f"replacement deletes everything between the first and last match in a line",
                [rule.id], [f"{rule.pattern} -> {rule.replacement!r}"])
        elif any(m in rule.replacement for m in ("...", "禁止", "不得")):
            add("placeholder_replacement", "error",
                f"{rule.id}: replacement looks like a note to the author, not output text",
                [rule.id], [f"-> {rule.replacement!r}"])

    for rule in regex_rules:
        if rule.pattern.strip().lower() in HEADER_CELLS or rule.replacement.strip().lower() in HEADER_CELLS:
            add("header_leak", "error",
                f"{rule.id}: a markdown table header was parsed as a rule",
                [rule.id], [f"{rule.pattern} -> {rule.replacement!r}"])

    by_pattern: Dict[str, List[Rule]] = {}
    for rule in regex_rules:
        by_pattern.setdefault(rule.pattern, []).append(rule)
    for pattern, group in by_pattern.items():
        replacements = {r.replacement for r in group}
        if len(replacements) > 1:
            add("duplicate_conflict", "error",
                "the same pattern is defined more than once with different replacements; "
                "whichever loads first wins and the rest are dead",
                [r.id for r in group],
                [f"{pattern} -> {r.replacement!r} ({r.source}:{r.line})" for r in group])

    for rule in regex_rules:
        if rule.stage == "asr" and re.search(r"[\u4e00-\u9fff]", rule.replacement):
            add("pre_llm_cjk", "error",
                f"{rule.id}: classified as a pre-LLM source fix but its replacement "
                f"contains Chinese, so it would inject CJK into the English source",
                [rule.id], [f"-> {rule.replacement!r}"])

    # A glossary entry whose value is rewritten by a later cleanup rule is a
    # contradiction between two stores: the glossary asks for text the cleanup
    # stage then deletes.
    cleanup_rules = [r for r in rules if r.stage == "cleanup"]
    for rule in rules:
        if rule.stage != "glossary":
            continue
        value = rule.replacement
        if not value or not re.search(r"[\u4e00-\u9fff]", value):
            continue
        after = _apply_cleanup(value, cleanup_rules)
        if after != value:
            add("glossary_undone", "warning",
                f"{rule.id}: the glossary asks for {value!r} but the cleanup stage "
                f"rewrites it to {after!r}",
                [rule.id], [f"{rule.source}:{rule.line}", f"{value!r} -> {after!r}"])

    # A one-word English key in a global glossary reaches every video regardless
    # of domain. terms.yml started life as a data-governance glossary and is now
    # injected into unrelated material.
    for rule in rules:
        if rule.stage != "glossary" or rule.scope != "global":
            continue
        key = rule.pattern.strip()
        if re.fullmatch(r"[A-Za-z]{2,}", key) and key.lower() in {
            "owner", "ownership", "quality", "security", "privacy", "catalog",
            "lineage", "metadata", "compliance", "alpha", "skills", "claw",
        }:
            add("bare_word_glossary", "warning",
                f"{rule.id}: {key!r} is an ordinary English word mapped globally to "
                f"{rule.replacement!r}; it will fire in domains where that sense is wrong",
                [rule.id], [f"{rule.source}:{rule.line}"])

    # Divergent copies of the same rule file. Editing the wrong one is easy when
    # more than one is on disk.
    live = os.path.join(COMMON_DIR, "HARD_CONSTRAINTS.md")
    others = [
        # A dead second rule file sitting next to the live one.
        os.path.join(COMMON_DIR, "STYLE_GUIDE.md"),
    ]
    # Other checkouts each carry their own common/ with its own copy of these
    # rules. They are enumerated rather than derived from common_utils.COMMON_DIR
    # because that constant now points at the live directory itself, and because
    # which copy a tool reads depends on where the tool is imported from.
    shared_root = os.path.dirname(TOOLS_DIR)
    for candidate in (
        os.path.join(shared_root, "common", "HARD_CONSTRAINTS.md"),
        os.path.join(os.path.dirname(shared_root), "common", "HARD_CONSTRAINTS.md"),
    ):
        others.append(candidate)
    for other in others:
        other = os.path.abspath(other)
        if other == live or not os.path.exists(other):
            continue
        a, b = _read(live), _read(other)
        if a is not None and b is not None and a != b:
            add("divergent_store", "warning",
                f"a second rule file diverges from the live one: {other}",
                [], [f"live: {live}",
                     f"live={len(a)} bytes, other={len(b)} bytes"])

    # A "#" inside a quoted YAML value is not a comment. It is injected into the
    # prompt as part of the translation, so the model receives the note glued to
    # the term.
    for rule in rules:
        if rule.stage == "glossary" and rule.origin == "terms_yml" and "#" in rule.replacement:
            add("glossary_value_has_comment", "info",
                f"{rule.id}: the value carries an inline note that reaches the prompt "
                f"as part of the translation",
                [rule.id], [f"{rule.source}:{rule.line}", rule.replacement[:100]])

    if corpus_roots:
        scanned = measure(rules, corpus_roots)
        add("corpus_report", "info",
            f"scanned {scanned.get('raw', 0)} raw transcript lines and "
            f"{scanned.get('cn', 0)} translated lines",
            [], [f"{k}={v}" for k, v in sorted(scanned.items())])
        dead = [r for r in regex_rules if r.hits == 0]
        if dead:
            add("dead_rule", "info",
                f"{len(dead)} of {len(regex_rules)} regex rules never fired on "
                f"{sum(scanned.values())} corpus lines; a rule written for one "
                f"speaker's videos will look dead if the corpus has none of them",
                [r.id for r in dead],
                [f"{r.id}: {r.pattern[:60]}" for r in dead[:20]])
        hot = sorted((r for r in regex_rules if r.hits), key=lambda r: -r.hits)
        if hot:
            add("rule_hit_report", "info",
                "rules that did fire, most first",
                [r.id for r in hot],
                [f"{r.hits:5d}x {r.id}: {r.pattern[:50]} -> {r.replacement[:24]!r} | {r.hit_samples[0][:60] if r.hit_samples else ''}"
                 for r in hot[:25]])

    if check_drift:
        findings.extend(_lint_id_drift(rules))
    _lint_term_memory(rules, add)
    return findings


def _lint_term_memory(rules: Sequence[Rule], add) -> None:
    """Cross-check the accumulated dynamic glossary against the curated one.

    ``scan_source_terminology`` re-derives a glossary per video from the source
    text alone, so it cannot know that terms.yml already settled a term. On a
    real Palantir transcript it produced ``Shyam: 沙姆`` and ``Karp: 卡普`` where
    terms.yml asks for the English forms. Both blocks reach the same prompt, so
    the model receives contradictory instructions.
    """
    try:
        import term_memory
        records = term_memory.load()
    except Exception:
        return
    if not records:
        return

    curated = {r.pattern.strip().lower(): r for r in rules if r.stage == "glossary"}

    # Identity mappings are the curated glossary saying "keep this in English".
    # Those are what a dynamic scan most damagingly contradicts, and matching on
    # their last token catches a surname the scan translated on its own
    # ("Alex Karp" -> "Alex Karp" against a dynamic "Karp: 卡普"). Matching every
    # token instead pulls in unrelated entries whose key merely mentions a word,
    # which is how "CEO" ended up matched against the "trial (CEO/job context)"
    # entry.
    keep_english: Dict[str, Rule] = {}
    for key, rule in curated.items():
        if rule.replacement.strip().lower() != key:
            continue
        tokens = [t for t in re.split(r"[^0-9A-Za-z\u4e00-\u9fff]+", key) if t]
        if tokens:
            keep_english.setdefault(tokens[-1], rule)

    conflicts: List[str] = []
    noise: List[str] = []
    for record in records.values():
        key = record.term.strip().lower()
        if not record.consistent or not record.cn:
            continue
        hit = curated.get(key)
        if hit is None and " " not in key:
            hit = keep_english.get(key)
        if hit is not None:
            curated_value = hit.replacement.strip()
            dynamic_value = record.cn.strip()
            # The curated entry often carries extra sense guidance around the same
            # rendering ("前线部署工程师 或 FDE模式，视语境而定"). That is a
            # refinement of the same answer, not a disagreement.
            if dynamic_value != curated_value and dynamic_value not in curated_value:
                conflicts.append(
                    f"{record.term}: dynamic scan says {record.cn!r}, "
                    f"{hit.origin} says {hit.replacement[:40]!r} "
                    f"({record.video_count} video(s))"
                )
        elif " " not in key and key in DYNAMIC_NOISE_WORDS:
            # Sentence-initial discourse markers leak through the candidate
            # extractor because they are capitalised in the transcript.
            noise.append(f"{record.term} -> {record.cn}")

    if conflicts:
        add("dynamic_vs_curated_conflict", "warning",
            "the per-video dynamic glossary contradicts the curated glossary; both "
            "reach the same prompt",
            [], conflicts[:20])
    if noise:
        add("dynamic_term_noise", "info",
            "single ordinary lowercase words recorded as terms; reject them with "
            "`term_memory.py reject <term>`",
            [], noise[:20])


def _lint_id_drift(rules: Sequence[Rule]) -> List[Finding]:
    """Fail when this compiled view disagrees with what the pipeline loads.

    Without this the lint could pass on a rule set the pipeline never sees.
    """
    try:
        import smart_translate
    except Exception as exc:  # pragma: no cover
        return [Finding("id_drift", "warning",
                        f"could not import smart_translate to cross-check ({exc})")]

    live = [(p, r, k) for p, r, k, _i in smart_translate.REGEX_RULES]
    compiled = [(r.pattern, r.replacement, r.stage)
                for r in rules if r.stage in ("asr", "term", "cleanup")
                and r.source == "HARD_CONSTRAINTS.md"]
    if live != compiled:
        only_live = [x for x in live if x not in compiled][:5]
        only_here = [x for x in compiled if x not in live][:5]
        return [Finding(
            "id_drift", "error",
            f"compiled {len(compiled)} regex rules but the pipeline loads {len(live)}",
            [], [f"pipeline only: {x}" for x in only_live]
                + [f"compiled only: {x}" for x in only_here],
        )]
    return []


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


def write_compiled(rules: Sequence[Rule], path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    payload = [asdict(r) for r in rules]
    for item in payload:
        item["passes"] = list(item["passes"])
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    lint_p = sub.add_parser("lint", help="report rule conflicts and dead rules")
    lint_p.add_argument("--corpus", nargs="*", default=None,
                        help="directories of real subtitles to measure hit rates against")
    lint_p.add_argument("--json", action="store_true", help="emit JSON instead of text")
    lint_p.add_argument("--max-severity", choices=("error", "warning", "info"), default="info")

    compile_p = sub.add_parser("compile", help="write the compiled rule library")
    compile_p.add_argument("-o", "--output",
                           default=os.path.join(CURRENT_DIR, "rules", "compiled_rules.json"))

    args = parser.parse_args(argv)
    rules = compile_rules()

    if args.command == "compile":
        write_compiled(rules, args.output)
        print(f"Wrote {len(rules)} rules to {args.output}")
        return 0

    findings = lint(rules, args.corpus)
    cutoff = SEVERITY_ORDER[args.max_severity]
    findings = [f for f in findings if SEVERITY_ORDER[f.severity] <= cutoff]
    findings.sort(key=lambda f: (SEVERITY_ORDER[f.severity], f.code))

    if args.json:
        print(json.dumps([asdict(f) for f in findings], ensure_ascii=False, indent=2))
    else:
        counts = {s: sum(1 for f in findings if f.severity == s) for s in SEVERITY_ORDER}
        print(f"Compiled {len(rules)} rules from {len({r.source for r in rules})} sources")
        for finding in findings:
            print(f"\n[{finding.severity.upper()}] {finding.code}")
            print(f"  {finding.message}")
            for line in finding.evidence[:8]:
                print(f"    {line}")
            if len(finding.evidence) > 8:
                print(f"    ... {len(finding.evidence) - 8} more")
        print(f"\n{counts['error']} error(s), {counts['warning']} warning(s), {counts['info']} info")

    return 1 if any(f.severity == "error" for f in findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
