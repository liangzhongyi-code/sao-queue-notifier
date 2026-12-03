# SAO 練功排隊通知器（`sao-queue-notifier`）

監控 `Snored Art Online`（`https://dev-sao.potato-proxy.com/`）練功排隊進度，並在重要節點自動推播到你的 Discord 頻道。

提供兩種使用方式：
- **Windows 桌面圖形介面版（推薦）**：單一 `.exe` 執行檔，免裝 Docker、免裝 Python，打開輸入 Discord Webhook 網址即可使用。
- **Docker 版（進階）**：適合常駐於 Docker Desktop 或本機容器環境。

## 通知規則

- **進度里程碑通知（預設）**：
  - 順位超過 100 位：往下取百位整數通知（`300 → 200 → 100`）。
  - 順位 51 至 100 位：到達第 `50` 位通知一次。
  - 順位 11 至 50 位：每前進 10 位通知一次（`40 → 30 → 20 → 10`）。
  - 亦可於介面或 `.env` 切換為依秒數定時通知（`REPORT_MODE=interval`）。
- **即將排到緊急提醒**：到達第 `10` 位（可自訂）以下時立即通知並標記提醒對象。
- **排隊完成通知**：連續 `8` 秒偵測不到排隊數字（且非維護畫面）時，發送完成通知並自動暫停回報；下次再排隊時自動恢復。
- **伺服器維護／更新通知**：偵測到「世界暫停中／維護中／更新中」等畫面時，發送維護更新通知而不誤判為排隊完成；伺服器恢復開機後自動通知。
- **角色發呆防踢警告**：即時偵測頁面新出現的「離線太久，角色開始發呆...」系統提示與「我還在」確認彈窗（忽略歷史舊紀錄），立即發送高優先 Discord 警告與 Windows 系統匣氣泡通知，避免 3 分鐘後被踢出。
- **秘境倒數警告**：自動偵測紫色框秘境畫面的右上倒數計時（如 `瘴氣 19:54`，每層 20 分鐘）。進入秘境時可發送一則確認通知（不標記提醒，可關閉）；剩餘時間低於設定區間（預設 `5` 分鐘，可在控制台「秘境通知」分頁或 `.env` 調整為 `1` 至 `19` 分鐘）時，發送標記警告與系統匣通知，提醒時間到前撤離避免被套用 Debuff。
- **控制台分頁**：主頁只放 Discord 設定與測試發送；排隊通知、秘境通知、防呆與系統設定各自分頁。
- **斷線逾時警告**：排隊期間超過 `180` 秒未收到瀏覽器更新時發送警告，恢復連線時通知。

---

## 方法一：Windows 圖形介面版（推薦，免 Docker）

### 1. 下載並啟動程式

1. 前往本專案的 [Releases](https://github.com/liangzhongyi-code/sao-queue-notifier/releases) 下載 **`SAOQueueNotifier.exe`**（或在本機執行 `.\build_exe.ps1` 自行打包）。
2. 雙擊開啟 `SAOQueueNotifier.exe`。
3. 填入你的 **Discord Webhook 網址**，以及選填的 **提醒對象**（直接貼 18 位 Discord 使用者數字 ID 會自動轉為 `<@ID>` 觸發響鈴，或填 `@here`）。
4. 點擊 **「測試 Discord 通知」** 確認頻道有收到測試卡片，再點 **「儲存並套用」**（設定會存在同目錄的 `config.json`，下次開啟自動載入）。
5. **背景常駐、開機啟動與防雙開**：點擊視窗右上角 **「縮到右下角」** 或直接按 **`X`** 關閉視窗，程式會自動縮到 Windows 右下角系統匣繼續監控；可勾選 **「開機自動啟動」** 讓開機後自動常駐於右下角待命。若已在背景執行，重複雙擊 `.exe` 會自動喚醒既有視窗而不衝突。
6. **內建自動檢查與一鍵更新**：啟動時自動比對 GitHub Releases 最新版本（亦可隨時點右上角 **「檢查更新」**），有新版時直接點 **「一鍵更新並重啟」** 即可自動下載、驗證、覆蓋並重啟，完整保留 `config.json` 設定。

### 2. 安裝瀏覽器油猴腳本（只需做一次）

1. 先於 Chrome / Edge 安裝 [Tampermonkey](https://www.tampermonkey.net/) 擴充功能。
2. 點擊下方連結即可一鍵安裝（或在程式內點擊 **「一鍵安裝油猴腳本」**）：
   - 👉 [點此一鍵安裝 `sao-queue-reporter.user.js`](https://raw.githubusercontent.com/liangzhongyi-code/sao-queue-notifier/main/tampermonkey/sao-queue-reporter.user.js)
3. 打開或重新整理 `https://dev-sao.potato-proxy.com/`，程式右上角顯示 **「● 瀏覽器已連線」** 即完成。

---

## 方法二：Docker 版（進階）

1. 複製 `.env.example` 並改名為 `.env`，填入 `DISCORD_WEBHOOK_URL`（與選填的 `DISCORD_MENTION`）。
2. 啟動容器：

```powershell
docker compose up -d --build
```

3. 測試 Discord 通知：

```powershell
docker compose exec sao-queue-notifier python /app/bot.py --test-discord
```

4. 同樣安裝上述 Tampermonkey 腳本即可自動連線。

### 本機狀態端點

- 健康檢查：`http://127.0.0.1:18765/health`
- 即時狀態 JSON：`http://127.0.0.1:18765/status`

---

## 如何取得 Discord Webhook 與使用者 ID

### 取得 Discord Webhook 網址

1. 建議在 Discord 左側按 **`+`** 建立一個只有你自己的私人伺服器，並開一個文字頻道（例如 `#sao排隊`）。
2. 點擊頻道右側的 **編輯頻道（齒輪）** → **整合（Integrations）** → **Webhook** → **新 Webhook**。
3. 點擊 **複製 Webhook 網址**。

### 取得 18 位 Discord 使用者 ID（讓提醒真正響鈴）

1. 打開 Discord **使用者設定（左下角齒輪）** → **進階** → 開啟 **開發者模式**。
2. 對自己的頭像點右鍵 → **複製使用者 ID**。
3. 將該串純數字貼入「提醒對象」欄位（程式會自動轉成 `<@你的ID>`）。

---

## 自行打包 Windows `.exe` 或自動發佈 Release

- **本機打包**：於專案目錄執行 `.\build_exe.ps1`，產出位於 `dist\SAOQueueNotifier.exe`。
- **GitHub Actions 自動發佈**：推送 `v` 開頭的標籤（例如 `git tag v1.0.0 && git push origin v1.0.0`），GitHub Actions 會自動編譯 `SAOQueueNotifier.exe` 並上架至 Releases。

## 安全提醒

`.env`、`config.json` 與 `data/` 已列入 `.gitignore`，請勿將包含個人 Discord Webhook 的設定檔公開上傳。
