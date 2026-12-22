import json
import os
import re
import sys
import tempfile
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(AUTOSUB_DIR)))
for path in (PROJECT_ROOT, AUTOSUB_DIR, CURRENT_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

try:
    from Library.Tools.autosub import smart_translate
    from Library.Tools.hardsubber import srt_to_ass
except ModuleNotFoundError:  # flat checkout layout
    import smart_translate
    import srt_to_ass


def _blocks(n, step=6.0):
    out = []
    for i in range(1, n + 1):
        out.append({
            "index": str(i),
            "time": "",
            "start": (i - 1) * step,
            "end": i * step,
            "lines": [f"line {i}"],
        })
    return out


class FakeNotesClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0
        self.prompts = []

    def generate_content(self, prompt, **kwargs):
        self.calls += 1
        self.prompts.append(prompt)
        return json.dumps(self.payload)


class FakeTerminologyClient:
    def __init__(self):
        self.prompt = ""

    def generate_content(self, prompt, **kwargs):
        self.prompt = prompt
        return "Balyasny -> Balyasny\nFigma -> Figma"


class DetectAnnotationTermsTests(unittest.TestCase):
    def setUp(self):
        self.blocks = _blocks(8)
        self.source_lines = {b["index"]: f"source {b['index']}" for b in self.blocks}

    def test_dedupes_repeated_terms_and_keeps_first_occurrence(self):
        client = FakeNotesClient([
            {"index": 1, "term": "Palantir", "note": "美国一家做政府数据分析的公司", "kind": "proper_noun"},
            {"index": 5, "term": "palantir", "note": "重复出现不应再注释", "kind": "proper_noun"},
        ])
        notes = smart_translate.detect_annotation_terms(
            self.source_lines, self.blocks, client, "m", level="rich",
        )
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["start"], 0.0)

    def test_truncates_overlong_notes(self):
        client = FakeNotesClient([
            {"index": 2, "term": "FDE", "note": "x" * 80, "kind": "concept"},
        ])
        notes = smart_translate.detect_annotation_terms(
            self.source_lines, self.blocks, client, "m", level="rich",
        )
        self.assertEqual(len(notes), 1)
        self.assertLessEqual(len(notes[0]["note"]), smart_translate.NOTES_MAX_NOTE_CHARS)

    def test_min_gap_drops_back_to_back_notes_on_standard(self):
        client = FakeNotesClient([
            {"index": 1, "term": "A", "note": "甲", "kind": "concept"},
            {"index": 2, "term": "B", "note": "乙", "kind": "concept"},
        ])
        notes = smart_translate.detect_annotation_terms(
            self.source_lines, self.blocks, client, "m", level="standard",
        )
        self.assertEqual([n["term"] for n in notes], ["A"])

    def test_min_gap_keeps_a_reference_next_to_a_kept_note(self):
        """An allusion is not a concept; one neighbour must not suppress it."""
        client = FakeNotesClient([
            {"index": 1, "term": "FDE", "note": "前线部署工程师", "kind": "proper_noun"},
            {"index": 2, "term": "one company to rule them all",
             "note": "化用《魔戒》台词", "kind": "reference"},
        ])
        notes = smart_translate.detect_annotation_terms(
            self.source_lines, self.blocks, client, "m", level="standard",
        )
        self.assertEqual([n["term"] for n in notes],
                         ["FDE", "one company to rule them all"])

    def test_note_prompt_defines_reference_kind_and_allusion_rule(self):
        client = FakeNotesClient([])
        smart_translate.detect_annotation_terms(
            self.source_lines, self.blocks, client, "m", level="rich",
        )
        prompt = client.prompts[0]
        # The kind enum offered a "reference" slot that nothing ever defined,
        # so allusions had nowhere to go and were never proposed.
        self.assertIn("reference 是典故", prompt)
        self.assertIn("one company to rule them all", prompt)
        self.assertIn("原文词语或短语", prompt)

    def test_clustered_proper_nouns_use_both_note_lanes(self):
        client = FakeNotesClient([
            {"index": 1, "term": "Pop Cat", "note": "加密货币项目", "kind": "proper_noun"},
            {"index": 2, "term": "Murad", "note": "加密货币博主", "kind": "proper_noun"},
            {"index": 3, "term": "Third", "note": "第三条应被丢弃", "kind": "proper_noun"},
        ])
        notes = smart_translate.detect_annotation_terms(
            self.source_lines, self.blocks, client, "m", level="standard",
        )
        self.assertEqual([n["term"] for n in notes], ["Pop Cat", "Murad"])

    def test_invalid_records_are_skipped(self):
        client = FakeNotesClient([
            {"index": 99, "term": "Ghost", "note": "不存在的块", "kind": "concept"},
            {"index": 3, "term": "", "note": "没有词", "kind": "concept"},
            {"index": 4, "term": "CTOL", "note": "一种巡航起降构型", "kind": "concept"},
        ])
        notes = smart_translate.detect_annotation_terms(
            self.source_lines, self.blocks, client, "m", level="rich",
        )
        self.assertEqual([n["term"] for n in notes], ["CTOL"])

    def test_note_prompt_sees_translation_and_full_video_context(self):
        client = FakeNotesClient([])
        smart_translate.detect_annotation_terms(
            self.source_lines,
            self.blocks,
            client,
            "m",
            level="rich",
            translated_lines={b["index"]: f"中文 {b['index']}" for b in self.blocks},
            video_context="Ex-Palantir Interview",
        )
        self.assertIn("source 1 || 中文 1", client.prompts[0])
        self.assertIn("Ex-Palantir Interview", client.prompts[0])
        self.assertIn("should_annotate", client.prompts[0])
        self.assertIn("陌生缩写", client.prompts[0])

    def test_flags_asr_errors_and_already_explained_terms_are_skipped(self):
        client = FakeNotesClient([
            {"index": 1, "term": "Suggest date", "note": "疑似转写错误", "kind": "concept",
             "is_asr_error": True},
            {"index": 2, "term": "high agency", "note": "译文已解释", "kind": "concept",
             "already_explained": True},
            {"index": 3, "term": "Pop Cat", "note": "一个加密货币项目", "kind": "proper_noun"},
        ])
        notes = smart_translate.detect_annotation_terms(
            self.source_lines, self.blocks, client, "m", level="rich",
        )
        self.assertEqual([n["term"] for n in notes], ["Pop Cat"])

    def test_video_subject_and_split_asr_terms_are_skipped(self):
        source_lines = dict(self.source_lines)
        source_lines["1"] = "Palantir Palantir Palantir Palantir"
        source_lines["2"] = "rug g ing"
        client = FakeNotesClient([
            {"index": 1, "term": "Palantir", "note": "全片核心公司", "kind": "proper_noun"},
            {"index": 2, "term": "rug g ing", "note": "切分错误", "kind": "concept"},
        ])
        notes = smart_translate.detect_annotation_terms(
            source_lines, self.blocks, client, "m", level="rich",
            video_context="Ex-Palantir Interview",
        )
        self.assertEqual(notes, [])

    def test_capitalised_single_letter_names_are_kept(self):
        """"Captain D" is a nickname, not an ASR word split, so it stays."""
        source_lines = dict(self.source_lines)
        source_lines["1"] = "I should just feel like Captain D here."
        source_lines["2"] = "cofounder s and financial s"
        client = FakeNotesClient([
            {"index": 1, "term": "Captain D", "note": "自嘲成了阅读障碍的代言人",
             "kind": "reference"},
            {"index": 2, "term": "cofounder s", "note": "切分错误", "kind": "concept"},
        ])
        notes = smart_translate.detect_annotation_terms(
            source_lines, self.blocks, client, "m", level="rich",
        )
        self.assertEqual([n["term"] for n in notes], ["Captain D"])

    def test_off_level_is_not_a_budget(self):
        self.assertNotIn("off", smart_translate.NOTES_BUDGETS)

    def test_plural_acronym_is_glossed_once(self):
        """FDE and FDEs are one term; the first gloss wins."""
        client = FakeNotesClient([
            {"index": 1, "term": "FDE", "note": "前线部署工程师，常驻客户现场", "kind": "concept"},
            {"index": 6, "term": "FDEs", "note": "不应再注释第二次", "kind": "proper_noun"},
        ])
        notes = smart_translate.detect_annotation_terms(
            self.source_lines, self.blocks, client, "m", level="rich",
        )
        self.assertEqual([n["term"] for n in notes], ["FDE"])

    def test_note_term_key_stems_only_acronyms(self):
        self.assertEqual(smart_translate._note_term_key("FDEs"), "fde")
        self.assertEqual(smart_translate._note_term_key("FDE"), "fde")
        self.assertEqual(smart_translate._note_term_key("  Foundry "), "foundry")
        # An all-caps acronym ending in S is a term of its own, not a plural.
        self.assertEqual(smart_translate._note_term_key("AWS"), "aws")
        # Ordinary English plurals are not stemmed into a different word.
        self.assertNotEqual(smart_translate._note_term_key("partners"),
                            smart_translate._note_term_key("partner"))

    def test_note_prompt_receives_glossary(self):
        client = FakeNotesClient([])
        smart_translate.detect_annotation_terms(
            self.source_lines, self.blocks, client, "m", level="rich",
            glossary='"FDE": "前线部署工程师"',
        )
        self.assertIn("术语表", client.prompts[0])
        self.assertIn("前线部署工程师", client.prompts[0])

    def test_note_prompt_excludes_terms_the_subtitle_already_translates(self):
        client = FakeNotesClient([])
        smart_translate.detect_annotation_terms(
            self.source_lines, self.blocks, client, "m", level="rich",
        )
        prompt = client.prompts[0]
        self.assertIn("照着字幕读一遍就懂", prompt)
        self.assertIn("intel and defense", prompt)
        self.assertIn("DOD budget", prompt)

    def test_translation_constraints_use_established_chinese_names(self):
        constraints = smart_translate.ALIGNMENT_CONSTRAINTS
        self.assertIn("Established Chinese Names", constraints)
        self.assertIn("迈克·泰森", constraints)
        self.assertIn("Institution Names Include Their Type", constraints)
        self.assertIn("Reagan Library", constraints)
        self.assertIn("Layer 1 公链", constraints)
        self.assertIn("No Dangling Fragments", constraints)

    def test_terminology_scan_includes_repeated_single_word_entities(self):
        blocks = [
            {"lines": ["The Balyasny risk team called."]},
            {"lines": ["Balyasny hired him."]},
            {"lines": ["Figma stock fell."]},
        ]
        client = FakeTerminologyClient()
        result = smart_translate.scan_source_terminology(blocks, client, "m")
        self.assertIn("Balyasny", client.prompt)
        self.assertIn("Figma", client.prompt)
        self.assertIn("Reagan Library -> 里根图书馆", client.prompt)
        self.assertIn("Balyasny: Balyasny", result)
        self.assertIn("Figma: Figma", result)


