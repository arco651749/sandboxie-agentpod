"""
Zero-Dependency Standard MCP Server (stdio JSON-RPC 2.0) for AgentPod.
Connects to a running AgentPod Daemon (default http://127.0.0.1:48380) so any number of
AI Agents can independently create Pods, launch apps/Chrome, inspect UIA/screenshots,
and send virtual mouse/keyboard commands without interfering with each other or the human user.
"""
import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8")

import json
import os
import urllib.error
import urllib.parse
import urllib.request

from .auth import extract_port_from_url, load_token

DAEMON_URL = os.environ.get("AGENTPOD_URL", "http://127.0.0.1:48380").rstrip("/")
DAEMON_PORT = extract_port_from_url(DAEMON_URL, 48380)

TOOLS = [
    {
        "name": "pod_create",
        "description": "Allocate a Windows GUI workspace. Default mode='pod' creates an isolated Sandboxie Box + Virtual Monitor Tile (zero host interference). Explicit mode='host' creates a singleton unsandboxed Host Desktop session (SendInput) for installers, system settings, or sandbox-incompatible apps.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string", "description": "Optional custom Pod ID"},
                "mode": {
                    "type": "string",
                    "enum": ["pod", "host"],
                    "default": "pod",
                    "description": "'pod' (default, isolated sandbox) or 'host' (explicit unsandboxed host desktop)",
                },
                "monitor": {
                    "type": "string",
                    "description": "Host Mode only: 'primary' (default), 'virtual', or monitor device name (e.g. '\\\\.\\DISPLAY1')",
                },
                "box": {"type": "string", "description": "Pod Mode only: optional preferred Sandboxie Box name"},
                "slot": {"type": "string", "description": "Pod Mode only: optional preferred Tile Slot ID"},
            },
        },
    },
    {
        "name": "pod_list",
        "description": "List all active AgentPods and their open windows.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "pod_destroy",
        "description": "Terminate all processes in an AgentPod and release its Virtual Monitor slot.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "clean_files": {"type": "boolean", "default": False},
            },
            "required": ["pod_id"],
        },
    },
    {
        "name": "pod_launch",
        "description": "Launch any Windows application inside an AgentPod (confined to its Virtual Monitor).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "exe": {"type": "string"},
                "args": {"type": "array", "items": {"type": "string"}},
                "wait_window_sec": {"type": "number", "default": 3.0},
            },
            "required": ["pod_id", "exe"],
        },
    },
    {
        "name": "pod_launch_chrome",
        "description": "Launch an isolated Google Chrome instance inside an AgentPod with UIA enabled and sized to its Virtual Monitor tile. Optionally import the host Chrome profile (bookmarks, preferences, extensions, etc.).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "url": {"type": "string", "default": "about:blank"},
                "profile": {"type": "string", "default": "default"},
                "import_host_profile": {"type": "boolean", "default": False, "description": "Copy host Chrome profile (bookmarks, settings, extensions) into this Pod's sandbox before launch"},
                "host_profile": {"type": "string", "default": "Default", "description": "Host Chrome profile folder name (e.g. 'Default', 'Profile 1')"},
            },
            "required": ["pod_id"],
        },
    },
    {
        "name": "pod_launch_firefox",
        "description": "Launch an isolated Mozilla Firefox instance inside an AgentPod. Optionally import the host Firefox profile (cookies, bookmarks, logins, extensions, settings).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "url": {"type": "string", "default": "about:blank"},
                "profile": {"type": "string", "default": "default"},
                "import_host_profile": {"type": "boolean", "default": False, "description": "Copy host Firefox profile (cookies, bookmarks, logins, extensions) into this Pod's sandbox before launch"},
                "host_profile": {"type": "string", "default": "", "description": "Optional host Firefox profile folder name (empty = auto-detect default-release)"},
            },
            "required": ["pod_id"],
        },
    },
    {
        "name": "pod_windows",
        "description": "List all visible windows running inside an AgentPod.",
        "inputSchema": {
            "type": "object",
            "properties": {"pod_id": {"type": "string"}},
            "required": ["pod_id"],
        },
    },
    {
        "name": "pod_focus",
        "description": "Switch virtual focus to a specific window HWND inside an AgentPod (zero host focus stealing).",
        "inputSchema": {
            "type": "object",
            "properties": {"pod_id": {"type": "string"}, "hwnd": {"type": "string"}},
            "required": ["pod_id", "hwnd"],
        },
    },
    {
        "name": "pod_click",
        "description": "Virtual mouse click inside an AgentPod using normalized (u, v) in 0.0..1.0 (zero physical cursor movement).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "u": {"type": "number"},
                "v": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                "double": {"type": "boolean", "default": False},
                "hwnd": {"type": "string"},
            },
            "required": ["pod_id", "u", "v"],
        },
    },
    {
        "name": "pod_drag",
        "description": "Virtual mouse drag from (u1, v1) to (u2, v2) inside an AgentPod.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "u1": {"type": "number"}, "v1": {"type": "number"},
                "u2": {"type": "number"}, "v2": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                "steps": {"type": "integer", "default": 10},
                "duration": {"type": "number", "default": 0.25},
                "hwnd": {"type": "string"},
            },
            "required": ["pod_id", "u1", "v1", "u2", "v2"],
        },
    },
    {
        "name": "pod_wheel",
        "description": "Virtual mouse wheel scroll inside an AgentPod (negative delta = scroll down, positive = scroll up).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "u": {"type": "number", "default": 0.5},
                "v": {"type": "number", "default": 0.5},
                "delta": {"type": "integer", "default": -120},
                "hwnd": {"type": "string"},
            },
            "required": ["pod_id"],
        },
    },
    {
        "name": "pod_type",
        "description": "Type text via WM_CHAR inside an AgentPod.",
        "inputSchema": {
            "type": "object",
            "properties": {"pod_id": {"type": "string"}, "text": {"type": "string"}, "hwnd": {"type": "string"}},
            "required": ["pod_id", "text"],
        },
    },
    {
        "name": "pod_paste",
        "description": "Instant Unicode/CJK/Emoji paste using the Pod's isolated virtual clipboard + Ctrl+V (never touches host clipboard).",
        "inputSchema": {
            "type": "object",
            "properties": {"pod_id": {"type": "string"}, "text": {"type": "string"}, "hwnd": {"type": "string"}},
            "required": ["pod_id", "text"],
        },
    },
    {
        "name": "pod_hotkey",
        "description": "Send virtual keyboard shortcut (e.g. 'ctrl+l', 'ctrl+c', 'ctrl+v', 'ctrl+shift+t', 'enter', 'alt+f4') inside an AgentPod.",
        "inputSchema": {
            "type": "object",
            "properties": {"pod_id": {"type": "string"}, "combo": {"type": "string"}, "hwnd": {"type": "string"}},
            "required": ["pod_id", "combo"],
        },
    },
    {
        "name": "pod_clipboard_get",
        "description": "Read text from an AgentPod's isolated virtual clipboard.",
        "inputSchema": {
            "type": "object",
            "properties": {"pod_id": {"type": "string"}},
            "required": ["pod_id"],
        },
    },
    {
        "name": "pod_clipboard_set",
        "description": "Write text to an AgentPod's isolated virtual clipboard.",
        "inputSchema": {
            "type": "object",
            "properties": {"pod_id": {"type": "string"}, "text": {"type": "string"}},
            "required": ["pod_id", "text"],
        },
    },
    {
        "name": "pod_screenshot",
        "description": "Capture an on-demand screenshot of the AgentPod's Virtual Monitor tile (returned directly as an image content block). Set annotate_uia=true to overlay Set-of-Mark (@1..@N) UIA bounding boxes and badges.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "max_width": {"type": "integer", "default": 1920},
                "format": {"type": "string", "enum": ["JPEG", "PNG"], "default": "JPEG"},
                "quality": {"type": "integer", "default": 92},
                "hwnd": {"type": "string"},
                "annotate_uia": {"type": "boolean", "default": False, "description": "Overlay Set-of-Mark (@1..@N) interactive UIA boxes onto the screenshot"},
            },
            "required": ["pod_id"],
        },
    },
    {
        "name": "pod_uia_snapshot",
        "description": "Inspect interactive UIA elements inside an AgentPod window via native C++ CUIAutomation8 + CacheRequest (with Web Wrapper Skip), returning compact @1, @2, ... refs with (u, v) coords and states.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "filter": {"type": "string"},
                "hwnd": {"type": "string"},
                "max_nodes": {"type": "integer", "default": 200},
                "include_text": {"type": "boolean", "default": False},
            },
            "required": ["pod_id"],
        },
    },
    {
        "name": "pod_uia_diff",
        "description": "Visual Memory diff: capture a fresh UIA snapshot and return only newly opened #32770 dialogs/windows, added/removed @Refs, and value/toggle/expand/enabled state changes since the previous snapshot.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "filter": {"type": "string"},
                "hwnd": {"type": "string"},
                "max_nodes": {"type": "integer", "default": 200},
            },
            "required": ["pod_id"],
        },
    },
    {
        "name": "pod_uia_act",
        "description": "Dual-track semantic trigger on a @Ref from pod_uia_snapshot: tries native UIA Pattern (Invoke/Toggle/Select/Expand/Collapse/LegacyIAccessible) first, automatically falling back to virtual (u, v) click.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "ref": {"type": "string"},
                "mode": {"type": "string", "enum": ["auto", "invoke", "toggle", "expand", "collapse", "select", "click"], "default": "auto"},
                "button": {"type": "string", "default": "left"},
                "double": {"type": "boolean", "default": False},
            },
            "required": ["pod_id", "ref"],
        },
    },
    {
        "name": "pod_uia_fill",
        "description": "Dual-track semantic fill on a @Ref input element: tries instant native UIA ValuePattern::SetValue first (with verification), automatically falling back to virtual click + isolated clipboard paste.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "ref": {"type": "string"},
                "text": {"type": "string"},
                "submit": {"type": "boolean", "default": False},
            },
            "required": ["pod_id", "ref", "text"],
        },
    },
    {
        "name": "pod_files",
        "description": "List files generated inside an AgentPod (returns both the direct pass-through work_dir paths and sandbox mirror host_paths so the Agent can read/process them directly).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "ext": {"type": "string", "description": "Optional extension filter, e.g. '.pdf' or 'png'"},
                "include_cache": {"type": "boolean", "default": False},
            },
            "required": ["pod_id"],
        },
    },
    {
        "name": "pod_export",
        "description": "Copy a file created inside an AgentPod sandbox (virtual path or sandbox mirror path) to a destination path on the host.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pod_id": {"type": "string"},
                "sandbox_path": {"type": "string", "description": "Virtual path inside sandbox (e.g. 'D:\\\\out\\\\a.pdf') or host mirror path under C:\\\\Sandbox\\\\..."},
                "host_dest": {"type": "string", "description": "Destination file or folder path on the host"},
            },
            "required": ["pod_id", "sandbox_path", "host_dest"],
        },
    },
]


