"""Studio (Option B) dual-mode interface for AutoSub Pro."""

import io
import os
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import messagebox

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageOps
from ttkbootstrap.style import Style

import autosub_gui as base
from autosub_gui import (
    CLOUD_DRIVES,
    CLOUD_DRIVE_HINTS,
    CLOUD_DRIVE_NAMES,
    BASE_OUTPUT_DIR,
    BILI_SEASON_AUTO,
    BOX_COLOR_LABELS,
    BOX_NONE_LABEL,
    COLOR_LABELS,
    ASR_CATEGORY_LABELS,
    ASR_LABEL_TO_CATEGORY,
    CLOUD_TRANSCRIPTION_MODEL_CHOICES,
    CREATE_NO_WINDOW,
    CURRENT_DIR,
    DEFAULTS,
    FFMPEG_EXE,
    NOTES_LEVEL_DEFAULT,
    NOTES_LEVELS,
    NOTE_TOP_DEFAULT,
    NOTE_TOP_MAX,
    NOTE_TOP_MIN,
    PREVIEW_BACKDROPS,
    PREVIEW_BACKDROP_LABELS,
    SOURCE_SUBTITLE_MODEL_LABEL,
    SUBTITLE_TYPE_VALUES,
    SUB_BOTTOM_DEFAULT,
    SUB_BOTTOM_MAX,
    SUB_BOTTOM_MIN,
    SUB_POSITIONS,
    TRANSCRIPTION_MODEL_CHOICES,
    TYPE_LABELS,
    VIDEO_PREVIEW_HEIGHT,
    VIDEO_PREVIEW_WIDTH,
    WECHAT_COLLECTION_AUTO,
    AutoSubGUI,
    STYLE_COLOR_CHOICES,
    VIDEO_TIMELINE_WIDTH,
    VideoRangeSelector,
    _clamp_note_top,
    _clamp_sub_bottom,
    _history_input_value,
    ass_box_color_map,
    ass_color_map,
    ass_color_to_rgb,
    format_preview_time,
    infer_asr_category,
    normalize_studio_theme,
    rgb_to_hex,
    system_font_choices,
    transcription_model_label,
)
from autosub_gui import EN_FONT_AUTO_LABEL, ass_module

try:
    from review_page import ReviewPageMixin
except ImportError:  # imported as Library.Tools.autosub.autosub_gui_studio
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))
    from review_page import ReviewPageMixin


def _fit_16_9(avail_w, avail_h, min_w=320, min_h=180):
    """Return the largest 16:9 (w, h) integer rect fitting inside (avail_w, avail_h)."""
    aw = max(min_w, int(avail_w or min_w))
    ah = max(min_h, int(avail_h or min_h))
    w = min(aw, int(round(ah * 16.0 / 9.0)))
    h = int(round(w * 9.0 / 16.0))
    if h > ah:
        h = ah
        w = int(round(h * 16.0 / 9.0))
    return max(min_w, w), max(min_h, h)

STUDIO_PALETTES = {
    "light": {
        "app_bg": "#F3F4F6",
        "panel_bg": "#FFFFFF",
        "sub_surface": "#F8F9FA",
        "border": "#E5E7EB",
        "border_strong": "#D1D5DB",
        "text_main": "#111827",
        "text_muted": "#4B5563",
        "accent": "#2563EB",
        "accent_hover": "#1D4ED8",
        "nav_active_bg": "#EFF6FF",
        "nav_active_fg": "#2563EB",
        "danger_bg": "#FEF2F2",
        "danger_border": "#FCA5A5",
        "danger_fg": "#B91C1C",
        "ok_bg": "#DCFCE7",
        "ok_fg": "#166534",
        "warn_bg": "#FEF3C7",
        "warn_fg": "#92400E",
        "switch_off": "#CBD5E1",
        "scroll_btn": "#CBD5E1",
        "scroll_hover": "#94A3B8",
    },
    "dark": {
        "app_bg": "#0F1115",
        "panel_bg": "#181B22",
        "sub_surface": "#20242D",
        "border": "#2D3340",
        "border_strong": "#3B4252",
        "text_main": "#F3F4F6",
        "text_muted": "#A1A7B5",
        "accent": "#2563EB",
        "accent_hover": "#3B82F6",
        "nav_active_bg": "#242D3F",
        "nav_active_fg": "#93C5FD",
        "danger_bg": "#3B1D1D",
        "danger_border": "#7F1D1D",
        "danger_fg": "#FCA5A5",
        "ok_bg": "#173423",
        "ok_fg": "#86EFAC",
        "warn_bg": "#3B2F18",
        "warn_fg": "#FCD34D",
        "switch_off": "#3B4252",
        "scroll_btn": "#3B4252",
        "scroll_hover": "#4C566A",
    },
}

STUDIO_STYLE_PRESETS = {
    "gold-box": {
        "label": "科普金字黑框",
        "bg_box": True,
        "bg_opacity": 80,
        "bg_color": "Black",
        "cn_color": "Gold",
        "en_color": "White",
        "cn_type": "bold",
        "en_type": "normal",
    },
    "minimal-outline": {
        "label": "极简白字描边",
        "bg_box": False,
        "bg_opacity": 0,
        "bg_color": "Black",
        "cn_color": "White",
        "en_color": "Gray",
        "cn_type": "bold+outline",
        "en_type": "outline",
    },
    "cinema-contrast": {
        "label": "高对比影院",
        "bg_box": True,
        "bg_opacity": 88,
        "bg_color": "Black",
        "cn_color": "Yellow",
        "en_color": "Cyan",
        "cn_type": "bold",
        "en_type": "normal",
    },
}


class _StudioNotebookShim:
    """Adapter exposing CTkTabview-style get/set/select calls to AutoSubGUI."""

    def __init__(self, gui):
        self._gui = gui

    def get(self):
        return self._gui._current_tab_label()

    def set(self, name):
        self._gui._select_tab_by_name(name)

    def select(self, tab):
        self._gui._select_tab_by_widget(tab)


class StudioVideoRangeSelector(VideoRangeSelector):
    """Theme-aware responsive timeline scrubber styled for Studio mode."""

    def __init__(
        self,
        master,
        on_position,
        on_range,
        on_toggle=None,
        on_clear=None,
        on_extra_pick=None,
        palette=None,
        theme="light",
        font_family="PingFang SC",
        on_update=None,
        width=VIDEO_TIMELINE_WIDTH,
    ):
        self._palette = palette or STUDIO_PALETTES["light"]
        self._theme = theme
        self._font_family = font_family
        self._on_update = on_update
        self._canvas_width = int(width)
        self._hover_target = None
        super().__init__(
            master,
            on_position,
            on_range,
            on_toggle=on_toggle,
            on_clear=on_clear,
            on_extra_pick=on_extra_pick,
            width=width,
        )
        self.canvas.configure(
            height=50,
            bg=self._palette["panel_bg"],
            highlightthickness=0,
            bd=0,
        )
        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<Leave>", self._on_leave)
        self._draw()

    @property
    def left(self):
        return 68

    @property
    def right(self):
        return max(self.left + 80, self._canvas_width - 68)

    def _on_configure(self, event):
        width = getattr(event, "width", 0)
        if width > 40 and int(width) != self._canvas_width:
            self._canvas_width = int(width)
            self._draw()

    def _on_leave(self, _event):
        self.canvas.configure(cursor="arrow")
        if self._hover_target is not None:
            self._hover_target = None
            self._draw()

    def _target_at(self, x):
        if self.duration <= 0:
            return "position"
        hit_radius = 14
        x_start = self._x_for(self.start)
        x_end = self._x_for(self.end)
        d_start = abs(x_start - x)
        d_end = abs(x_end - x)
        if d_start <= hit_radius or d_end <= hit_radius:
            if d_start <= hit_radius and d_end <= hit_radius:
                if d_end < d_start:
                    return "end"
                if d_start < d_end:
                    return "start"
                return "end" if x >= x_start else "start"
            return "start" if d_start <= hit_radius else "end"
        return "position"

    def _on_hover(self, event):
        if self.duration <= 0:
            self.canvas.configure(cursor="arrow")
            if self._hover_target is not None:
                self._hover_target = None
                self._draw()
            return
        target = self._target_at(event.x)
        if target in ("start", "end"):
            self.canvas.configure(cursor="sb_h_double_arrow")
        else:
            self.canvas.configure(cursor="arrow")
        if target != self._hover_target:
            self._hover_target = target
            self._draw()

    def set_duration(self, duration, start=None, end=None):
        super().set_duration(duration, start=start, end=end)
        if callable(self._on_update):
            self._on_update()

    def set_range(self, start, end):
        super().set_range(start, end)
        if callable(self._on_update):
            self._on_update()

    def _apply_drag(self, x):
        super()._apply_drag(x)
        if callable(self._on_update):
            self._on_update()

    def _draw_vertical_pill(self, x, cy, half_w, half_h, fill):
        canvas = self.canvas
        canvas.create_oval(
            x - half_w,
            cy - half_h,
            x + half_w,
            cy - half_h + 2 * half_w,
            fill=fill,
            outline="",
        )
        canvas.create_oval(
            x - half_w,
            cy + half_h - 2 * half_w,
            x + half_w,
            cy + half_h,
            fill=fill,
            outline="",
        )
        canvas.create_rectangle(
            x - half_w,
            cy - half_h + half_w,
            x + half_w,
            cy + half_h - half_w,
            fill=fill,
            outline="",
        )

    def _draw(self):
        if not hasattr(self, "_palette"):
            return
        canvas = self.canvas
        canvas.delete("all")
        pal = self._palette
        is_dark = self._theme == "dark"
        track_border = pal["border"]
        track_bg = pal["sub_surface"]
        range_fill = "#244375" if is_dark else "#BFDBFE"
        range_edge = "#3B82F6" if is_dark else "#60A5FA"
        playhead_color = "#F3F4F6" if is_dark else "#111827"

        y_label = 10
        y_track = 32

        canvas.create_text(
            4,
            y_track,
            anchor="w",
            text=format_preview_time(self.position),
            fill=pal["text_main"] if self.duration > 0 else pal["text_muted"],
            font=(self._font_family, -11),
        )
        canvas.create_text(
            self._canvas_width - 4,
            y_track,
            anchor="e",
            text=format_preview_time(self.duration),
            fill=pal["text_muted"],
            font=(self._font_family, -11),
        )

        canvas.create_line(
            self.left,
            y_track,
            self.right,
            y_track,
            fill=track_border,
            width=10,
            capstyle="round",
        )
        canvas.create_line(
            self.left,
            y_track,
            self.right,
            y_track,
            fill=track_bg,
            width=8,
            capstyle="round",
        )

        if self.duration <= 0:
            return

        x_start = self._x_for(self.start)
        x_end = self._x_for(self.end)
        x_pos = self._x_for(self.position)

        canvas.create_rectangle(
            x_start,
            y_track - 4,
            x_end,
            y_track + 4,
            fill=range_fill,
            outline="",
        )
        canvas.create_line(
            x_start,
            y_track - 4,
            x_end,
            y_track - 4,
            fill=range_edge,
            width=1,
        )
        canvas.create_line(
            x_start,
            y_track + 4,
            x_end,
            y_track + 4,
            fill=range_edge,
            width=1,
        )

        show_playhead = (
            abs(x_pos - x_start) >= 6 and abs(x_pos - x_end) >= 6
        ) or self.drag_target == "position"
        if show_playhead:
            canvas.create_line(
                x_pos,
                y_track - 8,
                x_pos,
                y_track + 8,
                fill=playhead_color,
                width=2,
                capstyle="round",
            )
            canvas.create_oval(
                x_pos - 4,
                y_track - 4,
                x_pos + 4,
                y_track + 4,
                fill=playhead_color,
                outline=pal["accent"] if self.playing else pal["panel_bg"],
                width=2 if self.playing else 1.5,
            )

        for target, x in (("start", x_start), ("end", x_end)):
            active = (self._hover_target == target) or (self.drag_target == target)
            half_w = 4.5 if active else 4.0
            half_h = 10.0 if active else 9.0
            self._draw_vertical_pill(
                x, y_track, half_w + 1.0, half_h + 1.0, pal["panel_bg"]
            )
            self._draw_vertical_pill(
                x,
                y_track,
                half_w,
                half_h,
                pal["accent_hover"] if active else pal["accent"],
            )
            canvas.create_line(
                x,
                y_track - 4,
                x,
                y_track + 4,
                fill="#FFFFFF",
                width=1.5,
                capstyle="round",
            )

        show_start_label = (
            (self.start > 0.05)
            or (self.drag_target == "start")
            or (self._hover_target == "start")
        )
        show_end_label = (
            (self.end < self.duration - 0.05)
            or (self.drag_target == "end")
            or (self._hover_target == "end")
        )
        min_x = self.left + 22
        max_x = self.right - 22
        lx_start = max(min_x, min(max_x, x_start))
        lx_end = max(min_x, min(max_x, x_end))
        if show_start_label and show_end_label and (lx_end - lx_start < 56):
            mid = (lx_start + lx_end) / 2.0
            lx_start = max(min_x, min(max_x - 56, mid - 28))
            lx_end = min(max_x, lx_start + 56)

        if show_start_label:
            canvas.create_text(
                lx_start,
                y_label,
                text=format_preview_time(self.start),
                fill=pal["nav_active_fg"],
                font=(self._font_family, -10, "bold"),
            )
        if show_end_label:
            canvas.create_text(
                lx_end,
                y_label,
                text=format_preview_time(self.end),
                fill=pal["nav_active_fg"],
                font=(self._font_family, -10, "bold"),
            )


class _StudioSegmentedBar(ctk.CTkFrame):
    """Studio-styled segmented pill switcher with clean active border."""

    def __init__(
        self,
        master,
        values,
        command=None,
        palette=None,
        font=None,
        height=28,
        fill_equal=True,
    ):
        self._pal = palette or STUDIO_PALETTES["light"]
        self._values = list(values)
        self._command = command
        self._buttons = {}
        self._current = self._values[0] if self._values else ""
        super().__init__(
            master,
            corner_radius=8,
            fg_color=self._pal["sub_surface"],
            border_width=1,
            border_color=self._pal["border"],
        )
        inner = ctk.CTkFrame(self, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=3, pady=3)
        btn_font = font or ("PingFang SC", 12, "bold")
        for idx, val in enumerate(self._values):
            btn_kwargs = {
                "text": str(val),
                "height": height,
                "corner_radius": 6,
                "border_width": 0,
                "font": btn_font,
                "command": lambda v=val: self._on_pick(v),
            }
            if not fill_equal:
                btn_kwargs["width"] = max(56, len(str(val)) * 13 + 22)
            btn = ctk.CTkButton(inner, **btn_kwargs)
            if fill_equal:
                inner.grid_columnconfigure(idx, weight=1, uniform="seg")
                btn.grid(
                    row=0,
                    column=idx,
                    sticky="ew",
                    padx=(0, 3 if idx < len(self._values) - 1 else 0),
                )
            else:
                btn.pack(side="left", padx=(0, 2 if idx < len(self._values) - 1 else 0))
            self._buttons[val] = btn
        self._refresh()

    def get(self):
        return self._current

    def set(self, value):
        if value in self._buttons:
            self._current = value
            self._refresh()

    def _on_pick(self, value):
        self.set(value)
        if callable(self._command):
            self._command(value)

    def _refresh(self):
        pal = self._pal
        for val, btn in self._buttons.items():
            active = val == self._current
            btn.configure(
                fg_color=pal["panel_bg"] if active else "transparent",
                hover_color=pal["panel_bg"] if active else pal["border"],
                text_color=pal["nav_active_fg"] if active else pal["text_muted"],
                border_width=1 if active else 0,
                border_color=pal["border_strong"] if active else pal["border"],
            )


class _StudioToggleSwitch(ctk.CTkFrame):
    """High-contrast Studio pill toggle switch with inset knob."""

    def __init__(
        self,
        master,
        variable,
        text="",
        palette=None,
        theme="light",
        surface_bg=None,
        font=None,
        text_color=None,
    ):
        self._palette = palette or STUDIO_PALETTES["light"]
        self._theme = theme
        self._variable = variable
        self._surface_bg = surface_bg or self._palette["sub_surface"]
        self._hovered = False
        super().__init__(master, fg_color="transparent")
        self._switch_canvas = tk.Canvas(
            self,
            width=38,
            height=22,
            bg=self._surface_bg,
            highlightthickness=0,
            bd=0,
            cursor="arrow",
        )
        self._switch_canvas.pack(side="left")
        self._label = None
        if text:
            self._label = ctk.CTkLabel(
                self,
                text=text,
                text_color=text_color or self._palette["text_main"],
                font=font or ("PingFang SC", 13, "bold"),
                cursor="arrow",
            )
            self._label.pack(side="left", padx=(8, 0))
        self.configure_bindings()
        self._trace_id = self._variable.trace_add("write", self._on_var_write)
        self._draw_switch()

    def configure_bindings(self):
        targets = [self, self._switch_canvas]
        if self._label is not None:
            targets.append(self._label)
        for widget in targets:
            widget.bind("<Button-1>", self._toggle, add="+")
            widget.bind("<Enter>", lambda _e: self._set_hover(True), add="+")
            widget.bind("<Leave>", lambda _e: self._set_hover(False), add="+")

    def _on_var_write(self, *_args):
        try:
            if self.winfo_exists():
                self._draw_switch()
        except tk.TclError:
            pass

    def _toggle(self, _event=None):
        self._variable.set(not bool(self._variable.get()))

    def _set_hover(self, hovered):
        if self._hovered != bool(hovered):
            self._hovered = bool(hovered)
            self._draw_switch()

    def set_surface_bg(self, color):
        self._surface_bg = color
        try:
            if self._switch_canvas.winfo_exists():
                self._switch_canvas.configure(bg=color)
                self._draw_switch()
        except tk.TclError:
            pass

    def configure(self, **kwargs):
        surface_bg = kwargs.pop("surface_bg", None)
        text_color = kwargs.pop("text_color", None)
        if kwargs:
            super().configure(**kwargs)
        if surface_bg is not None:
            self.set_surface_bg(surface_bg)
        if text_color is not None and self._label is not None:
            self._label.configure(text_color=text_color)

    def current_track_color(self):
        pal = self._palette
        on = bool(self._variable.get())
        if on:
            return pal["accent_hover"] if self._hovered else pal["accent"]
        if self._theme == "light":
            return "#64748B" if self._hovered else "#94A3B8"
        return "#64748B" if self._hovered else "#475569"

    def _draw_switch(self):
        canvas = self._switch_canvas
        try:
            if not canvas.winfo_exists():
                return
        except tk.TclError:
            return
        canvas.delete("all")
        on = bool(self._variable.get())
        track_color = self.current_track_color()
        canvas.create_line(
            10, 11, 28, 11, width=18, capstyle="round", fill=track_color
        )
        cx = 27 if on else 11
        knob_outline = (
            "#1D4ED8"
            if on
            else ("#475569" if self._theme == "light" else "#334155")
        )
        canvas.create_oval(
            cx - 6.5,
            4.5,
            cx + 6.5,
            17.5,
            fill="#FFFFFF",
            outline=knob_outline,
            width=1,
        )


