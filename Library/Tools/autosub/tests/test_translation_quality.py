import os
import shutil
import contextlib
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

try:
    from Library.Tools.autosub import smart_translate
    from Library.Tools.autosub import autosub_batch_pro as batch_pro
    from Library.Tools.autosub.autosub_batch_pro import BatchEngine, SubTask
    from Library.Tools.common import srt_utils
except ModuleNotFoundError:
    from smart_translate import (
        apply_translated_lines,
        audit_second_person_references,
        clean_untranslated_english,
        detect_misaligned_blocks,
        humanize_text,
        is_untranslated,
        merge_processed_blocks,
        parse_translated_lines,
        postprocess_retry_loop,
        _llm_alignment_check,
    )
    import autosub_batch_pro as batch_pro
    from autosub_batch_pro import BatchEngine, SubTask
    import srt_utils
    # Bind the module itself so tests can reach helpers added later without
    # this fallback list drifting out of sync with smart_translate.py.
    import smart_translate as smart_translate


class TranslationDetectionTests(unittest.TestCase):
    def test_quality_timeout_scales_with_block_count(self):
        self.assertEqual(smart_translate._quality_timeout_for_blocks([]), 900.0)
        self.assertEqual(
            smart_translate._quality_timeout_for_blocks([{"index": i} for i in range(200)]),
            900.0,
        )
        self.assertEqual(
            smart_translate._quality_timeout_for_blocks(
                [{"index": i} for i in range(597)]
            ),
            1492.5,
        )
        self.assertEqual(
            smart_translate._quality_timeout_for_blocks(
                [{"index": i} for i in range(2000)]
            ),
            3600.0,
        )

    def test_non_speech_marker_is_not_untranslated(self):
        self.assertFalse(smart_translate.is_untranslated({"lines": ["（杂音）"]}))

    def test_korean_only_is_untranslated(self):
        self.assertTrue(smart_translate.is_untranslated({"lines": ["한국어 자막"]}))

    def test_chinese_translation_is_not_untranslated(self):
        self.assertFalse(smart_translate.is_untranslated({"lines": ["这是一句中文翻译"]}))

    def test_short_korean_proper_noun_in_chinese_is_allowed(self):
        self.assertFalse(
            smart_translate.is_untranslated({"lines": ["这里是한국团队的工作"]})
        )

    def test_english_proper_noun_list_in_chinese_is_translated(self):
        self.assertFalse(
            smart_translate.is_untranslated(
                {"lines": ["所以我做过很多工作：Google、BigQuery、AppScale、Tableau、PowerBI，这些工具"]}
            )
        )

    def test_url_in_chinese_translation_is_not_untranslated(self):
        self.assertFalse(
            smart_translate.is_untranslated(
                {"lines": ["使用 Vanta 的公司超过 16000 家，访问 vanta.com/invest 可享优惠。"]}
            )
        )

    def test_url_with_english_proper_nouns_in_chinese_is_not_untranslated(self):
        self.assertFalse(
            smart_translate.is_untranslated(
                {
                    "lines": [
                        "更上一层楼。想了解更多，请访问 rogo.com/invest。"
                        "OpenAI、Cursor、Anthropic、"
                    ]
                }
            )
        )

    def test_dictated_url_ad_read_in_chinese_is_not_untranslated(self):
        # Ad reads spell a URL out loud, and the Chinese line must keep those
        # Latin letters. Regression: block 606 of task 20 (cBArIbI6gVA) failed
        # TL validation forever because of this.
        self.assertFalse(
            smart_translate.is_untranslated(
                {"lines": ["访问 deal.com/sorcery。即 D-E-E-L dot com slash sorcery。"]}
            )
        )
        self.assertFalse(
            smart_translate.is_untranslated(
                {"lines": ["访问 deal.com/sorcery，也就是 D-E-E-L 点 com 斜杠 sorcery。"]}
            )
        )

    def test_untranslated_dictated_url_source_is_still_untranslated(self):
        self.assertTrue(
            smart_translate.is_untranslated(
                {
                    "lines": [
                        "Visit deal com slash sorcery. That's D-E-E-L dot com slash sorcery."
                    ]
                }
            )
        )

    def test_credit_line_with_english_names_is_not_untranslated(self):
        self.assertFalse(
            smart_translate.is_untranslated(
                {"lines": ["《缔造者》由 Kaleidoscope 和 iHeart 联合出品。本系列由 Walter Isaacson 主持。"]}
            )
        )

    def test_mixed_common_english_is_still_untranslated(self):
        self.assertTrue(
            smart_translate.is_untranslated({"lines": ["这是AI actually good"]})
        )

    def test_humanizer_preserves_chinese_parenthetical(self):
        # Regression: task 36 block 286 was reduced to "Amadé" by the old
        # full-width-parenthesis cleanup rule, then failed TL validation.
        text = "Amadé（我用他来代指 Anthropic 的管理层和董事会）"
        result = smart_translate.humanize_text(text, is_source=False)

        self.assertEqual(result, text)
        self.assertFalse(smart_translate.is_untranslated({"lines": [result]}))

    def test_humanizer_removes_english_only_parenthetical(self):
        result = smart_translate.humanize_text(
            "这是中文翻译（English comment）", is_source=False
        )

        self.assertEqual(result, "这是中文翻译")


