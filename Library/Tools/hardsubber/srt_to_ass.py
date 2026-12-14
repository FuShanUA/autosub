

import sys
import re
import os
import json
import argparse
import subprocess
import copy
import ctypes

def srt_timestamp_to_ass(timestamp):
    try:
        h, m, s_ms = timestamp.split(':')
        s, ms = s_ms.split(',')
        ms = int(ms) // 10
        return f"{int(h)}:{m}:{s}.{ms:02d}"
    except:
        return "0:00:00.00"

def parse_srt(file_path):
    with open(file_path, 'r', encoding='utf-8') as f:
        content = f.read().lstrip('\ufeff')
    content = content.replace('\r\n', '\n')
    blocks = re.split(r'\n\n+|(?<=\d)\n\n+(?=\d)', content.strip())
    
    parsed_dict = {}
    order = []

    for block in blocks:
        lines = [l.strip() for l in block.split('\n') if l.strip()]
        if len(lines) < 2: continue

        first_idx = 0
        if not lines[0].isdigit() and '-->' in lines[0]:
            first_idx = 0
        elif lines[0].isdigit():
            first_idx = 1

        if first_idx >= len(lines): continue
        time_line = lines[first_idx]
        text_lines = lines[first_idx+1:]

        if '-->' not in time_line: continue

        try:
            s, e = time_line.split(' --> ')
            start = srt_timestamp_to_ass(s.strip())
            end = srt_timestamp_to_ass(e.split(' ')[0].strip())
            # Safety: if Start > End (can happen with speaker diarization
            # overlapping segments), swap them. Only affects invalid blocks.
            def _ass_to_seconds(ts):
                parts = ts.split(':')
                return int(parts[0])*3600 + int(parts[1])*60 + float(parts[2])
            if _ass_to_seconds(start) > _ass_to_seconds(end):
                start, end = end, start
        except: continue

        cn_parts = []
        en_parts = []
        
        # Check if any line in the block contains Chinese characters
        has_cn_any = any(re.search(r'[\u4e00-\u9fff]', line) for line in text_lines)
        
        for idx, line in enumerate(text_lines):
            line = line.replace('\\n', '\n')
            sub_lines = line.split('\n')
            for sub in sub_lines:
                # Heuristic: Contains Japanese kana (hiragana/katakana)?
                # Kana is unique to Japanese — if present, this line is Japanese,
                # not Chinese, even though it also contains kanji.
                if re.search(r'[\u3040-\u30ff\u31f0-\u31ff]', sub):
                    # Strip spaces between CJK characters (Whisper artifact).
                    # Japanese ASR inserts spaces between every character;
                    # remove them so text renders naturally. Keep spaces
                    # around ASCII words (e.g. "LayerX", "AI").
                    sub = re.sub(r'(?<=[\u3040-\u30ff\u31f0-\u31ff\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])\s+(?=[\u3040-\u30ff\u31f0-\u31ff\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])', '', sub)
                    en_parts.append(sub)  # route Japanese to the EN track
                elif re.search(r'[\u4e00-\u9fff]', sub):
                    cn_parts.append(sub)
                elif has_cn_any:
                    # If this block contains Chinese elsewhere, this line without Chinese is English
                    en_parts.append(sub)
                else:
                    # No Chinese anywhere in this block, so it is English-only
                    en_parts.append(sub)

        # Join with ASS newline
        cn_text = "\\N".join(cn_parts)
        en_text = "\\N".join(en_parts)

        key = (start, end)
        if key in parsed_dict:
            # Merge with existing block for the same timestamp
            prev = parsed_dict[key]
            if cn_text:
                if not prev['cn']:
                    prev['cn'] = cn_text
                else:
                    # Avoid duplicate text additions
                    prev_cn_lines = prev['cn'].split("\\N")
                    if cn_text not in prev_cn_lines:
                        prev['cn'] += "\\N" + cn_text
            if en_text:
                if not prev['en']:
                    prev['en'] = en_text
                else:
                    prev_en_lines = prev['en'].split("\\N")
                    if en_text not in prev_en_lines:
                        prev['en'] += "\\N" + en_text
        else:
            parsed_dict[key] = {'s': start, 'e': end, 'cn': cn_text, 'en': en_text}
            order.append(key)

    return [parsed_dict[k] for k in order]

def convert_markdown_to_ass(text):
    """
    Converts Simple Markdown to ASS tags.
    - **Bold** -> {\\b1}Bold{\\b0}
    - *Italic* -> {\\i1}Italic{\\i0}
    - Removes other MD tokens if not supported.
    """
    if not text: return text

    # 1. Bold (**...**)
    # Use non-greedy match
    text = re.sub(r'\*\*(.*?)\*\*', r'{\\b1}\1{\\b0}', text)

    # 2. Italic (*...*)
    # Avoid overlapping with bold if already processed
    text = re.sub(r'\*(.*?)\*', r'{\\i1}\1{\\i0}', text)

    # Clean up any leftover markdown symbols if they were unmatched or nested weirdly
    # Actually, let's keep it simple. If regex didn't catch it, maybe it shouldn't be removed?
    # But user asked: "If not convertible, remove it".
    # Let's remove standalone `**` or `*` if they look like markup?
    # Safe approach: Just leave them if they didn't match pairs.
    # Or, do a cleanup pass for `**`

    return text

def get_visual_length(text):
    """Calculates length where Chinese/Full-width = 1.0 and English/ASCII = 0.60."""
    # Strip ASS tags for length calculation
    clean = re.sub(r'{\\.*?}', '', text)
    length = 0
    for char in clean:
        if ord(char) > 255:
            length += 1
        else:
            length += 0.60
    return length

def auto_wrap(text, max_units=32, is_chinese=True):
    """
    Wrapping logic based on visual units (Chinese=1, English=0.60).
    Ensures box calculation is accurate and screen space is used efficiently.
    Prefers breaking at punctuation for Chinese.
    """
    if not text: return ""

    # If it's already within limits, don't touch it
    if get_visual_length(text) <= max_units:
        return text

    # Heuristic: If we are only slightly over (e.g. 1-2 characters),
    # maybe don't wrap to avoid orphans?
    # But for a robust box calculation, it's safer to wrap.
    # Let's use a 10% overflow tolerance for "unwrappable" looks.
    if get_visual_length(text) <= max_units * 1.1:
        return text

    parts = []
    while get_visual_length(text) > max_units:
        # We need to find a character index 'cut' such that visual_length(text[:cut]) <= max_units
        cut = 0
        current_v = 0
        while cut < len(text) and current_v < max_units:
            if ord(text[cut]) > 255:
                current_v += 1
            else:
                current_v += 0.60
            cut += 1

        # Now 'cut' is our maximum possible character index.
        # For English, we try to find a space near this point.
        if not is_chinese:
            last_space = text.rfind(' ', 0, cut + 1)
            last_punct = -1
            for p in ['.', ',', '!', '?', ';', ':']:
                idx = text.rfind(p, 0, cut + 1)
                if idx > last_punct:
                    last_punct = idx

            if last_punct > cut * 0.5:
                cut = last_punct + 1
            elif last_space > cut * 0.5:
                cut = last_space
        else:
            # Smart Chinese breaking: prefer punctuation
            # Full-width punctuation list
            chinese_puncts = ['，', '。', '？', '！', '；', '：', '、', '”', '）', '】']
            last_punct = -1
            for p in chinese_puncts:
                idx = text.rfind(p, 0, cut + 1)
                if idx > last_punct:
                    last_punct = idx

            # If we found a punct reasonably far into the line (not right at start), break there
            if last_punct > cut * 0.4:
                cut = last_punct + 1

        # Guard against 0 cut (safety)
        if cut == 0: cut = 1

        parts.append(text[:cut].strip())
        text = text[cut:].strip()

    if text:
        parts.append(text)
    return "\\N".join(parts)



def _ass_to_seconds(ts):
    parts = str(ts).split(':')
    try:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    except (IndexError, ValueError):
        return 0.0


