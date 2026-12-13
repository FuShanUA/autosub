"""The style matrix must reach the burner, not only the in-app preview.

Kept separate from test_autosub_gui.py because that module imports the terminal
GUI, whose background threads make Tk unusable outside a real window session.
"""

import os
import sys
import tkinter as tk
import unittest
import tempfile
from unittest.mock import patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
if AUTOSUB_DIR not in sys.path:
    sys.path.insert(0, AUTOSUB_DIR)

import autosub_gui
from autosub_gui import AutoSubGUI

# Dropdowns whose canonical value has to appear verbatim in the launched command.
STYLE_FLAG_SOURCES = [
    ("--cn-color", "cn_color_var"),
    ("--en-color", "en_color_var"),
    ("--cn-outline-color", "cn_outline_color_var"),
    ("--en-outline-color", "en_outline_color_var"),
    ("--note-color", "note_color_var"),
    ("--note-outline-color", "note_outline_color_var"),
    ("--note-box-color", "note_box_color_var"),
    ("--bg-color", "bg_color_var"),
    ("--sub-border-color", "sub_border_color_var"),
    ("--note-border-color", "note_border_color_var"),
    ("--sub-position", "sub_position_var"),
]


class TestStyleCliArgs(unittest.TestCase):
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

    def _captured_cmd(self):
        gui = self.gui
        gui.input_var.set("/tmp/demo_input.mp4")
        with patch("autosub_gui.threading.Thread") as mock_thread, \
             patch.object(gui, "_persist_input_value"):
            gui.start_process()
            gui._set_run_state("idle")
            return mock_thread.call_args[1]["args"][0]

    def _set_colour(self, var_name, canonical):
        labels = self.gui.font_family_maps[var_name]
        display = next(key for key, value in labels.items() if value == canonical)
        getattr(self.gui, var_name).set(display)

    def test_every_style_dropdown_is_forwarded(self):
        cmd = self._captured_cmd()
        for flag, var_name in STYLE_FLAG_SOURCES:
            self.assertIn(flag, cmd, f"{flag} missing from the launch command")
            self.assertEqual(
                cmd[cmd.index(flag) + 1],
                self.gui._choice_value(var_name),
                f"{flag} does not carry {var_name}",
            )

    def test_track_fill_colours_follow_the_dropdowns(self):
        """--cn-color / --en-color were once omitted, so burns stayed Gold/White."""
        self._set_colour("cn_color_var", "Cyan")
        self._set_colour("en_color_var", "Red")
        cmd = self._captured_cmd()
        self.assertEqual(cmd[cmd.index("--cn-color") + 1], "Cyan")
        self.assertEqual(cmd[cmd.index("--en-color") + 1], "Red")

    def test_subtitle_position_follows_the_dropdown(self):
        for label, canonical in (("底部", "bottom"), ("顶部", "top"), ("居中", "middle")):
            self.gui.sub_position_var.set(label)
            cmd = self._captured_cmd()
            self.assertEqual(
                cmd[cmd.index("--sub-position") + 1], canonical, label
            )

    def test_force_upload_flags_follow_the_switches(self):
        gui = self.gui
        PLATFORMS = ("bilibili", "wechat", "xiaohongshu")

        def forced_values(cmd):
            if "--force-upload" not in cmd:
                return None
            i = cmd.index("--force-upload")
            values = []
            while i + 1 < len(cmd) and cmd[i + 1] in PLATFORMS:
                values.append(cmd[i + 1])
                i += 1
            return values

        self.assertIsNone(forced_values(self._captured_cmd()))
        gui.force_wechat_var.set(True)
        self.assertEqual(forced_values(self._captured_cmd()), ["wechat"])
        gui.force_xhs_var.set(True)
        self.assertEqual(
            forced_values(self._captured_cmd()), ["wechat", "xiaohongshu"]
        )
        gui.force_upload_var.set(True)
        self.assertEqual(forced_values(self._captured_cmd()), [])

    def test_position_sliders_stay_editable_without_boxes(self):
        """Vertical offsets position the text, not the box, so the box toggle
        must not disable them."""
        gui = self.gui
        gui.bg_box_var.set(False)
        gui.note_box_var.set(False)
        self.assertEqual(str(gui.sub_bottom_slider.cget("state")), "normal")
        self.assertEqual(str(gui.note_top_slider.cget("state")), "normal")
        # Box-only controls still follow their checkbox.
        self.assertEqual(str(gui.bg_opacity_slider.cget("state")), "disabled")
        self.assertEqual(str(gui.note_box_opacity_slider.cget("state")), "disabled")
        gui.bg_box_var.set(True)
        self.assertEqual(str(gui.bg_opacity_slider.cget("state")), "normal")

    def test_top_anchor_keeps_its_own_offset(self):
        """Top defaults to 10% and remembers a per-anchor customisation."""
        gui = self.gui
        gui.sub_bottom_var.set(2.5)
        gui.sub_position_var.set("顶部")
        self.assertEqual(gui.sub_bottom_var.get(), 10.0)
        gui.sub_bottom_var.set(12.0)
        gui.sub_position_var.set("底部")
        self.assertEqual(gui.sub_bottom_var.get(), 2.5)
        gui.sub_position_var.set("顶部")
        self.assertEqual(gui.sub_bottom_var.get(), 12.0)


if __name__ == "__main__":
    unittest.main()
