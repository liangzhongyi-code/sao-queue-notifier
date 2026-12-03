import argparse
import base64
import io
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText
import webbrowser

from bot import (
    BotConfig,
    QueueBotServer,
    format_countdown,
    format_duration,
    normalize_mention,
    send_test_notification,
)
from updater import APP_VERSION, check_latest_release, download_update_exe, launch_windows_self_update
from win_utils import (
    SingleInstanceGuard,
    apply_dark_titlebar,
    is_autostart_enabled,
    notify_existing_instance_focus,
    set_autostart,
    validate_mention_input,
)

try:
    import pystray
    from PIL import Image, ImageDraw

    HAS_TRAY = True
except ImportError:
    pystray = None
    Image = None
    ImageDraw = None
    HAS_TRAY = False

USERSCRIPT_RAW_URL = (
    "https://raw.githubusercontent.com/liangzhongyi-code/sao-queue-notifier/main/tampermonkey/sao-queue-reporter.user.js"
)
REPO_URL = "https://github.com/liangzhongyi-code/sao-queue-notifier"

# SAO 黑曜石 + 青藍 HUD 配色
BG_MAIN = "#090E1A"
BG_CARD = "#111A2E"
BG_INPUT = "#0A101F"
BG_BANNER = "#064E3B"
FG_TEXT = "#F1F5F9"
FG_MUTED = "#94A3B8"
TEAL = "#2DD4BF"
ACCENT = "#38BDF8"
GREEN = "#34D399"
AMBER = "#FBBF24"
RED = "#F87171"
PURPLE = "#C084FC"
BORDER = "#1F304D"
BORDER_INPUT = "#243656"


def get_app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def get_resource_path(rel_path: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel_path)


def draw_rounded_rect(canvas: tk.Canvas, x1, y1, x2, y2, r=12, **kwargs):
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=24, **kwargs)


class RoundedCard(tk.Frame):
    def __init__(
        self,
        parent,
        bg=BG_CARD,
        parent_bg=BG_MAIN,
        border=BORDER,
        radius=14,
        padx=15,
        pady=13,
        accent_top: str | None = None,
    ):
        super().__init__(parent, bg=parent_bg, bd=0, highlightthickness=0)
        self._bg = bg
        self._border = border
        self._radius = radius
        self._accent_top = accent_top

        self._canvas = tk.Canvas(self, bg=parent_bg, bd=0, highlightthickness=0)
        self._canvas.place(x=0, y=0, relwidth=1.0, relheight=1.0)
        tk.Misc.lower(self._canvas)

        self.body = tk.Frame(self, bg=bg, bd=0, highlightthickness=0)
        self.body.pack(fill="both", expand=True, padx=padx, pady=pady)

        self._canvas.bind("<Configure>", self._redraw)

    def _redraw(self, event=None):
        w = self._canvas.winfo_width()
        h = self._canvas.winfo_height()
        if w < 4 or h < 4:
            return
        self._canvas.delete("all")
        draw_rounded_rect(
            self._canvas, 1, 1, w - 1, h - 1, r=self._radius, fill=self._bg, outline=self._border, width=1.2
        )
        if self._accent_top:
            self._canvas.create_line(
                self._radius + 2, 2, w - self._radius - 2, 2, fill=self._accent_top, width=2
            )

    def set_style(self, accent_top: str | None = None, border: str | None = None):
        changed = False
        if accent_top is not None and accent_top != self._accent_top:
            self._accent_top = accent_top
            changed = True
        if border is not None and border != self._border:
            self._border = border
            changed = True
        if changed:
            self._redraw()


