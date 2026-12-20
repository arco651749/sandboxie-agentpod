# AgentPod — Zero-Interference Multi-Agent Windows GUI Workspace
# AgentPod — 零干擾多 Agent Windows GUI 虛擬工作區平台

<p align="center">
  <img src="./.github/images/agentpod/hero.jpg" alt="AgentPod — Zero-Interference Multi-Agent Windows GUI Workspaces" width="100%" />
</p>

> **Fork Notice / 分支說明**: Built on top of [Sandboxie-Plus](https://github.com/sandboxie-plus/Sandboxie). See [README.md](./README.md) for upstream Sandboxie documentation.  
> 本專案基於 [Sandboxie-Plus](https://github.com/sandboxie-plus/Sandboxie) 開發，原版 Sandboxie 說明請見 [README.md](./README.md)。

**English**: **AgentPod** gives each AI agent an isolated Windows GUI workspace (**1 Sandboxie Box + 1 Virtual Monitor Tile + isolated virtual mouse, keyboard, and clipboard**), letting multiple agents operate real Windows desktop apps and browsers in parallel with **zero host cursor/focus theft** while humans monitor, take over, or annotate screenshots live in a Sidecar UI.

**繁體中文**：**AgentPod** 為每個 AI Agent 分配獨立的 Windows GUI 隔離工作區（**1 個 Sandboxie 沙盒 + 1 個虛擬顯示器 Tile + 獨立虛擬滑鼠 / 鍵盤 / 剪貼簿**），讓多個 Agent 可以同時操作真實的 Windows 桌面軟體與瀏覽器，**完全不搶佔本機滑鼠游標與視窗焦點**，並支援人類透過 Sidecar 即時監控、接管與截圖標記協作。

## Live Screenshots / 實機運行截圖（8 款隔離軟體實測）

| **Chrome + Native C++ UIA Set-of-Mark (`@1..@120`)**<br>隔離瀏覽器 + 原生無障礙標記 | **Firefox (Sandboxed Virtual Tile)**<br>隔離 Firefox 瀏覽器 |
| :---: | :---: |
| ![AgentPod Chrome UIA Set-of-Mark](./.github/images/agentpod/demo-chrome-uia-som.jpg) | ![AgentPod Firefox](./.github/images/agentpod/demo-firefox.jpg) |
| **Blender 5.2 LTS (`[#]` Sandboxed 3D)**<br>沙盒隔離 3D 建模（StagBeetle） | **FreeCAD 1.1.4 (`AgentPod 1` 3D CAD)**<br>沙盒隔離機械組件（ISO15552 氣壓缸） |
| ![AgentPod Sandboxed Blender 3D](./.github/images/agentpod/demo-blender-sandbox.jpg) | ![AgentPod FreeCAD](./.github/images/agentpod/demo-freecad.jpg) |
| **KiCad 10.0 (EDA / Schematic & PCB)**<br>沙盒隔離電路設計軟體 | **LabVIEW 2022 x64 (Front Panel & Block Diagram)**<br>沙盒隔離儀控開發環境 |
| ![AgentPod KiCad](./.github/images/agentpod/demo-kicad.jpg) | ![AgentPod LabVIEW](./.github/images/agentpod/demo-labview.jpg) |
| **WPS Office (Mixed-DPI + Layered Overlay Hit-Test)**<br>沙盒隔離 WPS Office（混合 DPI 與浮層點擊） | **Microsoft Word (Office 16)**<br>沙盒隔離 Microsoft Word |
| ![AgentPod WPS Office](./.github/images/agentpod/demo-wps.jpg) | ![AgentPod Microsoft Word](./.github/images/agentpod/demo-word.jpg) |

---

## Architecture (4 Layers) / 系統架構（4 層設計）

```mermaid
flowchart TD
    L4["Layer 4: Antigravity Sidecar UI & MCP Server (23 Tools)"]
    L3["Layer 3: Python Control Plane (HTTP/WS + Native C++ CUIAutomation8)"]
    L2["Layer 2: Virtual Display Pool (usbmmidd_v2) + Native C++ DXGI Capture (~5 ms)"]
    L1["Layer 1: Sandboxie SbieDll.dll ABI v2 (Split SHM _Cfg RO / _State RW / _ClipMtx)"]

    L4 <-->|"Bearer Auth HTTP + WS"| L3
    L3 -->|"DXGI Desktop Duplication"| L2
    L3 <-->|"Local\\SbieAgentPod_<Box>_*"| L1
    L1 -->|"Confines windows, cursor, focus, clipboard"| L2
```

---

## Prerequisites / 系統與前置需求

| Requirement / 項目 | Details / 說明 |
| :--- | :--- |
| **OS / 作業系統** | Windows 10 / 11 (64-bit) |
| **Sandboxie-Plus** | Installed at `C:\Program Files\Sandboxie-Plus` with `SbieSvc` running (tested with **v1.19.1**+)<br>請先安裝原版 Sandboxie-Plus 至預設路徑並確認 `SbieSvc` 服務執行中（建議 **v1.19.1** 以上） |
| **Virtual Display Driver / 虛擬螢幕驅動** | [Amyuni `usbmmidd_v2`](https://www.amyuni.com/downloads/usbmmidd_v2.zip) (or any Windows Indirect Display Driver providing ≥ 1 secondary monitor)<br>需安裝虛擬顯示器驅動（預設支援 `usbmmidd_v2`） |
| **Python** | 64-bit Python 3.10+ (`python.exe` available in `PATH`)<br>需 64 位元 Python 3.10 以上 |
| **Build Toolchain (Source Only) / 編譯工具（僅從原始碼編譯需要）** | Visual Studio 2022 or VS 2022 Build Tools (C++ Desktop workload + Windows SDK).<br>*Not required if you download a pre-built GitHub Release.*（直接下載 Release 預編譯版則**不需要**） |

---

## Installation Guide / 安裝教學

### Option A: Install from GitHub Release (No Build Required — Recommended)
### 方式 A：從 GitHub Release 直接安裝（免編譯，推薦）

#### Step 1: Install Prerequisites / 第 1 步：安裝前置軟體
1. **Install Sandboxie-Plus (64-bit Standard Installer) / 安裝 64 位元 Sandboxie-Plus（標準安裝版）**  
   - Download **`Sandboxie-Plus-x64-v1.19.x.exe`** from [Sandboxie-Plus Releases](https://github.com/sandboxie-plus/Sandboxie/releases). *(Do **not** choose Classic, ARM64, or Portable mode — AgentPod requires the signed kernel driver `SbieDrv.sys` and the `SbieSvc` Windows service.)*  
     請從 [Sandboxie-Plus Releases](https://github.com/sandboxie-plus/Sandboxie/releases) 下載 **`Sandboxie-Plus-x64-v1.19.x.exe`**（**請選標準安裝，不要選 Classic 或 Portable 版**，因 AgentPod 需使用官方簽章核心驅動 `SbieDrv.sys` 與 `SbieSvc` 系統服務）。
   - Install to the default path `C:\Program Files\Sandboxie-Plus` and finish the first-run wizard so `SbieSvc` is running and `C:\Windows\Sandboxie.ini` exists.  
     安裝至預設目錄 `C:\Program Files\Sandboxie-Plus` 並完成初次啟動精靈，確認 `SbieSvc` 已啟動且 `C:\Windows\Sandboxie.ini` 已建立。
2. **Install Amyuni `usbmmidd_v2` Virtual Display Driver (One-Time Setup) / 安裝 `usbmmidd_v2` 虛擬螢幕驅動（只需執行一次）**  
   - Download [`usbmmidd_v2.zip`](https://www.amyuni.com/downloads/usbmmidd_v2.zip) and extract it to a folder (e.g. `C:\usbmmidd_v2`).  
     下載並解壓 [`usbmmidd_v2.zip`](https://www.amyuni.com/downloads/usbmmidd_v2.zip)（例如解壓至 `C:\usbmmidd_v2`）。
   - Open an **Administrator PowerShell**, `cd` into that folder, and install the driver:  
     以**系統管理員身分**開啟 PowerShell 進入解壓目錄，執行一次安裝指令：
     ```powershell
     cd C:\usbmmidd_v2
     .\deviceinstaller64.exe install usbmmidd.inf usbmmidd
     ```
   - **Verify / 驗證安裝成功**：Open **Device Manager → Display adapters** and confirm **`USB Mobile Monitor Virtual Display`** is listed. *(You do not need to run `deviceinstaller64` again afterward — AgentPod mounts/unmounts virtual screens automatically. If your system defaults to `1920x1080` instead of `3840x2160`, AgentPod still works with 1 tile per virtual monitor and supports up to 4 virtual monitors.)*  
     打開 Windows **裝置管理員 → 顯示卡**，看到 **`USB Mobile Monitor Virtual Display`** 即代表驅動安裝成功（之後不需再手動執行 `deviceinstaller64`，會由 AgentPod 自動掛載；若該驅動僅啟用 `1920x1080` 而非 4K，仍可正常運作，每顆虛擬螢幕為 1 格，最多可掛載 4 顆）。

#### Step 2: Download & Extract AgentPod Release / 第 2 步：下載並解壓 AgentPod Release
1. Download `AgentPod-v<version>-win-x64.zip` from this repository's **GitHub Releases** page and extract it to a permanent folder (e.g. `C:\AgentPod` or `D:\AgentPod`).
   從本專案的 **GitHub Releases** 頁面下載 `AgentPod-v<version>-win-x64.zip`，解壓縮到固定資料夾（例如 `C:\AgentPod`）。
2. Open PowerShell inside the extracted folder and install Python dependencies:
   在解壓後的目錄開啟 PowerShell，安裝 Python 套件：
   ```powershell
   python.exe -X utf8 -m pip install -r agentpod/requirements.txt
   ```

#### Step 3: Deploy ABI v2 `SbieDll.dll` & Configure `Sandboxie.ini` / 第 3 步：部署 `SbieDll.dll` 與設定沙盒
Run in **Administrator PowerShell** (or let the script auto-elevate via UAC):
在**系統管理員 PowerShell** 執行（腳本也會自動跳出 UAC 提權）：
```powershell
powershell -ExecutionPolicy Bypass -File agentpod_tools\deploy_sbiedll.ps1 -PodCount 8
```
- Backs up your original `SbieDll.dll` (`*.orig`) and `Sandboxie.ini` (`*.bak`).  
  會自動備份原廠 `SbieDll.dll`（`*.orig`）與 `Sandboxie.ini`（`*.bak`）。
- Deploys both x64 and 32-bit WOW64 `SbieDll.dll` and provisions `[AgentPod_1]..[AgentPod_8]` with `OpenClipboard=n` and ABI v2 `OpenIpcPath` rules.  
  同時部署 x64 與 32 位元版本，並建立 8 個隔離沙盒設定。
- Shared Pod workspace defaults to `D:\AgentPod_Work` (auto-falls back to `C:\AgentPod_Work` if no `D:` drive exists; override with `-WorkRoot` and `AGENTPOD_WORK_ROOT`).  
  Pod 共享工作目錄預設為 `D:\AgentPod_Work`（若電腦無 `D:` 槽會自動改用 `C:\AgentPod_Work`；亦可透過 `-WorkRoot` 與環境變數 `AGENTPOD_WORK_ROOT` 自訂）。

#### Step 4: Mount a Virtual Display & Install Antigravity Plugin / 第 4 步：掛載虛擬螢幕與安裝外掛
```powershell
# Mount 1 virtual monitor at 4K (auto-sliced into 4x 1920x1080 tiles; daemon also auto-mounts 4K on demand)
# 掛載 1 個 4K 虛擬螢幕（會自動切成 4 個 1920x1080 Tile 給多 Agent 並發使用；daemon/Sidecar 啟動時也會按需自動掛載）
python.exe -X utf8 agentpod_tools/virtual_display.py set 1 --width 3840 --height 2160

# Install the 3-in-1 Antigravity Plugin (Sidecar + MCP + Skill) and bind paths automatically
# 安裝 Antigravity 三合一外掛（Sidecar + MCP + Skill），會自動綁定目前解壓路徑
powershell -ExecutionPolicy Bypass -File agentpod_tools\install_plugin.ps1
```
- **In Antigravity IDE / 在 Antigravity IDE 中**：Reload the window (or open **Plugins Manager**) and ensure **AgentPod** is enabled. You can then open the **AgentPod** panel in the side pane.  
  重新載入視窗或打開 **Plugins Manager** 確認 **AgentPod** 已啟用，即可開啟右側 **AgentPod** 面板。

#### Step 5: Verify Environment / 第 5 步：執行環境健檢
```powershell
python.exe -X utf8 -m agentpod.cli doctor
```
All 4 layers (`SbieDll ABI v2`, `Virtual Display + DXGI`, `Control Plane + UIA`, `Plugin / MCP`) should report `[OK]`.  
確認 4 層架構皆顯示 `[OK]` 即完成安裝！  
For AI agents or CI scripts / 若供 AI 或腳本判讀，可加 `--json` 取得含 `fix_cmd` 的結構化輸出：
```powershell
python.exe -X utf8 -m agentpod.cli doctor --json
```

---

### Option B: Build from Source / 方式 B：從原始碼自行編譯

If you cloned the Git repository instead of downloading a Release ZIP, build the native binaries (`SbieDll.dll` x64+Win32, `agentpod_dxgi.dll`, `agentpod_uia.dll`) before **Step 3** above:  
若你是直接 `git clone` 原始碼（未下載預編譯 Release），請先安裝 Python 依賴並執行一鍵編譯，再接續上方 **Step 3 ~ Step 5**：

```powershell
python.exe -X utf8 -m pip install -r agentpod/requirements.txt
powershell -ExecutionPolicy Bypass -File agentpod_tools\build_all.ps1
```
*(Pass `-SkipSbieDll` if you only want to rebuild `agentpod_dxgi.dll` and `agentpod_uia.dll`.)*  
*(若僅需重編 `agentpod_dxgi.dll` 與 `agentpod_uia.dll`，可加上 `-SkipSbieDll`。)*

To package your own Release ZIP / 若要自行打包 Release 壓縮包：
```powershell
powershell -ExecutionPolicy Bypass -File agentpod_tools\package_release.ps1 -Version 0.1.0-beta
```

---

### Standalone MCP Client Setup (Without Antigravity IDE) / 獨立 MCP Client 設定（非 Antigravity 環境）

If you use Claude Desktop, Cursor, or another MCP host, start the AgentPod daemon manually and point your MCP config to your extracted/cloned directory:  
若要在其他支援 MCP 的工具中使用，請先手動啟動 daemon，再將下列設定加入 MCP config（請將 `<AGENTPOD_DIR>` 換成你的實際路徑）：

```powershell
python.exe -X utf8 -m agentpod.server --port 48380
```
```json
{
  "mcpServers": {
    "agentpod": {
      "command": "python.exe",
      "args": ["-X", "utf8", "-m", "agentpod.mcp_server"],
      "cwd": "<AGENTPOD_DIR>",
      "env": {
        "AGENTPOD_URL": "http://127.0.0.1:48380",
        "PYTHONPATH": "<AGENTPOD_DIR>"
      }
    }
  }
}
```

---

### Uninstall / Restore Stock Sandboxie-Plus / 還原原廠 Sandboxie-Plus

Restore the original `SbieDll.dll` anytime in **Administrator PowerShell**:  
隨時可在**系統管理員 PowerShell** 一鍵還原回原廠 `SbieDll.dll`：
```powershell
powershell -ExecutionPolicy Bypass -File agentpod_tools\deploy_sbiedll.ps1 -Restore
```

---

## Dual-Mode Execution: Pod Mode vs Host Mode / 雙模式執行：沙盒 Pod 模式與本機 Host 模式

AgentPod supports two explicit execution modes on the same DXGI 60 FPS + Native C++ UIA + Sidecar + MCP stack:  
AgentPod 在同一套 DXGI 60 FPS、原生 C++ UIA、Sidecar 與 MCP 架構上支援兩種明確分離的執行模式：

| Feature / 特性 | **Pod Mode (`mode="pod"`, Default / 預設)** | **Host Mode (`mode="host"`, Explicit / 顯式啟動)** |
| :--- | :--- | :--- |
| **Isolation / 隔離方式** | Sandboxie-Plus Box + `SbieDll.dll` ABI v2 + Virtual Tile | Unsandboxed native Host OS (`SendInput` + Host Clipboard)<br>無沙盒直接操作本機系統 |
| **Concurrency / 並行數** | 4–16 concurrent Pods / 支援多 Agent 並行 | Singleton (max 1 active Host session) / 全機同時僅限 1 個 |
| **Best For / 適用場景** | Browsers, Blender, FreeCAD, KiCad, LabVIEW, Office, parallel tasks<br>日常瀏覽、3D/CAD、辦公與多工並行 | Software installers, system settings, Win11 MSIX apps, hardware tools<br>安裝軟體、系統設定、MSIX 商店應用或無法沙盒化的程式 |
| **Safety Guard / 安全防護** | Zero host cursor/focus/clipboard interference | Explicit **`⚠️ HOST MODE`** red banner, auto-pause (`PAUSED_BY_HUMAN`) on physical mouse movement, graceful `WM_CLOSE` (never kills host apps on destroy) |

### Host Mode Quick Usage / Host Mode 快速用法
- **MCP**: `pod_create(pod_id="host", mode="host", monitor="virtual")` *(or `monitor="primary"`)*
- **CLI**: `python.exe -X utf8 -m agentpod.cli create host --mode host --monitor virtual`
- **Sidecar UI**: Click **`+ Host`** in the top toolbar (requires confirmation; auto-reserves a non-overlapping virtual Tile so it can run side-by-side with Sandbox Pods in Wall View).
- **Window Dispatch API**: Move any existing host window onto the virtual monitor (`POST /pods/host/dispatch-virtual`) and restore it back to the primary display (`POST /pods/host/restore-primary`).

---

## MCP Tools Overview (23 Tools) / MCP 工具總覽（共 23 個）

| Category / 類別 | Tools / 工具名稱 |
| :--- | :--- |
| **Lifecycle / 生命週期** | `pod_create`, `pod_list`, `pod_destroy` |
| **Apps & Windows / 應用程式與視窗** | `pod_launch`, `pod_launch_chrome`, `pod_launch_firefox`, `pod_windows`, `pod_focus` |
| **Virtual Input / 虛擬鍵鼠輸入** | `pod_click`, `pod_drag`, `pod_wheel`, `pod_type`, `pod_paste`, `pod_hotkey` |
| **Isolated Clipboard / 隔離剪貼簿** | `pod_clipboard_get`, `pod_clipboard_set` |
| **Vision & UIA / 視覺與無障礙樹** | `pod_screenshot` (`annotate_uia=true` for Set-of-Mark `@1..@N`), `pod_uia_snapshot`, `pod_uia_diff`, `pod_uia_act`, `pod_uia_fill` |
| **Files / 檔案存取與匯出** | `pod_files`, `pod_export` |

---

## Security, UX & Isolation Highlights / 安全、隔離與操作設計

- **Split SHM ABI v2**: Host-written config lives in `Local\SbieAgentPod_<Box>_Cfg` (40 B, read-only to same-user sandboxed processes via Windows `OWNER RIGHTS` `OW` SDDL); sandbox-writable state lives in `_State` (RW only, `WRITE_DAC` stripped) guarded by `_ClipMtx` Named Mutex.
- **Clipboard Isolation / 剪貼簿隔離**: `OpenClipboard=n` isolates each Pod's clipboard from the host and other Pods; `SbieDll.dll` intercepts Win32 clipboard APIs with UTF-16 NUL-safe bounds and deferred-free caching.
- **Localhost API Hardening / 本機 API 安全防護**: Per-port Bearer token stored in `%LOCALAPPDATA%\AgentPod\daemon_<port>.token` with user-only ACL, strict `Host`/`Origin` validation on HTTP & WebSocket, and handle-based NTFS reparse-point blocking in `pod_export`.
- **Explicit Sidecar Takeover Mode (`👁 觀看中` vs `🔒 接管中`)**: The Sidecar monitor defaults to read-only viewing so accidental clicks never interrupt running agents. Clicking **`✋ 接管` (Takeover)** pauses AI input (`PAUSED_BY_HUMAN`) and unlocks human mouse, keyboard, IME, and quick-paste controls.
- **Mixed-DPI, Taskbar-Aware Tiles & Native Dialogs**: AgentPod runs in `Per-Monitor V2` DPI awareness, slices virtual monitor tiles from `rcWork` (excluding secondary taskbars), maps System-DPI coordinates cleanly across mixed-DPI monitors, and pierces layered drop-shadow overlays via `WindowFromPoint`.

## Known Limitations / 已知限制

- **Win11 MSIX Store Apps**: Packaged `WindowsApps` (e.g. Win11 MSIX Notepad) and legacy XP-era utilities do not behave reliably on negative-coordinate virtual monitors; modern Win32, Chromium, Firefox, Electron, Qt, Blender, KiCad, FreeCAD, and Office/WPS apps work cleanly.
- **OS Auth / Passkey Prompts**: Windows Hello / Passkey hardware challenges and UAC elevation dialogs run outside the sandbox boundary and are blocked inside Sandboxie; use standard password/2FA sign-in or an existing logged-in browser profile instead.
- **Non-UIA / Owner-Drawn Surfaces**: Native `CUIAutomation8` (`pod_uia_*`) only sees elements exposed by UIA providers. `<canvas>`, WebGL, 3D viewports, and games require falling back to `pod_screenshot` + `pod_click(u, v)`.
- **Kernel/Core Testing**: Changes under `Sandboxie/core/dll` require manual Windows validation; run the verification suites under `agentpod_tools/test_phase*.py` and `agentpod_tools/test_uia_som.py`.
