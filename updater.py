import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

APP_VERSION = "v1.6.0"
GITHUB_REPO = "liangzhongyi-code/sao-queue-notifier"
GITHUB_LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
EXPECTED_ASSET_NAME = "SAOQueueNotifier.exe"

PYINSTALLER_ENV_PREFIXES = ("_PYI_", "_MEIPASS")
PYINSTALLER_ENV_KEYS = {
    "TCL_LIBRARY",
    "TK_LIBRARY",
    "TIX_LIBRARY",
    "PYTHONHOME",
    "PYTHONPATH",
}


def parse_version(tag: str) -> tuple[int, ...]:
    cleaned = (tag or "").strip().lstrip("vV")
    nums = re.findall(r"\d+", cleaned)
    if not nums:
        return (0,)
    return tuple(int(n) for n in nums)


def is_newer_version(latest_tag: str, current_tag: str = APP_VERSION) -> bool:
    latest = parse_version(latest_tag)
    current = parse_version(current_tag)
    max_len = max(len(latest), len(current))
    latest_padded = latest + (0,) * (max_len - len(latest))
    current_padded = current + (0,) * (max_len - len(current))
    return latest_padded > current_padded


def check_latest_release(current_version: str = APP_VERSION, timeout: int = 8) -> dict:
    req = urllib.request.Request(
        GITHUB_LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"sao-queue-notifier/{current_version}",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"無法連線至 GitHub Releases（HTTP {e.code}）") from e
    except Exception as e:
        raise RuntimeError(f"檢查更新失敗：{e}") from e

    latest_tag = str(data.get("tag_name") or "").strip()
    release_url = str(data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases").strip()
    release_notes = str(data.get("body") or "").strip()
    assets = data.get("assets") or []

    download_url = ""
    asset_size = 0
    for asset in assets:
        name = str(asset.get("name") or "")
        if name.lower() == EXPECTED_ASSET_NAME.lower():
            download_url = str(asset.get("browser_download_url") or "")
            asset_size = int(asset.get("size") or 0)
            break
    if not download_url:
        for asset in assets:
            name = str(asset.get("name") or "")
            if name.lower().endswith(".exe"):
                download_url = str(asset.get("browser_download_url") or "")
                asset_size = int(asset.get("size") or 0)
                break

    return {
        "has_update": bool(latest_tag) and is_newer_version(latest_tag, current_version),
        "current_version": current_version,
        "latest_version": latest_tag or current_version,
        "download_url": download_url,
        "asset_size": asset_size,
        "release_url": release_url,
        "release_notes": release_notes[:800],
    }


def verify_exe_file(file_path: str, expected_size: int = 0) -> None:
    if not os.path.exists(file_path):
        raise RuntimeError("下載的檔案不存在")
    actual_size = os.path.getsize(file_path)
    if actual_size < 1024 * 100:
        raise RuntimeError(f"下載檔案異常過小（{actual_size} bytes）")
    if expected_size > 0 and actual_size != expected_size:
        raise RuntimeError(f"下載檔案大小不符（預期 {expected_size}，實際 {actual_size} bytes）")
    with open(file_path, "rb") as f:
        header = f.read(2)
    if header != b"MZ":
        raise RuntimeError("下載的檔案不是有效的 Windows 執行檔")


def download_update_exe(
    download_url: str,
    dest_path: str,
    expected_size: int = 0,
    on_progress=None,
    timeout: int = 30,
) -> str:
    if not download_url:
        raise RuntimeError("找不到新版本的 .exe 下載連結")

    req = urllib.request.Request(
        download_url,
        headers={"User-Agent": f"sao-queue-notifier/{APP_VERSION}"},
        method="GET",
    )
    parent = os.path.dirname(dest_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    downloaded = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length") or expected_size or 0)
            with open(dest_path, "wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if on_progress:
                        on_progress(downloaded, total)
        verify_exe_file(dest_path, expected_size=expected_size)
    except Exception:
        try:
            if os.path.exists(dest_path):
                os.remove(dest_path)
        except Exception:
            pass
        raise

    return dest_path


def clean_restart_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """
    移除 PyInstaller 單檔執行環境注入的暫存路徑變數與 PATH 中的 _MEI 目錄，
    避免重啟新版本 .exe 時載入到舊行程的暫存目錄而失敗。
    """
    src = os.environ if base_env is None else base_env
    cleaned: dict[str, str] = {}
    for k, v in src.items():
        if k in PYINSTALLER_ENV_KEYS:
            continue
        if any(k.startswith(prefix) for prefix in PYINSTALLER_ENV_PREFIXES):
            continue
        if k.upper() == "PATH" and isinstance(v, str):
            parts = [p for p in v.split(os.pathsep) if "_MEI" not in p]
            cleaned[k] = os.pathsep.join(parts)
            continue
        cleaned[k] = v
    return cleaned


def _ps_single_quote(text: str) -> str:
    return text.replace("'", "''")


def build_windows_updater_script(
    pid: int,
    current_exe: str,
    new_exe: str,
    launch_after: bool = True,
    parent_pid: int = 0,
    log_path: str | None = None,
) -> str:
    """
    產生無黑窗、免依賴 find/tasklist 的 PowerShell 自動替換與重啟腳本：
    - 等待子行程與 PyInstaller bootloader 父行程結束
    - 替換後稍候釋放檔案鎖，再以重試與 explorer.exe 備援啟動新版
    - 寫入診斷紀錄至 log_path
    """
    cur_q = _ps_single_quote(current_exe)
    new_q = _ps_single_quote(new_exe)
    exe_stem_q = _ps_single_quote(os.path.splitext(os.path.basename(current_exe))[0])
    log_q = _ps_single_quote(log_path) if log_path else ""

    launch_block = (
        "if (Test-Path -LiteralPath $target) {\r\n"
        "    Start-Sleep -Milliseconds 800\r\n"
        "    $workDir = Split-Path -Parent $target\r\n"
        "    $started = $false\r\n"
        "    for ($j = 0; $j -lt 6; $j++) {\r\n"
        "        try {\r\n"
        "            $p = Start-Process -FilePath $target -WorkingDirectory $workDir -WindowStyle Normal -PassThru -ErrorAction Stop\r\n"
        "            Write-Log \"Start-Process try #$j pid=$($p.Id)\"\r\n"
        "            Start-Sleep -Milliseconds 1200\r\n"
        "            $alive = $false\r\n"
        "            try { $alive = ($p -ne $null) -and (-not $p.HasExited) } catch {}\r\n"
        "            if (-not $alive) {\r\n"
        "                $others = @(Get-Process -Name $exeStem -ErrorAction SilentlyContinue)\r\n"
        "                if ($others.Count -gt 0) { $alive = $true }\r\n"
        "            }\r\n"
        "            if ($alive) {\r\n"
        "                $started = $true\r\n"
        "                Write-Log 'Launch verified alive'\r\n"
        "                break\r\n"
        "            }\r\n"
        "            Write-Log \"Launched process exited early (try #$j)\"\r\n"
        "        } catch {\r\n"
        "            Write-Log \"Start-Process error (try #$j): $($_.Exception.Message)\"\r\n"
        "        }\r\n"
        "        Start-Sleep -Milliseconds 1000\r\n"
        "    }\r\n"
        "    if (-not $started) {\r\n"
        "        try {\r\n"
        "            Write-Log 'Fallback to explorer.exe launch'\r\n"
        "            Start-Process -FilePath 'explorer.exe' -ArgumentList ('\"' + $target + '\"') -ErrorAction Stop\r\n"
        "        } catch {\r\n"
        "            Write-Log \"explorer.exe fallback error: $($_.Exception.Message)\"\r\n"
        "        }\r\n"
        "    }\r\n"
        "} else {\r\n"
        "    Write-Log 'Target exe missing after move'\r\n"
        "}\r\n"
        if launch_after
        else ""
    )

    return (
        "$ErrorActionPreference = 'SilentlyContinue'\r\n"
        f"$pidToWait = {int(pid)}\r\n"
        f"$parentPid = {int(parent_pid)}\r\n"
        f"$target = '{cur_q}'\r\n"
        f"$source = '{new_q}'\r\n"
        f"$exeStem = '{exe_stem_q}'\r\n"
        f"$logPath = '{log_q}'\r\n"
        "function Write-Log([string]$msg) {\r\n"
        "    if (-not $logPath) { return }\r\n"
        "    try {\r\n"
        "        $dir = Split-Path -Parent $logPath\r\n"
        "        if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }\r\n"
        "        $ts = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')\r\n"
        "        Add-Content -LiteralPath $logPath -Value \"[$ts] $msg\" -Encoding UTF8\r\n"
        "    } catch {}\r\n"
        "}\r\n"
        "if ($logPath -and (Test-Path -LiteralPath $logPath)) { Remove-Item -LiteralPath $logPath -Force -ErrorAction SilentlyContinue }\r\n"
        "Write-Log \"Updater started: pid=$pidToWait parent=$parentPid target=$target\"\r\n"
        "foreach ($wp in @($pidToWait, $parentPid)) {\r\n"
        "    if ($wp -le 0) { continue }\r\n"
        "    try {\r\n"
        "        $proc = Get-Process -Id $wp -ErrorAction Stop\r\n"
        "        if ($wp -eq $parentPid -and $proc.ProcessName -ne $exeStem) { continue }\r\n"
        "        Write-Log \"Waiting for pid=$wp ($($proc.ProcessName))\"\r\n"
        "        $proc.WaitForExit(15000) | Out-Null\r\n"
        "    } catch {}\r\n"
        "}\r\n"
        "$moved = $false\r\n"
        "for ($i = 0; $i -lt 40; $i++) {\r\n"
        "    Start-Sleep -Milliseconds 500\r\n"
        "    if (-not (Test-Path -LiteralPath $source)) { $moved = $true; break }\r\n"
        "    try {\r\n"
        "        Move-Item -LiteralPath $source -Destination $target -Force -ErrorAction Stop\r\n"
        "        $moved = $true\r\n"
        "        Write-Log \"Move-Item succeeded on attempt #${i}\"\r\n"
        "        break\r\n"
        "    } catch {\r\n"
        "        if ($i -eq 0 -or $i -eq 10 -or $i -eq 39) { Write-Log \"Move-Item wait #${i}: $($_.Exception.Message)\" }\r\n"
        "    }\r\n"
        "}\r\n"
        "if (-not $moved) { Write-Log 'Move-Item failed after retries' }\r\n"
        f"{launch_block}"
        "Write-Log 'Updater finished'\r\n"
        "Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue\r\n"
    )


def launch_windows_self_update(new_exe_path: str, current_exe_path: str | None = None) -> None:
    if not sys.platform.startswith("win"):
        raise RuntimeError("自動覆蓋重啟僅支援 Windows 系統")

    target_exe = os.path.abspath(current_exe_path or sys.executable)
    source_exe = os.path.abspath(new_exe_path)
    log_path = os.path.join(os.path.dirname(target_exe), "data", "last_update.log")
    script_content = build_windows_updater_script(
        os.getpid(),
        target_exe,
        source_exe,
        launch_after=True,
        parent_pid=os.getppid(),
        log_path=log_path,
    )

    fd, ps1_path = tempfile.mkstemp(prefix="sao_queue_updater_", suffix=".ps1")
    try:
        # 使用 utf-8-sig（帶 BOM）確保 Windows PowerShell 5.1 正確解析中文路徑
        with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
            f.write(script_content)
    except Exception:
        try:
            os.remove(ps1_path)
        except Exception:
            pass
        raise

    # CREATE_NO_WINDOW + CREATE_NEW_PROCESS_GROUP（不可用 DETACHED_PROCESS，否則會彈出黑窗）
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            ps1_path,
        ],
        cwd=os.path.dirname(target_exe),
        env=clean_restart_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
        close_fds=True,
    )