def _seconds_to_ass(seconds):
    total = max(0.0, float(seconds))
    h = int(total // 3600)
    m = int((total % 3600) // 60)
    s = total % 60
    return f"{h}:{m:02d}:{int(s):02d}.{int(round((s - int(s)) * 100)):02d}"


def parse_annotations(path):
    """Load glossary notes from a .notes.srt or .annotations.json file."""
    notes = []
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".json":
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for item in data if isinstance(data, list) else []:
                try:
                    start = float(item.get("start", 0.0))
                    end = float(item.get("end", start))
                    term = str(item.get("term", "")).strip()
                    note = str(item.get("note", "")).strip()
                    text = f"{term}：{note}" if term and note else (note or term)
                    if text:
                        notes.append({"start": start, "end": end, "text": text})
                except Exception:
                    continue
        else:
            for block in parse_srt(path):
                text = (block.get("cn") or block.get("en") or "").replace("\\N", " ").strip()
                if text:
                    notes.append({
                        "start": _ass_to_seconds(block["s"]),
                        "end": _ass_to_seconds(block["e"]),
                        "text": text,
                    })
    except Exception as e:
        print(f"⚠️ Could not read annotations from {path}: {e}")
        return []
    notes.sort(key=lambda n: n["start"])
    return notes


# Per-track type styles are a multi-select of normal / italic / bold /
# outline, stored as a "+"-joined canonical string (e.g. "italic+outline").
# Only "outline" draws a stroke, so its colour control is gated on it.
SUBTITLE_TYPE_PARTS = ("normal", "italic", "bold", "outline")
DEFAULT_SUBTITLE_TYPE = "bold"
DEFAULT_NOTE_TYPE = "italic+outline"

# Where the subtitle block sits in the frame. Glossary notes take the opposite
# edge so the two bands never collide; a centred block leaves the top free,
# which is where notes have always sat.
SUB_POSITIONS = ("bottom", "top", "middle")
DEFAULT_SUB_POSITION = "bottom"
# ASS \an anchors: bottom-centre, top-centre, middle-centre.
SUB_POSITION_ALIGN = {"bottom": 2, "top": 8, "middle": 5}
# Default offset from the anchored edge, percent of frame height. The top
# anchor keeps clear of phone status bars, notches and player chrome.
SUB_EDGE_DEFAULTS = {"bottom": 3.5, "top": 10.0, "middle": 3.5}


def normalize_subtitle_type(value, default=DEFAULT_SUBTITLE_TYPE):
    raw = [p.strip().lower() for p in str(value or "").split("+")]
    parts = [p for p in raw if p in SUBTITLE_TYPE_PARTS]
    if not parts:
        parts = [p for p in str(default).split("+") if p in SUBTITLE_TYPE_PARTS] or ["normal"]
    parts = [p for p in parts if p != "normal"]
    if not parts:
        return "normal"
    return "+".join(p for p in SUBTITLE_TYPE_PARTS if p in parts)


def subtitle_type_flags(value, default=DEFAULT_SUBTITLE_TYPE):
    parts = set(normalize_subtitle_type(value, default).split("+"))
    return {
        "bold": 1 if "bold" in parts else 0,
        "italic": 1 if "italic" in parts else 0,
        "outline": 2 if "outline" in parts else 0,
    }


try:
    import tkinter as tk
    from tkinter import ttk, messagebox
    HAS_TKINTER = True
except ImportError:
    HAS_TKINTER = False

class TkinterConfig:
    def __init__(self):
        self.mode = "bilingual"
        self.main_lang = "cn"
        # Try STKaiti (华文楷体) first, then KaiTi
        # In a real environment we might check os.fonts but this is a simple script.
        # Let's set default to "STKaiti" as it's cleaner on Windows usually.
        self.cn_font = "STKaiti"
        self.cn_color = "&H0000FFFF" # Default Yellow
        self.cn_size = "middle"
        self.en_font = "Arial"
        self.en_color = "&H00FFFFFF"
        self.en_size = "middle"
        # Japanese font: used for kana-bearing text. Shares color/size with EN.
        # Hiragino Sans on macOS, Yu Gothic on Windows, fallback to en_font.
        self.ja_font = "Hiragino Sans"
        # Japanese runs inside either track. None follows the English track so
        # existing projects keep their current look until configured.
        self.ja_size = None
        self.ja_type = None
        self.ja_color = None
        self.ja_outline_color = None
        # Per-character pop-in. Off by default so existing projects keep
        # producing byte-identical ASS.
        self.char_pop = False
        self.char_pop_fade = 120  # ms one character's pop/fade animation takes
        self.char_pop_mode = "bounce"  # "bounce" overshoots, "fade" only reveals

        # On-screen glossary notes, drawn as a band near the top of the frame.
        self.annotations = []      # [{'start','end','text'}] in seconds
        self.note_font = None      # None -> reuse cn_font
        self.note_size = None      # None -> derived from the CN subtitle size
        self.note_color = "&H00FFFFFF"
        # Percent of frame height, measured from whichever edge the note band
        # is anchored to. Kept off the edge itself so platform chrome (player
        # nav, badges, live counters) never sits on the notes.
        self.note_top = 12
        # Default note look: plain white italic text with a black outline and
        # no background box, so the band reads as a caption rather than a
        # second subtitle. All of it is overridable from the CLI/GUI.
        self.note_box = False
        self.note_outline_color = "&H00000000"
        self.note_box_color = "Black"
        self.note_box_opacity = 62
        # Optional ring drawn around a box fill. Empty means no border, which
        # keeps the flat look every existing project already has.
        self.note_border_color = ""
        self.sub_border_color = ""
        # Type styles per track: normal / italic / bold / outline.
        self.cn_type = DEFAULT_SUBTITLE_TYPE
        self.en_type = DEFAULT_SUBTITLE_TYPE
        self.note_type = DEFAULT_NOTE_TYPE
        # Subtitle block offset from the edge it is anchored to, percent of
        # height. Which edge that is follows sub_position.
        self.sub_bottom = 3.5
        self.sub_position = DEFAULT_SUB_POSITION
        # Per-track stroke colours (ASS &HBBGGRR).
        self.cn_outline_color = "&H00000000"
        self.en_outline_color = "&H00000000"

        self.bg_box = True # Default enabled
        self.bg_opacity = 81 # Preserves the previous fixed alpha value (&H30&)
        # Background box fill. Values are ASS &HBBGGRR bodies; the alpha is
        # applied separately through \alpha so opacity stays independent.
        self.bg_color = "Black"
        self.box_color_map = {
            "Black": "101010",
            "Gray": "404040",
            "Navy": "382818",
            "Dark Green": "283818",
            "Dark Red": "181838",
        }

        self.width = 1920
        self.height = 1080

        self.finished = False # Status flag

        # Derived values
        self.size_map = {
            "big": {"cn": 70, "en": 46, "cn_wrap": 26, "en_wrap": 60},
            "middle": {"cn": 58, "en": 38, "cn_wrap": 32, "en_wrap": 70},
            "small": {"cn": 46, "en": 30, "cn_wrap": 40, "en_wrap": 85}
        }
        self.color_map = {
            "White": "&H00FFFFFF",
            "Yellow": "&H0000FFFF",
            "Black": "&H00000000",
            "Gold": "&H0000D7FF",
            "Golden": "&H0000D7FF",
            "Blue": "&H00FF0000",
            "Green": "&H0000FF00",
            # The GUI offers Gray for the secondary track; without a mapping the
            # literal name would be written into PrimaryColour and break the burn.
            "Gray": "&H00C8C8C8",
            "Grey": "&H00C8C8C8",
            "Orange": "&H00008CFF",
            "Red": "&H005050FF",
            "Pink": "&H00B478FF",
            "Purple": "&H00FF78BE",
            "Cyan": "&H00FFDC50"
        }
        # Invert map for display
        self.hex_to_name = {v: k for k, v in self.color_map.items()}
        # Add defaults if missing
        if self.cn_color not in self.hex_to_name: self.hex_to_name[self.cn_color] = self.cn_color
        if self.en_color not in self.hex_to_name: self.hex_to_name[self.en_color] = self.en_color


    def wizard(self):
        if not HAS_TKINTER:
            raise ImportError("Tkinter/GUI is not supported on this system.")
        root = tk.Tk()
        root.title("Subtitle Style Config")
        root.geometry("400x550")

        # Variables with defaults
        self.var_mode = tk.StringVar(value=self.mode)
        self.var_main = tk.StringVar(value=self.main_lang)
        self.var_size = tk.StringVar(value=self.cn_size)

        self.var_cn_color = tk.StringVar(value=self.hex_to_name.get(self.cn_color, "Gold"))
        self.var_en_color = tk.StringVar(value=self.hex_to_name.get(self.en_color, "White"))

        self.var_bg_box = tk.BooleanVar(value=self.bg_box)

        pad = {'padx': 20, 'pady': 5, 'sticky': 'w'}

        # 1. Mode
        ttk.Label(root, text="Subtitle Mode", font=("Arial", 11, "bold")).pack(pady=(15, 5))
        f_mode = ttk.Frame(root)
        f_mode.pack(fill=tk.X, padx=20)
        ttk.Radiobutton(f_mode, text="Bilingual (CN + EN)", variable=self.var_mode, value="bilingual").pack(anchor='w')
        ttk.Radiobutton(f_mode, text="Chinese Only", variable=self.var_mode, value="cn").pack(anchor='w')
        ttk.Radiobutton(f_mode, text="English Only", variable=self.var_mode, value="en").pack(anchor='w')

        # 2. Main Language
        ttk.Label(root, text="Main Language (for Bilingual)", font=("Arial", 11, "bold")).pack(pady=(15, 5))
        f_main = ttk.Frame(root)
        f_main.pack(fill=tk.X, padx=20)
        ttk.Radiobutton(f_main, text="Chinese Top (Default)", variable=self.var_main, value="cn").pack(anchor='w')
        ttk.Radiobutton(f_main, text="English Top", variable=self.var_main, value="en").pack(anchor='w')

        # 3. Size
        ttk.Label(root, text="Font Size", font=("Arial", 11, "bold")).pack(pady=(15, 5))
        f_size = ttk.Frame(root)
        f_size.pack(fill=tk.X, padx=20)
        ttk.Radiobutton(f_size, text="Big (Video-filling)", variable=self.var_size, value="big").pack(anchor='w')
        ttk.Radiobutton(f_size, text="Middle (Standard)", variable=self.var_size, value="middle").pack(anchor='w')
        ttk.Radiobutton(f_size, text="Small (Compact)", variable=self.var_size, value="small").pack(anchor='w')

        # 4. Colors
        ttk.Label(root, text="Text Colors", font=("Arial", 11, "bold")).pack(pady=(15, 5))
        f_color = ttk.Frame(root)
        f_color.pack(fill=tk.X, padx=20)

        colors = list(self.color_map.keys())

        ttk.Label(f_color, text="Chinese Color:").grid(row=0, column=0, sticky='w', pady=5)
        cb_cn = ttk.Combobox(f_color, textvariable=self.var_cn_color, values=colors, state="readonly")
        cb_cn.grid(row=0, column=1, padx=10)

        ttk.Label(f_color, text="English Color:").grid(row=1, column=0, sticky='w', pady=5)
        cb_en = ttk.Combobox(f_color, textvariable=self.var_en_color, values=colors, state="readonly")
        cb_en.grid(row=1, column=1, padx=10)

        # 5. Background Box
        ttk.Checkbutton(root, text="Enable Background Box", variable=self.var_bg_box).pack(pady=(15, 5))

        # Submit
        def on_submit():
            self.mode = self.var_mode.get()
            self.main_lang = self.var_main.get()

            # Apply size to both (simplified logic as per previous wizard)
            s = self.var_size.get()
            self.cn_size = s
            self.en_size = s

            # Map Config Colors
            cn_n = self.var_cn_color.get()
            en_n = self.var_en_color.get()
            self.cn_color = self.color_map.get(cn_n, self.cn_color)
            self.en_color = self.color_map.get(en_n, self.en_color)

            self.bg_box = self.var_bg_box.get()


            self.finished = True
            root.destroy()

        ttk.Button(root, text="Generate ASS", command=on_submit).pack(pady=30, fill=tk.X, padx=40)

        # Focus window
        root.lift()
        root.attributes('-topmost',True)
        root.after_idle(root.attributes,'-topmost',False)

        root.mainloop()

    def get_metrics(self, lang):
        if lang == 'ja':
            size_key = str(self.ja_size) if self.ja_size else self.en_size
        else:
            size_key = self.cn_size if lang == 'cn' else self.en_size

        # --- Resolution Adaptive Scaling ---
        # Base design resolution is 1080p (height 1080, width 1920)
        # Font sizes in size_map and GUI defaults (60) are designed for 1080p height.
        h_scale = self.height / 1080.0
        w_scale = self.width / 1080.0

        is_vertical = self.width < self.height

        # Adaptive font scaling factor
        if is_vertical:
             # For vertical videos, width is the limiting factor for subtitle space.
             # Scale font based on width relative to 1080 so subtitles fit the
             # narrow screen instead of overflowing.
             # Apply a 1.3x readability boost so Chinese text isn't too small on
             # narrow phone screens (e.g. 608px wide Shorts).
             font_scale = w_scale * 1.3
        else:
             font_scale = h_scale

        # 1. Resolve base metrics
        if size_key in self.size_map:
            base = self.size_map[size_key]
            s_base = base['cn'] if lang == 'cn' else base['en']
        else:
            try:
                s_base = int(size_key)
            except:
                # Fallback to middle
                base = self.size_map["middle"]
                s_base = base['cn'] if lang == 'cn' else base['en']

        # 2. Calculate Final Adaptive Font Size
        s_final = int(s_base * font_scale)

        # Guardrail: minimum readable size
        if s_final < 14:
            s_final = 14

        # 3. Calculate Final Adaptive Wrap (in visual units: Chinese = 1.0, English = 0.60)
        h_margin = int(self.width * 0.04)
        safe_width = self.width - 2 * h_margin - 60 # 60px safety buffer
        wrap_final = int(safe_width / s_final)

        # Guardrails for readability (converted to visual units)
        if is_vertical:
             # In vertical videos, don't allow too many characters per line
             if lang == 'cn': wrap_final = min(wrap_final, 14)
             else: wrap_final = min(wrap_final, 28)
        else:
             # In landscape, keep it reasonable
             if lang == 'cn': wrap_final = min(wrap_final, 30)
             else: wrap_final = min(wrap_final, int(80 * 0.60)) # ~48 visual units (approx 80 English chars)

        return s_final, wrap_final


BOX_BORDER_NONE = ("", "none", "null", "无")


def _box_hex(config, value, fallback="101010"):
    """ASS &HBBGGRR body for a box colour name or literal.

    Unusable or empty values resolve to fallback, so a border becomes "" (no
    ring) while a fill still gets a paintable colour.
    """
    raw = str(value or "").strip()
    if raw.lower() in BOX_BORDER_NONE:
        return fallback
    mapped = config.box_color_map.get(raw) or config.color_map.get(raw) or raw
    digits = str(mapped).replace("&H", "").replace("&", "").strip()
    if len(digits) == 8 and digits[:2].upper() == "00":
        digits = digits[2:]
    if len(digits) != 6:
        return fallback
    try:
        int(digits, 16)
    except ValueError:
        return fallback
    return digits


def _border_width(height):
    """Border ring thickness, scaled from the 1080p design resolution."""
    return max(2, int(round(float(height) * 3.0 / 1080.0)))


def _rect_path(x_l, y_t, x_r, y_b):
    return f"m {x_l} {y_t} l {x_r} {y_t} l {x_r} {y_b} l {x_l} {y_b}"


def _drawing_code(hex_color, alpha, path, fade_ms=0):
    alpha_tag = f"\\alpha&H{alpha:02X}&"
    if fade_ms:
        # Start fully transparent and fade in with the first revealed
        # character, so a per-character reveal never paints an empty box on
        # the opening frame.
        alpha_tag = f"\\alpha&HFF&\\t(0,{int(fade_ms)},{alpha_tag})"
    return (
        f"{{\\an7\\pos(0,0)\\p1\\c&H{hex_color}&\\3c&H{hex_color}&"
        f"{alpha_tag}}}{path} {{\\p0}}"
    )


def _box_drawings(x_l, y_t, x_r, y_b, fill_hex, border_hex="", border_w=0):
    """(colour, path) pairs painting one box: an optional ring plus the fill.

    The ring is four edge quads hugging the box outline rather than a full
    rectangle under the fill, so the two colours never overlap and each keeps
    the opacity the user picked.
    """
    inner_ok = (
        border_hex
        and border_w > 0
        and (x_r - x_l) > 2 * border_w
        and (y_b - y_t) > 2 * border_w
    )
    if not inner_ok:
        return [(fill_hex, _rect_path(x_l, y_t, x_r, y_b))]
    ix_l, iy_t = x_l + border_w, y_t + border_w
    ix_r, iy_b = x_r - border_w, y_b - border_w
    ring = " ".join((
        _rect_path(x_l, y_t, x_r, iy_t),
        _rect_path(x_l, iy_b, x_r, y_b),
        _rect_path(x_l, iy_t, ix_l, iy_b),
        _rect_path(ix_r, iy_t, x_r, iy_b),
    ))
    return [
        (border_hex, ring),
        (fill_hex, _rect_path(ix_l, iy_t, ix_r, iy_b)),
    ]


def _char_pop_content(text, duration_ms, fade_ms):
    """Wrap every visible glyph in a sequential alpha reveal (fade mode).

    The bounce mode does not use this: scaling glyphs inside a shared line
    would reflow it, so bounce emits separately positioned events instead.
    Override blocks and hard line breaks are copied through untouched and
    consume no timing slot.
    """
    # Split into (chunk, is_glyph) pairs: override blocks and hard breaks are
    # inert, everything else that is not whitespace consumes a timing slot.
    chunks = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "{":
            end = text.find("}", i)
            if end < 0:
                chunks.append((text[i:], False))
                break
            chunks.append((text[i:end + 1], False))
            i = end + 1
            continue
        if ch == "\\" and text[i:i + 2] in ("\\N", "\\n"):
            chunks.append((text[i:i + 2], False))
            i += 2
            continue
        chunks.append((ch, not ch.isspace()))
        i += 1

    total = sum(1 for _, is_glyph in chunks if is_glyph)
    if total == 0:
        return text

    # The reveal is paced by the cue itself: one slot per glyph, so the last
    # glyph finishes exactly as the line ends, the way spoken captions read.
    step_ms = max(1.0, float(duration_ms) / total)
    pop_ms = max(1.0, min(float(fade_ms), step_ms))

    out = []
    index = 0
    for chunk, is_glyph in chunks:
        if not is_glyph:
            out.append(chunk)
            continue
        start = int(round(index * step_ms))
        index += 1
        out.append(
            f"{{\\alpha&HFF&"
            f"\\t({start},{int(round(start + pop_ms))},\\alpha&H00&)}}{chunk}"
        )
    return "".join(out)


_POP_FONT_CACHE = {}
_POP_CJK_RE = re.compile(r"[㐀-䶿一-鿿　-〿＀-￯぀-ヿ]")


def _pop_font(family, size):
    """PIL face for a family name, cached; None when fontconfig/PIL is absent."""
    key = (family, int(size))
    if key in _POP_FONT_CACHE:
        return _POP_FONT_CACHE[key]
    font = None
    try:
        from PIL import ImageFont
        probe = subprocess.run(
            ["fc-match", "-f", "%{file}", family],
            capture_output=True, text=True, timeout=5,
        )
        path = (probe.stdout or "").strip()
        if path:
            font = ImageFont.truetype(path, size=int(size))
    except Exception:
        font = None
    _POP_FONT_CACHE[key] = font
    return font


_CT_FONT_CACHE = {}


class _CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


def _ct_font(family, size, bold):
    """The CTFont libass' coretext provider builds for this family and weight.

    A bare CTFontCreateWithName returns the family's default face, which for
    two-weight families like Noteworthy is the bold one; libass asks for the
    weight the style declares, so the descriptor must carry the same trait or
    bounce anchors get measured on the wrong face.
    """
    cf, ct = _coretext_libs()
    name = cf.CFStringCreateWithCString(None, str(family).encode("utf-8"), _CORETEXT_UTF8)
    if not name:
        return None
    try:
        font = ct.CTFontCreateWithName(name, float(size), None)
        if font and bold:
            traited = ct.CTFontCreateCopyWithSymbolicTraits(
                font, float(size), None, 1, 1
            )
            if traited:
                cf.CFRelease(font)
                font = traited
        return font
    finally:
        cf.CFRelease(name)


def _coretext_width(text, family, size, bold=False):
    """Advance width straight from CoreText, the face libass renders on macOS.

    fontconfig and CoreText disagree on both substitution and weight inside a
    family, so PIL metrics can space bounce anchors for a face libass never
    draws. Asking CoreText for the advances keeps measurement and rendering on
    the same glyphs.
    """
    cf, ct = _coretext_libs()
    key = (family, int(size), bool(bold))
    font = _CT_FONT_CACHE.get(key)
    if font is None:
        font = _ct_font(family, size, bold)
        if font is None:
            name = cf.CFStringCreateWithCString(None, str(family).encode("utf-8"), _CORETEXT_UTF8)
            if not name:
                return None
            font = ct.CTFontCreateWithName(name, float(size), None)
            cf.CFRelease(name)
        _CT_FONT_CACHE[key] = font or False
    if not font:
        return None
    chars = (ctypes.c_uint16 * len(text))(*[ord(c) for c in text])
    glyphs = (ctypes.c_uint16 * len(text))()
    if not ct.CTFontGetGlyphsForCharacters(font, chars, glyphs, len(text)):
        return None
    advances = (_CGSize * len(text))()
    ct.CTFontGetAdvancesForGlyphs(font, 0, glyphs, advances, len(text))
    return float(sum(a.width for a in advances))


class _CGRect(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_double), ("y", ctypes.c_double),
        ("w", ctypes.c_double), ("h", ctypes.c_double),
    ]


def _coretext_ink(text, family, size, bold=False):
    """(left bearing, ink width) of ``text``: where the glyphs actually paint.

    Bounce anchors a word at its centre, and handwriting families carry very
    asymmetric side bearings, so centring on the advance drifts the ink away
    from where libass paints it. Centring on the ink box keeps both on top of
    each other.
    """
    cf, ct = _coretext_libs()
    key = (family, int(size), bool(bold))
    font = _CT_FONT_CACHE.get(key)
    if font is None:
        font = _ct_font(family, size, bold)
        _CT_FONT_CACHE[key] = font or False
    if not font:
        return None
    chars = (ctypes.c_uint16 * len(text))(*[ord(c) for c in text])
    glyphs = (ctypes.c_uint16 * len(text))()
    if not ct.CTFontGetGlyphsForCharacters(font, chars, glyphs, len(text)):
        return None
    rects = (_CGRect * len(text))()
    ct.CTFontGetBoundingRectsForGlyphs(font, 0, glyphs, rects, len(text))
    if not any(r.w > 0 for r in rects):
        return None
    left = min(r.x for r in rects)
    right = max(r.x + r.w for r in rects)
    if right <= left:
        return None
    return float(left), float(right - left)


def _pop_width(text, family, size, bold=False):
    """Pixel width of a pop unit: measured when possible, estimated otherwise."""
    if sys.platform == "darwin":
        try:
            width = _coretext_width(text, family, size, bold=bold)
        except Exception:
            width = None
        if width is not None:
            return width
    font = _pop_font(family, size)
    if font is not None:
        try:
            return float(font.getlength(text))
        except Exception:
            pass
    return float(get_visual_length(text)) * float(size)


# English faces that read naturally beside each Chinese family class, in
# preference order; the first installed one wins.
CN_EN_FONT_PAIRS = (
    ("hand", ("HanziPen SC", "HanziPen TC", "Hannotate SC", "Hannotate TC"),
     ("Noteworthy", "Bradley Hand")),
    ("brush", ("Yuppy SC", "Wawati SC"),
     ("Marker Felt", "Chalkboard SE")),
    ("kai", ("Kaiti SC", "Kaiti TC", "STKaiti", "Xingkai SC", "Xingkai TC",
             "BiauKai", "DFKai-SB"),
     ("Iowan Old Style", "Palatino", "Georgia")),
    ("serif", ("Songti SC", "Songti TC", "STSong", "Libian SC", "Libian TC",
               "Weibei SC"),
     ("Charter", "Georgia", "Baskerville")),
    ("round", ("Yuanti SC",),
     ("Chalkboard SE", "Comic Sans MS")),
)
CN_EN_FONT_SANS = ("Helvetica Neue", "Avenir Next", "Arial")
EN_FONT_AUTO = "auto"

_CORETEXT_UTF8 = 0x08000100
_FAMILY_CACHE = {}
_CORETEXT_LIBS = []


def _coretext_libs():
    """(CoreFoundation, CoreText) handles, loaded once per process."""
    if not _CORETEXT_LIBS:
        cf = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
        ct = ctypes.CDLL(
            "/System/Library/Frameworks/CoreText.framework/CoreText"
        )
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32,
        ]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFStringGetCString.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32,
        ]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFNumberCreate.restype = ctypes.c_void_p
        cf.CFNumberCreate.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
        ]
        cf.CFDictionaryCreate.restype = ctypes.c_void_p
        cf.CFDictionaryCreate.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long,
            ctypes.c_void_p, ctypes.c_void_p,
        ]
        ct.CTFontDescriptorCreateWithAttributes.restype = ctypes.c_void_p
        ct.CTFontDescriptorCreateWithAttributes.argtypes = [ctypes.c_void_p]
        ct.CTFontCreateWithFontDescriptor.restype = ctypes.c_void_p
        ct.CTFontCreateWithFontDescriptor.argtypes = [
            ctypes.c_void_p, ctypes.c_double, ctypes.c_void_p,
        ]
        ct.CTFontCreateWithName.restype = ctypes.c_void_p
        ct.CTFontCreateWithName.argtypes = [
            ctypes.c_void_p, ctypes.c_double, ctypes.c_void_p,
        ]
        ct.CTFontCopyFamilyName.restype = ctypes.c_void_p
        ct.CTFontCopyFamilyName.argtypes = [ctypes.c_void_p]
        ct.CTFontCreateCopyWithSymbolicTraits.restype = ctypes.c_void_p
        ct.CTFontCreateCopyWithSymbolicTraits.argtypes = [
            ctypes.c_void_p, ctypes.c_double, ctypes.c_void_p,
            ctypes.c_uint32, ctypes.c_uint32,
        ]
        ct.CTFontGetGlyphsForCharacters.restype = ctypes.c_bool
        ct.CTFontGetGlyphsForCharacters.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint16),
            ctypes.POINTER(ctypes.c_uint16), ctypes.c_long,
        ]
        ct.CTFontGetAdvancesForGlyphs.restype = ctypes.c_long
        ct.CTFontGetAdvancesForGlyphs.argtypes = [
            ctypes.c_void_p, ctypes.c_int,
            ctypes.POINTER(ctypes.c_uint16), ctypes.c_void_p, ctypes.c_long,
        ]
        ct.CTFontGetBoundingRectsForGlyphs.restype = ctypes.c_long
        ct.CTFontGetBoundingRectsForGlyphs.argtypes = [
            ctypes.c_void_p, ctypes.c_int,
            ctypes.POINTER(ctypes.c_uint16), ctypes.c_void_p, ctypes.c_long,
        ]
        _CORETEXT_LIBS.extend((cf, ct))
    return _CORETEXT_LIBS


