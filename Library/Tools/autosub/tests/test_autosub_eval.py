"""Tests for the golden-set runner, including the shipped golden set itself."""

import json
import os
import sys
import tempfile
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
TOOLS_DIR = os.path.dirname(AUTOSUB_DIR)
for path in (AUTOSUB_DIR, TOOLS_DIR, os.path.join(TOOLS_DIR, "common")):
    if path not in sys.path:
        sys.path.insert(0, path)

import autosub_eval  # noqa: E402


def write_golden(cases):
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".jsonl", delete=False, encoding="utf-8"
    )
    for case in cases:
        handle.write(json.dumps(case, ensure_ascii=False) + "\n")
    handle.close()
    return handle.name


class AssertionTests(unittest.TestCase):
    def test_equals(self):
        self.assertIsNone(autosub_eval._check_assertion("abc", {"equals": "abc"}))
        self.assertIsNotNone(autosub_eval._check_assertion("abd", {"equals": "abc"}))

    def test_contains_and_not_contains(self):
        self.assertIsNone(autosub_eval._check_assertion("前线部署工程师", {"contains": ["前线"]}))
        self.assertIsNotNone(autosub_eval._check_assertion("工程师", {"contains": ["前线"]}))
        self.assertIsNotNone(autosub_eval._check_assertion("abc", {"not_contains": ["b"]}))

    def test_matches(self):
        self.assertIsNone(autosub_eval._check_assertion("Claude Code", {"matches": [r"^Claude"]}))
        self.assertIsNotNone(autosub_eval._check_assertion("Cloud Code", {"matches": [r"^Claude"]}))


class RunnerTests(unittest.TestCase):
    def test_failing_case_blocks(self):
        path = write_golden([{
            "id": "bad", "kind": "post_llm", "failure_mode": "x",
            "input": "综上所述，我们应该重新看这个问题",
            "expect": {"equals": "综上所述，我们应该重新看这个问题"},
        }])
        try:
            results = autosub_eval.run(path)
        finally:
            os.unlink(path)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["blocking"])

    def test_known_fail_does_not_block(self):
        path = write_golden([{
            "id": "known", "kind": "post_llm", "failure_mode": "x", "status": "known_fail",
            # Deliberately unsatisfiable. This used to assert against a real
            # defect (the glossary annotation the cleanup stage deleted); once
            # that was fixed the case started passing and the test broke. A
            # known_fail test needs a fixture that cannot be fixed by accident.
            "input": "技能 (Skills)", "expect": {"equals": "不可能相等的输出"},
        }])
        try:
            results = autosub_eval.run(path)
        finally:
            os.unlink(path)
        self.assertFalse(results[0]["passed"])
        self.assertFalse(results[0]["blocking"])
        self.assertTrue(results[0]["expected_fail"])

    def test_stale_known_fail_tag_is_surfaced(self):
        path = write_golden([{
            "id": "fixed", "kind": "post_llm", "failure_mode": "x", "status": "known_fail",
            "input": "技能 (Skills)", "expect": {"equals": "技能 (Skills)"},
        }])
        try:
            results = autosub_eval.run(path)
        finally:
            os.unlink(path)
        self.assertTrue(results[0]["passed"])
        self.assertTrue(results[0]["stale_tag"])

    def test_llm_judge_cases_are_skipped_without_the_flag(self):
        path = write_golden([{
            "id": "judge", "kind": "llm_judge", "failure_mode": "x", "input": "随便",
        }])
        try:
            results = autosub_eval.run(path, with_llm=False)
        finally:
            os.unlink(path)
        self.assertEqual(results, [])


class ShippedGoldenSetTests(unittest.TestCase):
    """The shipped golden set is itself part of the build."""

    @classmethod
    def setUpClass(cls):
        cls.cases = autosub_eval.load_golden()
        cls.results = autosub_eval.run()

    def test_golden_set_is_not_empty(self):
        self.assertGreaterEqual(len(self.cases), 20)

    def test_ids_are_unique(self):
        ids = [c["id"] for c in self.cases]
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_case_declares_a_failure_mode(self):
        missing = [c["id"] for c in self.cases if not c.get("failure_mode")]
        self.assertEqual(missing, [])

    def test_no_blocking_failures(self):
        blocking = [(r["id"], r["reason"]) for r in self.results if r.get("blocking")]
        self.assertEqual(blocking, [], "the golden set regressed")

    def test_no_leakage_into_prompt_content(self):
        self.assertEqual(autosub_eval.check_leakage(), [])


if __name__ == "__main__":
    unittest.main()
