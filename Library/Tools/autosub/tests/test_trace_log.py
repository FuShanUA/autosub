"""Tests for the per-video trace writer and the rule fingerprint."""

import json
import os
import sys
import tempfile
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
TOOLS_DIR = os.path.dirname(AUTOSUB_DIR)
for path in (AUTOSUB_DIR, TOOLS_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

import smart_translate  # noqa: E402
import trace_log  # noqa: E402


class FingerprintTests(unittest.TestCase):
    def test_fingerprint_covers_the_live_rule_sources(self):
        fp = trace_log.rules_fingerprint(TOOLS_DIR)
        self.assertIn("combined", fp)
        self.assertEqual(len(fp["combined"]), 16)
        self.assertIsNotNone(fp["sources"].get("hard_constraints"))

    def test_in_memory_sources_join_the_fingerprint(self):
        base = trace_log.rules_fingerprint(TOOLS_DIR)["combined"]
        with_extra = trace_log.rules_fingerprint(
            TOOLS_DIR, extra={"prebuilt_glossary": "- Qwen: 通义千问"}
        )
        self.assertIsNotNone(with_extra["sources"]["prebuilt_glossary"])
        self.assertNotEqual(base, with_extra["combined"])

    def test_empty_extra_source_does_not_change_the_fingerprint(self):
        base = trace_log.rules_fingerprint(TOOLS_DIR)["combined"]
        same = trace_log.rules_fingerprint(TOOLS_DIR, extra={"prebuilt_glossary": ""})
        self.assertNotIn("prebuilt_glossary", same["sources"])
        self.assertEqual(base, same["combined"])


class TraceWriterTests(unittest.TestCase):
    def test_events_are_appended_as_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            writer = trace_log.TraceWriter(os.path.join(tmp, "video"))
            writer.event("run_start", model="glm-5.2", block_count=3)
            writer.blocks("block_translation", [{"block": "1"}, {"block": "2"}])
            writer.event("run_end", status="ok")

            records = [
                json.loads(line)
                for line in open(writer.path, encoding="utf-8").read().splitlines()
            ]
        self.assertEqual([r["kind"] for r in records],
                         ["run_start", "block_translation", "run_end"])
        self.assertEqual(records[0]["model"], "glm-5.2")
        self.assertEqual(len(records[1]["rows"]), 2)

    def test_disabled_writer_creates_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            writer = trace_log.TraceWriter(os.path.join(tmp, "video"), is_enabled=False)
            writer.event("run_start")
            self.assertFalse(os.path.exists(writer.path))
            self.assertEqual(writer.count, 0)

    def test_env_flag_disables_tracing(self):
        previous = os.environ.get("AUTOSUB_TRACE")
        os.environ["AUTOSUB_TRACE"] = "0"
        try:
            self.assertFalse(trace_log.enabled())
        finally:
            if previous is None:
                os.environ.pop("AUTOSUB_TRACE", None)
            else:
                os.environ["AUTOSUB_TRACE"] = previous

    def test_unwritable_path_is_swallowed(self):
        # Tracing must never take a translation run down with it.
        writer = trace_log.TraceWriter("/nonexistent-dir/video")
        writer.event("run_start")
        writer.event("run_end")
        self.assertEqual(writer.count, 0)


class RuleAttributionTests(unittest.TestCase):
    def test_trace_argument_records_the_rules_that_fired(self):
        fired = []
        out = smart_translate.humanize_text(
            "Cloud Code is fast, and that means cost goes down.",
            is_source=True,
            trace=fired,
        )
        self.assertEqual(out, "Claude Code is fast, and that means cost goes down.")
        self.assertEqual(fired, ["claude_asr_fix_conservative"])

    def test_trace_argument_does_not_change_the_output(self):
        for text, is_source in (
            ("最重要的不是绝对天资，而是对天资的管理，", False),
            ("这意味着成本会下降", False),
            ("The WHERE clause is missing a filter", True),
        ):
            with_trace = []
            self.assertEqual(
                smart_translate.humanize_text(text, is_source=is_source, trace=with_trace),
                smart_translate.humanize_text(text, is_source=is_source),
            )

    def test_summarize_rules_fired_counts_and_samples(self):
        rows = [
            {"block": "1", "post_rules": ["ban_意味着"]},
            {"block": "2", "post_rules": ["ban_意味着", "comma_normalization"]},
            {"block": "3", "post_rules": []},
        ]
        summary = trace_log.summarize_rules_fired(rows, "post_rules")
        self.assertEqual(summary[0]["rule"], "ban_意味着")
        self.assertEqual(summary[0]["hits"], 2)
        self.assertEqual(summary[0]["samples"], ["1", "2"])
        self.assertEqual(summary[1]["rule"], "comma_normalization")


if __name__ == "__main__":
    unittest.main()
