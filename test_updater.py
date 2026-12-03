import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import updater
import win_utils


class FakeResponse:
    def __init__(self, body: bytes, headers: dict | None = None):
        self._buf = io.BytesIO(body)
        self.headers = headers or {}

    def read(self, n: int = -1):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class TestUpdater(unittest.TestCase):
    def test_version_comparison(self):
        self.assertEqual(updater.parse_version("v1.2.0"), (1, 2, 0))
        self.assertTrue(updater.is_newer_version("v1.2.0", "v1.1.1"))
        self.assertTrue(updater.is_newer_version("v1.10.0", "v1.2.9"))
        self.assertTrue(updater.is_newer_version("v2.0", "v1.9.9"))
        self.assertFalse(updater.is_newer_version("v1.2.0", "v1.2.0"))
        self.assertFalse(updater.is_newer_version("v1.1.9", "v1.2.0"))

    def test_check_latest_release(self):
        payload = json.dumps(
            {
                "tag_name": "v1.3.0",
                "html_url": "https://github.com/liangzhongyi-code/sao-queue-notifier/releases/tag/v1.3.0",
                "body": "新增功能",
                "assets": [
                    {
                        "name": "SAOQueueNotifier.exe",
                        "size": 12345678,
                        "browser_download_url": "https://example.com/SAOQueueNotifier.exe",
                    }
                ],
            }
        ).encode("utf-8")

        with patch("urllib.request.urlopen", return_value=FakeResponse(payload)):
            info = updater.check_latest_release(current_version="v1.2.0")

        self.assertTrue(info["has_update"])
        self.assertEqual(info["latest_version"], "v1.3.0")
        self.assertEqual(info["download_url"], "https://example.com/SAOQueueNotifier.exe")
        self.assertEqual(info["asset_size"], 12345678)

    def test_verify_exe_and_download(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            good_path = os.path.join(tmpdir, "good.exe")
            good_bytes = b"MZ" + b"\x00" * 150_000
            progress_calls = []

            with patch(
                "urllib.request.urlopen",
                return_value=FakeResponse(good_bytes, {"Content-Length": str(len(good_bytes))}),
            ):
                updater.download_update_exe(
                    "https://example.com/app.exe",
                    good_path,
                    expected_size=len(good_bytes),
                    on_progress=lambda d, t: progress_calls.append((d, t)),
                )
            self.assertTrue(os.path.exists(good_path))
            self.assertTrue(len(progress_calls) >= 1)

            bad_path = os.path.join(tmpdir, "bad.exe")
            bad_bytes = b"<html>error</html>" + b" " * 150_000
            with patch(
                "urllib.request.urlopen",
                return_value=FakeResponse(bad_bytes, {"Content-Length": str(len(bad_bytes))}),
            ):
                with self.assertRaises(RuntimeError):
                    updater.download_update_exe("https://example.com/bad.exe", bad_path, expected_size=len(bad_bytes))
            self.assertFalse(os.path.exists(bad_path))

    def test_clean_restart_env_and_script(self):
        env = {
            "PATH": "C:\\Windows",
            "TCL_LIBRARY": "C:\\temp\\_MEI123\\tcl",
            "TK_LIBRARY": "C:\\temp\\_MEI123\\tk",
            "_MEIPASS2": "C:\\temp\\_MEI123",
            "_PYI_ARCHIVE_FILE": "app.exe",
            "USERPROFILE": "C:\\Users\\demo",
        }
        cleaned = updater.clean_restart_env(env)
        self.assertIn("PATH", cleaned)
        self.assertIn("USERPROFILE", cleaned)
        self.assertNotIn("TCL_LIBRARY", cleaned)
        self.assertNotIn("TK_LIBRARY", cleaned)
        self.assertNotIn("_MEIPASS2", cleaned)
        self.assertNotIn("_PYI_ARCHIVE_FILE", cleaned)

        path_cleaned = updater.clean_restart_env(
            {"Path": os.pathsep.join([r"C:\Windows", r"C:\Temp\_MEI9999", r"C:\Tools"])}
        )
        self.assertNotIn("_MEI", path_cleaned["Path"])
        self.assertIn(r"C:\Tools", path_cleaned["Path"])

        script = updater.build_windows_updater_script(
            4321,
            r"C:\Users\測試\SAOQueueNotifier.exe",
            r"C:\Users\測試\SAOQueueNotifier.exe.new",
            parent_pid=1234,
            log_path=r"C:\Users\測試\data\last_update.log",
        )
        self.assertIn("$pidToWait = 4321", script)
        self.assertIn("$parentPid = 1234", script)
        self.assertIn("Move-Item -LiteralPath $source -Destination $target -Force", script)
        self.assertIn("Start-Process -FilePath $target", script)
        self.assertIn("explorer.exe", script)
        self.assertIn("Write-Log", script)
        self.assertNotIn("find /I", script)

        if sys.platform.startswith("win"):
            with tempfile.TemporaryDirectory(prefix="sao_測試_") as tmpdir:
                target = os.path.join(tmpdir, "SAOQueueNotifier.exe")
                source = os.path.join(tmpdir, "SAOQueueNotifier.exe.new")
                ps1 = os.path.join(tmpdir, "run_update.ps1")
                log_file = os.path.join(tmpdir, "data", "last_update.log")
                with open(target, "wb") as f:
                    f.write(b"OLD")
                with open(source, "wb") as f:
                    f.write(b"NEW_VERSION_DATA")
                # 使用不存在的 PID 模擬剛退出的程式，實跑 PowerShell 替換與自刪
                ps_content = updater.build_windows_updater_script(
                    999999, target, source, launch_after=False, parent_pid=999998, log_path=log_file
                )
                with open(ps1, "w", encoding="utf-8-sig") as f:
                    f.write(ps_content)
                res = subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-NonInteractive",
                        "-WindowStyle",
                        "Hidden",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        ps1,
                    ],
                    capture_output=True,
                    timeout=15,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.assertEqual(res.returncode, 0)
                with open(target, "rb") as f:
                    self.assertEqual(f.read(), b"NEW_VERSION_DATA")
                self.assertFalse(os.path.exists(source))
                self.assertFalse(os.path.exists(ps1))
                self.assertTrue(os.path.exists(log_file))
                with open(log_file, "r", encoding="utf-8-sig") as f:
                    self.assertIn("Move-Item succeeded", f.read())

    def test_mention_validation_and_single_instance(self):
        self.assertEqual(win_utils.validate_mention_input("")[0], "empty")
        self.assertEqual(win_utils.validate_mention_input("123456789012345678")[0], "ok")
        self.assertEqual(win_utils.validate_mention_input("<@123456789012345678>")[0], "ok")
        self.assertEqual(win_utils.validate_mention_input("@here")[0], "ok")
        self.assertEqual(win_utils.validate_mention_input("dorncy")[0], "warn")
        self.assertEqual(win_utils.validate_mention_input("@dorncy")[0], "warn")

        g1 = win_utils.SingleInstanceGuard("Local\\SAOQueueNotifierUnitTestMutex")
        g2 = win_utils.SingleInstanceGuard("Local\\SAOQueueNotifierUnitTestMutex")
        self.assertTrue(g1.acquire())
        try:
            self.assertFalse(g2.acquire())
        finally:
            g1.release()
        self.assertTrue(g2.acquire())
        g2.release()


if __name__ == "__main__":
    unittest.main()
