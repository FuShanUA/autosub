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
from autosub_gui import AutoSubGUI, create_gui
from autosub_gui_studio import AutoSubStudioGUI
from cloud_drives import CLOUD_DRIVES, CLOUD_DRIVE_NAMES

PLATFORM_ROWS = ["Bilibili", "微信视频号", "小红书", "Google Drive"] + [
    CLOUD_DRIVE_NAMES[d] for d in CLOUD_DRIVES
]


class _IsolatedSettings:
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


class TestClassicUploadPlatformList(_IsolatedSettings, unittest.TestCase):
    """Every destination's switch lives in one uniform list."""

    def setUp(self):
        self._isolate_settings()
        self.root = tk.Tk()
        self.root.withdraw()
        with patch.object(AutoSubGUI, "restore_pending_input", lambda _s: None), \
             patch.object(AutoSubGUI, "fetch_bili_seasons_async", lambda _s: None):
            self.gui = AutoSubGUI(self.root)
        self.addCleanup(self.root.destroy)
        self.addCleanup(setattr, Style, "instance", None)

    def _checkbox_texts(self, widget):
        texts = []
        for child in widget.winfo_children():
            try:
                texts.append(str(child.cget("text")))
            except Exception:
                pass
            texts.extend(self._checkbox_texts(child))
        return texts

    def _checkbox_labels(self, widget):
        import customtkinter as ctk
        # CTkCheckBox reports its text on the widget and on its inner label,
        # so collapse the duplicates while keeping the visual order.
        labels = []
        def walk(node):
            for child in node.winfo_children():
                if isinstance(child, ctk.CTkCheckBox):
                    text = str(child.cget("text"))
                    if not labels or labels[-1] != text:
                        labels.append(text)
                walk(child)
        walk(widget)
        return [t for t in labels if t in PLATFORM_ROWS]

    def _checkboxes(self, widget):
        import customtkinter as ctk
        found = []
        for child in widget.winfo_children():
            if isinstance(child, ctk.CTkCheckBox):
                found.append(child)
            found.extend(self._checkboxes(child))
        return found

    def test_all_eight_destinations_share_one_section(self):
        self.assertEqual(
            self._checkbox_labels(self.gui.upload_platform_section), PLATFORM_ROWS
        )

    def test_platform_panels_no_longer_carry_switches(self):
        for panel in (self.gui.bili_section, self.gui.wechat_section, self.gui.xhs_section):
            # Enable and public switches both live in the unified list now;
            # the panels keep only form metadata.
            self.assertEqual(self._checkboxes(panel), [])

    def test_drive_switches_feed_the_worker_args(self):
        self.assertEqual(self.gui._selected_drive_folders(), {})
        self.gui.drive_enabled_vars["baidu"].set(True)
        self.assertEqual(self.gui._selected_drive_folders(), {})
        self.gui.drive_dir_vars["baidu"].set("/tmp/baidu-sync")
        self.assertEqual(self.gui._selected_drive_folders(), {"baidu": "/tmp/baidu-sync"})

    def test_settings_roundtrip_keeps_drive_config(self):
        self.gui.drive_enabled_vars["quark"].set(True)
        self.gui.drive_dir_vars["quark"].set("/tmp/quark-sync")
        cfg = os.path.join(self._settings_dir.name, "settings.json")
        with patch.object(autosub_gui, "SETTINGS_FILE", cfg):
            self.assertTrue(self.gui.save_settings(silent=True))
        import json
        with open(cfg, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertTrue(saved["quark_enabled"])
        self.assertEqual(saved["quark_sync_dir"], "/tmp/quark-sync")
        self.assertIn("baidu_enabled", saved)


class TestStudioUploadPlatformCards(_IsolatedSettings, unittest.TestCase):
    def setUp(self):
        self._isolate_settings()

    def _build_studio(self):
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

    def test_checklist_covers_socials_and_drives(self):
        root, gui = self._build_studio()
        try:
            self.assertEqual(
                list(gui._studio_platform_cards),
                ["bili", "wechat", "xhs", "gdrive", *CLOUD_DRIVES],
            )
            gui.drive_enabled_vars["onedrive"].set(True)
            gui.drive_dir_vars["onedrive"].set("/tmp/od")
            gui._sync_studio_output_ui()
            sub = gui._studio_platform_cards["onedrive"][3]
            self.assertEqual(sub.cget("text"), "已开启 · /tmp/od")
            self.assertIn("OneDrive · 同步", gui.task_targets_label.cget("text"))
            # Bilibili and Google Drive are enabled by default.
            self.assertEqual(gui._studio_upload_count_text(), "3 个平台")
        finally:
            root.destroy()
            Style.instance = None


if __name__ == "__main__":
    unittest.main()


class TestConfigSwitchSeparation(unittest.TestCase):
    """Configuration sits in the left/editor column, switches on the right."""

    def _classic(self):
        import autosub_gui
        from autosub_gui import AutoSubGUI
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = patch.object(
            autosub_gui, "SETTINGS_FILE", os.path.join(tmp.name, "s.json")
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.addCleanup(setattr, Style, "instance", None)
        with patch.object(AutoSubGUI, "restore_pending_input", lambda _s: None), \
             patch.object(AutoSubGUI, "fetch_bili_seasons_async", lambda _s: None):
            return AutoSubGUI(root)

    @staticmethod
    def _walk(node):
        for child in node.winfo_children():
            yield child
            yield from TestConfigSwitchSeparation._walk(child)

    def test_classic_columns_split_config_from_switches(self):
        import customtkinter as ctk
        gui = self._classic()
        inner = [
            c for c in gui.upload_platform_section.winfo_children()
            if isinstance(c, ctk.CTkFrame)
        ][-1]
        config_col = inner.grid_slaves(0, 0)[0]
        switch_col = inner.grid_slaves(0, 1)[0]
        switches = [
            w for w in self._walk(switch_col) if isinstance(w, ctk.CTkCheckBox)
        ]
        self.assertEqual(
            [str(w.cget("text")) for w in switches], PLATFORM_ROWS
        )
        self.assertEqual(
            [w for w in self._walk(switch_col) if isinstance(w, ctk.CTkEntry)], []
        )
        entries = [w for w in self._walk(config_col) if isinstance(w, ctk.CTkEntry)]
        # Google Drive folder id + four drive remote dirs.
        self.assertEqual(len(entries), 5)
        config_switches = [
            str(w.cget("text")) for w in self._walk(config_col)
            if isinstance(w, ctk.CTkCheckBox)
        ]
        self.assertEqual(config_switches, ["公开发布", "公开发布", "公开发布"])

    def test_studio_checklist_cards_carry_no_config(self):
        import customtkinter as ctk
        from autosub_gui import create_gui
        from autosub_gui_studio import AutoSubStudioGUI
        import autosub_gui
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = patch.object(
            autosub_gui, "SETTINGS_FILE", os.path.join(tmp.name, "s2.json")
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        root = tk.Tk()
        root.withdraw()
        try:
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
            for key, card_tuple in gui._studio_platform_cards.items():
                card = card_tuple[1]
                self.assertEqual(
                    [w for w in self._walk(card) if isinstance(w, ctk.CTkEntry)],
                    [],
                    key,
                )
            # The drive editor holds the remote-dir entries instead.
            gui._on_studio_drive_switch("百度网盘")
            entries = [
                w for w in self._walk(gui._studio_drive_frames["baidu"])
                if isinstance(w, ctk.CTkEntry)
            ]
            self.assertEqual(len(entries), 1)
        finally:
            root.destroy()
            Style.instance = None


class TestStudioEditorTargetPicker(unittest.TestCase):
    """One exclusive destination picker; pub mode only for social platforms."""

    def _studio(self):
        import autosub_gui
        from autosub_gui import create_gui
        from autosub_gui_studio import AutoSubStudioGUI
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = patch.object(
            autosub_gui, "SETTINGS_FILE", os.path.join(tmp.name, "s.json")
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.addCleanup(setattr, Style, "instance", None)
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
            return create_gui(root, ui_mode="studio")

    def test_chip_grid_replaces_dropdowns(self):
        gui = self._studio()
        self.assertFalse(hasattr(gui, "platform_seg"))
        self.assertFalse(hasattr(gui, "drive_seg"))
        self.assertFalse(hasattr(gui, "editor_target_combo"))
        self.assertEqual(
            sorted(gui._studio_editor_chips),
            sorted(AutoSubStudioGUI.STUDIO_EDITOR_TARGETS),
        )
        # One row per destination class, chips in equal-width columns.
        social = ("Bilibili", "微信视频号", "小红书")
        drives = ("Google Drive", "百度网盘", "阿里云盘", "OneDrive", "夸克网盘")
        self.assertEqual(
            {gui._studio_editor_chips[k].grid_info()["row"] for k in social}, {0}
        )
        self.assertEqual(
            {gui._studio_editor_chips[k].grid_info()["row"] for k in drives}, {1}
        )
        self.assertEqual(
            [gui._studio_editor_chips[k].grid_info()["column"] for k in social],
            [1, 2, 3],
        )
        self.assertEqual(
            [gui._studio_editor_chips[k].grid_info()["column"] for k in drives],
            [1, 2, 3, 4, 5],
        )

    def test_target_switch_is_exclusive(self):
        gui = self._studio()
        gui._on_studio_editor_target("OneDrive")
        self.assertEqual(gui._studio_active_platform, "onedrive")
        pal = gui._palette()
        self.assertEqual(
            gui._studio_editor_chips["OneDrive"].cget("fg_color"), pal["nav_active_bg"]
        )
        self.assertEqual(
            gui._studio_editor_chips["Bilibili"].cget("fg_color"), pal["sub_surface"]
        )
        self.assertEqual(gui.platform_pub_seg.winfo_manager(), "")
        self.assertEqual(gui._studio_drive_frames["onedrive"].winfo_manager(), "pack")
        self.assertEqual(gui._social_form_host.winfo_manager(), "")
        gui._on_studio_editor_target("小红书")
        self.assertEqual(gui._studio_active_platform, "xhs")
        self.assertEqual(gui.platform_pub_seg.winfo_manager(), "pack")
        self.assertEqual(gui._studio_platform_frames["xhs"].winfo_manager(), "pack")
        self.assertEqual(gui._drive_form_host.winfo_manager(), "")