def _coretext_substitute_family(name):
    """The family CoreText (and therefore libass on macOS) draws for ``name``.

    fontconfig and libass disagree here: fc-match answers Verdana for Calibri
    while libass' coretext provider lands on Helvetica. Measuring pop widths
    with the fontconfig answer spaces words for a face that is never drawn,
    so ask CoreText itself which family a name resolves to.
    """
    cf, ct = _coretext_libs()
    text = cf.CFStringCreateWithCString(None, name.encode("utf-8"), _CORETEXT_UTF8)
    if not text:
        return None
    font = None
    family_ref = None
    try:
        font = ct.CTFontCreateWithName(text, 36.0, None)
        if not font:
            return None
        family_ref = ct.CTFontCopyFamilyName(font)
        if not family_ref:
            return None
        buf = ctypes.create_string_buffer(512)
        if not cf.CFStringGetCString(family_ref, buf, 512, _CORETEXT_UTF8):
            return None
        return buf.value.decode("utf-8") or None
    finally:
        for ref in (family_ref, font, text):
            if ref:
                cf.CFRelease(ref)


def _resolve_family(family):
    """Resolved stand-in for a missing family; installed names pass through."""
    key = str(family or "").strip()
    if not key:
        return key
    if key in _FAMILY_CACHE:
        return _FAMILY_CACHE[key]
    resolved = key
    if sys.platform == "darwin":
        try:
            resolved = _coretext_substitute_family(key) or key
        except Exception:
            resolved = key
    _FAMILY_CACHE[key] = resolved
    return resolved