class RoundedButton(tk.Canvas):
    def __init__(
        self,
        parent,
        text: str,
        command,
        bg="#0D9488",
        hover="#0F766E",
        fg="#FFFFFF",
        parent_bg=BG_CARD,
        radius=9,
        height=32,
        padx=14,
        font=("Microsoft JhengHei UI", 9, "bold"),
        state="normal",
    ):
        self._text = text
        self._command = command
        self._bg = bg
        self._hover = hover
        self._fg = fg
        self._parent_bg = parent_bg
        self._radius = radius
        self._height = height
        self._padx = padx
        self._font = font
        self._state = state
        self._hovered = False

        super().__init__(
            parent,
            height=height,
            bg=parent_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2" if state == "normal" else "arrow",
        )
        self._sync_width()
        self.bind("<Configure>", lambda _e: self._redraw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonRelease-1>", self._on_click)

    def _estimate_width(self) -> int:
        # 粗估中英文寬度，並加上左右 padding
        units = 0.0
        for ch in self._text:
            units += 1.75 if ord(ch) > 127 else 0.92
        return max(56, int(units * 7.8) + self._padx * 2)

    def _sync_width(self):
        super().configure(width=self._estimate_width())

    def _redraw(self):
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 4 or h < 4:
            w = self._estimate_width()
            h = self._height
        self.delete("all")
        if self._state == "disabled":
            fill = "#1E293B"
            fg = "#64748B"
            outline = "#334155"
        else:
            fill = self._hover if self._hovered else self._bg
            fg = self._fg
            outline = ""
        draw_rounded_rect(self, 1, 1, w - 1, h - 1, r=self._radius, fill=fill, outline=outline)
        self.create_text(w / 2, h / 2, text=self._text, fill=fg, font=self._font)

    def _on_enter(self, _event=None):
        if self._state != "disabled":
            self._hovered = True
            self._redraw()

    def _on_leave(self, _event=None):
        self._hovered = False
        self._redraw()

    def _on_click(self, event):
        if self._state == "disabled":
            return
        if 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
            if self._command:
                self._command()

    def configure(self, **kwargs):
        dirty = False
        if "text" in kwargs:
            self._text = kwargs.pop("text")
            self._sync_width()
            dirty = True
        if "bg" in kwargs:
            self._bg = kwargs.pop("bg")
            dirty = True
        if "hover" in kwargs:
            self._hover = kwargs.pop("hover")
            dirty = True
        if "activebackground" in kwargs:
            self._hover = kwargs.pop("activebackground")
            dirty = True
        if "fg" in kwargs:
            self._fg = kwargs.pop("fg")
            dirty = True
        if "state" in kwargs:
            self._state = kwargs.pop("state")
            super().configure(cursor="hand2" if self._state == "normal" else "arrow")
            if self._state == "disabled":
                self._hovered = False
            dirty = True
        if kwargs:
            super().configure(**kwargs)
        if dirty:
            self._redraw()

    config = configure


class RoundedPill(tk.Canvas):
    def __init__(self, parent, text: str, fg=AMBER, bg=BG_CARD, border=BORDER, parent_bg=BG_MAIN):
        self._text = text
        self._fg = fg
        self._bg = bg
        self._border = border
        self._font = ("Microsoft JhengHei UI", 9, "bold")
        super().__init__(parent, height=28, bg=parent_bg, bd=0, highlightthickness=0)
        self._sync_width()
        self.bind("<Configure>", lambda _e: self._redraw())

    def _estimate_width(self) -> int:
        units = sum(1.75 if ord(ch) > 127 else 0.92 for ch in self._text)
        return max(92, int(units * 7.6) + 22)

    def _sync_width(self):
        super().configure(width=self._estimate_width())

    def _redraw(self):
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 4 or h < 4:
            w = self._estimate_width()
            h = 28
        self.delete("all")
        draw_rounded_rect(self, 1, 1, w - 1, h - 1, r=13, fill=self._bg, outline=self._border, width=1)
        self.create_text(w / 2, h / 2, text=self._text, fill=self._fg, font=self._font)

    def set_status(self, text: str, fg: str):
        self._text = text
        self._fg = fg
        self._sync_width()
        self._redraw()


class RoundedProgressBar(tk.Canvas):
    def __init__(self, parent, bg=BG_CARD):
        super().__init__(parent, height=10, bg=bg, bd=0, highlightthickness=0)
        self._ratio = 0.0
        self._fill_color = TEAL
        self.bind("<Configure>", lambda _e: self._redraw())

    def set_progress(self, ratio: float, color: str = TEAL):
        self._ratio = max(0.0, min(1.0, float(ratio)))
        self._fill_color = color
        self._redraw()

    def _redraw(self):
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 8 or h < 4:
            return
        self.delete("all")
        draw_rounded_rect(self, 0, 1, w, h - 1, r=4, fill=BG_INPUT, outline=BORDER_INPUT, width=1)
        if self._ratio > 0.01:
            fill_w = max(10, int(w * self._ratio))
            draw_rounded_rect(self, 1, 2, min(w - 1, fill_w), h - 2, r=3, fill=self._fill_color, outline="")


def create_tray_image(dot_color: str = TEAL):
    if not HAS_TRAY:
        return None
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # 圓角深海黑曜石外框 + 青藍光環 + 極簡劍形 + 右上狀態光點
    draw.rounded_rectangle((2, 2, size - 3, size - 3), radius=15, fill="#0B1120", outline="#2DD4BF", width=2)
    draw.arc((11, 11, size - 12, size - 12), start=45, end=315, fill="#38BDF8", width=4)
    draw.line((22, 42, 43, 21), fill="#F8FAFC", width=5)
    draw.line((19, 34, 30, 45), fill="#2DD4BF", width=4)
    draw.line((16, 48, 22, 42), fill="#38BDF8", width=4)
    draw.ellipse((43, 9, 55, 21), fill=dot_color, outline="#0B1120", width=1)
    return img


DIALOG_STYLES = {
    "success": (GREEN, "#052E24", "✓", "#059669", "#047857"),
    "info": (TEAL, "#0B2938", "i", "#0D9488", "#0F766E"),
    "warn": (AMBER, "#332207", "!", "#D97706", "#B45309"),
    "error": (RED, "#361116", "×", "#DC2626", "#B91C1C"),
}

DIALOG_CHROMA_KEY = "#010203"


def create_dialog_badge_image(kind: str, size: int = 44):
    """
    以 4 倍超取樣繪製平滑圓形狀態徽章（含圓角向量圖示），再縮小成反鋸齒圖片。
    """
    if not HAS_TRAY or Image is None or ImageDraw is None:
        return None
    accent, badge_bg, _glyph, _btn, _hover = DIALOG_STYLES.get(kind, DIALOG_STYLES["info"])
    big = 176
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((8, 8, 168, 168), fill=badge_bg, outline=accent, width=8)

    def line(points, width=14):
        d.line(points, fill=accent, width=width, joint="curve")
        r = width / 2
        for x, y in points:
            d.ellipse((x - r, y - r, x + r, y + r), fill=accent)

    def dot(x, y, r=9):
        d.ellipse((x - r, y - r, x + r, y + r), fill=accent)

    if kind == "success":
        line([(52, 92), (78, 118), (126, 62)])
    elif kind == "warn":
        line([(88, 48), (88, 100)])
        dot(88, 124)
    elif kind == "error":
        line([(58, 58), (118, 118)])
        line([(118, 58), (58, 118)])
    else:
        dot(88, 52)
        line([(88, 76), (88, 126)])
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    return img.resize((size, size), resample)


def create_dialog_badge_photo(kind: str, size: int = 44):
    img = create_dialog_badge_image(kind, size)
    if img is None:
        return None
    try:
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return tk.PhotoImage(data=base64.b64encode(buf.getvalue()))
    except Exception:
        return None


class SaoDialog(tk.Toplevel):
    """
    SAO 深色圓角風格彈窗（無系統標題列，只顯示中間卡片），取代原生白底 messagebox。
    """

    def __init__(
        self,
        parent: tk.Misc | None,
        title: str,
        message: str,
        kind: str = "info",
        confirm_text: str = "確定",
        cancel_text: str | None = None,
        logo_photo=None,
    ):
        super().__init__(parent)
        # 先隱藏，等排版與置中完成再顯示，避免左上角閃一下
        self.withdraw()
        self.result = False
        accent, badge_bg, glyph, btn_bg, btn_hover = DIALOG_STYLES.get(kind, DIALOG_STYLES["info"])

        self.title(title)
        self.resizable(False, False)
        self.overrideredirect(True)
        self.configure(bg=DIALOG_CHROMA_KEY)
        try:
            self.wm_attributes("-transparentcolor", DIALOG_CHROMA_KEY)
        except Exception:
            self.configure(bg=BG_MAIN)

        card = RoundedCard(
            self,
            bg=BG_CARD,
            parent_bg=DIALOG_CHROMA_KEY,
            border="#2B4269",
            radius=14,
            padx=22,
            pady=20,
            accent_top=accent,
        )
        card.pack(fill="both", expand=True)
        body = card.body

        content_row = tk.Frame(body, bg=BG_CARD)
        content_row.pack(fill="x", pady=(0, 16))

        self._badge_photo = create_dialog_badge_photo(kind, size=44)
        if self._badge_photo is not None:
            badge = tk.Label(content_row, image=self._badge_photo, bg=BG_CARD, bd=0)
            badge.pack(side="left", anchor="n", padx=(0, 14))
        else:
            badge = tk.Canvas(content_row, width=44, height=44, bg=BG_CARD, bd=0, highlightthickness=0)
            badge.pack(side="left", anchor="n", padx=(0, 14))
            badge.create_oval(3, 3, 41, 41, fill=badge_bg, outline=accent, width=2)
            line_kw = dict(fill=accent, width=3.2, capstyle=tk.ROUND, joinstyle=tk.ROUND)
            if kind == "success":
                badge.create_line(13, 23, 20, 30, 31, 16, **line_kw)
            elif kind == "error":
                badge.create_line(15, 15, 29, 29, **line_kw)
                badge.create_line(29, 15, 15, 29, **line_kw)
            elif kind == "warn":
                badge.create_line(22, 12, 22, 25, **line_kw)
                badge.create_oval(20, 29, 24, 33, fill=accent, outline=accent)
            else:
                badge.create_oval(20, 12, 24, 16, fill=accent, outline=accent)
                badge.create_line(22, 20, 22, 32, **line_kw)

        text_col = tk.Frame(content_row, bg=BG_CARD)
        text_col.pack(side="left", fill="x", expand=True)
        lbl_title = tk.Label(
            text_col,
            text=title,
            bg=BG_CARD,
            fg=FG_TEXT,
            font=("Microsoft JhengHei UI", 12, "bold"),
            anchor="w",
            justify="left",
        )
        lbl_title.pack(anchor="w")
        lbl_msg = tk.Label(
            text_col,
            text=message,
            bg=BG_CARD,
            fg="#CBD5E1",
            font=("Microsoft JhengHei UI", 9),
            anchor="w",
            justify="left",
            wraplength=340,
        )
        lbl_msg.pack(anchor="w", pady=(6, 0))

        btn_row = tk.Frame(body, bg=BG_CARD)
        btn_row.pack(fill="x")

        RoundedButton(
            btn_row,
            confirm_text,
            self._on_confirm,
            bg=btn_bg,
            hover=btn_hover,
            parent_bg=BG_CARD,
            height=32,
            padx=18,
        ).pack(side="right")

        if cancel_text:
            RoundedButton(
                btn_row,
                cancel_text,
                self._on_cancel,
                bg="#1E293B",
                hover="#334155",
                parent_bg=BG_CARD,
                height=32,
                padx=16,
            ).pack(side="right", padx=(0, 8))

        # 無標題列，改以拖曳卡片文字區移動視窗
        self._drag = (0, 0)
        for w in (card, body, content_row, text_col, lbl_title, lbl_msg, badge):
            w.bind("<ButtonPress-1>", self._drag_start, add="+")
            w.bind("<B1-Motion>", self._drag_move, add="+")

        self.bind("<Return>", lambda _e: self._on_confirm())
        self.bind("<Escape>", lambda _e: self._on_cancel())
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

        self.update_idletasks()
        self._center_window(parent)

        if parent is not None and parent.winfo_viewable():
            self.transient(parent)
        else:
            self.attributes("-topmost", True)
        self.deiconify()
        self.lift()
        self.grab_set()
        self.focus_force()
        self.wait_window()

    def _drag_start(self, event):
        self._drag = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())

    def _drag_move(self, event):
        self.geometry(f"+{event.x_root - self._drag[0]}+{event.y_root - self._drag[1]}")

    def _center_window(self, parent):
        w = max(420, self.winfo_reqwidth())
        h = self.winfo_reqheight()
        if parent is not None and parent.winfo_viewable():
            px = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
            py = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
        else:
            px = (self.winfo_screenwidth() - w) // 2
            py = (self.winfo_screenheight() - h) // 2
        self.geometry(f"{w}x{h}+{max(20, px)}+{max(20, py)}")

    def _on_confirm(self):
        self.result = True
        self.destroy()

    def _on_cancel(self):
        self.result = False
        self.destroy()


