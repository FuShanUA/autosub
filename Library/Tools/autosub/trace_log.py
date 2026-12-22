"""Append-only per-video trace for the translation pipeline.

The pipeline already deletes ``.translation_cache.json`` on success, so after a
run finishes there is no record of which model, which rule set or which glossary
produced any given subtitle line. That makes every later change to the rules a
blind edit: there is no way to tell whether a line came from the old rule set or
the new one, and no way to attribute a regression.

This module writes ``<video>.trace.jsonl`` alongside the subtitles. It is purely
observational. Nothing here feeds back into translation output, and every entry
point swallows its own errors so a tracing failure can never break a run.

Disable with ``AUTOSUB_TRACE=0``.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Dict, Iterable, List, Optional


def enabled() -> bool:
    return os.environ.get("AUTOSUB_TRACE", "1").strip().lower() not in {"0", "false", "no", "off"}


def hash_text(value: str) -> str:
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()[:16]


def hash_file(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()[:16]
    except OSError:
        return None


# Rule sources, relative to TOOLS_DIR unless absolute. Kept as a list of
# (label, relative_path) so the fingerprint names what changed rather than
# returning one opaque digest.
RULE_SOURCE_PATHS = (
    ("hard_constraints", os.path.join("common", "HARD_CONSTRAINTS.md")),
    ("humanizer_zh", os.path.join("humanizer-zh", "README.md")),
    ("verbalizer", os.path.join("verbalizer", "README.md")),
    ("subtranslator", os.path.join("subtranslator", "README.md")),
)

# Shared skills that live outside the autosub tree. Resolved against the
# directory three levels above TOOLS_DIR, mirroring load_skill_rules().
RULE_SOURCE_SHARED = (
    ("writing_style", os.path.join("WritingStyle", "README.md")),
    ("humanizer_zh_shared", os.path.join("humanizer-zh", "README.md")),
)

TERMS_YML_CANDIDATES = (
    os.path.join(os.path.expanduser("~"), "cc", "config", "terms.yml"),
)


def rules_fingerprint(tools_dir: str, extra: Optional[Dict[str, str]] = None) -> Dict:
    """Hash every rule source so a trace can be tied to the rules that produced it.

    ``extra`` carries in-memory sources that have no file of their own yet, such
    as the pre-built glossary string and the per-video dynamic glossary.
    """
    sources: Dict[str, Optional[str]] = {}
    shared_root = os.path.dirname(os.path.dirname(os.path.dirname(tools_dir)))

    for label, rel in RULE_SOURCE_PATHS:
        sources[label] = hash_file(os.path.join(tools_dir, rel))
    for label, rel in RULE_SOURCE_SHARED:
        if sources.get(label):
            continue
        sources[label] = hash_file(os.path.join(shared_root, rel))
    for candidate in TERMS_YML_CANDIDATES:
        digest = hash_file(candidate)
        if digest:
            sources["terms_yml"] = digest
            sources["terms_yml_path"] = candidate
            break
    else:
        sources["terms_yml"] = None

    # An absent source and an empty one must fingerprint identically, otherwise a
    # fully cached run (which never builds the pre-built glossary) would look
    # like a rule change when compared against a normal run.
    for label, value in (extra or {}).items():
        if value:
            sources[label] = hash_text(value)

    combined = hash_text(
        json.dumps(
            {k: v for k, v in sorted(sources.items()) if not k.endswith("_path")},
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return {"sources": sources, "combined": combined}


class TraceWriter:
    """Appends JSONL events to ``<base_path>.trace.jsonl``.

    A no-op when tracing is disabled or the file cannot be opened, so callers
    never need to guard.
    """

    def __init__(self, base_path: str, is_enabled: Optional[bool] = None):
        self.path = f"{base_path}.trace.jsonl"
        self.active = bool(enabled() if is_enabled is None else is_enabled)
        self._failed = False
        self._count = 0
        self._t0 = time.time()

    @property
    def count(self) -> int:
        return self._count

    def event(self, kind: str, **fields) -> None:
        if not self.active or self._failed:
            return
        record = {
            "kind": kind,
            "t": round(time.time() - self._t0, 3),
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        record.update(fields)
        try:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            self._count += 1
        except OSError:
            # Tracing must never take the pipeline down with it.
            self._failed = True

    def blocks(
        self,
        kind: str,
        rows: Iterable[Dict],
        chunk: int = 200,
    ) -> None:
        """Write many block-level rows, tolerating a partially written tail."""
        rows = list(rows)
        for i in range(0, len(rows), chunk):
            self.event(kind, count=len(rows[i:i + chunk]), rows=rows[i:i + chunk])


def summarize_rules_fired(rows: Iterable[Dict], key: str) -> List[Dict]:
    """Aggregate per-block fired-rule lists into {rule, hits, samples}."""
    tally: Dict[str, Dict] = {}
    for row in rows:
        for rule in row.get(key) or []:
            entry = tally.setdefault(rule, {"rule": rule, "hits": 0, "samples": []})
            entry["hits"] += 1
            if len(entry["samples"]) < 3:
                entry["samples"].append(row.get("block"))
    return sorted(tally.values(), key=lambda item: -item["hits"])
