"""Golden-set regression runner for the subtitle pipeline.

This is the CI half of the loop described in
``designs/autosub-evals-loop/proposal.md``. A golden case is a real input plus
an assertion about what the pipeline must do with it. Cases come from published
subtitles that were manually corrected, from defects found in the rule set, and
from ``sample``, which proposes unchanged-pass-through lines from a real corpus
as regression ballast.

The deterministic checks need no network and run in well under a second, so
they can gate every rule or prompt edit. The LLM-judged checks are opt-in.

Usage::

    python autosub_eval.py run                     # deterministic golden set
    python autosub_eval.py run --json
    python autosub_eval.py sample --corpus ~/cc/Projects --n 40
    python autosub_eval.py leakage                 # golden inputs vs prompt text
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
from typing import Dict, List, Optional, Sequence

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.environ.get("AUTOSUB_TOOLS_DIR") or os.path.dirname(CURRENT_DIR)
DEFAULT_GOLDEN = os.path.join(CURRENT_DIR, "evals", "golden.jsonl")

for path in (CURRENT_DIR, TOOLS_DIR, os.path.join(TOOLS_DIR, "common")):
    if path not in sys.path:
        sys.path.insert(0, path)


# --------------------------------------------------------------------------
# golden set
# --------------------------------------------------------------------------

def load_golden(path: str = DEFAULT_GOLDEN) -> List[Dict]:
    cases: List[Dict] = []
    if not os.path.exists(path):
        return cases
    with open(path, "r", encoding="utf-8") as handle:
        for lineno, line in enumerate(handle, 1):
            line = line.strip()
            if not line or line.startswith("//"):
                continue
            try:
                case = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{path}:{lineno}: bad JSON ({exc})")
            case.setdefault("id", f"line{lineno}")
            cases.append(case)
    return cases


def _annotate(case: Dict, result: Dict) -> Dict:
    """Mark whether a failure should block.

    A case tagged ``known_fail`` documents a defect that is understood but not
    yet fixed, so the suite can still gate changes. When such a case starts
    passing that is worth surfacing, because the tag is now stale.
    """
    expected_fail = case.get("status") == "known_fail"
    result["expected_fail"] = expected_fail
    result["blocking"] = not result["passed"] and not expected_fail
    if expected_fail and result["passed"]:
        result["stale_tag"] = True
    return result


def _check_assertion(text: str, expect: Dict) -> Optional[str]:
    """Return None when the assertion holds, otherwise why it failed."""
    if "equals" in expect and text != expect["equals"]:
        return f"expected {expect['equals']!r}, got {text!r}"
    for needle in expect.get("contains", []):
        if needle not in text:
            return f"expected output to contain {needle!r}, got {text!r}"
    for needle in expect.get("not_contains", []):
        if needle in text:
            return f"expected output not to contain {needle!r}, got {text!r}"
    for pattern in expect.get("matches", []):
        if not re.search(pattern, text):
            return f"expected output to match {pattern!r}, got {text!r}"
    return None


def run_case(case: Dict) -> Dict:
    """Execute one golden case and return a result record."""
    import smart_translate

    kind = case.get("kind", "post_llm")
    text = case.get("input", "")
    result = {
        "id": case["id"],
        "kind": kind,
        "failure_mode": case.get("failure_mode", "unspecified"),
        "passed": False,
        "reason": None,
        "output": None,
    }

    if kind == "pre_llm":
        output = smart_translate.humanize_text(text, is_source=True)
    elif kind == "post_llm":
        output = smart_translate.humanize_text(text, is_source=False)
    elif kind == "rule_set":
        # Assertions about the loaded rule table rather than about a string.
        output = ""
        result["passed"] = _check_rule_set(case) is None
        result["reason"] = _check_rule_set(case)
        return result
    elif kind == "glossary":
        output = ""
        result["reason"] = _check_glossary(case)
        result["passed"] = result["reason"] is None
        return result
    elif kind == "glossary_scope":
        output = ""
        result["reason"] = _check_glossary_scope(case)
        result["passed"] = result["reason"] is None
        return result
    else:
        result["reason"] = f"unknown kind {kind!r}"
        return result

    result["output"] = output
    result["reason"] = _check_assertion(output, case.get("expect", {}))
    result["passed"] = result["reason"] is None
    return result


def _check_rule_set(case: Dict) -> Optional[str]:
    import smart_translate

    want = case.get("expect", {})
    rules = smart_translate.REGEX_RULES
    if want.get("no_pattern"):
        hits = [r for r in rules if r[0] == want["no_pattern"]]
        if hits:
            return f"pattern {want['no_pattern']!r} is still loaded ({len(hits)}x)"
    if want.get("max_rules") is not None and len(rules) > want["max_rules"]:
        return f"rule count {len(rules)} exceeds {want['max_rules']}"
    if want.get("no_greedy_empty"):
        bad = [r[3] for r in rules if ".*" in r[0] and r[1] == ""]
        if bad:
            return f"greedy patterns with empty replacement: {bad}"
    return None


def _check_glossary(case: Dict) -> Optional[str]:
    import rules_lib

    want = case.get("expect", {})
    rules = rules_lib.compile_rules()
    term = want.get("term")
    matches = [r for r in rules if r.stage == "glossary" and r.pattern == term]
    if not matches:
        return f"no glossary entry for {term!r}"
    if want.get("equals") is not None:
        values = {r.replacement for r in matches}
        if want["equals"] not in values:
            return f"glossary {term!r} is {sorted(values)}, expected {want['equals']!r}"
    return None


def _check_glossary_scope(case: Dict) -> Optional[str]:
    """Assert what the domain filter injects into the prompt and what it drops."""
    import rules_lib

    want = case.get("expect", {})
    rendered = rules_lib.render_terms_glossary(want.get("domains"))
    text = rendered["text"]
    dropped = {d["term"] for d in rendered["dropped"]}

    if not text:
        return "terms.yml produced an empty glossary block"
    if want.get("matches_load_terms"):
        try:
            import common_utils
        except ImportError:
            return None
        live = common_utils.load_terms()
        if text != live:
            return ("unfiltered render is not byte-identical to "
                    "common_utils.load_terms(); the prompt would drift")
    for needle in want.get("contains", []):
        if needle not in text:
            return f"expected the rendered glossary to contain {needle!r}"
    for needle in want.get("not_contains", []):
        if needle in text:
            return f"expected the rendered glossary not to contain {needle!r}"
    for term in want.get("dropped", []):
        if term not in dropped:
            return f"expected {term!r} to be dropped, dropped set is {sorted(dropped)}"
    for term in want.get("not_dropped", []):
        if term in dropped:
            return f"expected {term!r} to survive the domain filter"
    return None


def run(golden_path: str = DEFAULT_GOLDEN, with_llm: bool = False) -> List[Dict]:
    cases = load_golden(golden_path)
    # llm_judge cases need network and a judge model, so the deterministic pass
    # skips them entirely rather than reporting them as failures.
    deterministic = [c for c in cases if c.get("kind") != "llm_judge"]
    results = [_annotate(case, run_case(case)) for case in deterministic]
    if with_llm:
        results.extend(_annotate(c, r) for c, r in zip(
            [c for c in cases if c.get("kind") == "llm_judge"],
            _run_llm_cases(cases),
        ))
    return results


def _run_llm_cases(cases: Sequence[Dict]) -> List[Dict]:
    """LLM-as-judge cases. Binary Pass/Fail, one failure mode per case."""
    judged = [c for c in cases if c.get("kind") == "llm_judge"]
    if not judged:
        return []
    try:
        from llm_utils import get_client
        client = get_client()
    except Exception as exc:
        return [{"id": c["id"], "kind": "llm_judge", "failure_mode": c.get("failure_mode"),
                 "passed": False, "reason": f"judge unavailable: {exc}", "output": None}
                for c in judged]

    results = []
    for case in judged:
        prompt = _judge_prompt(case)
        try:
            raw = client.chat(prompt, model=case.get("model", "glm-5.2"))
        except Exception as exc:
            results.append({"id": case["id"], "kind": "llm_judge",
                            "failure_mode": case.get("failure_mode"),
                            "passed": False, "reason": f"judge call failed: {exc}",
                            "output": None})
            continue
        verdict = _parse_verdict(raw)
        results.append({
            "id": case["id"], "kind": "llm_judge",
            "failure_mode": case.get("failure_mode"),
            "passed": verdict.get("answer") == "Pass",
            "reason": verdict.get("reasoning"),
            "output": raw[:400] if raw else None,
        })
    return results


def _judge_prompt(case: Dict) -> str:
    return f"""You are an expert evaluator for Chinese subtitles translated from English.

