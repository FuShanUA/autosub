"""Guards for how HARD_CONSTRAINTS.md is parsed into executable rules.

Every case here corresponds to a defect that was live in the rule set and
reachable from a normal run. They assert against the parsed rule table rather
than the markdown, so re-introducing a bad row fails the build instead of
silently rewriting subtitles.
"""

import os
import sys
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import smart_translate  # noqa: E402

RULES = smart_translate.REGEX_RULES
HEADER_CELLS = {"description", "pattern", "replacement", "notes", "rule"}


class RuleTableShapeTests(unittest.TestCase):
    def test_no_rule_comes_from_a_commented_out_table(self):
        placeholders = [
            (pattern, replacement)
            for pattern, replacement, _, _id in RULES
            if "禁止" in replacement or "不得" in replacement
        ]
        self.assertEqual(
            placeholders, [],
            "retired rows inside <!-- --> are being parsed as live rules",
        )

    def test_no_rule_is_a_table_header_or_separator(self):
        leaked = [
            (pattern, replacement)
            for pattern, replacement, _, _id in RULES
            if pattern.strip().lower() in HEADER_CELLS
            or replacement.strip().lower() in HEADER_CELLS
            # len > 1 keeps the legitimate single-character punctuation
            # normalisations (":" -> "：") out of the separator check.
            or (len(pattern) > 1 and set(pattern) <= set(":- "))
        ]
        self.assertEqual(
            leaked, [],
            "markdown header/separator rows are being parsed as rules",
        )

    def test_no_duplicate_pattern_with_conflicting_replacement(self):
        seen = {}
        conflicts = []
        for pattern, replacement, _, _id in RULES:
            if pattern in seen and seen[pattern] != replacement:
                conflicts.append((pattern, seen[pattern], replacement))
            seen.setdefault(pattern, replacement)
        self.assertEqual(
            conflicts, [],
            "the same pattern is loaded twice with different replacements",
        )

    def test_no_greedy_wildcard_with_destructive_replacement(self):
        bad = [
            (pattern, replacement)
            for pattern, replacement, _, _id in RULES
            if ".*" in pattern and (replacement == "" or "..." in replacement)
        ]
        self.assertEqual(
            bad, [],
            "a greedy .* pattern deletes everything between the first and last "
            "match in a line; it must not carry an empty or placeholder "
            "replacement",
        )

    def test_pre_llm_rules_never_rewrite_ordinary_english_words(self):
        # "clause" is ordinary English in legal, SQL and grammatical use. A rule
        # written for one speaker's coinage must not reach the source text of
        # every other video.
        for text in (
            "The WHERE clause is missing a filter",
            "We added a new clause to the contract",
        ):
            self.assertEqual(smart_translate.humanize_text(text, is_source=True), text)


class HumanizeRegressionTests(unittest.TestCase):
    def test_source_contrast_survives_post_processing(self):
        # Published Karp subtitle. The source really does carry the contrast
        # ("The single biggest thing is not absolute aptitude. It's the
        # management of the aptitude"), so nothing may delete it.
        for text in (
            "最重要的不是绝对天资，而是对天资的管理，",
            "现在，不是你那些不想加入的朋友，而是你那些智商高出10分、",
        ):
            self.assertEqual(smart_translate.humanize_text(text, is_source=False), text)

    def test_removing_a_banned_phrase_leaves_no_dangling_comma(self):
        self.assertEqual(
            smart_translate.humanize_text("综上所述，我们应该重新看这个问题", is_source=False),
            "我们应该重新看这个问题",
        )

    def test_legitimate_rules_still_fire(self):
        self.assertEqual(
            smart_translate.humanize_text("Cloud Code is fast", is_source=True),
            "Claude Code is fast",
        )
        self.assertEqual(
            smart_translate.humanize_text("这意味着成本会下降", is_source=False),
            "这说明成本会下降",
        )


if __name__ == "__main__":
    unittest.main()
