import json
import os
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

from ttkbootstrap.style import Style

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import autosub_gui
from autosub_gui import (
    AutoSubGUI,
    create_gui,
    normalize_studio_theme,
    normalize_ui_mode,
    read_saved_ui_mode,
    resolve_ui_mode,
    strip_ui_cli_args,
    transcription_model_value,
)
from autosub_gui_studio import (
    STUDIO_PALETTES,
    AutoSubStudioGUI,
    StudioVideoRangeSelector,
    _StudioToggleSwitch,
)


class _IsolatedSettings:
    """Keep GUI tests from writing the user's real settings.json."""

    def _isolate_settings(self):
        self._settings_dir = tempfile.TemporaryDirectory()
        patcher = patch.object(
            autosub_gui,
            "SETTINGS_FILE",
            os.path.join(self._settings_dir.name, "settings.json"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._settings_dir.cleanup)


class TestDualUIModeResolution(unittest.TestCase):
    def test_normalize_and_strip_helpers(self):
        self.assertEqual(normalize_ui_mode("studio"), "studio")
        self.assertEqual(normalize_ui_mode(" STUDIO "), "studio")
        self.assertEqual(normalize_ui_mode("classic"), "classic")
        self.assertEqual(normalize_ui_mode("unknown"), "classic")
        self.assertEqual(normalize_ui_mode(None), "classic")

        self.assertEqual(normalize_studio_theme("dark"), "dark")
        self.assertEqual(normalize_studio_theme("light"), "light")
        self.assertEqual(normalize_studio_theme("other"), "light")

        self.assertEqual(
            strip_ui_cli_args(["-psn_0_1234", "--ui", "studio", "--foo=bar"]),
            ["-psn_0_1234", "--foo=bar"],
        )
        self.assertEqual(
            strip_ui_cli_args(["--ui=classic", "--baz"]),
            ["--baz"],
        )

    def test_resolve_ui_mode_reads_settings_and_allows_cli_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "settings.json")
            self.assertEqual(read_saved_ui_mode(cfg), "classic")

            with open(cfg, "w", encoding="utf-8") as fh:
                json.dump({"ui_mode": "studio"}, fh)
            self.assertEqual(read_saved_ui_mode(cfg), "studio")
            self.assertEqual(resolve_ui_mode(["-psn_0_999"], cfg), "studio")
            self.assertEqual(
                resolve_ui_mode(["--ui", "classic", "-psn_0_999"], cfg), "classic"
            )
            self.assertEqual(resolve_ui_mode(["--ui=studio"], cfg), "studio")