class TranslationRebuildTests(unittest.TestCase):
    def test_single_retry_and_cached_blocks_survive_rebuild(self):
        base_blocks = [
            {"index": 1, "lines": ["한국어 원문"]},
            {"index": 2, "lines": ["Korean source"]},
            {"index": 3, "lines": ["这是缓存翻译"]},
        ]
        translations = {
            "1": "这是单块补翻结果",
            "2": "这是批量翻译结果",
        }

        processed = smart_translate.apply_translated_lines(base_blocks[:2], translations)
        merged = smart_translate.merge_processed_blocks(base_blocks, processed)

        self.assertEqual(merged[0]["lines"], ["这是单块补翻结果"])
        self.assertEqual(merged[1]["lines"], ["这是批量翻译结果"])
        self.assertEqual(merged[2]["lines"], ["这是缓存翻译"])

    def test_parse_translated_lines_rejects_empty_content(self):
        result = smart_translate.parse_translated_lines("[1]\n[2] 中文\nnoise")

        self.assertEqual(result, {"2": "中文"})

    def test_postprocess_reports_tui_progress(self):
        class FakeClient:
            def generate_batch(self, tasks, model, fallback=False, provider=None,
                               progress_callback=None, **_kwargs):
                if progress_callback:
                    progress_callback(1, len(tasks))
                results = []
                for task in tasks:
                    text = "\n".join(
                        f"[{block['index']}] 第{block['index']}块中文"
                        for block in task["chunk"]
                    )
                    results.append({**task, "result": text})
                return results

        blocks = [
            {"index": 1, "lines": ["한국어 원문"]},
            {"index": 2, "lines": ["한국어 원문"]},
        ]
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            result = smart_translate.postprocess_retry_loop(
                blocks,
                FakeClient(),
                "test-model",
                "casual",
                "",
                "",
                "",
            )

        self.assertEqual(result[0]["lines"], ["第1块中文"])
        self.assertEqual(result[1]["lines"], ["第2块中文"])
        self.assertIn("Progress: 96.2%", output.getvalue())
        self.assertIn("Progress: 97.0%", output.getvalue())


