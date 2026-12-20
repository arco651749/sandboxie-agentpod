---
name: agentpod
description: 多 Agent 零干擾 Windows GUI 虛擬工作區平台（AgentPod）。為每個 AI Agent 分配獨立的 Sandboxie 沙盒、虛擬顯示器 Tile、背景虛擬滑鼠/鍵盤/剪貼簿與共享工作目錄，同時支援人類透過 Sidecar 即時監控、接管操作與截圖標記協作。
---

# AgentPod Skill — 多 Agent 零干擾 Windows GUI 工作區操作指南

`AgentPod` 讓多個 AI Agent 在背景同時操作各自的 Windows 64-bit GUI 應用程式（Chrome、VS Code、Firefox、Blender、FreeCAD、KiCad、LabVIEW 等），完全不搶奪實體滑鼠、鍵盤焦點、剪貼簿或工作列；同時人類可隨時在 Antigravity **AgentPod Sidecar** 透過 60 FPS DXGI GPU 串流檢視即時畫面、點擊接管單一 Pod，或凍結畫面畫上標記後送回給 Agent 討論。

## 1. 標準工作流程（Lifecycle）

1. **建立工作區**：呼叫 `pod_create(pod_id="my_task")`（預設 `mode="pod"` 隔離沙盒；可選 `box`、`slot`；若無可用虛擬螢幕會自動透過免管理員 IOCTL 掛載並對角線排版）。回傳內含 `pod_id`、`mode`、`box_name`、`work_dir`（主機共享資料夾，例如 `D:\AgentPod_Work\AgentPod_1`）、`sandbox_root` 與 `slot` 座標。
   - **Host Mode（非沙盒本機模式）**：僅在需要安裝本機軟體、修改系統設定、或操作無法在沙盒內執行的程式（如 MSIX / 硬體工具）時，才顯式呼叫 `pod_create(pod_id="host", mode="host", monitor="virtual" | "primary")`（全機限單例，絕不自動從沙盒降級；使用 `monitor="virtual"` 時會自動佔用獨立虛擬 Tile，可與 Pod Mode 同時並行；偵測到人類移動實體滑鼠時會自動鎖定 `PAUSED_BY_HUMAN`）。
2. **啟動應用程式**：
   - Chrome：`pod_launch_chrome(pod_id, url="https://example.com", import_host_profile=False)`
   - Firefox：`pod_launch_firefox(pod_id, url="https://example.com", import_host_profile=False)`（若需帶入主機書籤與登入態，**必須經使用者明確同意**再設 `import_host_profile=True`）
   - 其他任意 64-bit Windows 程式：`pod_launch(pod_id, exe=..., args=[...], wait_window_sec=...)`
3. **感知畫面與控制項**：
   - 優先呼叫 `pod_uia_snapshot(pod_id)` 取得可互動元素的 `@1`, `@2`, ... 參考標籤與正規化 `(u, v)` 座標；搭配 `pod_uia_act(pod_id, ref="@3")` 點擊或 `pod_uia_fill(pod_id, ref="@5", text="...")` 直接填入文字。
   - 需要看畫面（或操作 3D 視口 / 無 UIA 節點的畫布）時，呼叫 `pod_screenshot(pod_id)`（預設原生 `1920×1080 Q92 JPEG`，亦支援 `format="PNG"` 無損截圖）；並用正規化座標 `u, v ∈ [0.0, 1.0]` 呼叫 `pod_click`、`pod_drag`、`pod_wheel`。
4. **文字輸入與快捷鍵**：
   - 中日韓文、長字串或 URL **一律優先使用** `pod_paste(pod_id, text)`（寫入該 Pod 專屬隔離剪貼簿並送出 `Ctrl+V`，完全不影響實體剪貼簿與其他 Pod）。
   - 組合鍵與特殊鍵使用 `pod_hotkey(pod_id, combo="ctrl+l")`、`combo="ctrl+shift+p"`、`combo="enter"`；純 ASCII 短鍵入可用 `pod_type(pod_id, text)`。
