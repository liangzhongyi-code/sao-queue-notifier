import os
import re
import sys
import urllib.request

AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "SAOQueueNotifier"
MUTEX_NAME = "Local\\SAOQueueNotifierSingleInstanceMutex"


def validate_mention_input(raw: str) -> tuple[str, str]:
    """
    即時驗證 Discord 提醒對象格式：
    回傳 (level, hint_text)，level 為 "empty" | "ok" | "warn"
    """
    val = (raw or "").strip()
    if not val:
        return ("empty", "選填：貼 18 位純數字 Discord ID（自動轉 <@ID> 響鈴）或 @here")
    if re.fullmatch(r"\d{15,22}", val):
        return ("ok", f"格式正確：儲存時將自動轉成 <@{val}>，可正常觸發 Discord 響鈴")
    if re.fullmatch(r"<@!?\d{15,22}>|<@&\d{15,22}>", val) or val in ("@here", "@everyone"):
        return ("ok", "格式正確：可正常觸發 Discord 紅點與響鈴通知")
    return (
        "warn",
        "目前為純文字，Discord 不會跳紅點響鈴；請改填 18 位純數字使用者 ID（開啟開發者模式複製）或 @here",
    )


def apply_dark_titlebar(root) -> bool:
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes

        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        if not hwnd:
            hwnd = root.winfo_id()
        dark = ctypes.c_int(1)
        # Win10 20H1+ / Win11 (attr 20) 與舊版 Win10 (attr 19)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(dark), ctypes.sizeof(dark))
        # Win11 視窗圓角偏好 (DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2)
        corner = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
        return True
    except Exception:
        return False


class SingleInstanceGuard:
    """
    透過 Win32 Named Mutex 防止使用者重複雙開程式。
    """

    def __init__(self, name: str = MUTEX_NAME):
        self.name = name
        self._handle = None

    def acquire(self) -> bool:
        if not sys.platform.startswith("win"):
            return True
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.CreateMutexW(None, False, self.name)
            if not handle:
                return True
            last_err = ctypes.get_last_error()
            if last_err == 183:  # ERROR_ALREADY_EXISTS
                kernel32.CloseHandle(handle)
                return False
            self._handle = handle
            return True
        except Exception:
            return True

    def release(self):
        if self._handle and sys.platform.startswith("win"):
            try:
                import ctypes

                ctypes.windll.kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


def notify_existing_instance_focus(port: int, timeout: float = 1.5) -> bool:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{int(port)}/focus", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def get_autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}" --minimized'
    gui_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gui.py")
    py_exe = sys.executable
    if py_exe.lower().endswith("python.exe"):
        pyw = py_exe[:-10] + "pythonw.exe"
        if os.path.exists(pyw):
            py_exe = pyw
    return f'"{py_exe}" "{gui_script}" --minimized'


def is_autostart_enabled() -> bool:
    if not sys.platform.startswith("win"):
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            return bool(val)
    except Exception:
        return False


def set_autostart(enabled: bool) -> tuple[bool, str]:
    if not sys.platform.startswith("win"):
        return False, "開機自動啟動僅支援 Windows 系統"
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                cmd = get_autostart_command()
                winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, cmd)
                return True, "已啟用開機自動啟動（開機後自動縮在右下角系統匣）"
            try:
                winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
            except FileNotFoundError:
                pass
            return True, "已取消開機自動啟動"
    except Exception as e:
        return False, f"寫入啟動設定失敗：{e}"
