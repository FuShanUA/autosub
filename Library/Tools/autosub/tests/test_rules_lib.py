"""Tests for the compiled rule library and its lint.

The synthetic cases assert the lint actually catches each defect class it
claims to. The live cases assert the shipped rule set is clean, which is what
stops a bad row from being added back later.
"""

import os
import sys
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
TOOLS_DIR = os.path.dirname(AUTOSUB_DIR)
for path in (AUTOSUB_DIR, TOOLS_DIR, os.path.join(TOOLS_DIR, "common")):
    if path not in sys.path:
        sys.path.insert(0, path)

import rules_lib  # noqa: E402


def make_rule(rid, stage, pattern, replacement, **kwargs):
    return rules_lib.Rule(
        id=rid, stage=stage, pattern=pattern, replacement=replacement,
        source="test", **kwargs,
    )


def codes(findings):
    return {f.code for f in findings}


class SyntheticLintTests(unittest.TestCase):
    def test_detects_greedy_deletion(self):
        findings = rules_lib.lint(
            [make_rule("ban_contrast", "cleanup", "不是.*而是", "")],
            check_drift=False,
        )
        self.assertIn("greedy_delete", codes(findings))

    def test_detects_placeholder_replacement(self):
        findings = rules_lib.lint(
            [make_rule("ban_hint", "cleanup", "提了个醒", "反映了...趋势")],
            check_drift=False,
        )
        self.assertTrue(
            {"greedy_delete", "placeholder_replacement"} & codes(findings),
            findings,
        )

    def test_detects_header_row_leak(self):
        findings = rules_lib.lint(
            [make_rule("hdr", "asr", "Replacement", "Notes")],
            check_drift=False,
        )
        self.assertIn("header_leak", codes(findings))

    def test_detects_duplicate_pattern_with_conflicting_replacement(self):
        findings = rules_lib.lint(
            [
                make_rule("a", "cleanup", "不是.*而是", ""),
                make_rule("b", "cleanup", "不是.*而是", "(禁止排比对比)"),
            ],
            check_drift=False,
        )
        self.assertIn("duplicate_conflict", codes(findings))

    def test_detects_uncompilable_pattern(self):
        findings = rules_lib.lint(
            [make_rule("bad", "cleanup", "([unclosed", "")],
            check_drift=False,
        )
        self.assertIn("compile_error", codes(findings))

    def test_detects_cjk_in_a_pre_llm_rule(self):
        findings = rules_lib.lint(
            [make_rule("bad_asr", "asr", "(?i)clause", "子句")],
            check_drift=False,
        )
        self.assertIn("pre_llm_cjk", codes(findings))

    def test_detects_glossary_value_undone_by_cleanup(self):
        findings = rules_lib.lint(
            [
                make_rule("glossary_skills", "glossary", "Skills", "技能 (Skills)"),
                make_rule("remove_parentheses_en", "cleanup",
                          r"\([^)\u4e00-\u9fff]*\)", ""),
            ],
            check_drift=False,
        )
        undone = [f for f in findings if f.code == "glossary_undone"]
        self.assertEqual(len(undone), 1)
        self.assertIn("技能 (Skills)", undone[0].message)

    def test_clean_rules_produce_no_errors(self):
        findings = rules_lib.lint(
            [
                make_rule("ok_term", "term", "(?i)Forward[\\s-]*Deployed\\s*Engineer(s)?\\b",
                          "前线部署工程师"),
                make_rule("ok_cleanup", "cleanup", "此外", "另外"),
            ],
            check_drift=False,
        )
        self.assertEqual([f for f in findings if f.severity == "error"], [])


class LiveRuleSetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = rules_lib.compile_rules()
        cls.findings = rules_lib.lint(cls.rules)

    def test_compiles_every_source(self):
        stages = {r.stage for r in self.rules}
        self.assertIn("cleanup", stages)
        self.assertIn("asr", stages)
        self.assertIn("glossary", stages)
        self.assertIn("prompt_text", stages)

    def test_rule_ids_are_unique(self):
        ids = [r.id for r in self.rules]
        self.assertEqual(len(ids), len(set(ids)))

    def test_shipped_rule_set_has_no_errors(self):
        errors = [f for f in self.findings if f.severity == "error"]
        self.assertEqual(
            [(f.code, f.message) for f in errors], [],
            "the live rule set regressed; see rules_lib.py lint",
        )

    def test_compiled_view_matches_what_the_pipeline_loads(self):
        drift = [f for f in self.findings if f.code == "id_drift"]
        self.assertEqual([(f.message, f.evidence) for f in drift], [])

    def test_prebuilt_glossary_is_compiled_from_the_file(self):
        prebuilt = [r for r in self.rules if r.origin == "prebuilt_glossary"]
        self.assertTrue(prebuilt, "common/glossary_prebuilt.md was not compiled")
        self.assertTrue(any(r.pattern == "Qwen" for r in prebuilt))

    def test_terms_yml_trailing_comment_is_not_part_of_the_value(self):
        # "Alpha": "核心优势" # 金融借喻：... contains a quote inside the comment,
        # which a regex parser mis-reads as part of the value.
        alpha = [r for r in self.rules
                 if r.origin == "terms_yml" and r.pattern == "Alpha"]
        self.assertEqual(len(alpha), 1)
        self.assertEqual(alpha[0].replacement, "核心优势")