5. **取得產出檔案**：
   - **最佳實踐（零複製）**：在應用程式存檔或匯出時，直接將檔案存到 `pod_create` 回傳的 `work_dir`（如 `D:\AgentPod_Work\AgentPod_1\output.png`）。只要已套用 `OpenFilePath`，檔案會直接穿透到主機磁碟，Agent 可直接讀取。
   - **從沙盒內部撈取**：若程式把檔案存到 `Downloads`、`Desktop` 或其他沙盒路徑，呼叫 `pod_files(pod_id)` 列出 `work_dir` 與沙盒內所有檔案（同時回傳 `virtual_path` 與 `host_path`），再呼叫 `pod_export(pod_id, sandbox_path=..., host_dest=...)` 安全複製到允許的主機匯出目錄（預設 `D:\AgentPod_Work` 或 `%TEMP%`，或以 `AGENTPOD_EXPORT_ROOT` 擴充）。
6. **清理回收**：任務完成並確認檔案已取回後，呼叫 `pod_destroy(pod_id)` 終止沙盒行程並釋放 Tile 與共享記憶體（預設 `clean_files=False` 會保留沙盒內的瀏覽器登入 Profile）。

## 2. MCP 工具一覽（23 Tools）

| 分類 | 工具名稱 | 主要參數與用途 |
|------|----------|----------------|
| **Pod 生命週期** | `pod_create` | `pod_id?`, `mode?` (`pod`/`host`), `monitor?` (`primary`/`virtual`), `box?`, `slot?` — 建立新 Pod 或顯式開啟單例 Host Mode |
| | `pod_list` | 列出所有運作中的 Pod、視窗與 `human_locked` 狀態 |
| | `pod_destroy` | `pod_id`, `clean_files?` — 終止行程並釋放沙盒與 Tile |
| **程式啟動與視窗** | `pod_launch` | `pod_id`, `exe`, `args?`, `wait_window_sec?` — 啟動任意 64-bit Windows 程式 |
| | `pod_launch_chrome` | `pod_id`, `url?`, `profile?`, `import_host_profile?`, `host_profile?` — 啟動隔離 Chrome（自動關閉崩潰氣泡、開啟 UIA） |
| | `pod_launch_firefox` | `pod_id`, `url?`, `profile?`, `import_host_profile?`, `host_profile?` — 啟動隔離 Firefox（支援匯入主機書籤、套件與登入態） |
| | `pod_windows` | `pod_id` — 列出該 Pod 內所有可見視窗與 HWND |
| | `pod_focus` | `pod_id`, `hwnd` — 切換該 Pod 內部的虛擬前景視窗（不搶實體焦點） |
| **視覺與 UIA 感知** | `pod_screenshot` | `pod_id`, `max_width?` (`1920`), `format?` (`JPEG`/`PNG`), `quality?` (`92`), `annotate_uia?` (`False`), `hwnd?` — 擷取高畫質截圖（開啟 `annotate_uia=True` 可疊畫 Set-of-Mark `@1..@N` 編號框） |
| | `pod_uia_snapshot` | `pod_id`, `filter?`, `max_nodes?`, `include_text?`, `hwnd?` — 原生 C++ `CUIAutomation8` + `CacheRequest` 跨沙盒穿透掃描 UIA 並產生 `@1`, `@2` 標籤與狀態 |
| | `pod_uia_diff` | `pod_id`, `filter?`, `max_nodes?`, `hwnd?` — Visual Memory 差異比對：僅回報新彈窗 `#32770`、增刪 `@Ref` 與狀態變化 |
| | `pod_uia_act` | `pod_id`, `ref`, `mode?` (`auto`/`invoke`/`toggle`/`expand`/`collapse`/`select`/`click`), `button?`, `double?` — 雙軌語意觸發（優先原生 Pattern，失敗自動降級虛擬點擊） |
| | `pod_uia_fill` | `pod_id`, `ref`, `text`, `submit?` — 雙軌填入（優先 0ms `ValuePattern::SetValue`，失敗降級虛擬點擊＋隔離剪貼簿貼上） |
| **背景虛擬輸入** | `pod_click` | `pod_id`, `u`, `v`, `button?`, `double?`, `hwnd?` — 正規化座標背景點擊 |
| | `pod_drag` | `pod_id`, `u1`, `v1`, `u2`, `v2`, `button?`, `steps?`, `duration?` — 背景拖曳（支援 3D 中鍵旋轉） |
| | `pod_wheel` | `pod_id`, `u?`, `v?`, `delta?`, `hwnd?` — 背景滾輪捲動（負值向下） |
| | `pod_type` | `pod_id`, `text`, `hwnd?` — 透過 `WM_CHAR`（含 UTF-16 Emoji 代理對）送出字元輸入 |
| | `pod_paste` | `pod_id`, `text`, `hwnd?` — 寫入該 Pod 隔離剪貼簿並送出 `Ctrl+V` |
| | `pod_hotkey` | `pod_id`, `combo`, `hwnd?` — 送出虛擬組合鍵（如 `'ctrl+l'`、`'ctrl+shift+p'`、`'enter'`） |
| **隔離剪貼簿** | `pod_clipboard_get` | `pod_id` — 讀取該 Pod 隔離剪貼簿文字 |
| | `pod_clipboard_set` | `pod_id`, `text` — 寫入該 Pod 隔離剪貼簿文字 |
| **檔案取回與路徑** | `pod_files` | `pod_id`, `ext?`, `include_cache?` — 列出 `work_dir` 與沙盒內所有檔案與主機路徑 |
| | `pod_export` | `pod_id`, `sandbox_path`, `host_dest` — 安全匯出沙盒內檔案至授權主機匯出目錄（含防 NTFS Junction 檢核） |

