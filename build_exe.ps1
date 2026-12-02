$ErrorActionPreference = "Stop"

Set-Location $PSScriptRoot

Write-Host "正在安裝 GUI 與打包相依套件..."
python -m pip install --user -r requirements-gui.txt pyinstaller

Write-Host "開始打包 SAOQueueNotifier.exe..."
python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "SAOQueueNotifier" `
    --icon "assets\app.ico" `
    --hidden-import pystray._win32 `
    --add-data "assets\app.ico;assets" `
    --add-data "assets\logo.png;assets" `
    --add-data "tampermonkey\sao-queue-reporter.user.js;tampermonkey" `
    gui.py

Write-Host "打包完成：$(Join-Path $PSScriptRoot 'dist\SAOQueueNotifier.exe')"
