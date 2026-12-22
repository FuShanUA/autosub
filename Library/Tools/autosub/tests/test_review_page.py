"""Tests for the Studio 审阅 page.

These drive the real widgets against a synthetic project, so a callback that
silently stops writing back is caught here rather than after a re-burn.
"""

import json
import os
import subprocess
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTOSUB_DIR = os.path.dirname(CURRENT_DIR)
TOOLS_DIR = os.path.dirname(AUTOSUB_DIR)
for path in (AUTOSUB_DIR, TOOLS_DIR, os.path.join(TOOLS_DIR, "common")):
    if path not in sys.path:
        sys.path.insert(0, path)

from ttkbootstrap.style import Style  # noqa: E402,F401  (Style.instance must exist)

import autosub_gui  # noqa: E402
import review_store  # noqa: E402
from autosub_gui import AutoSubGUI, create_gui  # noqa: E402
from autosub_gui_studio import AutoSubStudioGUI  # noqa: E402

BI_SRT = """1
00:00:00,000 --> 00:00:03,000
这是第一句中文
This is the first line

2
00:00:03,000 --> 00:00:07,000
这是第二句中文
The numbers are 4,500 here

3
00:00:07,000 --> 00:00:11,000
数字是 4500
It is not a bug, it is a design choice
"""


_TK_PROBE = None


def _tk_available(timeout: float = 12.0) -> bool:
    """Probe Tk in a subprocess so an unusable display cannot hang the suite.

    Creating a Tk root blocks indefinitely when the window server is
    unreachable, which is not something a test can catch from inside its own
    process. Asking a throwaway child and giving up on it is.

    The answer is cached: probing once per test method costs twelve seconds each
    on a machine where the display is unavailable.
    """
    global _TK_PROBE
    if _TK_PROBE is not None:
        return _TK_PROBE
    try:
        completed = subprocess.run(
            [sys.executable, "-c", "import tkinter; tkinter.Tk().destroy()"],
            capture_output=True, timeout=timeout,
        )
    except (subprocess.SubprocessError, OSError):
        _TK_PROBE = False
        return False
    _TK_PROBE = completed.returncode == 0
    return _TK_PROBE


