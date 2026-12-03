import argparse
import base64
import hashlib
import json
import os
import re
import signal
import socket
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

COLOR_INFO = 0x3B82F6         # 藍：一般進度回報
COLOR_START = 0x06B6D4        # 青：開始監控
COLOR_ALERT = 0xF59E0B        # 橘：即將排到
COLOR_SUCCESS = 0x10B981      # 綠：排隊完成 / 恢復連線 / 更新結束
COLOR_DANGER = 0xEF4444       # 紅：斷線逾時
COLOR_MAINTENANCE = 0xA855F7  # 紫：伺服器維護／更新中
COLOR_SECRET_REALM = 0x9333EA # 深紫：秘境瘴氣倒數警告

MAINTENANCE_KEYWORDS = (
    "世界暫停中",
    "按下了暫停鍵",
    "系統維護",
    "伺服器維護",
    "維護中",
    "更新中",
    "停機維護",
    "暫停服務",
    "under maintenance",
    "server maintenance",
)


def safe_print(msg: str, stream=None):
    target = sys.stdout if stream is None else stream
    if target is None:
        return
    try:
        print(msg, file=target, flush=True)
    except UnicodeEncodeError:
        enc = getattr(target, "encoding", None) or "utf-8"
        safe_text = msg.encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe_text, file=target, flush=True)


def detect_maintenance(raw: str) -> bool:
    if not raw:
        return False
    lower = raw.lower()
    return any(kw in lower for kw in MAINTENANCE_KEYWORDS)


def normalize_mention(raw: str) -> str:
    """
    將使用者輸入的提醒對象轉為 Discord 可觸發標記的格式：
    - 純數字 ID（15~22 碼）自動轉為 <@ID>
    - 已是 <@...> / @here / @everyone 則原樣保留
    """
    val = (raw or "").strip()
    if not val:
        return ""
    if re.fullmatch(r"\d{15,22}", val):
        return f"<@{val}>"
    return val