class AutoSubStudioGUI(AutoSubGUI, ReviewPageMixin):
    # The editor edits exactly one destination at a time; the checklist on
    # the right only switches destinations on and off.
    STUDIO_EDITOR_TARGETS = (
        "Bilibili", "微信视频号", "小红书",
        "Google Drive", "百度网盘", "阿里云盘", "OneDrive", "夸克网盘",
    )
    STUDIO_EDITOR_TARGET_KEYS = {
        "Bilibili": "bili", "微信视频号": "wechat", "小红书": "xhs",
        "Google Drive": "gdrive", "百度网盘": "baidu", "阿里云盘": "aliyun",
        "OneDrive": "onedrive", "夸克网盘": "quark",
    }
    """Modern Studio (Option B) workbench built on AutoSubGUI business logic."""

    ui_mode = "studio"

    def __init__(self, root):
        self._studio_nav_buttons = {}
        self._studio_pages = {}
        self._studio_log_lines = []
        self._studio_stage_rows = {}
        self._studio_timeline_cards = {}
        self._studio_vendor_buttons = {}
        self._studio_track_frames = {}
        self._studio_platform_frames = {}
        self._studio_platform_cards = {}
        self._studio_history_row_frames = []
        self._studio_active_page = "task"
        self._studio_active_track = "cn"
        self._studio_active_platform = "bili"
        self._studio_log_filter = "all"
        self._studio_history_filter = "all"
        self._studio_active_preset = "gold-box"
        super().__init__(root)
        self.style_preview_width = 680
        self.style_preview_height = 382
        self._refresh_style_preview()

    def _palette(self):
        return STUDIO_PALETTES[normalize_studio_theme(self.studio_theme)]

    def _configure_theme(self):
        ctk.set_widget_scaling(1.0)
        theme_mode = normalize_studio_theme(
            getattr(self, "studio_theme", None)
            or self.load_settings().get("studio_theme", "light")
        )
        self.studio_theme = theme_mode
        ctk.set_appearance_mode(theme_mode)
        ctk.set_default_color_theme("blue")
        if Style.instance is not None:
            try:
                if not Style.instance.master.winfo_exists():
                    Style.instance = None
            except Exception:
                Style.instance = None
        style = Style(theme="darkly" if theme_mode == "dark" else "litera")
        pal = self._palette()
        style.configure(
            "Treeview",
            background=pal["panel_bg"],
            fieldbackground=pal["panel_bg"],
            foreground=pal["text_main"],
            rowheight=34,
            borderwidth=0,
        )

    def _fit_window_to_content(self):
        self.root.update_idletasks()
        self.root.minsize(1220, 720)
        self.root.geometry("1420x840")

    def _align_preview_timeline(self):
        return None

    def _watch_scrollbars(self):
        return None

    def _current_tab_label(self):
        mapping = {
            "task": "任务",
            "style": "样式",
            "output": "输出",
            "model": "模型",
            "log": "日志",
            "history": "历史",
            "review": "审阅",
        }
        return mapping.get(self._studio_active_page, "任务")

    def _select_tab_by_name(self, name):
        mapping = {
            "任务": "task",
            "样式": "style",
            "输出": "output",
            "分发": "output",
            "模型": "model",
            "日志": "log",
            "历史": "history",
            "审阅": "review",
        }
        self._select_studio_page(mapping.get(str(name), "task"))

    def _select_tab_by_widget(self, tab):
        if tab is getattr(self, "style_tab", None):
            self._select_studio_page("style")
        elif tab is getattr(self, "tab2", None):
            self._select_studio_page("output")
        elif tab is getattr(self, "model_tab", None):
            self._select_studio_page("model")
        elif tab is getattr(self, "tab3", None):
            self._select_studio_page("log")
        elif tab is getattr(self, "tab4", None):
            self._select_studio_page("history")
        else:
            self._select_studio_page("task")

    def _select_studio_page(self, page_key):
        if page_key not in self._studio_pages:
            return
        self._studio_active_page = page_key
        for key, frame in self._studio_pages.items():
            if key == page_key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        pal = self._palette()
        for key, btn in self._studio_nav_buttons.items():
            active = key == page_key
            btn.configure(
                fg_color=pal["panel_bg"] if active else "transparent",
                text_color=pal["nav_active_fg"] if active else pal["text_muted"],
                hover_color=pal["panel_bg"] if active else pal["border"],
                border_width=1 if active else 0,
                border_color=pal["border_strong"] if active else pal["border"],
            )
        if page_key == "style":
            self._refresh_style_preview()
        self._refresh_header_meta()

    def _active_card_bg(self):
        return "#F8FAFF" if self.studio_theme == "light" else "#1C2433"

    def _refresh_header_meta(self):
        lbl = getattr(self, "header_meta_label", None)
        if lbl is None:
            return
        page = getattr(self, "_studio_active_page", "task")
        if page == "style":
            preset = STUDIO_STYLE_PRESETS.get(
                getattr(self, "_studio_active_preset", "gold-box"), {}
            ).get("label", "自定义")
            lbl.configure(text=f"预设：{preset} · 4 轨配置")
        elif page == "output":
            cnt = sum(
                1
                for var_name in (
                    "bili_enabled_var",
                    "wechat_enabled_var",
                    "xhs_enabled_var",
                    "gdrive_enabled_var",
                )
                if getattr(self, var_name, None) and getattr(self, var_name).get()
            ) + sum(
                1
                for var in getattr(self, "drive_enabled_vars", {}).values()
                if var.get()
            )
            lbl.configure(text=f"已启用 {cnt} 个平台")
        elif page == "log":
            status_lbl = getattr(self, "status_label", None)
            lbl.configure(text=status_lbl.cget("text") if status_lbl else "等待任务...")
        elif page == "history":
            records = getattr(self, "task_history", [])
            total = len(records)
            pending = sum(1 for r in records if r.get("missing"))
            lbl.configure(text=f"共 {total} 条记录 · {pending} 条待补全")
        else:
            vendor = (
                self.vendor_var.get()
                if hasattr(self, "vendor_var")
                else "Alibaba (Bailian)"
            )
            model = (
                self.llm_model_var.get() if hasattr(self, "llm_model_var") else ""
            ) or DEFAULTS.get("llm_model", "glm-5.2")
            lbl.configure(text=f"{vendor} · {model}")

    def _toggle_studio_theme(self):
        if getattr(self, "_run_state", "idle") != "idle" or self._running_processes():
            messagebox.showwarning("提示", "任务运行中，请先等待完成或中止后再切换主题。")
            return
        self._stop_preview_player()
        self.studio_theme = "dark" if self.studio_theme == "light" else "light"
        self.settings["studio_theme"] = self.studio_theme
        self.ui_mode = "studio"
        if self.save_settings(silent=True):
            self._relaunch_app()

    # --- Studio widget factories ---
    def _s_button(self, parent, text, command, variant="default", **kwargs):
        pal = self._palette()
        defaults = {
            "corner_radius": 8,
            "height": 34,
            "font": self.ui_font,
            "fg_color": pal["panel_bg"],
            "hover_color": pal["sub_surface"],
            "text_color": pal["text_main"],
            "border_width": 1,
            "border_color": pal["border"],
        }
        if variant == "primary":
            defaults.update({
                "fg_color": pal["accent"],
                "hover_color": pal["accent_hover"],
                "text_color": "#FFFFFF",
                "border_width": 0,
            })
        elif variant == "subtle":
            defaults.update({
                "fg_color": pal["sub_surface"],
                "hover_color": pal["border"],
                "text_color": pal["text_main"],
                "border_width": 1,
                "border_color": pal["border"],
            })
        elif variant == "active":
            defaults.update({
                "fg_color": pal["nav_active_bg"],
                "hover_color": pal["nav_active_bg"],
                "text_color": pal["nav_active_fg"],
                "border_width": 1,
                "border_color": pal["accent"],
            })
        elif variant == "danger":
            defaults.update({
                "fg_color": pal["danger_bg"],
                "hover_color": pal["danger_bg"],
                "text_color": pal["danger_fg"],
                "border_width": 1,
                "border_color": pal["danger_border"],
            })
        defaults.update(kwargs)
        return ctk.CTkButton(parent, text=text, command=command, **defaults)

    def _s_entry(self, parent, **kwargs):
        pal = self._palette()
        defaults = {
            "corner_radius": 8,
            "height": 34,
            "fg_color": pal["sub_surface"],
            "text_color": pal["text_main"],
            "placeholder_text_color": pal["text_muted"],
            "border_width": 1,
            "border_color": pal["border"],
            "font": self.ui_font,
        }
        defaults.update(kwargs)
        entry = ctk.CTkEntry(parent, **defaults)
        self._bind_text_editing(entry)
        return entry

    def _s_text_entry(self, parent, var, width=260, **kwargs):
        pal = self._palette()
        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        entry = self._s_entry(wrap, textvariable=var, width=width, **kwargs)
        entry.pack(side="left", fill="x", expand=True)
        clear = ctk.CTkButton(
            wrap,
            text="×",
            command=lambda: var.set(""),
            width=22,
            height=22,
            corner_radius=6,
            fg_color=pal["sub_surface"],
            hover_color=pal["border"],
            text_color=pal["text_muted"],
            border_width=0,
            font=self.ui_font,
        )
        clear.place(in_=entry, relx=1.0, x=-6, rely=0.5, anchor="e")
        wrap.entry = entry
        wrap.clear = clear
        return wrap

    def _s_combo(self, parent, **kwargs):
        pal = self._palette()
        defaults = {
            "corner_radius": 8,
            "height": 34,
            "fg_color": pal["sub_surface"],
            "text_color": pal["text_main"],
            "border_width": 1,
            "border_color": pal["border"],
            "button_color": pal["border"],
            "button_hover_color": pal["border_strong"],
            "dropdown_fg_color": pal["panel_bg"],
            "dropdown_hover_color": pal["sub_surface"],
            "dropdown_text_color": pal["text_main"],
            "font": self.ui_font,
            "dropdown_font": self.ui_font,
        }
        if "width" not in kwargs and kwargs.get("values"):
            kwargs["width"] = self._combo_width(kwargs["values"])
        defaults.update(kwargs)
        combo = ctk.CTkComboBox(parent, **defaults)
        self._bind_text_editing(combo)
        return combo

    def _s_choice_combo(self, parent, key, values, readonly=True, **kwargs):
        var = self._stored_choice_var(key + "_var", values)
        return self._s_combo(
            parent,
            variable=var,
            values=list(self.font_family_maps[key + "_var"]),
            state="readonly" if readonly else "normal",
            **kwargs,
        )

    def _s_card(self, parent, padx=14, pady=12):
        pal = self._palette()
        card = ctk.CTkFrame(
            parent,
            corner_radius=12,
            fg_color=pal["panel_bg"],
            border_width=1,
            border_color=pal["border"],
        )
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=padx, pady=pady)
        return card, inner

    def _s_seg(
        self, parent, values, command=None, height=28, font=None, fill_equal=True
    ):
        return _StudioSegmentedBar(
            parent,
            values=values,
            command=command,
            palette=self._palette(),
            font=font or (self.ui_font[0], 12, "bold"),
            height=height,
            fill_equal=fill_equal,
        )

    def _checkbox_sized(self, parent, text, variable, **kwargs):
        pal = self._palette()
        defaults = {
            "checkbox_width": 20,
            "checkbox_height": 20,
            "corner_radius": 6,
            "border_width": 1,
            "fg_color": pal["accent"],
            "hover_color": pal["accent_hover"],
            "border_color": pal["border_strong"],
            "checkmark_color": "#FFFFFF",
            "text_color": pal["text_main"],
            "font": self.ui_font,
        }
        defaults.update(kwargs)
        return ctk.CTkCheckBox(parent, text=text, variable=variable, **defaults)

    def _size_control(self, parent, var, width=48):
        pal = self._palette()
        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        self._s_button(
            wrap,
            "-",
            lambda: self._step_size(var, -2),
            width=26,
            height=26,
            corner_radius=6,
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left", padx=(0, 6))
        entry = self._s_entry(
            wrap,
            textvariable=var,
            width=width,
            height=26,
            justify="center",
            corner_radius=6,
            font=(self.ui_font[0], 12, "bold"),
        )
        entry.pack(side="left")
        ctk.CTkLabel(
            wrap,
            text="px",
            text_color=pal["text_muted"],
            font=(self.ui_font[0], 11),
        ).pack(side="left", padx=(4, 6))
        self._s_button(
            wrap,
            "+",
            lambda: self._step_size(var, 2),
            width=26,
            height=26,
            corner_radius=6,
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left")
        wrap.entry = entry
        return wrap

    def _slider_control(self, parent, var, from_, to_, step, fmt):
        pal = self._palette()
        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        self._s_button(
            wrap,
            "−",
            lambda: self._step_var(var, -step, from_, to_),
            width=24,
            height=24,
            corner_radius=6,
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left")
        slider = ctk.CTkSlider(
            wrap,
            from_=from_,
            to=to_,
            width=96,
            variable=var,
            progress_color=pal["accent"],
            button_color=pal["accent"],
            button_hover_color=pal["accent_hover"],
            fg_color=pal["border_strong"],
        )
        slider.pack(side="left", padx=(4, 4))
        self._s_button(
            wrap,
            "+",
            lambda: self._step_var(var, step, from_, to_),
            width=24,
            height=24,
            corner_radius=6,
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left")
        value = ctk.CTkLabel(
            wrap,
            text="",
            width=44,
            anchor="e",
            text_color=pal["text_muted"],
            font=(self.ui_font[0], 11),
        )
        value.pack(side="left", padx=(6, 0))

        def _sync(*_args):
            value.configure(text=fmt(var.get()))

        var.trace_add("write", _sync)
        _sync()
        wrap.slider = slider
        wrap.value = value
        return wrap

    def _s_inspector_shell(self, page_frame):
        pal = self._palette()
        page_frame.grid_columnconfigure(0, weight=1)
        page_frame.grid_columnconfigure(1, minsize=356)
        page_frame.grid_rowconfigure(0, weight=1)

        center = ctk.CTkFrame(page_frame, fg_color="transparent")
        center.grid(row=0, column=0, sticky="nsew", padx=(18, 12), pady=14)

        drawer = ctk.CTkFrame(
            page_frame,
            width=356,
            corner_radius=0,
            fg_color=pal["panel_bg"],
            border_width=0,
        )
        drawer.grid(row=0, column=1, sticky="nsew")
        drawer.grid_propagate(False)

        # 1px left divider inside drawer
        ctk.CTkFrame(
            drawer, width=1, corner_radius=0, fg_color=pal["border"]
        ).pack(side="left", fill="y")

        right_col = ctk.CTkFrame(drawer, fg_color="transparent")
        right_col.pack(side="left", fill="both", expand=True)

        # The footer and divider are packed first from the bottom so a tall
        # inspector body can never squeeze them out on a short window.
        footer = ctk.CTkFrame(right_col, fg_color="transparent")
        footer.pack(side="bottom", fill="x", padx=16, pady=(12, 16))
        ctk.CTkFrame(
            right_col, height=1, corner_radius=0, fg_color=pal["border"]
        ).pack(side="bottom", fill="x", padx=16)

        # Pages pack their inspector content straight into this frame, so it
        # has to scroll: the output checklist alone is taller than the
        # minimum window, and clipping it hid the footer buttons.
        body = ctk.CTkScrollableFrame(
            right_col,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_button_color=pal["scroll_btn"],
            scrollbar_button_hover_color=pal["scroll_hover"],
        )
        body.pack(fill="both", expand=True, padx=16, pady=(16, 8))
        return center, body, footer

    # --- Top-level UI setup ---
    def setup_ui(self):
        pal = self._palette()
        self.font_family_maps = {}
        self.style_preview_width = 680
        self.style_preview_height = 382
        self._init_shared_vars()

        self.shell = ctk.CTkFrame(self.root, corner_radius=0, fg_color=pal["app_bg"])
        self.shell.pack(fill="both", expand=True)

        self.header = ctk.CTkFrame(
            self.shell, height=56, corner_radius=0, fg_color=pal["panel_bg"]
        )
        self.header.pack(side="top", fill="x")
        self.header.pack_propagate(False)
        self._build_studio_header()
        ctk.CTkFrame(
            self.shell, height=1, corner_radius=0, fg_color=pal["border"]
        ).pack(side="top", fill="x")

        self.stage_host = ctk.CTkFrame(
            self.shell, corner_radius=0, fg_color=pal["app_bg"]
        )
        self.stage_host.pack(fill="both", expand=True)

        for key in ("task", "style", "output", "model", "log", "history", "review"):
            self._studio_pages[key] = ctk.CTkFrame(
                self.stage_host, corner_radius=0, fg_color=pal["app_bg"]
            )

        self.tab1 = self._studio_pages["task"]
        self.style_tab = self._studio_pages["style"]
        self.tab2 = self._studio_pages["output"]
        self.model_tab = self._studio_pages["model"]
        self.tab3 = self._studio_pages["log"]
        self.tab4 = self._studio_pages["history"]
        self.notebook = _StudioNotebookShim(self)

        self._build_task_page()
        self._build_style_page()
        self._build_output_page()
        self._build_model_page()
        self._build_log_page()
        self._build_history_page()
        self._build_review_page()

        self._watch_style_preview()
        self._bind_live_studio_summaries()
        self._select_studio_page("task")
        self.refresh_history()
        self.fetch_bili_seasons_async()

    def _init_shared_vars(self):
        # Stage checkboxes
        self.transcription_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("transcription_enabled", True))
        )
        self.translation_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("translation_enabled", True))
        )
        self.burn_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("burn_enabled", True))
        )
        self.remove_ads_var = tk.BooleanVar(
            value=bool(self.settings.get("remove_ads", False))
        )
        self.remove_sensitive_var = tk.BooleanVar(
            value=bool(self.settings.get("remove_sensitive", False))
        )
        self.upload_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("upload_enabled", True))
        )
        # Source & trim
        self.input_var = tk.StringVar(value=str(self.settings.get("input", "")))
        self.output_dir_var = tk.StringVar(
            value=str(self.settings.get("output_dir", ""))
        )
        self.download_start_var = tk.StringVar(
            value=str(self.settings.get("download_start", "")).strip()
        )
        self.download_end_var = tk.StringVar(
            value=str(self.settings.get("download_end", "")).strip()
        )
        self.cookies_path_var = tk.StringVar(
            value=str(self.settings.get("cookies_path", ""))
        )
        self._stored_choice_var(
            "cookies_var", ["None", "chrome", "safari", "firefox", "edge", "local"]
        )
        # Processing choices
        self._stored_choice_var("quality_var", ["standard", "high", "lossless"])
        self._stored_choice_var("ad_detector_var", ["auto", "visual", "llm"])
        self._stored_choice_var("sensitive_level_var", ["strict", "balanced", "loose"])
        self._stored_choice_var(
            "ad_cut_mode_var", ["auto", "precise", "reencode", "legacy"]
        )
        # Model & translation vars
        current_vendor = str(
            self.settings.get("llm_vendor", self.settings.get("vendor", ""))
        )
        vendors = list(self.vendor_map.keys())
        if current_vendor not in vendors:
            current_vendor = "Alibaba (Bailian)"
        self.vendor_var = tk.StringVar(value=current_vendor)
        self.llm_model_var = tk.StringVar(value=str(self.settings.get("llm_model", "")))
        self.api_key_var = tk.StringVar()
        self.custom_base_url_var = tk.StringVar(
            value=str(self.settings.get("custom_base_url", "")).strip()
        )
        self._init_asr_state()
        self.multilang_var = tk.BooleanVar(
            value=bool(self.settings.get("multilang", False))
        )
        self._stored_choice_var("trans_mode_var", ["balanced", "paraphrase"])
        self._stored_choice_var("style_var", ["auto", "casual", "formal", "edgy"])
        self._stored_choice_var("notes_level_var", NOTES_LEVELS)

        # Style vars
        self._stored_choice_var("layout_var", ["bilingual", "cn", "en"])
        self._stored_choice_var("main_lang_var", ["cn", "en"])
        self.bg_box_var = tk.BooleanVar(value=bool(self.settings.get("bg_box", True)))
        self.note_box_var = tk.BooleanVar(
            value=bool(self.settings.get("note_box", False))
        )
        if "char_pop_mode" not in self.settings and self.settings.get("char_pop"):
            self.settings["char_pop_mode"] = "bounce"
        self.char_pop_fade_var = tk.StringVar(value=str(self.settings.get("char_pop_fade", 120)))
        backdrop_val = str(self.settings.get("preview_backdrop", "dark"))
        if backdrop_val not in PREVIEW_BACKDROPS:
            backdrop_val = "dark"
        self.preview_backdrop_var = tk.StringVar(value=backdrop_val)

        # Output vars
        self.bili_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("bili_enabled", True))
        )
        self.bili_public_var = tk.BooleanVar(
            value=bool(self.settings.get("bili_public", False))
        )
        self.bili_form_title_var = tk.StringVar(value="")
        self._limit_entry(self.bili_form_title_var, 80)
        self.bili_cover_title_var = tk.StringVar(value="")
        self.bili_tags_var = tk.StringVar(value="")
        self.bili_season_var = tk.StringVar(
            value=str(self.settings.get("bili_season", "")).strip() or BILI_SEASON_AUTO
        )
        self.bili_tid_var = tk.StringVar(
            value=str(self.settings.get("bili_tid", "智能识别 (Auto)"))
        )

        self.wechat_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("wechat_enabled", False))
        )
        self.wechat_public_var = tk.BooleanVar(
            value=bool(self.settings.get("wechat_public", False))
        )
        self.wechat_form_title_var = tk.StringVar(value="")
        self._limit_entry(self.wechat_form_title_var, 16)
        self.wechat_cover_title_var = tk.StringVar(value="")
        self.wechat_tags_var = tk.StringVar(value="")
        self.wechat_collection_var = tk.StringVar(
            value=str(self.settings.get("wechat_collection", "")).strip()
            or WECHAT_COLLECTION_AUTO
        )

        self.xhs_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("xhs_enabled", False))
        )
        self.xhs_public_var = tk.BooleanVar(
            value=bool(self.settings.get("xhs_public", False))
        )
        self.xhs_form_title_var = tk.StringVar(value="")
        self._limit_entry(self.xhs_form_title_var, 20)
        self.xhs_tags_var = tk.StringVar(value="")
        self.force_upload_var = tk.BooleanVar(
            value=bool(self.settings.get("force_upload", False))
        )
        self.force_bili_var = tk.BooleanVar(
            value=bool(self.settings.get("force_bili", False))
        )
        self.force_wechat_var = tk.BooleanVar(
            value=bool(self.settings.get("force_wechat", False))
        )
        self.force_xhs_var = tk.BooleanVar(
            value=bool(self.settings.get("force_xhs", False))
        )
        # Draft switches are the same question the uploaders already answer
        # with their `public` flag, asked the other way round: a ticked box
        # saves to that platform's draft box. Mirroring the existing flags
        # keeps one source of truth instead of a second persisted setting.
        self.draft_bili_var = self._inverted_bool_var(self.bili_public_var)
        self.draft_wechat_var = self._inverted_bool_var(self.wechat_public_var)
        self.draft_xhs_var = self._inverted_bool_var(self.xhs_public_var)
        self.draft_vars = {
            "bili": self.draft_bili_var,
            "wechat": self.draft_wechat_var,
            "xhs": self.draft_xhs_var,
        }
        self.draft_all_var = self._group_bool_var(list(self.draft_vars.values()))

        self.gdrive_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("gdrive_enabled", True))
        )
        self.sync_gdrive_var = tk.StringVar(
            value=str(self.settings.get("sync_gdrive", ""))
        )
        self.drive_enabled_vars = {}
        self.drive_dir_vars = {}
        for drive in CLOUD_DRIVES:
            self.drive_enabled_vars[drive] = tk.BooleanVar(
                value=bool(self.settings.get(f"{drive}_enabled", False))
            )
            self.drive_dir_vars[drive] = tk.StringVar(
                value=str(self.settings.get(f"{drive}_sync_dir", "") or "")
            )
        self.prompt_download_var = tk.BooleanVar(
            value=bool(self.settings.get("prompt_download_enabled", False))
        )
        self.prompt_text_var = tk.StringVar(
            value=str(self.settings.get("prompt_download_text", ""))
        )

        # Progress & run state
        self.progress_var = tk.DoubleVar(value=0.0)
        self._run_state = "idle"

    def _inverted_bool_var(self, source):
        """A BooleanVar that reads and writes as the inverse of `source`."""
        mirror = tk.BooleanVar(value=not source.get())
        busy = []

        def _copy(from_var, to_var):
            if busy:
                return
            busy.append(True)
            try:
                to_var.set(not from_var.get())
            finally:
                busy.pop()

        source.trace_add("write", lambda *_a: _copy(source, mirror))
        mirror.trace_add("write", lambda *_a: _copy(mirror, source))
        return mirror

    def _group_bool_var(self, members):
        """An "all platforms" switch over `members`.

        It reads as ticked only while every member is ticked, and clicking it
        writes that one state to all of them.
        """
        group = tk.BooleanVar(value=all(var.get() for var in members))
        busy = []

        def _from_members(*_a):
            if busy:
                return
            busy.append(True)
            try:
                group.set(all(var.get() for var in members))
            finally:
                busy.pop()

        def _from_group(*_a):
            if busy:
                return
            busy.append(True)
            try:
                state = group.get()
                for var in members:
                    var.set(state)
            finally:
                busy.pop()

        for var in members:
            var.trace_add("write", _from_members)
        group.trace_add("write", _from_group)
        return group

    def _build_studio_header(self):
        pal = self._palette()
        left = ctk.CTkFrame(self.header, fg_color="transparent")
        left.pack(side="left", fill="y", padx=(20, 0))

        self.header_brand = ctk.CTkFrame(left, fg_color="transparent")
        self.header_brand.pack(side="left", fill="y")

        logo_path = os.path.join(CURRENT_DIR, "autosub_gui_neon.png")
        if os.path.exists(logo_path):
            try:
                self.header_logo_path = logo_path
                logo = Image.open(logo_path).convert("RGBA").resize((32, 32), Image.LANCZOS)
                self.header_logo = ctk.CTkImage(
                    light_image=logo, dark_image=logo, size=(32, 32)
                )
                ctk.CTkLabel(
                    self.header_brand, image=self.header_logo, text=""
                ).pack(side="left", padx=(0, 10))
            except Exception:
                pass

        ctk.CTkLabel(
            self.header_brand,
            text="AutoSub Pro",
            text_color=pal["text_main"],
            font=(self.ui_font[0], 16, "bold"),
        ).pack(side="left")

        ctk.CTkFrame(
            left, width=1, height=20, corner_radius=0, fg_color=pal["border"]
        ).pack(side="left", padx=16, pady=18)

        # Group 1: 任务 / 日志 / 历史
        g1 = ctk.CTkFrame(
            left, corner_radius=8, fg_color=pal["sub_surface"],
            border_width=1, border_color=pal["border"],
        )
        g1.pack(side="left", pady=11)
        for key, label in (("task", "任务"), ("log", "日志"), ("history", "历史"),
                           ("review", "审阅")):
            btn = ctk.CTkButton(
                g1,
                text=label,
                width=56,
                height=28,
                corner_radius=6,
                border_width=0,
                font=(self.ui_font[0], 13, "bold"),
                command=lambda k=key: self._select_studio_page(k),
            )
            btn.pack(side="left", padx=3, pady=3)
            self._studio_nav_buttons[key] = btn

        ctk.CTkFrame(
            left, width=1, height=16, corner_radius=0, fg_color=pal["border_strong"]
        ).pack(side="left", padx=10, pady=20)

        # Group 2: 样式 / 分发 / 模型
        g2 = ctk.CTkFrame(
            left, corner_radius=8, fg_color=pal["sub_surface"],
            border_width=1, border_color=pal["border"],
        )
        g2.pack(side="left", pady=11)
        for key, label in (("style", "样式"), ("output", "分发"), ("model", "模型")):
            btn = ctk.CTkButton(
                g2,
                text=label,
                width=56,
                height=28,
                corner_radius=6,
                border_width=0,
                font=(self.ui_font[0], 13, "bold"),
                command=lambda k=key: self._select_studio_page(k),
            )
            btn.pack(side="left", padx=3, pady=3)
            self._studio_nav_buttons[key] = btn

        # Right side controls: Meta label + Status Pill + Theme Toggle + Classic Mode Switch
        right = ctk.CTkFrame(self.header, fg_color="transparent")
        right.pack(side="right", fill="y", padx=(0, 20))

        self.ui_mode_btn = self._s_button(
            right,
            "切换经典版",
            lambda: self._switch_ui_mode("classic"),
            width=92,
            height=28,
            font=(self.ui_font[0], 12, "bold"),
        )
        self.ui_mode_btn.pack(side="right", pady=14)

        theme_label = "浅色" if self.studio_theme == "dark" else "深色"
        self.theme_toggle_btn = self._s_button(
            right,
            theme_label,
            self._toggle_studio_theme,
            variant="subtle",
            width=54,
            height=28,
            font=(self.ui_font[0], 12, "bold"),
        )
        self.theme_toggle_btn.pack(side="right", padx=(0, 8), pady=14)

        self.header_status = ctk.CTkLabel(
            right,
            text="空闲待命",
            fg_color=pal["nav_active_bg"],
            text_color=pal["nav_active_fg"],
            corner_radius=12,
            padx=12,
            pady=4,
            font=(self.ui_font[0], 11, "bold"),
        )
        self.header_status.pack(side="right", padx=(0, 10), pady=14)

        self.header_meta_label = ctk.CTkLabel(
            right,
            text="",
            text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        )
        self.header_meta_label.pack(side="right", padx=(0, 12))

    # --- Page 1: Task ---
    def _sync_cookies_path_state(self):
        super()._sync_cookies_path_state()
        entry = getattr(self, "cookies_path_entry", None)
        if entry is None:
            return
        local = self._choice_value("cookies_var") == "local"
        packed = entry.winfo_manager() == "pack"
        if local and not packed:
            entry.pack(side="left", padx=(6, 0))
        elif not local and packed:
            entry.pack_forget()

    def _on_preview_image_motion(self, event):
        self.preview_image_label.configure(cursor="arrow")
        if not getattr(self, "_preview_hovered", False):
            self._preview_hovered = True
            self._refresh_preview_overlay()

    def _on_preview_hover(self, hovered):
        hovered = bool(hovered)
        if getattr(self, "_preview_hovered", False) != hovered:
            self._preview_hovered = hovered
            self._refresh_preview_overlay()

    def _fit_image_to_stage(self, image, size):
        sw, sh = max(2, int(size[0])), max(2, int(size[1]))
        fitted = ImageOps.contain(image, (sw, sh), Image.LANCZOS)
        return ImageOps.pad(fitted, (sw, sh), color=(16, 18, 24))

    def _on_task_stage_configure(self, event):
        w, h = _fit_16_9(event.width, event.height)
        inner = (max(320, w - 4), max(180, h - 4))
        cur_w = self.stage_card.winfo_width()
        cur_h = self.stage_card.winfo_height()
        if abs(w - cur_w) < 2 and abs(h - cur_h) < 2 and inner == self._preview_stage_size:
            return
        self.stage_card.configure(width=w, height=h)
        self._preview_stage_size = inner
        self.preview_view_height = inner[1]
        self._refresh_preview_overlay()

    def _on_style_stage_configure(self, event):
        if event.width < 320 or event.height < 180:
            return
        w, h = _fit_16_9(event.width, event.height)
        cw, ch = max(320, w - 4), max(180, h - 4)
        if (
            abs(cw - self.style_preview_width) < 2
            and abs(ch - self.style_preview_height) < 2
        ):
            return
        self.style_prev_card.configure(width=w, height=h)
        self.style_preview_canvas.configure(width=cw, height=ch)
        self.style_preview_width = cw
        self.style_preview_height = ch
        self._refresh_style_preview()

    def _render_preview_frame_worker(self, source, position, generation):
        frame_path = None
        try:
            fd, frame_path = tempfile.mkstemp(prefix="autosub_preview_", suffix=".jpg")
            os.close(fd)
            tw = max(VIDEO_PREVIEW_WIDTH, int(self._preview_stage_size[0])) // 2 * 2
            th = max(VIDEO_PREVIEW_HEIGHT, int(self._preview_stage_size[1])) // 2 * 2
            cmd = [
                FFMPEG_EXE,
                "-hide_banner",
                "-loglevel", "error",
                "-y",
                "-ss", f"{position:.3f}",
                "-i", source,
                "-frames:v", "1",
                "-vf", f"scale={tw}:{th}:force_original_aspect_ratio=decrease",
                "-q:v", "2",
                "-update", "1",
                frame_path,
            ]
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=35,
                creationflags=CREATE_NO_WINDOW,
            )
            if result.returncode != 0 or not os.path.getsize(frame_path):
                raise ValueError("抽帧失败")
            self.root.after(
                0,
                lambda: self._display_preview_frame(frame_path, generation),
            )
        except Exception as exc:
            message = str(exc)
            self._preview_frame_busy = False
            if frame_path and os.path.exists(frame_path):
                try:
                    os.remove(frame_path)
                except OSError:
                    pass
            self.root.after(
                0,
                lambda: self._preview_frame_failed(message, generation),
            )
            return
        self._preview_frame_busy = False

    def _display_preview_frame(self, frame_path, generation):
        if generation != self.preview_generation:
            self._remove_preview_frame(frame_path)
            return
        try:
            with Image.open(frame_path) as image:
                image = ImageOps.exif_transpose(image).convert("RGB")
                self._preview_raw_image = image.copy()
                fitted = self._fit_image_to_stage(image, self._preview_stage_size)
                fitted.load()
                self._preview_base_image = fitted
            self._refresh_preview_overlay()
            self.preview_status_var.set("")
        except Exception as exc:
            self.preview_status_var.set("画面失败")
            self.log(f"⚠️ 视频画面显示失败: {exc}")
        finally:
            self._remove_preview_frame(frame_path)

    def _player_launch(self, position):
        if self.preview_play_timer is not None:
            try:
                self.root.after_cancel(self.preview_play_timer)
            except Exception:
                pass
            self.preview_play_timer = None
        self._player_kill()
        w = max(VIDEO_PREVIEW_WIDTH, int(self._preview_stage_size[0])) // 2 * 2
        h = max(VIDEO_PREVIEW_HEIGHT, int(self._preview_stage_size[1])) // 2 * 2
        vf = (
            f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=#101218,"
            f"fps={self._player_fps}"
        )
        cmd = [
            FFMPEG_EXE,
            "-hide_banner",
            "-loglevel", "error",
            "-ss", f"{position:.3f}",
            "-i", self.preview_direct_url or self.preview_source,
            "-vf", vf,
            "-f", "image2pipe",
            "-vcodec", "mjpeg",
            "-q:v", "4",
            "-",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as exc:
            self.preview_status_var.set("播放失败")
            self.log(f"⚠️ 视频播放失败: {exc}")
            return
        self._player_proc = proc
        self._audio_launch(self.preview_direct_url or self.preview_source, position)
        self._player_frames = deque()
        self._player_displayed = 0
        self._player_current = None
        self.preview_play_started = time.monotonic()
        self._player_eof = False
        threading.Thread(
            target=self._player_reader, args=(proc,), daemon=True
        ).start()
        self._schedule_display_tick()

    def _show_player_frame(self, data):
        try:
            with Image.open(io.BytesIO(data)) as image:
                image = image.convert("RGB")
                image.load()
                self._preview_raw_image = image.copy()
                if image.size != self._preview_stage_size:
                    image = self._fit_image_to_stage(image, self._preview_stage_size)
                self._preview_base_image = image
                if self._preview_hovered:
                    self._refresh_preview_overlay()
                else:
                    self.preview_photo = ctk.CTkImage(
                        light_image=image,
                        dark_image=image,
                        size=image.size,
                    )
                    self.preview_image_label.configure(image=self.preview_photo, text="")
        except Exception:
            pass

    def _refresh_preview_overlay(self):
        """Composite Option B 2x-supersampled play/pause icon and status badge."""
        size = tuple(getattr(self, "_preview_stage_size", (VIDEO_PREVIEW_WIDTH, VIDEO_PREVIEW_HEIGHT)))
        raw_img = getattr(self, "_preview_raw_image", None)
        has_video = bool(
            raw_img is not None
            or getattr(self, "_preview_base_image", None) is not None
            or self.preview_source
        )
        if raw_img is not None:
            base_img = self._fit_image_to_stage(raw_img, size)
            self._preview_base_image = base_img
        else:
            base_img = getattr(self, "_preview_base_image", None)
            if base_img is None or base_img.size != size:
                base_img = Image.new("RGB", size, (16, 18, 24))

        frame = base_img.convert("RGBA")
        overlay = Image.new("RGBA", frame.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        hovered = bool(getattr(self, "_preview_hovered", False))
        cx, cy = frame.width // 2, frame.height // 2

        if has_video and (not self.preview_playing or hovered):
            disc_hi = Image.new("RGBA", (144, 144), (0, 0, 0, 0))
            dhi = ImageDraw.Draw(disc_hi)
            if hovered and not self.preview_playing:
                fill_rgba = (37, 99, 235, 224)
            elif hovered and self.preview_playing:
                fill_rgba = (16, 18, 24, 198)
            else:
                fill_rgba = (16, 18, 24, 178)
            dhi.ellipse(
                [12, 12, 132, 132],
                fill=fill_rgba,
                outline=(255, 255, 255, 110 if hovered else 76),
                width=4,
            )
            if self.preview_playing:
                dhi.rounded_rectangle([52, 46, 65, 98], radius=4, fill=(255, 255, 255, 255))
                dhi.rounded_rectangle([79, 46, 92, 98], radius=4, fill=(255, 255, 255, 255))
            else:
                dhi.polygon(
                    [(56, 46), (56, 98), (100, 72)],
                    fill=(255, 255, 255, 255),
                )
            disc_sm = disc_hi.resize((72, 72), Image.LANCZOS)
            overlay.alpha_composite(disc_sm, (cx - 36, cy - 36))

            if hovered:
                cap = "点击暂停" if self.preview_playing else "点击播放"
                font = self._status_font()
                box = draw.textbbox((0, 0), cap, font=font)
                tw, th = box[2] - box[0], box[3] - box[1]
                pad_x, pad_y = 10, 5
                pill_w, pill_h = tw + pad_x * 2, th + pad_y * 2
                px, py = cx - pill_w // 2, cy + 42
                draw.rounded_rectangle(
                    [px, py, px + pill_w, py + pill_h],
                    radius=pill_h // 2,
                    fill=(16, 18, 24, 204),
                )
                draw.text(
                    (px + pad_x - box[0], py + pad_y - box[1]),
                    cap,
                    font=font,
                    fill=(243, 244, 246, 255),
                )

        status = self.preview_status_var.get().strip()
        if status:
            font = self._status_font()
            box = draw.textbbox((0, 0), status, font=font)
            tw, th = box[2] - box[0], box[3] - box[1]
            pad_x, pad_y = 10, 5
            pill_w, pill_h = tw + pad_x * 2, th + pad_y * 2
            draw.rounded_rectangle(
                [12, 10, 12 + pill_w, 10 + pill_h],
                radius=6,
                fill=(16, 18, 24, 204),
            )
            draw.text(
                (12 + pad_x - box[0], 10 + pad_y - box[1]),
                status,
                font=font,
                fill=(243, 244, 246, 255),
            )

        composed = Image.alpha_composite(frame, overlay).convert("RGB")
        self.preview_photo = ctk.CTkImage(
            light_image=composed, dark_image=composed, size=size
        )
        self.preview_image_label.configure(image=self.preview_photo, text="")

    def _build_task_page(self):
        pal = self._palette()
        center, body, footer = self._s_inspector_shell(self._studio_pages["task"])

        # Top unified source bar
        src_card, src_in = self._s_card(center, padx=12, pady=8)
        src_card.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            src_in, text="输入", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left", padx=(2, 8))
        input_wrap = self._s_text_entry(src_in, self.input_var, width=420)
        self.input_entry = input_wrap.entry
        input_wrap.pack(side="left", fill="x", expand=True)
        self._s_button(
            src_in, "选择文件", self.browse_video, width=88, height=34
        ).pack(side="left", padx=(8, 8))

        ctk.CTkLabel(
            src_in, text="Cookies", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        ).pack(side="left", padx=(0, 6))
        self.cookies_combo = self._s_combo(
            src_in,
            variable=self.cookies_var,
            values=list(self.font_family_maps["cookies_var"]),
            state="readonly",
            width=96,
        )
        self.cookies_combo.pack(side="left")
        self.cookies_path_entry = self._s_text_entry(
            src_in, self.cookies_path_var, width=130
        )
        self.cookies_path_entry.pack(side="left", padx=(6, 0))
        self._sync_cookies_path_state()
        self.cookies_var.trace_add("write", self._on_cookies_mode_change)

        # Prompt-guided partial download row: analyse captions first, fetch
        # only the matching sections.
        pd_card, pd_in = self._s_card(center, padx=12, pady=8)
        pd_card.pack(fill="x", pady=(0, 12))
        self._checkbox_sized(
            pd_in, "按 Prompt 仅下载相关片段", self.prompt_download_var,
            checkbox_width=16, checkbox_height=16, font=(self.ui_font[0], 12),
        ).pack(side="left")
        self._s_text_entry(
            pd_in, self.prompt_text_var, width=360,
            placeholder_text="例：只保留谈论 Palantir 股票与估值的部分",
        ).pack(side="left", padx=(10, 0), fill="x", expand=True)
        self._s_button(
            pd_in, "预览选段", self._preview_prompt_ranges, width=76,
        ).pack(side="left", padx=(8, 0))
        self.prompt_ranges = []
        self._prompt_active = 0
        self.prompt_slow_accepted = False
        self.prompt_range_frame = ctk.CTkFrame(pd_card, fg_color="transparent")
        self.prompt_range_frame._pack_opts = {"fill": "x", "padx": 12, "pady": (0, 10)}

        # Hero 16:9 dark preview stage (locked 16:9 container filling available stage)
        self._preview_stage_size = (VIDEO_PREVIEW_WIDTH, VIDEO_PREVIEW_HEIGHT)
        self._preview_raw_image = None
        self._preview_hovered = False
        self.stage_host = ctk.CTkFrame(center, fg_color="transparent")
        self.stage_host.pack(fill="both", expand=True, pady=(0, 12))
        self.stage_card = ctk.CTkFrame(
            self.stage_host,
            width=VIDEO_PREVIEW_WIDTH + 4,
            height=VIDEO_PREVIEW_HEIGHT + 4,
            corner_radius=12,
            fg_color="#101218",
            border_width=1,
            border_color=pal["border"],
        )
        self.stage_card.pack_propagate(False)
        self.stage_card.place(relx=0.5, rely=0.5, anchor="center")

        self.preview_view_height = VIDEO_PREVIEW_HEIGHT
        self.preview_image_label = ctk.CTkLabel(
            self.stage_card,
            text="",
            width=VIDEO_PREVIEW_WIDTH,
            height=VIDEO_PREVIEW_HEIGHT,
            corner_radius=10,
            fg_color="#101218",
            cursor="arrow",
        )
        self.preview_image_label.pack(fill="both", expand=True, padx=2, pady=2)
        self.preview_status_var = tk.StringVar(value="")
        self.preview_status_var.trace_add(
            "write", lambda *_a: self._refresh_preview_overlay()
        )
        self._preview_base_image = None
        self.preview_image_label.bind("<Button-1>", self._on_preview_image_click)
        self.preview_image_label.bind("<Motion>", self._on_preview_image_motion)
        self.preview_image_label.bind("<Enter>", lambda _e: self._on_preview_hover(True))
        self.preview_image_label.bind("<Leave>", lambda _e: self._on_preview_hover(False))
        self.stage_host.bind("<Configure>", self._on_task_stage_configure)

        # Integrated trimmer dock
        trim_card, trim_in = self._s_card(center, padx=14, pady=10)
        trim_card.pack(fill="x", pady=(0, 12))
        self.preview_position_var = tk.StringVar(value="00:00:00")
        self.preview_duration_var = tk.StringVar(value="00:00:00")
        self.video_range = StudioVideoRangeSelector(
            trim_in,
            on_position=self._on_preview_position,
            on_range=self._on_preview_range,
            on_toggle=self.toggle_preview_play,
            on_clear=self.clear_preview_range,
            on_extra_pick=self._on_timeline_extra_pick,
            palette=pal,
            theme=self.studio_theme,
            font_family=self.ui_font[0],
            on_update=self._refresh_trim_duration_label,
        )
        self.video_range.canvas.pack(fill="x")
        # The trim stage is built lazily; restore any prompt sections on it.
        if getattr(self, "prompt_ranges", None):
            self.video_range.set_ranges(self.prompt_ranges, self._prompt_active)

        trim_row = ctk.CTkFrame(trim_in, fg_color="transparent")
        trim_row.pack(fill="x", pady=(6, 0))
        ctk.CTkLabel(
            trim_row, text="入点", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        ).pack(side="left")
        self.download_start_entry = self._s_entry(
            trim_row,
            textvariable=self.download_start_var,
            width=96,
            height=28,
            placeholder_text="00:01:30",
        )
        self.download_start_entry.pack(side="left", padx=(6, 12))
        ctk.CTkLabel(
            trim_row, text="出点", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        ).pack(side="left")
        self.download_end_entry = self._s_entry(
            trim_row,
            textvariable=self.download_end_var,
            width=96,
            height=28,
            placeholder_text="00:03:00",
        )
        self.download_end_entry.pack(side="left", padx=(6, 12))
        self.trim_duration_label = ctk.CTkLabel(
            trim_row,
            text="",
            text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        )
        self.trim_duration_label.pack(side="left", padx=(4, 0))
        self._s_button(
            trim_row, "清除选区", self.clear_preview_range, width=84, height=28,
            font=(self.ui_font[0], 12),
        ).pack(side="right")

        ctk.CTkFrame(
            trim_row, width=1, height=18, corner_radius=0, fg_color=pal["border"]
        ).pack(side="right", padx=(10, 10))
        vol_wrap = ctk.CTkFrame(trim_row, fg_color="transparent")
        vol_wrap.pack(side="right")
        self.preview_mute_btn = self._s_button(
            vol_wrap,
            "声音",
            self._toggle_preview_mute,
            variant="subtle",
            width=48,
            height=26,
            corner_radius=6,
            font=(self.ui_font[0], 11, "bold"),
        )
        self.preview_mute_btn.pack(side="left", padx=(0, 6))
        self.preview_volume_slider = ctk.CTkSlider(
            vol_wrap,
            from_=0,
            to=100,
            width=88,
            height=16,
            variable=self.preview_volume_var,
            command=self._on_preview_volume_change,
            progress_color=pal["accent"],
            button_color=pal["accent"],
            button_hover_color=pal["accent_hover"],
            fg_color=pal["border_strong"],
        )
        self.preview_volume_slider.pack(side="left")
        self.preview_volume_label = ctk.CTkLabel(
            vol_wrap,
            text="80%",
            width=34,
            anchor="e",
            text_color=pal["text_muted"],
            font=(self.ui_font[0], 11),
        )
        self.preview_volume_label.pack(side="left", padx=(4, 0))
        self._sync_preview_volume_ui()

        self.download_start_var.trace_add("write", self._sync_preview_range_from_inputs)
        self.download_end_var.trace_add("write", self._sync_preview_range_from_inputs)
        self.input_var.trace_add("write", self._queue_preview_load)
        self.input_entry.bind(
            "<FocusIn>",
            lambda _e: setattr(self, "_input_interacted", True),
            add="+",
        )

        # Quick target summary bar
        sum_card, sum_in = self._s_card(center, padx=14, pady=9)
        sum_card.pack(fill="x")
        ctk.CTkLabel(
            sum_in, text="输出目标", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left", padx=(0, 10))
        self.task_targets_chips = ctk.CTkFrame(sum_in, fg_color="transparent")
        self.task_targets_chips.pack(side="left", fill="x", expand=True)
        self.task_targets_label = ctk.CTkLabel(
            sum_in,
            text="",
            text_color=pal["text_main"],
            font=(self.ui_font[0], 12),
        )
        ctk.CTkButton(
            sum_in,
            text="前往平台分发",
            width=96,
            height=26,
            fg_color="transparent",
            hover_color=pal["sub_surface"],
            text_color=pal["nav_active_fg"],
            font=(self.ui_font[0], 12, "bold"),
            command=lambda: self._select_studio_page("output"),
        ).pack(side="right")

        # Right Inspector: Pipeline switches + Quality + Conditional Cut Strategy
        insp_scroll = body

        hdr = ctk.CTkFrame(insp_scroll, fg_color="transparent")
        hdr.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(
            hdr, text="流水线清单", text_color=pal["text_main"],
            font=(self.ui_font[0], 14, "bold"),
        ).pack(side="left")
        self.stage_count_label = ctk.CTkLabel(
            hdr, text="", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        )
        self.stage_count_label.pack(side="right")

        stage_defs = (
            ("transcription", "语音转录", self.transcription_enabled_var),
            ("translation", "AI 翻译", self.translation_enabled_var),
            ("burn", "字幕烧制", self.burn_enabled_var),
            ("remove_ads", "剪除广告", self.remove_ads_var),
            ("remove_sensitive", "剪除敏感", self.remove_sensitive_var),
            ("upload", "自动上传", self.upload_enabled_var),
        )
        for key, label, var in stage_defs:
            row = ctk.CTkFrame(
                insp_scroll,
                height=42,
                corner_radius=9,
                fg_color=pal["sub_surface"],
                border_width=1,
                border_color=pal["border"],
            )
            row.pack(fill="x", pady=(0, 6))
            row.pack_propagate(False)
            sw = _StudioToggleSwitch(
                row,
                variable=var,
                text=label,
                palette=pal,
                theme=self.studio_theme,
                surface_bg=pal["sub_surface"],
                font=(self.ui_font[0], 13, "bold"),
            )
            sw.pack(side="left", padx=10)
            tag_lbl = ctk.CTkLabel(
                row, text="", text_color=pal["text_muted"],
                font=(self.ui_font[0], 11),
            )
            tag_lbl.pack(side="right", padx=10)
            row.bind("<Button-1>", sw._toggle, add="+")
            tag_lbl.bind("<Button-1>", sw._toggle, add="+")
            self._studio_stage_rows[key] = (row, sw, tag_lbl, var)
            var.trace_add("write", lambda *_a: self._sync_studio_task_inspector())

        # Output quality segmented control
        ctk.CTkLabel(
            insp_scroll, text="输出画质", text_color=pal["text_main"],
            font=(self.ui_font[0], 13, "bold"),
        ).pack(anchor="w", pady=(8, 6))
        q_labels = list(self.font_family_maps["quality_var"])
        self.quality_seg = self._s_seg(
            insp_scroll,
            values=q_labels,
            command=self._on_studio_quality_seg,
            height=30,
        )
        self.quality_seg.pack(fill="x")
        self.quality_seg.set(self.quality_var.get())
        self.quality_var.trace_add("write", lambda *_a: self._sync_quality_seg_from_var())

        # Conditional Cut Strategy frame
        self.cut_strategy_frame = ctk.CTkFrame(
            insp_scroll,
            corner_radius=10,
            fg_color=pal["sub_surface"],
            border_width=1,
            border_color=pal["border"],
        )
        cs_in = ctk.CTkFrame(self.cut_strategy_frame, fg_color="transparent")
        cs_in.pack(fill="both", expand=True, padx=12, pady=10)
        ctk.CTkLabel(
            cs_in, text="剪辑策略", text_color=pal["text_main"],
            font=(self.ui_font[0], 13, "bold"),
        ).pack(anchor="w", pady=(0, 6))
        for lbl_txt, key, vals in (
            ("广告检测", "ad_detector", ["auto", "visual", "llm"]),
            ("政审标准", "sensitive_level", ["strict", "balanced", "loose"]),
            ("剪切方式", "ad_cut_mode", ["auto", "precise", "reencode", "legacy"]),
        ):
            r = ctk.CTkFrame(cs_in, fg_color="transparent")
            r.pack(fill="x", pady=3)
            ctk.CTkLabel(
                r, text=lbl_txt, text_color=pal["text_muted"],
                font=(self.ui_font[0], 12),
            ).pack(side="left")
            self._s_choice_combo(r, key, vals, width=164, height=30).pack(side="right")

        # Sticky Footer
        self.start_btn = self._s_button(
            footer,
            "开始处理",
            self._run_or_pause,
            variant="primary",
            height=42,
            corner_radius=9,
            font=(self.ui_font[0], 14, "bold"),
        )
        self.start_btn.pack(fill="x", pady=(0, 8))
        btn_row = ctk.CTkFrame(footer, fg_color="transparent")
        btn_row.pack(fill="x")
        btn_row.grid_columnconfigure(0, weight=1)
        btn_row.grid_columnconfigure(1, weight=1)
        self.stop_btn = self._s_button(
            btn_row, "中止", self.stop_process, variant="subtle", state="disabled",
            height=34, font=(self.ui_font[0], 13, "bold"),
        )
        self.stop_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self._s_button(
            btn_row, "保存设置", self.save_settings, height=34,
            font=(self.ui_font[0], 13, "bold"),
        ).grid(row=0, column=1, sticky="ew", padx=(4, 0))

        self._sync_studio_task_inspector()
        self._refresh_preview_overlay()

    def _sync_preview_volume_ui(self):
        super()._sync_preview_volume_ui()
        btn = getattr(self, "preview_mute_btn", None)
        if btn is None:
            return
        pal = self._palette()
        muted = bool(self.preview_muted_var.get())
        try:
            vol = float(self.preview_volume_var.get())
        except (TypeError, ValueError):
            vol = 80.0
        eff_muted = muted or vol <= 0.5
        if eff_muted:
            btn.configure(
                fg_color=pal["danger_bg"],
                hover_color=pal["danger_bg"],
                text_color=pal["danger_fg"],
                border_color=pal["danger_border"],
            )
        else:
            btn.configure(
                fg_color=pal["sub_surface"],
                hover_color=pal["border"],
                text_color=pal["text_main"],
                border_color=pal["border"],
            )

    def _refresh_trim_duration_label(self):
        if not hasattr(self, "trim_duration_label"):
            return
        duration = getattr(self.video_range, "duration", 0.0)
        if duration <= 0:
            self.trim_duration_label.configure(text="")
            return
        span = max(0.0, self.video_range.end - self.video_range.start)
        text = format_preview_time(span)
        if span < 3600 and text.startswith("00:"):
            text = text[3:]
        self.trim_duration_label.configure(text=f"片段时长 {text}")

    def _on_studio_quality_seg(self, value):
        if self.quality_var.get() != value:
            self.quality_var.set(value)

    def _sync_quality_seg_from_var(self):
        val = self.quality_var.get()
        if hasattr(self, "quality_seg") and self.quality_seg.get() != val:
            self.quality_seg.set(val)
        self._sync_studio_task_inspector()

    def _sync_studio_task_inspector(self):
        pal = self._palette()
        enabled_count = 0
        asr_cat = (
            self.asr_category_var.get()
            if hasattr(self, "asr_category_var")
            else "local"
        )
        if asr_cat == "local_srt":
            sub_p = self.local_subtitle_var.get().strip() if hasattr(self, "local_subtitle_var") else ""
            asr_summary = f"本地字幕 · {os.path.basename(sub_p)}" if sub_p else "本地字幕（未选择）"
        elif asr_cat == "source":
            asr_summary = "源字幕"
        elif asr_cat == "cloud":
            asr_summary = (
                self.cloud_asr_model_var.get().strip()
                if hasattr(self, "cloud_asr_model_var")
                else "云端模型"
            )
        else:
            asr_summary = (
                self.local_asr_model_var.get().strip()
                if hasattr(self, "local_asr_model_var")
                else (self.whisper_var.get() if hasattr(self, "whisper_var") else "large-v2")
            )
        summaries = {
            "transcription": (
                asr_summary,
                "已跳过",
            ),
            "translation": (
                f"{self.llm_model_var.get() or 'glm-5.2'} · {self.trans_mode_var.get()}",
                "已跳过",
            ),
            "burn": (
                f"{self.layout_var.get()} · {self.quality_var.get()}",
                "仅输出 SRT",
            ),
            "remove_ads": ("自动检测", "关闭"),
            "remove_sensitive": (
                self.sensitive_level_var.get()
                if hasattr(self, "sensitive_level_var")
                else "平衡",
                "关闭",
            ),
            "upload": (self._studio_upload_count_text(), "仅本地"),
        }
        for key, (row, sw, tag_lbl, var) in self._studio_stage_rows.items():
            on = bool(var.get())
            if on:
                enabled_count += 1
            on_txt, off_txt = summaries.get(key, ("开启", "关闭"))
            row_bg = self._active_card_bg() if on else pal["sub_surface"]
            tag_lbl.configure(
                text=on_txt if on else off_txt,
                text_color=pal["text_main"] if on else pal["text_muted"],
            )
            row.configure(
                border_color=pal["accent"] if on else pal["border"],
                fg_color=row_bg,
            )
            sw.configure(
                text_color=pal["text_main"] if on else pal["text_muted"],
                surface_bg=row_bg,
            )

        if hasattr(self, "stage_count_label"):
            self.stage_count_label.configure(text=f"已启用 {enabled_count} 项")
        if hasattr(self, "start_btn") and getattr(self, "_run_state", "idle") == "idle":
            self.start_btn.configure(text=f"开始处理 · {enabled_count} 个环节")

        show_cut = bool(self.remove_ads_var.get() or self.remove_sensitive_var.get())
        if hasattr(self, "cut_strategy_frame"):
            packed = self.cut_strategy_frame.winfo_manager() == "pack"
            if show_cut and not packed:
                self.cut_strategy_frame.pack(fill="x", pady=(10, 0))
            elif not show_cut and packed:
                self.cut_strategy_frame.pack_forget()

        if hasattr(self, "task_targets_chips"):
            parts = []
            if self.bili_enabled_var.get():
                parts.append("Bilibili · " + ("公开" if self.bili_public_var.get() else "草稿"))
            if self.wechat_enabled_var.get():
                parts.append("微信视频号 · " + ("公开" if self.wechat_public_var.get() else "草稿"))
            if self.xhs_enabled_var.get():
                parts.append("小红书 · " + ("公开" if self.xhs_public_var.get() else "草稿"))
            if self.gdrive_enabled_var.get():
                parts.append("Google Drive · 同步")
            for drive in CLOUD_DRIVES:
                if self.drive_enabled_vars[drive].get():
                    parts.append(f"{CLOUD_DRIVE_NAMES[drive]} · 同步")
            for child in self.task_targets_chips.winfo_children():
                child.destroy()
            display_parts = parts or ["仅本地保存"]
            for p_txt in display_parts:
                chip = ctk.CTkFrame(
                    self.task_targets_chips,
                    corner_radius=12,
                    fg_color=pal["sub_surface"],
                    border_width=1,
                    border_color=pal["border"],
                )
                chip.pack(side="left", padx=(0, 6))
                ctk.CTkLabel(
                    chip,
                    text=p_txt,
                    text_color=pal["text_main"] if parts else pal["text_muted"],
                    font=(self.ui_font[0], 11, "bold"),
                ).pack(padx=10, pady=2)
            self.task_targets_label.configure(text="   |   ".join(display_parts))

    def _studio_upload_count_text(self):
        cnt = sum(
            1
            for var in (
                self.bili_enabled_var,
                self.wechat_enabled_var,
                self.xhs_enabled_var,
                self.gdrive_enabled_var,
                *self.drive_enabled_vars.values(),
            )
            if var.get()
        )
        return f"{cnt} 个平台" if cnt else "未选平台"

    # --- Page 2: Style ---
    def _range_button(self, parent, text, command, width):
        return self._s_button(parent, text, command, width=width, height=28)

    def _range_entry(self, parent, var, width):
        return self._s_text_entry(parent, var, width=width)

    def _range_label(self, parent, text):
        return ctk.CTkLabel(
            parent, text=text, text_color=self._palette()["text_muted"],
            font=(self.ui_font[0], 11),
        )
    def _build_style_page(self):
        pal = self._palette()
        center, body, footer = self._s_inspector_shell(self._studio_pages["style"])

        # Top preset & backdrop bar
        top_card, top_in = self._s_card(center, padx=14, pady=10)
        top_card.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            top_in, text="预设", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left", padx=(0, 8))
        self._studio_preset_buttons = {}
        for key, spec in STUDIO_STYLE_PRESETS.items():
            btn = self._s_button(
                top_in,
                spec["label"],
                lambda k=key: self._apply_style_preset(k),
                variant="active" if key == self._studio_active_preset else "subtle",
                height=30,
                font=(self.ui_font[0], 12, "bold"),
            )
            btn.pack(side="left", padx=(0, 6))
            self._studio_preset_buttons[key] = btn

        self.preview_backdrop_switch = self._s_seg(
            top_in,
            values=list(PREVIEW_BACKDROP_LABELS.values()),
            command=self._on_preview_backdrop_change,
            height=26,
            fill_equal=False,
        )
        self.preview_backdrop_switch.pack(side="right")
        self.preview_backdrop_switch.set(
            PREVIEW_BACKDROP_LABELS[self.preview_backdrop_var.get()]
        )

        # Hero 16:9 preview canvas
        self.style_prev_host = ctk.CTkFrame(center, fg_color="transparent")
        self.style_prev_host.pack(fill="both", expand=True, pady=(0, 12))
        self.style_prev_card = ctk.CTkFrame(
            self.style_prev_host,
            width=684,
            height=386,
            corner_radius=12,
            fg_color="#101218",
            border_width=1,
            border_color=pal["border"],
        )
        self.style_prev_card.pack_propagate(False)
        self.style_prev_card.place(relx=0.5, rely=0.5, anchor="center")
        self.style_preview_canvas = tk.Canvas(
            self.style_prev_card,
            width=680,
            height=382,
            highlightthickness=0,
            bg="#101218",
        )
        self.style_preview_canvas.pack(fill="both", expand=True, padx=2, pady=2)
        self.style_prev_host.bind("<Configure>", self._on_style_stage_configure)

        # Bottom 4-track summary strip
        strip_card, strip_in = self._s_card(center, padx=14, pady=10)
        strip_card.pack(fill="x")
        strip_in.grid_columnconfigure((0, 1, 2, 3), weight=1)
        self._studio_track_summary_labels = {}
        for col, (pfx, title) in enumerate(
            (("cn", "中文字幕"), ("en", "英文字幕"), ("jp", "日文字幕"), ("note", "术语注释"))
        ):
            cell = ctk.CTkFrame(strip_in, fg_color="transparent")
            cell.grid(row=0, column=col, sticky="ew", padx=4)
            ctk.CTkLabel(
                cell, text=title, text_color=pal["text_muted"],
                font=(self.ui_font[0], 11, "bold"),
            ).pack(anchor="w")
            lbl = ctk.CTkLabel(
                cell, text="", text_color=pal["text_main"],
                font=(self.ui_font[0], 12, "bold"),
            )
            lbl.pack(anchor="w")
            self._studio_track_summary_labels[pfx] = lbl

        # Right Inspector: scrollable interior
        scroll = body

        # Layout & Main Language
        ctk.CTkLabel(
            scroll, text="布局模式", text_color=pal["text_main"],
            font=(self.ui_font[0], 13, "bold"),
        ).pack(anchor="w", pady=(0, 6))
        layout_vals = list(self.font_family_maps["layout_var"])
        self.style_layout_seg = self._s_seg(
            scroll,
            values=layout_vals,
            command=lambda v: self.layout_var.set(v),
            height=28,
        )
        self.style_layout_seg.pack(fill="x", pady=(0, 8))
        self.style_layout_seg.set(self.layout_var.get())

        main_row = ctk.CTkFrame(scroll, fg_color="transparent")
        main_row.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            main_row, text="首选语言", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left")
        main_vals = list(self.font_family_maps["main_lang_var"])
        self.style_main_seg = self._s_seg(
            main_row,
            values=main_vals,
            command=lambda v: self.main_lang_var.set(v),
            height=26,
            fill_equal=False,
        )
        self.style_main_seg.pack(side="right")
        self.style_main_seg.set(self.main_lang_var.get())

        # Track Switcher + 4 Track Frames
        ctk.CTkLabel(
            scroll, text="轨道属性", text_color=pal["text_main"],
            font=(self.ui_font[0], 13, "bold"),
        ).pack(anchor="w", pady=(0, 6))
        self.track_seg = self._s_seg(
            scroll,
            values=["中文", "英文", "日文", "注释"],
            command=self._on_studio_track_switch,
            height=28,
        )
        self.track_seg.pack(fill="x", pady=(0, 8))
        self.track_seg.set("中文")

        track_host = ctk.CTkFrame(
            scroll, corner_radius=10, fg_color=pal["sub_surface"],
            border_width=1, border_color=pal["border"],
        )
        track_host.pack(fill="x", pady=(0, 12))

        cn_choices, cn_map = system_font_choices("cn", self.settings.get("cn_font", "STKaiti"))
        en_choices, en_map = system_font_choices("en", self.settings.get("en_font", "Calibri"))
        en_module = ass_module()
        if en_module is not None:
            en_choices = [EN_FONT_AUTO_LABEL] + list(en_choices)
            en_map = {EN_FONT_AUTO_LABEL: en_module.EN_FONT_AUTO, **en_map}
        jp_choices, jp_map = system_font_choices("jp", self.settings.get("jp_font", "Hiragino Maru Gothic ProN"))
        note_choices, note_map = system_font_choices(
            "cn", self.settings.get("note_font") or self.settings.get("cn_font", "STKaiti")
        )
        color_values = [c for c in STYLE_COLOR_CHOICES if c in ass_color_map()] or list(ass_color_map())
        color_map = {COLOR_LABELS.get(c, c): c for c in color_values}
        color_choices = list(color_map)

        for pfx, f_choices, f_map in (
            ("cn", cn_choices, cn_map),
            ("en", en_choices, en_map),
            ("jp", jp_choices, jp_map),
            ("note", note_choices, note_map),
        ):
            self._studio_track_frames[pfx] = self._build_studio_track_card(
                track_host, pfx, f_choices, f_map, color_choices, color_map
            )
        self._on_studio_track_switch("中文")

        # Background Boxes & Offsets
        ctk.CTkLabel(
            scroll, text="背景框与位置", text_color=pal["text_main"],
            font=(self.ui_font[0], 13, "bold"),
        ).pack(anchor="w", pady=(0, 6))
        pos_row = ctk.CTkFrame(scroll, fg_color="transparent")
        pos_row.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(
            pos_row, text="字幕位置", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        ).pack(side="left")
        self._s_choice_combo(pos_row, "sub_position", list(SUB_POSITIONS), width=76).pack(
            side="left", padx=(4, 0)
        )
        box_values = list(ass_box_color_map()) or ["Black"]
        box_map = {BOX_COLOR_LABELS.get(c, c): c for c in box_values}
        box_choices = [BOX_NONE_LABEL] + list(box_map)
        box_full_map = {BOX_NONE_LABEL: "", **box_map}

        self._build_studio_box_card(
            scroll, "字幕背景框", self.bg_box_var,
            "bg_opacity", 81, "bg_color", box_map,
            "sub_border_color", box_choices, box_full_map,
            "sub_bottom", (SUB_BOTTOM_MIN, SUB_BOTTOM_MAX),
            _clamp_sub_bottom, SUB_BOTTOM_DEFAULT, "距边缘",
        )
        self._build_studio_box_card(
            scroll, "注释背景框", self.note_box_var,
            "note_box_opacity", 62, "note_box_color", box_map,
            "note_border_color", box_choices, box_full_map,
            "note_top", (NOTE_TOP_MIN, NOTE_TOP_MAX),
            _clamp_note_top, NOTE_TOP_DEFAULT, "距边缘",
        )
        self._init_sub_offsets()
        self._bind_sub_position_offsets()

        # Per-character pop-in reveal: toggle plus the two timing knobs.
        ctk.CTkLabel(
            scroll, text="逐字弹出", text_color=pal["text_main"],
            font=(self.ui_font[0], 13, "bold"),
        ).pack(anchor="w", pady=(14, 6))
        pop_row = ctk.CTkFrame(scroll, fg_color="transparent")
        pop_row.pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            pop_row, text="效果", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        ).pack(side="left")
        self._s_choice_combo(pop_row, "char_pop_mode", ["off", "bounce", "fade"], width=76).pack(
            side="left", padx=(4, 12)
        )
        ctk.CTkLabel(
            pop_row, text="弹出", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        ).pack(side="left", padx=(0, 4))
        self._s_entry(pop_row, textvariable=self.char_pop_fade_var, width=56).pack(side="left")
        ctk.CTkLabel(
            pop_row, text="ms", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        ).pack(side="left", padx=(4, 0))

        # Sticky Footer
        self._s_button(
            footer, "保存样式配置", self.save_settings, variant="primary",
            height=42, corner_radius=9, font=(self.ui_font[0], 14, "bold"),
        ).pack(fill="x", pady=(0, 8))
        self._s_button(
            footer, "返回新建任务", lambda: self._select_studio_page("task"),
            height=34, font=(self.ui_font[0], 13, "bold"),
        ).pack(fill="x")

    def _build_studio_track_card(self, host, prefix, font_choices, font_map, color_choices, color_map):
        pal = self._palette()
        frame = ctk.CTkFrame(host, fg_color="transparent")
        inner = ctk.CTkFrame(frame, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=12, pady=10)

        self._stored_choice_var(prefix + "_font_var", font_choices, font_map)
        r1 = ctk.CTkFrame(inner, fg_color="transparent")
        r1.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(r1, text="字体", text_color=pal["text_muted"], font=(self.ui_font[0], 12)).pack(side="left")
        if prefix == "en":
            self.en_font_hint = ctk.CTkLabel(
                r1, text="", text_color=pal["text_muted"],
                font=(self.ui_font[0], 11),
            )
            self.en_font_hint.pack(side="right", padx=(0, 8))
            self.cn_font_var.trace_add("write", lambda *_a: self._sync_en_font_hint())
            self.en_font_var.trace_add("write", lambda *_a: self._sync_en_font_hint())
        self._s_combo(
            r1, variable=getattr(self, prefix + "_font_var"),
            values=font_choices, width=210, height=30,
        ).pack(side="right")
        if prefix == "en":
            self._sync_en_font_hint()

        stored_size = str(self.settings.get(prefix + "_size", "")).strip()
        if not stored_size and prefix == "note":
            try:
                cn_size = float(self.settings.get("cn_size", 60))
            except (TypeError, ValueError):
                cn_size = 60.0
            stored_size = str(max(16, int(cn_size * 0.52)))
        size_var = tk.StringVar(value=stored_size)
        setattr(self, prefix + "_size_var", size_var)
        r2 = ctk.CTkFrame(inner, fg_color="transparent")
        r2.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(r2, text="字号", text_color=pal["text_muted"], font=(self.ui_font[0], 12)).pack(side="left")
        self._size_control(r2, size_var).pack(side="right")

        type_var = tk.StringVar(value=self._normalized_type(prefix))
        setattr(self, prefix + "_type_var", type_var)
        type_row = ctk.CTkFrame(inner, fg_color="transparent")
        type_row.pack(fill="x", pady=(0, 8))
        type_checks = {}
        type_btns = {}
        for idx, key in enumerate(SUBTITLE_TYPE_VALUES):
            type_row.grid_columnconfigure(idx, weight=1, uniform="tbtn")
            var = tk.BooleanVar(value=key in type_var.get().split("+"))
            type_checks[key] = var
            btn = ctk.CTkButton(
                type_row,
                text=TYPE_LABELS[key],
                height=26,
                corner_radius=6,
                border_width=1,
                font=(self.ui_font[0], 11, "bold"),
                command=lambda k=key, p=prefix: (
                    type_checks[k].set(not type_checks[k].get()),
                    getattr(self, p + "_recompute_type")(k),
                ),
            )
            btn.grid(
                row=0,
                column=idx,
                sticky="ew",
                padx=(0, 4 if idx < len(SUBTITLE_TYPE_VALUES) - 1 else 0),
            )
            type_btns[key] = btn
        setattr(self, prefix + "_type_checks", type_checks)

        r4 = ctk.CTkFrame(inner, fg_color="transparent")
        r4.pack(fill="x")
        c_var = self._stored_choice_var(prefix + "_color_var", color_choices, color_map)
        oc_var = self._stored_choice_var(prefix + "_outline_color_var", color_choices, color_map)
        ctk.CTkLabel(r4, text="主色/描边", text_color=pal["text_muted"], font=(self.ui_font[0], 12)).pack(side="left")

        outline_swatch = ctk.CTkFrame(
            r4, width=12, height=12, corner_radius=3,
            border_width=1, border_color=pal["border_strong"],
        )
        outline_combo = self._s_combo(
            r4, variable=oc_var,
            values=color_choices, state="readonly", width=70, height=28,
        )
        outline_combo.pack(side="right")
        outline_swatch.pack(side="right", padx=(6, 4))

        color_swatch = ctk.CTkFrame(
            r4, width=12, height=12, corner_radius=3,
            border_width=1, border_color=pal["border_strong"],
        )
        self._s_combo(
            r4, variable=c_var,
            values=color_choices, state="readonly", width=70, height=28,
        ).pack(side="right")
        color_swatch.pack(side="right", padx=(0, 4))

        def _sync_swatches(*_a):
            for v, sw_box in ((c_var, color_swatch), (oc_var, outline_swatch)):
                raw = color_map.get(v.get(), v.get())
                try:
                    hx = rgb_to_hex(ass_color_to_rgb(raw))
                except Exception:
                    hx = "#FFFFFF"
                sw_box.configure(fg_color=hx)

        c_var.trace_add("write", _sync_swatches)
        oc_var.trace_add("write", _sync_swatches)
        _sync_swatches()

        def _recompute_type(changed=None):
            if changed == "normal" and type_checks["normal"].get():
                type_checks["italic"].set(False)
                type_checks["bold"].set(False)
            elif changed in ("italic", "bold") and (type_checks["italic"].get() or type_checks["bold"].get()):
                type_checks["normal"].set(False)
            parts = [k for k in ("italic", "bold", "outline") if type_checks[k].get()]
            type_var.set("+".join(parts) if parts else "normal")
            type_checks["normal"].set(not (type_checks["italic"].get() or type_checks["bold"].get()))
            for k, btn in type_btns.items():
                checked = bool(type_checks[k].get())
                btn.configure(
                    fg_color=pal["nav_active_bg"] if checked else pal["panel_bg"],
                    hover_color=pal["nav_active_bg"] if checked else pal["border"],
                    border_color=pal["accent"] if checked else pal["border"],
                    text_color=pal["nav_active_fg"] if checked else pal["text_main"],
                )
            outline_combo.configure(state="readonly" if type_checks["outline"].get() else "disabled")

        _recompute_type()
        setattr(self, prefix + "_recompute_type", _recompute_type)
        return frame

    def _build_studio_box_card(
        self, parent, title, box_var, opacity_key, opacity_default,
        color_key, box_map, border_key, border_choices, border_map,
        margin_key, margin_range, margin_clamp, margin_default, margin_label,
    ):
        pal = self._palette()
        card = ctk.CTkFrame(
            parent, corner_radius=10, fg_color=pal["sub_surface"],
            border_width=1, border_color=pal["border"],
        )
        card.pack(fill="x", pady=(0, 8))
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=10, pady=8)

        head = ctk.CTkFrame(inner, fg_color="transparent")
        head.pack(fill="x", pady=(0, 6))
        self._checkbox_sized(
            head, title, box_var, width=140, checkbox_width=16, checkbox_height=16,
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left")

        self._stored_choice_var(color_key + "_var", list(box_map), box_map)
        if self._choice_value(color_key + "_var") not in ass_box_color_map():
            getattr(self, color_key + "_var").set(box_map.get("Black", "Black"))
        color_combo = self._s_combo(
            head, variable=getattr(self, color_key + "_var"),
            values=list(box_map), state="readonly", width=72, height=26,
        )
        color_combo.pack(side="right")

        self._stored_choice_var(border_key + "_var", border_choices, border_map)
        border_combo = self._s_combo(
            head, variable=getattr(self, border_key + "_var"),
            values=border_choices, state="readonly", width=66, height=26,
        )
        border_combo.pack(side="right", padx=(0, 4))

        opacity_var = tk.DoubleVar(value=float(self.settings.get(opacity_key, opacity_default)))
        setattr(self, opacity_key + "_var", opacity_var)
        op_row = ctk.CTkFrame(inner, fg_color="transparent")
        op_row.pack(fill="x", pady=2)
        ctk.CTkLabel(op_row, text="透明", text_color=pal["text_muted"], font=(self.ui_font[0], 11)).pack(side="left")
        op_wrap = self._slider_control(op_row, opacity_var, 0, 100, 1, lambda v: f"{v:.0f}%")
        op_wrap.pack(side="right")
        setattr(self, opacity_key + "_slider", op_wrap.slider)
        setattr(self, opacity_key + "_value", op_wrap.value)

        margin_var = tk.DoubleVar(value=margin_clamp(self.settings.get(margin_key, margin_default)))
        setattr(self, margin_key + "_var", margin_var)
        mg_row = ctk.CTkFrame(inner, fg_color="transparent")
        mg_row.pack(fill="x", pady=2)
        ctk.CTkLabel(mg_row, text=margin_label, text_color=pal["text_muted"], font=(self.ui_font[0], 11)).pack(side="left")
        mg_wrap = self._slider_control(
            mg_row, margin_var, margin_range[0], margin_range[1], 0.5,
            lambda v, c=margin_clamp: f"{c(v):.1f}%",
        )
        mg_wrap.pack(side="right")
        setattr(self, margin_key + "_slider", mg_wrap.slider)
        setattr(self, margin_key + "_value", mg_wrap.value)

        # The vertical offset positions the text itself, so unlike the box
        # controls it stays editable whether or not a box is drawn.
        editable = [op_wrap.slider, color_combo, border_combo]

        def _sync(*_a):
            st = "normal" if box_var.get() else "disabled"
            for w in editable:
                w.configure(state=st)

        box_var.trace_add("write", _sync)
        _sync()

    def _on_studio_track_switch(self, label):
        mapping = {"中文": "cn", "英文": "en", "日文": "jp", "注释": "note"}
        target = mapping.get(label, "cn")
        self._studio_active_track = target
        for key, frame in self._studio_track_frames.items():
            if key == target:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()

    def _apply_style_preset(self, preset_key):
        spec = STUDIO_STYLE_PRESETS.get(preset_key)
        if not spec:
            return
        self._studio_active_preset = preset_key
        pal = self._palette()
        for key, btn in self._studio_preset_buttons.items():
            active = key == preset_key
            btn.configure(
                fg_color=pal["nav_active_bg"] if active else pal["sub_surface"],
                text_color=pal["nav_active_fg"] if active else pal["text_main"],
                border_color=pal["accent"] if active else pal["border"],
            )
        self.bg_box_var.set(bool(spec["bg_box"]))
        self.bg_opacity_var.set(float(spec["bg_opacity"]))
        self.bg_color_var.set(BOX_COLOR_LABELS.get(spec["bg_color"], spec["bg_color"]))
        self.cn_color_var.set(COLOR_LABELS.get(spec["cn_color"], spec["cn_color"]))
        self.en_color_var.set(COLOR_LABELS.get(spec["en_color"], spec["en_color"]))
        for pfx, t_val in (("cn", spec["cn_type"]), ("en", spec["en_type"])):
            checks = getattr(self, pfx + "_type_checks", {})
            parts = set(t_val.split("+"))
            for k, var in checks.items():
                var.set(k in parts)
            getattr(self, pfx + "_recompute_type")(None)
        self._refresh_style_preview()
        self._sync_studio_track_summaries()
        self._refresh_header_meta()

    def _sync_studio_track_summaries(self):
        if not hasattr(self, "_studio_track_summary_labels"):
            return
        for pfx, lbl in self._studio_track_summary_labels.items():
            font_lbl = getattr(self, pfx + "_font_var").get()
            clean_font = font_lbl.split(" (")[0][:14]
            sz = str(getattr(self, pfx + "_size_var").get()).strip()
            col = getattr(self, pfx + "_color_var").get()
            size_part = f" · {sz}px" if sz else ""
            lbl.configure(text=f"{clean_font}{size_part} · {col}")
        self._refresh_header_meta()

    # --- Page 3: Output / Distribution ---
    def _inspector_check_group(self, parent, title, master_text, master_var, items):
        """A titled "all platforms + each platform" checkbox block.

        The platforms get their own row: the drawer is 356px wide, and the four
        boxes on one line asked for 473px, which clipped 微信视频号 in half and
        pushed 小红书 out of sight. `width=0` drops CTkCheckBox's 100px minimum
        so each box only takes the width its label needs.
        """
        pal = self._palette()
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.pack(fill="x", pady=(2, 10))
        ctk.CTkLabel(
            box, text=title, text_color=pal["text_muted"],
            font=(self.ui_font[0], 11, "bold"), anchor="w",
        ).pack(anchor="w", pady=(0, 3))
        grid = ctk.CTkFrame(box, fg_color="transparent")
        grid.pack(fill="x")
        style = {
            "width": 0,
            "checkbox_width": 16,
            "checkbox_height": 16,
            "font": (self.ui_font[0], 12),
        }
        boxes = {"all": self._checkbox_sized(grid, master_text, master_var, **style)}
        boxes["all"].grid(row=0, column=0, sticky="w", pady=1)
        for col, (key, text, var) in enumerate(items):
            boxes[key] = self._checkbox_sized(grid, text, var, **style)
            boxes[key].grid(
                row=1, column=col, sticky="w",
                padx=(0, 0) if col == 0 else (14, 0), pady=1,
            )
        return box, boxes

    def _build_output_page(self):
        pal = self._palette()
        center, body, footer = self._s_inspector_shell(self._studio_pages["output"])

        # Top Storage & Google Drive card
        top_card, top_in = self._s_card(center, padx=16, pady=14)
        top_card.pack(fill="x", pady=(0, 14))
        ctk.CTkLabel(
            top_in, text="本地输出", text_color=pal["text_main"],
            font=(self.ui_font[0], 14, "bold"),
        ).pack(anchor="w", pady=(0, 10))

        r_root = ctk.CTkFrame(top_in, fg_color="transparent")
        r_root.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(
            r_root, text="项目根目录", width=84, anchor="w",
            text_color=pal["text_muted"], font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left")
        out_wrap = self._s_text_entry(r_root, self.output_dir_var, width=360, placeholder_text="留空则保存至默认 Projects 目录")
        self.output_dir_entry = out_wrap.entry
        out_wrap.pack(side="left", fill="x", expand=True)
        self._s_button(r_root, "浏览...", self.browse_folder, width=82).pack(side="left", padx=(8, 0))

        # Focused Platform Editor card
        plat_card, plat_in = self._s_card(center, padx=16, pady=14)
        plat_card.pack(fill="both", expand=True)
        head = ctk.CTkFrame(plat_in, fg_color="transparent")
        head.pack(fill="x", pady=(0, 12))
        # Click-to-switch chips, grouped by destination class: publishing
        # platforms and cloud drives take very different configuration, so
        # they never share one undifferentiated row.
        self._studio_editor_chips = {}
        chips = ctk.CTkFrame(head, fg_color="transparent")
        chips.pack(side="left")
        chips.grid_columnconfigure(0, minsize=64)
        for col in range(1, 6):
            chips.grid_columnconfigure(col, weight=1, uniform="editor_target")
        groups = (
            ("社交平台", ("Bilibili", "微信视频号", "小红书")),
            ("网盘同步", ("Google Drive", "百度网盘", "阿里云盘", "OneDrive", "夸克网盘")),
        )
        for row, (group_label, labels) in enumerate(groups):
            ctk.CTkLabel(
                chips, text=group_label, text_color=pal["text_muted"],
                font=(self.ui_font[0], 11, "bold"), anchor="w",
            ).grid(row=row, column=0, sticky="w", padx=(0, 6), pady=2)
            for col, label in enumerate(labels, start=1):
                chip = self._s_button(
                    chips,
                    label,
                    lambda chosen=label: self._on_studio_editor_target(chosen),
                    variant="subtle",
                    width=0,
                    height=26,
                    font=(self.ui_font[0], 12, "bold"),
                )
                chip.grid(row=row, column=col, sticky="ew", padx=2, pady=2)
                self._studio_editor_chips[label] = chip



        self.platform_pub_seg = self._s_seg(
            head,
            values=["保存草稿", "公开发布"],
            command=self._on_studio_pub_mode,
            height=26,
            fill_equal=False,
        )
        # Top-aligned: the chip grid is two rows tall, the pub mode is one.
        self.platform_pub_seg.pack(side="right", anchor="n")


        note_bar = ctk.CTkFrame(
            plat_in,
            corner_radius=8,
            fg_color=pal["sub_surface"],
            border_width=1,
            border_color=pal["border"],
        )
        note_bar.pack(side="bottom", fill="x", pady=(10, 0))
        self.output_platform_note = ctk.CTkLabel(
            note_bar,
            text="",
            text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
            anchor="w",
        )
        self.output_platform_note.pack(fill="x", padx=12, pady=8)

        form_host = ctk.CTkFrame(plat_in, fg_color="transparent")
        form_host.pack(fill="both", expand=True)

        # Bilibili form
        bili_f = ctk.CTkFrame(form_host, fg_color="transparent")
        self._studio_platform_frames["bili"] = bili_f
        self.bili_section = bili_f
        self._add_studio_form_field(
            bili_f, "表单标题（留空则由 AI 自动总结）", self.bili_form_title_var,
            limit=80, placeholder_text="留空自动生成 B 站标题",
        )
        self._add_studio_form_field(
            bili_f, "封面标题（留空自动提取金句）", self.bili_cover_title_var,
            placeholder_text="自动排版双行居中封面字",
        )
        self._add_studio_form_field(
            bili_f, "标签（逗号或顿号分隔）", self.bili_tags_var,
            placeholder_text="AI, 科技商业, 供应链",
        )
        b_row = ctk.CTkFrame(bili_f, fg_color="transparent")
        b_row.pack(fill="x", pady=6)
        b_row.grid_columnconfigure((0, 1), weight=1)
        left_b = ctk.CTkFrame(b_row, fg_color="transparent")
        left_b.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkLabel(left_b, text="合集名称（新建或选择）", text_color=pal["text_muted"], font=(self.ui_font[0], 12)).pack(anchor="w", pady=(0, 4))
        b_col_row = ctk.CTkFrame(left_b, fg_color="transparent")
        b_col_row.pack(fill="x")
        self.bili_season_combo = self._s_combo(b_col_row, variable=self.bili_season_var, values=[BILI_SEASON_AUTO])
        self.bili_season_combo.pack(side="left", fill="x", expand=True)
        self._s_button(
            b_col_row, "刷新", self.fetch_bili_seasons_async, width=72
        ).pack(side="left", padx=(8, 0))
        right_b = ctk.CTkFrame(b_row, fg_color="transparent")
        right_b.grid(row=0, column=1, sticky="ew", padx=(8, 0))
        ctk.CTkLabel(right_b, text="内容分区", text_color=pal["text_muted"], font=(self.ui_font[0], 12)).pack(anchor="w", pady=(0, 4))
        bili_partitions = [
            "智能识别 (Auto)", "科技-计算机技术 (231)", "科技-软件应用 (230)",
            "科技-数码 (95)", "知识-科学科普 (201)", "知识-财经商业 (207)",
            "知识-职业职场 (209)", "知识-社科·法律·心理 (124)",
            "影视-AI影像 (259)", "音乐-AI音乐 (265)", "生活-日常 (21)",
        ]
        self.bili_tid_combo = self._s_combo(right_b, variable=self.bili_tid_var, values=bili_partitions)
        self.bili_tid_combo.pack(fill="x")

        # WeChat form
        wx_f = ctk.CTkFrame(form_host, fg_color="transparent")
        self._studio_platform_frames["wechat"] = wx_f
        self.wechat_section = wx_f
        self._add_studio_form_field(
            wx_f, "表单标题（限 16 字）", self.wechat_form_title_var,
            limit=16, placeholder_text="留空自动提炼 ≤16 字短标题",
        )
        self._add_studio_form_field(
            wx_f, "封面标题（留空自动提取金句）", self.wechat_cover_title_var,
            placeholder_text="自动排版双行居中封面字",
        )
        self._add_studio_form_field(
            wx_f, "标签（逗号或顿号分隔）", self.wechat_tags_var,
            placeholder_text="AI, 科技商业, 供应链",
        )
        wx_col_box = ctk.CTkFrame(wx_f, fg_color="transparent")
        wx_col_box.pack(fill="x", pady=6)
        ctk.CTkLabel(wx_col_box, text="合集名称（新建或选择）", text_color=pal["text_muted"], font=(self.ui_font[0], 12)).pack(anchor="w", pady=(0, 4))
        wx_row = ctk.CTkFrame(wx_col_box, fg_color="transparent")
        wx_row.pack(fill="x")
        seeded = [str(c) for c in self.settings.get("wechat_collections", [])] or self._read_wechat_collections_cache()
        self.wechat_collection_combo = self._s_combo(
            wx_row,
            variable=self.wechat_collection_var,
            values=[WECHAT_COLLECTION_AUTO] + seeded,
        )
        self.wechat_collection_combo.pack(side="left", fill="x", expand=True)
        self.wechat_collection_refresh_btn = self._s_button(
            wx_row, "刷新", self._refresh_wechat_collections, width=72
        )
        self.wechat_collection_refresh_btn.pack(side="left", padx=(8, 0))

        # XHS form
        xhs_f = ctk.CTkFrame(form_host, fg_color="transparent")
        self._studio_platform_frames["xhs"] = xhs_f
        self.xhs_section = xhs_f
        self._add_studio_form_field(
            xhs_f, "表单标题（限 20 字）", self.xhs_form_title_var,
            limit=20, placeholder_text="留空自动生成 ≤20 字笔记标题",
        )
        self._add_studio_form_field(
            xhs_f, "标签（逗号或顿号分隔）", self.xhs_tags_var,
            placeholder_text="AI, 科技商业, 供应链",
        )

        # Cloud drive configuration lives here in the editor; the checklist on
        # the right keeps switches only.
        self._social_form_host = form_host
        self._drive_form_host = ctk.CTkFrame(plat_in, fg_color="transparent")
        self._studio_drive_frames = {}
        gd_f = ctk.CTkFrame(self._drive_form_host, fg_color="transparent")
        self._studio_drive_frames["gdrive"] = gd_f
        self._add_studio_form_field(
            gd_f, "文件夹 ID", self.sync_gdrive_var,
            placeholder_text="Google Drive 目标文件夹 ID",
        )
        for drive in CLOUD_DRIVES:
            d_f = ctk.CTkFrame(self._drive_form_host, fg_color="transparent")
            self._studio_drive_frames[drive] = d_f
            row = ctk.CTkFrame(d_f, fg_color="transparent")
            row.pack(fill="x", pady=(0, 6))
            ctk.CTkLabel(
                row, text="远程目录", text_color=pal["text_muted"],
                font=(self.ui_font[0], 12), width=64, anchor="w",
            ).pack(side="left")
            self._s_text_entry(
                row, self.drive_dir_vars[drive], width=260,
                placeholder_text=CLOUD_DRIVE_HINTS[drive],
            ).pack(side="left", fill="x", expand=True)
            self._s_button(
                row, "授权", lambda d=drive: self._login_drive(d), width=64,
            ).pack(side="left", padx=(8, 0))
            ctk.CTkLabel(
                d_f,
                text=f"{CLOUD_DRIVE_NAMES[drive]} 通过 OAuth 上传到该远程目录",
                text_color=pal["text_muted"], font=(self.ui_font[0], 11),
            ).pack(anchor="w")

        # Right Inspector: Platform Toggle Checklist
        p_hdr = ctk.CTkFrame(body, fg_color="transparent")
        p_hdr.pack(fill="x", pady=(0, 10))
        ctk.CTkLabel(
            p_hdr, text="发布总览清单", text_color=pal["text_main"],
            font=(self.ui_font[0], 14, "bold"),
        ).pack(side="left")
        ctk.CTkLabel(
            p_hdr, text="点击切换启停", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        ).pack(side="right")
        checklist = (
            [("__header__", "社交平台", None, None)]
            + [("bili", "Bilibili", self.bili_enabled_var, self.bili_public_var),
               ("wechat", "微信视频号", self.wechat_enabled_var, self.wechat_public_var),
               ("xhs", "小红书", self.xhs_enabled_var, self.xhs_public_var),
               ("__header__", "网盘同步", None, None),
               ("gdrive", "Google Drive", self.gdrive_enabled_var, None)]
            + [(d, CLOUD_DRIVE_NAMES[d], self.drive_enabled_vars[d], None)
               for d in CLOUD_DRIVES]
        )
        for key, name, en_var, pub_var in checklist:
            if key == "__header__":
                ctk.CTkLabel(
                    body, text=name, text_color=pal["text_muted"],
                    font=(self.ui_font[0], 11, "bold"), anchor="w",
                ).pack(anchor="w", pady=(4, 4))
                continue
            card = ctk.CTkFrame(
                body, corner_radius=10, fg_color=pal["sub_surface"],
                border_width=1, border_color=pal["border"],
            )
            card.pack(fill="x", pady=(0, 8))
            inner = ctk.CTkFrame(card, fg_color="transparent")
            inner.pack(fill="x", padx=12, pady=10)
            left_col = ctk.CTkFrame(inner, fg_color="transparent")
            left_col.pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(
                left_col, text=name, text_color=pal["text_main"],
                font=(self.ui_font[0], 13, "bold"),
            ).pack(anchor="w")
            sub = ctk.CTkLabel(
                left_col, text="", text_color=pal["text_muted"],
                font=(self.ui_font[0], 11),
            )
            sub.pack(anchor="w")
            sw = _StudioToggleSwitch(
                inner,
                variable=en_var,
                text="",
                palette=pal,
                theme=self.studio_theme,
                surface_bg=pal["sub_surface"],
            )
            sw.pack(side="right")
            self._studio_platform_cards[key] = (key, card, sw, sub, en_var, pub_var)
            en_var.trace_add("write", lambda *_a: self._sync_studio_output_ui())
            if pub_var is not None:
                pub_var.trace_add("write", lambda *_a: self._sync_studio_output_ui())

        # Publishing mode and re-upload policy share one shape: an "all
        # platforms" box above the three per-platform boxes.
        self.draft_group, self.draft_checkboxes = self._inspector_check_group(
            body,
            "发草稿（不勾选则直接发布）",
            "全部平台",
            self.draft_all_var,
            (
                ("bili", "Bilibili", self.draft_bili_var),
                ("wechat", "微信视频号", self.draft_wechat_var),
                ("xhs", "小红书", self.draft_xhs_var),
            ),
        )
        self.force_group, self.force_checkboxes = self._inspector_check_group(
            body,
            "强制重传（忽略已上传标记）",
            "全部平台",
            self.force_upload_var,
            (
                ("bili", "Bilibili", self.force_bili_var),
                ("wechat", "微信视频号", self.force_wechat_var),
                ("xhs", "小红书", self.force_xhs_var),
            ),
        )

        self.gdrive_enabled_var.trace_add("write", lambda *_a: self._sync_studio_output_ui())

        tip, tip_in = self._s_card(body, padx=12, pady=10)
        tip.configure(fg_color=pal["sub_surface"])
        tip.pack(fill="x", pady=(8, 0))
        ctk.CTkLabel(
            tip_in, text="自动兜底策略", text_color=pal["text_main"],
            font=(self.ui_font[0], 12, "bold"),
        ).pack(anchor="w", pady=(0, 4))
        ctk.CTkLabel(
            tip_in,
            text="标题留空时按平台字数上限自动提炼（视频号 ≤16 字、小红书 ≤20 字、B站 ≤80 字）。",
            text_color=pal["text_muted"],
            font=(self.ui_font[0], 11),
            wraplength=296,
            justify="left",
        ).pack(anchor="w")

        self._s_button(
            footer, "保存分发配置", self.save_settings, variant="primary",
            height=42, corner_radius=9, font=(self.ui_font[0], 14, "bold"),
        ).pack(fill="x", pady=(0, 8))
        self._s_button(
            footer, "返回新建任务", lambda: self._select_studio_page("task"),
            height=34, font=(self.ui_font[0], 13, "bold"),
        ).pack(fill="x")

        self._on_studio_platform_switch("Bilibili")
        self._sync_studio_output_ui()

    def _add_studio_form_field(self, parent, label_text, var, limit=None, placeholder_text=""):
        pal = self._palette()
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.pack(fill="x", pady=(0, 10))
        hdr = ctk.CTkFrame(box, fg_color="transparent")
        hdr.pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            hdr, text=label_text, text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        ).pack(side="left")
        if limit is not None:
            cnt = ctk.CTkLabel(
                hdr, text=f"{len(var.get())} / {limit} 字", text_color=pal["text_muted"],
                font=(self.ui_font[0], 11),
            )
            cnt.pack(side="right")
            var.trace_add(
                "write",
                lambda *_a, v=var, l=cnt, m=limit: l.configure(text=f"{len(v.get())} / {m} 字"),
            )
        self._s_text_entry(box, var, width=420, placeholder_text=placeholder_text).pack(fill="x")

    def _on_studio_editor_target(self, label):
        """One exclusive editor target: a social platform or a cloud drive."""
        key = self.STUDIO_EDITOR_TARGET_KEYS.get(label, "bili")
        self._studio_active_platform = key
        is_drive = key == "gdrive" or key in CLOUD_DRIVES
        drive_host = getattr(self, "_drive_form_host", None)
        social_host = getattr(self, "_social_form_host", None)
        if is_drive:
            if social_host is not None:
                social_host.pack_forget()
            for frame in self._studio_platform_frames.values():
                frame.pack_forget()
            if drive_host is not None:
                drive_host.pack(fill="both", expand=True)
            for frame_key, frame in self._studio_drive_frames.items():
                if frame_key == key:
                    frame.pack(fill="both", expand=True)
                else:
                    frame.pack_forget()
            if hasattr(self, "platform_pub_seg"):
                self.platform_pub_seg.pack_forget()
        else:
            if drive_host is not None:
                drive_host.pack_forget()
            for frame in getattr(self, "_studio_drive_frames", {}).values():
                frame.pack_forget()
            if social_host is not None:
                social_host.pack(fill="both", expand=True)
            for frame_key, frame in self._studio_platform_frames.items():
                if frame_key == key:
                    frame.pack(fill="both", expand=True)
                else:
                    frame.pack_forget()
            if hasattr(self, "platform_pub_seg"):
                self.platform_pub_seg.pack(side="right", anchor="n")
        notes = {
            "bili": "当前编辑平台：Bilibili · 使用 Bilibili 登录会话自动上传",
            "wechat": "当前编辑平台：微信视频号 · 使用持久化 Playwright 会话并缓存合集列表",
            "xhs": "当前编辑平台：小红书 · 使用本地 Cookies 自动上传图文视频",
            "gdrive": "当前编辑网盘：Google Drive · 文件夹 ID 决定同步目标",
            "baidu": "当前编辑网盘：百度网盘 · OAuth 授权后上传到远程目录",
            "aliyun": "当前编辑网盘：阿里云盘 · OAuth 授权后上传到远程目录",
            "onedrive": "当前编辑网盘：OneDrive · 设备码授权后上传到远程目录",
            "quark": "当前编辑网盘：夸克网盘 · Cookie 会话上传到远程目录",
        }
        self._sync_editor_chips(key)
        if hasattr(self, "output_platform_note"):
            self.output_platform_note.configure(text=notes.get(key, ""))
        self._sync_studio_output_ui()

    def _on_studio_platform_switch(self, label):
        self._on_studio_editor_target(label)

    def _on_studio_drive_switch(self, label):
        self._on_studio_editor_target(label)

    def _sync_editor_chips(self, key):
        pal = self._palette()
        for label, chip in getattr(self, "_studio_editor_chips", {}).items():
            selected = self.STUDIO_EDITOR_TARGET_KEYS.get(label) == key
            chip.configure(
                fg_color=pal["nav_active_bg"] if selected else pal["sub_surface"],
                hover_color=pal["nav_active_bg"] if selected else pal["border"],
                text_color=pal["nav_active_fg"] if selected else pal["text_main"],
                border_color=pal["accent"] if selected else pal["border"],
            )

    def _on_studio_pub_mode(self, label):
        pub = label == "公开发布"
        var_map = {
            "bili": self.bili_public_var,
            "wechat": self.wechat_public_var,
            "xhs": self.xhs_public_var,
        }
        var_map[self._studio_active_platform].set(pub)

    def _sync_studio_output_ui(self):
        pal = self._palette()
        if hasattr(self, "gdrive_toggle_btn"):
            gd_on = self.gdrive_enabled_var.get()
            self.gdrive_toggle_btn.configure(
                text="已开启自动同步" if gd_on else "已关闭同步",
                fg_color=pal["nav_active_bg"] if gd_on else pal["sub_surface"],
                text_color=pal["nav_active_fg"] if gd_on else pal["text_muted"],
                border_color=pal["accent"] if gd_on else pal["border"],
            )
        if hasattr(self, "platform_pub_seg"):
            pub_map = {
                "bili": self.bili_public_var.get(),
                "wechat": self.wechat_public_var.get(),
                "xhs": self.xhs_public_var.get(),
            }
            self.platform_pub_seg.set(
                "公开发布" if pub_map.get(self._studio_active_platform) else "保存草稿"
            )
        for key, card, sw, sub, en_var, pub_var in self._studio_platform_cards.values():
            on = en_var.get()
            card_bg = self._active_card_bg() if on else pal["sub_surface"]
            card.configure(
                border_color=pal["accent"] if on else pal["border"],
                fg_color=card_bg,
            )
            sw.set_surface_bg(card_bg)
            if pub_var is None:
                target = (
                    self.sync_gdrive_var.get().strip()
                    if key == "gdrive"
                    else self.drive_dir_vars[key].get().strip()
                )
                detail = target or ("未配置" if key == "gdrive" else "未配置同步目录")
                sub.configure(text=f"已开启 · {detail}" if on else "已停用")
            else:
                pub = pub_var.get()
                sub.configure(
                    text=("已开启 · 公开发布" if pub else "已开启 · 保存草稿") if on else "已停用"
                )
        self._sync_studio_task_inspector()
        self._refresh_header_meta()

    # --- Page 4: Model & Credentials ---
    def _build_model_page(self):
        pal = self._palette()
        center, body, footer = self._s_inspector_shell(self._studio_pages["model"])

        # Vendor Grid Card
        v_card, v_in = self._s_card(center, padx=16, pady=14)
        v_card.pack(fill="x", pady=(0, 14))
        v_hdr = ctk.CTkFrame(v_in, fg_color="transparent")
        v_hdr.pack(fill="x", pady=(0, 10))
        ctk.CTkLabel(
            v_hdr, text="模型提供商", text_color=pal["text_main"],
            font=(self.ui_font[0], 14, "bold"),
        ).pack(side="left")
        ctk.CTkLabel(
            v_hdr, text="点击切换提供商；支持自定义 OpenAI 兼容端点",
            text_color=pal["text_muted"], font=(self.ui_font[0], 12),
        ).pack(side="right")
        grid = ctk.CTkFrame(v_in, fg_color="transparent")
        grid.pack(fill="x")
        grid.grid_columnconfigure((0, 1, 2, 3, 4), weight=1)
        self.vendor_combo = self._s_combo(
            v_in, variable=self.vendor_var, values=list(self.vendor_map.keys()),
            state="readonly", width=200,
        )
        for idx, v_name in enumerate(self.vendor_map.keys()):
            btn = self._s_button(
                grid,
                v_name,
                lambda vn=v_name: self._select_studio_vendor(vn),
                height=38,
                corner_radius=9,
                font=(self.ui_font[0], 12, "bold"),
            )
            btn.grid(row=idx // 5, column=idx % 5, sticky="ew", padx=4, pady=4)
            self._studio_vendor_buttons[v_name] = btn

        # Connection & Key Card
        c_card, c_in = self._s_card(center, padx=16, pady=14)
        c_card.pack(fill="both", expand=True)
        self.model_conn_title = ctk.CTkLabel(
            c_in, text="连接与密钥配置", text_color=pal["text_main"],
            font=(self.ui_font[0], 14, "bold"),
        )
        self.model_conn_title.pack(anchor="w", pady=(0, 10))

        # Dynamic custom OpenAI-compatible API Base panel
        self.custom_base_frame = ctk.CTkFrame(
            c_in, corner_radius=10, fg_color=pal["nav_active_bg"],
            border_width=1, border_color=pal["accent"],
        )
        cb_in = ctk.CTkFrame(self.custom_base_frame, fg_color="transparent")
        cb_in.pack(fill="x", padx=12, pady=10)
        cb_hdr = ctk.CTkFrame(cb_in, fg_color="transparent")
        cb_hdr.pack(fill="x", pady=(0, 4))
        self.custom_base_label = ctk.CTkLabel(
            cb_hdr, text="API Base（OpenAI 兼容 /v1）", text_color=pal["text_main"],
            font=(self.ui_font[0], 12, "bold"),
        )
        self.custom_base_label.pack(side="left")
        self.custom_base_hint = ctk.CTkLabel(
            cb_hdr, text="OpenAI 兼容 /v1", text_color=pal["nav_active_fg"],
            font=(self.ui_font[0], 11, "bold"),
        )
        self.custom_base_hint.pack(side="right")
        self.custom_base_wrap = self._s_text_entry(
            cb_in, self.custom_base_url_var, width=420,
            placeholder_text="https://api.example.com/v1",
        )
        self.custom_base_wrap.pack(fill="x")
        self.custom_base_url_var.trace_add("write", lambda *_a: self._sync_custom_env())

        # Model selection row
        self._model_field_anchor = ctk.CTkLabel(
            c_in, text="默认推理模型（可自由输入模型 ID）", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        )
        self._model_field_anchor.pack(anchor="w", pady=(6, 4))
        m_row = ctk.CTkFrame(c_in, fg_color="transparent")
        m_row.pack(fill="x", pady=(0, 12))
        self.llm_combo = self._s_combo(
            m_row, variable=self.llm_model_var, values=[], width=360
        )
        self.llm_combo.pack(side="left", fill="x", expand=True)
        self.llm_combo.bind("<<ComboboxSelected>>", self.on_model_select)
        self._s_button(
            m_row, "设为默认", self.set_llm_model_default, width=96
        ).pack(side="left", padx=(8, 0))

        # API Key row
        self.api_key_label = ctk.CTkLabel(
            c_in, text="API Key", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        )
        self.api_key_label.pack(anchor="w", pady=(0, 4))
        k_row = ctk.CTkFrame(c_in, fg_color="transparent")
        k_row.pack(fill="x", pady=(0, 12))
        api_wrap = self._s_text_entry(k_row, self.api_key_var, width=320, show="*")
        self.api_key_entry = api_wrap.entry
        api_wrap.pack(side="left", fill="x", expand=True)
        self.api_key_entry.bind("<FocusOut>", lambda _e: self.on_vendor_change(None))
        self._s_button(
            k_row, "保存密钥", self.save_api_key, width=92
        ).pack(side="left", padx=(8, 6))
        self._s_button(
            k_row, "测试连接", self.test_connection, variant="active", width=92
        ).pack(side="left")

        env_bar = ctk.CTkFrame(
            c_in, corner_radius=8, fg_color=pal["sub_surface"],
            border_width=1, border_color=pal["border"],
        )
        env_bar.pack(side="bottom", fill="x", pady=(12, 0))
        self.model_env_hint_label = ctk.CTkLabel(
            env_bar, text="持久化路径：", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12), anchor="w",
        )
        self.model_env_hint_label.pack(fill="x", padx=12, pady=8)

        # Right Inspector: 4-category ASR + Translation Strategy
        w_hdr = ctk.CTkFrame(body, fg_color="transparent")
        w_hdr.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(
            w_hdr, text="语音转录引擎", text_color=pal["text_main"],
            font=(self.ui_font[0], 14, "bold"),
        ).pack(side="left")

        cat_labels = list(ASR_CATEGORY_LABELS.values())
        self.studio_asr_cat_seg = self._s_seg(
            body,
            values=cat_labels,
            command=self._on_studio_asr_category_select,
            height=30,
            font=(self.ui_font[0], 12, "bold"),
        )
        self.studio_asr_cat_seg.pack(fill="x", pady=(0, 10))
        self.studio_asr_cat_seg.set(
            ASR_CATEGORY_LABELS.get(self.asr_category_var.get(), "本地模型")
        )

        self._asr_panel_host = ctk.CTkFrame(body, fg_color="transparent")
        self._asr_panel_host.pack(fill="x", pady=(0, 8))
        self._studio_asr_panels = {}

        # 1) 本地模型 (Faster-Whisper + MLX + 自定义本地目录/Repo)
        pnl_local = ctk.CTkFrame(
            self._asr_panel_host, corner_radius=10, fg_color=pal["sub_surface"],
            border_width=1, border_color=pal["border"],
        )
        loc_in = ctk.CTkFrame(pnl_local, fg_color="transparent")
        loc_in.pack(fill="both", expand=True, padx=12, pady=10)
        self.whisper_combo = self._s_combo(
            loc_in,
            variable=self.local_asr_model_var,
            values=self._local_model_choices(),
            state="readonly",
            height=32,
        )
        self.whisper_combo.pack(fill="x", pady=(0, 6))
        self.local_asr_status_label = ctk.CTkLabel(
            loc_in,
            text=self._local_model_status_text(self.local_asr_model_var.get()),
            text_color=pal["text_muted"],
            font=(self.ui_font[0], 11),
            anchor="w",
        )
        self.local_asr_status_label.pack(fill="x", pady=(0, 8))
        loc_btns = ctk.CTkFrame(loc_in, fg_color="transparent")
        loc_btns.pack(fill="x")
        self._s_button(
            loc_btns, "添加本地模型...", self._open_add_local_model_dialog,
            variant="subtle", width=116, height=28, font=(self.ui_font[0], 11, "bold"),
        ).pack(side="left")
        self.studio_remove_model_btn = self._s_button(
            loc_btns, "移除", self._remove_custom_local_model,
            variant="subtle", width=64, height=28, font=(self.ui_font[0], 11, "bold"),
        )
        self.studio_remove_model_btn.pack(side="left", padx=(6, 0))
        self._studio_asr_panels["local"] = pnl_local

        # 2) 云端模型 (OpenAI / 兼容 /audio/transcriptions)
        pnl_cloud = ctk.CTkFrame(
            self._asr_panel_host, corner_radius=10, fg_color=pal["sub_surface"],
            border_width=1, border_color=pal["border"],
        )
        cld_in = ctk.CTkFrame(pnl_cloud, fg_color="transparent")
        cld_in.pack(fill="both", expand=True, padx=12, pady=10)
        self.cloud_asr_combo = self._s_combo(
            cld_in,
            variable=self.cloud_asr_model_var,
            values=list(CLOUD_TRANSCRIPTION_MODEL_CHOICES),
            state="normal",
            height=32,
        )
        self.cloud_asr_combo.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(
            cld_in, text="ASR Base URL（可选，支持中转或 OpenAI 兼容端点）",
            text_color=pal["text_muted"], font=(self.ui_font[0], 11), anchor="w",
        ).pack(fill="x", pady=(0, 3))
        self._s_text_entry(
            cld_in, self.asr_api_base_var, width=260,
            placeholder_text="https://api.openai.com/v1（留空默认）",
        ).pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(
            cld_in, text="ASR API Key",
            text_color=pal["text_muted"], font=(self.ui_font[0], 11), anchor="w",
        ).pack(fill="x", pady=(0, 3))
        cld_key_row = ctk.CTkFrame(cld_in, fg_color="transparent")
        cld_key_row.pack(fill="x", pady=(0, 6))
        self._s_text_entry(
            cld_key_row, self.asr_api_key_var, width=180, show="*",
            placeholder_text="留空则复用左侧 OpenAI Key",
        ).pack(side="left", fill="x", expand=True)
        self._s_button(
            cld_key_row, "保存密钥", self._save_asr_api_key,
            variant="subtle", width=74, height=30, font=(self.ui_font[0], 11, "bold"),
        ).pack(side="left", padx=(6, 0))
        self.cloud_asr_status_label = ctk.CTkLabel(
            cld_in,
            text=self._cloud_asr_key_status_text(),
            text_color=pal["text_muted"],
            font=(self.ui_font[0], 11),
            anchor="w",
        )
        self.cloud_asr_status_label.pack(fill="x")
        self._studio_asr_panels["cloud"] = pnl_cloud

        # 3) 源字幕 (YouTube / X 原生字幕)
        pnl_source = ctk.CTkFrame(
            self._asr_panel_host, corner_radius=10, fg_color=pal["sub_surface"],
            border_width=1, border_color=pal["border"],
        )
        src_in = ctk.CTkFrame(pnl_source, fg_color="transparent")
        src_in.pack(fill="both", expand=True, padx=12, pady=10)
        ctk.CTkLabel(
            src_in,
            text="优先拉取 YouTube / X 原生字幕并用 LLM 重分句纠错；若无可用源字幕则自动回退下方本地模型。",
            text_color=pal["text_muted"], font=(self.ui_font[0], 11),
            anchor="w", justify="left", wraplength=280,
        ).pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(
            src_in, text="回退本地模型",
            text_color=pal["text_main"], font=(self.ui_font[0], 12, "bold"), anchor="w",
        ).pack(fill="x", pady=(0, 4))
        self.source_fallback_combo = self._s_combo(
            src_in,
            variable=self.source_fallback_model_var,
            values=self._local_model_choices(),
            state="readonly",
            height=30,
        )
        self.source_fallback_combo.pack(fill="x")
        self._studio_asr_panels["source"] = pnl_source

        # 4) 本地字幕 (.srt / .vtt 导入校验适配)
        pnl_srt = ctk.CTkFrame(
            self._asr_panel_host, corner_radius=10, fg_color=pal["sub_surface"],
            border_width=1, border_color=pal["border"],
        )
        srt_in = ctk.CTkFrame(pnl_srt, fg_color="transparent")
        srt_in.pack(fill="both", expand=True, padx=12, pady=10)
        srt_row = ctk.CTkFrame(srt_in, fg_color="transparent")
        srt_row.pack(fill="x", pady=(0, 8))
        self._s_text_entry(
            srt_row, self.local_subtitle_var, width=180,
            placeholder_text="选择 .srt 或 .vtt 字幕文件",
        ).pack(side="left", fill="x", expand=True)
        self._s_button(
            srt_row, "浏览...", self._browse_local_subtitle,
            variant="subtle", width=66, height=30, font=(self.ui_font[0], 11, "bold"),
        ).pack(side="left", padx=(6, 0))
        ctk.CTkLabel(
            srt_in,
            text="跳过语音转录并校验字幕格式：符合布局直接烧制；已翻译但布局不符自动裁剪（如双语转仅中文）；未翻译则校验后翻译再烧制。",
            text_color=pal["text_muted"], font=(self.ui_font[0], 11),
            anchor="w", justify="left", wraplength=280,
        ).pack(fill="x")
        self._studio_asr_panels["local_srt"] = pnl_srt

        self.ml_card = ctk.CTkFrame(
            body, height=40, corner_radius=9, fg_color=pal["sub_surface"],
            border_width=1, border_color=pal["border"],
        )
        self.ml_card.pack_propagate(False)
        _StudioToggleSwitch(
            self.ml_card,
            variable=self.multilang_var,
            text="多语言混合分段检测",
            palette=pal,
            theme=self.studio_theme,
            surface_bg=pal["sub_surface"],
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left", padx=10)

        self._trans_strategy_hdr = ctk.CTkLabel(
            body, text="翻译与润色策略", text_color=pal["text_main"],
            font=(self.ui_font[0], 14, "bold"),
        )
        self._trans_strategy_hdr.pack(anchor="w", pady=(0, 8))
        self._sync_studio_asr_category()
        for title, var_name in (
            ("翻译策略", "trans_mode_var"),
            ("内容语气", "style_var"),
            ("术语注释", "notes_level_var"),
        ):
            ctk.CTkLabel(
                body, text=title, text_color=pal["text_muted"],
                font=(self.ui_font[0], 12),
            ).pack(anchor="w", pady=(0, 4))
            var = getattr(self, var_name)
            vals = list(self.font_family_maps[var_name])
            seg = self._s_seg(
                body,
                values=vals,
                command=lambda v, tv=var: tv.set(v),
                height=26,
                font=(self.ui_font[0], 11, "bold"),
            )
            seg.pack(fill="x", pady=(0, 8))
            seg.set(var.get())

        self._s_button(
            footer, "保存模型配置", self.save_settings, variant="primary",
            height=42, corner_radius=9, font=(self.ui_font[0], 14, "bold"),
        ).pack(fill="x", pady=(0, 8))
        self._s_button(
            footer, "返回新建任务", lambda: self._select_studio_page("task"),
            height=34, font=(self.ui_font[0], 13, "bold"),
        ).pack(fill="x")

        self._sync_custom_vendor_visibility()
        self._sync_studio_vendor_buttons()

    def _on_studio_asr_category_select(self, label):
        cat = ASR_LABEL_TO_CATEGORY.get(label, "local")
        if self.asr_category_var.get() != cat:
            self.asr_category_var.set(cat)
        self._sync_studio_asr_category()

    def _sync_studio_asr_category(self):
        if not hasattr(self, "_studio_asr_panels"):
            return
        cat = self.asr_category_var.get()
        seg = getattr(self, "studio_asr_cat_seg", None)
        target_lbl = ASR_CATEGORY_LABELS.get(cat, "本地模型")
        if seg is not None and seg.get() != target_lbl:
            seg.set(target_lbl)
        for key, panel in self._studio_asr_panels.items():
            if key == cat:
                if panel.winfo_manager() != "pack":
                    panel.pack(fill="x")
            elif panel.winfo_manager() == "pack":
                panel.pack_forget()
        ml_card = getattr(self, "ml_card", None)
        anchor = getattr(self, "_trans_strategy_hdr", None)
        if ml_card is not None and anchor is not None:
            show_ml = cat in ("local", "source")
            packed = ml_card.winfo_manager() == "pack"
            if show_ml and not packed:
                ml_card.pack(before=anchor, fill="x", pady=(0, 14))
            elif not show_ml and packed:
                ml_card.pack_forget()
        self._refresh_asr_status_labels()

    def _select_studio_vendor(self, vendor_name):
        self.vendor_var.set(vendor_name)
        self.on_vendor_change(None)

    def _sync_studio_vendor_buttons(self):
        pal = self._palette()
        cur = self.vendor_var.get()
        for name, btn in self._studio_vendor_buttons.items():
            active = name == cur
            btn.configure(
                fg_color=pal["nav_active_bg"] if active else pal["sub_surface"],
                text_color=pal["nav_active_fg"] if active else pal["text_main"],
                border_color=pal["accent"] if active else pal["border"],
            )
        if hasattr(self, "model_conn_title"):
            self.model_conn_title.configure(text=f"连接与密钥配置 · {cur}")
        if hasattr(self, "model_env_hint_label"):
            env_hint = (
                "CUSTOM_API_KEY / CUSTOM_API_BASE"
                if cur == "自定义 (OpenAI 兼容)"
                else self.vendor_env_keys.get(cur, "API_KEY")
            )
            self.model_env_hint_label.configure(text=f"持久化路径：{env_hint}")
        self._refresh_header_meta()

    def _sync_custom_vendor_visibility(self):
        show = self.vendor_var.get() == "自定义 (OpenAI 兼容)"
        frame = getattr(self, "custom_base_frame", None)
        if frame is not None:
            packed = frame.winfo_manager() == "pack"
            if show and not packed:
                anchor = getattr(self, "_model_field_anchor", None)
                if anchor is not None:
                    frame.pack(fill="x", pady=(0, 10), before=anchor)
                else:
                    frame.pack(fill="x", pady=(0, 10))
            elif not show and packed:
                frame.pack_forget()
        self._sync_studio_vendor_buttons()

    # --- Page 5: Log ---
    def _build_log_page(self):
        pal = self._palette()
        center, body, footer = self._s_inspector_shell(self._studio_pages["log"])

        tb_card, tb_in = self._s_card(center, padx=12, pady=8)
        tb_card.pack(fill="x", pady=(0, 12))
        self.log_filter_seg = self._s_seg(
            tb_in,
            values=["全部", "关键阶段", "警告与错误"],
            command=self._on_studio_log_filter,
            height=26,
            fill_equal=False,
        )
        self.log_filter_seg.pack(side="left")
        self.log_filter_seg.set("全部")

        self._s_button(
            tb_in, "复制日志", self._copy_all_studio_logs, width=88, height=28,
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="right")
        self.log_search_var = tk.StringVar(value="")
        self.log_search_var.trace_add("write", lambda *_a: self._render_studio_logs())
        self._s_entry(
            tb_in, textvariable=self.log_search_var, width=180, height=28,
            placeholder_text="过滤关键字...",
        ).pack(side="right", padx=(0, 8))

        console_card, console_in = self._s_card(center, padx=10, pady=10)
        console_card.pack(fill="both", expand=True)
        self.log_text = ctk.CTkTextbox(
            console_in,
            font=self.log_font,
            corner_radius=6,
            fg_color=pal["panel_bg"],
            text_color=pal["text_main"],
            border_width=0,
            scrollbar_button_color=pal["scroll_btn"],
            scrollbar_button_hover_color=pal["scroll_hover"],
        )
        self._bind_text_editing(self.log_text)
        self.log_text.configure(state="disabled")
        self.log_text.pack(fill="both", expand=True)

        # Right Inspector: Progress + Vertical 6-Stage Timeline
        p_hdr = ctk.CTkFrame(body, fg_color="transparent")
        p_hdr.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(
            p_hdr, text="执行进度", text_color=pal["text_main"],
            font=(self.ui_font[0], 14, "bold"),
        ).pack(side="left")
        self.progress_pct_label = ctk.CTkLabel(
            p_hdr, text="0%", text_color=pal["nav_active_fg"],
            font=(self.ui_font[0], 13, "bold"),
        )
        self.progress_pct_label.pack(side="right")

        self.progress_bar = ctk.CTkProgressBar(
            body,
            variable=self.progress_var,
            height=8,
            corner_radius=4,
            fg_color=pal["sub_surface"],
            progress_color=pal["accent"],
        )
        self.progress_bar.pack(fill="x", pady=(0, 6))
        self.progress_var.trace_add(
            "write",
            lambda *_a: self.progress_pct_label.configure(
                text=f"{int(round(self.progress_var.get() * 100))}%"
            ),
        )

        self.status_label = ctk.CTkLabel(
            body, text="等待任务...", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12), anchor="w",
        )
        self.status_label.pack(fill="x", pady=(0, 10))

        ctk.CTkLabel(
            body, text="流水线时间轴", text_color=pal["text_main"],
            font=(self.ui_font[0], 13, "bold"),
        ).pack(anchor="w", pady=(0, 6))
        for key, title, default_desc in (
            ("download", "01 下载 / 片段截取", "等待输入源"),
            ("transcription", "02 Whisper 语音转录", "等待执行"),
            ("translation", "03 AI 智能翻译", "等待执行"),
            ("burn", "04 字幕烧制", "等待执行"),
            ("cut", "05 剪除广告 / 敏感", "未开启 · 自动跳过"),
            ("upload", "06 多平台上传", "等待执行"),
        ):
            card = ctk.CTkFrame(
                body, height=48, corner_radius=9, fg_color=pal["sub_surface"],
                border_width=1, border_color=pal["border"],
            )
            card.pack(fill="x", pady=(0, 6))
            card.pack_propagate(False)
            left_info = ctk.CTkFrame(card, fg_color="transparent")
            left_info.pack(side="left", fill="y", padx=(12, 6), pady=5)
            lbl = ctk.CTkLabel(
                left_info, text=title, text_color=pal["text_muted"],
                font=(self.ui_font[0], 12, "bold"), anchor="w",
            )
            lbl.pack(anchor="w")
            sub_lbl = ctk.CTkLabel(
                left_info, text=default_desc, text_color=pal["text_muted"],
                font=(self.ui_font[0], 10), anchor="w",
            )
            sub_lbl.pack(anchor="w")
            state_lbl = ctk.CTkLabel(
                card, text="待命", text_color=pal["text_muted"],
                font=(self.ui_font[0], 11, "bold"),
            )
            state_lbl.pack(side="right", padx=12)
            self._studio_timeline_cards[key] = (card, lbl, sub_lbl, state_lbl)

        self.log_pause_btn = self._s_button(
            footer, "开始执行", self._run_or_pause, variant="primary",
            height=42, corner_radius=9, font=(self.ui_font[0], 14, "bold"),
        )
        self.log_pause_btn.pack(fill="x", pady=(0, 8))
        b_row = ctk.CTkFrame(footer, fg_color="transparent")
        b_row.pack(fill="x")
        b_row.grid_columnconfigure((0, 1), weight=1)
        self.log_stop_btn = self._s_button(
            b_row, "中止任务", self.stop_process, variant="danger", state="disabled",
            height=34, font=(self.ui_font[0], 13, "bold"),
        )
        self.log_stop_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self._s_button(
            b_row, "打开目录", self._open_output_folder, height=34,
            font=(self.ui_font[0], 13, "bold"),
        ).grid(row=0, column=1, sticky="ew", padx=(4, 0))

    def _on_studio_log_filter(self, label):
        mapping = {"全部": "all", "关键阶段": "step", "警告与错误": "warn"}
        self._studio_log_filter = mapping.get(label, "all")
        self._render_studio_logs()

    def _log_matches_filter(self, line):
        text = str(line)
        kw = self.log_search_var.get().strip().lower() if hasattr(self, "log_search_var") else ""
        if kw and kw not in text.lower():
            return False
        if self._studio_log_filter == "step":
            return any(m in text for m in ("🎬", "🎙️", "🌍", "🔥", "开始上传", "✅"))
        if self._studio_log_filter == "warn":
            return any(m in text for m in ("⚠️", "❌", "ERROR", "WARN", "失败"))
        return True

    def _render_studio_logs(self):
        if not hasattr(self, "log_text"):
            return
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        filtered = [ln for ln in self._studio_log_lines if self._log_matches_filter(ln)]
        if filtered:
            self.log_text.insert("end", "\n".join(filtered) + "\n")
            self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _copy_all_studio_logs(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(self._studio_log_lines))

    def _open_output_folder(self):
        target = self.output_dir_var.get().strip() or BASE_OUTPUT_DIR
        if os.path.exists(target) and sys.platform == "darwin":
            subprocess.Popen(["open", target])

    def start_process(self):
        if self.input_var.get().strip():
            self._studio_log_lines = []
        return super().start_process()

    def log(self, msg):
        is_p = "Progress:" in msg or "%" in msg
        if is_p and self.last_was_progress and self._studio_log_lines:
            self._studio_log_lines[-1] = msg
        else:
            self._studio_log_lines.append(msg)
        self.last_was_progress = is_p
        self._render_studio_logs()
        self._update_progress_from_log(msg)
        if any(e in msg for e in ("🎬", "🎙️", "🌍", "🔥")):
            self.status_label.configure(text=msg.strip())
            self._refresh_header_meta()

    def _reset_progress(self, stage=None):
        self._studio_active_stage = None
        pal = self._palette()
        cut_on = bool(
            getattr(self, "remove_ads_var", None) and self.remove_ads_var.get()
        ) or bool(
            getattr(self, "remove_sensitive_var", None)
            and self.remove_sensitive_var.get()
        )
        for key, (card, lbl, sub_lbl, st_lbl) in self._studio_timeline_cards.items():
            card.configure(fg_color=pal["sub_surface"], border_color=pal["border"])
            lbl.configure(text_color=pal["text_muted"])
            if key == "cut":
                sub_lbl.configure(
                    text="等待执行" if cut_on else "未开启 · 自动跳过",
                    text_color=pal["text_muted"],
                )
            else:
                sub_lbl.configure(text="等待执行", text_color=pal["text_muted"])
            st_lbl.configure(text="待命", text_color=pal["text_muted"])
        # super() re-enters a stage for resume flows, so the cards are cleared
        # first and the resumed stage paints last instead of being clobbered.
        super()._reset_progress(stage=stage)

    def _enter_progress_stage(self, stage):
        super()._enter_progress_stage(stage)
        pal = self._palette()
        order = ("download", "transcription", "translation", "burn", "cut", "upload")
        idx = order.index(stage) if stage in order else -1
        self._studio_active_stage = stage if idx >= 0 else None
        cut_on = bool(
            getattr(self, "remove_ads_var", None) and self.remove_ads_var.get()
        ) or bool(
            getattr(self, "remove_sensitive_var", None)
            and self.remove_sensitive_var.get()
        )
        for i, key in enumerate(order):
            card, lbl, sub_lbl, st_lbl = self._studio_timeline_cards[key]
            if key == "cut" and not cut_on:
                card.configure(fg_color=pal["sub_surface"], border_color=pal["border"])
                lbl.configure(text_color=pal["text_muted"])
                sub_lbl.configure(text="未开启 · 自动跳过", text_color=pal["text_muted"])
                st_lbl.configure(text="跳过", text_color=pal["text_muted"])
                continue
            if i < idx:
                card.configure(fg_color=pal["sub_surface"], border_color=pal["border"])
                lbl.configure(text_color=pal["text_main"])
                sub_lbl.configure(text="已完成", text_color=pal["text_muted"])
                st_lbl.configure(text="已完成", text_color=pal["ok_fg"])
            elif i == idx:
                card.configure(fg_color=pal["nav_active_bg"], border_color=pal["accent"])
                lbl.configure(text_color=pal["nav_active_fg"])
                sub_lbl.configure(text="正在执行中...", text_color=pal["nav_active_fg"])
                st_lbl.configure(text="进行中", text_color=pal["nav_active_fg"])
            else:
                card.configure(fg_color=pal["sub_surface"], border_color=pal["border"])
                lbl.configure(text_color=pal["text_muted"])
                sub_lbl.configure(text="待命", text_color=pal["text_muted"])
                st_lbl.configure(text="待命", text_color=pal["text_muted"])

    def _finish_progress(self, ok=True):
        """Settle the card that was in flight when the worker ended.

        The upload stage is the last one, so no later stage ever arrives to
        flip it from "in progress" to done; without this the timeline kept
        blinking "进行中" under a finished run.
        """
        super()._finish_progress(ok=ok)
        stage = getattr(self, "_studio_active_stage", None)
        if not stage:
            return
        self._studio_active_stage = None
        card, lbl, sub_lbl, st_lbl = self._studio_timeline_cards[stage]
        pal = self._palette()
        card.configure(fg_color=pal["sub_surface"], border_color=pal["border"])
        lbl.configure(text_color=pal["text_main"])
        if ok:
            sub_lbl.configure(text="已完成", text_color=pal["text_muted"])
            st_lbl.configure(text="已完成", text_color=pal["ok_fg"])
        else:
            sub_lbl.configure(text="已结束", text_color=pal["text_muted"])
            st_lbl.configure(text="未完成", text_color=pal["warn_fg"])

    def _set_run_state(self, state):
        pal = self._palette()
        self._run_state = state
        if state == "idle":
            cnt = sum(1 for _, (_, _, _, var) in self._studio_stage_rows.items() if var.get())
            self.start_btn.configure(
                state="normal", text=f"开始处理 · {cnt} 个环节",
                fg_color=pal["accent"], hover_color=pal["accent_hover"], text_color="#FFFFFF",
            )
            self.stop_btn.configure(state="disabled")
            if hasattr(self, "log_pause_btn"):
                self.log_pause_btn.configure(text="开始执行")
                self.log_stop_btn.configure(state="disabled")
        else:
            label = "继续执行" if state == "paused" else "暂停执行"
            self.start_btn.configure(
                state="normal", text=label,
                fg_color=pal["accent"], hover_color=pal["accent_hover"], text_color="#FFFFFF",
            )
            self.stop_btn.configure(state="normal")
            if hasattr(self, "log_pause_btn"):
                self.log_pause_btn.configure(text=label)
                self.log_stop_btn.configure(state="normal")
        for btn in (getattr(self, "ui_mode_btn", None), getattr(self, "theme_toggle_btn", None)):
            if btn is not None:
                btn.configure(state="normal" if state == "idle" else "disabled")
        if hasattr(self, "header_status"):
            status_map = {"idle": "空闲待命", "running": "运行中", "paused": "已暂停"}
            self.header_status.configure(text=status_map.get(state, "空闲待命"))

    # --- Page 6: History ---
    def _build_history_page(self):
        pal = self._palette()
        center, body, footer = self._s_inspector_shell(self._studio_pages["history"])

        tb_card, tb_in = self._s_card(center, padx=12, pady=8)
        tb_card.pack(fill="x", pady=(0, 12))
        self.history_search_var = tk.StringVar(value="")
        self.history_search_var.trace_add("write", lambda *_a: self._render_studio_history_rows())
        self._s_entry(
            tb_in, textvariable=self.history_search_var, width=220, height=30,
            placeholder_text="搜索项目或 URL...",
        ).pack(side="left", padx=(0, 8))
        self.history_filter_seg = self._s_seg(
            tb_in,
            values=["全部", "已完成", "待补全"],
            command=self._on_studio_history_filter,
            height=26,
            fill_equal=False,
        )
        self.history_filter_seg.pack(side="left")
        self.history_filter_seg.set("全部")
        self._s_button(
            tb_in, "刷新列表", self.refresh_history, width=88, height=30,
            font=(self.ui_font[0], 12, "bold"),
        ).pack(side="right")

        self.history_columns = (
            ("time", "最近更新", 120),
            ("name", "视频项目", 360),
            ("status", "完成状态", 120),
        )
        self._history_col_widths = {i: w for i, (_, _, w) in enumerate(self.history_columns)}
        self._history_selected = None
        self._history_selected_explicit = False
        self._history_rows = []
        self._history_row_texts = {}
        self._history_cells = {}
        self._history_clip = ""

        table_card = ctk.CTkFrame(
            center,
            corner_radius=12,
            fg_color=pal["panel_bg"],
            border_width=1,
            border_color=pal["border"],
        )
        table_card.pack(fill="both", expand=True)

        col_hdr = ctk.CTkFrame(
            table_card, height=36, corner_radius=0, fg_color=pal["sub_surface"]
        )
        col_hdr.pack(fill="x", padx=2, pady=(2, 0))
        col_hdr.pack_propagate(False)
        ctk.CTkLabel(
            col_hdr, text="最近更新", width=110, anchor="w",
            text_color=pal["text_muted"], font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left", padx=(12, 8))
        ctk.CTkLabel(
            col_hdr, text="视频项目", anchor="w",
            text_color=pal["text_muted"], font=(self.ui_font[0], 12, "bold"),
        ).pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            col_hdr, text="完成状态", width=96, anchor="e",
            text_color=pal["text_muted"], font=(self.ui_font[0], 12, "bold"),
        ).pack(side="right", padx=(8, 14))
        ctk.CTkFrame(
            table_card, height=1, corner_radius=0, fg_color=pal["border"]
        ).pack(fill="x", padx=1)

        self.history_table = ctk.CTkScrollableFrame(
            table_card,
            fg_color=pal["panel_bg"],
            corner_radius=0,
            border_width=0,
            scrollbar_button_color=pal["scroll_btn"],
            scrollbar_button_hover_color=pal["scroll_hover"],
        )
        self.history_table.pack(fill="both", expand=True, padx=2, pady=(0, 4))
        self.history_body = ctk.CTkFrame(self.history_table, fg_color="transparent")
        self.history_body.pack(fill="x")

        # Right Inspector: Selected Task Detail
        ctk.CTkLabel(
            body, text="选中项目详情", text_color=pal["nav_active_fg"],
            font=(self.ui_font[0], 12, "bold"),
        ).pack(anchor="w", pady=(0, 4))
        self.hist_detail_name = ctk.CTkLabel(
            body, text="未选择项目", text_color=pal["text_main"],
            font=(self.ui_font[0], 15, "bold"), wraplength=310, justify="left",
        )
        self.hist_detail_name.pack(anchor="w", pady=(0, 4))
        self.hist_detail_time = ctk.CTkLabel(
            body, text="", text_color=pal["text_muted"],
            font=(self.ui_font[0], 12),
        )
        self.hist_detail_time.pack(anchor="w", pady=(0, 12))

        self.hist_detail_source = self._make_detail_box(body, "输入源")
        self.hist_detail_done = self._make_detail_box(body, "已完成环节", pal["ok_fg"])
        self.hist_detail_missing = self._make_detail_box(body, "待补全环节", pal["warn_fg"])

        self._s_button(
            footer, "续跑未完成环节", self.resume_selected_history,
            variant="primary", height=42, corner_radius=9,
            font=(self.ui_font[0], 14, "bold"),
        ).pack(fill="x", pady=(0, 8))
        self._s_button(
            footer, "载入到新建任务", self.load_selected_history_input, height=34,
            font=(self.ui_font[0], 13, "bold"),
        ).pack(fill="x")

    def _make_detail_box(self, parent, title, val_color=None):
        pal = self._palette()
        card = ctk.CTkFrame(
            parent, corner_radius=10, fg_color=pal["sub_surface"],
            border_width=1, border_color=pal["border"],
        )
        card.pack(fill="x", pady=(0, 8))
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", padx=12, pady=10)
        ctk.CTkLabel(
            inner, text=title, text_color=pal["text_muted"],
            font=(self.ui_font[0], 11, "bold"),
        ).pack(anchor="w", pady=(0, 3))
        lbl = ctk.CTkLabel(
            inner, text="--", text_color=val_color or pal["text_main"],
            font=(self.ui_font[0], 12), wraplength=290, justify="left",
        )
        lbl.pack(anchor="w")
        return lbl

    def _on_studio_history_filter(self, label):
        mapping = {"全部": "all", "已完成": "done", "待补全": "pending"}
        self._studio_history_filter = mapping.get(label, "all")
        self._render_studio_history_rows()

    def refresh_history(self):
        base_dirs = [
            BASE_OUTPUT_DIR,
            os.path.join(CURRENT_DIR, "Projects"),
            os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(CURRENT_DIR))),
                "Projects",
            ),
        ]
        custom_output = self.output_dir_var.get().strip()
        if custom_output:
            base_dirs.append(os.path.abspath(custom_output))
        base_dirs = list(dict.fromkeys(base_dirs))

        scanned = []
        for d in base_dirs:
            scanned.extend(base.scan_task_history(d))
        self.task_history = base.merge_history_records(
            base.load_history_index(), scanned
        )[:300]
        base.save_history_index(self.task_history)
        self._render_studio_history_rows()

    def _render_studio_history_rows(self):
        pal = self._palette()
        if not hasattr(self, "history_body"):
            return
        for child in self.history_body.winfo_children():
            child.destroy()
        self._studio_history_row_frames = []
        kw = self.history_search_var.get().strip().lower() if hasattr(self, "history_search_var") else ""

        matched = []
        for idx, rec in enumerate(self.task_history[:base.HISTORY_VISIBLE_ROWS]):
            pending = bool(rec.get("missing"))
            if self._studio_history_filter == "done" and pending:
                continue
            if self._studio_history_filter == "pending" and not pending:
                continue
            hay = f"{rec.get('name', '')} {rec.get('source', '')}".lower()
            if kw and kw not in hay:
                continue
            matched.append((idx, rec))

        if not matched:
            ctk.CTkLabel(
                self.history_body, text="暂无匹配的历史记录",
                text_color=pal["text_muted"], font=self.ui_font,
            ).pack(anchor="w", padx=12, pady=18)
            self._update_history_detail(None)
            self._refresh_header_meta()
            return

        for idx_in_list, (rec_idx, rec) in enumerate(matched):
            missing = list(rec.get("missing") or [])
            pending = bool(missing)
            row = ctk.CTkFrame(
                self.history_body,
                corner_radius=0,
                fg_color=pal["panel_bg"],
                border_width=0,
            )
            row.pack(fill="x")
            inner = ctk.CTkFrame(row, fg_color="transparent")
            inner.pack(fill="x", padx=12, pady=10)

            t_lbl = ctk.CTkLabel(
                inner, text=rec.get("updated_at", ""), width=110, anchor="w",
                text_color=pal["text_muted"], font=(self.ui_font[0], 12),
            )
            t_lbl.pack(side="left")

            info = ctk.CTkFrame(inner, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True, padx=(8, 8))
            n_lbl = ctk.CTkLabel(
                info, text=rec.get("name", ""), anchor="w",
                text_color=pal["text_main"], font=(self.ui_font[0], 13, "bold"),
            )
            n_lbl.pack(anchor="w")
            s_lbl = ctk.CTkLabel(
                info, text=rec.get("source") or rec.get("workdir", ""), anchor="w",
                text_color=pal["text_muted"], font=(self.ui_font[0], 11),
            )
            s_lbl.pack(anchor="w")

            badge_text = f"待{missing[0]}" if pending else "已完成"
            badge = ctk.CTkLabel(
                inner,
                text=badge_text,
                fg_color=pal["warn_bg"] if pending else pal["ok_bg"],
                text_color=pal["warn_fg"] if pending else pal["ok_fg"],
                corner_radius=10,
                padx=10,
                pady=2,
                font=(self.ui_font[0], 11, "bold"),
            )
            badge.pack(side="right")

            if idx_in_list < len(matched) - 1:
                ctk.CTkFrame(
                    self.history_body, height=1, corner_radius=0, fg_color=pal["border"]
                ).pack(fill="x")

            for widget in (row, inner, t_lbl, info, n_lbl, s_lbl, badge):
                widget.bind(
                    "<Button-1>",
                    lambda _e, i=rec_idx: self._select_studio_history(i, explicit=True),
                )
            self._studio_history_row_frames.append((rec_idx, row))

        # Keep the newest row highlighted for orientation, but do not treat it
        # as a resume target: resuming must follow an explicit click.
        self._select_studio_history(matched[0][0], explicit=False)
        self._refresh_header_meta()

    def _select_studio_history(self, rec_index, explicit=False):
        pal = self._palette()
        self._history_selected = rec_index
        self._history_selected_explicit = bool(explicit)
        for idx, row in self._studio_history_row_frames:
            active = idx == rec_index
            row.configure(
                fg_color=pal["nav_active_bg"] if active else pal["panel_bg"],
            )
        if 0 <= rec_index < len(self.task_history):
            self._update_history_detail(self.task_history[rec_index])

    def resume_selected_history(self):
        record = self._resume_target_record()
        if record is None:
            messagebox.showwarning(
                "未选择要续跑的任务",
                "请先在历史列表中点击一条记录，再续跑未完成的环节。",
            )
            return
        missing = set(record.get("missing") or [])
        if missing:
            self.transcription_enabled_var.set(any(k in missing for k in ("字幕", "转录")))
            self.translation_enabled_var.set(any(k in missing for k in ("字幕", "翻译")))
            self.burn_enabled_var.set(any(k in missing for k in ("压制", "烧制")))
            self.upload_enabled_var.set(
                any(k in missing for k in ("GDrive", "B站", "微信", "小红书", "上传"))
            )
        value = _history_input_value(record)
        if not value or not os.path.exists(value):
            self._report_missing_resume_source(record, value)
            return
        self._input_interacted = True
        self.input_var.set(value)
        self._persist_input_value(value)
        self._select_studio_page("task")
        if getattr(self, "_run_state", "idle") == "idle":
            self.start_process()

    def _resume_target_record(self):
        """The record a resume may act on.

        Only two sources are legitimate: a row the user clicked in History, or
        the run that just finished in this session. A row that is merely
        highlighted because it sorts first must never start a pipeline.
        """
        if getattr(self, "_history_selected_explicit", False):
            index = self._history_selected
            if index is not None and 0 <= index < len(self.task_history):
                return self.task_history[index]
            return None
        workdir = str(getattr(self, "last_run_workdir", "") or "").strip()
        if not workdir:
            return None
        for record in self.task_history:
            if os.path.abspath(str(record.get("workdir") or "")) == os.path.abspath(workdir):
                return record
        return None

    def _report_missing_resume_source(self, record, value):
        """Tell the user the source is gone instead of launching a doomed run."""
        name = record.get("name") or os.path.basename(str(record.get("workdir") or ""))
        detail = value or "项目文件夹里也没有视频文件"
        self.log(f"⚠️ 无法续跑「{name}」：源视频不存在（{detail}）")
        self.status_label.configure(text="⚠️ 源视频不存在，无法续跑")
        messagebox.showwarning(
            "源视频不存在",
            f"「{name}」的源视频已经不在原位置：\n{detail}\n\n"
            "请重新选择视频文件后再运行。",
        )

    def _update_history_detail(self, record):
        if not hasattr(self, "hist_detail_name"):
            return
        if record is None:
            self.hist_detail_name.configure(text="未选择项目")
            self.hist_detail_time.configure(text="")
            self.hist_detail_source.configure(text="--")
            self.hist_detail_done.configure(text="--")
            self.hist_detail_missing.configure(text="--")
            return
        self.hist_detail_name.configure(text=record.get("name", ""))
        self.hist_detail_time.configure(text=f"最近更新：{record.get('updated_at', '')}")
        self.hist_detail_source.configure(text=record.get("source") or record.get("workdir", ""))
        self.hist_detail_done.configure(text=" · ".join(record.get("completed", [])) or "无")
        self.hist_detail_missing.configure(text=" · ".join(record.get("missing", [])) or "无（全部完成）")

    # --- Live bindings for style/model summaries ---
    def _bind_live_studio_summaries(self):
        for name in (
            "layout_var", "main_lang_var", "cn_font_var", "cn_size_var", "cn_color_var",
            "en_font_var", "en_size_var", "en_color_var", "jp_font_var", "jp_size_var",
            "jp_color_var", "note_font_var", "note_size_var", "note_color_var",
        ):
            getattr(self, name).trace_add("write", lambda *_a: self._sync_studio_track_summaries())
        self.layout_var.trace_add(
            "write",
            lambda *_a: self.style_layout_seg.set(self.layout_var.get())
            if self.style_layout_seg.get() != self.layout_var.get() else None,
        )
        self.main_lang_var.trace_add(
            "write",
            lambda *_a: self.style_main_seg.set(self.main_lang_var.get())
            if self.style_main_seg.get() != self.main_lang_var.get() else None,
        )
        for v_name in (
            "llm_model_var",
            "trans_mode_var",
            "whisper_var",
            "asr_category_var",
            "local_asr_model_var",
            "cloud_asr_model_var",
            "local_subtitle_var",
        ):
            getattr(self, v_name).trace_add(
                "write",
                lambda *_a: (
                    self._sync_studio_task_inspector(),
                    self._sync_studio_vendor_buttons(),
                    self._sync_studio_asr_category(),
                ),
            )
        self._sync_studio_track_summaries()
        self._sync_studio_vendor_buttons()
        self._sync_studio_asr_category()