class TestClassicModeSwitcher(_IsolatedSettings, unittest.TestCase):
    def setUp(self):
        self._isolate_settings()
        self.root = tk.Tk()
        self.root.withdraw()
        with patch.object(AutoSubGUI, "restore_pending_input", lambda _s: None), \
             patch.object(AutoSubGUI, "fetch_bili_seasons_async", lambda _s: None), \
             patch.object(AutoSubGUI, "on_vendor_change", lambda _s, _e=None: None):
            self.gui = create_gui(self.root, ui_mode="classic")

    def tearDown(self):
        self.root.destroy()
        Style.instance = None

    def test_classic_header_exposes_switcher_and_locks_while_running(self):
        self.assertIsInstance(self.gui, AutoSubGUI)
        self.assertEqual(self.gui.ui_mode_btn.cget("text"), "切换新版")
        self.assertEqual(str(self.gui.ui_mode_btn.cget("state")), "normal")

        self.gui._set_run_state("running")
        self.assertEqual(str(self.gui.ui_mode_btn.cget("state")), "disabled")
        self.assertEqual(self.gui.header_status.cget("text"), "运行中")

        self.gui._set_run_state("paused")
        self.assertEqual(str(self.gui.ui_mode_btn.cget("state")), "disabled")
        self.assertEqual(self.gui.header_status.cget("text"), "已暂停")

        self.gui._set_run_state("idle")
        self.assertEqual(str(self.gui.ui_mode_btn.cget("state")), "normal")
        self.assertEqual(self.gui.header_status.cget("text"), "空闲")

    def test_switch_ui_mode_blocks_when_running_and_persists_when_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "settings.json")
            with patch.object(autosub_gui, "SETTINGS_FILE", cfg), \
                 patch.object(self.gui, "_relaunch_app") as mock_relaunch, \
                 patch("autosub_gui.messagebox.showwarning") as mock_warn:
                self.gui._set_run_state("running")
                self.assertFalse(self.gui._switch_ui_mode("studio"))
                mock_warn.assert_called_once()
                mock_relaunch.assert_not_called()

                self.gui._set_run_state("idle")
                self.assertTrue(self.gui._switch_ui_mode("studio"))
                mock_relaunch.assert_called_once()
                with open(cfg, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                self.assertEqual(saved["ui_mode"], "studio")


class TestAutoSubStudioGUI(_IsolatedSettings, unittest.TestCase):
    def setUp(self):
        self._isolate_settings()

    def _build_studio(self, studio_theme="light"):
        root = tk.Tk()
        root.withdraw()
        with patch.object(AutoSubStudioGUI, "restore_pending_input", lambda _s: None), \
             patch.object(AutoSubStudioGUI, "fetch_bili_seasons_async", lambda _s: None), \
             patch.object(AutoSubStudioGUI, "on_vendor_change", lambda _s, _e=None: None), \
             patch.object(
                 AutoSubStudioGUI,
                 "load_settings",
                 lambda _s: {
                     **AutoSubGUI.load_settings(_s),
                     "ui_mode": "studio",
                     "studio_theme": studio_theme,
                     "remove_ads": False,
                     "remove_sensitive": False,
                 },
             ):
            gui = create_gui(root, ui_mode="studio")
        return root, gui

    def test_builds_all_six_pages_and_dark_theme(self):
        root, gui = self._build_studio(studio_theme="dark")
        try:
            self.assertIsInstance(gui, AutoSubStudioGUI)
            self.assertEqual(gui.ui_mode, "studio")
            self.assertEqual(gui.studio_theme, "dark")
            self.assertEqual(gui.ui_mode_btn.cget("text"), "切换经典版")
            self.assertEqual(gui.theme_toggle_btn.cget("text"), "浅色")

            for tab_name, expected_key in (
                ("任务", "task"),
                ("样式", "style"),
                ("输出", "output"),
                ("模型", "model"),
                ("日志", "log"),
                ("历史", "history"),
            ):
                gui.notebook.set(tab_name)
                self.assertEqual(gui._studio_active_page, expected_key)
        finally:
            root.destroy()
            Style.instance = None

    def test_task_page_switches_conditional_cut_and_timeline(self):
        root, gui = self._build_studio()
        try:
            root.update_idletasks()
            self.assertEqual(gui.cut_strategy_frame.winfo_manager(), "")
            gui.remove_ads_var.set(True)
            root.update_idletasks()
            self.assertEqual(gui.cut_strategy_frame.winfo_manager(), "pack")
            gui.remove_ads_var.set(False)
            root.update_idletasks()
            self.assertEqual(gui.cut_strategy_frame.winfo_manager(), "")

            gui.transcription_enabled_var.set(True)
            gui.translation_enabled_var.set(True)
            gui.burn_enabled_var.set(True)
            gui.upload_enabled_var.set(True)
            self.assertIn("4 个环节", gui.start_btn.cget("text"))

            # Cookies path entry is hidden unless mode is local
            self.assertEqual(gui.cookies_path_entry.winfo_manager(), "")
            cookies_labels = {v: k for k, v in gui.font_family_maps["cookies_var"].items()}
            with patch("autosub_gui.filedialog.askopenfilename", return_value="/tmp/cookies.txt"):
                gui.cookies_var.set(cookies_labels["local"])
            root.update_idletasks()
            self.assertEqual(gui.cookies_path_entry.winfo_manager(), "pack")
            gui.cookies_var.set(cookies_labels["chrome"])
            root.update_idletasks()
            self.assertEqual(gui.cookies_path_entry.winfo_manager(), "")

            gui.video_range.set_duration(600, start=60, end=180)
            gui._on_preview_range(30, 90)
            self.assertEqual(gui.download_start_var.get(), "00:00:30")
            self.assertEqual(gui.download_end_var.get(), "00:01:30")
        finally:
            root.destroy()
            Style.instance = None

    def test_style_page_presets_track_switcher_and_large_preview(self):
        root, gui = self._build_studio()
        try:
            gui.notebook.set("样式")
            self.assertEqual(gui.style_preview_width, 680)
            self.assertEqual(gui.style_preview_height, 382)

            gui._apply_style_preset("minimal-outline")
            self.assertFalse(gui.bg_box_var.get())
            self.assertEqual(gui._choice_value("cn_color_var"), "White")

            gui._on_studio_track_switch("英文")
            self.assertEqual(gui._studio_active_track, "en")
            self.assertEqual(gui._studio_track_frames["en"].winfo_manager(), "pack")
            self.assertEqual(gui._studio_track_frames["cn"].winfo_manager(), "")

            gui._refresh_style_preview()
        finally:
            root.destroy()
            Style.instance = None

    def test_output_model_log_history_and_settings_roundtrip(self):
        root, gui = self._build_studio()
        try:
            # Output platform switcher & title cap
            gui._on_studio_platform_switch("微信视频号")
            gui._on_studio_pub_mode("公开发布")
            self.assertTrue(gui.wechat_public_var.get())
            gui.wechat_form_title_var.set("x" * 30)
            self.assertEqual(len(gui.wechat_form_title_var.get()), 16)

            # Custom OpenAI-compatible vendor visibility & placement
            gui.vendor_var.set("Alibaba (Bailian)")
            gui._sync_custom_vendor_visibility()
            self.assertEqual(gui.custom_base_frame.winfo_manager(), "")
            self.assertIn("DASHSCOPE_API_KEY", gui.model_env_hint_label.cget("text"))
            gui.vendor_var.set("自定义 (OpenAI 兼容)")
            gui._sync_custom_vendor_visibility()
            self.assertEqual(gui.custom_base_frame.winfo_manager(), "pack")
            self.assertIn("CUSTOM_API_BASE", gui.model_env_hint_label.cget("text"))
            siblings = list(gui.custom_base_frame.master.pack_slaves())
            self.assertLess(
                siblings.index(gui.custom_base_frame),
                siblings.index(gui._model_field_anchor),
            )
            gui.custom_base_url_var.set("https://example.com/v1")
            self.assertEqual(os.environ.get("CUSTOM_API_BASE"), "https://example.com/v1")

            # Log 6-stage timeline & filtering
            self.assertEqual(
                set(gui._studio_timeline_cards.keys()),
                {"download", "transcription", "translation", "burn", "cut", "upload"},
            )
            gui.log("🎬 Downloading video...")
            gui.log("⚠️ Minor warning")
            gui._on_studio_log_filter("警告与错误")
            rendered = gui.log_text.get("1.0", "end")
            self.assertIn("Minor warning", rendered)
            self.assertNotIn("Downloading", rendered)

            # History detail, specific badge, contextual header meta, load & resume
            demo_src = os.path.join(tempfile.gettempdir(), "studio_demo_resume.mp4")
            with open(demo_src, "wb") as handle:
                handle.write(b"x" * 2048)
            gui.task_history = [
                {
                    "updated_at": "12-06 08:42",
                    "name": "CleanCut Demo",
                    "source": demo_src,
                    "workdir": os.path.dirname(demo_src),
                    "completed": ["下载", "转录"],
                    "missing": ["上传"],
                }
            ]
            gui._render_studio_history_rows()
            gui.notebook.set("历史")
            self.assertIn("共 1 条记录 · 1 条待补全", gui.header_meta_label.cget("text"))
            self.assertIn("待上传", str(gui._studio_history_row_frames[0][1].winfo_children()[0].winfo_children()[-1].cget("text")))
            self.assertEqual(gui.hist_detail_name.cget("text"), "CleanCut Demo")
            gui.load_selected_history_input()
            self.assertEqual(gui.input_var.get(), demo_src)
            self.assertEqual(gui._studio_active_page, "task")
            with patch.object(gui, "start_process") as mock_start:
                gui._select_studio_history(0, explicit=True)
                gui.resume_selected_history()
                self.assertTrue(gui.upload_enabled_var.get())
                self.assertFalse(gui.burn_enabled_var.get())
                mock_start.assert_called_once()

            gui.notebook.set("样式")
            self.assertIn("4 轨配置", gui.header_meta_label.cget("text"))

            # Save settings round-trip
            with tempfile.TemporaryDirectory() as tmp:
                cfg = os.path.join(tmp, "settings.json")
                with patch.object(autosub_gui, "SETTINGS_FILE", cfg):
                    self.assertTrue(gui.save_settings(silent=True))
                with open(cfg, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                self.assertEqual(saved["ui_mode"], "studio")
                self.assertEqual(saved["studio_theme"], "light")
        finally:
            root.destroy()
            Style.instance = None

    def test_draft_group_mirrors_public_flags_and_fits_the_drawer(self):
        root, gui = self._build_studio()
        try:
            gui.notebook.set("输出")
            root.update_idletasks()

            # Both groups keep every box inside the 356px drawer. The old
            # one-line force group asked for 473px of a 306px column, which
            # halved 微信视频号 and pushed 小红书 out of sight.
            for boxes in (gui.draft_checkboxes, gui.force_checkboxes):
                self.assertEqual(
                    {"all", "bili", "wechat", "xhs"}, set(boxes)
                )
                for box in boxes.values():
                    row = box.master
                    self.assertLessEqual(row.winfo_reqwidth(), row.winfo_width())
                    self.assertLessEqual(
                        box.winfo_x() + box.winfo_reqwidth(), row.winfo_width()
                    )

            # A ticked draft box is exactly an unticked public flag, which is
            # what the uploaders read.
            self.assertTrue(gui.draft_all_var.get())
            gui.xhs_enabled_var.set(True)
            gui._on_studio_platform_switch("Bilibili")
            gui._on_studio_pub_mode("公开发布")
            self.assertTrue(gui.bili_public_var.get())
            self.assertFalse(gui.draft_bili_var.get())
            self.assertFalse(gui.draft_all_var.get())
            self.assertTrue(gui.draft_wechat_var.get())

            # The master defines all three at once, in both directions.
            gui.draft_all_var.set(True)
            self.assertFalse(gui.bili_public_var.get())
            self.assertFalse(gui.wechat_public_var.get())
            self.assertFalse(gui.xhs_public_var.get())
            gui.draft_all_var.set(False)
            self.assertTrue(gui.bili_public_var.get())
            self.assertTrue(gui.wechat_public_var.get())
            self.assertTrue(gui.xhs_public_var.get())
            self.assertFalse(gui.draft_all_var.get())

            # Defining the three separately re-ticks the master, and the
            # editor's segmented control plus the checklist card follow.
            for var in gui.draft_vars.values():
                var.set(True)
            self.assertTrue(gui.draft_all_var.get())
            gui._on_studio_platform_switch("小红书")
            root.update_idletasks()
            self.assertEqual(gui.platform_pub_seg.get(), "保存草稿")
            self.assertIn("保存草稿", gui._studio_platform_cards["xhs"][3].cget("text"))

            # Saving persists the public flags; the draft boxes add no second
            # source of truth.
            with tempfile.TemporaryDirectory() as tmp:
                cfg = os.path.join(tmp, "settings.json")
                with patch.object(autosub_gui, "SETTINGS_FILE", cfg):
                    self.assertTrue(gui.save_settings(silent=True))
                with open(cfg, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
            self.assertFalse(saved["bili_public"])
            self.assertFalse(saved["wechat_public"])
            self.assertFalse(saved["xhs_public"])
            self.assertNotIn("draft_all", saved)
        finally:
            root.destroy()
            Style.instance = None

    def test_timeline_settles_when_the_run_finishes(self):
        root, gui = self._build_studio()
        try:
            _card, _lbl, sub_lbl, st_lbl = gui._studio_timeline_cards["upload"]
            gui.log("📤 开始上传到 Bilibili ...")
            self.assertEqual(st_lbl.cget("text"), "进行中")
            self.assertEqual(sub_lbl.cget("text"), "正在执行中...")

            gui._finish_progress(True)
            self.assertEqual(st_lbl.cget("text"), "已完成")
            self.assertEqual(sub_lbl.cget("text"), "已完成")
            self.assertIsNone(gui._studio_active_stage)

            # A failed end settles the same card without claiming success.
            gui._reset_progress()
            self.assertEqual(st_lbl.cget("text"), "待命")
            gui.log("📤 开始上传到 Bilibili ...")
            gui._finish_progress(False)
            self.assertEqual(st_lbl.cget("text"), "未完成")
            self.assertEqual(sub_lbl.cget("text"), "已结束")

            # Resetting straight into a stage re-activates its card.
            gui._reset_progress(stage="upload")
            self.assertEqual(st_lbl.cget("text"), "进行中")
            self.assertEqual(gui._studio_active_stage, "upload")
        finally:
            root.destroy()
            Style.instance = None

    def test_studio_timeline_styling_handles_and_interactions(self):
        from types import SimpleNamespace

        for theme in ("light", "dark"):
            root, gui = self._build_studio(studio_theme=theme)
            try:
                vr = gui.video_range
                self.assertIsInstance(vr, StudioVideoRangeSelector)
                self.assertEqual(
                    vr.canvas.cget("bg"), STUDIO_PALETTES[theme]["panel_bg"]
                )
                self.assertEqual(int(vr.canvas.cget("highlightthickness")), 0)
            finally:
                root.destroy()
                Style.instance = None

        root, gui = self._build_studio(studio_theme="light")
        try:
            vr = gui.video_range
            # Untrimmed range must not duplicate inline 00:00:00 / total duration labels
            vr.set_duration(600, start=0, end=600)
            untrimmed_texts = [
                vr.canvas.itemcget(item_id, "text")
                for item_id in vr.canvas.find_all()
                if vr.canvas.type(item_id) == "text"
            ]
            self.assertEqual(untrimmed_texts.count("00:00:00"), 1)
            self.assertEqual(untrimmed_texts.count("00:10:00"), 1)

            vr.set_duration(600, start=90, end=180)
            texts = [
                vr.canvas.itemcget(item_id, "text")
                for item_id in vr.canvas.find_all()
                if vr.canvas.type(item_id) == "text"
            ]
            self.assertNotIn("起", texts)
            self.assertNotIn("终", texts)
            self.assertIn("00:01:30", texts)
            self.assertIn("00:03:00", texts)
            self.assertEqual(gui.trim_duration_label.cget("text"), "片段时长 01:30")

            old_right = vr.right
            vr._on_configure(SimpleNamespace(width=920))
            self.assertGreater(vr.right, old_right)
            self.assertEqual(vr.right, 920 - vr.left)

            # Drag start handle rightwards to 120s and end handle leftwards to 150s
            x_start = vr._x_for(90)
            x_120 = vr._x_for(120)
            vr._on_press(SimpleNamespace(x=x_start))
            self.assertEqual(vr.drag_target, "start")
            vr._on_drag(SimpleNamespace(x=x_120))
            vr._on_release(SimpleNamespace(x=x_120))
            self.assertEqual(gui.download_start_var.get(), "00:02:00")

            x_end = vr._x_for(180)
            x_150 = vr._x_for(150)
            vr._on_press(SimpleNamespace(x=x_end))
            self.assertEqual(vr.drag_target, "end")
            vr._on_drag(SimpleNamespace(x=x_150))
            vr._on_release(SimpleNamespace(x=x_150))
            self.assertEqual(gui.download_end_var.get(), "00:02:30")

            # Click on non-handle track toggles play/pause without moving range
            x_mid = (vr._x_for(vr.start) + vr._x_for(vr.end)) / 2.0
            with patch.object(vr, "on_toggle") as mock_toggle, \
                 patch.object(vr, "on_clear") as mock_clear:
                vr._on_press(SimpleNamespace(x=x_mid))
                self.assertEqual(vr.drag_target, "position")
                vr._on_release(SimpleNamespace(x=x_mid))
                mock_toggle.assert_called_once()

                vr._on_double(SimpleNamespace(x=x_mid))
                mock_clear.assert_called_once()
        finally:
            root.destroy()
            Style.instance = None

    def test_preview_16_9_aspect_cursor_switches_and_cloud_transcription_models(self):
        from types import SimpleNamespace
        from PIL import Image

        root, gui = self._build_studio(studio_theme="light")
        try:
            # 1) 16:9 locked task & style preview stages + non-16:9 aspect preservation
            gui._on_task_stage_configure(SimpleNamespace(width=1000, height=460))
            sw, sh = gui._preview_stage_size
            self.assertAlmostEqual(sw / sh, 16 / 9, delta=0.03)
            self.assertGreaterEqual(sh, 440)

            portrait = Image.new("RGB", (300, 600), (200, 80, 40))
            fitted = gui._fit_image_to_stage(portrait, (640, 360))
            self.assertEqual(fitted.size, (640, 360))
            # Left/right pillarbox stays dark (#101218), center keeps portrait color
            self.assertEqual(fitted.getpixel((10, 180)), (16, 18, 24))
            self.assertEqual(fitted.getpixel((320, 180)), (200, 80, 40))
            self.assertEqual(fitted.getpixel((630, 180)), (16, 18, 24))

            gui.notebook.set("样式")
            gui._on_style_stage_configure(SimpleNamespace(width=980, height=500))
            self.assertAlmostEqual(
                gui.style_preview_width / gui.style_preview_height,
                16 / 9,
                delta=0.03,
            )

            # 2) Modern arrow cursor on preview canvas instead of hand2
            gui.notebook.set("任务")
            gui._on_preview_image_motion(SimpleNamespace(x=100, y=100))
            self.assertEqual(gui.preview_image_label.cget("cursor"), "arrow")
            self.assertTrue(gui._preview_hovered)

            # 3) High-contrast _StudioToggleSwitch across Task, Output, and Model pages
            row, task_sw, _tag_lbl, ads_var = gui._studio_stage_rows["remove_ads"]
            self.assertIsInstance(task_sw, _StudioToggleSwitch)
            ads_var.set(False)
            off_color = task_sw.current_track_color()
            task_sw._toggle()
            self.assertTrue(ads_var.get())
            on_color = task_sw.current_track_color()
            self.assertNotEqual(off_color, on_color)
            self.assertEqual(on_color, STUDIO_PALETTES["light"]["accent"])

            _key, _card, out_sw, _sub, out_var, _pub = gui._studio_platform_cards["bili"]
            self.assertIsInstance(out_sw, _StudioToggleSwitch)
            self.assertEqual(out_sw.winfo_class(), "Frame")

            # 4) 4-category non-redundant ASR selector + Local/Cloud choices
            self.assertFalse(hasattr(gui, "_studio_whisper_buttons"))
            gui.notebook.set("模型")
            self.assertEqual(gui.whisper_combo.winfo_manager(), "pack")
            local_values = list(gui.whisper_combo.cget("values"))
            self.assertIn("MLX large-v3-turbo (Apple Silicon)", local_values)
            self.assertIn("large-v2", local_values)
            self.assertNotIn("云端 OpenAI whisper-1", local_values)

            cloud_values = list(gui.cloud_asr_combo.cget("values"))
            self.assertIn("云端 OpenAI whisper-1", cloud_values)
            self.assertIn("云端 OpenAI gpt-4o-transcribe", cloud_values)

            gui.local_asr_model_var.set("MLX large-v3-turbo (Apple Silicon)")
            self.assertEqual(
                transcription_model_value(gui.whisper_var.get()),
                "mlx-community/whisper-large-v3-turbo",
            )
            gui._on_studio_asr_category_select("云端模型")
            gui.cloud_asr_model_var.set("云端 OpenAI gpt-4o-transcribe")
            self.assertEqual(
                transcription_model_value(gui.whisper_var.get()),
                "openai:gpt-4o-transcribe",
            )
        finally:
            root.destroy()
            Style.instance = None

    def test_startup_preview_loads_populated_input_or_shows_black_screen(self):
        root, gui = self._build_studio(studio_theme="light")
        try:
            # Empty input -> pure dark canvas (#101218), no center play/pause disc
            gui.input_var.set("")
            gui.restore_pending_input()
            self.assertEqual(gui.preview_source, "")
            self.assertEqual(gui.video_range.duration, 0.0)
            img_empty = gui.preview_photo._light_image
            cx, cy = img_empty.width // 2, img_empty.height // 2
            self.assertEqual(img_empty.getpixel((cx, cy)), (16, 18, 24))

            # Non-empty startup input schedules and triggers load_video_preview()
            gui.input_var.set("/tmp/startup_demo.mp4")
            with patch.object(autosub_gui, "select_startup_input", return_value="/tmp/startup_demo.mp4"), \
                 patch.object(gui, "load_video_preview") as mock_load:
                gui.restore_pending_input()
                self.assertIsNotNone(gui._preview_load_after)
                gui._load_startup_preview()
                mock_load.assert_called_once()

            # Simulate loaded video then clearing input_var -> resets back to black screen
            gui.preview_source = "/tmp/startup_demo.mp4"
            gui.video_range.set_duration(120.0, start=0.0, end=120.0)
            gui._refresh_preview_overlay()
            img_loaded = gui.preview_photo._light_image
            self.assertNotEqual(img_loaded.getpixel((cx, cy)), (16, 18, 24))

            gui.input_var.set("")
            self.assertEqual(gui.preview_source, "")
            self.assertEqual(gui.video_range.duration, 0.0)
            img_cleared = gui.preview_photo._light_image
            self.assertEqual(img_cleared.getpixel((cx, cy)), (16, 18, 24))
        finally:
            root.destroy()
            Style.instance = None

    def test_preview_playback_launches_and_kills_audio_process(self):
        from unittest.mock import MagicMock

        root, gui = self._build_studio(studio_theme="light")
        try:
            gui.preview_source = "/tmp/demo_audio.mp4"
            video_proc = MagicMock()
            video_proc.stdout.read.return_value = b""
            audio_proc = MagicMock()
            with patch("sys.platform", "darwin"), \
                 patch("subprocess.Popen", side_effect=[video_proc, audio_proc]) as mock_popen, \
                 patch.object(gui, "_schedule_display_tick"):
                gui._player_launch(12.5)
                self.assertEqual(mock_popen.call_count, 2)
                vid_cmd = mock_popen.call_args_list[0][0][0]
                aud_cmd = mock_popen.call_args_list[1][0][0]
                self.assertIn("mjpeg", vid_cmd)
                self.assertIn("-ss", aud_cmd)
                self.assertIn("12.500", aud_cmd)
                self.assertIn("-vn", aud_cmd)
                self.assertIn("audiotoolbox", aud_cmd)
                self.assertIs(gui._player_proc, video_proc)
                self.assertIs(gui._audio_proc, audio_proc)

                gui._player_kill()
                video_proc.kill.assert_called_once()
                audio_proc.kill.assert_called_once()
                self.assertIsNone(gui._player_proc)
                self.assertIsNone(gui._audio_proc)
        finally:
            root.destroy()
            Style.instance = None

    def test_preview_volume_mute_and_settings_persistence(self):
        from unittest.mock import MagicMock

        root, gui = self._build_studio(studio_theme="light")
        try:
            gui.preview_source = "/tmp/demo_vol.mp4"
            gui.preview_duration = 120.0
            gui.preview_volume_var.set(50)
            gui._sync_preview_volume_ui()
            self.assertEqual(gui.preview_volume_label.cget("text"), "50%")
            self.assertEqual(gui.preview_mute_btn.cget("text"), "声音")

            video_proc = MagicMock()
            video_proc.stdout.read.return_value = b""
            audio_proc = MagicMock()
            with patch("sys.platform", "darwin"), \
                 patch("subprocess.Popen", side_effect=[video_proc, audio_proc]) as mock_popen, \
                 patch.object(gui, "_schedule_display_tick"):
                gui._player_launch(10.0)
                gui.preview_playing = True
                aud_cmd = mock_popen.call_args_list[1][0][0]
                self.assertIn("-af", aud_cmd)
                self.assertIn("volume=0.500", aud_cmd)

                # Muting stops audio process only and leaves video_proc untouched
                gui._toggle_preview_mute()
                audio_proc.kill.assert_called_once()
                video_proc.kill.assert_not_called()
                self.assertIsNone(gui._audio_proc)
                self.assertIs(gui._player_proc, video_proc)
                self.assertEqual(gui.preview_mute_btn.cget("text"), "静音")
                self.assertEqual(gui.preview_volume_label.cget("text"), "0%")
                self.assertEqual(mock_popen.call_count, 2)

                # Dragging slider auto-unmutes and schedules audio restart cleanly
                gui._on_preview_volume_change(75)
                self.assertFalse(gui.preview_muted_var.get())
                self.assertEqual(gui.preview_mute_btn.cget("text"), "声音")
                self.assertEqual(gui.preview_volume_label.cget("text"), "75%")
                gui._player_kill()

            with tempfile.TemporaryDirectory() as tmp:
                cfg = os.path.join(tmp, "settings.json")
                with patch.object(autosub_gui, "SETTINGS_FILE", cfg):
                    self.assertTrue(gui.save_settings(silent=True))
                with open(cfg, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                self.assertEqual(saved["preview_volume"], 75)
                self.assertFalse(saved["preview_muted"])
        finally:
            root.destroy()
            Style.instance = None

    def test_status_font_resolves_cjk_freetype_and_renders_overlay_pills(self):
        from PIL import ImageFont

        root, gui = self._build_studio(studio_theme="light")
        try:
            gui._preview_status_font = None
            font = gui._status_font()
            self.assertIsInstance(font, ImageFont.FreeTypeFont)

            gui.preview_source = "/tmp/demo_pill.mp4"
            gui.preview_playing = False
            gui._preview_hovered = True
            gui.preview_status_var.set("已暂停")
            gui._refresh_preview_overlay()
            self.assertIsNotNone(gui.preview_photo)
        finally:
            root.destroy()
            Style.instance = None

    def test_studio_toggle_switch_single_click_and_row_clicks(self):
        root, gui = self._build_studio(studio_theme="light")
        try:
            row, task_sw, tag_lbl, ads_var = gui._studio_stage_rows["remove_ads"]
            self.assertIsNot(task_sw._switch_canvas, task_sw._canvas)
            bindings = [
                line for line in task_sw._switch_canvas.bind("<Button-1>").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(bindings), 1)

            root.update_idletasks()
            ads_var.set(False)

            task_sw._switch_canvas.event_generate("<Button-1>", x=10, y=10)
            root.update_idletasks()
            self.assertTrue(ads_var.get())

            task_sw._switch_canvas.event_generate("<Button-1>", x=10, y=10)
            root.update_idletasks()
            self.assertFalse(ads_var.get())

            task_sw._label._label.event_generate("<Button-1>", x=10, y=10)
            root.update_idletasks()
            self.assertTrue(ads_var.get())

            tag_lbl._label.event_generate("<Button-1>", x=5, y=5)
            root.update_idletasks()
            self.assertFalse(ads_var.get())

            row._canvas.event_generate("<Button-1>", x=10, y=10)
            root.update_idletasks()
            self.assertTrue(ads_var.get())

            gui.notebook.set("输出")
            root.update_idletasks()
            _key, _card, out_sw, _sub, out_var, _pub = gui._studio_platform_cards["bili"]
            self.assertIsNot(out_sw._switch_canvas, out_sw._canvas)
            out_bindings = [
                line for line in out_sw._switch_canvas.bind("<Button-1>").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(out_bindings), 1)
            out_var.set(False)
            out_sw._toggle()
            self.assertTrue(out_var.get())
        finally:
            root.destroy()
            Style.instance = None

    def test_transcription_four_categories_custom_local_models_cloud_and_local_srt(self):
        from pathlib import Path

        root, gui = self._build_studio(studio_theme="light")
        try:
            gui.notebook.set("模型")

            # Verify category switching shows only one sub-panel + multilang visibility
            gui._on_studio_asr_category_select("本地模型")
            self.assertEqual(gui._studio_asr_panels["local"].winfo_manager(), "pack")
            self.assertEqual(gui._studio_asr_panels["cloud"].winfo_manager(), "")
            self.assertEqual(gui.ml_card.winfo_manager(), "pack")

            gui._on_studio_asr_category_select("云端模型")
            self.assertEqual(gui._studio_asr_panels["cloud"].winfo_manager(), "pack")
            self.assertEqual(gui._studio_asr_panels["local"].winfo_manager(), "")
            self.assertEqual(gui.ml_card.winfo_manager(), "")

            gui._on_studio_asr_category_select("源字幕")
            self.assertEqual(gui._studio_asr_panels["source"].winfo_manager(), "pack")
            self.assertEqual(gui.ml_card.winfo_manager(), "pack")

            gui._on_studio_asr_category_select("本地字幕")
            self.assertEqual(gui._studio_asr_panels["local_srt"].winfo_manager(), "pack")
            self.assertEqual(gui.ml_card.winfo_manager(), "")

            # Add & remove custom local model
            self.assertTrue(gui._add_custom_local_model("whisper-small-mlx", engine_hint="mlx"))
            self.assertEqual(gui.asr_category_var.get(), "local")
            self.assertIn("mlx:whisper-small-mlx", list(gui.whisper_combo.cget("values")))
            self.assertEqual(gui.local_asr_model_var.get(), "mlx:whisper-small-mlx")

            # Cloud env sync + persistence round-trip
            gui.asr_api_base_var.set("https://asr.example.com/v1")
            gui.asr_api_key_var.set("sk-asr-test")
            gui._sync_asr_env()
            self.assertEqual(os.environ.get("ASR_API_BASE"), "https://asr.example.com/v1")
            self.assertEqual(os.environ.get("ASR_API_KEY"), "sk-asr-test")

            with tempfile.TemporaryDirectory() as tmp:
                cfg = os.path.join(tmp, "settings.json")
                sub_file = Path(tmp) / "custom.srt"
                sub_file.write_text("1\n00:00:00,000 --> 00:00:02,000\nHi\n", encoding="utf-8")
                gui.local_subtitle_var.set(str(sub_file))
                with patch.object(autosub_gui, "SETTINGS_FILE", cfg):
                    self.assertTrue(gui.save_settings(silent=True))
                with open(cfg, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                self.assertIn("mlx:whisper-small-mlx", saved["custom_transcription_models"])
                self.assertEqual(saved["asr_api_base"], "https://asr.example.com/v1")
                self.assertEqual(saved["local_subtitle_path"], str(sub_file))

                # CLI flag checks in start_process for source, cloud, and local_srt
                gui.input_var.set("/tmp/demo_input.mp4")

                def _capture_cmd():
                    with patch("autosub_gui.threading.Thread") as mock_thread, \
                         patch.object(gui, "_persist_input_value"):
                        gui.start_process()
                        gui._set_run_state("idle")
                        return mock_thread.call_args[1]["args"][0]

                gui._on_studio_asr_category_select("源字幕")
                gui.source_fallback_model_var.set("medium")
                cmd_source = _capture_cmd()
                self.assertEqual(cmd_source[cmd_source.index("--model") + 1], "source-subs")
                self.assertEqual(cmd_source[cmd_source.index("--fallback-model") + 1], "medium")

                gui._on_studio_asr_category_select("云端模型")
                gui.cloud_asr_model_var.set("云端 OpenAI gpt-4o-transcribe")
                cmd_cloud = _capture_cmd()
                self.assertEqual(
                    cmd_cloud[cmd_cloud.index("--model") + 1],
                    "openai:gpt-4o-transcribe",
                )

                gui._on_studio_asr_category_select("本地字幕")
                cmd_srt = _capture_cmd()
                self.assertEqual(cmd_srt[cmd_srt.index("--subtitle-file") + 1], str(sub_file))

            # Removing custom local model reverts to large-v2
            gui._on_studio_asr_category_select("本地模型")
            self.assertTrue(gui._remove_custom_local_model())
            self.assertEqual(gui.local_asr_model_var.get(), "large-v2")
        finally:
            os.environ.pop("ASR_API_BASE", None)
            os.environ.pop("ASR_API_KEY", None)
            root.destroy()
            Style.instance = None


class TestStudioResumeRules(_IsolatedSettings, unittest.TestCase):
    """Resume only follows an explicit pick or the run that just finished."""

    def setUp(self):
        self._isolate_settings()

    def _build(self):
        root = tk.Tk()
        root.withdraw()
        with patch.object(AutoSubStudioGUI, "restore_pending_input", lambda _s: None), \
             patch.object(AutoSubStudioGUI, "fetch_bili_seasons_async", lambda _s: None), \
             patch.object(AutoSubStudioGUI, "on_vendor_change", lambda _s, _e=None: None), \
             patch.object(
                 AutoSubStudioGUI,
                 "load_settings",
                 lambda _s: {
                     **AutoSubGUI.load_settings(_s),
                     "ui_mode": "studio",
                     "studio_theme": "light",
                     "remove_ads": False,
                     "remove_sensitive": False,
                 },
             ):
            gui = create_gui(root, ui_mode="studio")
        return root, gui

    def test_highlighted_first_row_is_not_a_resume_target(self):
        root, gui = self._build()
        try:
            gui.task_history = [
                {
                    "updated_at": "12-19 17:16",
                    "name": "Old Project",
                    "source": "",
                    "workdir": "/tmp/old-project",
                    "completed": [],
                    "missing": ["字幕"],
                }
            ]
            gui._render_studio_history_rows()
            self.assertFalse(gui._history_selected_explicit)
            self.assertIsNone(gui._resume_target_record())
            with patch.object(gui, "start_process") as mock_start, \
                 patch("autosub_gui_studio.messagebox.showwarning") as warn:
                gui.resume_selected_history()
                mock_start.assert_not_called()
                warn.assert_called_once()
        finally:
            root.destroy()
            Style.instance = None

    def test_explicit_pick_resumes_that_record(self):
        root, gui = self._build()
        try:
            workdir = tempfile.mkdtemp()
            video = os.path.join(workdir, "clip.mp4")
            with open(video, "wb") as handle:
                handle.write(b"x" * 2048)
            gui.task_history = [
                {
                    "updated_at": "12-19 17:16",
                    "name": "Picked Project",
                    "source": "",
                    "workdir": workdir,
                    "completed": [],
                    "missing": ["字幕"],
                }
            ]
            gui._render_studio_history_rows()
            gui._select_studio_history(0, explicit=True)
            self.assertEqual(gui._resume_target_record()["workdir"], workdir)
            with patch.object(gui, "start_process") as mock_start:
                gui.resume_selected_history()
                self.assertEqual(gui.input_var.get(), video)
                mock_start.assert_called_once()
        finally:
            root.destroy()
            Style.instance = None

    def test_missing_source_reports_and_stops(self):
        root, gui = self._build()
        try:
            workdir = tempfile.mkdtemp()
            gui.task_history = [
                {
                    "updated_at": "12-19 17:16",
                    "name": "Vanished Project",
                    "source": "/tmp/definitely-gone.mp4",
                    "workdir": workdir,
                    "completed": [],
                    "missing": ["字幕"],
                }
            ]
            gui._render_studio_history_rows()
            gui._select_studio_history(0, explicit=True)
            with patch.object(gui, "start_process") as mock_start, \
                 patch("autosub_gui_studio.messagebox.showwarning") as warn:
                gui.resume_selected_history()
                mock_start.assert_not_called()
                warn.assert_called_once()
                self.assertIn("源视频不存在", warn.call_args[0][0])
        finally:
            root.destroy()
            Style.instance = None

    def test_just_finished_run_is_a_resume_target(self):
        root, gui = self._build()
        try:
            workdir = tempfile.mkdtemp()
            video = os.path.join(workdir, "clip.mp4")
            with open(video, "wb") as handle:
                handle.write(b"x" * 2048)
            gui.task_history = [
                {
                    "updated_at": "12-19 17:16",
                    "name": "Just Finished",
                    "source": "",
                    "workdir": workdir,
                    "completed": ["字幕"],
                    "missing": ["上传"],
                }
            ]
            gui.last_run_workdir = workdir
            self.assertEqual(gui._resume_target_record()["name"], "Just Finished")
        finally:
            root.destroy()
            Style.instance = None


if __name__ == "__main__":
    unittest.main()
