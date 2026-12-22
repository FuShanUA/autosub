"""Data layer for the subtitle review surface.

This is the write-back half of the loop. Reading a subtitle, deciding it is
wrong, and typing a correction already happens; what was missing is anywhere for
that decision to go. Every action here lands in a durable artifact that the rest
of the toolchain reads:

* a verdict or an open code goes to ``<video>.review.jsonl``
* an accepted correction is written back into ``.cn.srt`` and ``.bi.srt``
* a settled term goes into the term memory, so the next video reuses it
* a corrected line can be appended to the golden set, so a future rule or prompt
  change that breaks it again fails the build

No UI code lives here. The Studio page and any future renderer both read this.
"""

from __future__ import annotations

import glob
import json
import os
import random
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.environ.get("AUTOSUB_TOOLS_DIR") or os.path.dirname(CURRENT_DIR)
for _path in (CURRENT_DIR, TOOLS_DIR, os.path.join(TOOLS_DIR, "common")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import srt_utils  # noqa: E402

try:
    from subtitle_audit import local_risk_reasons
except ImportError:  # pragma: no cover
    local_risk_reasons = None

VERDICT_PASS = "pass"
VERDICT_FAIL = "fail"
VERDICT_DEFER = "defer"
VERDICTS = (VERDICT_PASS, VERDICT_FAIL, VERDICT_DEFER)

# Binary tags rather than a rating scale. A 1-to-5 score on "quality" produces
# noisy labels and cannot be turned into an evaluator; a checked box can.
FAILURE_TAGS = (
    "术语错",
    "漏译",
    "错译",
    "AI 腔",
    "断句碎",
    "人称错",
    "残留英文",
    "其他",
)

# Risk reasons that mean "something is probably wrong" versus "worth a look".
HARD_RISK = (
    "missing Chinese translation",
    "missing English source",
    "numbers differ between source and translation",
    "English negation is absent in Chinese",
)

BUCKET_FAILURE = "failure"
BUCKET_UNCERTAIN = "uncertainty"
BUCKET_RANDOM = "random"


@dataclass
class ReviewBlock:
    index: str
    time: str
    en: str
    cn: str
    rules_pre: List[str] = field(default_factory=list)
    rules_post: List[str] = field(default_factory=list)
    model: str = ""
    rules_hash: str = ""
    risk: List[str] = field(default_factory=list)
    bucket: str = BUCKET_RANDOM
    verdict: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    note: str = ""
    fix: Optional[str] = None

    @property
    def reviewed(self) -> bool:
        """True once a reviewer has acted on the block.

        Typing a correction is a decision even without an explicit verdict, so
        it counts; otherwise the progress readout and the queue both keep
        resurfacing a line that was already fixed.
        """
        return self.verdict is not None or bool(self.fix)


def split_bilingual(lines: Sequence[str]) -> Tuple[str, str]:
    """Split a bilingual block's lines into its Chinese and English halves."""
    cn, en = [], []
    for line in lines:
        value = str(line).strip()
        if not value:
            continue
        if re.search(r"[\u3400-\u9fff]", value):
            cn.append(value)
        else:
            en.append(value)
    return " ".join(cn), " ".join(en)


def find_projects(roots: Sequence[str]) -> List[str]:
    """Directories under ``roots`` that hold a reviewable bilingual subtitle."""
    found = []
    for root in roots:
        # Project directories are named after video titles and routinely contain
        # square brackets ("... [UC28xyR3iwg]"), which glob reads as a character
        # class. Escape the root so the literal path is matched.
        pattern = os.path.join(glob.escape(root), "**", "*.bi.srt")
        for path in sorted(glob.glob(pattern, recursive=True)):
            directory = os.path.dirname(path)
            if directory not in found:
                found.append(directory)
    return found


class ReviewSession:
    """One video's review state."""

    def __init__(self, project_dir: str, stem: Optional[str] = None):
        self.dir = os.path.abspath(project_dir)
        self.stem = stem or self._detect_stem()
        self.bi_path = os.path.join(self.dir, f"{self.stem}.bi.srt") if self.stem else ""
        self.cn_path = os.path.join(self.dir, f"{self.stem}.cn.srt") if self.stem else ""
        self.en_path = os.path.join(self.dir, f"{self.stem}.en.srt") if self.stem else ""
        self.trace_path = os.path.join(self.dir, f"{self.stem}.trace.jsonl") if self.stem else ""
        self.review_path = os.path.join(self.dir, f"{self.stem}.review.jsonl") if self.stem else ""
        self.blocks: List[ReviewBlock] = []

    def _detect_stem(self) -> str:
        """The video stem, from whichever subtitle file is present.

        Uses listdir rather than glob: the directory name itself carries the
        video id in square brackets, and glob treats those as a character class
        and matches nothing.
        """
        try:
            names = sorted(os.listdir(self.dir))
        except OSError:
            return ""
        for suffix in (".bi.srt", ".cn.srt"):
            for name in names:
                if name.endswith(suffix):
                    return name[: -len(suffix)]
        return ""

    @property
    def available(self) -> bool:
        return bool(self.stem) and os.path.exists(self.bi_path or self.cn_path)

    # ------------------------------------------------------------------
    # loading
    # ------------------------------------------------------------------

    def load(self) -> List[ReviewBlock]:
        trace = self._load_trace()
        records = self._load_records()

        if self.bi_path and os.path.exists(self.bi_path):
            parsed = srt_utils.parse_srt(self.bi_path)
            pairs = []
            for block in parsed:
                cn, en = split_bilingual(block.get("lines", []))
                pairs.append((block.get("index", ""), block.get("time", ""), en, cn))
        else:
            pairs = self._load_paired()

        blocks = []
        for index, timing, en, cn in pairs:
            row = trace.get(index, {})
            block = ReviewBlock(
                index=index,
                time=timing,
                en=en,
                cn=cn,
                rules_pre=row.get("pre_rules") or [],
                rules_post=row.get("post_rules") or [],
                model=row.get("model", ""),
                rules_hash=row.get("rules_hash", ""),
            )
            block.risk = self._risk_for(block)
            record = records.get(index)
            if record:
                block.verdict = record.get("verdict")
                block.tags = record.get("tags") or []
                block.note = record.get("note", "")
                block.fix = record.get("fix")
            blocks.append(block)

        self.blocks = blocks
        self._assign_buckets()
        return blocks

    def _load_paired(self) -> List[Tuple[str, str, str, str]]:
        """Fall back to pairing .cn.srt with .en.srt by block index."""
        if not (os.path.exists(self.cn_path) and os.path.exists(self.en_path)):
            return []
        cn = {b.get("index", ""): b for b in srt_utils.parse_srt(self.cn_path)}
        en = {b.get("index", ""): b for b in srt_utils.parse_srt(self.en_path)}
        out = []
        for index in en:
            en_text = " ".join(l.strip() for l in en[index].get("lines", []) if l.strip())
            cn_block = cn.get(index, {})
            cn_text = " ".join(l.strip() for l in cn_block.get("lines", []) if l.strip())
            out.append((index, en[index].get("time", ""), en_text, cn_text))
        return out

    def _load_trace(self) -> Dict[str, Dict]:
        rows: Dict[str, Dict] = {}
        if not (self.trace_path and os.path.exists(self.trace_path)):
            return rows
        model = ""
        rules_hash = ""
        try:
            with open(self.trace_path, "r", encoding="utf-8") as handle:
                lines = handle.read().splitlines()
        except OSError:
            return rows
        for line in lines:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("kind") == "run_start":
                model = entry.get("model", "")
                rules_hash = (entry.get("rules") or {}).get("combined", "")
            elif entry.get("kind") == "block_translation":
                for row in entry.get("rows", []):
                    index = str(row.get("block", ""))
                    rows[index] = {
                        "pre_rules": row.get("pre_rules") or [],
                        "post_rules": row.get("post_rules") or [],
                        "model": model,
                        "rules_hash": rules_hash,
                    }
        return rows

    def _load_records(self) -> Dict[str, Dict]:
        """Latest record per block; the store is append-only so later wins."""
        records: Dict[str, Dict] = {}
        if not (self.review_path and os.path.exists(self.review_path)):
            return records
        try:
            with open(self.review_path, "r", encoding="utf-8") as handle:
                lines = handle.read().splitlines()
        except OSError:
            return records
        for line in lines:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            index = str(entry.get("index", ""))
            if index:
                records[index] = entry
        return records

    @staticmethod
    def _risk_for(block: ReviewBlock) -> List[str]:
        if local_risk_reasons is None:
            return []
        try:
            return local_risk_reasons(block.cn, block.en)
        except Exception:
            return []

    def _assign_buckets(self) -> None:
        for block in self.blocks:
            if block.rules_pre or block.rules_post:
                block.bucket = BUCKET_FAILURE
            elif any(r in HARD_RISK for r in block.risk):
                block.bucket = BUCKET_FAILURE
            elif block.risk:
                block.bucket = BUCKET_UNCERTAIN
            else:
                block.bucket = BUCKET_RANDOM

    # ------------------------------------------------------------------
    # queue
    # ------------------------------------------------------------------

    def queue(self, weights: Tuple[float, float, float] = (0.5, 0.3, 0.2),
              seed: int = 20261222, include_reviewed: bool = False) -> List[ReviewBlock]:
        """Order blocks for review.

        Half the queue is failure-driven (a rule touched the line, or a hard risk
        signal fired), three tenths is uncertainty (softer signals), and two
        tenths is random. The random slice is the only unbiased estimate of
        overall quality; without it a review session sees nothing but edge cases
        and the tool feels worse than it is.
        """
        pool = [b for b in self.blocks if include_reviewed or not b.reviewed]
        buckets = {
            BUCKET_FAILURE: [b for b in pool if b.bucket == BUCKET_FAILURE],
            BUCKET_UNCERTAIN: [b for b in pool if b.bucket == BUCKET_UNCERTAIN],
            BUCKET_RANDOM: [b for b in pool if b.bucket == BUCKET_RANDOM],
        }
        rng = random.Random(seed)
        for key in (BUCKET_UNCERTAIN, BUCKET_RANDOM):
            rng.shuffle(buckets[key])

        total = len(pool)
        quota = {
            BUCKET_FAILURE: total,
            BUCKET_UNCERTAIN: int(round(total * weights[1])),
            BUCKET_RANDOM: int(round(total * weights[2])),
        }
        ordered: List[ReviewBlock] = []
        seen = set()
        for key in (BUCKET_FAILURE, BUCKET_UNCERTAIN, BUCKET_RANDOM):
            for block in buckets[key][: quota[key]]:
                if block.index not in seen:
                    seen.add(block.index)
                    ordered.append(block)
        # Anything left over goes on the end rather than being dropped.
        for block in pool:
            if block.index not in seen:
                seen.add(block.index)
                ordered.append(block)
        return ordered

    def stats(self) -> Dict:
        counts = {BUCKET_FAILURE: 0, BUCKET_UNCERTAIN: 0, BUCKET_RANDOM: 0}
        for block in self.blocks:
            counts[block.bucket] = counts.get(block.bucket, 0) + 1
        reviewed = sum(1 for b in self.blocks if b.reviewed)
        fixes = sum(1 for b in self.blocks if b.fix and b.fix.strip() and b.fix.strip() != b.cn)
        return {
            "total": len(self.blocks),
            "reviewed": reviewed,
            "remaining": len(self.blocks) - reviewed,
            "fixes_pending": fixes,
            "buckets": counts,
            "stem": self.stem,
            "has_trace": bool(os.path.exists(self.trace_path)),
        }

    # ------------------------------------------------------------------
    # actions
    # ------------------------------------------------------------------

    def save_record(self, index: str, verdict: Optional[str] = None,
                    tags: Optional[Sequence[str]] = None, note: str = "",
                    fix: Optional[str] = None) -> Dict:
        """Append one review decision. Later records for a block supersede earlier
        ones, so a reviewer can change their mind without corrupting the history.
        """
        if verdict is not None and verdict not in VERDICTS:
            raise ValueError(f"unknown verdict {verdict!r}")
        block = next((b for b in self.blocks if b.index == str(index)), None)
        record = {
            "index": str(index),
            "verdict": verdict if verdict is not None else (block.verdict if block else None),
            "tags": list(tags) if tags is not None else (list(block.tags) if block else []),
            "note": note if note else (block.note if block else ""),
            "fix": fix if fix is not None else (block.fix if block else None),
            "en": block.en if block else "",
            "cn": block.cn if block else "",
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        try:
            with open(self.review_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            return record
        if block:
            block.verdict = record["verdict"]
            block.tags = record["tags"]
            block.note = record["note"]
            block.fix = record["fix"]
        return record

    def apply_fixes(self, dry_run: bool = False) -> Dict:
        """Write accepted corrections back into the subtitle files.

        Backs up each file once as ``.bak_review`` before touching it. The
        burned ``.bi.ass`` and the hardsub video are deliberately left alone:
        they are rebuilt by the normal pipeline, and silently regenerating a
        700 MB video from a review click is not a reasonable default.
        """
        pending = [
            b for b in self.blocks
            if b.fix and b.fix.strip() and b.fix.strip() != b.cn
        ]
        result = {"changed": len(pending), "files": [], "dry_run": dry_run,
                  "blocks": [b.index for b in pending]}
        if dry_run or not pending:
            return result

        replacements = {b.index: b.fix.strip() for b in pending}
        for path, bilingual in ((self.bi_path, True), (self.cn_path, False)):
            if not (path and os.path.exists(path)):
                continue
            blocks = srt_utils.parse_srt(path)
            touched = False
            for block in blocks:
                index = str(block.get("index", ""))
                if index not in replacements:
                    continue
                lines = block.get("lines", [])
                new_lines, done = [], False
                for line in lines:
                    is_cn = bool(re.search(r"[\u3400-\u9fff]", line))
                    if bilingual:
                        # In a bilingual block only the Chinese half is replaced.
                        if is_cn and not done:
                            new_lines.append(replacements[index])
                            done = True
                        else:
                            new_lines.append(line)
                    else:
                        if not done:
                            new_lines.append(replacements[index])
                            done = True
                        else:
                            new_lines.append(line)
                if new_lines != lines:
                    block["lines"] = new_lines
                    touched = True
            if not touched:
                continue
            backup = f"{path}.bak_review"
            if not os.path.exists(backup):
                shutil.copy2(path, backup)
            srt_utils.write_srt(blocks, path)
            result["files"].append(path)

        for block in pending:
            block.cn = block.fix.strip()
        return result

    def promote_term(self, term: str, cn: str, note: str = "") -> bool:
        """Send a settled rendering to the cross-video term memory."""
        import term_memory
        return term_memory.record_review_term(
            term, cn, video=self.stem or "", note=note,
        )

    def add_to_golden(self, index: str, failure_mode: str = "review_correction",
                      golden_path: Optional[str] = None) -> Optional[str]:
        """Lock a corrected line into the golden set as a regression test."""
        block = next((b for b in self.blocks if b.index == str(index)), None)
        if block is None:
            return None
        expected = (block.fix or block.cn or "").strip()
        if not expected:
            return None
        path = golden_path or os.path.join(CURRENT_DIR, "evals", "golden.jsonl")
        existing = set()
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    for line in handle:
                        try:
                            existing.add(json.loads(line).get("input"))
                        except json.JSONDecodeError:
                            continue
            except OSError:
                pass
        if expected in existing:
            return None

        tags = [t for t in block.tags if t in FAILURE_TAGS]
        case = {
            "id": f"review_{self.stem or 'video'}_{index}",
            "kind": "post_llm",
            "failure_mode": failure_mode if not tags else f"review_{tags[0]}",
            "input": expected,
            "expect": {"equals": expected},
            "origin": f"human review of {self.stem} block {index}"
                      + (f": {block.note}" if block.note else ""),
            "added": time.strftime("%Y-%m-%d"),
        }
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(case, ensure_ascii=False) + "\n")
        except OSError:
            return None
        return case["id"]


def open_session(project_dir: str, stem: Optional[str] = None) -> ReviewSession:
    session = ReviewSession(project_dir, stem)
    if session.available:
        session.load()
    return session