def _family_installed(family):
    return _resolve_family(family).casefold() == str(family).casefold()


def cn_font_category(family):
    """Pairing class of a Chinese family; unknown names fall back to sans."""
    name = str(family or "").strip()
    for category, members, _pairs in CN_EN_FONT_PAIRS:
        if any(name == m or name.startswith(m) for m in members):
            return category
    return "sans"


def pair_en_font(cn_font, installed=None):
    """First installed English face that suits the Chinese family's class."""
    probe = installed if installed is not None else _family_installed
    category = cn_font_category(cn_font)
    candidates = CN_EN_FONT_SANS
    for name, _members, pairs in CN_EN_FONT_PAIRS:
        if name == category:
            candidates = pairs
            break
    for candidate in candidates:
        if probe(candidate):
            return candidate
    return candidates[-1]


def resolve_en_font(en_font, cn_font):
    """Concrete family for the English track; 'auto' follows the Chinese one."""
    value = str(en_font or "").strip()
    if value.lower() != EN_FONT_AUTO:
        return value
    return pair_en_font(cn_font)


def _with_resolved_fonts(config):
    """Shallow copy whose families are the faces libass will really render."""
    clone = copy.copy(config)
    clone.cn_font = _resolve_family(config.cn_font)
    clone.en_font = _resolve_family(resolve_en_font(config.en_font, config.cn_font))
    clone.ja_font = _resolve_family(config.ja_font or clone.en_font)
    clone.note_font = (
        _resolve_family(config.note_font) if config.note_font else config.note_font
    )
    return clone


