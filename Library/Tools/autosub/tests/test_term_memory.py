"""Tests for the cross-video dynamic glossary memory."""

import json
import os
import sys
import tempfile
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import term_memory  # noqa: E402


def glossary(*pairs):
    body = "\n".join(f"- {term}: {cn}" for term, cn in pairs)
    return "\n### DYNAMIC GLOSSARY (from source text analysis)\n" + body


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = os.path.join(self.tmp.name, "dynamic_terms.jsonl")
        self.addCleanup(self.tmp.cleanup)

    def test_parses_the_dynamic_glossary_block(self):
        pairs = term_memory.parse_glossary(glossary(
            ("Sovereign Alpha", "主权阿尔法"),
            ("Ontology", "本体"),
        ))
        self.assertEqual(pairs, [
            {"term": "Sovereign Alpha", "cn": "主权阿尔法"},
            {"term": "Ontology", "cn": "本体"},
        ])

    def test_ignores_header_and_blank_lines(self):
        self.assertEqual(term_memory.parse_glossary(""), [])
        self.assertEqual(
            term_memory.parse_glossary("### DYNAMIC GLOSSARY\n\nnot a term line\n"),
            [],
        )

    def test_rerunning_the_same_video_does_not_inflate_the_count(self):
        text = glossary(("Sovereign Alpha", "主权阿尔法"))
        self.assertEqual(term_memory.record_glossary("vidA", text, self.store), 1)
        self.assertEqual(term_memory.record_glossary("vidA", text, self.store), 0)
        record = term_memory.load(self.store)["sovereign alpha"]
        self.assertEqual(record.video_count, 1)

    def test_consistent_term_across_videos_becomes_recurring(self):
        for video in ("vidA", "vidB", "vidC"):
            term_memory.record_glossary(
                video, glossary(("Sovereign Alpha", "主权阿尔法")), self.store
            )
        recurring = term_memory.recurring(3, self.store)
        self.assertEqual([r.term for r in recurring], ["Sovereign Alpha"])
        self.assertEqual(recurring[0].cn, "主权阿尔法")

    def test_below_the_threshold_is_not_recurring(self):
        for video in ("vidA", "vidB"):
            term_memory.record_glossary(
                video, glossary(("Sovereign Alpha", "主权阿尔法")), self.store
            )
        self.assertEqual(term_memory.recurring(3, self.store), [])

    def test_inconsistent_term_is_reported_and_not_injected(self):
        # A term two videos rendered differently is a disagreement a human
        # should settle, so injecting either side would silently pick one.
        term_memory.record_glossary("vidA", glossary(("Ontology", "本体")), self.store)
        term_memory.record_glossary("vidB", glossary(("Ontology", "本体论")), self.store)
        term_memory.record_glossary("vidC", glossary(("Ontology", "本体")), self.store)

        conflicts = term_memory.inconsistent(self.store)
        self.assertEqual([r.term for r in conflicts], ["Ontology"])
        self.assertEqual(sorted(conflicts[0].variants), ["本体", "本体论"])
        self.assertEqual(term_memory.recurring(3, self.store), [])
        self.assertEqual(term_memory.render_recurring(3, self.store), "")

    def test_render_excludes_terms_the_current_scan_already_produced(self):
        for video in ("vidA", "vidB", "vidC"):
            term_memory.record_glossary(
                video,
                glossary(("Sovereign Alpha", "主权阿尔法"), ("Ontology", "本体")),
                self.store,
            )
        full = term_memory.render_recurring(3, self.store)
        self.assertIn("Sovereign Alpha", full)
        self.assertIn("Ontology", full)

        trimmed = term_memory.render_recurring(3, self.store, exclude=["Ontology"])
        self.assertIn("Sovereign Alpha", trimmed)
        self.assertNotIn("Ontology", trimmed)

        everything = term_memory.render_recurring(
            3, self.store, exclude=["Ontology", "Sovereign Alpha"]
        )
        self.assertEqual(everything, "")

    def test_reject_removes_a_term_from_injection(self):
        for video in ("vidA", "vidB", "vidC"):
            term_memory.record_glossary(
                video, glossary(("Sovereign Alpha", "主权阿尔法")), self.store
            )
        self.assertTrue(term_memory.set_status("Sovereign Alpha", "rejected", self.store))
        self.assertEqual(term_memory.recurring(3, self.store), [])
        self.assertEqual(term_memory.load(self.store)["sovereign alpha"].status, "rejected")

    def test_promoted_terms_are_not_reinjected(self):
        # A promoted term belongs in the permanent glossary, so injecting it
        # from memory as well would duplicate the entry in the prompt.
        for video in ("vidA", "vidB", "vidC"):
            term_memory.record_glossary(
                video, glossary(("Sovereign Alpha", "主权阿尔法")), self.store
            )
        term_memory.set_status("Sovereign Alpha", "promoted", self.store)
        self.assertEqual(term_memory.recurring(3, self.store), [])

    def test_set_status_rejects_unknown_values(self):
        with self.assertRaises(ValueError):
            term_memory.set_status("X", "archived", self.store)

    def test_load_tolerates_a_corrupt_line(self):
        term_memory.record_glossary("vidA", glossary(("Ontology", "本体")), self.store)
        with open(self.store, "a", encoding="utf-8") as handle:
            handle.write("{not json\n")
        term_memory.record_glossary("vidB", glossary(("Ontology", "本体")), self.store)
        record = term_memory.load(self.store)["ontology"]
        self.assertEqual(record.video_count, 2)

    def test_missing_store_is_empty_not_an_error(self):
        self.assertEqual(term_memory.load(os.path.join(self.tmp.name, "nope.jsonl")), {})
        self.assertEqual(term_memory.recurring(3, os.path.join(self.tmp.name, "nope.jsonl")), [])

    def test_env_flag_disables_recording(self):
        previous = os.environ.get("AUTOSUB_TERM_MEMORY")
        os.environ["AUTOSUB_TERM_MEMORY"] = "0"
        try:
            self.assertFalse(term_memory.enabled())
            self.assertEqual(
                term_memory.record_glossary(
                    "vidA", glossary(("Ontology", "本体")), self.store
                ),
                0,
            )
            self.assertEqual(term_memory.render_recurring(3, self.store), "")
            self.assertFalse(os.path.exists(self.store))
        finally:
            if previous is None:
                os.environ.pop("AUTOSUB_TERM_MEMORY", None)
            else:
                os.environ["AUTOSUB_TERM_MEMORY"] = previous

    def test_term_key_is_case_and_whitespace_insensitive(self):
        term_memory.record_glossary("vidA", glossary(("Sovereign  Alpha", "主权阿尔法")), self.store)
        term_memory.record_glossary("vidB", glossary(("sovereign alpha", "主权阿尔法")), self.store)
        record = term_memory.load(self.store)["sovereign alpha"]
        self.assertEqual(record.video_count, 2)
        self.assertTrue(record.consistent)


if __name__ == "__main__":
    unittest.main()
