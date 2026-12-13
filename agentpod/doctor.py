"""
AgentPod environment diagnostics (`agentpod doctor`).

Checks all 4 layers of the AgentPod stack in ~1-2 seconds and reports
structured PASS / WARN / FAIL results with copy-pasteable fix commands
for both humans and AI agents.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .auth import extract_port_from_url, load_token

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SBIE_DIR = Path(r"C:\Program Files\Sandboxie-Plus")
DEFAULT_INI_PATH = Path(r"C:\Windows\Sandboxie.ini")


@dataclass
class CheckResult:
    id: str
    layer: str
    status: str  # "pass" | "warn" | "fail"
    summary: str
    detail: dict[str, Any]
    fix_cmd: str | None = None


def _sha256_short(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:12].upper()


def _has_abi_v2_markers(dll_path: Path) -> bool:
    if not dll_path.is_file():
        return False
    try:
        data = dll_path.read_bytes()
    except OSError:
        return False
    # AgentPod ABI v2 SbieDll embeds UTF-16LE SHM object name prefixes/suffixes.
    markers = (
        "SbieAgentPod_".encode("utf-16le"),
        "_Cfg".encode("utf-16le"),
        "_State".encode("utf-16le"),
        "_ClipMtx".encode("utf-16le"),
    )
    return all(m in data for m in markers)


def _read_text_auto(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16le", errors="replace")
    if raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16be", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    return raw.decode("utf-8", errors="replace")


def check_python_env() -> CheckResult:
    ver = sys.version_info
    is_64 = sys.maxsize > 2**32
    missing: list[str] = []
    versions: dict[str, str] = {}
    for mod, pkg in (("PIL", "Pillow"), ("websockets", "websockets")):
        try:
            m = __import__(mod)
            versions[pkg] = getattr(m, "__version__", "installed")
        except ImportError:
            missing.append(pkg)

    detail = {
        "python": platform.python_version(),
        "arch": "64-bit" if is_64 else "32-bit",
        "executable": sys.executable,
        "packages": versions,
        "missing": missing,
    }
    if ver < (3, 10) or not is_64:
        return CheckResult(
            id="python_env",
            layer="L3: Control Plane",
            status="fail",
            summary=f"Python {platform.python_version()} ({detail['arch']}) unsupported; need 64-bit Python 3.10+",
            detail=detail,
            fix_cmd="Install 64-bit Python 3.10+ and run: python.exe -X utf8 -m pip install -r agentpod/requirements.txt",
        )
    if missing:
        return CheckResult(
            id="python_env",
            layer="L3: Control Plane",
            status="fail",
            summary=f"Missing Python packages: {', '.join(missing)}",
            detail=detail,
            fix_cmd="python.exe -X utf8 -m pip install -r agentpod/requirements.txt",
        )
    return CheckResult(
        id="python_env",
        layer="L3: Control Plane",
        status="pass",
        summary=f"Python {platform.python_version()} (64-bit) with Pillow & websockets",
        detail=detail,
    )


def check_sandboxie_service(install_dir: Path = DEFAULT_SBIE_DIR) -> CheckResult:
    start_exe = install_dir / "Start.exe"
    svc_state = "UNKNOWN"
    try:
        out = subprocess.check_output(
            ["sc.exe", "query", "SbieSvc"],
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        m = re.search(r"STATE\s*:\s*\d+\s+(\w+)", out)
        if m:
            svc_state = m.group(1)
    except Exception as e:
        svc_state = f"ERROR ({e})"

    detail = {
        "install_dir": str(install_dir),
        "start_exe_exists": start_exe.is_file(),
        "sbiesvc_state": svc_state,
    }
    if not start_exe.is_file():
        return CheckResult(
            id="sandboxie_install",
            layer="L1: Sandbox Core",
            status="fail",
            summary=f"Sandboxie-Plus not found at {install_dir}",
            detail=detail,
            fix_cmd="Install Sandboxie-Plus x64 (https://github.com/sandboxie-plus/Sandboxie/releases)",
        )
    if svc_state != "RUNNING":
        return CheckResult(
            id="sandboxie_install",
            layer="L1: Sandbox Core",
            status="fail",
            summary=f"SbieSvc service is {svc_state} (expected RUNNING)",
            detail=detail,
            fix_cmd="Start-Service SbieSvc  # run in Admin PowerShell",
        )
    return CheckResult(
        id="sandboxie_install",
        layer="L1: Sandbox Core",
        status="pass",
        summary=f"Sandboxie-Plus installed & SbieSvc RUNNING",
        detail=detail,
    )


def check_sbiedll_abi_v2(install_dir: Path = DEFAULT_SBIE_DIR) -> CheckResult:
    deployed_x64 = install_dir / "SbieDll.dll"
    deployed_x86 = install_dir / "32" / "SbieDll.dll"
    built_x64 = REPO_ROOT / "Sandboxie" / "Bin" / "x64" / "SbieRelease" / "SbieDll.dll"
    built_x86 = REPO_ROOT / "Sandboxie" / "Bin" / "Win32" / "SbieRelease" / "SbieDll.dll"

    x64_abi = _has_abi_v2_markers(deployed_x64)
    x86_abi = _has_abi_v2_markers(deployed_x86)
    x64_hash = _sha256_short(deployed_x64)
    x86_hash = _sha256_short(deployed_x86)
    built_x64_hash = _sha256_short(built_x64)
    built_x86_hash = _sha256_short(built_x86)

    detail = {
        "deployed_x64": {"path": str(deployed_x64), "abi_v2": x64_abi, "sha256_12": x64_hash},
        "deployed_x86": {"path": str(deployed_x86), "abi_v2": x86_abi, "sha256_12": x86_hash},
        "built_x64_sha256_12": built_x64_hash,
        "built_x86_sha256_12": built_x86_hash,
    }
    deploy_cmd = f'powershell -ExecutionPolicy Bypass -File "{REPO_ROOT / "agentpod_tools" / "deploy_sbiedll.ps1"}" -PodCount 8'

    if not x64_abi:
        return CheckResult(
            id="sbiedll_abi_v2",
            layer="L1: Sandbox Core",
            status="fail",
            summary="Deployed x64 SbieDll.dll is missing AgentPod ABI v2 hooks (stock Sandboxie DLL?)",
            detail=detail,
            fix_cmd=deploy_cmd if built_x64.is_file() else f'powershell -ExecutionPolicy Bypass -File "{REPO_ROOT / "agentpod_tools" / "build_all.ps1"}"',
        )
    if not x86_abi:
        return CheckResult(
            id="sbiedll_abi_v2",
            layer="L1: Sandbox Core",
            status="warn",
            summary="x64 SbieDll.dll is ABI v2, but 32-bit WOW64 SbieDll.dll is missing ABI v2",
            detail=detail,
            fix_cmd=deploy_cmd,
        )
    out_of_sync = (
        (built_x64_hash and built_x64_hash != x64_hash)
        or (built_x86_hash and built_x86_hash != x86_hash)
    )
    if out_of_sync:
        return CheckResult(
            id="sbiedll_abi_v2",
            layer="L1: Sandbox Core",
            status="warn",
            summary="Deployed SbieDll.dll differs from local build output (re-deploy recommended)",
            detail=detail,
            fix_cmd=deploy_cmd,
        )
    return CheckResult(
        id="sbiedll_abi_v2",
        layer="L1: Sandbox Core",
        status="pass",
        summary=f"AgentPod ABI v2 SbieDll.dll deployed (x64={x64_hash}, Win32={x86_hash})",
        detail=detail,
    )


def check_sandboxie_ini(ini_path: Path = DEFAULT_INI_PATH) -> CheckResult:
    deploy_cmd = f'powershell -ExecutionPolicy Bypass -File "{REPO_ROOT / "agentpod_tools" / "deploy_sbiedll.ps1"}" -PodCount 8'
    if not ini_path.is_file():
        return CheckResult(
            id="sandboxie_ini",
            layer="L1: Sandbox Core",
            status="fail",
            summary=f"Sandboxie.ini not found at {ini_path}",
            detail={"path": str(ini_path)},
            fix_cmd=deploy_cmd,
        )
    try:
        text = _read_text_auto(ini_path)
    except OSError as e:
        return CheckResult(
            id="sandboxie_ini",
            layer="L1: Sandbox Core",
            status="fail",
            summary=f"Cannot read {ini_path}: {e}",
            detail={"path": str(ini_path), "error": str(e)},
        )

    boxes = sorted(set(re.findall(r"^\[(AgentPod_\d+)\]", text, flags=re.MULTILINE)))
    has_open_clip_n = bool(re.search(r"^\s*OpenClipboard\s*=\s*n\b", text, flags=re.MULTILINE | re.IGNORECASE))
    has_cfg = "_Cfg" in text and "SbieAgentPod_" in text
    has_state = "_State" in text
    has_mtx = "_ClipMtx" in text

    detail = {
        "path": str(ini_path),
        "agentpod_boxes": boxes,
        "box_count": len(boxes),
        "open_clipboard_isolated": has_open_clip_n,
        "abi_v2_ipc_rules": {"cfg": has_cfg, "state": has_state, "clip_mtx": has_mtx},
    }
    if not boxes:
        return CheckResult(
            id="sandboxie_ini",
            layer="L1: Sandbox Core",
            status="fail",
            summary="No [AgentPod_N] sections found in Sandboxie.ini",
            detail=detail,
            fix_cmd=deploy_cmd,
        )
    if not (has_cfg and has_state and has_mtx) or not has_open_clip_n:
        return CheckResult(
            id="sandboxie_ini",
            layer="L1: Sandbox Core",
            status="fail",
            summary="Sandboxie.ini is missing ABI v2 OpenIpcPath (_Cfg/_State/_ClipMtx) or OpenClipboard=n",
            detail=detail,
            fix_cmd=deploy_cmd,
        )
    return CheckResult(
        id="sandboxie_ini",
        layer="L1: Sandbox Core",
        status="pass",
        summary=f"{len(boxes)} [AgentPod_N] boxes configured with ABI v2 IPC & OpenClipboard=n",
        detail=detail,
    )


def _enum_monitors() -> list[dict[str, Any]]:
    user32 = ctypes.windll.user32

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("rcMonitor", wt.RECT),
            ("rcWork", wt.RECT),
            ("dwFlags", wt.DWORD),
            ("szDevice", wt.WCHAR * 32),
        ]

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [
            ("cb", wt.DWORD),
            ("DeviceName", wt.WCHAR * 32),
            ("DeviceString", wt.WCHAR * 128),
            ("StateFlags", wt.DWORD),
            ("DeviceID", wt.WCHAR * 128),
            ("DeviceKey", wt.WCHAR * 128),
        ]

    device_strings: dict[str, str] = {}
    i = 0
    while True:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(dd)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            break
        device_strings[dd.DeviceName] = dd.DeviceString
        i += 1

    monitors: list[dict[str, Any]] = []
    MONITORENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)

    def _cb(hmon, _hdc, _lprc, _data):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            w = mi.rcWork
            name = mi.szDevice
            monitors.append({
                "device": name,
                "adapter": device_strings.get(name, ""),
                "primary": bool(mi.dwFlags & 1),
                "rect": [r.left, r.top, r.right - r.left, r.bottom - r.top],
                "work": [w.left, w.top, w.right - w.left, w.bottom - w.top],
            })
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), 0)
    return monitors


def check_virtual_displays() -> CheckResult:
    try:
        monitors = _enum_monitors()
    except Exception as e:
        return CheckResult(
            id="virtual_displays",
            layer="L2: Virtual Display",
            status="fail",
            summary=f"Failed to enumerate displays: {e}",
            detail={"error": str(e)},
        )

    secondary = [m for m in monitors if not m["primary"]]
    vdd = [m for m in secondary if "idd" in m["adapter"].lower() or "virtual" in m["adapter"].lower() or "usbmmidd" in m["adapter"].lower()]
    detail = {
        "total_monitors": len(monitors),
        "secondary_monitors": len(secondary),
        "virtual_monitors_detected": len(vdd),
        "monitors": monitors,
    }
    if not secondary:
        return CheckResult(
            id="virtual_displays",
            layer="L2: Virtual Display",
            status="fail",
            summary="Only 1 (primary) monitor active; AgentPod needs at least 1 virtual/secondary monitor",
            detail=detail,
            fix_cmd="Install Amyuni usbmmidd_v2 and run: python.exe -X utf8 agentpod_tools/virtual_display.py set 1 --width 3840 --height 2160",
        )
    res_desc = ", ".join(f"{m['device']} {m['rect'][2]}x{m['rect'][3]}" for m in secondary)
    return CheckResult(
        id="virtual_displays",
        layer="L2: Virtual Display",
        status="pass",
        summary=f"{len(secondary)} secondary display(s) active ({res_desc})",
        detail=detail,
    )


def check_native_dll(
    check_id: str,
    layer: str,
    rel_path: str,
    required_exports: tuple[str, ...],
    build_script: str,
) -> CheckResult:
    dll_path = REPO_ROOT / rel_path
    build_cmd = f'"{REPO_ROOT / build_script}"'
    if not dll_path.is_file():
        return CheckResult(
            id=check_id,
            layer=layer,
            status="fail",
            summary=f"Native DLL not built: {rel_path}",
            detail={"path": str(dll_path)},
            fix_cmd=build_cmd,
        )
    try:
        lib = ctypes.WinDLL(str(dll_path))
        missing = [fn for fn in required_exports if not hasattr(lib, fn)]
    except OSError as e:
        return CheckResult(
            id=check_id,
            layer=layer,
            status="fail",
            summary=f"Failed to load {dll_path.name}: {e}",
            detail={"path": str(dll_path), "error": str(e)},
            fix_cmd=build_cmd,
        )
    if missing:
        return CheckResult(
            id=check_id,
            layer=layer,
            status="fail",
            summary=f"{dll_path.name} loaded but missing exports: {', '.join(missing)}",
            detail={"path": str(dll_path), "missing_exports": missing},
            fix_cmd=build_cmd,
        )
    return CheckResult(
        id=check_id,
        layer=layer,
        status="pass",
        summary=f"{dll_path.name} loaded (sha256={_sha256_short(dll_path)}, {len(required_exports)} exports verified)",
        detail={"path": str(dll_path), "sha256_12": _sha256_short(dll_path), "exports": list(required_exports)},
    )


def check_antigravity_plugin() -> CheckResult:
    src_manifest = REPO_ROOT / "agentpod_plugin" / "plugin.json"
    dst_root = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".gemini" / "config" / "plugins" / "antigravity-agentpod"
    dst_manifest = dst_root / "plugin.json"
    install_cmd = f'powershell -ExecutionPolicy Bypass -File "{REPO_ROOT / "agentpod_tools" / "install_plugin.ps1"}"'

    src_ver = None
    if src_manifest.is_file():
        try:
            src_ver = json.loads(src_manifest.read_text(encoding="utf-8")).get("version")
        except Exception:
            pass

    if not dst_manifest.is_file():
        return CheckResult(
            id="antigravity_plugin",
            layer="L4: Sidecar & MCP",
            status="warn",
            summary=f"Antigravity plugin not installed at {dst_root}",
            detail={"target": str(dst_root), "repo_version": src_ver},
            fix_cmd=install_cmd,
        )

    dst_ver = None
    try:
        dst_ver = json.loads(dst_manifest.read_text(encoding="utf-8")).get("version")
    except Exception:
        pass

    src_hash = _sha256_short(src_manifest)
    dst_hash = _sha256_short(dst_manifest)
    detail = {
        "target": str(dst_root),
        "installed_version": dst_ver,
        "repo_version": src_ver,
        "manifest_in_sync": src_hash == dst_hash,
    }
    if src_hash and dst_hash and src_hash != dst_hash:
        return CheckResult(
            id="antigravity_plugin",
            layer="L4: Sidecar & MCP",
            status="warn",
            summary=f"Installed plugin manifest differs from repo (installed={dst_ver}, repo={src_ver})",
            detail=detail,
            fix_cmd=install_cmd,
        )
    return CheckResult(
        id="antigravity_plugin",
        layer="L4: Sidecar & MCP",
        status="pass",
        summary=f"Antigravity plugin v{dst_ver or '?'} installed and synced",
        detail=detail,
    )


def check_daemon_health(base_url: str = "http://127.0.0.1:48380") -> CheckResult:
    port = extract_port_from_url(base_url, 48380)
    tok = load_token(port)
    headers = {"Authorization": f"Bearer {tok}"} if tok else {}
    url = base_url.rstrip("/") + "/pool"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        pods = data.get("active_pods", data.get("pods", []))
        slots = data.get("slots", [])
        return CheckResult(
            id="daemon_health",
            layer="L4: Sidecar & MCP",
            status="pass",
            summary=f"Daemon reachable at {base_url} (slots={len(slots)}, active_pods={len(pods) if isinstance(pods, list) else pods})",
            detail={"url": base_url, "token_present": bool(tok), "slots": len(slots)},
        )
    except urllib.error.HTTPError as e:
        return CheckResult(
            id="daemon_health",
            layer="L4: Sidecar & MCP",
            status="warn",
            summary=f"Daemon responded HTTP {e.code} at {base_url} (auth token mismatch?)",
            detail={"url": base_url, "http_code": e.code, "token_present": bool(tok)},
            fix_cmd="Restart AgentPod Daemon or Antigravity Sidecar",
        )
    except Exception as e:
        return CheckResult(
            id="daemon_health",
            layer="L4: Sidecar & MCP",
            status="warn",
            summary=f"Daemon not running at {base_url} (starts on demand via Sidecar/MCP)",
            detail={"url": base_url, "reason": str(e)},
            fix_cmd="python.exe -X utf8 -m agentpod.cli daemon",
        )


def run_doctor(base_url: str = "http://127.0.0.1:48380") -> dict[str, Any]:
    checks = [
        check_sandboxie_service(),
        check_sbiedll_abi_v2(),
        check_sandboxie_ini(),
        check_virtual_displays(),
        check_native_dll(
            check_id="native_dxgi_dll",
            layer="L2: Virtual Display",
            rel_path=r"agentpod\native\agentpod_dxgi.dll",
            required_exports=("dxgi_create", "dxgi_destroy", "dxgi_poll_frame", "dxgi_capture_tile_jpeg"),
            build_script=r"agentpod_tools\build_dxgi.cmd",
        ),
        check_native_dll(
            check_id="native_uia_dll",
            layer="L3: Control Plane",
            rel_path=r"agentpod\native\agentpod_uia.dll",
            required_exports=("uia_session_create", "uia_session_destroy", "uia_snapshot_json", "uia_act_ref", "uia_fill_ref"),
            build_script=r"agentpod_tools\build_uia.cmd",
        ),
        check_python_env(),
        check_antigravity_plugin(),
        check_daemon_health(base_url),
    ]
    counts = {
        "pass": sum(1 for c in checks if c.status == "pass"),
        "warn": sum(1 for c in checks if c.status == "warn"),
        "fail": sum(1 for c in checks if c.status == "fail"),
    }
    return {
        "ok": counts["fail"] == 0,
        "counts": counts,
        "checks": [asdict(c) for c in checks],
    }


def format_report(report: dict[str, Any]) -> str:
    lines = ["=== AgentPod Environment Doctor ==="]
    for c in report["checks"]:
        tag = {"pass": "[PASS]", "warn": "[WARN]", "fail": "[FAIL]"}[c["status"]]
        lines.append(f"{tag} ({c['layer']}) {c['id']}: {c['summary']}")
        if c.get("fix_cmd") and c["status"] != "pass":
            lines.append(f"       Fix: {c['fix_cmd']}")
    cnt = report["counts"]
    status_line = "READY" if report["ok"] else "ACTION REQUIRED"
    lines.append(f"--- Summary: {status_line} (pass={cnt['pass']}, warn={cnt['warn']}, fail={cnt['fail']}) ---")
    return "\n".join(lines)
