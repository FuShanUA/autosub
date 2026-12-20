import os
import sys
import unittest
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch, call
import time

# Add current dir to path to import autosub modules
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

import tkinter as tk
import customtkinter as ctk
from autosub_terminal_gui import TerminalGUI
import autosub_gui
from autosub_gui import AutoSubGUI

class DummyEvent:
    def __init__(self, char="", keysym="", widget=None):
        self.char = char
        self.keysym = keysym
        self.widget = widget

class TestTerminalGUI(unittest.TestCase):

    @patch("subprocess.Popen")
    def setUp(self, mock_popen):
        self.root = tk.Tk()
        self.root.withdraw()
        
        self.mock_proc = MagicMock()
        self.mock_proc.poll.return_value = None
        self.mock_proc.stdin = MagicMock()
        mock_popen.return_value = self.mock_proc

        self.gui = TerminalGUI(self.root, ["python3", "dummy.py"])

    def tearDown(self):
        self.root.destroy()

    def test_entry_return_sends_chars_and_cr(self):
        """Pressing Enter in the entry should send each char + LF to child stdin."""
        self.gui.input_entry.insert(0, "q")
        self.gui.on_entry_return(DummyEvent(keysym="Return"))
        
        # Give background threads time to execute
        time.sleep(0.2)
        
        # Should have sent 'q' then '\n'
        calls = self.gui.proc.stdin.write.call_args_list
        written = b"".join(c[0][0] for c in calls)
        self.assertIn(b"q", written)
        self.assertIn(b"\n", written)
        
        # Entry should be cleared
        self.assertEqual(self.gui.input_entry.get(), "")

    def test_arrow_up_sends_escape_sequence(self):
        """Arrow Up should send ESC[A to child stdin for pagination."""
        self.gui.on_global_key(DummyEvent(keysym="Up"))
        time.sleep(0.2)
        
        self.gui.proc.stdin.write.assert_called_with(b'\x1b[A')

    def test_arrow_down_sends_escape_sequence(self):
        """Arrow Down should send ESC[B to child stdin for pagination."""
        self.gui.on_global_key(DummyEvent(keysym="Down"))
        time.sleep(0.2)
        
        self.gui.proc.stdin.write.assert_called_with(b'\x1b[B')

    def test_text_area_is_readonly(self):
        """The text_area should be in disabled (read-only) state."""
        self.assertEqual(str(self.gui.text_area.cget("state")), "disabled")

    def test_empty_enter_sends_newline(self):
        """Pressing Enter with empty entry should send \\n for launcher prompts."""
        self.gui.input_entry.delete(0, "end")
        self.gui.on_entry_return(DummyEvent(keysym="Return"))
        time.sleep(0.2)
        
        self.gui.proc.stdin.write.assert_called_with(b'\n')

    def test_terminal_resize_is_deduplicated_and_uses_padding(self):
        """Repeated resize events should send one final rows/cols update."""
        self.gui.engine_started = True
        self.gui._last_terminal_size = None
        self.gui.proc.stdin.write.reset_mock()

        self.gui._send_terminal_size(500, 300)
        self.gui._send_terminal_size(500, 300)

        self.assertEqual(self.gui.proc.stdin.write.call_count, 1)
        message = self.gui.proc.stdin.write.call_args[0][0].decode("utf-8")
        rows, cols = map(int, message.strip().lstrip("\x1e").split(","))
        char_width = self.gui.custom_font.measure("A")
        line_height = self.gui.custom_font.metrics("linespace")
        expected_cols = max(40, (500 - 32) // char_width)
        expected_rows = max(10, (300 - 32) // line_height)
        self.assertEqual((rows, cols), (expected_rows, expected_cols))


class TestAutoSubGUIEditing(unittest.TestCase):
    def setUp(self):
        # Keep GUI tests from writing the user's real settings.json.
        self._settings_dir = tempfile.TemporaryDirectory()
        patcher = patch.object(
            autosub_gui, "SETTINGS_FILE",
            os.path.join(self._settings_dir.name, "settings.json"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._settings_dir.cleanup)
        self.root = tk.Tk()
        self.root.withdraw()
        with patch.object(AutoSubGUI, "restore_pending_input", lambda _self: None):
            self.gui = AutoSubGUI(self.root)

    def tearDown(self):
        self.root.destroy()

    def test_download_time_fields_build_cli_args(self):
        self.gui.download_start_var.set("00:01:30")
        self.gui.download_end_var.set("00:03:00")

        self.assertEqual(
            self.gui._download_time_args(),
            ["--start", "00:01:30", "--end", "00:03:00"],
        )

        self.gui.download_start_var.set("")
        self.gui.download_end_var.set("180")
        self.assertEqual(self.gui._download_time_args(), ["--end", "180"])

    def test_model_configuration_has_its_own_tab(self):
        def ancestors(widget):
            while widget is not None:
                yield widget
                widget = widget.master

        model_ancestors = list(ancestors(self.gui.vendor_combo))
        self.assertIn(self.gui.model_tab, model_ancestors)
        self.assertNotIn(self.gui.tab1, model_ancestors)

    def test_custom_transcription_model_round_trip_and_picker(self):
        custom = "/tmp/ct2-model"
        self.assertEqual(autosub_gui.transcription_model_value(custom), custom)
        self.assertEqual(autosub_gui.transcription_model_label(custom), custom)
        self.assertEqual(
            autosub_gui.transcription_model_value("源字幕（如有）"), "source-subs"
        )
        with patch("autosub_gui.filedialog.askdirectory", return_value=custom):
            self.gui._browse_transcription_model()
        self.assertEqual(self.gui.whisper_var.get(), custom)

    def test_video_range_updates_download_times(self):
        self.gui.video_range.set_duration(600, start=60, end=180)
        self.gui._on_preview_range(30, 90)

        self.assertEqual(self.gui.download_start_var.get(), "00:00:30")
        self.assertEqual(self.gui.download_end_var.get(), "00:01:30")

    def test_video_range_selector_separates_position_and_range(self):
        positions = []
        ranges = []
        selector = autosub_gui.VideoRangeSelector(
            self.root,
            on_position=positions.append,
            on_range=lambda start, end: ranges.append((start, end)),
        )
        selector.set_duration(600, start=60, end=180)

        selector._on_press(
            SimpleNamespace(x=selector._x_for(300))
        )
        selector._on_drag(
            SimpleNamespace(x=selector._x_for(360))
        )
        selector._on_release(SimpleNamespace(x=selector._x_for(360)))

        self.assertIn(360.0, positions)
        self.assertEqual((selector.start, selector.end), (60.0, 180.0))

    def test_video_range_selector_prioritizes_end_handle(self):
        ranges = []
        selector = autosub_gui.VideoRangeSelector(
            self.root,
            on_position=lambda _seconds: None,
            on_range=lambda start, end: ranges.append((start, end)),
        )
        selector.set_duration(600, start=540, end=570)

        selector._on_press(
            SimpleNamespace(x=selector._x_for(570))
        )
        selector._on_drag(
            SimpleNamespace(x=selector._x_for(580))
        )
        selector._on_release(SimpleNamespace(x=selector._x_for(580)))

        self.assertEqual(selector.drag_target, None)
        self.assertEqual((selector.start, selector.end), (540.0, 580.0))
        self.assertIn((540.0, 580.0), ranges)

    def test_preview_source_load_initializes_timeline(self):
        with patch.object(self.gui, "_queue_preview_frame") as mock_queue:
            self.gui._preview_source_loaded(
                "/tmp/video.mp4", None, 600, self.gui.preview_generation
            )

        self.assertEqual(self.gui.preview_duration, 600.0)
        self.assertEqual(self.gui.preview_duration_var.get(), "00:10:00")
        self.assertEqual(self.gui.video_range.start, 0.0)
        self.assertEqual(self.gui.video_range.end, 600.0)
        mock_queue.assert_called_once()

    def test_manual_time_inputs_update_timeline(self):
        with patch.object(self.gui, "_queue_preview_frame"):
            self.gui._preview_source_loaded(
                "/tmp/video.mp4", None, 600, self.gui.preview_generation
            )
        self.gui.download_start_var.set("00:01:00")
        self.gui.download_end_var.set("00:02:30")

        self.assertEqual(self.gui.video_range.start, 60.0)
        self.assertEqual(self.gui.video_range.end, 150.0)

    def test_preview_play_pause_state_machine(self):
        with patch.object(self.gui, "_queue_preview_frame"):
            self.gui._preview_source_loaded(
                "/tmp/video.mp4", None, 600, self.gui.preview_generation
            )

        self.gui._start_preview_playback()
        self.assertTrue(self.gui.preview_playing)
        self.assertTrue(self.gui.video_range.playing)
        self.assertIsNotNone(self.gui.preview_play_timer)

        self.gui._pause_preview_playback()
        self.assertFalse(self.gui.preview_playing)
        self.assertFalse(self.gui.video_range.playing)
        self.assertIsNone(self.gui.preview_play_timer)

    def test_timeline_click_toggles_and_double_click_clears(self):
        toggles = []
        clears = []
        selector = autosub_gui.VideoRangeSelector(
            self.root,
            on_position=lambda _seconds: None,
            on_range=lambda _start, _end: None,
            on_toggle=lambda: toggles.append(True),
            on_clear=lambda: clears.append(True),
        )
        selector.set_duration(600, start=60, end=180)

        selector._on_press(SimpleNamespace(x=selector._x_for(300)))
        selector._on_release(SimpleNamespace(x=selector._x_for(300)))
        self.assertEqual(len(toggles), 1)

        selector._on_press(SimpleNamespace(x=selector._x_for(300)))
        selector._on_drag(SimpleNamespace(x=selector._x_for(360)))
        selector._on_release(SimpleNamespace(x=selector._x_for(360)))
        self.assertEqual(len(toggles), 1)

        selector._on_double(SimpleNamespace(x=selector._x_for(120)))
        self.assertEqual(len(clears), 1)
        selector._on_double(SimpleNamespace(x=selector._x_for(30)))
        self.assertEqual(len(clears), 1)

    def test_output_and_style_tabs_are_separate(self):
        def ancestors(widget):
            while widget is not None:
                yield widget
                widget = widget.master

        style_ancestors = list(ancestors(self.gui.style_preview_canvas))
        output_ancestors = list(ancestors(self.gui.output_dir_entry))

        self.assertIn(self.gui.style_tab, style_ancestors)
        self.assertNotIn(self.gui.tab2, style_ancestors)
        self.assertIn(self.gui.tab2, output_ancestors)
        self.assertNotIn(self.gui.tab1, output_ancestors)

    def test_first_sections_share_one_top_offset(self):
        self.root.update_idletasks()

        def first_card(body):
            cards = [
                c
                for c in body.winfo_children()
                if c.winfo_manager() == "pack" and c.winfo_height() > 40
            ]
            return cards[0]

        style = first_card(self.gui.style_tab_body)
        model = first_card(self.gui.model_tab_body)
        task = first_card(self.gui.tab1_body)
        output = first_card(self.gui.tab2_body)

        self.assertEqual(style.winfo_y(), model.winfo_y())
        self.assertEqual(style.winfo_y(), task.winfo_y())
        self.assertEqual(style.winfo_y(), output.winfo_y())

    def test_custom_vendor_shows_base_url_field(self):
        self.gui.vendor_var.set("Alibaba (Bailian)")
        self.gui._sync_custom_vendor_visibility()
        self.assertEqual(self.gui.custom_base_wrap.winfo_manager(), "")

        self.gui.vendor_var.set("自定义 (OpenAI 兼容)")
        self.gui._sync_custom_vendor_visibility()
        self.assertEqual(self.gui.custom_base_wrap.winfo_manager(), "grid")

        self.gui.custom_base_url_var.set("https://example.com/v1")
        self.assertEqual(os.environ.get("CUSTOM_API_BASE"), "https://example.com/v1")

    def test_log_area_has_only_the_internal_scrollbar(self):
        self.assertFalse(hasattr(self.gui, "log_scrollbar"))
        self.assertIsInstance(self.gui.log_text._y_scrollbar, ctk.CTkScrollbar)

    def test_header_has_icon_and_left_spacing(self):
        self.assertIsInstance(self.gui.header_logo, ctk.CTkImage)
        self.assertEqual(tuple(self.gui.header_brand.pack_info()["padx"]), (24, 0))
        self.assertEqual(
            os.path.basename(self.gui.header_logo_path), "autosub_gui_neon.png"
        )

    def test_upload_panels_are_side_by_side(self):
        # Grid geometry inside the fixed-width output container is only
        # computed once the toplevel is viewable, so map it off-screen.
        self.root.geometry("1720x1020+4000+4000")
        self.root.deiconify()
        self.gui.notebook.set("输出")
        self.root.update()
        panels = (self.gui.bili_section, self.gui.wechat_section, self.gui.xhs_section)
        # Three equal panels on one row, ordered Bilibili / WeChat / XHS.
        self.assertEqual(len({p.winfo_width() for p in panels}), 1)
        self.assertGreater(panels[0].winfo_width(), 100)
        self.assertEqual(len({p.winfo_y() for p in panels}), 1)
        self.assertEqual([p.winfo_x() for p in panels], sorted(p.winfo_x() for p in panels))
        # Their shared right edge is the style card's right edge, which the
        # Google Drive card below also closes on.
        card = self.gui.style_preview_canvas.master.master.master
        self.assertAlmostEqual(
            panels[2].winfo_rootx() + panels[2].winfo_width(),
            card.winfo_rootx() + card.winfo_width(),
            delta=2,
        )
        self.assertAlmostEqual(
            self.gui.gdrive_section.winfo_rootx() + self.gui.gdrive_section.winfo_width(),
            card.winfo_rootx() + card.winfo_width(),
            delta=2,
        )
        # Matching rows of the panels sit at the same height.
        def content(panel):
            return [c for c in panel.winfo_children() if isinstance(c, ctk.CTkFrame)][-1]
        bili = content(self.gui.bili_section)
        wechat = content(self.gui.wechat_section)
        def label_y(panel, text):
            for widget in panel.winfo_children():
                try:
                    if str(widget.cget("text")) == text:
                        return widget.winfo_y()
                except Exception:
                    continue
            return None

        for label in ("封面标题 (留空自动)", "标签 (逗号/顿号分隔)", "合集名称 (新建/选择)"):
            self.assertEqual(label_y(bili, label), label_y(wechat, label), label)
            self.assertIsNotNone(label_y(bili, label))
        # The partition picker has its own row: three panels cannot fit it
        # beside the collection dropdown.
        self.assertEqual(int(self.gui.bili_season_combo.grid_info()["row"]), 5)
        self.assertEqual(int(self.gui.bili_tid_combo.grid_info()["row"]), 6)

    def test_wechat_form_title_is_capped_at_16(self):
        self.gui.wechat_form_title_var.set("x" * 30)
        self.assertEqual(len(self.gui.wechat_form_title_var.get()), 16)

    def test_run_button_cycles_start_pause_resume(self):
        self.assertEqual(self.gui.start_btn.cget("text"), "开始")
        self.gui._set_run_state("running")
        self.assertEqual(self.gui.start_btn.cget("text"), "暂停")
        self.assertEqual(str(self.gui.stop_btn.cget("state")), "normal")
        self.gui._set_run_state("paused")
        self.assertEqual(self.gui.start_btn.cget("text"), "继续")
        self.gui._set_run_state("idle")
        self.assertEqual(self.gui.start_btn.cget("text"), "开始")
        self.assertEqual(str(self.gui.stop_btn.cget("state")), "disabled")

    def test_footer_drops_upload_only_and_cut_buttons(self):
        texts = []
        def collect(widget):
            for child in widget.winfo_children():
                try:
                    texts.append(str(child.cget("text")))
                except Exception:
                    pass
                collect(child)
        collect(self.gui.footer)
        self.assertNotIn("只上传", texts)
        self.assertNotIn("剪广告/敏感", texts)
        self.assertIn("退出", texts)
        self.assertIn("中止", texts)

    def test_cut_checkboxes_sit_before_upload_in_stage_row(self):
        stage = self.gui.transcription_enabled_var  # existence guard
        self.assertIsNotNone(stage)
        labels = []
        def collect(widget):
            for child in widget.winfo_children():
                if isinstance(child, ctk.CTkCheckBox):
                    labels.append(str(child.cget("text")))
                collect(child)
        collect(self.gui.tab1_body)
        order = [t for t in labels if t in ("转录", "翻译", "烧制", "剪除广告", "剪除敏感", "上传")]
        self.assertEqual(order, ["转录", "翻译", "烧制", "剪除广告", "剪除敏感", "上传"])

    def test_public_checkboxes_default_to_private(self):
        self.assertFalse(self.gui.bili_public_var.get())
        self.assertFalse(self.gui.wechat_public_var.get())

    def test_history_table_draws_column_rules(self):
        def rules_in(row):
            return [
                w for w in self.gui.history_body.winfo_children()
                if type(w).__name__ == "Frame" and w.winfo_reqwidth() == 1
                and str(w.cget("cursor")) == "sb_h_double_arrow"
                and str(w.grid_info().get("row")) == str(row)
            ]
        # One resizable rule between each pair of the five columns, in the
        # header and in every data row so the whole line is draggable.
        self.assertEqual(len(rules_in(0)), 4)
        for row, _cells in self.gui._history_rows:
            self.assertEqual(len(rules_in(row)), 4)

    def test_history_column_rule_drag_resizes_the_column(self):
        body = self.gui.history_body
        # The drag is clamped to the visible table width, so lay it out first.
        self.root.geometry("1720x948+4000+4000")
        self.root.deiconify()
        self.gui.notebook.set("历史")
        self.root.update_idletasks()
        before = int(body.grid_columnconfigure(0)["minsize"])
        press = SimpleNamespace(x_root=500, widget=body)
        drag = SimpleNamespace(x_root=560, widget=body)
        # The rule between columns 0 and 1 resizes the column on its left.
        self.gui._history_resize_start(press, 1)
        self.gui._history_resize_motion(drag)
        after = int(body.grid_columnconfigure(0)["minsize"])
        self.assertEqual(after, before + 60)
        self.gui._history_resize_stop(drag)
        # Content columns keep weight 0 so dragged widths are not stretched
        # back by the grid; a slack column absorbs the leftover space.
        self.assertEqual(int(body.grid_columnconfigure(2)["weight"]), 0)
        self.assertEqual(
            int(body.grid_columnconfigure((len(self.gui.history_columns) - 1) * 2)["weight"]), 1
        )

    def test_history_rows_are_closed_by_grid_lines(self):
        for row, _cells in self.gui._history_rows:
            separators = [
                w for w in self.gui.history_body.winfo_children()
                if isinstance(w, ctk.CTkFrame) and w.winfo_reqheight() == 1
                and str(w.grid_info().get("row")) == str(row + 1)
            ]
            self.assertEqual(len(separators), 1, row)

    def test_history_long_source_keeps_trailing_columns_visible(self):
        gui = self.gui
        record = {
            "updated_at": "2026-11-29 10:00",
            "name": "demo video",
            "source": "https://example.com/" + "x" * 400,
            "status": "完成",
            "completed": ["字幕"],
            "missing": [],
            "workdir": "/tmp",
        }
        gui.task_history = [record]
        for child in gui.history_body.winfo_children():
            child.destroy()
        gui._history_rows = []
        gui._history_row_texts = {}
        gui._history_cells = {}
        gui._render_history_header()
        gui._render_history_row(2, record)
        self.root.deiconify()
        self.root.update_idletasks()
        body_width = gui.history_body.winfo_width()
        last_col = len(gui.history_columns) - 1
        cell = gui._history_cells[last_col][0]
        self.assertLessEqual(cell.winfo_x() + cell.winfo_width(), body_width + 1)
        # The last column stretches to the view's right edge instead of
        # leaving dead space before the table border.
        self.assertGreater(cell.winfo_x() + cell.winfo_width(), body_width - 20)
        # The oversized source cell wraps instead of stretching its column.
        source = gui._history_cells[2][0]
        self.assertLessEqual(source.winfo_reqwidth(), source.winfo_width() + 30)

    def test_history_cell_copy_and_shortcut(self):
        gui = self.gui
        record = {
            "updated_at": "2026-11-29 10:00", "name": "demo", "source": "/tmp/demo.mp4",
            "status": "完成", "completed": ["字幕"], "missing": [], "workdir": "/tmp",
        }
        gui.task_history = [record]
        for child in gui.history_body.winfo_children():
            child.destroy()
        gui._history_rows = []
        gui._history_row_texts = {}
        gui._render_history_header()
        gui._render_history_row(2, record)
        gui._select_history_row(2, "demo")
        menu = gui._build_history_menu(2, "demo")
        self.assertEqual(menu.index("end") + 1, 3)
        gui.notebook.set("历史")
        self.root.update()
        gui._history_copy_shortcut()
        self.assertEqual(self.root.clipboard_get(), "demo")

    def test_gdrive_section_sits_below_upload_panels(self):
        self.root.update_idletasks()
        self.assertGreater(
            self.gui.gdrive_section.winfo_y(), self.gui.wechat_section.winfo_y()
        )

    def test_scrollbar_appears_only_when_content_overflows(self):
        body = self.gui.tab1_body
        # ismapped only means something once the window is on screen.
        self.root.deiconify()
        self.root.update_idletasks()
        with patch.object(body._parent_canvas, "yview", return_value=(0.0, 1.0)):
            self.gui._sync_scrollbar_visibility(body)
            self.root.update_idletasks()
            self.assertFalse(body._scrollbar.winfo_ismapped())
        with patch.object(body._parent_canvas, "yview", return_value=(0.0, 0.5)):
            self.gui._sync_scrollbar_visibility(body)
            self.root.update_idletasks()
            self.assertTrue(body._scrollbar.winfo_ismapped())

    def test_section_cards_keep_inner_padding(self):
        self.root.update_idletasks()
        content = self.gui.gdrive_section.winfo_children()[-1]
        label = next(
            w for w in content.winfo_children() if isinstance(w, ctk.CTkLabel)
        )
        self.assertGreaterEqual(label.winfo_x(), 10)
    def test_wechat_collection_auto_resolves_to_none(self):
        auto = self.gui.wechat_collection_combo.cget("values")[0]
        self.gui.wechat_collection_var.set(auto)
        self.assertIsNone(self.gui._selected_wechat_collection())
        self.gui.wechat_collection_var.set("数据要素")
        self.assertEqual(self.gui._selected_wechat_collection(), "数据要素")

    def test_text_widgets_have_standard_editing_bindings(self):
        widgets = (
            self.gui.input_entry,
            self.gui.api_key_entry,
            self.gui.vendor_combo,
            self.gui.log_text,
        )
        sequences = (
            "<Control-a>", "<Command-a>",
            "<Control-c>", "<Command-c>",
            "<Control-x>", "<Command-x>",
            "<Control-v>", "<Command-v>",
            "<Button-2>", "<Button-3>",
        )
        for widget in widgets:
            native_widget = getattr(widget, "_entry", None) or getattr(widget, "_textbox")
            for sequence in sequences:
                self.assertTrue(native_widget.bind(sequence), f"{sequence} missing")

    def test_log_text_select_all_and_copy(self):
        self.gui.log_text.configure(state="normal")
        self.gui.log_text.delete("1.0", "end")
        self.gui.log_text.insert("1.0", "hello log")
        self.gui.log_text.configure(state="disabled")

        self.gui._select_all_widget(self.gui.log_text._textbox)
        self.gui._copy_widget_selection(self.gui.log_text._textbox)

        self.assertEqual(self.root.clipboard_get().strip(), "hello log")

    def test_entry_paste_updates_textvariable(self):
        self.gui.input_var.set("")
        self.root.clipboard_clear()
        self.root.clipboard_append("https://example.com/video")

        self.gui._paste_widget_selection(self.gui.input_entry._entry)

        self.assertEqual(self.gui.input_var.get(), "https://example.com/video")


class TestHistoryInputResolution(unittest.TestCase):
    """A resumed task must narrow its project folder to a real video file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workdir = os.path.join(self.tmp.name, "project")
        os.makedirs(self.workdir)

    def tearDown(self):
        self.tmp.cleanup()

    def test_upload_only_log_yields_its_recorded_input(self):
        with open(os.path.join(self.workdir, "workflow.log"), "w", encoding="utf-8") as handle:
            handle.write(
                "📤 Upload-only mode: /tmp/clips/clip_01m24s.mp4\n"
                "❌ No hardsub video found in /tmp/project\n"
            )

        self.assertEqual(
            autosub_gui._read_history_source(self.workdir),
            "/tmp/clips/clip_01m24s.mp4",
        )

    def test_task_start_log_still_wins(self):
        with open(os.path.join(self.workdir, "workflow.log"), "w", encoding="utf-8") as handle:
            handle.write("--- 任务启动: https://youtu.be/abc ---\n")

        self.assertEqual(
            autosub_gui._read_history_source(self.workdir),
            "https://youtu.be/abc",
        )

    def test_directory_source_falls_back_to_the_video_in_the_folder(self):
        video = os.path.join(self.workdir, "clip.mp4")
        with open(video, "wb") as handle:
            handle.write(b"x" * 2048)
        hardsub = os.path.join(self.workdir, "clip_hardsub.mp4")
        with open(hardsub, "wb") as handle:
            handle.write(b"x" * 4096)

        value = autosub_gui._history_input_value(
            {"source": "", "workdir": self.workdir}
        )

        self.assertEqual(value, video)

    def test_missing_source_file_is_passed_through(self):
        self.assertEqual(
            autosub_gui._history_input_value(
                {"source": "/tmp/clip.mp4", "workdir": self.workdir}
            ),
            "/tmp/clip.mp4",
        )

    def test_empty_folder_resolves_to_nothing(self):
        self.assertEqual(
            autosub_gui._history_input_value(
                {"source": "", "workdir": self.workdir}
            ),
            "",
        )

    def test_url_source_is_kept_verbatim(self):
        self.assertEqual(
            autosub_gui._history_input_value(
                {"source": "https://youtu.be/abc", "workdir": self.workdir}
            ),
            "https://youtu.be/abc",
        )


if __name__ == "__main__":
    unittest.main()