def _pop_units(line):
    """Split a tagged line into pop units.

    Each CJK glyph pops on its own; a maximal Latin run pops as one word so its
    internal spacing stays exactly as libass lays it out. Override blocks are
    folded into the prefix of the units that follow them, spaces carry width
    but are never drawn.
    """
    units = []
    prefix = ""
    family = None
    size = None
    bold = None
    buf = ""

    def flush():
        nonlocal buf
        if buf:
            units.append({"text": buf, "prefix": prefix,
                          "family": family, "size": size, "bold": bold,
                          "kind": "latin"})
            buf = ""

    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "{":
            end = line.find("}", i)
            if end < 0:
                break
            block = line[i:end + 1]
            flush()
            prefix += block
            m = re.search(r"\\fn([^\\}]+)", block)
            if m:
                family = m.group(1)
            m = re.search(r"\\fs(\d+)", block)
            if m:
                size = int(m.group(1))
            m = re.search(r"\\b(\d)", block)
            if m:
                bold = m.group(1) != "0"
            i = end + 1
            continue
        if line[i:i + 2] in ("\\N", "\\n"):
            flush()
            i += 2
            continue
        if ch.isspace():
            flush()
            units.append({"text": ch, "prefix": prefix,
                          "family": family, "size": size, "bold": bold,
                          "kind": "space"})
            i += 1
            continue
        if _POP_CJK_RE.match(ch):
            flush()
            units.append({"text": ch, "prefix": prefix,
                          "family": family, "size": size, "bold": bold,
                          "kind": "cjk"})
            i += 1
            continue
        buf += ch
        i += 1
    flush()
    return units


def _write_pop_dialogues(f, p, lines, config, block_top):
    """Emit one absolutely positioned Dialogue per pop unit.

    Scaling a glyph inside a shared line changes its advance width and drags
    every neighbour along, which is what made the old effect read as the whole
    line shimmering. Anchoring each unit at its own centre with \\an5\\pos keeps
    the pop local: nothing else on the line moves, and the glyph stays put
    after it lands.

    Every line carries the style it renders in, so a bilingual cue pops its
    English line as TextEN and its Chinese line as TextCN. Popping the whole
    cue through one style left the secondary language in the primary
    language's font, size and colour while the anchors stayed measured for the
    real ones, which read as recoloured glyphs piled on top of each other.
    """
    duration = (_ass_to_seconds(p['e']) - _ass_to_seconds(p['s'])) * 1000.0
    units_per_line = [_pop_units(text) for text, _fs, _cw, _st in lines]
    total = sum(
        1 for units in units_per_line for u in units if u["kind"] != "space"
    )
    if total == 0:
        return False

    # Speech-paced: one slot per unit so the last pop lands as the cue ends.
    step = max(1.0, duration / total)
    pop = max(1.0, min(float(config.char_pop_fade), step))
    settle = max(0.0, min(round(pop * 0.6), step - pop))

    index = 0
    cum_y = 0.0
    for (_text, fs, _cw, style), units in zip(lines, units_per_line):
        base_family = config.cn_font if style == "TextCN" else config.en_font
        base_bold = bool(
            subtitle_type_flags(
                config.cn_type if style == "TextCN" else config.en_type
            )["bold"]
        )
        line_h = int(fs * 1.35)
        cy = block_top + cum_y + line_h / 2.0
        cum_y += line_h
        # A space is measured in the face it sits in, which inside a Chinese
        # line is the English one once a {\fn} override has taken effect.
        widths = [
            _pop_width(
                u["text"],
                u["family"] or base_family,
                u["size"] or fs,
                base_bold if u["bold"] is None else u["bold"],
            )
            for u in units
        ]
        x = config.width / 2.0 - sum(widths) / 2.0
        for u, w in zip(units, widths):
            cx = x + w / 2.0
            x += w
            if u["kind"] == "space":
                continue
            start = int(round(index * step))
            index += 1
            peak = int(round(start + pop))
            end = int(round(peak + settle))
            f.write(
                f"Dialogue: 1,{p['s']},{p['e']},{style},,0,0,0,,"
                f"{u['prefix']}"
                f"{{\\an5\\pos({cx:.0f},{cy:.0f})"
                f"\\fscx0\\fscy0\\alpha&HFF&"
                f"\\t({start},{peak},\\fscx115\\fscy115\\alpha&H00&)"
                f"\\t({peak},{end},\\fscx100\\fscy100)}}"
                f"{u['text']}\n"
            )
    return True