def _http(method: str, path: str, body: dict | None = None):
    url = DAEMON_URL + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    for attempt in range(2):
        headers = {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        tok = load_token(DAEMON_PORT)
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 0:
                continue
            raw = e.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw)
                if isinstance(payload, dict):
                    code = payload.get("code")
                    err_msg = payload.get("error") or raw
                    prefix = f"[{code}] " if code else f"HTTP {e.code}: "
                    raise RuntimeError(f"{prefix}{err_msg}") from e
            except RuntimeError:
                raise
            except Exception:
                pass
            raise RuntimeError(f"HTTP {e.code}: {raw}") from e
    raise RuntimeError("Daemon request failed after auth retry")


def dispatch_tool(name: str, args: dict) -> list[dict]:
    pid = urllib.parse.quote(args.get("pod_id", ""), safe="")
    if name == "pod_create":
        res = _http("POST", "/pods", args)
    elif name == "pod_list":
        res = _http("GET", "/pods")
    elif name == "pod_destroy":
        q = "?clean=1" if args.get("clean_files") else ""
        res = _http("DELETE", f"/pods/{pid}{q}")
    elif name == "pod_launch":
        res = _http("POST", f"/pods/{pid}/launch", args)
    elif name == "pod_launch_chrome":
        res = _http("POST", f"/pods/{pid}/launch-chrome", args)
    elif name == "pod_launch_firefox":
        res = _http("POST", f"/pods/{pid}/launch-firefox", args)
    elif name == "pod_windows":
        res = _http("GET", f"/pods/{pid}/windows")
    elif name == "pod_focus":
        res = _http("POST", f"/pods/{pid}/focus", args)
    elif name == "pod_click":
        res = _http("POST", f"/pods/{pid}/click", args)
    elif name == "pod_drag":
        res = _http("POST", f"/pods/{pid}/drag", args)
    elif name == "pod_wheel":
        res = _http("POST", f"/pods/{pid}/wheel", args)
    elif name == "pod_type":
        res = _http("POST", f"/pods/{pid}/type", args)
    elif name == "pod_paste":
        res = _http("POST", f"/pods/{pid}/paste", args)
    elif name == "pod_hotkey":
        res = _http("POST", f"/pods/{pid}/hotkey", args)
    elif name == "pod_clipboard_get":
        res = _http("GET", f"/pods/{pid}/clipboard")
    elif name == "pod_clipboard_set":
        res = _http("POST", f"/pods/{pid}/clipboard", args)
    elif name == "pod_screenshot":
        qs = urllib.parse.urlencode({
            k: v for k, v in [
                ("max_width", args.get("max_width", 1920)),
                ("hwnd", args.get("hwnd")),
                ("format", args.get("format", "JPEG")),
                ("quality", args.get("quality", 92)),
                ("annotate_uia", "1" if args.get("annotate_uia") else None),
            ] if v is not None and v != ""
        })
        res = _http("GET", f"/pods/{pid}/screenshot?{qs}")
        meta = {"width": res["width"], "height": res["height"], "rect": res["rect"]}
        if res.get("annotate_uia"):
            meta["annotate_uia"] = True
            meta["uia_count"] = res.get("uia_count", 0)
            meta["elements"] = [
                {"ref": e.get("ref"), "type": e.get("type"), "name": e.get("name"), "u": e.get("u"), "v": e.get("v")}
                for e in (res.get("elements") or [])
            ]
        return [
            {"type": "image", "data": res["base64"], "mimeType": res["mime"]},
            {"type": "text", "text": json.dumps(meta, ensure_ascii=False)},
        ]
    elif name == "pod_uia_snapshot":
        res = _http("POST", f"/pods/{pid}/uia", args)
    elif name == "pod_uia_diff":
        res = _http("POST", f"/pods/{pid}/uia/diff", args)
    elif name == "pod_uia_act":
        res = _http("POST", f"/pods/{pid}/uia/act", args)
    elif name == "pod_uia_fill":
        res = _http("POST", f"/pods/{pid}/uia/fill", args)
    elif name == "pod_files":
        qs = urllib.parse.urlencode({
            k: v for k, v in [("ext", args.get("ext")), ("include_cache", "1" if args.get("include_cache") else None)] if v
        })
        res = _http("GET", f"/pods/{pid}/files?{qs}")
    elif name == "pod_export":
        res = _http("POST", f"/pods/{pid}/export", args)
    else:
        raise ValueError(f"Unknown tool: {name}")

    return [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}]


def send_rpc(msg: dict):
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue

        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if method == "initialize":
            send_rpc({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "agentpod-mcp", "version": "0.1.0"},
                },
            })
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            send_rpc({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            tname = params.get("name", "")
            targs = params.get("arguments") or {}
            try:
                content = dispatch_tool(tname, targs)
                send_rpc({"jsonrpc": "2.0", "id": req_id, "result": {"content": content}})
            except Exception as e:
                send_rpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True},
                })
        elif req_id is not None:
            send_rpc({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            })


if __name__ == "__main__":
    main()