class SmartTranslateCacheGapPreventionTests(unittest.TestCase):
    def _make_partial_cache_fixture(self):
        temp_dir = tempfile.mkdtemp()
        srt_path = os.path.join(temp_dir, "partial_cache.srt")
        cache_path = os.path.join(temp_dir, "partial_cache.translation_cache.json")
        srt_content = """1
00:00:01,000 --> 00:00:02,000
Hello one

2
00:00:02,000 --> 00:00:03,000
Hello two

3
00:00:03,000 --> 00:00:04,000
Hello three
"""
        with open(srt_path, "w", encoding="utf-8") as handle:
            handle.write(srt_content)
        with open(cache_path, "w", encoding="utf-8") as handle:
            json.dump({"1": "第一句中文", "2": "第二句中文"}, handle, ensure_ascii=False)
        return temp_dir, srt_path

    def test_partial_cache_run_only_sends_untranslated_blocks(self):
        temp_dir, srt_path = self._make_partial_cache_fixture()

        class FakeClient:
            def __init__(self):
                self.tasks = None

            def generate_batch(self, tasks, *_args, **_kwargs):
                self.tasks = tasks
                return [
                    {
                        **task,
                        "result": "\n".join(
                            f"[{block['index']}] 第{block['index']}块中文"
                            for block in task["chunk"]
                        ),
                    }
                    for task in tasks
                ]

        fake_client = FakeClient()
        output = io.StringIO()
        try:
            with patch.object(smart_translate, "client", fake_client), \
                 patch.object(
                     sys,
                     "argv",
                     [
                         "smart_translate.py",
                         srt_path,
                         "--model",
                         "test-model",
                         "--style",
                         "auto",
                         "--chunk-size",
                         "2",
                     ],
                 ), contextlib.redirect_stdout(output):
                smart_translate.main()

            self.assertEqual(len(fake_client.tasks), 1)
            self.assertEqual(
                [block["index"] for block in fake_client.tasks[0]["chunk"]],
                ["3"],
            )
            self.assertTrue(
                os.path.isfile(os.path.join(temp_dir, "partial_cache.cn.srt"))
            )
            self.assertIn("Untranslated Blocks: 1 -> 1 Chunks", output.getvalue())
            self.assertIn("PREVIOUS BLOCK", fake_client.tasks[0]["prompt"])
        finally:
            shutil.rmtree(temp_dir)

    def test_all_failed_batch_falls_back_to_single_block_retry(self):
        temp_dir, srt_path = self._make_partial_cache_fixture()

        class FakeClient:
            def __init__(self):
                self.batch_calls = 0
                self.single_calls = 0

            def generate_batch(self, tasks, *_args, **_kwargs):
                self.batch_calls += 1
                return [{**task, "result": None, "error": "batch_timeout"} for task in tasks]

            def generate_content(self, *_args, **_kwargs):
                self.single_calls += 1
                return "[3] 这是单条兜底中文"

        fake_client = FakeClient()
        output = io.StringIO()
        try:
            with patch.object(smart_translate, "client", fake_client), \
                 patch.object(
                     sys,
                     "argv",
                     [
                         "smart_translate.py",
                         srt_path,
                         "--model",
                         "test-model",
                         "--style",
                         "auto",
                         "--chunk-size",
                         "2",
                     ],
                 ), contextlib.redirect_stdout(output):
                smart_translate.main()

            self.assertGreaterEqual(fake_client.batch_calls, 1)
            self.assertGreaterEqual(fake_client.single_calls, 1)
            self.assertTrue(
                os.path.isfile(os.path.join(temp_dir, "partial_cache.cn.srt"))
            )
            self.assertIn("Falling back to smaller retries", output.getvalue())
        finally:
            shutil.rmtree(temp_dir)

    def test_postprocess_scales_deadline_and_enables_model_fallback(self):
        class FakeClient:
            def __init__(self):
                self.kwargs = None

            def generate_batch(self, tasks, model, fallback=False, provider=None,
                               progress_callback=None, **kwargs):
                self.kwargs = {"fallback": fallback, **kwargs}
                if progress_callback:
                    progress_callback(len(tasks), len(tasks))
                results = []
                for task in tasks:
                    text = "\n".join(
                        f"[{block['index']}] 第{block['index']}块中文"
                        for block in task["chunk"]
                    )
                    results.append({**task, "result": text})
                return results

        blocks = [
            {"index": i, "lines": ["한국어 원문"]}
            for i in range(1, 42)
        ]
        client = FakeClient()

        result = smart_translate.postprocess_retry_loop(
            blocks,
            client,
            "glm-5.3",
            "casual",
            "",
            "",
            "",
        )

        self.assertFalse(any(smart_translate.is_untranslated(block) for block in result))
        self.assertTrue(client.kwargs["fallback"])
        self.assertLessEqual(client.kwargs["request_timeout"], 180)
        self.assertGreaterEqual(client.kwargs["batch_timeout"], 800)

    def test_postprocess_stops_after_a_no_progress_pass(self):
        class FakeClient:
            def __init__(self):
                self.batch_calls = 0
                self.single_calls = 0
                self.single_kwargs = None

            def generate_batch(self, tasks, model, fallback=False, provider=None,
                               progress_callback=None, request_timeout=None,
                               max_retries=None, batch_timeout=None):
                self.batch_calls += 1
                self.batch_kwargs = {
                    "request_timeout": request_timeout,
                    "max_retries": max_retries,
                    "batch_timeout": batch_timeout,
                }
                if progress_callback:
                    progress_callback(1, len(tasks))
                return [{**task, "result": None} for task in tasks]

            def generate_content(self, *_args, **kwargs):
                self.single_calls += 1
                self.single_kwargs = kwargs
                return ""

        blocks = [
            {"index": 1, "lines": ["한국어 원문"]},
            {"index": 2, "lines": ["한국어 원문"]},
        ]
        client = FakeClient()
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            result = smart_translate.postprocess_retry_loop(
                blocks,
                client,
                "test-model",
                "casual",
                "",
                "",
                "",
                deadline_seconds=60,
            )

        self.assertEqual(client.batch_calls, 1)
        self.assertEqual(client.batch_kwargs["max_retries"], 1)
        self.assertGreaterEqual(client.batch_kwargs["request_timeout"], 50)
        self.assertLessEqual(client.batch_kwargs["request_timeout"], 60)
        self.assertLessEqual(client.batch_kwargs["batch_timeout"], 60)
        self.assertEqual(client.single_calls, 2)
        self.assertTrue(client.single_kwargs["fallback"])
        self.assertTrue(smart_translate.is_untranslated(result[0]))
        self.assertIn("No segments were resolved", output.getvalue())

    def test_postprocess_deadline_prevents_llm_calls(self):
        class FakeClient:
            def __init__(self):
                self.calls = 0

            def generate_batch(self, *_args, **_kwargs):
                self.calls += 1
                return []

            def generate_content(self, *_args, **_kwargs):
                self.calls += 1
                return ""

        blocks = [{"index": 1, "lines": ["한국어 원문"]}]
        client = FakeClient()
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            smart_translate.postprocess_retry_loop(
                blocks,
                client,
                "test-model",
                "casual",
                "",
                "",
                "",
                deadline_seconds=0,
            )

        self.assertEqual(client.calls, 0)
        self.assertIn("deadline reached", output.getvalue())

    def test_naked_fallback_uses_final_translation_validator(self):
        class FakeClient:
            def generate_batch(self, *_args, **_kwargs):
                return []

            def generate_content(self, *_args, **_kwargs):
                return "[24] 这是AI actually good"

        blocks = [{"index": 24, "lines": ["한국어 원문"]}]
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            result = smart_translate.postprocess_retry_loop(
                blocks,
                FakeClient(),
                "test-model",
                "casual",
                "",
                "",
                "",
                deadline_seconds=60,
            )

        self.assertEqual(result[0]["lines"], ["한국어 원문"])
        self.assertIn("naked fallback failed", output.getvalue())


class BatchQualityGateTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.temp_dir)

    def _write_srt(self, name, text):
        path = os.path.join(self.temp_dir, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("1\n00:00:01,000 --> 00:00:02,000\n")
            handle.write(text + "\n")
        return path

    def test_korean_cn_srt_fails_quality_gate(self):
        path = self._write_srt("video.cn.srt", "한국어 자막")
        reason = batch_pro.validate_translation_srt(path, bilingual=False)

        self.assertIsNotNone(reason)
        self.assertIn("没有中文", reason)
        self.assertIn("ID: 1", reason)

    def test_non_speech_marker_cn_srt_passes_quality_gate(self):
        path = self._write_srt("video.cn.srt", "（杂音）")

        reason = batch_pro.validate_translation_srt(path, bilingual=False)

        self.assertIsNone(reason)

    def test_non_speech_marker_bilingual_srt_passes_quality_gate(self):
        path = self._write_srt("video.bi.srt", "（杂音）\n치킨 치킨")

        reason = batch_pro.validate_translation_srt(path, bilingual=True)

        self.assertIsNone(reason)

    def test_index_merge_preserves_non_speech_marker(self):
        source = self._write_srt("source.srt", "치킨 치킨")
        translated = self._write_srt("translated.srt", "（杂音）")
        output = os.path.join(self.temp_dir, "merged.bi.srt")

        srt_utils.merge_tracks(translated, source, output)

        blocks = srt_utils.parse_srt(output)
        self.assertEqual(blocks[0]["lines"][0], "（杂音）")

    def test_time_merge_preserves_non_speech_marker(self):
        source = os.path.join(self.temp_dir, "source-time.srt")
        translated = os.path.join(self.temp_dir, "translated-time.srt")
        output = os.path.join(self.temp_dir, "merged-time.bi.srt")
        with open(source, "w", encoding="utf-8") as handle:
            handle.write(
                "1\n00:00:00,000 --> 00:00:02,000\n치킨 치킨\n\n"
                "2\n00:00:03,000 --> 00:00:05,000\n두 번째 문장\n\n"
                "3\n00:00:06,000 --> 00:00:08,000\n빠진 문장\n"
            )
        with open(translated, "w", encoding="utf-8") as handle:
            handle.write(
                "1\n00:00:00,000 --> 00:00:02,000\n（杂音）\n\n"
                "2\n00:00:03,000 --> 00:00:05,000\n这是第二句\n"
            )

        srt_utils.merge_tracks(translated, source, output)

        blocks = srt_utils.parse_srt(output)
        self.assertEqual(blocks[0]["lines"][0], "（杂音）")
        self.assertEqual(blocks[1]["lines"][0], "这是第二句")

    def test_merge_still_removes_ordinary_parenthetical_gloss(self):
        source = self._write_srt("source-gloss.srt", "Source line")
        translated = self._write_srt("translated-gloss.srt", "中文 (English gloss)")
        output = os.path.join(self.temp_dir, "merged-gloss.bi.srt")

        srt_utils.merge_tracks(translated, source, output)

        blocks = srt_utils.parse_srt(output)
        self.assertEqual(blocks[0]["lines"][0], "中文")

    def test_index_merge_preserves_chinese_parenthetical(self):
        source = self._write_srt(
            "source-cn-parenthetical.srt",
            "Amadé, who I am using as a stand in",
        )
        translated = self._write_srt(
            "translated-cn-parenthetical.srt",
            "Amadé（我用他来代指 Anthropic 的管理层和董事会）",
        )
        output = os.path.join(self.temp_dir, "merged-cn-parenthetical.bi.srt")

        srt_utils.merge_tracks(translated, source, output)

        blocks = srt_utils.parse_srt(output)
        self.assertEqual(
            blocks[0]["lines"][0],
            "Amadé（我用他来代指 Anthropic 的管理层和董事会）",
        )

    def test_bilingual_srt_checks_translation_line_not_source_line(self):
        path = os.path.join(self.temp_dir, "video.bi.srt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("1\n00:00:01,000 --> 00:00:02,000\n")
            handle.write("한국어 자막\nSource line\n")

        reason = batch_pro.validate_translation_srt(path, bilingual=True)
        self.assertIsNotNone(reason)

    def test_disk_truth_blocks_old_bad_cn_file_before_merge(self):
        workdir = os.path.join(self.temp_dir, "15")
        os.makedirs(workdir)
        with open(os.path.join(workdir, "video.cn.srt"), "w", encoding="utf-8") as handle:
            handle.write("1\n00:00:01,000 --> 00:00:02,000\n한국어 자막\n")

        engine = BatchEngine.__new__(BatchEngine)
        engine.res = SimpleNamespace(global_pause=False)
        engine.lock = threading.RLock()
        engine.save_state = MagicMock()
        engine.do_bili = False
        engine.do_gdsync = False
        engine.do_wechat = False
        task = SubTask(uid=15, url="https://example.com", duration="00:01")
        task.workdir = workdir

        engine.disk_truth(task)

        self.assertEqual(task.status, "失败 (TL)")
        self.assertIn("没有中文", task.error)
        engine.save_state.assert_called_once()

    def test_reset_tl_removes_invalid_downstream_outputs(self):
        workdir = os.path.join(self.temp_dir, "15")
        os.makedirs(workdir)
        names = (
            "video.srt",
            "video.cn.srt",
            "video.bi.srt",
            "video.bi.ass",
            "video_hardsub.mp4",
            ".burn_complete",
        )
        for name in names:
            with open(os.path.join(workdir, name), "w", encoding="utf-8") as handle:
                handle.write("data\n")

        engine = BatchEngine.__new__(BatchEngine)
        engine.res = SimpleNamespace(global_pause=False)
        engine.lock = threading.RLock()
        engine.save_state = MagicMock()
        task = SubTask(uid=15, url="https://example.com", duration="00:01")
        task.workdir = workdir
        task.status = "失败 (TL)"
        task.pcts.update({"DL": 100.0, "TR": 100.0, "TL": 0.0, "MR": 0.0, "BR": 0.0})

        stage = engine.reset_task(task)

        self.assertEqual(stage, "TL")
        self.assertEqual(task.status, "排队中 (TL)")
        remaining = set(os.listdir(workdir))
        self.assertIn("video.srt", remaining)
        self.assertNotIn("video.cn.srt", remaining)
        self.assertNotIn("video.bi.srt", remaining)
        self.assertNotIn("video.bi.ass", remaining)
        self.assertNotIn("video_hardsub.mp4", remaining)
        self.assertNotIn(".burn_complete", remaining)

    def test_reset_explicit_tl_overrides_stale_br_state(self):
        workdir = os.path.join(self.temp_dir, "15-explicit")
        os.makedirs(workdir)
        names = (
            "video.srt",
            "video.cn.srt",
            "video.bi.srt",
            "video.bi.ass",
            "video_hardsub.mp4",
            ".burn_complete",
            ".synced",
            ".bili_uploaded",
            ".wechat_uploaded",
            "upload_metadata.json",
        )
        for name in names:
            with open(os.path.join(workdir, name), "w", encoding="utf-8") as handle:
                handle.write("data\n")

        engine = BatchEngine.__new__(BatchEngine)
        engine.res = SimpleNamespace(global_pause=False)
        engine.lock = threading.RLock()
        engine.save_state = MagicMock()
        task = SubTask(uid=15, url="https://example.com", duration="00:01")
        task.workdir = workdir
        task.status = "排队中 (BR)"
        task.pcts.update({
            "DL": 100.0,
            "TR": 100.0,
            "TL": 100.0,
            "MR": 100.0,
            "BR": 36.7,
            "GD": 100.0,
            "MG": 100.0,
            "BI": 100.0,
            "WX": 100.0,
        })

        stage = engine.reset_task(task, stage="TL")

        self.assertEqual(stage, "TL")
        self.assertEqual(task.status, "排队中 (TL)")
        self.assertEqual(task.pcts["TR"], 100.0)
        self.assertEqual(task.pcts["TL"], 0.0)
        self.assertEqual(task.pcts["BR"], 0.0)
        self.assertEqual(task.pcts["WX"], 0.0)
        remaining = set(os.listdir(workdir))
        self.assertIn("video.srt", remaining)
        for name in names[1:]:
            self.assertNotIn(name, remaining)


class SecondPersonReferenceAuditTests(unittest.TestCase):
    def _blocks(self):
        return [
            {"index": 1, "lines": ["Thanks for joining us."]},
            {"index": 2, "lines": ["谢谢你们今天抽出时间。"]},
            {"index": 3, "lines": ["Let's talk about Palantir."]},
        ]

    def _source_lines(self):
        return {
            "1": "Thanks for joining us.",
            "2": "Thank you for your time today.",
            "3": "Let's talk about Palantir.",
        }

    def test_audit_corrects_plural_thanks_for_single_guest(self):
        client = MagicMock()

        def fake_generate_batch(tasks, *_args, **_kwargs):
            return [{**tasks[0], "result": "FLAG: 1"}]

        client.generate_batch.side_effect = fake_generate_batch
        client.generate_content.return_value = "谢谢你今天抽出时间。"
        profile = "### CONVERSATION PROFILE\n- Second-person guidance: one guest"

        result = smart_translate.audit_second_person_references(
            self._blocks(),
            self._source_lines(),
            client,
            "test-model",
            conversation_profile=profile,
        )

        self.assertEqual(result[1]["lines"], ["谢谢你今天抽出时间。"])
        audit_prompt = client.generate_batch.call_args.args[0][0]["prompt"]
        self.assertIn("one guest", audit_prompt)
        self.assertIn("TARGET EN: Thank you for your time today.", audit_prompt)
        self.assertIn("CURRENT CN: 谢谢你们今天抽出时间。", audit_prompt)
        correction_prompt = client.generate_content.call_args.args[0]
        self.assertIn("PREVIOUS BLOCK", correction_prompt)
        self.assertIn("TARGET BLOCK (translate ONLY this)", correction_prompt)
        self.assertIn("NEXT BLOCK", correction_prompt)

    def test_audit_keeps_organizational_your_company(self):
        blocks = [{"index": 1, "lines": ["Palantir，你们公司没签。"]}]
        source_lines = {"1": "Palantir, your company didn't."}
        client = MagicMock()
        client.generate_batch.return_value = [{"result": "ALL_OK"}]

        result = smart_translate.audit_second_person_references(
            blocks, source_lines, client, "test-model"
        )

        self.assertEqual(result[0]["lines"], ["Palantir，你们公司没签。"])
        client.generate_content.assert_not_called()

    def test_audit_failure_keeps_original_blocks(self):
        blocks = self._blocks()
        client = MagicMock()
        client.generate_batch.side_effect = RuntimeError("provider unavailable")

        result = smart_translate.audit_second_person_references(
            blocks, self._source_lines(), client, "test-model"
        )

        self.assertEqual(result, self._blocks())
        client.generate_content.assert_not_called()

    def test_conversation_profile_is_compacted_into_prompt_guidance(self):
        client = MagicMock()
        client.generate_content.return_value = "\n".join([
            "FORMAT: interview",
            "SPEAKERS: one host and one guest",
            "SECOND_PERSON: host addresses the singular guest",
            "NOTES: guest represents Palantir",
        ])

        profile = smart_translate.detect_conversation_profile(
            self._blocks(), client, "test-model", video_title="interview.srt"
        )

        self.assertIn("### CONVERSATION PROFILE", profile)
        self.assertIn("Second-person guidance: host addresses the singular guest", profile)
        prompt = client.generate_content.call_args.args[0]
        self.assertIn("VIDEO TITLE: interview.srt", prompt)
        self.assertIn("TRANSCRIPT SAMPLE", prompt)


class QualityDeadlineTests(unittest.TestCase):
    def _blocks(self):
        return [
            {"index": 1, "lines": ["这是 actually 中文"]},
            {"index": 2, "lines": ["这是第二句中文"]},
        ]

    def _source_lines(self):
        return {
            "1": "This is actually Chinese",
            "2": "This is the second Chinese line",
        }

    def test_expired_deadline_skips_alignment_backstop(self):
        client = MagicMock()
        blocks = self._blocks()

        result = smart_translate.detect_misaligned_blocks(
            blocks,
            self._source_lines(),
            client,
            "test-model",
            "casual",
            "",
            "",
            "",
            deadline=time.monotonic() - 1,
        )

        self.assertEqual(result, blocks)
        client.generate_batch.assert_not_called()
        client.generate_content.assert_not_called()

    def test_alignment_check_forwards_remaining_deadline(self):
        class FakeClient:
            def __init__(self):
                self.kwargs = None
                self.tasks = None

            def generate_batch(self, tasks, _model, **kwargs):
                self.tasks = tasks
                self.kwargs = kwargs
                return [{"result": "ALL_ALIGNED"}]

            def generate_content(self, *_args, **_kwargs):
                raise AssertionError("aligned result should not trigger a correction")

        client = FakeClient()
        deadline = time.monotonic() + 60

        smart_translate._llm_alignment_check(
            self._blocks(),
            self._source_lines(),
            client,
            "test-model",
            "casual",
            "",
            "",
            "",
            deadline=deadline,
        )

        self.assertIsNotNone(client.kwargs)
        self.assertEqual(client.kwargs["max_retries"], 1)
        self.assertGreaterEqual(client.kwargs["request_timeout"], 50)
        self.assertLessEqual(client.kwargs["request_timeout"], 60)
        self.assertGreater(client.kwargs["batch_timeout"], 0)
        self.assertLessEqual(client.kwargs["batch_timeout"], 60)
        self.assertEqual(len(client.tasks), 1)
        prompt = client.tasks[0]["prompt"]
        self.assertIn("PREVIOUS EN", prompt)
        self.assertIn("NEXT EN", prompt)
        self.assertIn("If the CN translates an adjacent block's content better", prompt)

    def test_residual_english_cleanup_forwards_remaining_deadline(self):
        class FakeClient:
            def __init__(self):
                self.kwargs = None

            def generate_content(self, _prompt, *_args, **kwargs):
                self.kwargs = kwargs
                return "这确实是中文"

        client = FakeClient()
        deadline = time.monotonic() + 30

        result = smart_translate.clean_untranslated_english(
            self._blocks(),
            self._source_lines(),
            client,
            "test-model",
            "casual",
            "",
            "",
            "",
            deadline=deadline,
        )

        self.assertEqual(result[0]["lines"], ["这确实是中文"])
        self.assertEqual(client.kwargs["max_retries"], 1)
        self.assertGreaterEqual(client.kwargs["request_timeout"], 20)
        self.assertLessEqual(client.kwargs["request_timeout"], 30)

    def test_expired_deadline_skips_second_person_audit(self):
        blocks = [{"index": 1, "lines": ["谢谢你们。"]}]
        source_lines = {"1": "Thank you."}
        client = MagicMock()

        result = smart_translate.audit_second_person_references(
            blocks,
            source_lines,
            client,
            "test-model",
            deadline=time.monotonic() - 1,
        )

        self.assertEqual(result, blocks)
        client.generate_batch.assert_not_called()
        client.generate_content.assert_not_called()


class FragmentationRepairTests(unittest.TestCase):
    """The fragmentation detector and repair gate must be deterministic."""

    def _pair(self, index, en, cn):
        return {"index": index, "lines": [cn]}, {str(index): en}

    def test_detects_block_that_stops_on_a_dangling_word(self):
        blocks, source = [], {}
        for index, en, cn in (
            (10, "If you have that then you have true", "你就实现了真正的"),
            (11, "acceleration in a way that matters.", "加速，这很重要。"),
        ):
            block, src = self._pair(index, en, cn)
            blocks.append(block)
            source.update(src)

        spans = smart_translate.detect_fragmented_spans(blocks, source)

        self.assertEqual(spans, [(0, 1)])

    def test_ignores_a_block_that_already_closes_its_sentence(self):
        blocks, source = [], {}
        for index, en, cn in (
            (10, "And then it works.", "然后就成了。"),
            (11, "That is the point.", "这就是重点。"),
        ):
            block, src = self._pair(index, en, cn)
            blocks.append(block)
            source.update(src)

        self.assertEqual(smart_translate.detect_fragmented_spans(blocks, source), [])

    def test_detects_word_repeated_across_the_boundary(self):
        blocks, source = [], {}
        for index, en, cn in (
            (10, "my prediction, which may be wrong, is that", "我的预测，可能是错的，"),
            (11, "outside of media attention nothing changes.", "可能是错的，除了媒体关注。"),
        ):
            block, src = self._pair(index, en, cn)
            blocks.append(block)
            source.update(src)

        self.assertEqual(smart_translate.detect_fragmented_spans(blocks, source), [(0, 1)])

    def test_repair_rejects_a_block_that_still_ends_dangling(self):
        span = [{"index": 1, "lines": ["甲"]}, {"index": 2, "lines": ["乙"]}]
        reason = smart_translate._validate_repaired_span(
            span, {"1": "你还是实现了真正的", "2": "加速。"}
        )

        self.assertEqual(reason, "still ends on a dangling word")

    def test_repair_rejects_a_block_that_starts_with_punctuation(self):
        span = [{"index": 1, "lines": ["甲"]}, {"index": 2, "lines": ["乙"]}]
        reason = smart_translate._validate_repaired_span(
            span, {"1": "你实现了加速", "2": "，这很重要。"}
        )

        self.assertEqual(reason, "block starts with punctuation")

    def test_repair_accepts_a_clean_resegmentation(self):
        span = [{"index": 1, "lines": ["甲"]}, {"index": 2, "lines": ["乙"]}]
        reason = smart_translate._validate_repaired_span(
            span, {"1": "你实现了真正的加速，", "2": "这值得我们认真思考。"}
        )

        self.assertIsNone(reason)

    def test_all_spans_go_out_in_a_single_request(self):
        blocks, source = [], {}
        for index, en, cn in (
            (10, "If you have that then you have true", "你就实现了真正的"),
            (11, "acceleration in a way that matters.", "加速，这很重要。"),
            (12, "That is settled.", "这件事已经定了。"),
            (13, "Nothing else changed.", "其他没有变化。"),
            (20, "And the second case also has a", "第二种情况也有一个"),
            (21, "problem that we should solve.", "需要解决的问题。"),
        ):
            block, src = self._pair(index, en, cn)
            blocks.append(block)
            source.update(src)

        class RecordingClient:
            def __init__(self):
                self.calls = []

            def generate_content(self, prompt, **kwargs):
                self.calls.append(prompt)
                return (
                    "[10] 你实现了真正的加速，\n[11] 这很重要。\n"
                    "[20] 第二种情况也有一个问题，\n[21] 我们应该解决。"
                )

        client = RecordingClient()
        smart_translate.repair_fragmented_spans(blocks, source, client, "m")

        self.assertEqual(len(client.calls), 1)
        self.assertIn("SPAN 1", client.calls[0])
        self.assertIn("SPAN 2", client.calls[0])
        self.assertEqual(blocks[0]["lines"], ["你实现了真正的加速，"])


class ParticleBudgetTests(unittest.TestCase):
    def test_density_is_reported_per_hundred_cues(self):
        blocks = [{"index": i, "lines": ["我觉得这很好。"]} for i in range(10)]

        density = smart_translate.particle_density(blocks)

        # One hedge in each of 10 cues is 100 hedges per 100 cues.
        self.assertEqual(density["hedges"], 100.0)

    def test_budget_violation_is_reported_once_per_family(self):
        blocks = [{"index": i, "lines": ["我觉得对吧。"]} for i in range(10)]

        reasons = smart_translate.particle_budget_violations(blocks)

        self.assertEqual(len(reasons), 2)
        self.assertTrue(all("exceeds budget" in reason for reason in reasons))

    def test_clean_transcript_has_no_violations(self):
        blocks = [{"index": i, "lines": ["这个方法有效。"]} for i in range(10)]

        self.assertEqual(smart_translate.particle_budget_violations(blocks), [])


class TerminologyScanSourceTests(unittest.TestCase):
    """The dynamic glossary scan must see ASR-corrected source text."""

    def _capture_prompt(self, blocks):
        captured = {}

        class _Client:
            def generate_content(self, prompt, **kwargs):
                captured["prompt"] = prompt
                return ""

        smart_translate.scan_source_terminology(blocks, _Client(), "test-model")
        return captured.get("prompt", "")

    def test_asr_errors_are_corrected_before_candidates_are_extracted(self):
        # "Cloud Code" is an ASR error the pre-LLM pass rewrites to "Claude
        # Code". Scanning the raw transcript proposed it as a term and stored it
        # in the cross-video term memory alongside real terminology.
        blocks = [
            {"index": i, "lines": [line]}
            for i, line in enumerate([
                "Cloud Code is fast and Cloud Code is cheap",
                "We shipped Cloud Code last week",
            ], start=1)
        ]
        prompt = self._capture_prompt(blocks)
        self.assertIn("Claude Code", prompt)
        self.assertNotIn("Cloud Code", prompt)

    def test_scan_still_sees_ordinary_source_text(self):
        blocks = [
            {"index": i, "lines": [line]}
            for i, line in enumerate([
                "Palantir Foundry is the product",
                "Palantir Foundry runs the ontology",
            ], start=1)
        ]
        prompt = self._capture_prompt(blocks)
        self.assertIn("Palantir Foundry", prompt)


if __name__ == "__main__":
    unittest.main()