> **安全規範**：未經使用者明確同意，**不得**擅自開啟 `import_host_profile=True`（會將主機瀏覽器的書籤、擴充套件與 Cookie 複製進沙盒）。

## 3. 人機協作與 `PAUSED_BY_HUMAN` 處理規範

AgentPod Sidecar 採用**顯式雙模式**設計：
- **預設為「👁 觀看中（純觀看模式）」**：使用者的滑鼠經過或誤點畫面都不會傳進沙盒，也不會打斷正在工作的 AI。
- **使用者點擊右上角「`✋ 接管`」切換為「`🔒 接管中`（`human_locked=true`）」時**：
  - 系統只會鎖定**該單一 Pod**（其他 Pod 的 Agent 繼續全速執行，完全不受影響），同時開放使用者的滑鼠、鍵盤、中文輸入法與下方快捷輸入列。
  - 若你在被人類接管的 Pod 上呼叫任何輸入類工具，Daemon 會回傳 HTTP `423 Locked` 與 `{"ok": false, "code": "PAUSED_BY_HUMAN", "error": "..."}`，MCP 工具會以 `isError: true` 回報 `[PAUSED_BY_HUMAN] ...`。
  - **正確應對方式**：
    1. **絕對不要**連續重試或搶奪人類操作權。
    2. 立即暫停該 Pod 的動作，告知使用者該 Pod 正由人類接管，等待使用者操作完畢解除鎖定（再點一下「`🔒 接管中`」），或透過 Sidecar `Ask AI`（可附帶向量標註截圖）傳回指示。
    3. 唯讀工具（`pod_list`、`pod_windows`、`pod_screenshot`、`pod_uia_snapshot`、`pod_uia_diff`、`pod_clipboard_get`、`pod_files`）在人類接管期間仍可正常呼叫。

## 4. 常見 64-bit 軟體實戰操作備忘（已驗證框架矩陣）