class GlossaryScopeTests(unittest.TestCase):
    def test_unfiltered_render_is_byte_identical_to_load_terms(self):
        import common_utils
        self.assertEqual(
            rules_lib.render_terms_glossary(None)["text"],
            common_utils.load_terms(),
        )

    def test_wildcard_render_is_byte_identical_to_load_terms(self):
        import common_utils
        self.assertEqual(
            rules_lib.render_terms_glossary("*")["text"],
            common_utils.load_terms(),
        )

    def test_default_domains_drop_data_governance_senses(self):
        rendered = rules_lib.render_terms_glossary(rules_lib.DEFAULT_GLOSSARY_DOMAINS)
        dropped = {d["term"] for d in rendered["dropped"]}
        self.assertTrue({"Owner", "Ownership", "Catalog", "Lineage"} <= dropped)
        self.assertNotIn("血缘关系", rendered["text"])

    def test_default_domains_keep_the_business_metaphor(self):
        # Alpha -> 核心优势 is the Palantir reading, so it belongs to business,
        # not to data_governance, and must survive the default domains.
        rendered = rules_lib.render_terms_glossary(rules_lib.DEFAULT_GLOSSARY_DOMAINS)
        dropped = {d["term"] for d in rendered["dropped"]}
        self.assertNotIn("Alpha", dropped)
        self.assertIn("核心优势", rendered["text"])

    def test_adding_the_domain_restores_everything(self):
        rendered = rules_lib.render_terms_glossary(
            ["general", "business", "data_governance"]
        )
        self.assertEqual(rendered["dropped"], [])
        self.assertIn("血缘关系", rendered["text"])

    def test_normalize_domains(self):
        self.assertIsNone(rules_lib.normalize_domains(None))
        self.assertIsNone(rules_lib.normalize_domains("*"))
        self.assertIsNone(rules_lib.normalize_domains("a,*"))
        self.assertEqual(rules_lib.normalize_domains("a, b"), frozenset({"a", "b"}))
        self.assertEqual(rules_lib.normalize_domains(["a"]), frozenset({"a"}))

    def test_scoped_entries_leave_the_bare_word_warning(self):
        rules = rules_lib.compile_rules()
        findings = rules_lib.lint(rules)
        flagged = {rid for f in findings if f.code == "bare_word_glossary"
                   for rid in f.rule_ids}
        scoped = {r.id for r in rules if r.scope != "global" and r.origin == "terms_yml"}
        self.assertTrue(scoped, "no terms.yml entry carries a scope")
        self.assertEqual(flagged & scoped, set())

    def test_settled_terms_carry_the_keep_in_english_entries(self):
        settled = dict(
            line.split(":", 1)
            for line in rules_lib.settled_terms(("general", "business"))
            if ":" in line
        )
        settled = {k.strip(): v.strip() for k, v in settled.items()}
        self.assertEqual(settled.get("Shyam"), "Shyam")
        self.assertEqual(settled.get("Alex Karp"), "Alex Karp")


class TermMemoryConflictTests(unittest.TestCase):
    """The per-video scan must not contradict the curated glossary."""

    def setUp(self):
        import tempfile
        import term_memory
        self.term_memory = term_memory
        self.tmp = tempfile.TemporaryDirectory()
        self.store = os.path.join(self.tmp.name, "dynamic_terms.jsonl")
        self.addCleanup(self.tmp.cleanup)
        self._default = term_memory.DEFAULT_STORE
        term_memory.DEFAULT_STORE = self.store
        self.addCleanup(setattr, term_memory, "DEFAULT_STORE", self._default)
        self.rules = rules_lib.compile_rules()

    def codes(self):
        return {f.code: f for f in rules_lib.lint(self.rules, check_drift=False)}

    def test_translated_keep_in_english_name_is_a_conflict(self):
        self.term_memory.record_glossary("v1", "- Shyam: 沙姆", self.store)
        finding = self.codes().get("dynamic_vs_curated_conflict")
        self.assertIsNotNone(finding)
        self.assertTrue(any("Shyam" in e for e in finding.evidence))

    def test_agreeing_rendering_is_not_a_conflict(self):
        self.term_memory.record_glossary("v1", "- Shyam: Shyam", self.store)
        self.assertNotIn("dynamic_vs_curated_conflict", self.codes())

    def test_refinement_of_the_same_rendering_is_not_a_conflict(self):
        # terms.yml says "前线部署工程师 或 FDE模式，视语境而定"; the scan returning
        # just the first half is the same answer with less guidance.
        self.term_memory.record_glossary("v1", "- FDE: 前线部署工程师", self.store)
        self.assertNotIn("dynamic_vs_curated_conflict", self.codes())

    def test_a_word_inside_an_unrelated_key_is_not_a_conflict(self):
        # "CEO" appears inside the prebuilt key "trial (CEO/job context)".
        # Matching every token would report a conflict against 试用期.
        self.term_memory.record_glossary("v1", "- CEO: 首席执行官", self.store)
        self.assertNotIn("dynamic_vs_curated_conflict", self.codes())

    def test_sentence_initial_discourse_marker_is_noise(self):
        self.term_memory.record_glossary("v1", "- Look: 听着", self.store)
        finding = self.codes().get("dynamic_term_noise")
        self.assertIsNotNone(finding)
        self.assertTrue(any("Look" in e for e in finding.evidence))

    def test_a_real_proper_noun_is_not_noise(self):
        self.term_memory.record_glossary("v1", "- Foundry: Foundry", self.store)
        self.assertNotIn("dynamic_term_noise", self.codes())


