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
from autosub_gui import AutoSubGUI, create_gui, EN_FONT_AUTO_LABEL, ass_module
from autosub_gui_studio import AutoSubStudioGUI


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


class TestEnFontAutoClassic(_IsolatedSettings, unittest.TestCase):
    def setUp(self):
        self._isolate_settings()
        self.root = tk.Tk()
        self.root.withdraw()
        with patch.object(AutoSubGUI, "restore_pending_input", lambda _s: None), \
             patch.object(AutoSubGUI, "fetch_bili_seasons_async", lambda _s: None):
            self.gui = AutoSubGUI(self.root)
        self.addCleanup(self.root.destroy)
        self.addCleanup(setattr, Style, "instance", None)

    def test_dropdown_offers_auto_and_resolves_it(self):
        mapping = self.gui.font_family_maps["en_font_var"]
        self.assertEqual(mapping.get(EN_FONT_AUTO_LABEL), "auto")
        self.gui.en_font_var.set(EN_FONT_AUTO_LABEL)
        self.assertEqual(self.gui._font_family("en_font_var"), "auto")

    def test_hint_follows_the_chinese_family(self):
        module = ass_module()
        with patch.object(module, "pair_en_font", return_value="FakeHand"):
            self.gui.en_font_var.set(EN_FONT_AUTO_LABEL)
            self.assertEqual(self.gui.en_font_hint.cget("text"), "自动 → FakeHand")
            han = next(
                k for k, v in self.gui.font_family_maps["cn_font_var"].items()
                if v == "HanziPen SC"
            )
            self.gui.cn_font_var.set(han)
            self.assertEqual(self.gui.en_font_hint.cget("text"), "自动 → FakeHand")
            cal = next(
                k for k, v in self.gui.font_family_maps["en_font_var"].items()
                if v == "Calibri"
            )
            self.gui.en_font_var.set(cal)
            self.assertEqual(self.gui.en_font_hint.cget("text"), "")

    def test_settings_roundtrip_keeps_auto(self):
        self.gui.en_font_var.set(EN_FONT_AUTO_LABEL)
        cfg = os.path.join(self._settings_dir.name, "settings.json")
        with patch.object(autosub_gui, "SETTINGS_FILE", cfg):
            self.assertTrue(self.gui.save_settings(silent=True))
        with open(cfg, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["en_font"], "auto")


class TestEnFontAutoStudio(_IsolatedSettings, unittest.TestCase):
    def test_studio_track_offers_auto_and_shows_hint(self):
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
                         "en_font": "auto",
                         "cn_font": "HanziPen SC",
                     },
                 ):
                gui = create_gui(root, ui_mode="studio")
            self.assertEqual(gui._font_family("en_font_var"), "auto")
            module = ass_module()
            with patch.object(module, "pair_en_font", return_value="FakeHand"):
                gui._sync_en_font_hint()
                self.assertEqual(gui.en_font_hint.cget("text"), "自动 → FakeHand")
        finally:
            root.destroy()
            Style.instance = None


if __name__ == "__main__":
    unittest.main()