class FakeAlignmentClient:
    def __init__(self, reply="ALL_ALIGNED"):
        self.reply = reply
        self.prompts = []

    def generate_batch(self, tasks, model, **kwargs):
        out = []
        for t in tasks:
            self.prompts.append(t["prompt"])
            out.append({"result": self.reply, "chunk": t["chunk"],
                        "start_pos": t["start_pos"]})
        return out

    def generate_content(self, prompt, **kwargs):
        self.prompts.append(prompt)
        return "重译结果"


class AlignmentOmissionPromptTests(unittest.TestCase):
    def test_alignment_prompt_flags_dropped_clauses(self):
        """The alignment check must catch CN that omits part of its own EN."""
        blocks = _blocks(6)
        source = {b["index"]: f"source {b['index']}" for b in blocks}
        for b in blocks:
            b["lines"] = [f"中文 {b['index']}"]
        client = FakeAlignmentClient()
        smart_translate._llm_alignment_check(blocks, source, client, "m", "casual",
                                             "", "", "")
        self.assertTrue(client.prompts)
        self.assertIn("silently drops a whole clause", client.prompts[0])

    def test_retranslate_prompt_forbids_dropping_clauses(self):
        blocks = _blocks(6)
        source = {b["index"]: f"source {b['index']}" for b in blocks}
        for b in blocks:
            b["lines"] = [f"中文 {b['index']}"]
        client = FakeAlignmentClient(reply="1")
        smart_translate._llm_alignment_check(blocks, source, client, "m", "casual",
                                             "", "", "")
        retranslate = [p for p in client.prompts if "TARGET BLOCK" in p]
        self.assertTrue(retranslate)
        self.assertIn("Translate EVERY clause", retranslate[-1])