class PrebuiltGlossaryScopeTests(unittest.TestCase):
    """The pre-built glossary is injected verbatim, so filtering it is a text op."""

    @classmethod
    def setUpClass(cls):
        import smart_translate
        cls.text = smart_translate.PREBUILT_GLOSSARY

    def test_unfiltered_is_byte_identical(self):
        self.assertEqual(rules_lib.filter_glossary_block(self.text, None)["text"], self.text)
        self.assertEqual(rules_lib.filter_glossary_block(self.text, "*")["text"], self.text)

    def test_default_domains_keep_the_business_entry(self):
        result = rules_lib.filter_glossary_block(
            self.text, rules_lib.DEFAULT_GLOSSARY_DOMAINS
        )
        self.assertEqual(result["dropped"], [])
        self.assertEqual(result["text"], self.text)

    def test_narrower_domains_drop_the_context_bound_entry(self):
        # The entry's own text says "in enterprise context means operational
        # data", so outside that context 遥测 is the correct rendering.
        result = rules_lib.filter_glossary_block(self.text, "general")
        self.assertEqual([d["term"] for d in result["dropped"]], ["telemetry"])
        self.assertNotIn("telemetry", result["text"])
        self.assertIn("Qwen", result["text"])

    def test_prebuilt_entries_carry_a_scope_after_compilation(self):
        rules = {r.pattern: r for r in rules_lib.compile_rules()
                 if r.origin == "prebuilt_glossary"}
        self.assertEqual(rules["telemetry"].scope, "domain:business")
        self.assertEqual(rules["Qwen"].scope, "global")


class ProtectedAnnotationTests(unittest.TestCase):
    """Bracketed glossary terms must survive the cleanup stage."""

    def test_annotations_cover_both_bracket_forms(self):
        annotations = rules_lib.protected_annotations()
        self.assertIn("(Skills)", annotations)
        self.assertIn("（Skills）", annotations)
        self.assertIn("（Catalog）", annotations)

    def test_scoped_terms_are_still_protected(self):
        # Whether a term is injected into the prompt is a separate question from
        # whether a bracketed annotation of it may be deleted from the output:
        # a cached translation or a manual edit can carry one either way.
        self.assertIn("（Catalog）", rules_lib.protected_annotations())

    def test_prose_annotations_are_not_protected(self):
        annotations = rules_lib.protected_annotations()
        self.assertNotIn("(English comment)", annotations)
        self.assertNotIn("(Music)", annotations)

    def test_longest_annotations_are_masked_first(self):
        lengths = [len(a) for a in rules_lib.protected_annotations()]
        self.assertEqual(lengths, sorted(lengths, reverse=True))

    def test_cleanup_keeps_glossary_annotations_and_drops_asides(self):
        import smart_translate
        self.assertEqual(
            smart_translate.humanize_text("技能 (Skills)", is_source=False),
            "技能 (Skills)",
        )
        self.assertEqual(
            smart_translate.humanize_text("数据目录（Catalog）很重要", is_source=False),
            "数据目录（Catalog）很重要",
        )
        self.assertEqual(
            smart_translate.humanize_text("这是中文翻译（English comment）", is_source=False),
            "这是中文翻译",
        )
        self.assertEqual(
            smart_translate.humanize_text("（Music）", is_source=False),
            "",
        )


class CommonDirTests(unittest.TestCase):
    def test_common_dir_points_at_the_directory_holding_this_file(self):
        import common_utils
        self.assertEqual(
            common_utils.COMMON_DIR,
            os.path.dirname(os.path.abspath(common_utils.__file__)),
        )

    def test_load_style_guide_reads_the_live_rule_file(self):
        # It used to resolve outside the tree and silently return no rules, so
        # deterministic_scrub rewrote nothing at all.
        import common_utils
        import smart_translate
        self.assertEqual(
            len(common_utils.load_style_guide()),
            len(smart_translate.REGEX_RULES),
        )


if __name__ == "__main__":
    unittest.main()
