# AgentPod — Multi-Agent Isolated Windows GUI Workspace Platform

**1 AI Agent = 1 `AgentPod` = 1 Sandboxie Box + 1 Virtual Monitor / Logical Tile Slot + 1 Low-Integrity Shared Memory Plane**

Built on top of a minimal user-mode `SbieDll.dll` extension (`Sandboxie/core/dll/agentpod.c`) and Amyuni `usbmmidd_v2` virtual display slicing, allowing multiple AI Agents to concurrently operate their own multi-app Windows GUI workspaces (Chrome, Electron, Notepad, Office, Blender, etc.) with **zero interference** to the human user's desktop, mouse, keyboard focus, taskbar, or clipboard.

---

## 1. One-Time Host Setup (8 Concurrent AgentPod Boxes)

In an **Administrator PowerShell**, deploy the patched `SbieDll.dll` and provision `[AgentPod_1]`..`[AgentPod_8]` (with `HideMessage=2189` to silence Chromium notification popups):

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "D:\AntiGravity\sandboxie-plus\agentpod_tools\deploy_sbiedll.ps1" -PodCount 8
```

To restore the original Sandboxie `SbieDll.dll` at any time:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "D:\AntiGravity\sandboxie-plus\agentpod_tools\deploy_sbiedll.ps1" -Restore
```

---

## 2. Start the AgentPod Daemon & Monitor Wall

```powershell
python.exe -X utf8 -m agentpod.cli daemon --port 48380 --mount 2
```

- **HTTP JSON API**: `http://127.0.0.1:48380`
- **Multi-Agent Monitor Wall**: `http://127.0.0.1:48380/dashboard`
- **Logical Tile Slicing**: Large virtual monitors (e.g., `3840x2160`) are automatically sliced into up to 2x2 non-overlapping tiles (`1920x1080` each), letting 2–4 virtual monitors host 5–16 concurrent Pods.

---

## 3. CLI Quick Reference

```powershell
# Inspect Sandboxie Box pool & Virtual Monitor Tile slots
python.exe -X utf8 -m agentpod.cli pool

# Create 2 isolated Pods concurrently
python.exe -X utf8 -m agentpod.cli create agent_1
python.exe -X utf8 -m agentpod.cli create agent_2

# Launch isolated Chrome instances (or any exe via `launch`)
python.exe -X utf8 -m agentpod.cli chrome agent_1 "https://httpbin.org/forms/post"
python.exe -X utf8 -m agentpod.cli chrome agent_2 "https://example.com"

# Cross-sandbox UIA @Ref perception & zero-interference actions
python.exe -X utf8 -m agentpod.cli uia agent_1
python.exe -X utf8 -m agentpod.cli fill agent_1 @16 "測試使用者"
python.exe -X utf8 -m agentpod.cli act agent_1 @34

# Virtual mouse, keyboard, and Pod-isolated clipboard
python.exe -X utf8 -m agentpod.cli click agent_2 0.5 0.5
python.exe -X utf8 -m agentpod.cli hotkey agent_2 "ctrl+l"
python.exe -X utf8 -m agentpod.cli paste agent_2 "https://github.com"
python.exe -X utf8 -m agentpod.cli hotkey agent_2 "enter"
python.exe -X utf8 -m agentpod.cli screenshot agent_2 -o pod2.png

# Destroy Pod (add --clean to wipe sandboxed disk files)
python.exe -X utf8 -m agentpod.cli destroy agent_1 --clean
python.exe -X utf8 -m agentpod.cli destroy --all
```

---

## 4. MCP Server Configuration (for Multi-Agent AI Orchestrators)

Zero external dependencies — exposes 19 `pod_*` tools over standard MCP stdio JSON-RPC 2.0:

```json
{
  "mcpServers": {
    "agentpod": {
      "command": "python.exe",
      "args": ["-X", "utf8", "-m", "agentpod.mcp_server"],
      "cwd": "D:/AntiGravity/sandboxie-plus",
      "env": {
        "AGENTPOD_URL": "http://127.0.0.1:48380"
      }
    }
  }
}
```