def generate_ass(parsed, output_path, config):
    # Resolve every family once up front: a missing face must reach the ASS
    # (and the pop-width measurement) as the substitute libass will draw, not
    # as the name fontconfig would have swapped in behind our back.
    config = _with_resolved_fonts(config)
    # Determine base font sizes/wraps
    fs_cn, wrap_cn = config.get_metrics('cn')
    fs_en, wrap_en = config.get_metrics('en')

    # Header
    # Note: We set a base style using CN metrics usually, but with overriding tags
    # Style: Name, Fontname, Fontsize, PrimaryColour...

    # We will use 'BoxBase' and 'TextBase' styles.
    # TextBase will default to CN settings if CN is present, else EN.

    base_font = config.cn_font if config.mode != 'en' else config.en_font
    base_size = fs_cn if config.mode != 'en' else fs_en
    base_color = config.cn_color if config.mode != 'en' else config.en_color

    # Dynamic Margins based on resolution
    v_margin = int(config.height * max(0.0, min(25.0, config.sub_bottom)) / 100.0)
    h_margin = int(config.width * 0.04)   # approx 4%

    sub_position = (
        config.sub_position
        if getattr(config, "sub_position", None) in SUB_POSITIONS
        else DEFAULT_SUB_POSITION
    )
    sub_align = SUB_POSITION_ALIGN[sub_position]
    # \an5 centres the block on the frame, so a MarginV there would push it off
    # centre. The two edge anchors measure MarginV from their own edge.
    sub_margin_v = 0 if sub_position == "middle" else v_margin
    # Notes take the edge opposite the subtitles; a centred block leaves the
    # top free, which is where the band has always sat.
    notes_at_top = sub_position != "top"
    note_align = 7 if notes_at_top else 1

    # Glossary note band: anchored to its edge but kept off it, so platform
    # overlays (player nav, badges) never collide with the notes.
    note_font = config.note_font or config.cn_font
    try:
        note_size_cfg = int(str(config.note_size).strip())
    except (TypeError, ValueError):
        note_size_cfg = None
    # A configured note size is a 1080p design value exactly like the subtitle
    # sizes, so it needs the same resolution scaling or it overflows narrow
    # (vertical) frames.
    note_scale = (
        (config.width / 1080.0) * 1.3
        if config.width < config.height
        else config.height / 1080.0
    )
    fs_note = (
        max(12, int(note_size_cfg * note_scale))
        if note_size_cfg
        else max(16, int(fs_cn * 0.52))
    )
    note_top_margin = int(config.height * max(0.0, min(40.0, config.note_top)) / 100.0)
    cn_flags = subtitle_type_flags(config.cn_type)
    en_flags = subtitle_type_flags(config.en_type)
    note_flags = subtitle_type_flags(config.note_type, DEFAULT_NOTE_TYPE)
    text_style = "TextCN" if config.mode != 'en' else "TextEN"
    # Japanese runs get their own track styling; unset values follow English.
    ja_flags = subtitle_type_flags(config.ja_type or config.en_type)
    fs_ja, _wrap_ja = config.get_metrics('ja')
    ja_tags = (
        f"\\fn{config.ja_font}\\fs{fs_ja}\\c{config.ja_color or config.en_color}"
        f"\\3c{config.ja_outline_color or config.en_outline_color}"
        f"\\b{ja_flags['bold']}\\i{ja_flags['italic']}\\bord{ja_flags['outline']}"
    )

    def _style_row(name, font, size, color, flags, outline_color="&H00000000"):
        bold = -1 if flags["bold"] else 0
        italic = -1 if flags["italic"] else 0
        return (
            f"Style: {name},{font},{size},{color},&H000000FF,{outline_color},"
            f"&H00000000,{bold},{italic},0,0,100,100,0,0,1,{flags['outline']},0,{sub_align},"
            f"{h_margin},{h_margin},{sub_margin_v},1"
        )

    text_cn_style = _style_row("TextCN", config.cn_font, fs_cn, config.cn_color, cn_flags, config.cn_outline_color)
    text_en_style = _style_row("TextEN", config.en_font, fs_en, config.en_color, en_flags, config.en_outline_color)
    note_text_style = (
        f"Style: NoteText,{note_font},{fs_note},{config.note_color},&H000000FF,"
        f"{config.note_outline_color},&H00000000,{-1 if note_flags['bold'] else 0},"
        f"{-1 if note_flags['italic'] else 0},0,0,100,100,0,0,1,{note_flags['outline']},0,{note_align},"
        f"{h_margin},{h_margin},{note_top_margin},1"
    )

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {config.width}
PlayResY: {config.height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: BoxBase,{base_font},{base_size},&HFF000000,&H000000FF,&H80202020,&H80202020,-1,0,0,0,100,100,0,0,1,0,0,{sub_align},{h_margin},{h_margin},{sub_margin_v},1
{text_cn_style}
{text_en_style}
Style: NoteBox,{note_font},{fs_note},&HFF000000,&H000000FF,&H80202020,&H80202020,-1,0,0,0,100,100,0,0,1,0,0,{note_align},{h_margin},{h_margin},{note_top_margin},1
{note_text_style}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(header)
        for p in parsed:
            # 1. Prepare Content based on Mode

            # Bilingual Logic:
            # If Main is CN: CN Top, EN Bottom (smaller)
            # If Main is EN: EN Top, CN Bottom (smaller)

            cn_final_txt = ""
            en_final_txt = ""
            final_content = ""

            if config.mode != 'en' and p['cn']:
                 # 1. Wrap first
                 # raw_wrapped is a list of strings, each potentially containing \N from wrapping

                 # Pre-process Markdown before wrapping/rendering
                 # Actually, ASS tags inside wrap might break length calc slightly, but it's acceptable.
                 # Better to apply MD conversion here on the full string or per part?
                 # If we do it on p['cn'], auto_wrap needs to be tag-aware.
                 # Our simple auto_wrap is NOT tag aware.
                 # So: Strip tags for wrapping calculation? Or wrap first then apply?
                 # If MD is "**Bold**", splitting it like "**Bo" "\n" "ld**" breaks it.
                 # COMPLEXITY: High.

                 # SIMPLIFIED STRATEGY:
                 # 1. Convert Markdown to ASS Tags first.
                 # 2. auto_wrap needs to ignore {...} when counting length.

                 cn_with_tags = convert_markdown_to_ass(p['cn'])

                 # We need a tag-aware wrap.
                 # Since we don't have one, let's just use the simple one and hope for best?
                 # No, breaking tags is bad.
                 # Let's clean tags for wrapping logic (invisible to length) but keep them in output?
                 # For now, let's apply MD conversion on the parts if possible?

                 # Let's try: Convert MD -> ASS.
                 # Then use a smarter wrap or just standard wrap if assume tags are short?
                 # Let's update auto_wrap to be slightly smarter or just accept it.
                 # Given "casual" use, let's just convert MD and pass to wrap.
                 # But we need auto_wrap to NOT count {\b1} as 4 chars.

                 raw_wrapped = [auto_wrap(sub, wrap_cn, True) for sub in cn_with_tags.split('\\N')]
                 full_wrapped_str = "\\N".join(raw_wrapped)

                 # 2. Apply font overrides for non-Chinese segments within the CN track
                 final_parts = []
                 for line in full_wrapped_str.split('\\N'):
                     # Wrap Japanese runs in JA font. Include spaces between
                     # CJK chars so kana+kanji sequences are not split apart.
                     # Must run BEFORE the English regex.
                     def replace_ja(m):
                         txt = m.group(0)
                         if re.search(r'[\u3040-\u30ff\u31f0-\u31ff]', txt):
                            return f"{{{ja_tags}}}{txt}{{\\rTextCN}}"
                         return txt
                     processed = re.sub(r'[\u3040-\u30ff\u31f0-\u31ff\u4e00-\u9fff\u3000-\u303f\uff00-\uffef\s]+', replace_ja, line)

                     # Function to wrap English text in font tags
                     def replace_en(m):
                         txt = m.group(0)
                         if re.search(r'[a-zA-Z]', txt):
                            return f"{{\\fn{config.en_font}}}{txt}{{\\rTextCN}}"
                         return txt
                     processed = re.sub(r'[a-zA-Z0-9\s\.,;:!?\'"%\-\(\)\[\]\/\*\+\=\&\$\#\@\<\>\_\`\^\|]+', replace_en, processed)
                     final_parts.append(processed)
                 cn_final_txt = "\\N".join(final_parts)

            if config.mode != 'cn' and p['en']:
                en_with_tags = convert_markdown_to_ass(p['en'])
                parts = [auto_wrap(sub, wrap_en, False) for sub in en_with_tags.split('\\N')]
                # Wrap Japanese runs in JA font within the EN track
                en_processed_parts = []
                for part in parts:
                    def replace_ja_en(m):
                        txt = m.group(0)
                        if re.search(r'[぀-ヿㇰ-ㇿ]', txt):
                            return f"{{{ja_tags}}}{txt}{{\\rTextEN}}"
                        return txt
                    part = re.sub(r'[\u3040-\u30ff\u31f0-\u31ff\u4e00-\u9fff\u3000-\u303f\uff00-\uffef\s]+', replace_ja_en, part)
                    en_processed_parts.append(part)
                en_final_txt = "\\N".join(en_processed_parts)

            # --- Layout Calculation ---
            # We need to know which lines are what to calc box sizes

            # list of (text, font_size, char_width_estimate, style_name); the
            # style name is what a popped line renders in, so the secondary
            # language of a bilingual cue keeps its own font, size and colour.
            lines_to_draw = []

            CHAR_W_CN_RATIO = 1.0
            CHAR_W_EN_RATIO = 0.55 # Arial is ~0.55 width of EM usually

            if config.mode == 'bilingual':
                if config.main_lang == 'cn':
                    # CN First (Base Style)
                    if cn_final_txt:
                        final_content += cn_final_txt
                        for l in cn_final_txt.split('\\N'): lines_to_draw.append((l, fs_cn, fs_cn, "TextCN"))

                    if en_final_txt:
                        if final_content: final_content += "\\N"
                        # Append EN with overrides
                        final_content += (
                            f"{{\\fn{config.en_font}\\fs{fs_en}\\c{config.en_color}"
                            f"\\3c{config.en_outline_color}"
                            f"\\b{en_flags['bold']}\\i{en_flags['italic']}\\bord{en_flags['outline']}}}"
                            f"{en_final_txt}"
                        )
                        for l in en_final_txt.split('\\N'): lines_to_draw.append((l, fs_en, fs_en * CHAR_W_EN_RATIO, "TextEN"))
                else:
                    # EN First (Base Style)
                    if en_final_txt:
                        final_content += en_final_txt
                        for l in en_final_txt.split('\\N'): lines_to_draw.append((l, fs_en, fs_en * CHAR_W_EN_RATIO, "TextEN"))

                    if cn_final_txt:
                        if final_content: final_content += "\\N"
                        # Append CN with overrides
                        final_content += (
                            f"{{\\fn{config.cn_font}\\fs{fs_cn}\\c{config.cn_color}"
                            f"\\3c{config.cn_outline_color}"
                            f"\\b{cn_flags['bold']}\\i{cn_flags['italic']}\\bord{cn_flags['outline']}}}"
                            f"{cn_final_txt}"
                        )
                        for l in cn_final_txt.split('\\N'): lines_to_draw.append((l, fs_cn, fs_cn, "TextCN"))

            elif config.mode == 'cn':
                if cn_final_txt:
                    final_content = cn_final_txt
                    for l in cn_final_txt.split('\\N'): lines_to_draw.append((l, fs_cn, fs_cn, "TextCN"))

            elif config.mode == 'en':
                if en_final_txt:
                    final_content = en_final_txt
                    for l in en_final_txt.split('\\N'): lines_to_draw.append((l, fs_en, fs_en * CHAR_W_EN_RATIO, "TextEN"))

            if not final_content or not final_content.strip(): continue

            # --- Box Calculation ---
            max_line_w = 0
            total_h = 0

            valid_lines_count = 0
            for txt, size, char_w, _style in lines_to_draw:
                # Remove tags
                clean_txt = re.sub(r'{\\.*?}', '', txt)
                # Strict check: remove all whitespace to see if there is actual content
                if not clean_txt.strip(): continue

                valid_lines_count += 1

                # Consistent width calculation using visual units
                w = get_visual_length(clean_txt) * size
                if w > max_line_w: max_line_w = w

                # Line height + leading (scaled leading approx 35% of font size for safety)
                total_h += int(size * 1.35)

            # Skip if no real text or unreasonable dimensions
            if valid_lines_count == 0 or max_line_w < 10: continue

            # Optimized Padding: approx 1.0 * font_size for safety
            h_padding = int(fs_cn * 1.0)
            max_w = int(max_line_w + h_padding)
            # Hard limit box width to avoid screen overflow (width - margins)
            limit_w = int(config.width * 0.98)
            if max_w > limit_w: max_w = limit_w

            v_padding = int(fs_cn * 0.4)
            total_h += v_padding # Bottom padding

            # --- Absolute Screen Coordinate Logic ---
            # To avoid "Wrong Place" issues relative to anchors, we draw using absolute 1920x1080 coordinates.
            # Origin: (0,0) at Top-Left.

            screen_center_x = config.width / 2
            descender = fs_cn * 0.30  # buffer for descenders

            # Calculate absolute corners
            abs_x_l = int(screen_center_x - (max_w / 2))
            abs_x_r = int(screen_center_x + (max_w / 2))
            if sub_position == "top":
                # \an8 puts the block's top edge at v_margin, so the box hangs
                # below it and keeps the descender buffer above the ascenders.
                abs_y_t = int(v_margin - descender)
                abs_y_b = int(v_margin + total_h)
            elif sub_position == "middle":
                mid_y = config.height / 2.0
                abs_y_t = int(mid_y - total_h / 2.0 - descender / 2.0)
                abs_y_b = int(mid_y + total_h / 2.0 + descender / 2.0)
            else:
                screen_baseline_y = config.height - v_margin
                abs_y_t = int(screen_baseline_y - total_h)
                abs_y_b = int(screen_baseline_y + descender)

            # Ensure the top of the bounding box doesn't go off screen
            if abs_y_t < 20:
                abs_y_t = 20

            # Use \an7\pos(0,0) to set origin to Top-Left of screen.
            bg_alpha = 255 - round(config.bg_opacity * 255 / 100)
            if config.bg_box:
                for hex_color, path in _box_drawings(
                    abs_x_l, abs_y_t, abs_x_r, abs_y_b,
                    _box_hex(config, config.bg_color),
                    _box_hex(config, config.sub_border_color, ""),
                    _border_width(config.height),
                ):
                    drawing_code = _drawing_code(
                        hex_color, bg_alpha, path,
                        fade_ms=config.char_pop_fade if config.char_pop else 0,
                    )
                    f.write(f"Dialogue: 0,{p['s']},{p['e']},BoxBase,,0,0,0,,{drawing_code}\n")
            popped = False
            if config.char_pop and config.char_pop_mode == "bounce":
                # Anchor the stacked lines the same way the style alignment
                # anchors the single-line block, or the popped text would sit
                # a padding step above the box.
                pop_sum_h = sum(int(fs * 1.35) for _t, fs, _w, _st in lines_to_draw)
                if sub_position == "top":
                    pop_top = float(v_margin)
                elif sub_position == "middle":
                    pop_top = config.height / 2.0 - pop_sum_h / 2.0
                else:
                    pop_top = float(config.height - v_margin - pop_sum_h)
                popped = _write_pop_dialogues(
                    f, p, lines_to_draw, config, pop_top,
                )
            if not popped:
                if config.char_pop:
                    final_content = _char_pop_content(
                        final_content,
                        (_ass_to_seconds(p['e']) - _ass_to_seconds(p['s'])) * 1000.0,
                        config.char_pop_fade,
                    )
                f.write(f"Dialogue: 1,{p['s']},{p['e']},{text_style},,0,0,0,,{final_content}\n")

        if config.annotations:
            _write_note_events(f, config, note_font, fs_note, note_top_margin, notes_at_top)


def _write_note_events(f, config, note_font, fs_note, note_margin, anchor_top=True):
    """Draw glossary notes as boxed lines in a band off one horizontal edge.

    The band sits at the top unless the subtitles already occupy it, in which
    case it flips to the bottom and lanes stack upwards. Notes that would
    overlap in time are pushed into a second lane; if both lanes are busy the
    note is dropped rather than stacked on the subtitles.
    """
    line_h = int(fs_note * 1.35)
    pad_h = int(fs_note * 0.7)
    pad_v = int(fs_note * 0.35)
    lane_gap = int(fs_note * 0.5)
    max_lanes = 2
    band_limit = config.height * 0.42
    wrap_units = max(18, int((config.width * 0.86) / fs_note))
    # When even the 18-unit floor would overflow the frame, wrap to the width
    # that actually fits instead of drawing a box wider than the screen.
    fit_units = int((config.width * 0.94 - pad_h * 2) / fs_note)
    if fit_units < wrap_units:
        wrap_units = max(6, fit_units)
    bg_alpha = 255 - round(config.note_box_opacity * 255 / 100)
    box_hex = _box_hex(config, config.note_box_color)
    border_hex = _box_hex(config, config.note_border_color, "")
    border_w = _border_width(config.height)
    lanes = []
    drawn = 0
    for note in config.annotations:
        try:
            start = max(0.0, float(note.get("start", 0.0)))
            end = max(float(note.get("end", start)), start + 2.5)
        except (TypeError, ValueError):
            continue
        wrapped = auto_wrap(str(note.get("text", "")).strip(), wrap_units, True)
        lines = [l for l in wrapped.split("\\N") if l.strip()]
        if not lines:
            continue
        units = max(get_visual_length(re.sub(r'{\\.*?}', '', l)) for l in lines)
        box_w = int(units * fs_note) + pad_h * 2
        text_h = line_h * len(lines)
        if config.note_box:
            box_h = text_h + pad_v * 2
            text_y_offset = pad_v
        else:
            # Without a box the lane only needs the text plus a little air.
            box_h = text_h + int(fs_note * 0.25)
            text_y_offset = 0
        lane = next((i for i, free in enumerate(lanes) if free <= start), None)
        if lane is None:
            if len(lanes) >= max_lanes:
                continue
            lane = len(lanes)
            lanes.append(end)
        else:
            lanes[lane] = end
        if anchor_top:
            y_top = note_margin + lane * (box_h + lane_gap)
            if y_top + box_h > band_limit:
                continue
        else:
            y_top = config.height - note_margin - box_h - lane * (box_h + lane_gap)
            if y_top < config.height - band_limit:
                continue
        x_l = int((config.width - box_w) / 2)
        x_r = x_l + box_w
        y_b = y_top + box_h
        s_ts = _seconds_to_ass(start)
        e_ts = _seconds_to_ass(end)
        if config.note_box:
            for hex_color, path in _box_drawings(x_l, y_top, x_r, y_b, box_hex, border_hex, border_w):
                drawing = _drawing_code(hex_color, bg_alpha, path)
                f.write(f"Dialogue: 2,{s_ts},{e_ts},NoteBox,,0,0,0,,{drawing}\n")
        text = "\\N".join(lines)
        f.write(
            f"Dialogue: 3,{s_ts},{e_ts},NoteText,,0,0,0,,"
            f"{{\\an7\\pos({x_l + pad_h},{y_top + text_y_offset})}}{text}\n"
        )
        drawn += 1
    if drawn < len(config.annotations):
        print(f"⚠️ Dropped {len(config.annotations) - drawn} overlapping glossary note(s).")

def get_versioned_filename(filepath):
    """Appends _v1, _v2 etc if file exists."""
    if not os.path.exists(filepath):
        return filepath

    base, ext = os.path.splitext(filepath)
    # Check if base already has _vN
    match = re.search(r'_v(\d+)$', base)
    if match:
        version = int(match.group(1))
        base = base[:match.start()]
    else:
        version = 0

    while True:
        version += 1
        new_path = f"{base}_v{version}{ext}"
        if not os.path.exists(new_path):
            return new_path

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Convert SRT to Styled ASS")
    parser.add_argument("input", nargs='?', help="Input SRT file")
    parser.add_argument("output", nargs='?', help="Output ASS file")
    parser.add_argument("-i", "--interactive", action="store_true", help="Force interactive mode")
    parser.add_argument("--layout", help="bilingual/cn/en")
    parser.add_argument("--main-lang", help="cn/en")
    parser.add_argument("--cn-font")
    parser.add_argument("--en-font")
    parser.add_argument("--ja-font", help="Japanese font for kana-bearing text")
    parser.add_argument("--ja-size", help="Japanese font size")
    parser.add_argument("--cn-size")
    parser.add_argument("--en-size")
    parser.add_argument("--cn-color")
    parser.add_argument("--en-color")
    parser.add_argument("--no-bg-box", action="store_true", help="Disable background box")
    parser.add_argument("--bg-opacity", type=int, default=81, help="Background opacity percentage (0-100)")
    parser.add_argument("--bg-color", default="Black", help="Background box colour name or ASS &HBBGGRR literal")
    parser.add_argument("--sub-border-color", default="", help="Subtitle box border colour; empty draws no border")
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--annotations", help="Glossary overlay: .notes.srt or .annotations.json")
    parser.add_argument("--note-top", type=int, default=12, help="Glossary band offset from its anchored edge, percent of height")
    parser.add_argument("--note-font", help="Font family for glossary notes")
    parser.add_argument("--note-size", type=int, help="Font size for glossary notes")
    parser.add_argument("--note-color", help="Glossary note colour name or ASS &HBBGGRR literal")
    parser.add_argument("--note-box", action="store_true", help="Draw a translucent box behind glossary notes")
    parser.add_argument("--note-type", default=DEFAULT_NOTE_TYPE, help="Glossary note type style, +-joined (normal/italic/bold/outline)")
    parser.add_argument("--cn-type", default=DEFAULT_SUBTITLE_TYPE, help="Chinese subtitle type style, +-joined (normal/italic/bold/outline)")
    parser.add_argument("--en-type", default=DEFAULT_SUBTITLE_TYPE, help="English subtitle type style, +-joined (normal/italic/bold/outline)")
    parser.add_argument("--ja-type", help="Japanese run type style, +-joined (normal/italic/bold/outline)")
    parser.add_argument("--ja-color", help="Japanese run text colour")
    parser.add_argument("--ja-outline-color", help="Japanese run stroke colour")
    parser.add_argument("--sub-bottom", type=float, default=None, help="Subtitle block offset from its anchored edge, percent of frame height; omitted means the position's own default")
    parser.add_argument("--sub-position", choices=list(SUB_POSITIONS), default=DEFAULT_SUB_POSITION,
                        help="Where the subtitle block sits; glossary notes take the opposite edge")
    parser.add_argument("--cn-outline-color", help="Stroke colour for the Chinese track")
    parser.add_argument("--en-outline-color", help="Stroke colour for the foreign track")
    parser.add_argument("--note-outline-color", help="Stroke colour for glossary notes")
    parser.add_argument("--note-box-color", help="Glossary note background box colour")
    parser.add_argument("--note-border-color", default="", help="Glossary note box border colour; empty draws no border")
    parser.add_argument("--note-box-opacity", type=int, default=62, help="Glossary note background opacity percentage (0-100)")
    parser.add_argument("--char-pop-fade", type=int, default=120,
                        help="Milliseconds one character's pop takes; the cadence follows the cue length")
    parser.add_argument("--char-pop-mode", choices=["off", "bounce", "fade"], default="off",
                        help="Per-character subtitle reveal: off, bounce or fade")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing ASS file instead of versioning")

    args = parser.parse_args()

    config = TkinterConfig()

    # Apply overrides
    if args.layout: config.mode = args.layout
    if args.main_lang: config.main_lang = args.main_lang
    if args.cn_font: config.cn_font = args.cn_font
    if args.en_font: config.en_font = args.en_font
    if args.ja_font: config.ja_font = args.ja_font
    if args.ja_size: config.ja_size = args.ja_size
    if args.ja_type: config.ja_type = args.ja_type
    if args.ja_color: config.ja_color = config.color_map.get(args.ja_color, args.ja_color)
    if args.ja_outline_color: config.ja_outline_color = config.color_map.get(args.ja_outline_color, args.ja_outline_color)
    if args.cn_size: config.cn_size = args.cn_size
    if args.en_size: config.en_size = args.en_size
    if args.cn_color: config.cn_color = config.color_map.get(args.cn_color, args.cn_color)
    if args.en_color: config.en_color = config.color_map.get(args.en_color, args.en_color)
    if args.no_bg_box: config.bg_box = False
    config.bg_opacity = max(0, min(100, args.bg_opacity))
    if args.bg_color: config.bg_color = args.bg_color
    config.sub_border_color = args.sub_border_color or ""

    config.width = args.width
    config.height = args.height

    if args.annotations and os.path.exists(args.annotations):
        config.annotations = parse_annotations(args.annotations)
    config.note_top = max(0, min(40, args.note_top))
    if args.note_font:
        config.note_font = args.note_font
    if args.note_size:
        config.note_size = args.note_size
    if args.note_color:
        config.note_color = config.color_map.get(args.note_color, args.note_color)
    if args.note_box:
        config.note_box = True
    config.cn_type = args.cn_type
    config.en_type = args.en_type
    config.note_type = args.note_type
    config.sub_position = (
        args.sub_position if args.sub_position in SUB_POSITIONS else DEFAULT_SUB_POSITION
    )
    if args.sub_bottom is None:
        config.sub_bottom = SUB_EDGE_DEFAULTS[config.sub_position]
    else:
        config.sub_bottom = max(0.0, min(25.0, args.sub_bottom))
    if args.cn_outline_color:
        config.cn_outline_color = config.color_map.get(args.cn_outline_color, args.cn_outline_color)
    if args.en_outline_color:
        config.en_outline_color = config.color_map.get(args.en_outline_color, args.en_outline_color)
    if args.note_outline_color:
        config.note_outline_color = config.color_map.get(args.note_outline_color, args.note_outline_color)
    if args.note_box_color:
        config.note_box_color = args.note_box_color
    config.note_border_color = args.note_border_color or ""
    config.note_box_opacity = max(0, min(100, args.note_box_opacity))
    config.char_pop_fade = max(1, int(args.char_pop_fade))
    config.char_pop_mode = (
        args.char_pop_mode if args.char_pop_mode in ("off", "bounce", "fade") else "off"
    )
    config.char_pop = config.char_pop_mode != "off"

    style_provided = any([args.layout, args.cn_font, args.en_font, args.cn_size, args.cn_color])

    # Logic: If no input/output provided OR interactive flag set, run wizard
    if args.interactive or (not args.input and not style_provided):
        # Prompt for file if not in args
        if not args.input:
            # We can't easily prompt in CLI if we moved to GUI, but let's assume user provides arg usually.
            # Or we could use file dialog if we really wanted to go full GUI.
            # For now, fallback to simple input() if CLI, but really we should use args.
            if len(sys.argv) == 1:
               # No args at all?
               # Let's open a file dialog?
               import tkinter.filedialog
               root = tk.Tk()
               root.withdraw()
               f = tkinter.filedialog.askopenfilename(filetypes=[("SRT Files", "*.srt")])
               root.destroy()
               if f: args.input = f
               else: sys.exit(0)

        if not args.input:
             print("No input file provided.")
             sys.exit(1)

        if not args.output:
            base = os.path.splitext(args.input)[0]
            args.output = f"{base}.ass"

        config.wizard()

        if not config.finished:
            print("Configuration cancelled.")
            sys.exit(0)
    else:
        # Non-interactive default (Bilingual, Middle, default colors) -> Or arguments applied
        pass

    try:
        # Use versioned output path if in interactive mode, otherwise overwrite to avoid cluttering batch projects
        if args.interactive and not args.overwrite:
            final_output_path = get_versioned_filename(args.output)
        else:
            final_output_path = args.output

        parsed = parse_srt(args.input)
        generate_ass(parsed, final_output_path, config)
        print(f"ASS Generated: {final_output_path}")

        # Show message box if in GUI mode
        if args.interactive or len(sys.argv)==1:
             import tkinter
             root = tkinter.Tk()
             root.withdraw()
             tkinter.messagebox.showinfo("Success", f"Subtitle Generated:\n{final_output_path}")
             root.destroy()

    except Exception as e:
        print(f"Error: {e}")
        import tkinter
        if args.interactive or len(sys.argv)==1:
             root = tkinter.Tk()
             root.withdraw()
             tkinter.messagebox.showerror("Error", f"Failed:\n{e}")
             root.destroy()
        sys.exit(1)
