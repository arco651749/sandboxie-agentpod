# AgentPod — Python Control Plane, CLI & MCP Reference
# AgentPod — Python 控制層、CLI 與 MCP 參考文件

> **Full Setup Guide / 完整安裝指南**: See **[AGENTPOD.md](../AGENTPOD.md)** for the bilingual Release & Source installation guide, prerequisites (`Sandboxie-Plus`, `usbmmidd_v2`), and `agentpod doctor`.  
> 完整雙語安裝步驟（包含 Release 免編譯安裝、驅動安裝與環境健檢）請參閱 **[AGENTPOD.md](../AGENTPOD.md)**。

**1 AI Agent = 1 `AgentPod` = 1 Sandboxie Box + 1 Virtual Monitor Tile Slot + Split SHM ABI v2**

---

## 1. Install Dependencies & Deploy Host Hooks / 安裝依賴與部署本機層

```powershell
python.exe -X utf8 -m pip install -r agentpod/requirements.txt

# Run in Administrator PowerShell (or auto-elevates via UAC):
powershell.exe -NoProfile -ExecutionPolicy Bypass -File agentpod_tools\deploy_sbiedll.ps1 -PodCount 8
```

Restore stock Sandboxie `SbieDll.dll` anytime / 隨時還原原廠 `SbieDll.dll`：
```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File agentpod_tools\deploy_sbiedll.ps1 -Restore
```

---

## 2. Start the AgentPod Daemon / 啟動 AgentPod 控制服務

*(If you use the Antigravity Sidecar plugin, it automatically starts and manages the daemon on port `48380`.)*  
*(若使用 Antigravity Sidecar 外掛，開啟面板時會自動啟動與管理 `48380` 埠的 daemon。)*

```powershell
python.exe -X utf8 -m agentpod.cli daemon --port 48380 --mount 1
```

- **HTTP JSON API**: `http://127.0.0.1:48380` (Protected by Bearer token at `%LOCALAPPDATA%\AgentPod\daemon_48380.token`)
- **Logical Tile Slicing**: Large virtual monitors (e.g. `3840x2160`) are automatically sliced into up to 2×2 non-overlapping tiles (`1920x1056` / `1920x1080` work area), letting 1–4 virtual monitors host 4–16 concurrent Pods.

---

## 3. CLI Quick Reference / CLI 常用指令

```powershell
# Run 4-layer environment diagnostics / 執行 4 層環境健檢
python.exe -X utf8 -m agentpod.cli doctor

# Inspect Sandboxie Box pool & Virtual Monitor Tile slots / 查看沙盒與虛擬螢幕槽位
python.exe -X utf8 -m agentpod.cli pool

# Create 2 isolated Pods concurrently / 同時建立兩個隔離 Pod
python.exe -X utf8 -m agentpod.cli create agent_1
python.exe -X utf8 -m agentpod.cli create agent_2

# Launch isolated Chrome instances (or any exe via `launch`) / 啟動隔離瀏覽器或任意程式
python.exe -X utf8 -m agentpod.cli chrome agent_1 "https://httpbin.org/forms/post"
python.exe -X utf8 -m agentpod.cli chrome agent_2 "https://example.com"

# Cross-sandbox UIA @Ref perception & zero-interference actions / UIA 操作
python.exe -X utf8 -m agentpod.cli uia agent_1
python.exe -X utf8 -m agentpod.cli fill agent_1 @16 "測試使用者"
python.exe -X utf8 -m agentpod.cli act agent_1 @34

# Virtual mouse, keyboard, and Pod-isolated clipboard / 虛擬鍵鼠與隔離剪貼簿
python.exe -X utf8 -m agentpod.cli click agent_2 0.5 0.5
python.exe -X utf8 -m agentpod.cli hotkey agent_2 "ctrl+l"
python.exe -X utf8 -m agentpod.cli paste agent_2 "https://github.com"
python.exe -X utf8 -m agentpod.cli hotkey agent_2 "enter"
python.exe -X utf8 -m agentpod.cli screenshot agent_2 -o pod2.png

# Destroy Pod (add --clean to wipe sandboxed disk files) / 關閉 Pod
python.exe -X utf8 -m agentpod.cli destroy agent_1 --clean
python.exe -X utf8 -m agentpod.cli destroy --all
```

---

## 4. MCP Server Configuration / MCP Server 設定（共 23 個 `pod_*` 工具）

Standard MCP stdio JSON-RPC 2.0 server exposing all 23 `pod_*` tools. Replace `<AGENTPOD_DIR>` with your extracted or cloned repository path (running `agentpod_tools\install_plugin.ps1` configures this automatically for Antigravity):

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
