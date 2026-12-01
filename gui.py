import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText
import webbrowser

from bot import BotConfig, QueueBotServer, format_duration, normalize_mention, send_test_notification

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


class SaoQueueNotifierApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("SAO 練功排隊通知器")
        self.root.geometry("700x760")
        self.root.minsize(640, 680)
        self.root.configure(bg=BG_MAIN)

        self.app_dir = get_app_dir()
        self.config_path = os.path.join(self.app_dir, "config.json")
        self.status_path = os.path.join(self.app_dir, "data", "queue_status.json")
        self.config = BotConfig.load_file(self.config_path, default_host="127.0.0.1")

        self.server: QueueBotServer | None = None
        self.ui_queue: queue.Queue = queue.Queue()
        self.webhook_visible = False

        self._setup_styles()
        self._build_ui()
        self._load_form_from_config()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(150, self._poll_ui_queue)
        self.root.after(200, self._start_server)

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

    def _make_button(self, parent, text, command, bg="#2563EB", hover="#1D4ED8", fg="#FFFFFF"):
        btn = tk.Button(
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
        return btn

    def _make_entry(self, parent, textvariable, show="", width=None):
        entry = tk.Entry(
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
        return entry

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

        # Live Status Card
        status_card = tk.Frame(outer, bg=BG_CARD, padx=16, pady=14, highlightthickness=1, highlightbackground=BORDER)
        status_card.pack(fill="x", pady=(0, 12))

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
        num_row.pack(fill="x", pady=(0, 12))

        self.var_interval = tk.StringVar()
        self.var_threshold = tk.StringVar()
        self.var_stale = tk.StringVar()
        self.var_port = tk.StringVar()

        for label_text, var in [
            ("定時秒數", self.var_interval),
            ("緊急提醒門檻", self.var_threshold),
            ("斷線逾時(秒)", self.var_stale),
            ("本機埠號", self.var_port),
        ]:
            col = tk.Frame(num_row, bg=BG_CARD)
            col.pack(side="left", fill="x", expand=True, padx=(0, 8))
            tk.Label(col, text=label_text, bg=BG_CARD, fg=FG_MUTED, font=("Microsoft JhengHei UI", 9)).pack(anchor="w")
            self._make_entry(col, var, width=10).pack(fill="x", pady=(3, 0), ipady=4)

        # Action buttons row 1
        btn_row1 = tk.Frame(cfg_card, bg=BG_CARD)
        btn_row1.pack(fill="x")

        self._make_button(btn_row1, "儲存並套用", self._on_save_apply, bg="#2563EB", hover="#1D4ED8").pack(
            side="left", padx=(0, 8)
        )
        self.btn_test = self._make_button(btn_row1, "測試 Discord 通知", self._on_test_discord, bg="#059669", hover="#047857")
        self.btn_test.pack(side="left", padx=(0, 8))
        self.btn_toggle_srv = self._make_button(btn_row1, "停止監控", self._on_toggle_server, bg="#475569", hover="#334155")
        self.btn_toggle_srv.pack(side="left")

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
            height=9,
            bg=BG_INPUT,
            fg="#CBD5E1",
            relief="flat",
            font=("Consolas", 9),
            state="disabled",
            wrap="word",
        )
        self.log_box.pack(fill="both", expand=True)

    def _load_form_from_config(self):
        c = self.config
        self.var_webhook.set(c.discord_webhook_url)
        self.var_mention.set(c.discord_mention)
        self.var_mode.set(c.report_mode)
        self.var_interval.set(str(c.report_interval_sec))
        self.var_threshold.set(str(c.alert_threshold))
        self.var_stale.set(str(c.stale_timeout_sec))
        self.var_port.set(str(c.port))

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

        return BotConfig(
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
        ).sanitized()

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

    def _poll_ui_queue(self):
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
        except queue.Empty:
            pass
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
        elif clients > 0:
            self.status_badge.configure(text=f"● 瀏覽器已連線（{clients}）", fg=GREEN)
        else:
            self.status_badge.configure(text=f"● 等待瀏覽器連線（:{self.config.port}）", fg=AMBER)

        if mode == "maintenance":
            self.lbl_pos.configure(text="伺服器維護／更新中", fg=PURPLE)
        elif mode == "queuing" and pos is not None:
            self.lbl_pos.configure(text=f"第 {pos} 位", fg=AMBER if pos <= self.config.alert_threshold else ACCENT)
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

    def _start_server(self):
        if self.server and self.server.running:
            return
        self.server = QueueBotServer(
            config=self.config,
            status_file=self.status_path,
            logger=self._enqueue_log,
            on_change=self._enqueue_snapshot,
        )
        try:
            self.server.start()
            self.btn_toggle_srv.configure(text="停止監控", bg="#475569")
            self._render_snapshot(self.server.tracker.get_snapshot())
        except OSError as e:
            self.server = None
            self.status_badge.configure(text=f"● 埠號 {self.config.port} 被佔用", fg=RED)
            self.btn_toggle_srv.configure(text="啟動監控", bg="#2563EB")
            self._append_log(f"[啟動失敗] 無法監聽 127.0.0.1:{self.config.port}（{e}）。請確認是否已有 Docker 或另一個視窗正在執行。")

    def _stop_server(self):
        if self.server:
            self.server.stop()
        self.btn_toggle_srv.configure(text="啟動監控", bg="#2563EB")
        self.status_badge.configure(text="● 已停止", fg=RED)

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

    def _on_close(self):
        if self.server and self.server.running:
            self.server.stop()
        self.root.destroy()


def main():
    root = tk.Tk()
    SaoQueueNotifierApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
