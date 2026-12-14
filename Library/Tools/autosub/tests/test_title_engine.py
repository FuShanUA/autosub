import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

AUTOSUB_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import autosub
import title_engine


class TitleEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="test_title_engine_")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_load_source_video_context_reads_info_json_rich_metadata(self):
        video = os.path.join(self.temp_dir, "Demo_Interview [abc123] [1080p]_hardsub.mp4")
        with open(video, "w", encoding="utf-8") as handle:
            handle.write("v")
        info_path = os.path.join(self.temp_dir, "Demo_Interview [abc123] [1080p].info.json")
        with open(info_path, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "title": "The Future of AI Is Absolutely Incredible (Spencer Huang)",
                    "channel": "Two Minute Papers",
                    "chapters": [
                        {"title": "Intro", "start_time": 0},
                        {"title": "Why Robots Are Hard", "start_time": 160},
                        {"title": "The Reality Gap", "start_time": 1541},
                    ],
                    "description": (
                        "Check out Sponsor here: https://example.com\n\n"
                        "00:00 Intro\n02:40 Why Robots Are Hard\n\n"
                        "Deep dive into Physical AI, Cosmos world models, and Sim-to-Real robotics."
                    ),
                },
                handle,
                ensure_ascii=False,
            )

        ctx = title_engine.load_source_video_context(video)
        self.assertEqual(ctx["source_title"], "The Future of AI Is Absolutely Incredible (Spencer Huang)")
        self.assertEqual(ctx["channel"], "Two Minute Papers")
        self.assertEqual(
            ctx["chapters"],
            ["00:00 Intro", "02:40 Why Robots Are Hard", "25:41 The Reality Gap"],
        )
        self.assertIn("Physical AI", ctx["source_description"])
        self.assertNotIn("Sponsor", ctx["source_description"])

    def test_prepare_transcript_for_metadata_keeps_full_and_samples_long(self):
        short_sub = "第一句。\n第二句。\n第三句。"
        self.assertEqual(
            title_engine.prepare_transcript_for_metadata(short_sub, max_chars=200),
            short_sub,
        )

        long_lines = [f"第{i:04d}句：探讨物理AI与机器人仿真现实迁移的核心问题。" for i in range(600)]
        sampled = title_engine.prepare_transcript_for_metadata("\n".join(long_lines), max_chars=4000)
        self.assertLessEqual(len(sampled), 4000)
        self.assertIn("第0000句", sampled)
        self.assertIn("第0599句", sampled)
        self.assertIn("中段均匀采样", sampled)

    def test_sanitize_and_validate_natural_chinese_titles(self):
        self.assertEqual(
            title_engine.sanitize_editorial_title("「我们把机器人送到阿拉斯加渔船，让它在边缘端像渔夫一样现学切鱼。」"),
            "我们把机器人送到阿拉斯加渔船，让它在边缘端像渔夫一样现学切鱼",
        )
        self.assertEqual(
            title_engine.sanitize_wechat_editorial_title("物理AI为何难过LLM？"),
            "物理AI为何难过LLM?",
        )

        valid_titles = (
            "物理AI为何比大语言模型更难。",
            "英伟达谈物理AI为何难过大模型",
            "人类觉得简单的拼乐高，机器人需要亚毫米级精度。",
            "我们把机器人送到阿拉斯加渔船，让它在边缘端像渔夫一样现学切鱼。",
        )
        for t in valid_titles:
            ok, reason = title_engine.validate_editorial_title(
                t,
                min_chars=10,
                max_chars=48,
                source_title="The Future of AI Is Absolutely Incredible (Spencer Huang)",
            )
            self.assertTrue(ok, f"Expected valid for {t!r}, got {reason}")

        invalid_titles = (
            "",
            "AI如何赋能企业底层逻辑",
            "深度解析物理AI的无限可能",
            "The Future of AI Is Absolutely Incredible",
            "在 SNU 的演讲中",
            "英伟达与机器人产业的",
            "这是一个超过十六个字符的视频号短标题测试",
        )
        for idx, t in enumerate(invalid_titles):
            ok, _ = title_engine.validate_editorial_title(
                t,
                min_chars=8,
                max_chars=16 if idx == len(invalid_titles) - 1 else 48,
                source_title="The Future of AI Is Absolutely Incredible (Spencer Huang)",
                is_wechat=(idx == len(invalid_titles) - 1),
            )
            self.assertFalse(ok, f"Expected invalid for {t!r}")

    def test_generate_unified_metadata_single_pass_and_opportunistic_wechat_cache(self):
        video = os.path.join(self.temp_dir, "Spencer_Huang_hardsub.mp4")
        with open(video, "w", encoding="utf-8") as handle:
            handle.write("v")
        llm_client = MagicMock()
        llm_client.generate_content.return_value = json.dumps(
            {
                "main_thesis": "物理AI因缺少交互数据与现实迁移难题而远难于大语言模型，需靠传统仿真与世界模型混合训练突破",
                "description": (
                    "Two Minute Papers 对话英伟达机器人产品负责人 Spencer Huang，剖析物理 AI 为何比大语言模型更难："
                    "实体世界缺少现成交互数据，仿真到现实存在端到端鸿沟。双方探讨了传统物理仿真与 Cosmos 世界模型混合训练、"
                    "Sonic 全身控制小模型以及边缘端持续学习的未来路径。"
                ),
                "bili_titles": [
                    "英伟达Spencer谈物理AI：为何难过大语言模型，如何靠混合仿真破局。",
                    "对话英伟达机器人负责人：物理AI的数据瓶颈与世界模型新路径",
                ],
                "wechat_titles": [
                    "物理AI为何比大模型更难?",
                    "英伟达谈物理AI破局之道",
                ],
                "cover_titles": [
                    "人类随手拼乐高，机器人却卡在亚毫米精度",
                    "物理AI不是下一个大模型，它是双向耦合的硬仗",
                ],
            },
            ensure_ascii=False,
        )

        res = title_engine.generate_unified_metadata(
            sub_text="我们探讨物理AI、世界模型Cosmos、Sonic全身控制与仿真到现实的端到端挑战。",
            full_sub_text="Spencer Huang 谈物理AI、Cosmos、Sonic 与 Sim-to-Real。",
            video_path=video,
            llm_client=llm_client,
            model_candidates=["glm-5.2", "qwen3.7-max"],
            source_context={
                "source_title": "The Future of AI Is Absolutely Incredible (Spencer Huang)",
                "channel": "Two Minute Papers",
                "chapters": [],
                "source_description": "",
            },
            include_wechat=False,
        )

        self.assertEqual(llm_client.generate_content.call_count, 1)
        self.assertEqual(res["title"], "英伟达Spencer谈物理AI：为何难过大语言模型，如何靠混合仿真破局")
        self.assertEqual(res["wechat_title"], "物理AI为何比大模型更难?")
        self.assertLessEqual(len(res["wechat_title"]), 16)
        self.assertEqual(res["cover_title"], "人类随手拼乐高，机器人却卡在亚毫米精度")
        self.assertIn("Spencer Huang", res["description"])

    def test_generate_unified_metadata_targeted_repair_and_model_cascade(self):
        video = os.path.join(self.temp_dir, "Test_hardsub.mp4")
        with open(video, "w", encoding="utf-8") as handle:
            handle.write("v")
        llm_client = MagicMock()
        first_bad_wx = json.dumps(
            {
                "main_thesis": "物理AI需要世界模型与物理仿真协同",
                "description": (
                    "本期节目深入讨论物理AI在真实世界落地的瓶颈，分析传统物理引擎与神经世界模型如何优势互补，"
                    "以及边缘端算力提升对机器人持续学习与自适应动作控制的重要意义。"
                ),
                "bili_titles": ["物理AI如何打通仿真与现实：世界模型与传统仿真协同路径"],
                "wechat_titles": ["这是一个明显超过十六个字的微信短标题候选"],
                "cover_titles": ["仿真里注定成功，真机落地却要端到端重来"],
            },
            ensure_ascii=False,
        )
        repair_wx = json.dumps(
            {
                "wechat_titles": ["物理AI如何跨越现实鸿沟?"],
            },
            ensure_ascii=False,
        )
        llm_client.generate_content.side_effect = [
            RuntimeError("temporary error"),
            first_bad_wx,
            repair_wx,
        ]

        res = title_engine.generate_unified_metadata(
            sub_text="讨论物理AI与世界模型仿真迁移的真实问题。",
            full_sub_text="讨论物理AI与世界模型仿真迁移的真实问题。",
            video_path=video,
            llm_client=llm_client,
            model_candidates=["glm-5.2", "qwen3.7-max"],
            include_wechat=True,
        )

        self.assertEqual(llm_client.generate_content.call_count, 3)
        self.assertEqual(res["wechat_title"], "物理AI如何跨越现实鸿沟?")
        self.assertLessEqual(len(res["wechat_title"]), 16)
        self.assertEqual(res["title"], "物理AI如何打通仿真与现实：世界模型与传统仿真协同路径")

    def test_generate_unified_metadata_reports_content_filter_error(self):
        video = os.path.join(self.temp_dir, "Blocked_hardsub.mp4")
        with open(video, "w", encoding="utf-8") as handle:
            handle.write("v")
        llm_client = MagicMock()
        llm_client.generate_content.side_effect = RuntimeError(
            "API Error (Status 400): Input data may contain inappropriate content"
        )

        res = title_engine.generate_unified_metadata(
            sub_text="讨论人工智能安全、风险和治理。",
            full_sub_text="讨论人工智能安全、风险和治理。",
            video_path=video,
            llm_client=llm_client,
            model_candidates=["glm-5.2"],
            include_wechat=False,
        )

        self.assertIn("inappropriate content", res["metadata_generation_error"])

    def test_passive_clipcut_plan_never_spawns_subprocess_by_default(self):
        hardsub = os.path.join(self.temp_dir, "video_hardsub.mp4")
        subtitle = os.path.join(self.temp_dir, "video.bi.srt")
        with open(hardsub, "w", encoding="utf-8") as handle:
            handle.write("v")
        with open(subtitle, "w", encoding="utf-8") as handle:
            handle.write("字幕\n")

        with patch.object(autosub.subprocess, "run") as mock_run:
            found = autosub._ensure_clipcut_plan(
                self.temp_dir,
                hardsub,
                subtitle,
                source_title="The Future of AI",
            )
        self.assertIsNone(found)
        mock_run.assert_not_called()

    def test_anchor_cover_hook_skips_generic_english_title_words(self):
        hook = autosub._anchor_cover_hook_with_context(
            "带有世界模型的神经模拟器很快会上线",
            form_title="",
            source_title="The Future of AI Is Absolutely Incredible (Spencer Huang)",
            description="访谈讨论了物理AI和世界模型。",
        )
        self.assertNotIn("Future访谈", hook)
        self.assertIn("Spencer", hook)


if __name__ == "__main__":
    unittest.main()
