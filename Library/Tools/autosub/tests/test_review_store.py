"""Tests for the review data layer: loading, queueing, and the write-back paths."""

import json
import os
import shutil
import sys
import tempfile
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
TOOLS_DIR = os.path.dirname(AUTOSUB_DIR)
for path in (AUTOSUB_DIR, TOOLS_DIR, os.path.join(TOOLS_DIR, "common")):
    if path not in sys.path:
        sys.path.insert(0, path)

import review_store  # noqa: E402

BI_SRT = """1
00:00:00,000 --> 00:00:03,000
这是第一句中文
This is the first line

2
00:00:03,000 --> 00:00:07,000
这是第二句中文
The numbers are 4,500 here

3
00:00:07,000 --> 00:00:11,000
数字是 4500
It is not a bug, it is a design choice

4
00:00:11,000 --> 00:00:15,000
这是第四句中文
This is the fourth line
"""

TRACE = [
    {"kind": "run_start", "model": "glm-5.2",
     "rules": {"combined": "abc123def456abc1"}},
    {"kind": "block_translation", "rows": [
        {"block": "2", "pre_rules": [], "post_rules": ["space_after_comma"]},
        {"block": "3", "pre_rules": ["claude_asr_fix_conservative"], "post_rules": []},
    ]},
]


class ProjectFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # Square brackets in the directory name are the real case: project
        # folders are named after video titles and glob treats them as a
        # character class.
        self.dir = os.path.join(self.tmp.name, "Some Video [AbCd1234] [1080p]")
        os.makedirs(self.dir)
        self.stem = "Some Video [AbCd1234] [1080p]"
        self.bi = os.path.join(self.dir, f"{self.stem}.bi.srt")
        self.cn = os.path.join(self.dir, f"{self.stem}.cn.srt")
        with open(self.bi, "w", encoding="utf-8") as handle:
            handle.write(BI_SRT)
        with open(self.cn, "w", encoding="utf-8") as handle:
            handle.write(BI_SRT.replace("\nThis is the first line\n", "\n")
                         .replace("\nThe numbers are 4,500 here\n", "\n")
                         .replace("\nIt is not a bug, it is a design choice\n", "\n")
                         .replace("\nThis is the fourth line\n", "\n"))
        trace_path = os.path.join(self.dir, f"{self.stem}.trace.jsonl")
        with open(trace_path, "w", encoding="utf-8") as handle:
            for entry in TRACE:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self.addCleanup(self.tmp.cleanup)

    def session(self):
        return review_store.open_session(self.dir)


class DiscoveryTests(ProjectFixture):
    def test_stem_is_found_despite_square_brackets(self):
        session = review_store.ReviewSession(self.dir)
        self.assertEqual(session.stem, self.stem)
        self.assertTrue(session.available)

    def test_find_projects_escapes_bracketed_roots(self):
        found = review_store.find_projects([self.tmp.name])
        self.assertIn(self.dir, found)

    def test_missing_directory_is_not_available(self):
        session = review_store.ReviewSession(os.path.join(self.tmp.name, "nope"))
        self.assertFalse(session.available)


class LoadingTests(ProjectFixture):
    def test_bilingual_blocks_split_into_en_and_cn(self):
        blocks = self.session().blocks
        self.assertEqual(len(blocks), 4)
        self.assertEqual(blocks[0].en, "This is the first line")
        self.assertEqual(blocks[0].cn, "这是第一句中文")

    def test_trace_rules_are_joined_by_block_index(self):
        blocks = {b.index: b for b in self.session().blocks}
        self.assertEqual(blocks["2"].rules_post, ["space_after_comma"])
        self.assertEqual(blocks["3"].rules_pre, ["claude_asr_fix_conservative"])
        self.assertEqual(blocks["3"].model, "glm-5.2")
        self.assertEqual(blocks["3"].rules_hash, "abc123def456abc1")
        self.assertEqual(blocks["1"].rules_post, [])

    def test_blocks_a_rule_touched_go_to_the_failure_bucket(self):
        blocks = {b.index: b for b in self.session().blocks}
        self.assertEqual(blocks["2"].bucket, review_store.BUCKET_FAILURE)
        self.assertEqual(blocks["3"].bucket, review_store.BUCKET_FAILURE)

    def test_loads_without_a_trace_file(self):
        os.remove(os.path.join(self.dir, f"{self.stem}.trace.jsonl"))
        session = self.session()
        self.assertEqual(len(session.blocks), 4)
        self.assertFalse(session.stats()["has_trace"])


class QueueTests(ProjectFixture):
    def test_failure_driven_blocks_come_first(self):
        queue = self.session().queue()
        self.assertEqual(len(queue), 4)
        self.assertEqual(
            [b.bucket for b in queue[:2]],
            [review_store.BUCKET_FAILURE] * 2,
        )

    def test_queue_is_stable_across_calls(self):
        session = self.session()
        first = [b.index for b in session.queue()]
        second = [b.index for b in session.queue()]
        self.assertEqual(first, second)

    def test_reviewed_blocks_leave_the_queue(self):
        session = self.session()
        session.save_record("1", verdict=review_store.VERDICT_PASS)
        self.assertNotIn("1", [b.index for b in session.queue()])
        self.assertIn("1", [b.index for b in session.queue(include_reviewed=True)])


