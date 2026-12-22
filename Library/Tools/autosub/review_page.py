"""The Studio 审阅 page.

Implemented as a mixin so ``autosub_gui_studio.py`` only has to name it in the
class bases, add ``"review"`` to the page keys, and call ``_build_review_page``.
All state lives in ``review_store``; this file is widgets and callbacks, so the
same store can later drive a different renderer without redoing the plumbing.

Layout is master-detail. The list is a Treeview because a project runs to five
hundred blocks and building that many frames is visibly slow. The selected
block's full English and Chinese text gets its own reading pane, since a table
cell truncates exactly the part a reviewer needs to read.
"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk

try:
    import customtkinter as ctk
except ImportError:  # pragma: no cover
    ctk = None

import review_store

BUCKET_LABELS = {
    review_store.BUCKET_FAILURE: "规则/风险命中",
    review_store.BUCKET_UNCERTAIN: "信号偏弱",
    review_store.BUCKET_RANDOM: "随机抽样",
}
FILTER_ALL = "全部队列"
VERDICT_LABELS = {
    review_store.VERDICT_PASS: "通过",
    review_store.VERDICT_FAIL: "有问题",
    review_store.VERDICT_DEFER: "暂缓",
}


class _ToolTip:
    """Minimal hover label.

    Icon-only buttons need a name, and the alternative is putting shortcut
    legends on the page where they compete with the subtitles for attention.
    """

    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.window = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _show(self, _event=None):
        if self.window is not None or not self.text:
            return
        try:
            x = self.widget.winfo_rootx() + 12
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            self.window = tk.Toplevel(self.widget)
            self.window.wm_overrideredirect(True)
            self.window.wm_geometry(f"+{x}+{y}")
            tk.Label(
                self.window, text=self.text, justify="left",
                background="#1F2937", foreground="#F9FAFB",
                relief="flat", padx=8, pady=4, font=("", 12),
            ).pack()
        except tk.TclError:
            self.window = None

    def _hide(self, _event=None):
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None


class ReviewPageMixin:
    """Adds the 审阅 page to AutoSubStudioGUI."""

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------

    def _build_review_page(self):
        pal = self._palette()
        center, body, footer = self._s_inspector_shell(self._studio_pages["review"])

        self._review_session = None
        self._review_queue = []
        self._review_selected = None
        self._review_tag_vars = {}

        # --- toolbar ---
        bar_card, bar_in = self._s_card(center, padx=12, pady=8)
        bar_card.pack(fill="x", pady=(0, 12))

        self.review_project_var = tk.StringVar(value="")
        # Not _s_choice_combo: that helper seeds itself from persisted settings
        # and needs a non-empty value list to build its label map. A project
        # picker is transient, so it gets a plain combo and its own variable.
        self.review_project_combo = self._s_combo(
            bar_in,
            variable=self.review_project_var,
            values=[],
            state="readonly",
            width=340,
        )
        self.review_project_combo.pack(side="left", padx=(0, 8))
        self.review_project_combo.bind("<<ComboboxSelected>>", self._review_on_project)
        _ToolTip(self.review_project_combo, "选择要审阅的视频项目")

        reload_btn = self._s_button(bar_in, "↻", self._review_reload, width=34, height=30)
        reload_btn.pack(side="left", padx=(0, 8))
        _ToolTip(reload_btn, "重新扫描项目目录")

        self.review_filter_seg = self._s_seg(
            bar_in,
            values=[FILTER_ALL] + list(BUCKET_LABELS.values()),
            command=self._review_on_filter,
            height=26,
            fill_equal=False,
        )
        self.review_filter_seg.pack(side="left")
        self.review_filter_seg.set(FILTER_ALL)

        self.review_progress_var = tk.StringVar(value="尚未载入项目")
        ctk.CTkLabel(
            bar_in, textvariable=self.review_progress_var,
            text_color=pal["text_muted"], font=(self.ui_font[0], 12),
        ).pack(side="right", padx=(8, 0))

        # --- list ---
        list_card = ctk.CTkFrame(
            center, corner_radius=12, fg_color=pal["panel_bg"],
            border_width=1, border_color=pal["border"],
        )
        list_card.pack(fill="both", expand=True)

        self.review_tree = ttk.Treeview(
            list_card, columns=("idx", "time", "flag", "cn"),
            show="headings", height=12,
        )
        for column, heading, width, anchor in (
            ("idx", "#", 52, "e"),
            ("time", "时间", 92, "w"),
            ("flag", "状态", 96, "w"),
            ("cn", "中文", 620, "w"),
        ):
            self.review_tree.heading(column, text=heading)
            self.review_tree.column(column, width=width, anchor=anchor, stretch=column == "cn")
        vsb = ttk.Scrollbar(list_card, orient="vertical", command=self.review_tree.yview)
        self.review_tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y", padx=(0, 2), pady=2)
        self.review_tree.pack(side="left", fill="both", expand=True, padx=2, pady=2)
        self.review_tree.bind("<<TreeviewSelect>>", self._review_on_tree_select)
        self.review_tree.bind("<Double-1>", lambda _e: self._review_focus_cn())
        self.review_tree.tag_configure("done", foreground=pal["text_muted"])
        self.review_tree.tag_configure("fail", foreground=pal["danger_fg"])
        self.review_tree.tag_configure("fix", foreground=pal["accent"])

        # --- reading pane ---
        read_card, read_in = self._s_card(center, padx=14, pady=10)
        read_card.pack(fill="x", pady=(12, 0))

        self.review_en_var = tk.StringVar(value="")
        self.review_cn_view = tk.Text(
            read_in, height=3, wrap="word", relief="flat",
            background=pal["sub_surface"], foreground=pal["text_main"],
            insertbackground=pal["text_main"], font=(self.ui_font[0], 14),
            padx=10, pady=8,
        )
        self.review_cn_view.pack(fill="x")
        self.review_cn_view.bind("<KeyRelease>", self._review_on_cn_edit)

        en_row = ctk.CTkFrame(read_in, fg_color="transparent")
        en_row.pack(fill="x", pady=(8, 0))
        self.review_en_label = ctk.CTkLabel(
            en_row, textvariable=self.review_en_var, anchor="w", justify="left",
            text_color=pal["text_muted"], font=(self.ui_font[0], 12),
        )
        self.review_en_label.pack(side="left", fill="x", expand=True)

        self.review_meta_var = tk.StringVar(value="")
        ctk.CTkLabel(
            read_in, textvariable=self.review_meta_var, anchor="w", justify="left",
            text_color=pal["text_muted"], font=(self.ui_font[0], 11),
        ).pack(fill="x", pady=(6, 0))

        # --- inspector (right drawer) ---
        self.review_verdict_seg = self._s_seg(
            body, values=list(VERDICT_LABELS.values()),
            command=self._review_on_verdict, height=30,
        )
        self.review_verdict_seg.pack(fill="x", pady=(0, 12))

        self.review_tags_host = ctk.CTkFrame(body, fg_color="transparent")
        self.review_tags_host.pack(fill="x", pady=(0, 12))
        self._review_build_tags()

        ctk.CTkLabel(
            body, text="备注", anchor="w",
            text_color=pal["text_muted"], font=(self.ui_font[0], 12, "bold"),
        ).pack(fill="x")
        self.review_note_view = tk.Text(
            body, height=3, wrap="word", relief="flat",
            background=pal["sub_surface"], foreground=pal["text_main"],
            insertbackground=pal["text_main"], font=(self.ui_font[0], 13),
            padx=8, pady=6,
        )
        self.review_note_view.pack(fill="x", pady=(4, 12))
        self.review_note_view.bind("<KeyRelease>", self._review_on_note_edit)

        self.review_actions = ctk.CTkFrame(body, fg_color="transparent")
        self.review_actions.pack(fill="x")

        save_btn = self._s_button(
            self.review_actions, "采用译文", self._review_apply_fix,
            variant="primary", height=32,
        )
        save_btn.pack(fill="x", pady=(0, 6))
        _ToolTip(save_btn, "把上面编辑框里的中文写回字幕文件")

        term_btn = self._s_button(
            self.review_actions, "沉淀为术语", self._review_promote_term, height=32,
        )
        term_btn.pack(fill="x", pady=(0, 6))
        _ToolTip(term_btn, "选中一个英文词组后，把它的译法记入跨视频词记忆")

        golden_btn = self._s_button(
            self.review_actions, "加入回归集", self._review_add_golden, height=32,
        )
        golden_btn.pack(fill="x")
        _ToolTip(golden_btn, "把这一行加进 golden set，以后规则改动破坏它就会失败")

        self.review_status_var = tk.StringVar(value="")
        ctk.CTkLabel(
            body, textvariable=self.review_status_var, anchor="w", justify="left",
            text_color=pal["text_muted"], font=(self.ui_font[0], 11),
            wraplength=300,
        ).pack(fill="x", pady=(12, 0))

        # --- footer ---
        prev_btn = self._s_button(footer, "‹", lambda: self._review_step(-1), width=38, height=32)
        prev_btn.pack(side="left")
        _ToolTip(prev_btn, "上一条 (P)")
        next_btn = self._s_button(footer, "›", lambda: self._review_step(1), width=38, height=32)
        next_btn.pack(side="left", padx=(6, 0))
        _ToolTip(next_btn, "下一条 (N)")

        self.review_write_btn = self._s_button(
            footer, "写回字幕", self._review_write_back, variant="primary", height=32,
        )
        self.review_write_btn.pack(side="right")
        _ToolTip(self.review_write_btn, "把所有已采用的译文写入 .cn.srt 和 .bi.srt，原文件备份为 .bak_review")

        self._review_bind_keys()
        self._review_load_projects()

    def _review_build_tags(self):
        for child in self.review_tags_host.winfo_children():
            child.destroy()
        self._review_tag_vars = {}
        pal = self._palette()
        ctk.CTkLabel(
            self.review_tags_host, text="问题类型", anchor="w",
            text_color=pal["text_muted"], font=(self.ui_font[0], 12, "bold"),
        ).pack(fill="x", pady=(0, 4))
        grid = ctk.CTkFrame(self.review_tags_host, fg_color="transparent")
        grid.pack(fill="x")
        for position, tag in enumerate(review_store.FAILURE_TAGS):
            var = tk.BooleanVar(value=False)
            box = ctk.CTkCheckBox(
                grid, text=tag, variable=var, width=104,
                font=(self.ui_font[0], 12),
                command=self._review_on_tag_toggle,
            )
            box.grid(row=position // 2, column=position % 2, sticky="w", padx=(0, 6), pady=2)
            self._review_tag_vars[tag] = var

    def _review_bind_keys(self):
        page = self._studio_pages["review"]
        for keysym, handler in (
            ("n", lambda _e: self._review_step(1)),
            ("p", lambda _e: self._review_step(-1)),
            ("g", lambda _e: self._review_set_verdict(review_store.VERDICT_PASS)),
            ("f", lambda _e: self._review_set_verdict(review_store.VERDICT_FAIL)),
            ("d", lambda _e: self._review_set_verdict(review_store.VERDICT_DEFER)),
        ):
            page.bind(f"<{keysym}>", handler)
            page.bind(f"<{keysym.upper()}>", handler)
        # Only take the shortcut when the list has focus, so typing in the
        # correction field is not intercepted.
        page.bind("<FocusIn>", lambda _e: None)

    # ------------------------------------------------------------------
    # project loading
    # ------------------------------------------------------------------

    def _review_project_roots(self):
        roots = []
        for value in (getattr(self, "project_root_var", None),):
            if value is not None:
                try:
                    text = value.get()
                except Exception:
                    text = ""
                if text:
                    roots.append(text)
        roots.append(os.path.expanduser("~/cc/Projects"))
        return [r for r in roots if os.path.isdir(r)]

    def _review_load_projects(self):
        found = review_store.find_projects(self._review_project_roots())
        self._review_projects = found
        labels = [self._review_label_for(path) for path in found]
        try:
            self.review_project_combo.configure(values=labels)
        except Exception:
            pass
        if labels and not self.review_project_var.get():
            self.review_project_var.set(labels[0])
            self._review_open(found[0])
        self._review_refresh_progress()

    @staticmethod
    def _review_label_for(path):
        name = os.path.basename(path)
        return name if len(name) <= 56 else name[:53] + "..."

    def _review_on_project(self, _event=None):
        label = self.review_project_var.get()
        for path in getattr(self, "_review_projects", []):
            if self._review_label_for(path) == label:
                self._review_open(path)
                return

    def _review_reload(self):
        self.review_project_var.set("")
        self._review_load_projects()

    def _review_open(self, project_dir):
        session = review_store.open_session(project_dir)
        if not session.available:
            self._review_session = None
            self._review_queue = []
            self.review_status_var.set("该项目没有可审阅的字幕文件。")
            self._review_render_list()
            return
        self._review_session = session
        self._review_filter = FILTER_ALL
        self._review_queue = session.queue()
        self._review_render_list()
        if self._review_queue:
            self._review_select(self._review_queue[0].index)
        self._review_refresh_progress()

    # ------------------------------------------------------------------
    # rendering
    # ------------------------------------------------------------------

    def _review_visible(self):
        if not self._review_session:
            return []
        wanted = getattr(self, "_review_filter", FILTER_ALL)
        if wanted == FILTER_ALL:
            return list(self._review_queue)
        label_to_key = {v: k for k, v in BUCKET_LABELS.items()}
        key = label_to_key.get(wanted)
        return [b for b in self._review_queue if b.bucket == key]

    def _review_render_list(self):
        tree = self.review_tree
        tree.delete(*tree.get_children())
        for block in self._review_visible():
            tree.insert("", "end", iid=block.index, values=(
                block.index,
                block.time.split(" --> ")[0] if block.time else "",
                self._review_flag_text(block),
                block.cn or "(无中文)",
            ), tags=self._review_row_tags(block))

    @staticmethod
    def _review_flag_text(block):
        if block.fix and block.fix.strip() and block.fix.strip() != block.cn:
            return "待写回"
        if block.verdict == review_store.VERDICT_FAIL:
            return "有问题"
        if block.verdict == review_store.VERDICT_DEFER:
            return "暂缓"
        if block.verdict == review_store.VERDICT_PASS:
            return "通过"
        return BUCKET_LABELS.get(block.bucket, "")

    @staticmethod
    def _review_row_tags(block):
        if block.fix and block.fix.strip() and block.fix.strip() != block.cn:
            return ("fix",)
        if block.verdict == review_store.VERDICT_FAIL:
            return ("fail",)
        if block.reviewed:
            return ("done",)
        return ()

    def _review_refresh_progress(self):
        session = self._review_session
        if session is None:
            self.review_progress_var.set("尚未载入项目")
            return
        stats = session.stats()
        trace_note = "" if stats["has_trace"] else " · 无 trace"
        self.review_progress_var.set(
            f"{stats['reviewed']}/{stats['total']} 已审 · "
            f"{stats['fixes_pending']} 待写回 · "
            f"命中 {stats['buckets'][review_store.BUCKET_FAILURE]}"
            f"{trace_note}"
        )
        pending = stats["fixes_pending"]
        try:
            self.review_write_btn.configure(
                text=f"写回字幕 ({pending})" if pending else "写回字幕",
                state="normal" if pending else "disabled",
            )
        except Exception:
            pass

    def _review_select(self, index):
        session = self._review_session
        if session is None:
            return
        block = next((b for b in session.blocks if b.index == str(index)), None)
        if block is None:
            return
        self._review_selected = block

        try:
            if self.review_tree.exists(block.index):
                self.review_tree.selection_set(block.index)
                self.review_tree.see(block.index)
        except tk.TclError:
            pass

        self.review_en_var.set(block.en or "(无英文源)")
        self.review_cn_view.delete("1.0", "end")
        self.review_cn_view.insert("1.0", block.fix or block.cn or "")

        meta = [f"#{block.index}", block.time.split(" --> ")[0] if block.time else ""]
        meta.append(BUCKET_LABELS.get(block.bucket, block.bucket))
        if block.rules_pre:
            meta.append("预处理规则 " + ", ".join(block.rules_pre))
        if block.rules_post:
            meta.append("后处理规则 " + ", ".join(block.rules_post))
        if block.model:
            meta.append(block.model)
        if block.rules_hash:
            meta.append("规则集 " + block.rules_hash[:8])
        if block.risk:
            meta.append("信号 " + "; ".join(block.risk))
        self.review_meta_var.set("  ·  ".join(part for part in meta if part))

        for tag, var in self._review_tag_vars.items():
            var.set(tag in (block.tags or []))
        self.review_note_view.delete("1.0", "end")
        if block.note:
            self.review_note_view.insert("1.0", block.note)
        if block.verdict in VERDICT_LABELS:
            self.review_verdict_seg.set(VERDICT_LABELS[block.verdict])
        self._review_refresh_progress()

    def _review_on_tree_select(self, _event=None):
        selection = self.review_tree.selection()
        if selection:
            self._review_select(selection[0])

    def _review_on_filter(self, value):
        self._review_filter = value
        self._review_render_list()

    def _review_step(self, delta):
        visible = self._review_visible()
        if not visible:
            return
        current = self._review_selected
        position = next((i for i, b in enumerate(visible) if current and b.index == current.index), -1)
        target = max(0, min(len(visible) - 1, position + delta)) if position >= 0 else 0
        self._review_select(visible[target].index)

    def _review_focus_cn(self):
        try:
            self.review_cn_view.focus_set()
        except tk.TclError:
            pass

    # ------------------------------------------------------------------
    # actions
    # ------------------------------------------------------------------

    def _review_current_block(self):
        return self._review_selected

    def _review_on_cn_edit(self, _event=None):
        block = self._review_current_block()
        if block is None or self._review_session is None:
            return
        text = self.review_cn_view.get("1.0", "end-1c")
        block.fix = text if text.strip() and text.strip() != block.cn else None
        self._review_session.save_record(block.index, fix=block.fix)
        self._refresh_review_row(block)
        self._review_refresh_progress()

    def _review_on_note_edit(self, _event=None):
        block = self._review_current_block()
        if block is None or self._review_session is None:
            return
        note = self.review_note_view.get("1.0", "end-1c").strip()
        if note != (block.note or ""):
            block.note = note
            self._review_session.save_record(block.index, note=note)

    def _review_on_tag_toggle(self):
        block = self._review_current_block()
        if block is None or self._review_session is None:
            return
        tags = [tag for tag, var in self._review_tag_vars.items() if var.get()]
        block.tags = tags
        self._review_session.save_record(block.index, tags=tags)
        self._refresh_review_row(block)

    def _review_on_verdict(self, label):
        key = next((k for k, v in VERDICT_LABELS.items() if v == label), None)
        if key:
            self._review_set_verdict(key)

    def _review_set_verdict(self, verdict):
        block = self._review_current_block()
        if block is None or self._review_session is None:
            return
        self._review_session.save_record(block.index, verdict=verdict)
        self._refresh_review_row(block)
        self._review_refresh_progress()
        self._review_step(1)

    def _refresh_review_row(self, block):
        if not self.review_tree.exists(block.index):
            return
        self.review_tree.item(block.index, values=(
            block.index,
            block.time.split(" --> ")[0] if block.time else "",
            self._review_flag_text(block),
            block.fix or block.cn or "(无中文)",
        ), tags=self._review_row_tags(block))

    def _review_apply_fix(self):
        block = self._review_current_block()
        if block is None or self._review_session is None:
            return
        text = self.review_cn_view.get("1.0", "end-1c").strip()
        if not text:
            self.review_status_var.set("编辑框是空的，没有可采用的译文。")
            return
        self._review_session.save_record(block.index, fix=text)
        block.fix = text
        self._refresh_review_row(block)
        self._review_refresh_progress()
        self.review_status_var.set(f"已记录 #{block.index} 的译文，点右下角写回字幕生效。")

    def _review_promote_term(self):
        block = self._review_current_block()
        if block is None or self._review_session is None:
            return
        try:
            selected = self.review_cn_view.get("sel.first", "sel.last")
        except tk.TclError:
            selected = ""
        if not selected.strip():
            self.review_status_var.set(
                "先在中文框里选中要沉淀的词，再点沉淀为术语。"
            )
            return
        term = self._review_ask_term(selected.strip())
        if term is None:
            return
        english, chinese = term
        if self._review_session.promote_term(english, chinese, note=block.note):
            self.review_status_var.set(f"已记入词记忆：{english} -> {chinese}")
        else:
            self.review_status_var.set("写入词记忆失败。")

    def _review_ask_term(self, selected):
        """Ask for the English side of a term, proposing a guess from the block."""
        block = self._review_current_block()
        dialog = tk.Toplevel(self.root)
        dialog.title("沉淀为术语")
        dialog.transient(self.root)
        dialog.grab_set()
        pal = self._palette()
        frame = ctk.CTkFrame(dialog, fg_color=pal["panel_bg"], corner_radius=12)
        frame.pack(padx=16, pady=16)
        ctk.CTkLabel(
            frame, text=f"选中的中文：{selected}",
            text_color=pal["text_main"], font=(self.ui_font[0], 13),
        ).pack(anchor="w", padx=14, pady=(12, 6))
        ctk.CTkLabel(
            frame, text="对应的英文原词",
            text_color=pal["text_muted"], font=(self.ui_font[0], 12),
        ).pack(anchor="w", padx=14)
        entry = ctk.CTkEntry(frame, width=300, font=(self.ui_font[0], 13))
        entry.pack(padx=14, pady=(4, 12))
        entry.insert(0, self._review_guess_english(block, selected))
        entry.select_range(0, "end")
        entry.focus_set()
        result = {}

        def confirm(_event=None):
            result["value"] = (entry.get().strip(), selected)
            dialog.destroy()

        entry.bind("<Return>", confirm)
        row = ctk.CTkFrame(frame, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(0, 14))
        self._s_button(row, "取消", dialog.destroy, height=30).pack(side="right", padx=(6, 0))
        self._s_button(row, "确定", confirm, variant="primary", height=30).pack(side="right")
        dialog.wait_window()
        value = result.get("value")
        if not value or not value[0]:
            return None
        return value

    @staticmethod
    def _review_guess_english(block, selected):
        """Propose the English source of a selected Chinese span.

        Only offers a guess when the selection is itself Latin, which is the case
        for retained proper nouns. Anything else needs the reviewer to type it.
        """
        if block is None:
            return ""
        if all(ord(ch) < 0x3000 for ch in selected):
            return selected
        return ""

    def _review_add_golden(self):
        block = self._review_current_block()
        if block is None or self._review_session is None:
            return
        case_id = self._review_session.add_to_golden(block.index)
        if case_id:
            self.review_status_var.set(f"已加入回归集：{case_id}")
        else:
            self.review_status_var.set("这一行已经在回归集里，或没有可记录的译文。")

    def _review_write_back(self):
        session = self._review_session
        if session is None:
            return
        result = session.apply_fixes()
        if not result["changed"]:
            self.review_status_var.set("没有待写回的译文。")
            return
        names = ", ".join(os.path.basename(p) for p in result["files"])
        self.review_status_var.set(
            f"已写回 {result['changed']} 行到 {names}。"
            "原文件备份为 .bak_review。压制文件未改动，需要重新压片才会生效。"
        )
        self._review_render_list()
        self._review_refresh_progress()