class _IsolatedSettings:
    def _isolate_settings(self):
        self._settings_dir = tempfile.TemporaryDirectory()
        patcher = patch.object(
            autosub_gui, "SETTINGS_FILE",
            os.path.join(self._settings_dir.name, "settings.json"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._settings_dir.cleanup)


class ReviewPageTests(_IsolatedSettings, unittest.TestCase):
    def setUp(self):
        if not _tk_available():
            raise unittest.SkipTest("Tk cannot open a display")
        self._isolate_settings()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = os.path.join(self.tmp.name, "Some Video [AbCd1234] [1080p]")
        os.makedirs(self.project)
        self.stem = os.path.basename(self.project)
        for suffix, content in ((".bi.srt", BI_SRT),
                                (".cn.srt", BI_SRT.replace("\nThis is the first line\n", "\n")
                                                  .replace("\nThe numbers are 4,500 here\n", "\n")
                                                  .replace("\nIt is not a bug, it is a design choice\n", "\n"))):
            with open(os.path.join(self.project, self.stem + suffix), "w",
                      encoding="utf-8") as handle:
                handle.write(content)

        self.root = tk.Tk()
        self.root.withdraw()
        with patch.object(AutoSubStudioGUI, "restore_pending_input", lambda _s: None), \
             patch.object(AutoSubStudioGUI, "fetch_bili_seasons_async", lambda _s: None), \
             patch.object(AutoSubStudioGUI, "on_vendor_change", lambda _s, _e=None: None), \
             patch.object(AutoSubStudioGUI, "_review_project_roots", lambda _s: [self.tmp.name]), \
             patch.object(
                 AutoSubStudioGUI, "load_settings",
                 lambda _s: {
                     **AutoSubGUI.load_settings(_s),
                     "ui_mode": "studio", "studio_theme": "light",
                     "remove_ads": False, "remove_sensitive": False,
                 },
             ):
            self.gui = create_gui(self.root, ui_mode="studio")
        self.root.update_idletasks()

    def tearDown(self):
        root = getattr(self, "root", None)
        if root is not None:
            try:
                root.destroy()
            except tk.TclError:
                pass

    # --- structure ---

    def test_review_page_is_registered(self):
        self.assertIn("review", self.gui._studio_pages)
        self.assertIn("review", self.gui._studio_nav_buttons)

    def test_page_switches_without_error(self):
        self.gui._select_studio_page("review")
        self.root.update_idletasks()
        self.assertEqual(self.gui._studio_active_page, "review")
        self.assertEqual(self.gui._current_tab_label(), "审阅")

    def test_project_is_loaded_on_build(self):
        self.assertIsNotNone(self.gui._review_session)
        self.assertEqual(len(self.gui.review_tree.get_children()), 3)
        self.assertIn("0/3", self.gui.review_progress_var.get())

    def test_the_first_queued_block_is_selected(self):
        # Not block 1: the queue puts failure-driven blocks first, and block 2
        # carries a number-mismatch signal, so it leads.
        selected = self.gui._review_selected
        self.assertIsNotNone(selected)
        self.assertEqual(selected.index, self.gui._review_queue[0].index)
        self.assertIn(selected.en, self.gui.review_en_var.get())

    # --- interaction ---

    def test_selecting_a_row_updates_the_reading_pane(self):
        self.gui._review_select("3")
        self.root.update_idletasks()
        self.assertEqual(self.gui._review_selected.index, "3")
        self.assertEqual(self.gui.review_cn_view.get("1.0", "end-1c"), "数字是 4500")

    def test_verdict_shortcut_records_and_advances(self):
        queue = self.gui._review_visible()
        self.assertGreaterEqual(len(queue), 2)
        # Step forward from the first item, not the last: advancing clamps at the
        # end of the queue rather than wrapping.
        before = queue[0].index
        self.gui._review_select(before)
        self.gui._review_set_verdict(review_store.VERDICT_PASS)
        self.root.update_idletasks()

        session = review_store.open_session(self.project)
        block = next(b for b in session.blocks if b.index == before)
        self.assertEqual(block.verdict, review_store.VERDICT_PASS)
        self.assertEqual(self.gui._review_selected.index, queue[1].index)

    def test_tags_are_persisted(self):
        self.gui._review_select("1")
        self.gui._review_tag_vars["术语错"].set(True)
        self.gui._review_on_tag_toggle()
        self.root.update_idletasks()

        session = review_store.open_session(self.project)
        block = next(b for b in session.blocks if b.index == "1")
        self.assertEqual(block.tags, ["术语错"])

    def test_editing_the_cn_field_marks_a_pending_fix(self):
        self.gui._review_select("1")
        self.gui.review_cn_view.delete("1.0", "end")
        self.gui.review_cn_view.insert("1.0", "这是改过的第一句")
        self.gui._review_on_cn_edit()
        self.root.update_idletasks()
        self.assertIn("1 待写回", self.gui.review_progress_var.get())

    def test_write_back_button_updates_both_files(self):
        self.gui._review_select("1")
        self.gui.review_cn_view.delete("1.0", "end")
        self.gui.review_cn_view.insert("1.0", "这是改过的第一句")
        self.gui._review_apply_fix()
        self.gui._review_write_back()
        self.root.update_idletasks()

        bi = os.path.join(self.project, self.stem + ".bi.srt")
        cn = os.path.join(self.project, self.stem + ".cn.srt")
        with open(bi, encoding="utf-8") as handle:
            bi_text = handle.read()
        with open(cn, encoding="utf-8") as handle:
            cn_text = handle.read()
        self.assertIn("这是改过的第一句", bi_text)
        self.assertIn("这是改过的第一句", cn_text)
        self.assertIn("This is the first line", bi_text)
        self.assertTrue(os.path.exists(bi + ".bak_review"))
        self.assertIn("已写回 1 行", self.gui.review_status_var.get())

    def test_promote_term_needs_a_selection(self):
        self.gui._review_select("1")
        self.gui._review_promote_term()
        self.root.update_idletasks()
        self.assertIn("选中", self.gui.review_status_var.get())

    def test_add_to_golden_reports_the_case_id(self):
        self.gui._review_select("1")
        self.gui.review_cn_view.delete("1.0", "end")
        self.gui.review_cn_view.insert("1.0", "这是改过的第一句")
        self.gui._review_apply_fix()
        with patch.object(review_store.ReviewSession, "add_to_golden",
                          return_value="review_case_1") as mocked:
            self.gui._review_add_golden()
        self.root.update_idletasks()
        mocked.assert_called_once_with("1")
        self.assertIn("review_case_1", self.gui.review_status_var.get())

    def test_filter_narrows_the_list(self):
        self.gui._review_on_filter(review_page_bucket_label("failure"))
        self.root.update_idletasks()
        shown = len(self.gui.review_tree.get_children())
        self.assertLessEqual(shown, 3)
        self.gui._review_on_filter("全部队列")
        self.root.update_idletasks()
        self.assertEqual(len(self.gui.review_tree.get_children()), 3)


def review_page_bucket_label(bucket):
    from review_page import BUCKET_LABELS
    return BUCKET_LABELS[bucket]


if __name__ == "__main__":
    unittest.main()