class WriteAnnotationOutputsTests(unittest.TestCase):
    def test_writes_json_and_timed_srt_with_min_display(self):
        notes = [{"index": "1", "start": 3.0, "end": 4.0, "term": "FDE",
                  "note": "常驻客户现场的工程师", "kind": "concept"}]
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "video")
            srt_path = smart_translate.write_annotation_outputs(notes, base)
            self.assertTrue(srt_path.endswith(".notes.srt"))
            with open(srt_path, encoding="utf-8") as f:
                content = f.read()
            self.assertIn("FDE：常驻客户现场的工程师", content)
            self.assertIn("00:00:03,000 --> 00:00:05,500", content)
            with open(base + ".annotations.json", encoding="utf-8") as f:
                self.assertEqual(json.load(f)[0]["term"], "FDE")

    def test_empty_notes_write_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "video")
            self.assertIsNone(smart_translate.write_annotation_outputs([], base))
            self.assertFalse(os.path.exists(base + ".notes.srt"))


class NoteOverlayRenderTests(unittest.TestCase):
    def _config(self, notes):
        config = srt_to_ass.TkinterConfig()
        config.mode = "bilingual"
        config.width = 1920
        config.height = 1080
        config.annotations = notes
        return config

    def _note_lines(self, ass_text):
        return [l for l in ass_text.splitlines() if ",NoteText," in l]

    def test_notes_render_below_the_top_edge(self):
        notes = [{"start": 1.0, "end": 4.0, "text": "FDE：常驻客户现场的工程师"}]
        config = self._config(notes)
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.ass")
            srt_to_ass.generate_ass([], out, config)
            with open(out, encoding="utf-8") as f:
                ass = f.read()
        lines = self._note_lines(ass)
        self.assertEqual(len(lines), 1)
        top = int(config.height * config.note_top / 100.0)
        pos = lines[0].split("\\pos(")[1].split(")")[0]
        x, y = (int(v) for v in pos.split(","))
        self.assertGreaterEqual(y, top)
        self.assertLess(y, config.height * 0.42)
        self.assertIn("Style: NoteText", ass)
        # Default look: white italic text with a black outline and no box.
        self.assertNotIn(",NoteBox,", ass)
        style = next(l for l in ass.splitlines() if l.startswith("Style: NoteText"))
        fields = style.split(",")
        self.assertEqual(fields[3], "&H00FFFFFF")
        self.assertEqual(fields[5], "&H00000000")
        self.assertEqual(fields[8], "-1")  # italic
        self.assertEqual(fields[16], "2")  # outline width

    def test_note_box_is_opt_in(self):
        notes = [{"start": 1.0, "end": 4.0, "text": "FDE：常驻客户现场的工程师"}]
        config = self._config(notes)
        config.note_box = True
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.ass")
            srt_to_ass.generate_ass([], out, config)
            with open(out, encoding="utf-8") as f:
                ass = f.read()
        self.assertIn(",NoteBox,", ass)
        self.assertEqual(len(self._note_lines(ass)), 1)

    def test_overlapping_notes_use_a_second_lane_then_drop(self):
        notes = [
            {"start": 0.0, "end": 30.0, "text": "第一条注释内容"},
            {"start": 2.0, "end": 30.0, "text": "第二条注释内容"},
            {"start": 4.0, "end": 30.0, "text": "第三条应当被丢弃"},
        ]
        config = self._config(notes)
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.ass")
            srt_to_ass.generate_ass([], out, config)
            with open(out, encoding="utf-8") as f:
                ass = f.read()
        lines = self._note_lines(ass)
        self.assertEqual(len(lines), 2)
        ys = sorted(int(l.split("\\pos(")[1].split(")")[0].split(",")[1]) for l in lines)
        self.assertGreater(ys[1], ys[0])

    def test_parse_annotations_reads_srt_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = os.path.join(tmp, "v.notes.srt")
            with open(srt, "w", encoding="utf-8") as f:
                f.write("1\n00:00:02,000 --> 00:00:05,000\nFDE：常驻客户现场的工程师\n\n")
            notes = srt_to_ass.parse_annotations(srt)
            self.assertEqual(notes[0]["start"], 2.0)
            self.assertEqual(notes[0]["text"], "FDE：常驻客户现场的工程师")

            js = os.path.join(tmp, "v.annotations.json")
            with open(js, "w", encoding="utf-8") as f:
                json.dump([{"start": 7.5, "end": 9.0, "term": "CTOL",
                            "note": "常规起降构型", "kind": "concept"}], f)
            notes = srt_to_ass.parse_annotations(js)
            self.assertEqual(notes[0]["text"], "CTOL：常规起降构型")


    def test_configured_note_size_scales_with_resolution(self):
        notes = [{"start": 1.0, "end": 4.0, "text": "托马斯·潘恩广场是费城的老集会地"}]
        config = self._config(notes)
        config.note_size = "50"
        config.width = 480
        config.height = 852
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.ass")
            srt_to_ass.generate_ass([], out, config)
            with open(out, encoding="utf-8") as f:
                ass = f.read()
        style = next(l for l in ass.splitlines() if l.startswith("Style: NoteText"))
        self.assertLess(int(style.split(",")[2]), 32)

    def test_note_box_stays_inside_a_narrow_frame(self):
        notes = [{
            "start": 1.0, "end": 4.0,
            "text": "托马斯·潘恩广场是费城的老集会地，也是这次游行的集合点",
        }]
        config = self._config(notes)
        config.note_size = "50"
        config.note_box = True
        config.width = 480
        config.height = 852
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.ass")
            srt_to_ass.generate_ass([], out, config)
            with open(out, encoding="utf-8") as f:
                ass = f.read()
        box_lines = [l for l in ass.splitlines() if ",NoteBox," in l]
        self.assertTrue(box_lines)
        coords = re.findall(r"[ml] (-?\d+) (-?\d+)", "\n".join(box_lines))
        xs = [int(x) for x, _ in coords]
        self.assertLessEqual(max(xs), config.width)
        self.assertGreaterEqual(min(xs), 0)


