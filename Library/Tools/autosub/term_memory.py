"""Cross-video memory for the per-video dynamic glossary.

``smart_translate.scan_source_terminology`` asks a model for the preferred
Chinese rendering of the key phrases in one video, injects the answer into the
prompt, and then throws it away. The next video that mentions the same phrase
pays for the same analysis again and may get a different answer, which is how
the same term ends up translated two ways across a channel.

This module keeps those observations in an append-only JSONL store and turns
them into two things the pipeline can use: a recurring-terms block for terms
that several videos agreed on, and an inconsistency report for terms they did
not.

Disable with ``AUTOSUB_TERM_MEMORY=0``.

Usage::

    python term_memory.py stats
    python term_memory.py list [--min-videos 3] [--inconsistent]
    python term_memory.py promote "Sovereign Alpha"
    python term_memory.py reject "Alpha"
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
# Overridable so a test or a smoke run cannot write into the real memory.
DEFAULT_STORE = os.environ.get(
    "AUTOSUB_TERM_MEMORY_STORE",
    os.path.join(CURRENT_DIR, "rules", "dynamic_terms.jsonl"),
)

# Matches the "- Term: 译法" lines that scan_source_terminology produces.
TERM_LINE_RE = re.compile(r"^-\s*(?P<term>[^:：]+)[:：]\s*(?P<cn>.+)$")

RECURRING_HEADER = (
    "\n### RECURRING TERMS (agreed across previous videos)\n"
    "These renderings were used in earlier videos of the same channel. "
    "Keep them consistent unless the current context clearly requires otherwise.\n"
)

# How many distinct videos must agree on a rendering before it is injected into
# a later prompt. Below this the term is still recorded, just not acted on.
DEFAULT_MIN_VIDEOS = 3


def enabled() -> bool:
    return os.environ.get("AUTOSUB_TERM_MEMORY", "1").strip().lower() not in {
        "0", "false", "no", "off",
    }


def normalize_term(term: str) -> str:
    return re.sub(r"\s+", " ", (term or "").strip())


def _key(term: str) -> str:
    return normalize_term(term).lower()


@dataclass
class TermRecord:
    term: str
    variants: Dict[str, List[str]] = field(default_factory=dict)  # cn -> [video ids]
    status: str = "observed"
    first_seen: str = ""
    last_seen: str = ""
    confirmed: bool = False   # a human settled this rendering during review
    last_cn: str = ""         # most recently recorded rendering

    @property
    def video_count(self) -> int:
        seen = set()
        for videos in self.variants.values():
            seen.update(videos)
        return len(seen)

    @property
    def consistent(self) -> bool:
        return len(self.variants) == 1

    @property
    def cn(self) -> Optional[str]:
        """The rendering to use, or None when the term is still contested.

        A human-confirmed term uses the latest rendering even when older scan
        observations disagree: the person settled it, so the earlier variants are
        history rather than a live conflict.
        """
        if self.consistent:
            return next(iter(self.variants))
        if self.confirmed and self.last_cn:
            return self.last_cn
        return None


def parse_glossary(glossary_text: str) -> List[Dict[str, str]]:
    """Pull (term, cn) pairs out of a dynamic glossary prompt block."""
    pairs = []
    for line in (glossary_text or "").splitlines():
        match = TERM_LINE_RE.match(line.strip())
        if not match:
            continue
        term = normalize_term(match.group("term"))
        cn = match.group("cn").strip()
        if term and cn:
            pairs.append({"term": term, "cn": cn})
    return pairs


def record_glossary(video: str, glossary_text: str,
                    store: Optional[str] = None) -> int:
    """Append one observation per term. Returns how many were written."""
    if not enabled():
        return 0
    store = store or DEFAULT_STORE
    pairs = parse_glossary(glossary_text)
    if not pairs:
        return 0
    known = load(store)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    written = 0
    try:
        os.makedirs(os.path.dirname(os.path.abspath(store)) or ".", exist_ok=True)
        with open(store, "a", encoding="utf-8") as handle:
            for pair in pairs:
                existing = known.get(_key(pair["term"]))
                # Re-running the same video should not inflate the video count,
                # and an identical repeat adds nothing to the history.
                if existing and pair["cn"] in existing.variants \
                        and video in existing.variants[pair["cn"]]:
                    continue
                handle.write(json.dumps({
                    "kind": "obs",
                    "term": pair["term"],
                    "cn": pair["cn"],
                    "video": video,
                    "ts": stamp,
                }, ensure_ascii=False) + "\n")
                written += 1
    except OSError:
        return 0
    return written


def record_review_term(term: str, cn: str, video: str = "",
                       store: Optional[str] = None,
                       note: str = "") -> bool:
    """Record a rendering a human settled during review.

    Unlike a scan observation this needs no corroboration from other videos
    before it is injected, because a person already decided it.
    """
    if not enabled():
        return False
    term = normalize_term(term)
    cn = (cn or "").strip()
    if not term or not cn:
        return False
    store = store or DEFAULT_STORE
    try:
        os.makedirs(os.path.dirname(os.path.abspath(store)) or ".", exist_ok=True)
        with open(store, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "kind": "obs",
                "term": term,
                "cn": cn,
                "video": video,
                "origin": "review",
                "note": note,
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }, ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True


def load(store: Optional[str] = None) -> Dict[str, TermRecord]:
    """Aggregate the append-only store into one record per term."""
    store = store or DEFAULT_STORE
    records: Dict[str, TermRecord] = {}
    if not os.path.exists(store):
        return records
    try:
        with open(store, "r", encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return records

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        term = normalize_term(entry.get("term", ""))
        if not term:
            continue
        key = _key(term)
        record = records.setdefault(key, TermRecord(term=term))
        stamp = entry.get("ts", "")
        if stamp:
            record.first_seen = min(record.first_seen or stamp, stamp)
            record.last_seen = max(record.last_seen or stamp, stamp)
        if entry.get("kind") == "status":
            record.status = entry.get("status", record.status)
        else:
            if entry.get("origin") == "review":
                record.confirmed = True
            if entry.get("cn"):
                record.last_cn = entry["cn"]
            videos = record.variants.setdefault(entry.get("cn", ""), [])
            video = entry.get("video", "")
            if video and video not in videos:
                videos.append(video)
    return records


def recurring(min_videos: int = DEFAULT_MIN_VIDEOS,
              store: Optional[str] = None) -> List[TermRecord]:
    """Terms safe to inject into a later prompt.

    Two ways in: several videos agreed on one rendering, or a human confirmed it
    during review. Rejected and already-promoted terms are excluded either way.

    An inconsistent term is deliberately excluded: injecting one of the two
    renderings would silently pick a side in a disagreement that a human should
    settle. Those surface through ``inconsistent`` instead.
    """
    store = store or DEFAULT_STORE
    out = []
    for record in load(store).values():
        if record.status in ("rejected", "promoted"):
            continue
        if record.confirmed:
            out.append(record)
            continue
        if not record.consistent or record.video_count < min_videos:
            continue
        out.append(record)
    out.sort(key=lambda r: (-r.video_count, r.term.lower()))
    return out


def inconsistent(store: Optional[str] = None) -> List[TermRecord]:
    """Terms that different videos translated differently and nobody has settled."""
    store = store or DEFAULT_STORE
    out = [
        r for r in load(store).values()
        if not r.consistent and r.status != "rejected" and not r.confirmed
    ]
    out.sort(key=lambda r: (-len(r.variants), r.term.lower()))
    return out


def render_recurring(min_videos: int = DEFAULT_MIN_VIDEOS,
                     store: Optional[str] = None,
                     exclude: Optional[Sequence[str]] = None) -> str:
    """Build the prompt block for recurring terms.

    ``exclude`` drops terms the current video's own scan already produced, so
    the prompt does not carry the same entry twice.
    """
    if not enabled():
        return ""
    store = store or DEFAULT_STORE
    skip = {_key(t) for t in (exclude or [])}
    rows = [r for r in recurring(min_videos, store) if _key(r.term) not in skip]
    rows = [r for r in rows if r.cn]
    if not rows:
        return ""
    body = "\n".join(f"- {r.term}: {r.cn}" for r in rows)
    return RECURRING_HEADER + body + "\n"


def set_status(term: str, status: str, store: Optional[str] = None) -> bool:
    if status not in ("observed", "promoted", "rejected"):
        raise ValueError(f"unknown status {status!r}")
    store = store or DEFAULT_STORE
    normalized = normalize_term(term)
    if not normalized:
        return False
    try:
        os.makedirs(os.path.dirname(os.path.abspath(store)) or ".", exist_ok=True)
        with open(store, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "kind": "status",
                "term": normalized,
                "status": status,
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }, ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--store", default=DEFAULT_STORE)
    sub = parser.add_subparsers(dest="command", required=True)

    stats_p = sub.add_parser("stats", help="summarise the store")
    stats_p.add_argument("--min-videos", type=int, default=DEFAULT_MIN_VIDEOS)

    list_p = sub.add_parser("list", help="list terms")
    list_p.add_argument("--min-videos", type=int, default=DEFAULT_MIN_VIDEOS)
    list_p.add_argument("--inconsistent", action="store_true")
    list_p.add_argument("--all", action="store_true")

    for name in ("promote", "reject"):
        p = sub.add_parser(name, help=f"mark a term as {name}d")
        p.add_argument("term")

    args = parser.parse_args(argv)
    records = load(args.store)

    if args.command == "stats":
        total = len(records)
        consistent = sum(1 for r in records.values() if r.consistent)
        recur = len(recurring(args.min_videos, args.store))
        print(f"terms observed        {total}")
        print(f"  consistent          {consistent}")
        print(f"  inconsistent        {total - consistent}")
        print(f"  recurring (>={args.min_videos})".ljust(24) + str(recur))
        print(f"  promoted            {sum(1 for r in records.values() if r.status == 'promoted')}")
        print(f"  rejected            {sum(1 for r in records.values() if r.status == 'rejected')}")
        print(f"store                 {args.store}")
        return 0

    if args.command == "list":
        if args.inconsistent:
            rows = inconsistent(args.store)
            for r in rows:
                print(f"{r.term}  ({r.video_count} videos)")
                for cn, videos in sorted(r.variants.items()):
                    print(f"    {cn}   <- {', '.join(videos[:4])}")
            if not rows:
                print("No inconsistent terms.")
            return 0
        rows = list(records.values()) if args.all else recurring(args.min_videos, args.store)
        for r in sorted(rows, key=lambda x: (-x.video_count, x.term.lower())):
            cn = r.cn or " / ".join(sorted(r.variants))
            print(f"{r.video_count:3d}  {r.term}  ->  {cn}  [{r.status}]")
        if not rows:
            print("Nothing to list yet.")
        return 0

    status = "promoted" if args.command == "promote" else "rejected"
    if set_status(args.term, status, args.store):
        print(f"Marked {normalize_term(args.term)!r} as {status}.")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