@dataclass
class BotConfig:
    host: str = "0.0.0.0"
    port: int = 18765
    discord_webhook_url: str = ""
    discord_mention: str = ""
    report_mode: str = "milestone"  # "milestone" | "interval"
    report_interval_sec: int = 60
    alert_threshold: int = 10
    stale_timeout_sec: int = 180
    finish_confirm_sec: int = 8
    tz_offset_hours: float = 8.0
    minimize_to_tray: bool = True
    idle_alert_enabled: bool = True
    idle_alert_cooldown_sec: int = 20
    secret_realm_alert_enabled: bool = True
    secret_realm_warn_minutes: int = 5
    secret_realm_enter_alert_enabled: bool = True

    def sanitized(self) -> "BotConfig":
        mode = (self.report_mode or "milestone").strip().lower()
        if mode not in ("milestone", "interval"):
            mode = "milestone"
        return BotConfig(
            host=(self.host or "127.0.0.1").strip(),
            port=max(1, min(65535, int(self.port))),
            discord_webhook_url=(self.discord_webhook_url or "").strip(),
            discord_mention=normalize_mention(self.discord_mention),
            report_mode=mode,
            report_interval_sec=max(10, int(self.report_interval_sec)),
            alert_threshold=max(0, int(self.alert_threshold)),
            stale_timeout_sec=max(30, int(self.stale_timeout_sec)),
            finish_confirm_sec=max(0, int(self.finish_confirm_sec)),
            tz_offset_hours=float(self.tz_offset_hours),
            minimize_to_tray=bool(self.minimize_to_tray),
            idle_alert_enabled=bool(self.idle_alert_enabled),
            idle_alert_cooldown_sec=max(5, int(self.idle_alert_cooldown_sec)),
            secret_realm_alert_enabled=bool(self.secret_realm_alert_enabled),
            secret_realm_warn_minutes=max(1, min(19, int(self.secret_realm_warn_minutes))),
            secret_realm_enter_alert_enabled=bool(self.secret_realm_enter_alert_enabled),
        )

    @classmethod
    def from_env(cls) -> "BotConfig":
        idle_env = os.getenv("IDLE_ALERT_ENABLED", "true").strip().lower()
        sr_env = os.getenv("SECRET_REALM_ALERT_ENABLED", "true").strip().lower()
        sr_enter_env = os.getenv("SECRET_REALM_ENTER_ALERT_ENABLED", "true").strip().lower()
        return cls(
            host=os.getenv("HOST", "0.0.0.0"),
            port=int(os.getenv("PORT", "18765")),
            discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", ""),
            discord_mention=os.getenv("DISCORD_MENTION", ""),
            report_mode=os.getenv("REPORT_MODE", "milestone"),
            report_interval_sec=int(os.getenv("REPORT_INTERVAL_SEC", "60")),
            alert_threshold=int(os.getenv("ALERT_THRESHOLD", "10")),
            stale_timeout_sec=int(os.getenv("STALE_TIMEOUT_SEC", "180")),
            finish_confirm_sec=int(os.getenv("FINISH_CONFIRM_SEC", "8")),
            tz_offset_hours=float(os.getenv("TZ_OFFSET_HOURS", "8")),
            idle_alert_enabled=idle_env not in ("0", "false", "no", "off"),
            idle_alert_cooldown_sec=int(os.getenv("IDLE_ALERT_COOLDOWN_SEC", "20")),
            secret_realm_alert_enabled=sr_env not in ("0", "false", "no", "off"),
            secret_realm_warn_minutes=int(os.getenv("SECRET_REALM_WARN_MINUTES", "5")),
            secret_realm_enter_alert_enabled=sr_enter_env not in ("0", "false", "no", "off"),
        ).sanitized()

    @classmethod
    def load_file(cls, path: str, default_host: str = "127.0.0.1") -> "BotConfig":
        base = cls(host=default_host)
        if not path or not os.path.exists(path):
            return base.sanitized()
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                fields = {k: data[k] for k in asdict(base).keys() if k in data}
                return cls(**{**asdict(base), **fields}).sanitized()
        except Exception:
            pass
        return base.sanitized()

    def save_file(self, path: str):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(asdict(self.sanitized()), f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def now_local(tz_offset_hours: float = 8.0, ts: float | None = None) -> datetime:
    tz = timezone(timedelta(hours=tz_offset_hours))
    if ts is None:
        return datetime.now(tz)
    return datetime.fromtimestamp(ts, tz)


def format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    hours, rem = divmod(sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours} 小時 {minutes} 分"
    if minutes > 0:
        return f"{minutes} 分 {secs} 秒" if minutes < 5 else f"{minutes} 分"
    return f"{secs} 秒"


def calc_next_notify_pos(current_pos: int, alert_threshold: int = 10) -> int | None:
    """
    計算下一個里程碑通知順位：
    - 順位 > 100：往下取整百（例如 350 -> 300 -> 200 -> 100）
    - 51 ~ 100：於第 50 位通知一次
    - 11 ~ 50：每 10 位通知一次（40、30、20、10）
    - <= alert_threshold：不重複推播，待排隊完成時通知
    """
    if current_pos > 100:
        return ((current_pos - 1) // 100) * 100
    if current_pos > 50:
        return 50
    if current_pos > alert_threshold:
        next_step = ((current_pos - 1) // 10) * 10
        return max(alert_threshold, next_step)
    return None


def format_countdown(seconds: int) -> str:
    sec = max(0, int(seconds))
    hours, rem = divmod(sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def parse_timer_seconds(timer_text: str) -> int | None:
    text = (timer_text or "").strip()
    if not text or ":" not in text:
        return None
    parts = text.split(":")
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        return None
    nums = [int(p) for p in parts]
    if len(nums) == 2:
        m, s = nums
        return m * 60 + s if 0 <= s < 60 else None
    h, m, s = nums
    return h * 3600 + m * 60 + s if (0 <= m < 60 and 0 <= s < 60) else None


def parse_secret_realm(data: dict, raw: str = "") -> dict | None:
    """
    解析瀏覽器回報的秘境倒數資訊（優先讀取結構化 secret_realm，其次嘗試由 raw 補抓）。
    """
    sr = data.get("secret_realm") if isinstance(data, dict) else None
    if isinstance(sr, dict):
        if not sr.get("active", True):
            return None
        rem_val = sr.get("remaining_sec")
        rem_sec: int | None = None
        if isinstance(rem_val, int) and not isinstance(rem_val, bool) and rem_val >= 0:
            rem_sec = rem_val
        elif isinstance(rem_val, str) and rem_val.strip().isdigit():
            rem_sec = int(rem_val.strip())
        timer_text = str(sr.get("timer_text", "") or "").strip()[:16]
        if rem_sec is None and timer_text:
            rem_sec = parse_timer_seconds(timer_text)
        if rem_sec is None:
            return None
        if not timer_text:
            timer_text = format_countdown(rem_sec)
        name = str(sr.get("name", "") or "秘境").strip()[:80] or "秘境"
        label = str(sr.get("label", "") or "瘴氣").strip()[:24] or "瘴氣"
        return {
            "active": True,
            "name": name,
            "label": label,
            "timer_text": timer_text,
            "remaining_sec": rem_sec,
        }

    # 若未明確傳入 secret_realm（例如舊版腳本），嘗試從 raw 補抓
    if (not isinstance(data, dict) or "secret_realm" not in data) and raw:
        m_timer = re.search(r"(瘴氣|毒霧|瘴毒|詛咒|侵蝕|寒氣|秘境倒數)\s*[：:]?\s*(\d{1,2}:\d{2}(?::\d{2})?)", raw)
        if m_timer:
            rem_sec = parse_timer_seconds(m_timer.group(2))
            if rem_sec is not None:
                m_name = re.search(r"第\s*\d+\s*層\s*[·・•\-]\s*[^\s]{0,24}[秘祕]境[^\s]{0,12}", raw)
                name = re.sub(r"\s+", " ", m_name.group(0)).strip() if m_name else "秘境"
                return {
                    "active": True,
                    "name": name[:80],
                    "label": m_timer.group(1)[:24],
                    "timer_text": m_timer.group(2)[:16],
                    "remaining_sec": rem_sec,
                }
    return None


def parse_pos(pos_val, raw: str) -> int | None:
    if isinstance(pos_val, bool):
        return None
    if isinstance(pos_val, int):
        return pos_val if pos_val >= 0 else None
    if isinstance(pos_val, str) and pos_val.strip().isdigit():
        return int(pos_val.strip())
    if raw:
        m = re.search(r"(?:練功排隊|排隊中?|目前順位|排隊順位)\s*第?\s*(\d+)\s*位", raw)
        if m:
            return int(m.group(1))
        if "排隊" in raw:
            m2 = re.search(r"第\s*(\d+)\s*位", raw)
            if m2:
                return int(m2.group(1))
    return None


def send_discord_embed(
    title: str,
    description: str,
    color: int = COLOR_INFO,
    fields: list[dict] | None = None,
    mention: bool = False,
    footer: str | None = None,
    webhook_url: str = "",
    mention_text: str = "",
    tz_offset_hours: float = 8.0,
    logger=None,
) -> tuple[bool, str]:
    url = (webhook_url or "").strip()
    embed: dict = {
        "title": title,
        "description": description,
        "color": color,
        "timestamp": now_local(tz_offset_hours).isoformat(),
    }
    if fields:
        embed["fields"] = fields
    if footer:
        embed["footer"] = {"text": footer}

    payload: dict = {
        "username": "SAO 排隊通知器",
        "embeds": [embed],
    }
    norm_mention = normalize_mention(mention_text)
    if mention and norm_mention:
        payload["content"] = norm_mention

    if not url:
        msg = f"[未設定 Webhook] {title}"
        if logger:
            logger(msg)
        else:
            safe_print(msg)
        return False, "尚未填寫 Discord Webhook 網址"

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot (https://localhost, 1.0)",
        },
        method="POST",
    )
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                if 200 <= resp.status < 300:
                    return True, "發送成功"
                return False, f"HTTP {resp.status}"
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt == 0:
                try:
                    err_data = json.loads(e.read().decode("utf-8", errors="ignore"))
                    retry_after = float(err_data.get("retry_after", 2))
                except Exception:
                    retry_after = 2.0
                time.sleep(min(retry_after, 10.0))
                continue
            detail = e.read().decode("utf-8", errors="ignore")[:300]
            err_msg = f"Discord 回應 HTTP {e.code}：{detail}"
            if logger:
                logger(f"[Discord 錯誤] {err_msg}")
            else:
                safe_print(f"[Discord Error] {err_msg}")
            return False, err_msg
        except Exception as e:
            err_msg = str(e)
            if logger:
                logger(f"[Discord 錯誤] {err_msg}")
            else:
                safe_print(f"[Discord Error] {err_msg}")
            return False, err_msg
    return False, "發送失敗"


class QueueTracker:
    def __init__(
        self,
        config: BotConfig | None = None,
        status_file: str | None = None,
        notifier=None,
        logger=None,
        on_change=None,
        on_alert=None,
    ):
        self.config = (config or BotConfig.from_env()).sanitized()
        self.status_file = status_file
        self.notifier = notifier
        self.logger = logger
        self.on_change = on_change
        self.on_alert = on_alert
        self.lock = threading.Lock()
        self.active_clients = 0
        self.mode = "idle"  # "idle" | "queuing" | "maintenance"
        self.started_at = now_local(self.config.tz_offset_hours).isoformat(timespec="seconds")
        self.first: dict | None = None
        self.latest: dict | None = None
        self.history: list[dict] = []
        self.last_seen_ts: float | None = None
        self.last_report_ts: float = 0.0
        self.last_reported_pos: int | None = None
        self.last_known_pos: int | None = None
        self.next_notify_pos: int | None = None
        self.low_alert_sent: bool = False
        self.stale_alert_sent: bool = False
        self.none_since: float | None = None
        self.maintenance_since: float | None = None
        self.recovery_since: float | None = None
        self.last_idle_event_id: str = ""
        self.last_idle_alert_ts: float = 0.0
        self.last_idle_alert_iso: str | None = None
        self.secret_realm: dict | None = None
        self.secret_realm_warned_expiry_ts: float | None = None
        self.secret_realm_entered_expiry_ts: float | None = None
        self.secret_realm_last_alert_iso: str | None = None
        self._save_state_locked()

    def _log(self, msg: str):
        ts = now_local(self.config.tz_offset_hours).strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        if self.logger:
            self.logger(line)
        else:
            safe_print(line)

    def _emit_change(self):
        if self.on_change:
            try:
                self.on_change(self.get_snapshot())
            except Exception:
                pass

    def update_config(self, new_config: BotConfig):
        clean = new_config.sanitized()
        with self.lock:
            old_warn_min = self.config.secret_realm_warn_minutes
            self.config = clean
            if self.mode == "queuing" and self.latest and self.latest.get("pos") is not None:
                cur_pos = self.latest["pos"]
                self.next_notify_pos = (
                    calc_next_notify_pos(cur_pos, clean.alert_threshold)
                    if clean.report_mode == "milestone"
                    else None
                )
            else:
                self.next_notify_pos = None
            if (
                self.secret_realm is not None
                and clean.secret_realm_warn_minutes != old_warn_min
                and self.secret_realm.get("remaining_sec", 0) > clean.secret_realm_warn_minutes * 60
            ):
                self.secret_realm_warned_expiry_ts = None
                self.secret_realm["warned"] = False
            self._save_state_locked()
        sr_desc = f"低於{clean.secret_realm_warn_minutes}分" if clean.secret_realm_alert_enabled else "關閉"
        self._log(
            f"設定已更新：模式={clean.report_mode}，門檻≤{clean.alert_threshold}，斷線逾時={clean.stale_timeout_sec}秒，秘境警告={sr_desc}"
        )
        self._emit_change()

    def _save_state_locked(self):
        if not self.status_file:
            return
        parent = os.path.dirname(self.status_file)
        if parent:
            os.makedirs(parent, exist_ok=True)
        snapshot = self._snapshot_locked()
        tmp = self.status_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.status_file)

    def _calc_metrics_locked(self, now_ts: float) -> dict:
        if not self.first or not self.latest or self.latest.get("pos") is None:
            return {
                "overall_rate_per_min": None,
                "recent_rate_per_min": None,
                "eta_seconds": None,
                "eta_clock": None,
            }

        cur_pos = self.latest["pos"]
        cur_ts = self.latest["ts"]
        first_pos = self.first["pos"]
        first_ts = self.first["ts"]

        overall_rate = None
        elapsed_total = cur_ts - first_ts
        if elapsed_total >= 15 and first_pos > cur_pos:
            overall_rate = (first_pos - cur_pos) / (elapsed_total / 60.0)

        recent_rate = None
        window_target = cur_ts - 300.0
        ref_point = None
        for pt in self.history:
            if pt.get("pos") is None:
                continue
            if pt["ts"] <= window_target:
                ref_point = pt
            else:
                if ref_point is None:
                    ref_point = pt
                break
        if ref_point is not None:
            dt = cur_ts - ref_point["ts"]
            dp = ref_point["pos"] - cur_pos
            if dt >= 30 and dp > 0:
                recent_rate = dp / (dt / 60.0)

        rate_for_eta = recent_rate if recent_rate is not None else overall_rate
        eta_seconds = None
        eta_clock = None
        if rate_for_eta and rate_for_eta > 0 and cur_pos > 0:
            eta_seconds = (cur_pos / rate_for_eta) * 60.0
            eta_clock = now_local(self.config.tz_offset_hours, now_ts + eta_seconds).strftime("%H:%M")

        return {
            "overall_rate_per_min": round(overall_rate, 2) if overall_rate is not None else None,
            "recent_rate_per_min": round(recent_rate, 2) if recent_rate is not None else None,
            "eta_seconds": round(eta_seconds) if eta_seconds is not None else None,
            "eta_clock": eta_clock,
        }

    def _snapshot_locked(self) -> dict:
        now_ts = time.time()
        metrics = self._calc_metrics_locked(now_ts)
        return {
            "started_at": self.started_at,
            "mode": self.mode,
            "report_mode": self.config.report_mode,
            "next_notify_pos": self.next_notify_pos,
            "active_clients": self.active_clients,
            "last_idle_alert_iso": self.last_idle_alert_iso,
            "secret_realm": dict(self.secret_realm) if self.secret_realm else None,
            "last_secret_realm_alert_iso": self.secret_realm_last_alert_iso,
            "first": self.first,
            "latest": self.latest,
            "metrics": metrics,
            "history": self.history,
        }

    def get_snapshot(self) -> dict:
        with self.lock:
            return self._snapshot_locked()

    def client_connected(self):
        with self.lock:
            self.active_clients += 1
            self._save_state_locked()
        self._emit_change()

    def client_disconnected(self):
        with self.lock:
            self.active_clients = max(0, self.active_clients - 1)
            self._save_state_locked()
        self._emit_change()

    def _build_progress_fields(
        self, cur_pos: int, delta_last: int | None, metrics: dict, raw: str, now_ts: float
    ) -> list[dict]:
        fields = [
            {"name": "目前順位", "value": f"**第 {cur_pos} 位**", "inline": True},
        ]
        if delta_last is not None:
            if delta_last > 0:
                delta_str = f"前進 **{delta_last}** 位"
            elif delta_last == 0:
                delta_str = "無變化（0 位）"
            else:
                delta_str = f"後退 {abs(delta_last)} 位"
            fields.append({"name": "較上次回報", "value": delta_str, "inline": True})

        rate = metrics["recent_rate_per_min"] or metrics["overall_rate_per_min"]
        if rate is not None:
            rate_label = "近 5 分均速" if metrics["recent_rate_per_min"] else "整體均速"
            fields.append({"name": rate_label, "value": f"約 **{rate:.1f}** 人/分", "inline": True})
        else:
            fields.append({"name": "推進速度", "value": "樣本累積中", "inline": True})

        if metrics["eta_seconds"] is not None:
            eta_text = f"約 **{format_duration(metrics['eta_seconds'])}**（預計 {metrics['eta_clock']}）"
        else:
            eta_text = "計算中"
        fields.append({"name": "預估剩餘時間", "value": eta_text, "inline": True})

        if self.first and self.first.get("pos") is not None:
            total_adv = self.first["pos"] - cur_pos
            elapsed = format_duration(now_ts - self.first["ts"])
            fields.append(
                {
                    "name": "本次累積進度",
                    "value": f"第 {self.first['pos']} → {cur_pos} 位（已前進 {total_adv} 位，耗時 {elapsed}）",
                    "inline": False,
                }
            )
        if self.config.report_mode == "milestone":
            next_text = f"第 **{self.next_notify_pos}** 位" if self.next_notify_pos is not None else "排隊完成時"
            fields.append({"name": "下次預計通知", "value": next_text, "inline": True})
        if raw:
            fields.append({"name": "頁面摘錄", "value": f"`{raw[:140]}`", "inline": False})
        return fields

    def record_update(self, data: dict, now_ts: float | None = None) -> dict:
        now_ts = time.time() if now_ts is None else now_ts
        cfg = self.config
        now_iso = now_local(cfg.tz_offset_hours, now_ts).isoformat(timespec="seconds")
        raw = str(data.get("raw", "") or "")[:500]
        title = str(data.get("title", "") or "")[:200]
        href = str(data.get("href", "") or "")[:300]
        idle_event_id = str(data.get("idle_event_id", "") or "").strip()[:120]
        idle_text = str(data.get("idle_text", "") or "").strip()[:200]
        is_maint = detect_maintenance(raw)
        pos = None if is_maint else parse_pos(data.get("pos"), raw)
        sr_info = None if is_maint else parse_secret_realm(data, raw)

        entry = {
            "ts": round(now_ts, 2),
            "iso": now_iso,
            "pos": pos,
            "raw": raw,
            "title": title,
            "href": href,
        }

        notifications: list[tuple] = []
        urgent_alerts: list[tuple[str, str]] = []
        pos_changed = False
        sr_log_msg: str | None = None

        with self.lock:
            cfg = self.config
            prev_pos = self.latest.get("pos") if self.latest else None
            pos_changed = prev_pos != pos
            self.last_seen_ts = now_ts
            self.latest = entry

            if is_maint:
                self.none_since = None
                self.recovery_since = None
                if self.mode != "maintenance":
                    was_queuing = self.mode == "queuing"
                    interrupted_pos = self.last_known_pos if was_queuing else None
                    self.mode = "maintenance"
                    self.maintenance_since = now_ts
                    self.stale_alert_sent = False
                    self.low_alert_sent = False
                    self.last_reported_pos = None
                    self.next_notify_pos = None
                    if was_queuing and interrupted_pos is not None:
                        desc = (
                            f"偵測到遊戲進入暫停／更新畫面，原本排隊已中斷（中斷前最後順位：第 **{interrupted_pos}** 位）。\n"
                            "待伺服器開機後會自動通知你！"
                        )
                    else:
                        desc = "偵測到遊戲進入暫停／更新畫面。\n待伺服器開機後會自動通知你！"
                    notifications.append(
                        (
                            "🛠️ 伺服器維護／更新中",
                            desc,
                            COLOR_MAINTENANCE,
                            [{"name": "最新頁面摘錄", "value": f"`{raw[:140] or '無'}`", "inline": False}],
                            True,
                            href or None,
                        )
                    )
            elif pos is not None:
                self.none_since = None
                self.recovery_since = None
                self.last_known_pos = pos
                if self.mode in ("idle", "maintenance"):
                    came_from_maint = self.mode == "maintenance"
                    maint_elapsed = (
                        format_duration(now_ts - self.maintenance_since)
                        if (came_from_maint and self.maintenance_since is not None)
                        else None
                    )
                    self.maintenance_since = None
                    self.mode = "queuing"
                    self.first = entry
                    self.history = [{"ts": entry["ts"], "iso": now_iso, "pos": pos}]
                    self.last_report_ts = now_ts
                    self.last_reported_pos = pos
                    self.stale_alert_sent = False
                    self.low_alert_sent = pos <= cfg.alert_threshold
                    self.next_notify_pos = (
                        calc_next_notify_pos(pos, cfg.alert_threshold)
                        if cfg.report_mode == "milestone"
                        else None
                    )

                    is_low = pos <= cfg.alert_threshold
                    if cfg.report_mode == "milestone":
                        rule_desc = (
                            f"已連線至 `{title or 'Snored Art Online'}`；"
                            "通知節點：百位整數（300/200/100）→ 50 → 每 10 位（40/30/20/10）。"
                        )
                        start_fields = [
                            {
                                "name": "下次預計通知",
                                "value": (
                                    f"第 **{self.next_notify_pos}** 位"
                                    if self.next_notify_pos is not None
                                    else "排隊完成時"
                                ),
                                "inline": True,
                            },
                            {"name": "頁面摘錄", "value": f"`{raw[:140] or '無'}`", "inline": False},
                        ]
                    else:
                        rule_desc = f"已連線至 `{title or 'Snored Art Online'}`，每 {cfg.report_interval_sec} 秒回報一次進度。"
                        start_fields = [{"name": "頁面摘錄", "value": f"`{raw[:140] or '無'}`", "inline": False}]

                    if came_from_maint:
                        maint_prefix = f"伺服器已重新開機（維護耗時約 **{maint_elapsed}**）。\n" if maint_elapsed else "伺服器已重新開機。\n"
                        notifications.append(
                            (
                                f"🟢 伺服器更新完成！目前排隊：第 {pos} 位",
                                maint_prefix + rule_desc,
                                COLOR_SUCCESS,
                                start_fields,
                                True,
                                href or None,
                            )
                        )
                    else:
                        notifications.append(
                            (
                                f"🔥 即將排到！目前第 {pos} 位" if is_low else f"🚀 開始監控練功排隊：第 {pos} 位",
                                rule_desc,
                                COLOR_ALERT if is_low else COLOR_START,
                                start_fields,
                                is_low,
                                href or None,
                            )
                        )
                else:
                    should_append = (
                        len(self.history) == 0
                        or self.history[-1].get("pos") != pos
                        or (now_ts - self.history[-1].get("ts", 0)) >= 55
                    )
                    if should_append:
                        self.history.append({"ts": entry["ts"], "iso": now_iso, "pos": pos})
                        if len(self.history) > 500:
                            self.history = self.history[-500:]

                    notified_this_tick = False

                    if self.stale_alert_sent:
                        self.stale_alert_sent = False
                        metrics = self._calc_metrics_locked(now_ts)
                        delta_last = (self.last_reported_pos - pos) if self.last_reported_pos is not None else None
                        self.last_report_ts = now_ts
                        self.last_reported_pos = pos
                        if cfg.report_mode == "milestone":
                            self.next_notify_pos = calc_next_notify_pos(pos, cfg.alert_threshold)
                        notified_this_tick = True
                        notifications.append(
                            (
                                f"✅ 監控連線已恢復：第 {pos} 位",
                                "已重新收到瀏覽器排隊更新。",
                                COLOR_SUCCESS,
                                self._build_progress_fields(pos, delta_last, metrics, raw, now_ts),
                                False,
                                href or None,
                            )
                        )

                    if not self.low_alert_sent and pos <= cfg.alert_threshold:
                        self.low_alert_sent = True
                        metrics = self._calc_metrics_locked(now_ts)
                        delta_last = (self.last_reported_pos - pos) if self.last_reported_pos is not None else None
                        self.last_report_ts = now_ts
                        self.last_reported_pos = pos
                        if cfg.report_mode == "milestone":
                            self.next_notify_pos = calc_next_notify_pos(pos, cfg.alert_threshold)
                        notified_this_tick = True
                        notifications.append(
                            (
                                f"🔥 即將排到！目前第 {pos} 位（≤ {cfg.alert_threshold}）",
                                "請準備切回遊戲分頁！",
                                COLOR_ALERT,
                                self._build_progress_fields(pos, delta_last, metrics, raw, now_ts),
                                True,
                                href or None,
                            )
                        )
                    elif (
                        not notified_this_tick
                        and cfg.report_mode == "milestone"
                        and self.next_notify_pos is not None
                        and pos <= self.next_notify_pos
                    ):
                        metrics = self._calc_metrics_locked(now_ts)
                        delta_last = (self.last_reported_pos - pos) if self.last_reported_pos is not None else None
                        self.last_report_ts = now_ts
                        self.last_reported_pos = pos
                        self.next_notify_pos = calc_next_notify_pos(pos, cfg.alert_threshold)
                        time_str = now_local(cfg.tz_offset_hours, now_ts).strftime("%H:%M")
                        notifications.append(
                            (
                                f"⏳ [{time_str}] 練功排隊：第 {pos} 位",
                                "已達里程碑進度通知",
                                COLOR_INFO,
                                self._build_progress_fields(pos, delta_last, metrics, raw, now_ts),
                                False,
                                href or None,
                            )
                        )
            else:
                if self.mode == "queuing":
                    if self.none_since is None:
                        self.none_since = now_ts
                    if now_ts - self.none_since >= cfg.finish_confirm_sec:
                        notifications.append(self._finish_queue_locked(now_ts, raw, href))
                elif self.mode == "maintenance":
                    if len(raw.strip()) >= 4:
                        if self.recovery_since is None:
                            self.recovery_since = now_ts
                        if now_ts - self.recovery_since >= cfg.finish_confirm_sec:
                            notifications.append(self._finish_maintenance_locked(now_ts, raw, href))

            if idle_event_id and idle_event_id != self.last_idle_event_id:
                self.last_idle_event_id = idle_event_id
                if cfg.idle_alert_enabled and (now_ts - self.last_idle_alert_ts) >= cfg.idle_alert_cooldown_sec:
                    self.last_idle_alert_ts = now_ts
                    self.last_idle_alert_iso = now_iso
                    cur_status = (
                        f"練功排隊 第 **{pos}** 位"
                        if pos is not None
                        else ("伺服器維護／更新中" if self.mode == "maintenance" else "目前未排隊（遊戲中）")
                    )
                    snippet_txt = idle_text or "離線太久，角色開始發呆..."
                    notifications.append(
                        (
                            "💤 角色發呆警告！3 分鐘內未操作將被踢出",
                            "偵測到遊戲出現發呆提示，請盡快切回遊戲分頁操作一下，避免 3 分鐘後被踢出！",
                            COLOR_DANGER,
                            [
                                {"name": "偵測訊息", "value": f"`{snippet_txt[:140]}`", "inline": False},
                                {"name": "目前狀態", "value": cur_status, "inline": True},
                            ],
                            True,
                            href or None,
                        )
                    )
                    urgent_alerts.append(
                        (
                            "角色發呆警告！",
                            f"偵測到「{snippet_txt[:60]}」，請快切回遊戲操作避免 3 分鐘後被踢！",
                        )
                    )

            if sr_info is not None:
                was_sr_active = self.secret_realm is not None
                rem_sec = sr_info["remaining_sec"]
                warn_sec = cfg.secret_realm_warn_minutes * 60
                expiry_ts = now_ts + rem_sec

                if self.secret_realm_warned_expiry_ts is not None and (
                    rem_sec > warn_sec + 15 or abs(expiry_ts - self.secret_realm_warned_expiry_ts) > 60
                ):
                    self.secret_realm_warned_expiry_ts = None

                already_warned = (
                    self.secret_realm_warned_expiry_ts is not None
                    and abs(expiry_ts - self.secret_realm_warned_expiry_ts) <= 60
                )
                self.secret_realm = {
                    **sr_info,
                    "updated_ts": round(now_ts, 2),
                    "warned": already_warned,
                }
                if not was_sr_active:
                    sr_log_msg = f"偵測到進入秘境：{sr_info['name']}（{sr_info['label']} {sr_info['timer_text']}）"

                if (
                    self.secret_realm_entered_expiry_ts is not None
                    and abs(expiry_ts - self.secret_realm_entered_expiry_ts) > 60
                ):
                    self.secret_realm_entered_expiry_ts = None
                already_notified_enter = (
                    self.secret_realm_entered_expiry_ts is not None
                    and abs(expiry_ts - self.secret_realm_entered_expiry_ts) <= 60
                )
                if cfg.secret_realm_enter_alert_enabled and not already_notified_enter:
                    self.secret_realm_entered_expiry_ts = expiry_ts
                    if rem_sec > warn_sec or not cfg.secret_realm_alert_enabled:
                        warn_text = (
                            f"低於 **{cfg.secret_realm_warn_minutes} 分鐘** 時會標記提醒你。"
                            if cfg.secret_realm_alert_enabled
                            else "倒數警告目前已關閉。"
                        )
                        notifications.append(
                            (
                                f"🟣 已進入秘境：{sr_info['name']}",
                                f"已偵測到秘境倒數 **{sr_info['label']} {sr_info['timer_text']}**，監控運作正常。\n{warn_text}",
                                COLOR_SECRET_REALM,
                                [
                                    {"name": "秘境地點", "value": sr_info["name"], "inline": True},
                                    {
                                        "name": "目前倒數",
                                        "value": f"{sr_info['label']} {sr_info['timer_text']}",
                                        "inline": True,
                                    },
                                    {
                                        "name": "倒數警告",
                                        "value": (
                                            f"低於 {cfg.secret_realm_warn_minutes} 分鐘"
                                            if cfg.secret_realm_alert_enabled
                                            else "已關閉"
                                        ),
                                        "inline": True,
                                    },
                                ],
                                False,
                                href or None,
                            )
                        )

                if cfg.secret_realm_alert_enabled and rem_sec <= warn_sec and not already_warned:
                    self.secret_realm_warned_expiry_ts = expiry_ts
                    self.secret_realm_last_alert_iso = now_iso
                    self.secret_realm["warned"] = True
                    if rem_sec == 0:
                        sr_title = f"🟣 秘境{sr_info['label']}時間已到！請立即注意 Debuff"
                        sr_desc = (
                            f"`{sr_info['name']}` 的 `{sr_info['label']}` 倒數已歸零，"
                            "請立即切回遊戲確認，避免持續吃到 Debuff！"
                        )
                    else:
                        sr_title = (
                            f"🟣 秘境{sr_info['label']}警告！剩餘 {sr_info['timer_text']}"
                            f"（低於 {cfg.secret_realm_warn_minutes} 分鐘）"
                        )
                        sr_desc = (
                            f"秘境倒數已低於設定的 **{cfg.secret_realm_warn_minutes} 分鐘** 警告區間，"
                            "時間到將會被套用 Debuff，請盡快處理或撤離！"
                        )
                    notifications.append(
                        (
                            sr_title,
                            sr_desc,
                            COLOR_SECRET_REALM,
                            [
                                {"name": "秘境地點", "value": sr_info["name"], "inline": True},
                                {
                                    "name": "剩餘倒數",
                                    "value": f"**{sr_info['label']} {sr_info['timer_text']}**",
                                    "inline": True,
                                },
                                {
                                    "name": "警告區間",
                                    "value": f"低於 {cfg.secret_realm_warn_minutes} 分鐘",
                                    "inline": True,
                                },
                            ],
                            True,
                            href or None,
                        )
                    )
                    urgent_alerts.append(
                        (
                            "秘境倒數警告！",
                            f"{sr_info['name']}｜{sr_info['label']} 剩餘 {sr_info['timer_text']}"
                            f"（低於 {cfg.secret_realm_warn_minutes} 分鐘），時間到會上 Debuff！",
                        )
                    )
            elif self.secret_realm is not None:
                self.secret_realm = None
                sr_log_msg = "已離開秘境畫面（秘境倒數結束）"

            self._save_state_locked()

        if pos_changed and pos is not None:
            self._log(f"順位更新：第 {pos} 位")
        if sr_log_msg:
            self._log(sr_log_msg)

        for args in notifications:
            self._dispatch_notification(*args)

        if self.on_alert:
            for alert_title, alert_msg in urgent_alerts:
                try:
                    self.on_alert(alert_title, alert_msg)
                except Exception:
                    pass

        self._emit_change()
        return {"ok": True, "mode": self.mode, "pos": pos, "ts": now_iso}

    def _finish_maintenance_locked(self, now_ts: float, raw: str, href: str) -> tuple:
        elapsed = (
            format_duration(now_ts - self.maintenance_since)
            if self.maintenance_since is not None
            else "未知"
        )
        self.mode = "idle"
        self.maintenance_since = None
        self.recovery_since = None
        self.last_known_pos = None
        return (
            "🟢 伺服器維護／更新已結束！",
            f"遊戲已離開暫停／更新畫面（耗時約 **{elapsed}**），請切回瀏覽器確認登入或重新排隊。",
            COLOR_SUCCESS,
            [{"name": "最新頁面摘錄", "value": f"`{raw[:140] or '無'}`", "inline": False}],
            True,
            href or None,
        )

    def _finish_queue_locked(self, now_ts: float, raw: str, href: str) -> tuple:
        first_pos = self.first.get("pos") if self.first else None
        elapsed = format_duration(now_ts - self.first["ts"]) if self.first else "未知"
        summary = (
            f"已偵測不到排隊順位（從第 **{first_pos}** 位開始，共耗時約 **{elapsed}**）。"
            if first_pos is not None
            else "已偵測不到排隊順位，請切回瀏覽器確認。"
        )
        self.mode = "idle"
        self.none_since = None
        self.stale_alert_sent = False
        self.low_alert_sent = False
        self.last_reported_pos = None
        self.last_known_pos = None
        self.next_notify_pos = None
        return (
            "🎉 排隊完成／已進入遊戲！",
            summary + "\n已自動暫停回報，下次再次排隊時會自動重啟。",
            COLOR_SUCCESS,
            [{"name": "最新頁面摘錄", "value": f"`{raw[:140] or '無'}`", "inline": False}],
            True,
            href or None,
        )

    def check_periodic(self, now_ts: float | None = None):
        now_ts = time.time() if now_ts is None else now_ts
        notifications: list[tuple] = []
        state_changed = False

        with self.lock:
            cfg = self.config
            if self.secret_realm is not None and (now_ts - self.secret_realm.get("updated_ts", now_ts)) >= 45:
                self.secret_realm = None
                self._save_state_locked()
                state_changed = True

            if self.mode == "maintenance":
                if self.recovery_since is not None and (now_ts - self.recovery_since) >= cfg.finish_confirm_sec:
                    raw = self.latest.get("raw", "") if self.latest else ""
                    href = self.latest.get("href", "") if self.latest else ""
                    notifications.append(self._finish_maintenance_locked(now_ts, raw, href))
                    self._save_state_locked()
            elif self.mode != "queuing":
                pass
            elif self.none_since is not None and (now_ts - self.none_since) >= cfg.finish_confirm_sec:
                raw = self.latest.get("raw", "") if self.latest else ""
                href = self.latest.get("href", "") if self.latest else ""
                notifications.append(self._finish_queue_locked(now_ts, raw, href))
                self._save_state_locked()
            elif (
                self.last_seen_ts is not None
                and (now_ts - self.last_seen_ts) >= cfg.stale_timeout_sec
                and not self.stale_alert_sent
            ):
                self.stale_alert_sent = True
                silent_for = format_duration(now_ts - self.last_seen_ts)
                last_pos = self.latest.get("pos") if self.latest else None
                last_iso = self.latest.get("iso") if self.latest else "未知"
                notifications.append(
                    (
                        "⚠️ 超過時限未收到排隊更新",
                        f"已超過 **{silent_for}** 未收到瀏覽器心跳，請檢查分頁是否關閉、當掉或網路斷線。",
                        COLOR_DANGER,
                        [
                            {"name": "最後回報順位", "value": f"第 {last_pos} 位" if last_pos is not None else "無", "inline": True},
                            {"name": "最後更新時間", "value": last_iso, "inline": True},
                        ],
                        True,
                        None,
                    )
                )
                self._save_state_locked()
            elif (
                cfg.report_mode == "interval"
                and not self.stale_alert_sent
                and self.none_since is None
                and self.latest is not None
                and self.latest.get("pos") is not None
                and (now_ts - self.last_report_ts) >= cfg.report_interval_sec
            ):
                cur_pos = self.latest["pos"]
                raw = self.latest.get("raw", "")
                href = self.latest.get("href", "")
                metrics = self._calc_metrics_locked(now_ts)
                delta_last = (self.last_reported_pos - cur_pos) if self.last_reported_pos is not None else None
                self.last_report_ts = now_ts
                self.last_reported_pos = cur_pos
                time_str = now_local(cfg.tz_offset_hours, now_ts).strftime("%H:%M")
                notifications.append(
                    (
                        f"⏳ [{time_str}] 練功排隊：第 {cur_pos} 位",
                        "定期排隊進度回報",
                        COLOR_ALERT if cur_pos <= cfg.alert_threshold else COLOR_INFO,
                        self._build_progress_fields(cur_pos, delta_last, metrics, raw, now_ts),
                        False,
                        href or None,
                    )
                )
                self._save_state_locked()

        for args in notifications:
            self._dispatch_notification(*args)
        if notifications or state_changed:
            self._emit_change()

    def _dispatch_notification(self, title, description, color, fields, mention, footer):
        self._log(f"推播通知：{title}")
        if self.notifier is not None:
            self.notifier(
                title=title,
                description=description,
                color=color,
                fields=fields,
                mention=mention,
                footer=footer,
            )
            return
        cfg = self.config
        send_discord_embed(
            title=title,
            description=description,
            color=color,
            fields=fields,
            mention=mention,
            footer=footer,
            webhook_url=cfg.discord_webhook_url,
            mention_text=cfg.discord_mention,
            tz_offset_hours=cfg.tz_offset_hours,
            logger=self._log,
        )


def send_test_notification(config: BotConfig, logger=None) -> tuple[bool, str]:
    cfg = config.sanitized()
    mode_desc = (
        "里程碑（百位整數 300/200/100 → 50 → 每10位 40/30/20/10）"
        if cfg.report_mode == "milestone"
        else f"定時（每 {cfg.report_interval_sec} 秒）"
    )
    sr_desc = (
        f"低於 {cfg.secret_realm_warn_minutes} 分鐘時通知"
        if cfg.secret_realm_alert_enabled
        else "已停用"
    )
    return send_discord_embed(
        title="🧪 SAO 排隊通知器測試訊息",
        description="如果你在 Discord 看到這則訊息，代表 Webhook 設定成功！",
        color=COLOR_SUCCESS,
        fields=[
            {"name": "通知模式", "value": mode_desc, "inline": False},
            {"name": "即將排到門檻", "value": f"第 {cfg.alert_threshold} 位以下", "inline": True},
            {"name": "秘境倒數警告", "value": sr_desc, "inline": True},
            {
                "name": "進入秘境通知",
                "value": "已啟用" if cfg.secret_realm_enter_alert_enabled else "已停用",
                "inline": True,
            },
        ],
        mention=bool(cfg.discord_mention),
        webhook_url=cfg.discord_webhook_url,
        mention_text=cfg.discord_mention,
        tz_offset_hours=cfg.tz_offset_hours,
        logger=logger,
    )


def recv_exact(conn: socket.socket, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def ws_send(conn: socket.socket, opcode: int, payload: bytes):
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    conn.sendall(bytes(header) + payload)


def send_http_json(conn: socket.socket, status_code: int, status_text: str, data: dict):
    body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    resp = (
        f"HTTP/1.1 {status_code} {status_text}\r\n"
        "Content-Type: application/json; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Access-Control-Allow-Origin: *\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii") + body
    conn.sendall(resp)


class QueueBotServer:
    def __init__(
        self,
        config: BotConfig,
        status_file: str | None = None,
        notifier=None,
        logger=None,
        on_change=None,
        on_alert=None,
        on_focus=None,
    ):
        self.config = config.sanitized()
        self.on_focus = on_focus
        self.tracker = QueueTracker(
            config=self.config,
            status_file=status_file,
            notifier=notifier,
            logger=logger,
            on_change=on_change,
            on_alert=on_alert,
        )
        self._stop_event = threading.Event()
        self._srv: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._reporter_thread: threading.Thread | None = None
        self._clients_lock = threading.Lock()
        self._client_sockets: set[socket.socket] = set()
        self.running = False

    def update_config(self, new_config: BotConfig):
        self.config = new_config.sanitized()
        self.tracker.update_config(self.config)

    def start(self):
        if self.running:
            return
        self._stop_event.clear()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind((self.config.host, self.config.port))
            srv.listen(32)
            srv.settimeout(1.0)
        except Exception:
            srv.close()
            raise

        self._srv = srv
        self.running = True
        self._reporter_thread = threading.Thread(target=self._reporter_loop, daemon=True)
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._reporter_thread.start()
        self._accept_thread.start()

        webhook_mode = (
            "Discord Webhook 已設定"
            if self.config.discord_webhook_url
            else "尚未設定 Discord Webhook（僅顯示即時狀態）"
        )
        self.tracker._log(f"監聽啟動：ws://{self.config.host}:{self.config.port}｜{webhook_mode}")

    def stop(self):
        if not self.running:
            return
        self._stop_event.set()
        self.running = False
        if self._srv:
            try:
                self._srv.close()
            except Exception:
                pass
            self._srv = None
        with self._clients_lock:
            sockets = list(self._client_sockets)
        for c in sockets:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                c.close()
            except Exception:
                pass
        if self._accept_thread:
            self._accept_thread.join(timeout=2.0)
        if self._reporter_thread:
            self._reporter_thread.join(timeout=2.0)
        self.tracker._log("監聽已停止")

    def _reporter_loop(self):
        while not self._stop_event.wait(2.0):
            try:
                self.tracker.check_periodic()
            except Exception as e:
                self.tracker._log(f"[排程錯誤] {e}")

    def _accept_loop(self):
        while not self._stop_event.is_set() and self._srv is not None:
            try:
                conn, addr = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn, addr), daemon=True).start()

    def _handle_client(self, conn: socket.socket, addr):
        is_ws = False
        with self._clients_lock:
            self._client_sockets.add(conn)
        try:
            conn.settimeout(30)
            req = b""
            while b"\r\n\r\n" not in req and len(req) < 16384:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                req += chunk

            header_text = req.split(b"\r\n\r\n", 1)[0].decode("iso-8859-1", errors="ignore")
            lines = header_text.split("\r\n")
            request_line = lines[0] if lines else ""
            parts = request_line.split(" ")
            path = parts[1].split("?", 1)[0] if len(parts) >= 2 else "/"

            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            ws_key = headers.get("sec-websocket-key")
            if not ws_key:
                if path == "/health":
                    send_http_json(conn, 200, "OK", {"ok": True, "mode": self.tracker.mode})
                elif path == "/status":
                    send_http_json(conn, 200, "OK", self.tracker.get_snapshot())
                elif path == "/focus":
                    if self.on_focus:
                        try:
                            self.on_focus()
                        except Exception:
                            pass
                    send_http_json(conn, 200, "OK", {"ok": True, "focused": True})
                else:
                    send_http_json(
                        conn,
                        200,
                        "OK",
                        {"ok": True, "ws": True, "endpoints": ["/health", "/status", "/focus"]},
                    )
                return

            accept = base64.b64encode(hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()).decode("ascii")
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n"
                "\r\n"
            ).encode("ascii")
            conn.sendall(resp)
            conn.settimeout(None)
            is_ws = True
            self.tracker.client_connected()
            self.tracker._log(f"瀏覽器已連線（{addr[0]}:{addr[1]}）")

            frag_buf = bytearray()
            while not self._stop_event.is_set():
                b2 = recv_exact(conn, 2)
                if not b2:
                    break
                fin = (b2[0] & 0x80) != 0
                opcode = b2[0] & 0x0F
                masked = (b2[1] & 0x80) != 0
                length = b2[1] & 0x7F

                if length == 126:
                    ext = recv_exact(conn, 2)
                    if not ext:
                        break
                    length = struct.unpack("!H", ext)[0]
                elif length == 127:
                    ext = recv_exact(conn, 8)
                    if not ext:
                        break
                    length = struct.unpack("!Q", ext)[0]

                if length > 1024 * 1024:
                    break

                mask_key = recv_exact(conn, 4) if masked else None
                if masked and not mask_key:
                    break

                payload = recv_exact(conn, length) if length > 0 else b""
                if payload is None:
                    break
                if masked and length > 0:
                    payload = bytes(payload[i] ^ mask_key[i & 3] for i in range(length))

                if opcode == 0x8:
                    try:
                        ws_send(conn, 0x8, b"")
                    except Exception:
                        pass
                    break
                elif opcode == 0x9:
                    ws_send(conn, 0xA, payload)
                    continue
                elif opcode == 0xA:
                    continue
                elif opcode in (0x0, 0x1):
                    frag_buf.extend(payload)
                    if fin:
                        msg_text = frag_buf.decode("utf-8", errors="replace")
                        frag_buf.clear()
                        try:
                            data = json.loads(msg_text)
                            ack = self.tracker.record_update(data if isinstance(data, dict) else {"raw": msg_text})
                        except Exception:
                            ack = self.tracker.record_update({"raw": msg_text})
                        ws_send(conn, 0x1, json.dumps(ack, ensure_ascii=False).encode("utf-8"))
        except Exception:
            pass
        finally:
            with self._clients_lock:
                self._client_sockets.discard(conn)
            if is_ws:
                self.tracker.client_disconnected()
                self.tracker._log(f"瀏覽器已斷線（{addr[0]}:{addr[1]}）")
            try:
                conn.close()
            except Exception:
                pass


def main():
    parser = argparse.ArgumentParser(description="SAO 練功排隊 Discord 通知器（無介面伺服端）")
    parser.add_argument("--test-discord", action="store_true", help="發送一則測試通知到 Discord Webhook 後結束")
    args = parser.parse_args()

    cfg = BotConfig.from_env()
    if args.test_discord:
        ok, msg = send_test_notification(cfg)
        if not ok:
            safe_print(f"測試失敗：{msg}", stream=sys.stderr)
            sys.exit(1)
        safe_print("測試通知發送成功！")
        sys.exit(0)

    data_dir = os.getenv("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
    status_file = os.path.join(data_dir, "queue_status.json")
    server = QueueBotServer(config=cfg, status_file=status_file)

    stop_sig = threading.Event()

    def _handle_sig(_signum, _frame):
        stop_sig.set()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    server.start()
    try:
        while not stop_sig.wait(0.5):
            pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