Your Task: decide whether the translated subtitle line satisfies one criterion.

Evaluation Criterion: {case.get("criterion", "faithfulness")}

Definition of Pass/Fail:
- Fail: {case.get("fail_when", "the criterion is violated")}
- Pass: the criterion is satisfied

Output Format: a JSON object with two keys, "reasoning" (one or two sentences)
and "answer" (either "Pass" or "Fail").

Source (English): {case.get("source", "")}
Translation (Chinese): {case.get("input", "")}

Your JSON Evaluation:"""


def _parse_verdict(raw: Optional[str]) -> Dict:
    if not raw:
        return {"answer": "Fail", "reasoning": "empty judge response"}
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        return {"answer": "Fail", "reasoning": f"unparseable judge response: {raw[:120]}"}
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return {"answer": "Fail", "reasoning": f"invalid JSON from judge: {match.group(0)[:120]}"}


# --------------------------------------------------------------------------
# sampling and leakage
# --------------------------------------------------------------------------

def sample_cases(roots: Sequence[str], count: int, seed: int = 20261222) -> List[Dict]:
    """Propose regression cases from real published translations.

    Only lines that currently pass through post-processing unchanged are
    offered, so accepting a case locks in behaviour that is already correct.
    A line the pipeline rewrites is more interesting but needs a human decision
    about which side is right, so those are reported separately.
    """
    import smart_translate

    stable, rewritten = [], []
    seen = set()
    for root in roots:
        for path in sorted(_iter_cn_files(root)):
            base = os.path.basename(path)
            for line in _srt_text_lines(path):
                if not re.search(r"[\u4e00-\u9fff]", line) or line in seen:
                    continue
                seen.add(line)
                out = smart_translate.humanize_text(line, is_source=False)
                if out == line:
                    stable.append((base, line))
                else:
                    rewritten.append((base, line, out))

    rng = random.Random(seed)
    picked = rng.sample(stable, min(count, len(stable))) if stable else []
    cases = [{
        "id": f"corpus_stable_{i:03d}",
        "kind": "post_llm",
        "failure_mode": "post_processing_altered_good_output",
        "input": line,
        "expect": {"equals": line},
        "origin": base,
    } for i, (base, line) in enumerate(picked)]

    print(f"stable lines available: {len(stable)}", file=sys.stderr)
    print(f"lines the pipeline rewrites: {len(rewritten)}", file=sys.stderr)
    for base, line, out in rewritten[:15]:
        print(f"  REVIEW {base}\n    in  {line[:70]}\n    out {out[:70]}", file=sys.stderr)
    return cases


def _iter_cn_files(root: str):
    import glob
    for path in glob.glob(os.path.join(root, "**", "*.cn.srt"), recursive=True):
        yield path


def _srt_text_lines(path: str):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return
    for block in text.split("\n\n"):
        for line in block.split("\n"):
            line = line.strip()
            if line and "-->" not in line and not line.isdigit():
                yield line


def check_leakage(golden_path: str = DEFAULT_GOLDEN) -> List[Dict]:
    """Flag golden inputs that also appear in prompt content.

    A case the model was shown as an example cannot measure generalisation, so
    the book recommends diffing the golden set against prompt text on every
    change rather than trusting anyone to remember.
    """
    import smart_translate

    prompt_text = smart_translate.PREBUILT_GLOSSARY or ""
    for name in ("HUMANIZER_RULES", "VERBALIZER_RULES", "SUBTRANSLATOR_RULES",
                 "LEADER_TITLE_CONSTRAINT"):
        value = getattr(smart_translate, name, "") or ""
        prompt_text += "\n" + value

    leaks = []
    for case in load_golden(golden_path):
        needle = (case.get("input") or "").strip()
        if len(needle) >= 12 and needle in prompt_text:
            leaks.append({"id": case["id"], "input": needle[:80]})
    return leaks


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="run the golden set")
    run_p.add_argument("--golden", default=DEFAULT_GOLDEN)
    run_p.add_argument("--json", action="store_true")
    run_p.add_argument("--with-llm", action="store_true",
                       help="also run llm_judge cases (needs network)")

    sample_p = sub.add_parser("sample", help="propose regression cases from a corpus")
    sample_p.add_argument("--corpus", nargs="+", required=True)
    sample_p.add_argument("--n", type=int, default=40)
    sample_p.add_argument("-o", "--output", help="append to this JSONL instead of stdout")

    leak_p = sub.add_parser("leakage", help="golden inputs that also appear in prompt text")
    leak_p.add_argument("--golden", default=DEFAULT_GOLDEN)

    args = parser.parse_args(argv)

    if args.command == "sample":
        cases = sample_cases(args.corpus, args.n)
        payload = "\n".join(json.dumps(c, ensure_ascii=False) for c in cases)
        if args.output:
            mode = "a" if os.path.exists(args.output) else "w"
            with open(args.output, mode, encoding="utf-8") as handle:
                handle.write(payload + "\n")
            print(f"Appended {len(cases)} cases to {args.output}", file=sys.stderr)
        else:
            print(payload)
        return 0

    if args.command == "leakage":
        leaks = check_leakage(args.golden)
        if not leaks:
            print("No golden input appears in prompt content.")
            return 0
        for leak in leaks:
            print(f"LEAK {leak['id']}: {leak['input']}")
        return 1

    results = run(args.golden, with_llm=args.with_llm)
    failed = [r for r in results if r.get("blocking")]
    known = [r for r in results if r.get("expected_fail") and not r["passed"]]
    stale = [r for r in results if r.get("stale_tag")]

    if args.json:
        print(json.dumps({"total": len(results), "failed": len(failed),
                          "known_fail": len(known), "stale_tag": len(stale),
                          "results": results}, ensure_ascii=False, indent=2))
    else:
        by_mode: Dict[str, List[Dict]] = {}
        for r in results:
            by_mode.setdefault(r["failure_mode"], []).append(r)
        for mode in sorted(by_mode):
            group = by_mode[mode]
            ok = sum(1 for r in group if r["passed"])
            print(f"{mode:42s} {ok}/{len(group)}")
        for r in failed:
            print(f"\nFAIL {r['id']} [{r['failure_mode']}]")
            print(f"  {r['reason']}")
        for r in known:
            print(f"\nKNOWN FAIL {r['id']} [{r['failure_mode']}]")
            print(f"  {r['reason']}")
        for r in stale:
            print(f"\nNOW PASSING {r['id']}: remove the known_fail tag")
        print(f"\n{len(results) - len(failed) - len(known)}/{len(results)} passed"
              f", {len(known)} known fail, {len(failed)} blocking")

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
