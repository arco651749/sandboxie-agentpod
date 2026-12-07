# AgentPod — Zero-Interference Multi-Agent Windows GUI Workspace

> **Fork Notice**: Built on top of [Sandboxie-Plus](https://github.com/sandboxie-plus/Sandboxie). See [README.md](./README.md) for upstream Sandboxie documentation.

**AgentPod** gives each AI agent an isolated Windows GUI workspace (**1 Sandboxie Box + 1 Virtual Monitor Tile + isolated virtual mouse, keyboard, and clipboard**), letting multiple agents operate real Windows desktop apps and browsers in parallel with **zero host cursor/focus theft** while humans monitor, take over, or annotate screenshots live in a Sidecar UI.

## Architecture (4 Layers)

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

## Prerequisites

- **OS**: Windows 10 / 11 (64-bit)
- **Sandboxie-Plus**: Installed at `C:\Program Files\Sandboxie-Plus` with `SbieSvc` running
- **Virtual Display Driver**: [Amyuni `usbmmidd_v2`](https://www.amyuni.com/downloads/usbmmidd_v2.zip) (or any Windows Indirect Display Driver providing at least 1 secondary monitor)
- **Toolchain (for building from source)**: Visual Studio 2022 or VS 2022 Build Tools with C++ Desktop workload + Windows SDK
- **Python**: 64-bit Python 3.10+ (`python.exe -X utf8`)

## 5-Step Quick Start

### 1. Install Python Dependencies
```powershell
python.exe -X utf8 -m pip install -r agentpod/requirements.txt
```

### 2. Build Native Binaries (`SbieDll.dll` x64+Win32, `agentpod_dxgi.dll`, `agentpod_uia.dll`)
```powershell
powershell -ExecutionPolicy Bypass -File agentpod_tools\build_all.ps1
```
*(Pass `-SkipSbieDll` if you only want to rebuild `agentpod_dxgi.dll` and `agentpod_uia.dll`.)*

### 3. Deploy ABI v2 `SbieDll.dll` & Configure `Sandboxie.ini` (Admin PowerShell)
```powershell
powershell -ExecutionPolicy Bypass -File agentpod_tools\deploy_sbiedll.ps1 -PodCount 8
```
This backs up your original `SbieDll.dll` (`*.orig`), deploys both x64 and 32-bit WOW64 DLLs, and configures `[AgentPod_1..8]` with `OpenClipboard=n` and exact ABI v2 `OpenIpcPath` rules. Restore stock Sandboxie anytime with `-Restore`.

### 4. Mount a Virtual Display & Install the Antigravity Plugin
```powershell
python.exe -X utf8 agentpod_tools/virtual_display.py add
powershell -ExecutionPolicy Bypass -File agentpod_tools\install_plugin.ps1
```

### 5. Run Environment Doctor
```powershell
python.exe -X utf8 -m agentpod.cli doctor
```
For AI agents or CI scripts, emit machine-readable diagnostics (with copy-pasteable `fix_cmd` per failed layer):
```powershell
python.exe -X utf8 -m agentpod.cli doctor --json
```

## MCP Tools Overview (23 Tools)

| Category | Tools |
| :--- | :--- |
| **Lifecycle** | `pod_create`, `pod_list`, `pod_destroy` |
| **Apps** | `pod_launch`, `pod_launch_chrome`, `pod_launch_firefox`, `pod_windows`, `pod_focus` |
| **Virtual Input** | `pod_click`, `pod_drag`, `pod_wheel`, `pod_type`, `pod_paste`, `pod_hotkey` |
| **Isolated Clipboard** | `pod_clipboard_get`, `pod_clipboard_set` |
| **Vision & UIA** | `pod_screenshot` (`annotate_uia=true` for Set-of-Mark `@1..@N`), `pod_uia_snapshot`, `pod_uia_diff`, `pod_uia_act`, `pod_uia_fill` |
| **Files** | `pod_files`, `pod_export` |

## Security, UX & Isolation Highlights

- **Split SHM ABI v2**: Host-written config lives in `Local\SbieAgentPod_<Box>_Cfg` (40 B, read-only to same-user sandboxed processes via Windows `OWNER RIGHTS` `OW` SDDL); sandbox-writable state lives in `_State` (RW only, `WRITE_DAC` stripped) guarded by `_ClipMtx` Named Mutex.
- **Clipboard Isolation**: `OpenClipboard=n` isolates each Pod's clipboard from the host and other Pods; `SbieDll.dll` intercepts Win32 clipboard APIs with UTF-16 NUL-safe bounds and deferred-free caching.
- **Localhost API Hardening**: Per-port Bearer token stored in `%LOCALAPPDATA%\AgentPod\daemon_<port>.token` with user-only ACL, strict `Host`/`Origin` validation on HTTP & WebSocket, and handle-based NTFS reparse-point blocking in `pod_export`.
- **Explicit Sidecar Takeover Mode (`👁 觀看中` vs `🔒 接管中` / View-Only vs Takeover)**: The Sidecar monitor defaults to read-only viewing so accidental cursor hover or clicks never interrupt running agents. Clicking **`✋ 接管` (Takeover)** simultaneously pauses AI input for that Pod (`PAUSED_BY_HUMAN`) and unlocks human mouse, keyboard, IME, and quick-paste controls.
- **Mixed-DPI, Taskbar-Aware Tiles & Native Dialogs**: AgentPod runs in `Per-Monitor V2` DPI awareness, slices virtual monitor tiles from Windows `rcWork` (automatically excluding the secondary taskbar), and discovers/operates sandboxed native Win32 dialogs (`#32770` File Open/Save, `#32768` menus) with Z-order child hit-testing and `Edit` control shortcuts (`Ctrl+A/C/V/X/Z`).

## Known Limitations

- **Win11 MSIX Store Apps**: Packaged `WindowsApps` (e.g., Win11 MSIX Notepad) and legacy XP-era utilities do not behave reliably on negative-coordinate virtual monitors; modern Win32, Chromium, Firefox, Electron, Qt, Blender, KiCad, and FreeCAD apps work cleanly.
- **OS Auth / Passkey Prompts**: Windows Hello / Passkey hardware challenges and UAC elevation dialogs run outside the sandbox boundary and are blocked inside Sandboxie; use standard password/2FA sign-in or an existing logged-in browser profile instead.
- **Non-UIA / Owner-Drawn Surfaces**: Native `CUIAutomation8` (`pod_uia_*`) only sees elements exposed by UIA providers. `<canvas>`, WebGL, 3D viewports, and games require falling back to `pod_screenshot` + `pod_click(u, v)`.
- **Kernel Testing**: Changes under `Sandboxie/core/dll` require manual Windows validation; run the verification suites under `agentpod_tools/test_phase*.py` and `agentpod_tools/test_uia_som.py`.
