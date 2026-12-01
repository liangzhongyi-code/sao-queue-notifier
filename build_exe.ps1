$ErrorActionPreference = "Stop"

Set-Location $PSScriptRoot

python -m PyInstaller --version *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "正在安裝 PyInstaller..."
    python -m pip install --user pyinstaller
}

Write-Host "開始打包 SAOQueueNotifier.exe..."
python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "SAOQueueNotifier" `
    --add-data "tampermonkey\sao-queue-reporter.user.js;tampermonkey" `
    gui.py

Write-Host "打包完成：$(Join-Path $PSScriptRoot 'dist\SAOQueueNotifier.exe')"