class RecordTests(ProjectFixture):
    def test_records_are_append_only_and_latest_wins(self):
        session = self.session()
        session.save_record("1", verdict=review_store.VERDICT_FAIL, tags=["术语错"])
        session.save_record("1", verdict=review_store.VERDICT_PASS)
        reloaded = review_store.open_session(self.dir)
        block = next(b for b in reloaded.blocks if b.index == "1")
        self.assertEqual(block.verdict, review_store.VERDICT_PASS)
        # Tags were not restated, so the earlier ones survive.
        self.assertEqual(block.tags, ["术语错"])

    def test_unknown_verdict_is_rejected(self):
        with self.assertRaises(ValueError):
            self.session().save_record("1", verdict="maybe")

    def test_stats_count_review_and_pending_fixes(self):
        session = self.session()
        session.save_record("1", verdict=review_store.VERDICT_PASS)
        session.save_record("2", fix="改过的第二句")
        stats = session.stats()
        self.assertEqual(stats["total"], 4)
        self.assertEqual(stats["reviewed"], 2)
        self.assertEqual(stats["fixes_pending"], 1)


class WriteBackTests(ProjectFixture):
    def test_fix_reaches_both_subtitle_files_with_a_backup(self):
        session = self.session()
        session.save_record("1", fix="这是改过的第一句")
        result = session.apply_fixes()

        self.assertEqual(result["changed"], 1)
        self.assertIn(self.bi, result["files"])
        self.assertIn(self.cn, result["files"])
        self.assertTrue(os.path.exists(self.bi + ".bak_review"))
        self.assertTrue(os.path.exists(self.cn + ".bak_review"))

        with open(self.bi, encoding="utf-8") as handle:
            bi_text = handle.read()
        self.assertIn("这是改过的第一句", bi_text)
        # The English half of a bilingual block must survive untouched.
        self.assertIn("This is the first line", bi_text)

        with open(self.cn, encoding="utf-8") as handle:
            cn_text = handle.read()
        self.assertIn("这是改过的第一句", cn_text)

    def test_unchanged_text_is_not_a_pending_fix(self):
        session = self.session()
        session.save_record("1", fix="这是第一句中文")
        self.assertEqual(session.apply_fixes()["changed"], 0)

    def test_dry_run_touches_nothing(self):
        session = self.session()
        session.save_record("1", fix="改过的")
        result = session.apply_fixes(dry_run=True)
        self.assertEqual(result["changed"], 1)
        self.assertEqual(result["files"], [])
        self.assertFalse(os.path.exists(self.bi + ".bak_review"))

    def test_backup_is_not_overwritten_on_a_second_write(self):
        session = self.session()
        session.save_record("1", fix="第一次修改")
        session.apply_fixes()
        with open(self.bi + ".bak_review", encoding="utf-8") as handle:
            first_backup = handle.read()

        session.save_record("2", fix="第二次修改")
        session.apply_fixes()
        with open(self.bi + ".bak_review", encoding="utf-8") as handle:
            self.assertEqual(handle.read(), first_backup)


class PromotionTests(ProjectFixture):
    def setUp(self):
        super().setUp()
        import term_memory
        self.store_tmp = tempfile.TemporaryDirectory()
        self.store = os.path.join(self.store_tmp.name, "dynamic_terms.jsonl")
        self._default = term_memory.DEFAULT_STORE
        term_memory.DEFAULT_STORE = self.store
        self.addCleanup(setattr, term_memory, "DEFAULT_STORE", self._default)
        self.addCleanup(self.store_tmp.cleanup)
        self.term_memory = term_memory

    def test_promote_term_lands_in_the_term_memory(self):
        session = self.session()
        self.assertTrue(session.promote_term("Ontology", "本体", note="统一用本体"))
        record = self.term_memory.load(self.store)["ontology"]
        self.assertTrue(record.confirmed)
        self.assertEqual(record.cn, "本体")

    def test_add_to_golden_writes_a_passing_case(self):
        golden = os.path.join(self.tmp.name, "golden.jsonl")
        session = self.session()
        session.save_record("1", fix="这是改过的第一句", tags=["术语错"])
        case_id = session.add_to_golden("1", golden_path=golden)
        self.assertIsNotNone(case_id)

        with open(golden, encoding="utf-8") as handle:
            case = json.loads(handle.read().strip())
        self.assertEqual(case["kind"], "post_llm")
        self.assertEqual(case["input"], "这是改过的第一句")
        self.assertEqual(case["expect"], {"equals": "这是改过的第一句"})
        self.assertEqual(case["failure_mode"], "review_术语错")

        import autosub_eval
        result = autosub_eval.run_case(case)
        self.assertTrue(result["passed"], result["reason"])

    def test_add_to_golden_does_not_duplicate(self):
        golden = os.path.join(self.tmp.name, "golden.jsonl")
        session = self.session()
        session.save_record("1", fix="这是改过的第一句")
        self.assertIsNotNone(session.add_to_golden("1", golden_path=golden))
        self.assertIsNone(session.add_to_golden("1", golden_path=golden))
        with open(golden, encoding="utf-8") as handle:
            self.assertEqual(len(handle.read().strip().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