| 應用程式 | 框架 | 啟動參數與實戰要點 |
|----------|------|--------------------|
| **Google Chrome** | Chromium | 使用 `pod_launch_chrome(pod_id, url=...)`。網址列導覽：`pod_hotkey(pod_id, "ctrl+l")` → `pod_paste(pod_id, url)` → `pod_hotkey(pod_id, "enter")`。表單優先用 `pod_uia_snapshot` + `pod_uia_fill` / `pod_uia_act`。首次匯入主機 Profile 時，Google 帳號因 App-Bound Encryption 需於沙盒內 Verify 一次，之後會自動保留（`preserved_existing`）。 |
| **Mozilla Firefox** | Gecko | 使用 `pod_launch_firefox(pod_id, url=...)`。匯入主機 Profile 時自動解析 `profiles.ini` 並跳過數 GB `storage` 快取，書籤、套件與登入態可直接免 Verify 保留。**已知限制**：`AgentPod -> Firefox` 貼上 (`pod_paste`) 100% 正常；`Firefox -> AgentPod` 的 `Ctrl+C` 走 COM `ole32!OleSetClipboard`，抓取網頁內容請改用 UIA 或下載存檔。 |
| **VS Code** | Electron | 使用 `pod_launch(pod_id, exe="C:\\Users\\<User>\\AppData\\Local\\Programs\\Microsoft VS Code\\Code.exe", args=["--no-sandbox", "--disable-gpu-sandbox", "--new-window", "<work_dir>"])`（請傳完整路徑，且**必須**帶 `--no-sandbox --disable-gpu-sandbox`）。命令面板用 `"ctrl+shift+p"`，支援完整 `Ctrl+A` / `Ctrl+C` 讀回 `pod_clipboard_get`。 |
| **Blender 5.2** | OpenGL / Ghost | `exe="C:\\Program Files\\Blender Foundation\\Blender 5.2\\blender.exe"`。完整支援 GPU 硬體加速渲染。3D 視口旋轉用 `pod_drag(..., button="middle")`，縮放用 `pod_wheel`。搭配 `blender` MCP 的 `look` 工具時，需在 `mcp_config.json` 將 `blender.env.TEMP`/`TMP` 指向已放行穿透的目錄（如 `D:\AgentPod_Work\AgentPod_1`），避免截圖寫入沙盒 `%TEMP%` 導致主機讀取失敗。 |
| **FreeCAD 1.1** | Qt6 / Coin3D | `exe="C:\\Program Files\\FreeCAD 1.1\\bin\\freecad.exe"`。主視窗與彈窗自動限位在 Pod Tile 內；輸出檔（`.FCStd` / `.step` / `.stl`）請直接寫入 `work_dir`。 |
| **KiCad 10.0** | wxWidgets | `exe="C:\\Program Files\\KiCad\\10.0\\bin\\kicad.exe"`。UIA 控制項樹清晰，輸出 Gerber/PDF/BOM 建議直接指向 `work_dir`。 |
| **LabVIEW 2022 (64-bit)** | NI Win32 | `exe="C:\\Program Files\\National Instruments\\LabVIEW 2022\\LabVIEW.exe"`, `wait_window_sec=12`。`ctrl+n` 會開啟 `Front Panel` 與 `Block Diagram` 雙視窗且皆限位在同一個 Pod Tile 內；切換雙視窗可用 `pod_focus` 或 `"ctrl+e"`。 |

## 5. 認證、連線與排錯

- **Localhost Token 安全認證**：AgentPod Daemon (`127.0.0.1:48380`) 與 60 FPS DXGI WebSocket (`127.0.0.1:48381`) 預設啟用高熵 Bearer Token 認證（自動儲存於 `%LOCALAPPDATA%\AgentPod\daemon_48380.token`，僅限目前使用者可讀），MCP Server、CLI 與 Sidecar 會自動讀取並附帶憑證。
- **跨螢幕 DPI 與工作列避讓**：Daemon 預設啟用 `Per-Monitor V2` DPI 感知，並以 Windows `rcWork` 計算 Tile 區域（自動避開副螢幕工作列），支援混用不同縮放倍率（如主螢幕 175% + 虛擬螢幕 100%）。
- **原生 Windows 檔案對話框（`#32770`）**：系統會透過 `SbieApi_QueryProcess` 自動納入沙盒內的開檔／存檔視窗，支援 Z-Order 子控制項點擊（網址列、`Open`、`Cancel`、`File name`）與 `Edit` 編輯框快捷鍵（`Ctrl+A/C/V/X/Z`）。
- **系統驗證限制**：Windows Hello / Passkey 與 UAC 彈窗屬於沙盒外權限邊界，無法在沙盒內直接觸發，登入網站時請改用密碼／手機驗證或沿用已登入的沙盒 Profile。
- **全 64-bit 環境**：AgentPod 專為 64-bit Windows 應用程式設計。
- **沙盒檔案穿透**：若寫入 `work_dir` (`D:\AgentPod_Work\<Box>`) 的檔案未立即出現在主機，請提醒使用者以系統管理員執行一次 `deploy_sbiedll.ps1 -PodCount 8`。
- **主機端 MCP 與沙盒暫存檔穿透（如 `blender` MCP `look`）**：主機端 MCP Server 若以 `tempfile.gettempdir()`（`%TEMP%`）產生暫存路徑交給沙盒內程式寫入，Sandboxie 會把檔案攔截在沙盒內導致主機報 `No such file or directory`。解法是在 `mcp_config.json` 為該 MCP 設定 `"env": { "TEMP": "<OpenFilePath目錄>", "TMP": "<OpenFilePath目錄>" }`（單 Pod 可設 `D:\AgentPod_Work\AgentPod_1`；多 Pod 並行可於 `Sandboxie.ini` 統一放行一個共用暫存目錄如 `OpenFilePath=D:\AgentPod_Work\_mcp_temp\*`）。