class SubtitleTypeAndMarginTests(unittest.TestCase):
    def _ass(self, **overrides):
        config = srt_to_ass.TkinterConfig()
        config.width = 1920
        config.height = 1080
        for key, value in overrides.items():
            setattr(config, key, value)
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.ass")
            srt_to_ass.generate_ass([], out, config)
            with open(out, encoding="utf-8") as f:
                return f.read()

    def _style(self, ass, name):
        line = next(l for l in ass.splitlines() if l.startswith(f"Style: {name},"))
        return line.split(",")

    def test_per_track_type_styles(self):
        ass = self._ass(cn_type="italic", en_type="normal")
        cn = self._style(ass, "TextCN")
        en = self._style(ass, "TextEN")
        self.assertEqual(cn[7], "0")   # bold off
        self.assertEqual(cn[8], "-1")  # italic on
        self.assertEqual(en[7], "0")
        self.assertEqual(en[8], "0")
        self.assertEqual(en[16], "0")  # plain styles render without a stroke

    def test_outline_type_is_the_only_stroked_style(self):
        ass = self._ass(cn_type="outline")
        flags = self._style(ass, "TextCN")
        self.assertEqual(flags[16], "2")
        self.assertEqual(flags[8], "0")
        plain = self._style(self._ass(cn_type="bold"), "TextCN")
        self.assertEqual(plain[16], "0")

    def test_type_combinations_parse(self):
        flags = srt_to_ass.subtitle_type_flags("italic+bold+outline")
        self.assertEqual(flags, {"bold": 1, "italic": 1, "outline": 2})
        # 正常 never survives next to italic/bold in the canonical string.
        self.assertEqual(srt_to_ass.normalize_subtitle_type("normal+italic"), "italic")
        self.assertEqual(srt_to_ass.normalize_subtitle_type(""), srt_to_ass.DEFAULT_SUBTITLE_TYPE)
        self.assertEqual(srt_to_ass.normalize_subtitle_type(None, "italic+outline"), "italic+outline")

    def test_unknown_type_falls_back_to_default(self):
        self.assertEqual(
            srt_to_ass.subtitle_type_flags("nonsense"),
            srt_to_ass.subtitle_type_flags(srt_to_ass.DEFAULT_SUBTITLE_TYPE),
        )

    def test_sub_bottom_moves_the_subtitle_margin(self):
        ass = self._ass(sub_bottom=8.0)
        cn = self._style(ass, "TextCN")
        self.assertEqual(int(cn[21]), int(1080 * 0.08))


if __name__ == "__main__":
    unittest.main()