class SaoQueueNotifierApp:
    def __init__(self, root: tk.Tk, start_minimized: bool = False, instance_guard: SingleInstanceGuard | None = None):
        self.root = root
        self.instance_guard = instance_guard
        self.root.title(f"SAO 練功排隊通知器 {APP_VERSION}")
        self.root.geometry("740x790")
        self.root.minsize(680, 720)
        self.root.configure(bg=BG_MAIN)

        self.app_dir = get_app_dir()
        self.config_path = os.path.join(self.app_dir, "config.json")
        self.status_path = os.path.join(self.app_dir, "data", "queue_status.json")
        self.config = BotConfig.load_file(self.config_path, default_host="127.0.0.1")

        self.server: QueueBotServer | None = None
        self.ui_queue: queue.Queue = queue.Queue()
        self.webhook_visible = False
        self._logo_photo = None

        self.tray_icon = None
        self.tray_status_text = "目前狀態：啟動中..."
        self._tray_color_cache: str | None = None
        self._tray_hint_shown = False
        self._is_quitting = False
        self._update_info: dict | None = None
        self._update_busy = False

        self._apply_window_icon()
        self._setup_styles()
        self._build_ui()
        self._load_form_from_config()
        self._setup_tray()
        apply_dark_titlebar(self.root)

        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close_request)
        self.root.after(150, self._poll_ui_queue)
        self.root.after(200, self._start_server)
        self.root.after(2500, lambda: self._check_updates(manual=False))
        if start_minimized and self.tray_icon:
            self.root.after(250, self._hide_to_tray)

    def _apply_window_icon(self):
        ico_path = get_resource_path(os.path.join("assets", "app.ico"))
        png_path = get_resource_path(os.path.join("assets", "logo.png"))
        if os.path.exists(ico_path):
            try:
                self.root.iconbitmap(ico_path)
            except Exception:
                pass
        if os.path.exists(png_path):
            try:
                self._logo_photo = tk.PhotoImage(file=png_path)
                self.root.iconphoto(True, self._logo_photo)
            except Exception:
                self._logo_photo = None

    def _setup_styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TFrame", background=BG_MAIN)
        style.configure("TLabel", background=BG_MAIN, foreground=FG_TEXT, font=("Microsoft JhengHei UI", 10))
        style.configure(
            "TRadiobutton",
            background=BG_CARD,
            foreground=FG_TEXT,
            font=("Microsoft JhengHei UI", 9),
        )
        style.map("TRadiobutton", background=[("active", BG_CARD)], foreground=[("active", TEAL)])
        style.configure(
            "TCheckbutton",
            background=BG_CARD,
            foreground=FG_TEXT,
            font=("Microsoft JhengHei UI", 9),
        )
        style.map("TCheckbutton", background=[("active", BG_CARD)], foreground=[("active", TEAL)])

    def _make_entry(self, parent, textvariable, show="", width=None):
        return tk.Entry(
            parent,
            textvariable=textvariable,
            show=show,
            width=width,
            bg=BG_INPUT,
            fg=FG_TEXT,
            insertbackground=TEAL,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER_INPUT,
            highlightcolor=TEAL,
            font=("Consolas", 10),
        )

    def _build_ui(self):
        outer = tk.Frame(self.root, bg=BG_MAIN, padx=18, pady=14)
        outer.pack(fill="both", expand=True)

        # Header
        header = tk.Frame(outer, bg=BG_MAIN)
        header.pack(fill="x", pady=(0, 10))

        title_wrap = tk.Frame(header, bg=BG_MAIN)
        title_wrap.pack(side="left")
        if self._logo_photo is not None:
            tk.Label(title_wrap, image=self._logo_photo, bg=BG_MAIN).pack(side="left", padx=(0, 10))
        tk.Label(
            title_wrap,
            text="SAO 練功排隊通知器",
            bg=BG_MAIN,
            fg=FG_TEXT,
            font=("Microsoft JhengHei UI", 15, "bold"),
        ).pack(side="left")
        tk.Label(
            title_wrap,
            text=APP_VERSION,
            bg="#13253D",
            fg=TEAL,
            padx=7,
            pady=2,
            font=("Consolas", 9, "bold"),
        ).pack(side="left", padx=(8, 0))

        if HAS_TRAY:
            RoundedButton(
                header,
                "縮到右下角",
                self._hide_to_tray,
                bg="#1E293B",
                hover="#334155",
                parent_bg=BG_MAIN,
                height=30,
                padx=11,
            ).pack(side="right", padx=(6, 0))

        self.btn_update = RoundedButton(
            header,
            "檢查更新",
            self._on_manual_check_update,
            bg="#1E293B",
            hover="#334155",
            parent_bg=BG_MAIN,
            height=30,
            padx=11,
        )
        self.btn_update.pack(side="right", padx=(6, 0))

        self.status_badge = RoundedPill(header, "● 啟動中...", fg=AMBER, bg=BG_CARD, border=BORDER, parent_bg=BG_MAIN)
        self.status_badge.pack(side="right")

        # Update Banner (hidden until a newer release is found)
        self.update_banner = RoundedCard(
            outer, bg=BG_BANNER, parent_bg=BG_MAIN, border="#10B981", radius=12, padx=14, pady=9
        )
        self.lbl_update_banner = tk.Label(
            self.update_banner.body,
            text="",
            bg=BG_BANNER,
            fg="#ECFDF5",
            font=("Microsoft JhengHei UI", 9, "bold"),
        )
        self.lbl_update_banner.pack(side="left")
        RoundedButton(
            self.update_banner.body,
            "開啟下載頁",
            self._on_open_release_page,
            bg="#065F46",
            hover="#047857",
            parent_bg=BG_BANNER,
            height=28,
            padx=10,
        ).pack(side="right", padx=(8, 0))
        self.btn_apply_update = RoundedButton(
            self.update_banner.body,
            "一鍵更新並重啟",
            self._on_apply_update,
            bg="#10B981",
            hover="#059669",
            fg="#022C22",
            parent_bg=BG_BANNER,
            height=28,
            padx=12,
        )
        self.btn_apply_update.pack(side="right")

        # Live Status Card (with SAO teal accent line + progress bar)
        self.status_card = RoundedCard(outer, accent_top=TEAL, radius=14, padx=18, pady=14)
        self.status_card.pack(fill="x", pady=(0, 12))
        sc = self.status_card.body

        top_row = tk.Frame(sc, bg=BG_CARD)
        top_row.pack(fill="x")

        left_stat = tk.Frame(top_row, bg=BG_CARD)
        left_stat.pack(side="left", anchor="w")
        self.lbl_pos_caption = tk.Label(
            left_stat, text="目前排隊順位", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)
        )
        self.lbl_pos_caption.pack(anchor="w")
        self.lbl_pos = tk.Label(
            left_stat, text="等待連線中", bg=BG_CARD, fg=TEAL, font=("Microsoft JhengHei UI", 23, "bold")
        )
        self.lbl_pos.pack(anchor="w")

        right_stat = tk.Frame(top_row, bg=BG_CARD)
        right_stat.pack(side="right", anchor="e")
        self.lbl_next = tk.Label(
            right_stat, text="下次預計通知：—", bg=BG_CARD, fg=FG_TEXT, font=("Microsoft JhengHei UI", 10, "bold")
        )
        self.lbl_next.pack(anchor="e")
        self.lbl_eta = tk.Label(
            right_stat, text="推進速度／預估時間：樣本累積中", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)
        )
        self.lbl_eta.pack(anchor="e", pady=(4, 0))

        # Queue Progress Bar row
        prog_wrap = tk.Frame(sc, bg=BG_CARD)
        prog_wrap.pack(fill="x", pady=(10, 0))
        self.lbl_prog = tk.Label(
            prog_wrap, text="本次排隊進度：等待中", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 8)
        )
        self.lbl_prog.pack(anchor="w", pady=(0, 4))
        self.progress_bar = RoundedProgressBar(prog_wrap, bg=BG_CARD)
        self.progress_bar.pack(fill="x")

        # Settings Card（分頁式：主頁／排隊通知／秘境通知／防呆與系統）
        cfg_card_wrap = RoundedCard(outer, radius=14, padx=18, pady=12)
        cfg_card_wrap.pack(fill="x", pady=(0, 12))
        cfg_card = cfg_card_wrap.body

        self.var_webhook = tk.StringVar()
        self.var_mention = tk.StringVar()
        self.var_mention.trace_add("write", lambda *_args: self._refresh_mention_hint())
        self.var_mode = tk.StringVar(value="milestone")
        self.var_interval = tk.StringVar()
        self.var_threshold = tk.StringVar()
        self.var_stale = tk.StringVar()
        self.var_port = tk.StringVar()
        self.var_minimize_to_tray = tk.BooleanVar(value=True)
        self.var_idle_alert = tk.BooleanVar(value=True)
        self.var_autostart = tk.BooleanVar(value=is_autostart_enabled())
        self.var_secret_realm_alert = tk.BooleanVar(value=True)
        self.var_secret_realm_enter_alert = tk.BooleanVar(value=True)
        self.var_secret_realm_warn_min = tk.StringVar(value="5")

        tab_bar = tk.Frame(cfg_card, bg=BG_CARD)
        tab_bar.pack(fill="x", pady=(0, 10))
        self._tab_buttons: dict[str, RoundedButton] = {}
        self._tab_frames: dict[str, tk.Frame] = {}
        self._active_tab = "home"
        for key, label in (
            ("home", "主頁（Discord）"),
            ("queue", "排隊通知"),
            ("secret", "秘境通知"),
            ("system", "防呆與系統"),
        ):
            btn = RoundedButton(
                tab_bar,
                label,
                lambda k=key: self._switch_tab(k),
                bg="#1E293B",
                hover="#334155",
                fg=FG_MUTED,
                height=30,
                padx=12,
            )
            btn.pack(side="left", padx=(0, 6))
            self._tab_buttons[key] = btn

        tab_area = tk.Frame(cfg_card, bg=BG_CARD)
        tab_area.pack(fill="x")
        tab_area.grid_columnconfigure(0, weight=1)
        for key in ("home", "queue", "secret", "system"):
            fr = tk.Frame(tab_area, bg=BG_CARD)
            fr.grid(row=0, column=0, sticky="nsew")
            self._tab_frames[key] = fr

        def _hint(parent, text, pady=(2, 6)):
            tk.Label(
                parent,
                text=text,
                bg=BG_CARD,
                fg=FG_MUTED,
                font=("Microsoft JhengHei UI", 8),
                anchor="w",
                justify="left",
                wraplength=640,
            ).pack(anchor="w", pady=pady)

        def _save_button_row(parent):
            row = tk.Frame(parent, bg=BG_CARD)
            row.pack(fill="x", pady=(8, 0))
            RoundedButton(row, "儲存並套用", self._on_save_apply, bg="#0D9488", hover="#0F766E").pack(side="left")
            return row

        # ---- 主頁：Discord ----
        home = self._tab_frames["home"]
        tk.Label(
            home, text="Discord Webhook 網址（必填）", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)
        ).pack(anchor="w")
        wh_row = tk.Frame(home, bg=BG_CARD)
        wh_row.pack(fill="x", pady=(3, 8))
        self.ent_webhook = self._make_entry(wh_row, self.var_webhook, show="*")
        self.ent_webhook.pack(side="left", fill="x", expand=True, ipady=5)
        self.btn_toggle_wh = RoundedButton(
            wh_row, "顯示", self._toggle_webhook_visibility, bg="#1E293B", hover="#334155", height=30, padx=12
        )
        self.btn_toggle_wh.pack(side="left", padx=(8, 0))

        tk.Label(home, text="提醒對象（選填）", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)).pack(
            anchor="w"
        )
        self._make_entry(home, self.var_mention).pack(fill="x", pady=(3, 2), ipady=5)
        self.lbl_mention_hint = tk.Label(
            home, text="", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 8), anchor="w"
        )
        self.lbl_mention_hint.pack(anchor="w", pady=(0, 8))

        btn_row1 = tk.Frame(home, bg=BG_CARD)
        btn_row1.pack(fill="x")
        RoundedButton(btn_row1, "儲存並套用", self._on_save_apply, bg="#0D9488", hover="#0F766E").pack(
            side="left", padx=(0, 8)
        )
        self.btn_test = RoundedButton(
            btn_row1, "測試 Discord 通知", self._on_test_discord, bg="#2563EB", hover="#1D4ED8"
        )
        self.btn_test.pack(side="left", padx=(0, 8))
        self.btn_toggle_srv = RoundedButton(
            btn_row1, "停止監控", self._on_toggle_server, bg="#334155", hover="#475569"
        )
        self.btn_toggle_srv.pack(side="left", padx=(0, 8))
        RoundedButton(btn_row1, "結束程式", self._quit_app, bg="#991B1B", hover="#7F1D1D").pack(side="right")

        tm_row = tk.Frame(home, bg=BG_CARD)
        tm_row.pack(fill="x", pady=(10, 0))
        tk.Label(
            tm_row,
            text="瀏覽器端：需安裝 Tampermonkey 並裝入回報腳本（只需裝一次）",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Microsoft JhengHei UI", 9),
        ).pack(side="left")
        RoundedButton(
            tm_row, "複製油猴腳本", self._on_copy_userscript, bg="#1E293B", hover="#334155", height=28, padx=10
        ).pack(side="right", padx=(8, 0))
        RoundedButton(
            tm_row, "一鍵安裝油猴腳本", self._on_open_userscript, bg="#0284C7", hover="#0369A1", height=28, padx=10
        ).pack(side="right")

        # ---- 排隊通知 ----
        queue_tab = self._tab_frames["queue"]
        tk.Label(queue_tab, text="通知模式", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)).pack(
            anchor="w"
        )
        mode_row = tk.Frame(queue_tab, bg=BG_CARD)
        mode_row.pack(fill="x", pady=(3, 8))
        ttk.Radiobutton(
            mode_row,
            text="里程碑模式（整百 300/200/100 → 50 → 每10位）",
            value="milestone",
            variable=self.var_mode,
        ).pack(side="left")
        ttk.Radiobutton(
            mode_row,
            text="定時模式（每 N 秒）",
            value="interval",
            variable=self.var_mode,
        ).pack(side="left", padx=(14, 0))

        num_row = tk.Frame(queue_tab, bg=BG_CARD)
        num_row.pack(fill="x", pady=(0, 4))
        for label_text, var in [
            ("定時秒數(預設60)", self.var_interval),
            ("緊急提醒門檻(預設10)", self.var_threshold),
            ("斷線逾時秒(預設180)", self.var_stale),
        ]:
            col = tk.Frame(num_row, bg=BG_CARD)
            col.pack(side="left", fill="x", expand=True, padx=(0, 8))
            tk.Label(col, text=label_text, bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)).pack(
                anchor="w"
            )
            self._make_entry(col, var, width=10).pack(fill="x", pady=(3, 0), ipady=4)
        _hint(queue_tab, "※ 緊急提醒門檻：排到前幾位時標記提醒；斷線逾時：排隊中超過此秒數沒收到瀏覽器更新就警告。")
        _save_button_row(queue_tab)

        # ---- 秘境通知 ----
        secret_tab = self._tab_frames["secret"]
        _hint(secret_tab, "瘴氣每層 20 分鐘，倒數低於設定分鐘時會標記提醒你；時間到會被上 Debuff。", pady=(0, 8))
        ttk.Checkbutton(
            secret_tab,
            text="進入秘境時發送通知（確認程式有偵測到秘境，不會標記提醒）",
            variable=self.var_secret_realm_enter_alert,
        ).pack(anchor="w", pady=(0, 6))
        sr_row = tk.Frame(secret_tab, bg=BG_CARD)
        sr_row.pack(fill="x", pady=(0, 2))
        ttk.Checkbutton(
            sr_row,
            text="啟用秘境倒數警告（紫色框／瘴氣），低於",
            variable=self.var_secret_realm_alert,
            command=self._sync_sr_entry_state,
        ).pack(side="left")
        self.ent_sr_warn_min = self._make_entry(sr_row, self.var_secret_realm_warn_min, width=4)
        self.ent_sr_warn_min.configure(justify="center")
        self.ent_sr_warn_min.pack(side="left", padx=(6, 6), ipady=2)
        tk.Label(
            sr_row,
            text="分鐘時標記通知（可設 1～19，預設 5）",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Microsoft JhengHei UI", 9),
        ).pack(side="left")
        _save_button_row(secret_tab)

        # ---- 防呆與系統 ----
        system_tab = self._tab_frames["system"]
        ttk.Checkbutton(
            system_tab,
            text="啟用角色發呆防踢警告（偵測到「開始發呆」或「我還在」彈窗時立即通知）",
            variable=self.var_idle_alert,
        ).pack(anchor="w", pady=(0, 6))
        chk_tray_text = (
            "按 X 關閉時縮到右下角背景執行"
            if HAS_TRAY
            else "系統匣背景執行（僅打包版 .exe 啟用）"
        )
        sys_row = tk.Frame(system_tab, bg=BG_CARD)
        sys_row.pack(fill="x", pady=(0, 6))
        ttk.Checkbutton(
            sys_row,
            text=chk_tray_text,
            variable=self.var_minimize_to_tray,
            state="normal" if HAS_TRAY else "disabled",
        ).pack(side="left")
        ttk.Checkbutton(
            sys_row,
            text="開機自動啟動（自動縮在右下角待命）",
            variable=self.var_autostart,
            command=self._on_toggle_autostart,
            state="normal" if sys.platform.startswith("win") else "disabled",
        ).pack(side="left", padx=(18, 0))
        port_row = tk.Frame(system_tab, bg=BG_CARD)
        port_row.pack(fill="x")
        tk.Label(
            port_row, text="本機埠號(預設18765)", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)
        ).pack(side="left")
        self._make_entry(port_row, self.var_port, width=10).pack(side="left", padx=(8, 0), ipady=4)
        _hint(system_tab, "※ 埠號需與油猴腳本一致，一般情況無需修改；留空按儲存會自動恢復預設值。")
        _save_button_row(system_tab)

        self._switch_tab("home")

        # Log panel
        log_card_wrap = RoundedCard(outer, radius=14, padx=14, pady=10)
        log_card_wrap.pack(fill="both", expand=True)
        log_card = log_card_wrap.body

        log_hdr = tk.Frame(log_card, bg=BG_CARD)
        log_hdr.pack(fill="x", pady=(0, 6))
        tk.Label(log_hdr, text="即時執行紀錄", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)).pack(side="left")
        RoundedButton(
            log_hdr, "清空", self._clear_logs, bg="#1E293B", hover="#334155", height=24, padx=10, radius=7
        ).pack(side="right")

        self.log_box = ScrolledText(
            log_card,
            height=8,
            bg=BG_INPUT,
            fg="#CBD5E1",
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER_INPUT,
            font=("Consolas", 9),
            state="disabled",
            wrap="word",
        )
        self.log_box.pack(fill="both", expand=True)
        self.log_box.tag_configure("info", foreground="#CBD5E1")
        self.log_box.tag_configure("milestone", foreground=ACCENT)
        self.log_box.tag_configure("success", foreground=GREEN)
        self.log_box.tag_configure("warn", foreground=AMBER)
        self.log_box.tag_configure("danger", foreground=RED)
        self.log_box.tag_configure("maint", foreground=PURPLE)
        self.log_box.tag_configure("update", foreground=TEAL)

    def _refresh_mention_hint(self):
        level, text = validate_mention_input(self.var_mention.get())
        color = FG_MUTED if level == "empty" else (GREEN if level == "ok" else AMBER)
        prefix = "" if level == "empty" else ("✓ " if level == "ok" else "⚠ ")
        self.lbl_mention_hint.configure(text=prefix + text, fg=color)

    def _show_dialog(self, title: str, message: str, kind: str = "info", confirm_text: str = "確定") -> bool:
        dlg = SaoDialog(
            self.root,
            title=title,
            message=message,
            kind=kind,
            confirm_text=confirm_text,
            logo_photo=self._logo_photo,
        )
        return dlg.result

    def _ask_dialog(
        self,
        title: str,
        message: str,
        kind: str = "info",
        confirm_text: str = "確定",
        cancel_text: str = "取消",
    ) -> bool:
        dlg = SaoDialog(
            self.root,
            title=title,
            message=message,
            kind=kind,
            confirm_text=confirm_text,
            cancel_text=cancel_text,
            logo_photo=self._logo_photo,
        )
        return dlg.result

    def _on_toggle_autostart(self):
        desired = bool(self.var_autostart.get())
        ok, msg = set_autostart(desired)
        if not ok:
            self.var_autostart.set(is_autostart_enabled())
            self._show_dialog("設定失敗", msg, kind="error")
            return
        self._append_log(f"[系統] {msg}")

    def _clear_logs(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _setup_tray(self):
        if not HAS_TRAY:
            return
        try:
            menu = pystray.Menu(
                pystray.MenuItem("顯示主視窗", self._on_tray_show, default=True),
                pystray.MenuItem(lambda _item: self.tray_status_text, None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    lambda _item: "停止監控" if (self.server and self.server.running) else "啟動監控",
                    self._on_tray_toggle_server,
                ),
                pystray.MenuItem("檢查更新", self._on_tray_check_update),
                pystray.MenuItem("結束程式", self._on_tray_quit),
            )
            self._tray_color_cache = AMBER
            self.tray_icon = pystray.Icon(
                "sao-queue-notifier",
                create_tray_image(AMBER),
                "SAO 練功排隊通知器｜啟動中",
                menu,
            )
            self.tray_icon.run_detached()
        except Exception as e:
            self.tray_icon = None
            self._append_log(f"[系統匣初始化略過] {e}")

    def _on_tray_show(self, _icon=None, _item=None):
        self.ui_queue.put(("tray_show", None))

    def _on_tray_toggle_server(self, _icon=None, _item=None):
        self.ui_queue.put(("tray_toggle_server", None))

    def _on_tray_check_update(self, _icon=None, _item=None):
        self.ui_queue.put(("tray_check_update", None))

    def _on_tray_quit(self, _icon=None, _item=None):
        self.ui_queue.put(("tray_quit", None))

    def _hide_to_tray(self):
        if not self.tray_icon:
            return
        self.root.withdraw()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self._append_log("[系統匣] 已縮到右下角背景執行；點擊圖示可還原，右鍵可結束程式")
            try:
                self.tray_icon.notify(
                    "程式仍在右下角背景監控，點一下圖示可還原，右鍵可結束。",
                    "SAO 練功排隊通知器",
                )
            except Exception:
                pass

    def _restore_from_tray(self):
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()

    def _update_tray_appearance(self, dot_color: str, status_text: str, tooltip: str):
        self.tray_status_text = status_text
        if not self.tray_icon:
            return
        try:
            self.tray_icon.title = tooltip[:120]
            if dot_color != self._tray_color_cache:
                self._tray_color_cache = dot_color
                self.tray_icon.icon = create_tray_image(dot_color)
            self.tray_icon.update_menu()
        except Exception:
            pass

    def _switch_tab(self, key: str):
        if key not in self._tab_frames:
            return
        self._active_tab = key
        self._tab_frames[key].tkraise()
        for k, btn in self._tab_buttons.items():
            if k == key:
                if k == "secret":
                    btn.configure(bg="#7E22CE", hover="#6B21A8", fg="#FFFFFF")
                else:
                    btn.configure(bg="#0D9488", hover="#0F766E", fg="#FFFFFF")
            else:
                btn.configure(bg="#1E293B", hover="#334155", fg=FG_MUTED)

    def _sync_sr_entry_state(self):
        enabled = bool(self.var_secret_realm_alert.get())
        self.ent_sr_warn_min.configure(
            state="normal" if enabled else "disabled",
            disabledbackground="#0D1426",
            disabledforeground="#475569",
        )

    def _load_form_from_config(self):
        c = self.config
        self.var_webhook.set(c.discord_webhook_url)
        self.var_mention.set(c.discord_mention)
        self.var_mode.set(c.report_mode)
        self.var_interval.set(str(c.report_interval_sec))
        self.var_threshold.set(str(c.alert_threshold))
        self.var_stale.set(str(c.stale_timeout_sec))
        self.var_port.set(str(c.port))
        self.var_minimize_to_tray.set(bool(c.minimize_to_tray))
        self.var_idle_alert.set(bool(c.idle_alert_enabled))
        self.var_secret_realm_alert.set(bool(c.secret_realm_alert_enabled))
        self.var_secret_realm_enter_alert.set(bool(c.secret_realm_enter_alert_enabled))
        self.var_secret_realm_warn_min.set(str(c.secret_realm_warn_minutes))
        self._sync_sr_entry_state()
        self._refresh_mention_hint()

    def _read_config_from_form(self) -> BotConfig | None:
        try:
            port = int(self.var_port.get().strip() or "18765")
            interval = int(self.var_interval.get().strip() or "60")
            threshold = int(self.var_threshold.get().strip() or "10")
            stale = int(self.var_stale.get().strip() or "180")
            sr_warn_min = int(self.var_secret_realm_warn_min.get().strip() or "5")
        except ValueError:
            self._show_dialog("輸入格式錯誤", "埠號、秒數、門檻與秘境警告分鐘必須為整數。", kind="error")
            return None

        mention_norm = normalize_mention(self.var_mention.get())
        self.var_mention.set(mention_norm)

        cfg = BotConfig(
            host="127.0.0.1",
            port=port,
            discord_webhook_url=self.var_webhook.get().strip(),
            discord_mention=mention_norm,
            report_mode=self.var_mode.get(),
            report_interval_sec=interval,
            alert_threshold=threshold,
            stale_timeout_sec=stale,
            finish_confirm_sec=self.config.finish_confirm_sec,
            tz_offset_hours=self.config.tz_offset_hours,
            minimize_to_tray=bool(self.var_minimize_to_tray.get()),
            idle_alert_enabled=bool(self.var_idle_alert.get()),
            idle_alert_cooldown_sec=self.config.idle_alert_cooldown_sec,
            secret_realm_alert_enabled=bool(self.var_secret_realm_alert.get()),
            secret_realm_warn_minutes=sr_warn_min,
            secret_realm_enter_alert_enabled=bool(self.var_secret_realm_enter_alert.get()),
        ).sanitized()

        self.var_port.set(str(cfg.port))
        self.var_interval.set(str(cfg.report_interval_sec))
        self.var_threshold.set(str(cfg.alert_threshold))
        self.var_stale.set(str(cfg.stale_timeout_sec))
        self.var_secret_realm_warn_min.set(str(cfg.secret_realm_warn_minutes))
        return cfg

    def _toggle_webhook_visibility(self):
        self.webhook_visible = not self.webhook_visible
        self.ent_webhook.configure(show="" if self.webhook_visible else "*")
        self.btn_toggle_wh.configure(text="隱藏" if self.webhook_visible else "顯示")

    def _classify_log_tag(self, text: str) -> str:
        if any(k in text for k in ("發呆警告", "錯誤", "失敗", "超過時限", "被佔用", "已斷線", "時間已到")):
            return "danger"
        if "秘境" in text and "警告" in text:
            return "danger"
        if any(k in text for k in ("維護", "更新中", "秘境")):
            return "maint"
        if any(k in text for k in ("排隊完成", "已連線", "已恢復", "更新完成", "維護／更新已結束")):
            return "success"
        if any(k in text for k in ("即將排到", "系統匣", "尚未設定")):
            return "warn"
        if "[更新]" in text:
            return "update"
        if "推播通知" in text:
            return "milestone"
        return "info"

    def _append_log(self, text: str):
        tag = self._classify_log_tag(text)
        self.log_box.configure(state="normal")
        self.log_box.insert("end", text + "\n", tag)
        line_count = int(self.log_box.index("end-1c").split(".")[0])
        if line_count > 300:
            self.log_box.delete("1.0", f"{line_count - 250}.0")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _enqueue_log(self, line: str):
        self.ui_queue.put(("log", line))

    def _enqueue_snapshot(self, snap: dict):
        self.ui_queue.put(("snapshot", snap))

    def _enqueue_urgent_alert(self, title: str, message: str):
        self.ui_queue.put(("urgent_alert", (title, message)))

    def _enqueue_focus(self):
        self.ui_queue.put(("tray_show", None))

    def _poll_ui_queue(self):
        if self._is_quitting:
            return
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "snapshot":
                    self._render_snapshot(payload)
                elif kind == "test_done":
                    ok, msg = payload
                    self.btn_test.configure(state="normal", text="測試 Discord 通知")
                    if ok:
                        self._show_dialog(
                            "測試成功",
                            "已送出測試卡片至你的 Discord 頻道！\n如果頻道有亮出通知，代表 Webhook 設定完成。",
                            kind="success",
                            confirm_text="太好了",
                        )
                    else:
                        self._show_dialog("測試失敗", msg, kind="error")
                elif kind == "tray_show":
                    self._restore_from_tray()
                elif kind == "tray_toggle_server":
                    self._on_toggle_server()
                elif kind == "tray_check_update":
                    self._restore_from_tray()
                    self._check_updates(manual=True)
                elif kind == "tray_quit":
                    self._quit_app()
                    return
                elif kind == "update_check_done":
                    self._handle_update_check_result(*payload)
                elif kind == "update_progress":
                    downloaded, total = payload
                    if total > 0:
                        pct = min(100, int(downloaded * 100 / total))
                        msg = f"下載中 {pct}%"
                    else:
                        msg = f"下載中 {downloaded // 1024} KB"
                    self.btn_apply_update.configure(text=msg)
                    self.btn_update.configure(text=msg)
                elif kind == "update_ready":
                    new_exe_path = payload
                    self._append_log("[更新] 下載並驗證完成，即將套用新版並自動重啟...")
                    try:
                        # 先釋放單實例鎖與連接埠，再啟動背景替換腳本並立即結束本行程
                        self._release_runtime_resources()
                        launch_windows_self_update(new_exe_path, sys.executable)
                        self._quit_app(force_exit=True)
                        return
                    except Exception as e:
                        self._reset_update_buttons()
                        self._show_dialog(
                            "更新套用失敗",
                            f"無法自動重啟套用更新：{e}\n可改點「開啟下載頁」手動覆蓋。",
                            kind="error",
                        )
                elif kind == "update_failed":
                    err_msg = payload
                    self._reset_update_buttons()
                    self._append_log(f"[更新失敗] {err_msg}")
                    self._show_dialog(
                        "更新失敗",
                        f"{err_msg}\n\n你也可以點「開啟下載頁」手動下載最新版。",
                        kind="error",
                    )
                elif kind == "urgent_alert":
                    alert_title, alert_msg = payload
                    if self.tray_icon:
                        try:
                            self.tray_icon.notify(alert_msg, f"SAO 排隊通知器｜{alert_title}")
                        except Exception:
                            pass
        except queue.Empty:
            pass
        if not self._is_quitting:
            self.root.after(150, self._poll_ui_queue)

    def _render_snapshot(self, snap: dict):
        clients = snap.get("active_clients", 0)
        mode = snap.get("mode", "idle")
        first = snap.get("first") or {}
        latest = snap.get("latest") or {}
        pos = latest.get("pos")
        first_pos = first.get("pos")
        next_pos = snap.get("next_notify_pos")
        metrics = snap.get("metrics") or {}
        sr = snap.get("secret_realm")
        sr_active = isinstance(sr, dict) and bool(sr.get("active"))

        if not self.server or not self.server.running:
            self.status_badge.set_status("● 已停止", RED)
            tray_color = RED
            tray_status = "目前狀態：監控已停止"
            tray_tip = "SAO 練功排隊通知器｜已停止"
        elif clients > 0:
            self.status_badge.set_status(f"● 瀏覽器已連線（{clients}）", GREEN)
            tray_color = GREEN
            tray_status = "目前狀態：已連線（未排隊）"
            tray_tip = "SAO 練功排隊通知器｜已連線（未排隊）"
        else:
            self.status_badge.set_status(f"● 等待瀏覽器連線（:{self.config.port}）", AMBER)
            tray_color = AMBER
            tray_status = "目前狀態：等待瀏覽器連線"
            tray_tip = f"SAO 練功排隊通知器｜等待瀏覽器連線 (:{self.config.port})"

        if mode == "maintenance":
            self.lbl_pos_caption.configure(text="目前排隊順位")
            self.status_card.set_style(accent_top=PURPLE, border=BORDER)
            self.lbl_pos.configure(text="伺服器維護／更新中", fg=PURPLE)
            self.lbl_prog.configure(text="本次排隊進度：伺服器維護暫停中")
            self.progress_bar.set_progress(0.0, PURPLE)
            if self.server and self.server.running:
                tray_color = PURPLE
                tray_status = "目前狀態：伺服器維護／更新中"
                tray_tip = "SAO 練功排隊通知器｜伺服器維護／更新中"
        elif mode == "queuing" and pos is not None:
            is_low = pos <= self.config.alert_threshold
            self.lbl_pos_caption.configure(text="目前排隊順位")
            self.status_card.set_style(accent_top=AMBER if is_low else TEAL, border=BORDER)
            self.lbl_pos.configure(text=f"第 {pos} 位", fg=AMBER if is_low else TEAL)
            if first_pos and first_pos > 0:
                advanced = max(0, first_pos - pos)
                ratio = max(0.03, min(1.0, advanced / first_pos))
                pct = int(round((advanced / first_pos) * 100))
                self.lbl_prog.configure(
                    text=f"本次排隊進度：第 {first_pos} → {pos} 位（已前進 {advanced} 位，{pct}%）"
                )
                self.progress_bar.set_progress(ratio, AMBER if is_low else TEAL)
            else:
                self.lbl_prog.configure(text=f"本次排隊進度：目前第 {pos} 位")
                self.progress_bar.set_progress(0.05, TEAL)
            if self.server and self.server.running:
                tray_color = AMBER if is_low else TEAL
                next_brief = f"下次：{next_pos}" if next_pos is not None else "待完成"
                tray_status = f"目前狀態：第 {pos} 位（{next_brief}）"
                tray_tip = f"SAO 練功排隊通知器｜第 {pos} 位（{next_brief}）"
        elif clients > 0 and sr_active:
            rem_sec = int(sr.get("remaining_sec") or 0)
            sr_name = sr.get("name") or "秘境"
            sr_label = sr.get("label") or "瘴氣"
            sr_timer = sr.get("timer_text") or format_countdown(rem_sec)
            warn_min = self.config.secret_realm_warn_minutes
            is_sr_warn = rem_sec <= warn_min * 60
            sr_color = RED if is_sr_warn else PURPLE

            self.lbl_pos_caption.configure(text=f"秘境倒數計時（{sr_label}）")
            self.status_card.set_style(accent_top=sr_color, border=sr_color)
            self.lbl_pos.configure(text=f"{sr_label} {sr_timer}", fg=sr_color)
            denom = max(1200, rem_sec)
            ratio = max(0.03, min(1.0, rem_sec / denom)) if rem_sec > 0 else 0.0
            warn_tag = "⚠ 已低於警告區間！" if is_sr_warn else "倒數監控中"
            self.lbl_prog.configure(
                text=f"秘境狀態：{sr_name}｜{sr_label}剩餘 {format_duration(rem_sec)}（{warn_tag}）"
            )
            self.progress_bar.set_progress(ratio, sr_color)
            if self.server and self.server.running:
                tray_color = sr_color
                tray_status = f"目前狀態：秘境 {sr_label} {sr_timer}"
                tray_tip = f"SAO 練功排隊通知器｜{sr_name} {sr_label} {sr_timer}"
        elif clients > 0:
            self.lbl_pos_caption.configure(text="目前排隊順位")
            self.status_card.set_style(accent_top=TEAL, border=BORDER)
            self.lbl_pos.configure(text="目前未排隊", fg=GREEN)
            self.lbl_prog.configure(text="本次排隊進度：目前遊戲中（無排隊）")
            self.progress_bar.set_progress(1.0, GREEN)
        else:
            self.lbl_pos_caption.configure(text="目前排隊順位")
            self.status_card.set_style(accent_top=TEAL, border=BORDER)
            self.lbl_pos.configure(text="等待連線中", fg=FG_MUTED)
            self.lbl_prog.configure(text="本次排隊進度：等待瀏覽器連線")
            self.progress_bar.set_progress(0.0, TEAL)

        if mode == "maintenance":
            self.lbl_next.configure(text="下次預計通知：伺服器開機時")
            self.lbl_eta.configure(text="推進速度／預估時間：維護暫停中")
        elif mode == "idle" and clients > 0 and sr_active:
            warn_min = self.config.secret_realm_warn_minutes
            if not self.config.secret_realm_alert_enabled:
                self.lbl_next.configure(text="秘境警告：已停用")
            elif sr.get("warned"):
                self.lbl_next.configure(text=f"秘境警告：已通知（低於 {warn_min} 分）")
            else:
                self.lbl_next.configure(text=f"秘境警告：低於 {warn_min} 分鐘時通知")
            self.lbl_eta.configure(text=f"目前秘境：{sr.get('name') or '秘境'}")
        else:
            if self.config.report_mode == "milestone":
                if mode == "queuing":
                    next_txt = f"第 {next_pos} 位" if next_pos is not None else "排隊完成時"
                else:
                    next_txt = "—"
                self.lbl_next.configure(text=f"下次預計通知：{next_txt}")
            else:
                self.lbl_next.configure(text=f"定時回報：每 {self.config.report_interval_sec} 秒")

            rate = metrics.get("recent_rate_per_min") or metrics.get("overall_rate_per_min")
            eta_sec = metrics.get("eta_seconds")
            eta_clock = metrics.get("eta_clock")
            if rate is not None and eta_sec is not None:
                self.lbl_eta.configure(text=f"均速約 {rate:.1f} 人/分｜預估 {format_duration(eta_sec)}（約 {eta_clock}）")
            elif rate is not None:
                self.lbl_eta.configure(text=f"均速約 {rate:.1f} 人/分")
            else:
                self.lbl_eta.configure(text="推進速度／預估時間：樣本累積中")

        self._update_tray_appearance(tray_color, tray_status, tray_tip)

    def _start_server(self):
        if self.server and self.server.running:
            return
        self.server = QueueBotServer(
            config=self.config,
            status_file=self.status_path,
            logger=self._enqueue_log,
            on_change=self._enqueue_snapshot,
            on_alert=self._enqueue_urgent_alert,
            on_focus=self._enqueue_focus,
        )
        try:
            self.server.start()
            self.btn_toggle_srv.configure(text="停止監控", bg="#334155", hover="#475569")
            self._render_snapshot(self.server.tracker.get_snapshot())
        except OSError as e:
            self.server = None
            self.status_badge.set_status(f"● 埠號 {self.config.port} 被佔用", RED)
            self.btn_toggle_srv.configure(text="啟動監控", bg="#0D9488", hover="#0F766E")
            self._update_tray_appearance(
                RED,
                f"目前狀態：埠號 {self.config.port} 被佔用",
                f"SAO 練功排隊通知器｜埠號 {self.config.port} 被佔用",
            )
            self._append_log(
                f"[啟動失敗] 無法監聽 127.0.0.1:{self.config.port}（{e}）。請確認是否已有 Docker 或其他程式佔用此埠。"
            )

    def _stop_server(self):
        if self.server:
            self.server.stop()
        self.btn_toggle_srv.configure(text="啟動監控", bg="#0D9488", hover="#0F766E")
        self.status_badge.set_status("● 已停止", RED)
        self._update_tray_appearance(RED, "目前狀態：監控已停止", "SAO 練功排隊通知器｜已停止")

    def _on_toggle_server(self):
        if self.server and self.server.running:
            self._stop_server()
        else:
            cfg = self._read_config_from_form()
            if cfg:
                self.config = cfg
                self.config.save_file(self.config_path)
            self._start_server()

    def _on_save_apply(self):
        new_cfg = self._read_config_from_form()
        if not new_cfg:
            return
        port_changed = new_cfg.port != self.config.port
        self.config = new_cfg
        self.config.save_file(self.config_path)

        if self.server and self.server.running:
            if port_changed:
                self._stop_server()
                self._start_server()
            else:
                self.server.update_config(self.config)
        else:
            self._start_server()

        self._append_log(f"設定已儲存至 {self.config_path}")

    def _on_test_discord(self):
        cfg = self._read_config_from_form()
        if not cfg:
            return
        if not cfg.discord_webhook_url:
            self._show_dialog("尚未填寫 Webhook", "請先貼上 Discord Webhook 網址再測試。", kind="warn")
            return
        self.config = cfg
        self.config.save_file(self.config_path)
        if self.server and self.server.running:
            self.server.update_config(self.config)

        self.btn_test.configure(state="disabled", text="發送中...")

        def worker():
            ok, msg = send_test_notification(cfg, logger=self._enqueue_log)
            self.ui_queue.put(("test_done", (ok, msg)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_open_userscript(self):
        webbrowser.open(USERSCRIPT_RAW_URL)
        self._append_log("已開啟油猴腳本安裝頁（若未自動跳出安裝，請先確認瀏覽器已安裝 Tampermonkey）")

    def _on_manual_check_update(self):
        if self._update_info and self._update_info.get("has_update") and not self._update_busy:
            self._prompt_apply_update(self._update_info)
            return
        self._check_updates(manual=True)

    def _check_updates(self, manual: bool = False):
        if self._update_busy:
            return
        self._update_busy = True
        if manual:
            self.btn_update.configure(state="disabled", text="檢查中...")

        def worker():
            try:
                info = check_latest_release(APP_VERSION)
                self.ui_queue.put(("update_check_done", (True, info, manual)))
            except Exception as e:
                self.ui_queue.put(("update_check_done", (False, str(e), manual)))

        threading.Thread(target=worker, daemon=True).start()

    def _reset_update_buttons(self):
        self._update_busy = False
        if self._update_info and self._update_info.get("has_update"):
            ver = self._update_info["latest_version"]
            self.btn_update.configure(state="normal", text=f"更新至 {ver}", bg="#059669", hover="#047857")
            self.btn_apply_update.configure(state="normal", text="一鍵更新並重啟")
        else:
            self.btn_update.configure(state="normal", text="檢查更新", bg="#1E293B", hover="#334155")
            self.btn_apply_update.configure(state="normal", text="一鍵更新並重啟")

    def _handle_update_check_result(self, ok: bool, data, manual: bool):
        self._update_busy = False
        if not ok:
            self.btn_update.configure(state="normal", text="檢查更新")
            if manual:
                self._append_log(f"[檢查更新失敗] {data}")
                self._show_dialog("檢查更新失敗", str(data), kind="error")
            return

        info = data
        self._update_info = info
        if info.get("has_update"):
            latest = info["latest_version"]
            self.lbl_update_banner.configure(text=f"發現新版本 {latest}（目前 {APP_VERSION}）")
            if not self.update_banner.winfo_ismapped():
                self.update_banner.pack(fill="x", pady=(0, 10), before=self.status_card)
            self._reset_update_buttons()
            self._append_log(f"[更新] 發現新版本 {latest}（目前 {APP_VERSION}），可點「一鍵更新並重啟」")
            if manual:
                self._prompt_apply_update(info)
            elif self.tray_icon and self.root.state() == "withdrawn":
                try:
                    self.tray_icon.notify(f"發現新版本 {latest}，點擊開啟視窗即可一鍵更新！", "SAO 練功排隊通知器")
                except Exception:
                    pass
        else:
            self._reset_update_buttons()
            if manual:
                self._append_log(f"[更新] 目前已是最新版本（{APP_VERSION}）")
                self._show_dialog("已是最新版本", f"目前版本 {APP_VERSION} 已是最新版本！", kind="success")

    def _prompt_apply_update(self, info: dict):
        latest = info["latest_version"]
        size_mb = info.get("asset_size", 0) / (1024 * 1024)
        size_str = f"（約 {size_mb:.1f} MB）" if size_mb > 0 else ""
        if not getattr(sys, "frozen", False):
            if self._ask_dialog(
                "發現新版本",
                f"發現新版本 {latest}{size_str}（目前 {APP_VERSION}）。\n\n"
                "目前是從原始碼執行，無法覆蓋 .exe；是否開啟 GitHub Releases 下載頁？",
                kind="info",
                confirm_text="開啟下載頁",
                cancel_text="稍後再說",
            ):
                webbrowser.open(info["release_url"])
            return

        if self._ask_dialog(
            "發現新版本",
            f"發現新版本 {latest}{size_str}（目前 {APP_VERSION}）。\n\n"
            "是否立即下載新版並自動重啟？（你的設定檔 config.json 會完整保留）",
            kind="info",
            confirm_text="立即更新並重啟",
            cancel_text="稍後再說",
        ):
            self._on_apply_update()

    def _on_open_release_page(self):
        url = (self._update_info or {}).get("release_url") or f"{REPO_URL}/releases"
        webbrowser.open(url)

    def _on_apply_update(self):
        if self._update_busy or not self._update_info:
            return
        info = self._update_info
        if not getattr(sys, "frozen", False):
            self._show_dialog("提示", "一鍵覆蓋更新僅適用於打包版 SAOQueueNotifier.exe，將為你開啟下載頁。", kind="info")
            self._on_open_release_page()
            return
        if not info.get("download_url"):
            self._show_dialog("找不到下載檔", "這個版本尚未附上 .exe 檔案，將為你開啟下載頁。", kind="error")
            self._on_open_release_page()
            return

        self._update_busy = True
        self.btn_update.configure(state="disabled", text="下載中...")
        self.btn_apply_update.configure(state="disabled", text="下載中...")
        self._append_log(f"[更新] 開始下載 {info['latest_version']}...")

        dest_path = os.path.join(self.app_dir, "SAOQueueNotifier.exe.new")

        def worker():
            try:
                download_update_exe(
                    download_url=info["download_url"],
                    dest_path=dest_path,
                    expected_size=info.get("asset_size", 0),
                    on_progress=lambda d, t: self.ui_queue.put(("update_progress", (d, t))),
                )
                self.ui_queue.put(("update_ready", dest_path))
            except Exception as e:
                self.ui_queue.put(("update_failed", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_copy_userscript(self):
        script_path = get_resource_path(os.path.join("tampermonkey", "sao-queue-reporter.user.js"))
        try:
            with open(script_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.root.clipboard_clear()
            self.root.clipboard_append(content)
            self.root.update()
            self._append_log("已複製 Tampermonkey 腳本內容到剪貼簿")
            self._show_dialog(
                "已複製油猴腳本",
                "已將油猴腳本複製到剪貼簿！\n請在 Tampermonkey 點「新增腳本」貼上並存檔。",
                kind="success",
            )
        except Exception as e:
            self._show_dialog(
                "讀取失敗",
                f"無法讀取油猴腳本：{e}\n可改用「一鍵安裝油猴腳本」從 GitHub 取得。",
                kind="error",
            )

    def _on_window_close_request(self):
        if self.tray_icon and self.var_minimize_to_tray.get():
            self._hide_to_tray()
            return
        self._quit_app()

    def _release_runtime_resources(self):
        if self.server and self.server.running:
            self.server.stop()
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
            self.tray_icon = None
        if self.instance_guard:
            self.instance_guard.release()

    def _quit_app(self, force_exit: bool = False):
        if self._is_quitting:
            return
        self._is_quitting = True
        self._release_runtime_resources()
        try:
            self.root.destroy()
        except Exception:
            pass
        if force_exit:
            os._exit(0)


def main():
    parser = argparse.ArgumentParser(description="SAO 練功排隊通知器 Windows 圖形介面")
    parser.add_argument("--minimized", action="store_true", help="啟動後直接縮到右下角系統匣")
    args, _unknown = parser.parse_known_args()

    guard = SingleInstanceGuard()
    if not guard.acquire():
        cfg = BotConfig.load_file(os.path.join(get_app_dir(), "config.json"), default_host="127.0.0.1")
        if not notify_existing_instance_focus(cfg.port):
            tmp = tk.Tk()
            tmp.withdraw()
            SaoDialog(
                tmp,
                title="程式已在執行中",
                message="SAO 練功排隊通知器已在背景執行中！\n請點擊 Windows 右下角系統匣圖示開啟主視窗。",
                kind="info",
                confirm_text="知道了",
            )
            tmp.destroy()
        return

    root = tk.Tk()
    SaoQueueNotifierApp(root, start_minimized=args.minimized, instance_guard=guard)
    root.mainloop()


if __name__ == "__main__":
    main()
