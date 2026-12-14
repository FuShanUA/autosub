import os
import sys
import tempfile
import unittest
import locale
from types import SimpleNamespace
from unittest.mock import patch


TEST_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(TEST_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import autosub_gui
import customtkinter as ctk
import tkinter as tk
from Library.Tools.hardsubber import srt_to_ass

AutoSubGUI = autosub_gui.AutoSubGUI


class SystemFontTests(unittest.TestCase):
    def tearDown(self):
        # The fake fc-list output must not leak into later GUI builds, or
        # their font dropdowns would offer the canned four families only.
        autosub_gui._SYSTEM_FONT_CACHE.clear()
        autosub_gui._SYSTEM_FONT_LABELS.clear()

    def test_fontconfig_results_are_deduplicated_and_sorted(self):
        autosub_gui._SYSTEM_FONT_CACHE.clear()
        outputs = {
            ":lang=zh": "Zed,zed\nArial,Arial\nPingFang SC\nArial\nSTKaiti\n",
            ":lang=ja": "Hiragino Sans\n",
        }

        def fake_run(cmd, **kwargs):
            return SimpleNamespace(returncode=0, stdout=outputs.get(cmd[1], ""), stderr="")

        with patch.object(autosub_gui.shutil, "which", return_value="/usr/bin/fc-list"), \
             patch.object(autosub_gui.subprocess, "run", side_effect=fake_run) as mock_run:
            families = autosub_gui.system_font_families("cn", "STKaiti")

        self.assertEqual(families, ["Arial", "PingFang SC", "STKaiti", "Zed"])
        self.assertEqual(mock_run.call_args_list[0].args[0][1], ":lang=zh")

    def test_cjk_families_are_excluded_from_other_languages(self):
        autosub_gui._SYSTEM_FONT_CACHE.clear()
        outputs = {
            ":lang=en": "Arial\nPingFang SC\nHiragino Sans\n",
            ":lang=zh": "PingFang SC\n",
            ":lang=ja": "Hiragino Sans\n",
        }

        def fake_run(cmd, **kwargs):
            return SimpleNamespace(returncode=0, stdout=outputs.get(cmd[1], ""), stderr="")

        with patch.object(autosub_gui.shutil, "which", return_value="/usr/bin/fc-list"), \
             patch.object(autosub_gui.subprocess, "run", side_effect=fake_run):
            families = autosub_gui.system_font_families("en")

        self.assertEqual(families, ["Arial"])

    def test_fc_list_is_found_outside_a_minimal_path(self):
        with patch.object(autosub_gui.shutil, "which", return_value=None), \
             patch.object(autosub_gui.os.path, "exists",
                          side_effect=lambda p: p == autosub_gui._FC_LIST_CANDIDATES[0]):
            self.assertEqual(
                autosub_gui._fontconfig_executable(), autosub_gui._FC_LIST_CANDIDATES[0]
            )

    def test_families_still_resolve_when_path_lacks_fc_list(self):
        autosub_gui._SYSTEM_FONT_CACHE.clear()
        result = SimpleNamespace(returncode=0, stdout="Kaiti SC\nSTKaiti\n", stderr="")
        with patch.object(autosub_gui.shutil, "which", return_value=None), \
             patch.object(autosub_gui.os.path, "exists", return_value=True), \
             patch.object(autosub_gui.subprocess, "run", return_value=result) as mock_run:
            families = autosub_gui.system_font_families("cn")

        self.assertEqual(families, ["Kaiti SC", "STKaiti"])
        self.assertEqual(mock_run.call_args.args[0][0], autosub_gui._FC_LIST_CANDIDATES[0])

    def test_family_labels_prefer_the_localized_name(self):
        autosub_gui._SYSTEM_FONT_LABELS.clear()
        output = (
            "Kaiti SC,楷体-簡,楷体-简\ten,zh-tw,zh-cn\n"
            "Sarasa Gothic SC\ten\n"
        )

        def fake_run(cmd, **kwargs):
            return SimpleNamespace(returncode=0, stdout=output, stderr="")

        with patch.object(autosub_gui.shutil, "which", return_value="/usr/bin/fc-list"), \
             patch.object(autosub_gui.subprocess, "run", side_effect=fake_run) as mock_run:
            labels = autosub_gui._fontconfig_family_labels("zh")

        self.assertEqual(labels, {"Kaiti SC": "楷体-简"})
        self.assertIn("--format", mock_run.call_args.args[0])

    def test_font_choices_pair_labels_with_canonical_families(self):
        autosub_gui._SYSTEM_FONT_CACHE.clear()
        autosub_gui._SYSTEM_FONT_LABELS.clear()
        outputs = {
            ":lang=zh": "Kaiti SC\nSTKaiti\n",
            ":lang=ja": "",
        }
        label_output = "Kaiti SC,楷体-简\ten,zh-cn\nSTKaiti\ten\n"

        def fake_run(cmd, **kwargs):
            stdout = label_output if "--format" in cmd else outputs.get(cmd[1], "")
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

        with patch.object(autosub_gui.shutil, "which", return_value="/usr/bin/fc-list"), \
             patch.object(autosub_gui.subprocess, "run", side_effect=fake_run):
            choices, mapping = autosub_gui.system_font_choices("cn", "STKaiti")

        self.assertEqual(choices, ["华文楷体", "楷体-简"])
        self.assertEqual(mapping, {"楷体-简": "Kaiti SC", "华文楷体": "STKaiti"})

    def test_web_sourced_aliases_cover_common_faces(self):
        aliases = autosub_gui._FONT_LABEL_ALIASES
        self.assertEqual(aliases["Apple LiGothic"], "苹果俪中黑")
        self.assertEqual(aliases["Apple LiSung"], "苹果俪细宋")
        self.assertEqual(aliases["LiHei Pro"], "俪黑 Pro")
        self.assertEqual(aliases["Hei"], "黑体")
        self.assertEqual(aliases["Kai"], "楷体")
        self.assertEqual(aliases["Sarasa Mono K"], "等距更纱黑体 K")
        self.assertEqual(aliases["Sarasa Term SC"], "等距更纱黑体 Term SC")
        self.assertEqual(aliases["BIZ UDGothic"], "BIZ UDゴシック")
        self.assertEqual(aliases["Osaka"], "大阪")

    def test_chinese_choices_are_ordered_by_pinyin(self):
        try:
            previous = locale.setlocale(locale.LC_COLLATE)
            locale.setlocale(locale.LC_COLLATE, "zh_CN.UTF-8")
            locale.setlocale(locale.LC_COLLATE, previous)
        except locale.Error:
            self.skipTest("zh_CN.UTF-8 collation unavailable")
        ordered = autosub_gui._sorted_by_pinyin(
            ["苹果俪中黑", "报隶-简", "华文楷体", "黑体"]
        )
        self.assertEqual(ordered, ["报隶-简", "黑体", "华文楷体", "苹果俪中黑"])


class BackgroundOpacityTests(unittest.TestCase):
    def test_ass_background_alpha_follows_opacity(self):
        parsed = [
            {
                "s": "0:00:00.00",
                "e": "0:00:02.00",
                "cn": "测试",
                "en": "test",
            }
        ]

        for opacity, expected_alpha in ((100, "&H00&"), (81, "&H30&"), (0, "&HFF&")):
            with self.subTest(opacity=opacity):
                config = srt_to_ass.TkinterConfig()
                config.bg_opacity = opacity

                with tempfile.TemporaryDirectory() as temp_dir:
                    output_path = os.path.join(temp_dir, "output.ass")
                    srt_to_ass.generate_ass(parsed, output_path, config)
                    with open(output_path, encoding="utf-8") as handle:
                        content = handle.read()

                self.assertIn(f"\\alpha{expected_alpha}", content)


class BackgroundBoxColorTests(unittest.TestCase):
    def test_ass_box_colour_follows_config(self):
        parsed = [
            {"s": "0:00:00.00", "e": "0:00:02.00", "cn": "测试", "en": "test"}
        ]
        config = srt_to_ass.TkinterConfig()
        config.bg_color = "Navy"

        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = os.path.join(temp_dir, "output.ass")
            srt_to_ass.generate_ass(parsed, output_path, config)
            with open(output_path, encoding="utf-8") as handle:
                content = handle.read()

        self.assertIn("\\c&H382818&", content)
        self.assertNotIn("&H101010&", content)


class PreviewColorTests(unittest.TestCase):
    def test_ass_names_resolve_to_rgb(self):
        self.assertEqual(autosub_gui.ass_color_to_rgb("Gold"), (255, 215, 0))
        self.assertEqual(autosub_gui.ass_color_to_rgb("White"), (255, 255, 255))
        self.assertEqual(autosub_gui.ass_color_to_rgb("Gray"), (200, 200, 200))

    def test_unknown_values_fall_back_to_white(self):
        self.assertEqual(autosub_gui.ass_color_to_rgb("nonsense"), (255, 255, 255))

    def test_box_colour_names_resolve_to_rgb(self):
        self.assertEqual(autosub_gui.ass_box_color_to_rgb("Black"), (16, 16, 16))
        self.assertEqual(autosub_gui.ass_box_color_to_rgb("Navy"), (24, 40, 56))
        self.assertEqual(autosub_gui.ass_box_color_to_rgb("nonsense"), (16, 16, 16))


class PreviewPlanTests(unittest.TestCase):
    WIDTH, HEIGHT = 520, 293

    def options(self, **overrides):
        base = {
            "mode": "bilingual",
            "main_lang": "cn",
            "cn_font": "STKaiti",
            "en_font": "Calibri",
            "cn_size": "60",
            "en_size": "36",
            "cn_color": "Gold",
            "en_color": "White",
            "bg_box": True,
            "bg_opacity": 81,
        }
        base.update(overrides)
        return base

    def plan(self, **overrides):
        return autosub_gui.subtitle_preview_plan(self.WIDTH, self.HEIGHT, self.options(**overrides))

    def test_bilingual_stacks_the_main_language_on_top(self):
        plan = self.plan()
        self.assertEqual(
            [line["text"] for line in plan["lines"]],
            [autosub_gui.PREVIEW_SAMPLE_CN, autosub_gui.PREVIEW_SAMPLE_EN],
        )
        self.assertLess(plan["lines"][0]["center_y"], plan["lines"][1]["center_y"])

    def test_main_language_en_puts_english_on_top(self):
        plan = self.plan(main_lang="en")
        self.assertEqual(plan["lines"][0]["text"], autosub_gui.PREVIEW_SAMPLE_EN)
        self.assertEqual(plan["lines"][0]["color"], (255, 255, 255))

    def test_single_language_modes_drop_the_other_track(self):
        for mode, sample in (("cn", autosub_gui.PREVIEW_SAMPLE_CN),
                             ("en", autosub_gui.PREVIEW_SAMPLE_EN)):
            with self.subTest(mode=mode):
                plan = self.plan(mode=mode)
                self.assertEqual([line["text"] for line in plan["lines"]], [sample])

    def test_font_size_scales_the_line_and_the_box(self):
        small = self.plan(cn_size="40")
        big = self.plan(cn_size="96")
        self.assertLess(small["lines"][0]["size"], big["lines"][0]["size"])
        self.assertLess(small["box"][2] - small["box"][0], big["box"][2] - big["box"][0])
        self.assertLess(small["box"][3] - small["box"][1], big["box"][3] - big["box"][1])

    def test_background_box_follows_the_toggle(self):
        self.assertIsNotNone(self.plan()["box"])
        self.assertIsNone(self.plan(bg_box=False)["box"])

    def test_opacity_is_clamped_to_a_fraction(self):
        self.assertEqual(self.plan(bg_opacity=250)["box_opacity"], 1.0)
        self.assertEqual(self.plan(bg_opacity=-5)["box_opacity"], 0.0)
        self.assertAlmostEqual(self.plan(bg_opacity=81)["box_opacity"], 0.81)

    def test_preview_includes_the_note_band(self):
        plan = self.plan(note_on=True, note_top=12)
        self.assertIsNotNone(plan["note"])
        self.assertIsNone(plan["note_box"])
        # The note band sits above the subtitle block.
        self.assertLess(plan["note"]["center_y"], plan["lines"][0]["center_y"])
        boxed = self.plan(note_on=True, note_box=True)
        self.assertIsNotNone(boxed["note_box"])
        self.assertAlmostEqual(boxed["note_box_opacity"], 0.62)

    def test_preview_note_hidden_when_notes_are_off(self):
        self.assertIsNone(self.plan(note_on=False)["note"])


class StyleSectionLayoutTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        with patch.object(AutoSubGUI, "restore_pending_input", lambda _self: None):
            self.gui = AutoSubGUI(self.root)
        # canvas -> preview wrapper frame -> style section content frame
        self.content = self.gui.style_preview_canvas.master.master

    def tearDown(self):
        self.root.destroy()

    def cell_width(self, row, column):
        widget = self.content.grid_slaves(row=row, column=column)[0]
        # The English row wraps its combo plus the auto-pairing hint in a
        # transparent frame; measure the combo inside it.
        combos = [
            c for c in widget.winfo_children()
            if type(c).__name__ == "CTkComboBox"
        ]
        if combos:
            widget = combos[0]
        return int(widget.cget("width"))

    def cell_pady(self, row, column):
        return int(self.content.grid_slaves(row=row, column=column)[0].grid_info()["pady"])

    def test_style_rows_are_spaced(self):
        for row in (0, 2, 3, 4, 5, 7, 8):
            with self.subTest(row=row):
                self.assertEqual(self.cell_pady(row, 0), autosub_gui.STYLE_ROW_PADY)

    def test_matrix_font_column_shares_one_width(self):
        widths = {row: self.cell_width(row, 1) for row in (2, 3, 4, 5)}
        self.assertEqual(len(set(widths.values())), 1)
        # Auto-sized to the longest font family label in any track row.
        self.assertGreaterEqual(widths[2], 200)
        # The type cell holds the four multi-select checkboxes.
        type_wrap = self.content.grid_slaves(row=2, column=3)[0]
        self.assertEqual(len(type_wrap.winfo_children()), 4)
        self.assertEqual(
            self.cell_width(0, 3), self.gui._combo_width(["中文", "英文"])
        )

    def test_color_dropdowns_offer_the_full_palette(self):
        combo = self.content.grid_slaves(row=2, column=4)[0]
        expected = [autosub_gui.COLOR_LABELS.get(c, c) for c in autosub_gui.STYLE_COLOR_CHOICES]
        self.assertEqual(list(combo.cget("values")), expected)
        self.assertEqual(
            list(self.content.grid_slaves(row=3, column=4)[0].cget("values")),
            expected,
        )
        # The visible label must still resolve to the canonical ASS colour name.
        self.gui.cn_color_var.set(expected[0])
        self.assertEqual(
            self.gui._choice_value("cn_color_var"),
            autosub_gui.STYLE_COLOR_CHOICES[0],
        )

    def test_matrix_columns_share_one_header(self):
        headers = [
            str(self.content.grid_slaves(row=1, column=col)[0].cget("text"))
            for col in range(1, 6)
        ]
        self.assertEqual(headers, ["字体", "字号", "字型", "字体颜色", "描边颜色"])
        # Every track row fills the same five columns.
        for row in (2, 3, 4, 5):
            with self.subTest(row=row):
                for col in range(1, 6):
                    self.assertTrue(self.content.grid_slaves(row=row, column=col))

    def test_box_rows_share_aligned_labels(self):
        header = self.content.grid_slaves(row=6, column=1)[0]
        labels = [
            str(w.cget("text")) for w in header.winfo_children()
            if isinstance(w, ctk.CTkLabel)
        ]
        self.assertEqual(labels, ["启用", "不透明度", "背景颜色", "边框颜色", "垂直位置"])
        # Header labels must sit exactly above their controls.
        strip = self.content.grid_slaves(row=7, column=1)[0]
        controls = strip.winfo_children()
        header = self.content.grid_slaves(row=6, column=1)[0]
        labels = [w for w in header.winfo_children() if isinstance(w, ctk.CTkLabel)]
        self.root.update_idletasks()
        for label, control in zip(labels, controls):
            self.assertEqual(label.winfo_x(), control.winfo_x())
        for row in (7, 8):
            with self.subTest(row=row):
                strip = self.content.grid_slaves(row=row, column=1)[0]
                # checkbox, opacity, fill colour, border colour, offset group
                self.assertGreaterEqual(len(strip.winfo_children()), 5)

    def test_box_controls_only_editable_when_enabled(self):
        self.gui.bg_box_var.set(False)
        self.assertEqual(str(self.gui.bg_opacity_slider.cget("state")), "disabled")
        self.assertEqual(str(self.gui.sub_bottom_slider.cget("state")), "disabled")
        # Values stay visible so the default position is still readable.
        self.assertIn("%", self.gui.sub_bottom_value.cget("text"))
        self.gui.bg_box_var.set(True)
        self.assertEqual(str(self.gui.bg_opacity_slider.cget("state")), "normal")
        self.assertEqual(str(self.gui.sub_bottom_slider.cget("state")), "normal")

    def test_box_checkbox_has_no_side_text(self):
        strip = self.content.grid_slaves(row=7, column=1)[0]
        checkbox = strip.winfo_children()[0]
        self.assertEqual(str(checkbox.cget("text")), "")

    def test_type_multiselect_follows_the_exclusivity_rules(self):
        checks = self.gui.cn_type_checks
        recompute = self.gui.cn_recompute_type
        checks["normal"].set(True)
        recompute("normal")
        self.assertEqual(self.gui.cn_type_var.get(), "normal")
        # 斜体 clears 正常; 加粗 stacks with 斜体; 描边 stacks with both.
        checks["italic"].set(True)
        recompute("italic")
        self.assertFalse(checks["normal"].get())
        self.assertEqual(self.gui.cn_type_var.get(), "italic")
        checks["bold"].set(True)
        recompute("bold")
        self.assertEqual(self.gui.cn_type_var.get(), "italic+bold")
        checks["outline"].set(True)
        recompute("outline")
        self.assertEqual(self.gui.cn_type_var.get(), "italic+bold+outline")
        # 正常 may only survive together with 描边.
        checks["normal"].set(True)
        recompute("normal")
        self.assertEqual(self.gui.cn_type_var.get(), "outline")
        self.assertTrue(checks["normal"].get())

    def test_outline_color_editable_only_with_outline_tick(self):
        combo = self.content.grid_slaves(row=2, column=5)[0]
        checks = self.gui.cn_type_checks
        checks["outline"].set(False)
        self.gui.cn_recompute_type("outline")
        self.assertEqual(str(combo.cget("state")), "disabled")
        checks["outline"].set(True)
        self.gui.cn_recompute_type("outline")
        self.assertEqual(str(combo.cget("state")), "readonly")

    def test_preview_italic_shears_cjk_text(self):
        """Tk cannot slant CJK fonts, so the preview renders italic via PIL."""
        canvas = self.gui.style_preview_canvas
        plain = self.gui._preview_text_photo(
            canvas, "数据要素", "STKaiti", 40, False, False, (255, 215, 0), (0, 0, 0), 1,
        )
        ital = self.gui._preview_text_photo(
            canvas, "数据要素", "STKaiti", 40, False, True, (255, 215, 0), (0, 0, 0), 1,
        )
        self.assertIsNotNone(plain)
        self.assertIsNotNone(ital)
        self.assertGreater(ital.width(), plain.width())

    def test_font_dropdown_labels_translate_back_to_families(self):
        mapping = self.gui.font_family_maps["cn_font_var"]
        self.assertIn("STKaiti", mapping.values())
        label = next(key for key, value in mapping.items() if value == "STKaiti")
        self.gui.cn_font_var.set(label)
        self.assertEqual(self.gui._font_family("cn_font_var"), "STKaiti")
        # Legacy settings values that are already canonical keep working.
        self.gui.cn_font_var.set("Songti SC")
        self.assertEqual(self.gui._font_family("cn_font_var"), "Songti SC")

    def test_output_tab_is_scrollable(self):
        self.assertIsInstance(self.gui.tab2_body, ctk.CTkScrollableFrame)

    def test_backdrop_assets_ship_with_the_gui(self):
        for name in autosub_gui.PREVIEW_BACKDROPS.values():
            path = os.path.join(autosub_gui.CURRENT_DIR, name)
            self.assertTrue(os.path.exists(path), path)

    def test_backdrop_switch_changes_the_preview_image(self):
        dark = self.gui._preview_backdrop_image("dark")
        light = self.gui._preview_backdrop_image("light")
        self.assertEqual(dark.size, (autosub_gui.PREVIEW_WIDTH, autosub_gui.PREVIEW_HEIGHT))
        self.assertEqual(light.size, dark.size)
        self.assertNotEqual(dark.tobytes(), light.tobytes())

        canvas = self.gui.style_preview_canvas
        self.gui._on_preview_backdrop_change("亮")
        self.root.update()
        self.assertEqual(self.gui.preview_backdrop_var.get(), "light")
        images = [item for item in canvas.find_all() if canvas.type(item) == "image"]
        # Backdrop plus one rasterized text photo per rendered line/note.
        self.assertGreaterEqual(len(images), 2)
        self.assertTrue(self.gui._preview_text_photos)

    def test_preview_redraws_when_a_style_changes(self):
        canvas = self.gui.style_preview_canvas
        self.root.update()

        def plan():
            return autosub_gui.subtitle_preview_plan(
                autosub_gui.PREVIEW_WIDTH, autosub_gui.PREVIEW_HEIGHT,
                self.gui._style_preview_options(),
            )

        before = plan()
        self.assertEqual(before["lines"][0]["color"], (255, 215, 0))
        first_photos = list(self.gui._preview_text_photos)
        self.assertTrue(first_photos)

        self.gui.cn_color_var.set("White")
        self.root.update()
        after = plan()
        self.assertEqual(after["lines"][0]["color"], (255, 255, 255))
        # The canvas re-rendered: fresh photo objects replace the old ones.
        self.assertNotEqual(
            [id(p) for p in self.gui._preview_text_photos],
            [id(p) for p in first_photos],
        )

        self.gui.bg_box_var.set(False)
        self.root.update()
        plan = autosub_gui.subtitle_preview_plan(
            autosub_gui.PREVIEW_WIDTH, autosub_gui.PREVIEW_HEIGHT,
            self.gui._style_preview_options(),
        )
        self.assertIsNone(plan["box"])

    def test_box_color_reaches_the_preview_plan(self):
        self.gui.bg_color_var.set("Navy")
        self.root.update()
        plan = autosub_gui.subtitle_preview_plan(
            autosub_gui.PREVIEW_WIDTH, autosub_gui.PREVIEW_HEIGHT,
            self.gui._style_preview_options(),
        )
        self.assertEqual(plan["box_color"], (24, 40, 56))


if __name__ == "__main__":
    unittest.main()
