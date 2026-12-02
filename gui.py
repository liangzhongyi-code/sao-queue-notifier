import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText
import webbrowser

from bot import BotConfig, QueueBotServer, format_duration, normalize_mention, send_test_notification
from updater import APP_VERSION, check_latest_release, download_update_exe, launch_windows_self_update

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

BG_MAIN = "#0F172A"
BG_CARD = "#1E293B"
BG_INPUT = "#0B1220"
FG_TEXT = "#F1F5F9"
FG_MUTED = "#94A3B8"
ACCENT = "#38BDF8"
GREEN = "#34D399"
AMBER = "#FBBF24"
RED = "#F87171"
PURPLE = "#C084FC"
BORDER = "#334155"


def get_app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def get_resource_path(rel_path: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel_path)


def create_tray_image(dot_color: str = ACCENT):
    if not HAS_TRAY:
        return None
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((2, 2, size - 3, size - 3), radius=14, fill="#0F172A", outline="#475569", width=3)
    draw.ellipse((14, 14, size - 15, size - 15), fill=dot_color)
    draw.ellipse((24, 24, size - 25, size - 25), fill="#0F172A")
    draw.ellipse((27, 27, size - 28, size - 28), fill="#F8FAFC")
    return img


class SaoQueueNotifierApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"SAO 練功排隊通知器 {APP_VERSION}")
        self.root.geometry("700x805")
        self.root.minsize(640, 725)
        self.root.configure(bg=BG_MAIN)

        self.app_dir = get_app_dir()
        self.config_path = os.path.join(self.app_dir, "config.json")
        self.status_path = os.path.join(self.app_dir, "data", "queue_status.json")
        self.config = BotConfig.load_file(self.config_path, default_host="127.0.0.1")

        self.server: QueueBotServer | None = None
        self.ui_queue: queue.Queue = queue.Queue()
        self.webhook_visible = False

        self.tray_icon = None
        self.tray_status_text = "目前狀態：啟動中..."
        self._tray_color_cache: str | None = None
        self._tray_hint_shown = False
        self._is_quitting = False
        self._update_info: dict | None = None
        self._update_busy = False

        self._setup_styles()
        self._build_ui()
        self._load_form_from_config()
        self._setup_tray()

        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close_request)
        self.root.after(150, self._poll_ui_queue)
        self.root.after(200, self._start_server)
        self.root.after(2500, lambda: self._check_updates(manual=False))

    def _setup_styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TFrame", background=BG_MAIN)
        style.configure("Card.TFrame", background=BG_CARD)
        style.configure("TLabel", background=BG_MAIN, foreground=FG_TEXT, font=("Microsoft JhengHei UI", 10))
        style.configure("Card.TLabel", background=BG_CARD, foreground=FG_TEXT, font=("Microsoft JhengHei UI", 10))
        style.configure("Muted.TLabel", background=BG_CARD, foreground=FG_MUTED, font=("Microsoft JhengHei UI", 9))
        style.configure(
            "TRadiobutton",
            background=BG_CARD,
            foreground=FG_TEXT,
            font=("Microsoft JhengHei UI", 10),
        )
        style.map("TRadiobutton", background=[("active", BG_CARD)], foreground=[("active", ACCENT)])
        style.configure(
            "TCheckbutton",
            background=BG_CARD,
            foreground=FG_TEXT,
            font=("Microsoft JhengHei UI", 9),
        )
        style.map("TCheckbutton", background=[("active", BG_CARD)], foreground=[("active", ACCENT)])

    def _make_button(self, parent, text, command, bg="#2563EB", hover="#1D4ED8", fg="#FFFFFF"):
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            relief="flat",
            bd=0,
            padx=12,
            pady=7,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9, "bold"),
        )

    def _make_entry(self, parent, textvariable, show="", width=None):
        return tk.Entry(
            parent,
            textvariable=textvariable,
            show=show,
            width=width,
            bg=BG_INPUT,
            fg=FG_TEXT,
            insertbackground=FG_TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
            font=("Consolas", 10),
        )

    def _build_ui(self):
        outer = tk.Frame(self.root, bg=BG_MAIN, padx=18, pady=14)
        outer.pack(fill="both", expand=True)

        # Header
        header = tk.Frame(outer, bg=BG_MAIN)
        header.pack(fill="x", pady=(0, 12))

        tk.Label(
            header,
            text="SAO 練功排隊通知器",
            bg=BG_MAIN,
            fg=FG_TEXT,
            font=("Microsoft JhengHei UI", 15, "bold"),
        ).pack(side="left")

        if HAS_TRAY:
            self._make_button(
                header, "縮到右下角", self._hide_to_tray, bg="#334155", hover="#475569"
            ).pack(side="right", padx=(8, 0))

        self.btn_update = self._make_button(
            header, "檢查更新", self._on_manual_check_update, bg="#334155", hover="#475569"
        )
        self.btn_update.pack(side="right", padx=(8, 0))

        self.status_badge = tk.Label(
            header,
            text="● 啟動中...",
            bg=BG_CARD,
            fg=AMBER,
            padx=10,
            pady=4,
            font=("Microsoft JhengHei UI", 9, "bold"),
        )
        self.status_badge.pack(side="right")

        # Update Banner (hidden until a newer release is found)
        self.update_banner = tk.Frame(
            outer, bg="#064E3B", padx=14, pady=9, highlightthickness=1, highlightbackground="#10B981"
        )
        self.lbl_update_banner = tk.Label(
            self.update_banner,
            text="",
            bg="#064E3B",
            fg="#ECFDF5",
            font=("Microsoft JhengHei UI", 9, "bold"),
        )
        self.lbl_update_banner.pack(side="left")
        self._make_button(
            self.update_banner, "開啟下載頁", self._on_open_release_page, bg="#065F46", hover="#047857"
        ).pack(side="right", padx=(8, 0))
        self.btn_apply_update = self._make_button(
            self.update_banner, "一鍵更新並重啟", self._on_apply_update, bg="#10B981", hover="#059669", fg="#022C22"
        )
        self.btn_apply_update.pack(side="right")

        # Live Status Card
        self.status_card = tk.Frame(outer, bg=BG_CARD, padx=16, pady=14, highlightthickness=1, highlightbackground=BORDER)
        self.status_card.pack(fill="x", pady=(0, 12))
        status_card = self.status_card

        top_row = tk.Frame(status_card, bg=BG_CARD)
        top_row.pack(fill="x")

        left_stat = tk.Frame(top_row, bg=BG_CARD)
        left_stat.pack(side="left", anchor="w")
        tk.Label(left_stat, text="目前排隊順位", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)).pack(anchor="w")
        self.lbl_pos = tk.Label(
            left_stat, text="等待連線中", bg=BG_CARD, fg=ACCENT, font=("Microsoft JhengHei UI", 22, "bold")
        )
        self.lbl_pos.pack(anchor="w")

        right_stat = tk.Frame(top_row, bg=BG_CARD)
        right_stat.pack(side="right", anchor="e")
        self.lbl_next = tk.Label(
            right_stat, text="下次預計通知：—", bg=BG_CARD, fg=FG_TEXT, font=("Microsoft JhengHei UI", 10, "bold")
        )
        self.lbl_next.pack(anchor="e")
        self.lbl_eta = tk.Label(
            right_stat, text="推進速度／預估時間：計算中", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)
        )
        self.lbl_eta.pack(anchor="e", pady=(4, 0))

        # Settings Card
        cfg_card = tk.Frame(outer, bg=BG_CARD, padx=16, pady=14, highlightthickness=1, highlightbackground=BORDER)
        cfg_card.pack(fill="x", pady=(0, 12))

        tk.Label(
            cfg_card, text="Discord 與通知設定", bg=BG_CARD, fg=FG_TEXT, font=("Microsoft JhengHei UI", 11, "bold")
        ).pack(anchor="w", pady=(0, 10))

        # Webhook row
        tk.Label(cfg_card, text="Discord Webhook 網址（必填）", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)).pack(
            anchor="w"
        )
        wh_row = tk.Frame(cfg_card, bg=BG_CARD)
        wh_row.pack(fill="x", pady=(3, 10))
        self.var_webhook = tk.StringVar()
        self.ent_webhook = self._make_entry(wh_row, self.var_webhook, show="*")
        self.ent_webhook.pack(side="left", fill="x", expand=True, ipady=5)
        self.btn_toggle_wh = self._make_button(
            wh_row, "顯示", self._toggle_webhook_visibility, bg="#334155", hover="#475569"
        )
        self.btn_toggle_wh.pack(side="left", padx=(8, 0))

        # Mention row
        tk.Label(
            cfg_card,
            text="提醒對象（選填：貼 18 位 Discord 使用者 ID 會自動轉成 <@ID> 響鈴，或填 @here）",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Microsoft JhengHei UI", 9),
        ).pack(anchor="w")
        self.var_mention = tk.StringVar()
        self._make_entry(cfg_card, self.var_mention).pack(fill="x", pady=(3, 10), ipady=5)

        # Mode row
        tk.Label(cfg_card, text="通知模式", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)).pack(anchor="w")
        mode_row = tk.Frame(cfg_card, bg=BG_CARD)
        mode_row.pack(fill="x", pady=(3, 10))
        self.var_mode = tk.StringVar(value="milestone")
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

        # Numeric fields row
        num_row = tk.Frame(cfg_card, bg=BG_CARD)
        num_row.pack(fill="x", pady=(0, 10))

        self.var_interval = tk.StringVar()
        self.var_threshold = tk.StringVar()
        self.var_stale = tk.StringVar()
        self.var_port = tk.StringVar()

        for label_text, var in [
            ("定時秒數(預設60)", self.var_interval),
            ("緊急提醒門檻(預設10)", self.var_threshold),
            ("斷線逾時秒(預設180)", self.var_stale),
            ("本機埠號(預設18765)", self.var_port),
        ]:
            col = tk.Frame(num_row, bg=BG_CARD)
            col.pack(side="left", fill="x", expand=True, padx=(0, 8))
            tk.Label(col, text=label_text, bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)).pack(anchor="w")
            self._make_entry(col, var, width=10).pack(fill="x", pady=(3, 0), ipady=4)

        tk.Label(
            cfg_card,
            text="※ 本機埠號預設為 18765（需與油猴腳本一致），一般情況無需修改；留空按儲存會自動恢復預設值。",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Microsoft JhengHei UI", 8),
        ).pack(anchor="w", pady=(0, 8))

        # Tray & idle alert option checkboxes
        self.var_minimize_to_tray = tk.BooleanVar(value=True)
        self.var_idle_alert = tk.BooleanVar(value=True)
        tray_row = tk.Frame(cfg_card, bg=BG_CARD)
        tray_row.pack(fill="x", pady=(0, 6))
        chk_text = (
            "按右上角關閉（X）時縮到右下角系統匣背景執行（右鍵系統匣圖示可完全結束）"
            if HAS_TRAY
            else "系統匣背景執行（未安裝 pystray / pillow，僅於打包版 .exe 自動啟用）"
        )
        self.chk_tray = ttk.Checkbutton(
            tray_row,
            text=chk_text,
            variable=self.var_minimize_to_tray,
            state="normal" if HAS_TRAY else "disabled",
        )
        self.chk_tray.pack(side="left")

        idle_row = tk.Frame(cfg_card, bg=BG_CARD)
        idle_row.pack(fill="x", pady=(0, 12))
        ttk.Checkbutton(
            idle_row,
            text="啟用角色發呆警告（偵測到「離線太久，角色開始發呆...」時立即通知避免 3 分鐘後被踢）",
            variable=self.var_idle_alert,
        ).pack(side="left")

        # Action buttons row
        btn_row1 = tk.Frame(cfg_card, bg=BG_CARD)
        btn_row1.pack(fill="x")

        self._make_button(btn_row1, "儲存並套用", self._on_save_apply, bg="#2563EB", hover="#1D4ED8").pack(
            side="left", padx=(0, 8)
        )
        self.btn_test = self._make_button(
            btn_row1, "測試 Discord 通知", self._on_test_discord, bg="#059669", hover="#047857"
        )
        self.btn_test.pack(side="left", padx=(0, 8))
        self.btn_toggle_srv = self._make_button(
            btn_row1, "停止監控", self._on_toggle_server, bg="#475569", hover="#334155"
        )
        self.btn_toggle_srv.pack(side="left", padx=(0, 8))
        self._make_button(btn_row1, "結束程式", self._quit_app, bg="#991B1B", hover="#7F1D1D").pack(side="right")

        # Tampermonkey helper row
        tm_card = tk.Frame(outer, bg=BG_CARD, padx=16, pady=10, highlightthickness=1, highlightbackground=BORDER)
        tm_card.pack(fill="x", pady=(0, 12))
        tk.Label(
            tm_card,
            text="瀏覽器端：需安裝 Tampermonkey 並裝入回報腳本（只需裝一次）",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Microsoft JhengHei UI", 9),
        ).pack(side="left")
        self._make_button(tm_card, "複製油猴腳本", self._on_copy_userscript, bg="#334155", hover="#475569").pack(
            side="right", padx=(8, 0)
        )
        self._make_button(tm_card, "一鍵安裝油猴腳本", self._on_open_userscript, bg="#0284C7", hover="#0369A1").pack(
            side="right"
        )

        # Log panel
        log_card = tk.Frame(outer, bg=BG_CARD, padx=12, pady=10, highlightthickness=1, highlightbackground=BORDER)
        log_card.pack(fill="both", expand=True)
        tk.Label(log_card, text="即時執行紀錄", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)).pack(
            anchor="w", pady=(0, 6)
        )
        self.log_box = ScrolledText(
            log_card,
            height=8,
            bg=BG_INPUT,
            fg="#CBD5E1",
            relief="flat",
            font=("Consolas", 9),
            state="disabled",
            wrap="word",
        )
        self.log_box.pack(fill="both", expand=True)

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

    def _read_config_from_form(self) -> BotConfig | None:
        try:
            port = int(self.var_port.get().strip() or "18765")
            interval = int(self.var_interval.get().strip() or "60")
            threshold = int(self.var_threshold.get().strip() or "10")
            stale = int(self.var_stale.get().strip() or "180")
        except ValueError:
            messagebox.showerror("輸入格式錯誤", "埠號、秒數與門檻必須為整數。")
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
        ).sanitized()

        self.var_port.set(str(cfg.port))
        self.var_interval.set(str(cfg.report_interval_sec))
        self.var_threshold.set(str(cfg.alert_threshold))
        self.var_stale.set(str(cfg.stale_timeout_sec))
        return cfg

    def _toggle_webhook_visibility(self):
        self.webhook_visible = not self.webhook_visible
        self.ent_webhook.configure(show="" if self.webhook_visible else "*")
        self.btn_toggle_wh.configure(text="隱藏" if self.webhook_visible else "顯示")

    def _append_log(self, text: str):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", text + "\n")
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
                        messagebox.showinfo("測試成功", "已送出測試通知，請檢查你的 Discord 頻道！")
                    else:
                        messagebox.showerror("測試失敗", msg)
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
                        launch_windows_self_update(new_exe_path, sys.executable)
                        self._quit_app()
                        return
                    except Exception as e:
                        self._reset_update_buttons()
                        messagebox.showerror("更新套用失敗", f"無法自動重啟套用更新：{e}\n可改點「開啟下載頁」手動覆蓋。")
                elif kind == "update_failed":
                    err_msg = payload
                    self._reset_update_buttons()
                    self._append_log(f"[更新失敗] {err_msg}")
                    messagebox.showerror("更新失敗", f"{err_msg}\n\n你也可以點「開啟下載頁」手動下載最新版。")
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
        latest = snap.get("latest") or {}
        pos = latest.get("pos")
        next_pos = snap.get("next_notify_pos")
        metrics = snap.get("metrics") or {}

        if not self.server or not self.server.running:
            self.status_badge.configure(text="● 已停止", fg=RED)
            tray_color = RED
            tray_status = "目前狀態：監控已停止"
            tray_tip = "SAO 練功排隊通知器｜已停止"
        elif clients > 0:
            self.status_badge.configure(text=f"● 瀏覽器已連線（{clients}）", fg=GREEN)
            tray_color = GREEN
            tray_status = "目前狀態：已連線（未排隊）"
            tray_tip = "SAO 練功排隊通知器｜已連線（未排隊）"
        else:
            self.status_badge.configure(text=f"● 等待瀏覽器連線（:{self.config.port}）", fg=AMBER)
            tray_color = AMBER
            tray_status = "目前狀態：等待瀏覽器連線"
            tray_tip = f"SAO 練功排隊通知器｜等待瀏覽器連線 (:{self.config.port})"

        if mode == "maintenance":
            self.lbl_pos.configure(text="伺服器維護／更新中", fg=PURPLE)
            if self.server and self.server.running:
                tray_color = PURPLE
                tray_status = "目前狀態：伺服器維護／更新中"
                tray_tip = "SAO 練功排隊通知器｜伺服器維護／更新中"
        elif mode == "queuing" and pos is not None:
            is_low = pos <= self.config.alert_threshold
            self.lbl_pos.configure(text=f"第 {pos} 位", fg=AMBER if is_low else ACCENT)
            if self.server and self.server.running:
                tray_color = AMBER if is_low else ACCENT
                next_brief = f"下次：{next_pos}" if next_pos is not None else "待完成"
                tray_status = f"目前狀態：第 {pos} 位（{next_brief}）"
                tray_tip = f"SAO 練功排隊通知器｜第 {pos} 位（{next_brief}）"
        elif clients > 0:
            self.lbl_pos.configure(text="目前未排隊", fg=GREEN)
        else:
            self.lbl_pos.configure(text="等待連線中", fg=FG_MUTED)

        if mode == "maintenance":
            self.lbl_next.configure(text="下次預計通知：伺服器開機時")
        elif self.config.report_mode == "milestone":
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
        )
        try:
            self.server.start()
            self.btn_toggle_srv.configure(text="停止監控", bg="#475569")
            self._render_snapshot(self.server.tracker.get_snapshot())
        except OSError as e:
            self.server = None
            self.status_badge.configure(text=f"● 埠號 {self.config.port} 被佔用", fg=RED)
            self.btn_toggle_srv.configure(text="啟動監控", bg="#2563EB")
            self._update_tray_appearance(
                RED,
                f"目前狀態：埠號 {self.config.port} 被佔用",
                f"SAO 練功排隊通知器｜埠號 {self.config.port} 被佔用",
            )
            self._append_log(
                f"[啟動失敗] 無法監聽 127.0.0.1:{self.config.port}（{e}）。請確認是否已有 Docker 或另一個視窗正在執行。"
            )

    def _stop_server(self):
        if self.server:
            self.server.stop()
        self.btn_toggle_srv.configure(text="啟動監控", bg="#2563EB")
        self.status_badge.configure(text="● 已停止", fg=RED)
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
            messagebox.showwarning("尚未填寫 Webhook", "請先貼上 Discord Webhook 網址再測試。")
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
            self.btn_update.configure(state="normal", text=f"更新至 {ver}", bg="#059669", activebackground="#047857")
            self.btn_apply_update.configure(state="normal", text="一鍵更新並重啟")
        else:
            self.btn_update.configure(state="normal", text="檢查更新", bg="#334155", activebackground="#475569")
            self.btn_apply_update.configure(state="normal", text="一鍵更新並重啟")

    def _handle_update_check_result(self, ok: bool, data, manual: bool):
        self._update_busy = False
        if not ok:
            self.btn_update.configure(state="normal", text="檢查更新")
            if manual:
                self._append_log(f"[檢查更新失敗] {data}")
                messagebox.showerror("檢查更新失敗", str(data))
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
                messagebox.showinfo("已是最新版本", f"目前版本 {APP_VERSION} 已是最新版本！")

    def _prompt_apply_update(self, info: dict):
        latest = info["latest_version"]
        size_mb = info.get("asset_size", 0) / (1024 * 1024)
        size_str = f"（約 {size_mb:.1f} MB）" if size_mb > 0 else ""
        if not getattr(sys, "frozen", False):
            if messagebox.askyesno(
                "發現新版本",
                f"發現新版本 {latest}{size_str}（目前 {APP_VERSION}）。\n\n"
                "目前是從原始碼執行，無法覆蓋 .exe；是否開啟 GitHub Releases 下載頁？",
            ):
                webbrowser.open(info["release_url"])
            return

        if messagebox.askyesno(
            "發現新版本",
            f"發現新版本 {latest}{size_str}（目前 {APP_VERSION}）。\n\n"
            "是否立即下載新版並自動重啟？（你的設定檔 config.json 會完整保留）",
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
            messagebox.showinfo("提示", "一鍵覆蓋更新僅適用於打包版 SAOQueueNotifier.exe，將為你開啟下載頁。")
            self._on_open_release_page()
            return
        if not info.get("download_url"):
            messagebox.showerror("找不到下載檔", "這個版本尚未附上 .exe 檔案，將為你開啟下載頁。")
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
            messagebox.showinfo("已複製", "已將油猴腳本複製到剪貼簿！\n請在 Tampermonkey 點「新增腳本」貼上並存檔。")
        except Exception as e:
            messagebox.showerror("讀取失敗", f"無法讀取油猴腳本：{e}\n可改用「一鍵安裝油猴腳本」從 GitHub 取得。")

    def _on_window_close_request(self):
        if self.tray_icon and self.var_minimize_to_tray.get():
            self._hide_to_tray()
            return
        self._quit_app()

    def _quit_app(self):
        if self._is_quitting:
            return
        self._is_quitting = True
        if self.server and self.server.running:
            self.server.stop()
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
            self.tray_icon = None
        try:
            self.root.destroy()
        except Exception:
            pass


def main():
    root = tk.Tk()
    SaoQueueNotifierApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
