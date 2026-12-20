"""
HostPod: Unsandboxed Host-Desktop backend for AgentPod (v0.2 Host Mode).
Implements the same public interface as AgentPod (pod.py) so server.py, ws_stream.py,
mcp_server.py, cli.py, DXGI 60 FPS capture, and Native C++ UIA work seamlessly
without modifying Sandboxie SbieDll.dll or pod.py.

Intended strictly for tasks that cannot run inside a sandbox:
  - Installing Windows software / drivers / system settings
  - Operating MSIX Store apps, hardware dongles, or sandbox-incompatible desktop apps
  - Attaching to already-open host windows and optionally dispatching them to a virtual monitor
"""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import io
import os
import subprocess
import threading
import time
from typing import Optional

from PIL import Image, ImageGrab

from .display_pool import TileSlot, list_active_displays
from .shm import parse_hotkey
from .uia_engine import PodUiaSession, compute_uia_diff, draw_som_overlay

user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

GW_OWNER = 4
HWND_TOP = 0
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12

# ---------------------------------------------------------------------------
# Win32 SendInput structures (exact 64-bit/32-bit ABI alignment)
# ---------------------------------------------------------------------------
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
SW_RESTORE = 9
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUT_UNION),
    ]


_SendInput = user32.SendInput
_SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_SendInput.restype = wintypes.UINT

_GetCursorPos = user32.GetCursorPos
_GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_GetCursorPos.restype = wintypes.BOOL

_GetSystemMetrics = user32.GetSystemMetrics
_GetSystemMetrics.argtypes = [ctypes.c_int]
_GetSystemMetrics.restype = ctypes.c_int

_OpenClipboard = user32.OpenClipboard
_OpenClipboard.argtypes = [wintypes.HWND]
_OpenClipboard.restype = wintypes.BOOL
_CloseClipboard = user32.CloseClipboard
_CloseClipboard.argtypes = []
_CloseClipboard.restype = wintypes.BOOL
_EmptyClipboard = user32.EmptyClipboard
_EmptyClipboard.argtypes = []
_EmptyClipboard.restype = wintypes.BOOL
_GetClipboardData = user32.GetClipboardData
_GetClipboardData.argtypes = [wintypes.UINT]
_GetClipboardData.restype = wintypes.HANDLE
_SetClipboardData = user32.SetClipboardData
_SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_SetClipboardData.restype = wintypes.HANDLE

_GlobalAlloc = _kernel32.GlobalAlloc
_GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_GlobalAlloc.restype = wintypes.HGLOBAL
_GlobalLock = _kernel32.GlobalLock
_GlobalLock.argtypes = [wintypes.HGLOBAL]
_GlobalLock.restype = ctypes.c_void_p
_GlobalUnlock = _kernel32.GlobalUnlock
_GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_GlobalUnlock.restype = wintypes.BOOL
_GlobalFree = _kernel32.GlobalFree
_GlobalFree.argtypes = [wintypes.HGLOBAL]
_GlobalFree.restype = wintypes.HGLOBAL

_EXCLUDED_CLASSES = {
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Progman",
    "WorkerW",
    "Windows.UI.Core.CoreWindow",
    "IslandWindow",
}

_EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24,  # PgUp, PgDn, End, Home
    0x25, 0x26, 0x27, 0x28,  # Arrows
    0x2D, 0x2E,              # Ins, Del
    0x5B, 0x5C,              # LWin, RWin
    0xA3, 0xA5,              # RCtrl, RAlt
}

_PHYSICAL_MOUSE_COLLISION_PX = 80
_PHYSICAL_MOUSE_GUARD_WINDOW_SEC = 15.0


def _to_abs_virtual_coords(x: int, y: int) -> tuple[int, int]:
    vx = _GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = _GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(1, _GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = max(1, _GetSystemMetrics(SM_CYVIRTUALSCREEN))
    ax = int(round(((x - vx) * 65535.0) / max(1, vw - 1)))
    ay = int(round(((y - vy) * 65535.0) / max(1, vh - 1)))
    return max(0, min(65535, ax)), max(0, min(65535, ay))


def _send_inputs(items: list[INPUT]) -> int:
    if not items:
        return 0
    arr = (INPUT * len(items))(*items)
    return int(_SendInput(len(items), arr, ctypes.sizeof(INPUT)))


def _make_mouse_input(x: int, y: int, flags: int, mouse_data: int = 0) -> INPUT:
    ax, ay = _to_abs_virtual_coords(x, y)
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(
        dx=ax,
        dy=ay,
        mouseData=mouse_data & 0xFFFFFFFF,
        dwFlags=flags | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        time=0,
        dwExtraInfo=0,
    )
    return inp


def _make_key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    if vk in _EXTENDED_VKS and not (flags & KEYEVENTF_UNICODE):
        flags |= KEYEVENTF_EXTENDEDKEY
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def _get_physical_cursor() -> tuple[int, int]:
    pt = wintypes.POINT()
    if _GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return (0, 0)


def _parse_hwnd(hwnd: int | str | None) -> int:
    if hwnd is None:
        return 0
    if isinstance(hwnd, int):
        return hwnd
    s = str(hwnd).strip()
    return int(s, 16) if s.lower().startswith("0x") else int(s)


def _get_window_text(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _get_class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def resolve_host_slot(monitor: str | None = None, pod_id: str = "host") -> tuple[TileSlot, str]:
    """Resolve a TileSlot for Host Mode (default: primary physical monitor)."""
    displays = list_active_displays()
    if not displays:
        raise RuntimeError("No active Windows displays detected")

    chosen = None
    target_label = "primary"
    if monitor:
        m_low = monitor.strip().lower()
        if m_low == "primary":
            chosen = next((d for d in displays if d["primary"]), displays[0])
            target_label = "primary"
        elif m_low == "virtual":
            chosen = next((d for d in displays if d["is_virtual"] and not d["primary"]), None)
            if chosen is None:
                raise RuntimeError("No active virtual monitor found for monitor='virtual'")
            target_label = "virtual"
        else:
            chosen = next((d for d in displays if d["name"].lower() == m_low), None)
            if chosen is None:
                names = [d["name"] for d in displays]
                raise ValueError(f"Monitor {monitor!r} not found. Active displays: {names}")
            target_label = chosen["name"]
    else:
        chosen = next((d for d in displays if d["primary"]), displays[0])
        target_label = "primary"

    w = int(chosen["w"])
    h = int(chosen["h"])
    if target_label == "virtual":
        w = min(w, 1920)
        h = min(h, 1056)

    slot = TileSlot(
        slot_id=f"HOST_{target_label.replace(chr(92), '').replace('.', '')}",
        monitor_name=chosen["name"],
        x=int(chosen["x"]),
        y=int(chosen["y"]),
        w=w,
        h=h,
        assigned_pod=pod_id,
    )
    return slot, target_label


class HostPod:
    """
    Unsandboxed Host-Desktop control session sharing AgentPod's DXGI/UIA/Sidecar/MCP pipeline.
    """

    def __init__(
        self,
        pod_id: str = "host",
        monitor: str | None = None,
        slot: TileSlot | None = None,
    ):
        self.mode = "host"
        self.pod_id = pod_id
        self.box_name = "HOST"
        if slot is not None:
            self.slot = slot
            self.host_target = monitor or slot.monitor_name
        else:
            self.slot, self.host_target = resolve_host_slot(monitor=monitor, pod_id=pod_id)

        self.work_dir = os.path.expanduser("~")
        self.sandbox_root = ""
        self.created_at = time.time()

        self._lock = threading.RLock()
        self._closed = False
        self._human_locked = False
        self._last_human_input_at = 0.0
        self._last_ai_cursor: Optional[tuple[int, int]] = None
        self._last_ai_ts: float = 0.0
        self._attached_hwnd: int = 0
        self._launched_pids: list[int] = []
        self._uia_session = PodUiaSession()
        self._last_uia_snap: Optional[dict] = None
        self._last_uia_windows: list[dict] = []
        self._last_uia_nodes: list[dict] = []

    # ------------------------------------------------------------------
    # Safety guard: Human Takeover & Physical Mouse Collision Detection
    # ------------------------------------------------------------------
    def set_human_lock(self, locked: bool) -> dict:
        with self._lock:
            self._human_locked = bool(locked)
            if not self._human_locked:
                self._last_ai_cursor = None
                self._last_ai_ts = 0.0
            return {
                "ok": True,
                "pod_id": self.pod_id,
                "mode": self.mode,
                "human_locked": self._human_locked,
            }

    def _check_input_allowed(self, source: str, check_cursor_collision: bool = False):
        if self._closed:
            raise RuntimeError(f"HostPod {self.pod_id!r} is closed")
        if source == "human":
            self._last_human_input_at = time.time()
            self._last_ai_cursor = None
            return
        if self._human_locked:
            raise RuntimeError(
                "PAUSED_BY_HUMAN: Host Mode is locked by human takeover. "
                "Release takeover in Sidecar before resuming AI input."
            )
        if check_cursor_collision and self._last_ai_cursor is not None:
            if (time.time() - self._last_ai_ts) <= _PHYSICAL_MOUSE_GUARD_WINDOW_SEC:
                cx, cy = _get_physical_cursor()
                lx, ly = self._last_ai_cursor
                if abs(cx - lx) > _PHYSICAL_MOUSE_COLLISION_PX or abs(cy - ly) > _PHYSICAL_MOUSE_COLLISION_PX:
                    self._human_locked = True
                    raise RuntimeError(
                        f"PAUSED_BY_HUMAN: Physical mouse moved by human ({lx},{ly})->({cx},{cy}); "
                        "Host Mode AI input paused automatically to prevent cursor fighting."
                    )

    def _record_ai_cursor(self, x: int, y: int, source: str):
        if source != "human":
            self._last_ai_cursor = (int(x), int(y))
            self._last_ai_ts = time.time()

    # ------------------------------------------------------------------
    # Info & Window Enumeration
    # ------------------------------------------------------------------
    def _is_self_window(self, title: str) -> bool:
        t = title.lower()
        return ("antigravity" in t and "agentpod" in t) or t.strip() == "agentpod"

    def list_windows(self, all_monitors: bool = False) -> list[dict]:
        sx, sy, sw, sh = self.slot.rect()
        sr, sb = sx + sw, sy + sh
        results: list[dict] = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            if user32.IsIconic(hwnd):
                return True
            cls = _get_class_name(hwnd)
            if cls in _EXCLUDED_CLASSES:
                return True
            rect = wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w < 30 or h < 20:
                return True
            title = _get_window_text(hwnd)
            if not title and user32.GetWindow(hwnd, GW_OWNER):
                return True
            if self._is_self_window(title):
                return True

            cx = (rect.left + rect.right) // 2
            cy = (rect.top + rect.bottom) // 2
            if not all_monitors:
                if not (sx <= cx < sr and sy <= cy < sb):
                    return True

            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            results.append({
                "hwnd": hex(hwnd),
                "hwnd_int": int(hwnd),
                "pid": int(pid.value),
                "title": title,
                "class": cls,
                "rect": [rect.left, rect.top, rect.right, rect.bottom],
                "width": w,
                "height": h,
            })
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return results

    def info(self) -> dict:
        if self._closed:
            raise RuntimeError(f"HostPod {self.pod_id!r} is closed")
        wins = self.list_windows()
        cx, cy = _get_physical_cursor()
        fg = int(user32.GetForegroundWindow() or 0)
        return {
            "pod_id": self.pod_id,
            "mode": self.mode,
            "host_target": self.host_target,
            "box_name": self.box_name,
            "slot": self.slot.to_dict(),
            "work_dir": self.work_dir,
            "sandbox_root": "",
            "human_locked": self._human_locked,
            "human_active": (time.time() - self._last_human_input_at) < 3.0,
            "created_at": self.created_at,
            "window_count": len(wins),
            "fg_hwnd": hex(fg),
            "attached_hwnd": hex(self._attached_hwnd) if self._attached_hwnd else "0x0",
            "launched_pids": list(self._launched_pids),
            "cursor": [cx, cy],
            "clipboard_len": 0,
            "windows": wins[:12],
        }

    # ------------------------------------------------------------------
    # App Launch, Window Focus, Dispatch & Graceful Close
    # ------------------------------------------------------------------
    def _resolve_target_hwnd(self, hwnd: int | str | None = None) -> int:
        h = _parse_hwnd(hwnd)
        if h and user32.IsWindow(h):
            return h
        if self._attached_hwnd and user32.IsWindow(self._attached_hwnd):
            return self._attached_hwnd
        wins = self.list_windows()
        if wins:
            return wins[0]["hwnd_int"]
        return int(user32.GetForegroundWindow() or 0)

    def focus_window(self, hwnd: int | str) -> dict:
        h = _parse_hwnd(hwnd)
        if not h or not user32.IsWindow(h):
            raise ValueError(f"Invalid HWND: {hwnd}")
        if user32.IsIconic(h):
            user32.ShowWindow(h, SW_RESTORE)
        fg = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        tgt_tid = user32.GetWindowThreadProcessId(h, None)
        cur_tid = _kernel32.GetCurrentThreadId()
        attached_fg = False
        attached_tgt = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if tgt_tid and tgt_tid != cur_tid:
                attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
            user32.BringWindowToTop(h)
            user32.SetForegroundWindow(h)
        finally:
            if attached_tgt:
                user32.AttachThreadInput(cur_tid, tgt_tid, False)
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        self._attached_hwnd = h
        return {"ok": True, "hwnd": hex(h), "title": _get_window_text(h)}

    def dispatch_to_virtual(self, hwnd: int | str) -> dict:
        """Move an existing host window onto an active virtual monitor (Desktop Cockpit pattern)."""
        h = _parse_hwnd(hwnd)
        if not h or not user32.IsWindow(h):
            raise ValueError(f"Invalid HWND: {hwnd}")
        displays = list_active_displays()
        vmon = next((d for d in displays if d["is_virtual"] and not d["primary"]), None)
        if not vmon:
            raise RuntimeError("No active virtual monitor available for dispatch_to_virtual")
        if user32.IsIconic(h):
            user32.ShowWindow(h, SW_RESTORE)
        sx, sy = int(vmon["x"]), int(vmon["y"])
        w = min(1920, int(vmon["w"]))
        ht = min(1056, int(vmon["h"]))
        # Apply SetWindowPos twice so post-WM_DPICHANGED resize snaps back to full tile size
        user32.SetWindowPos(h, HWND_TOP, sx, sy, w, ht, SWP_NOACTIVATE)
        time.sleep(0.15)
        user32.SetWindowPos(h, HWND_TOP, sx, sy, w, ht, SWP_NOACTIVATE)
        self._attached_hwnd = h
        return {
            "ok": True,
            "hwnd": hex(h),
            "monitor": vmon["name"],
            "rect": [sx, sy, w, ht],
        }

    def restore_to_primary(self, hwnd: int | str) -> dict:
        """Move a host window back onto the primary physical monitor."""
        h = _parse_hwnd(hwnd)
        if not h or not user32.IsWindow(h):
            raise ValueError(f"Invalid HWND: {hwnd}")
        displays = list_active_displays()
        pmon = next((d for d in displays if d["primary"]), displays[0])
        if user32.IsIconic(h):
            user32.ShowWindow(h, SW_RESTORE)
        rect = wintypes.RECT()
        user32.GetWindowRect(h, ctypes.byref(rect))
        cur_w = max(400, min(rect.right - rect.left, int(pmon["w"]) - 120))
        cur_h = max(300, min(rect.bottom - rect.top, int(pmon["h"]) - 120))
        nx = int(pmon["x"]) + 60
        ny = int(pmon["y"]) + 60
        user32.SetWindowPos(h, HWND_TOP, nx, ny, cur_w, cur_h, 0)
        user32.SetForegroundWindow(h)
        return {
            "ok": True,
            "hwnd": hex(h),
            "monitor": pmon["name"],
            "rect": [nx, ny, cur_w, cur_h],
        }

    def close_window(self, hwnd: int | str, force: bool = False, timeout_ms: int = 2500) -> dict:
        """Two-stage graceful close (WM_CLOSE -> wait -> optional force terminate)."""
        h = _parse_hwnd(hwnd)
        if not h or not user32.IsWindow(h):
            return {"ok": False, "error": f"Window {hwnd} not found"}
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        user32.PostMessageW(h, WM_CLOSE, 0, 0)

        deadline = time.time() + max(0.2, timeout_ms / 1000.0)
        while time.time() < deadline:
            if not user32.IsWindow(h):
                if self._attached_hwnd == h:
                    self._attached_hwnd = 0
                return {"ok": True, "hwnd": hex(h), "pid": int(pid.value), "forced": False}
            time.sleep(0.1)

        if force and pid.value:
            subprocess.run(
                ["taskkill", "/PID", str(pid.value), "/F"],
                capture_output=True,
                timeout=5,
            )
            if self._attached_hwnd == h:
                self._attached_hwnd = 0
            return {"ok": True, "hwnd": hex(h), "pid": int(pid.value), "forced": True}

        return {
            "ok": False,
            "hwnd": hex(h),
            "pid": int(pid.value),
            "forced": False,
            "error": "Window did not close within timeout (pass force=true to terminate)",
        }

    def launch(self, exe: str, args: list[str] | None = None, wait_window_sec: float = 3.0) -> dict:
        if self._closed:
            raise RuntimeError(f"HostPod {self.pod_id!r} is closed")
        before = {w["hwnd_int"] for w in self.list_windows(all_monitors=True)}
        cmd = [exe] + list(args or [])
        proc = subprocess.Popen(cmd, close_fds=True)
        self._launched_pids.append(proc.pid)

        new_win = None
        deadline = time.time() + max(0.5, wait_window_sec)
        while time.time() < deadline:
            time.sleep(0.25)
            for w in self.list_windows(all_monitors=True):
                if w["hwnd_int"] not in before and (w["pid"] == proc.pid or w["title"]):
                    new_win = w
                    break
            if new_win:
                break

        if new_win:
            self._attached_hwnd = new_win["hwnd_int"]
            if self.host_target == "virtual":
                sx, sy, sw, sh = self.slot.rect()
                user32.SetWindowPos(
                    new_win["hwnd_int"], HWND_TOP, sx, sy, min(sw, 1920), min(sh, 1056), SWP_NOACTIVATE
                )
        return {
            "ok": True,
            "mode": self.mode,
            "launcher_pid": proc.pid,
            "exe": exe,
            "new_window": new_win,
        }

    def launch_chrome(
        self,
        url: str = "about:blank",
        profile_name: str = "default",
        import_host_profile: bool = False,
        host_profile: str = "Default",
        force_reimport: bool = False,
        extra_args: list[str] | None = None,
        wait_window_sec: float = 8.0,
    ) -> dict:
        exe = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        if not os.path.exists(exe):
            exe = r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
        args = ["--new-window", url] + list(extra_args or [])
        return self.launch(exe=exe, args=args, wait_window_sec=wait_window_sec)

    def launch_firefox(
        self,
        url: str = "about:blank",
        profile_name: str = "default",
        import_host_profile: bool = False,
        host_profile: str = "",
        force_reimport: bool = False,
        wait_window_sec: float = 8.0,
    ) -> dict:
        exe = r"C:\Program Files\Mozilla Firefox\firefox.exe"
        return self.launch(exe=exe, args=["-new-window", url], wait_window_sec=wait_window_sec)

    # ------------------------------------------------------------------
    # Coordinate Conversion & Native SendInput Mouse / Keyboard
    # ------------------------------------------------------------------
    def _uv_to_screen(self, u: float, v: float, hwnd: int | str | None = None, coord_space: str = "pod") -> tuple[int, int]:
        u = max(0.0, min(1.0, float(u)))
        v = max(0.0, min(1.0, float(v)))
        if coord_space == "window" and hwnd:
            h = _parse_hwnd(hwnd)
            rect = wintypes.RECT()
            if h and user32.GetWindowRect(h, ctypes.byref(rect)):
                w = max(1, rect.right - rect.left)
                ht = max(1, rect.bottom - rect.top)
                return int(round(rect.left + u * w)), int(round(rect.top + v * ht))
        sx, sy, sw, sh = self.slot.rect()
        return int(round(sx + u * sw)), int(round(sy + v * sh))

    def move(
        self,
        u: float,
        v: float,
        hwnd: int | str | None = None,
        coord_space: str = "pod",
        modifiers: dict | None = None,
        source: str = "agent",
    ) -> dict:
        with self._lock:
            self._check_input_allowed(source, check_cursor_collision=(source != "human"))
            x, y = self._uv_to_screen(u, v, hwnd=hwnd, coord_space=coord_space)
            _send_inputs([_make_mouse_input(x, y, MOUSEEVENTF_MOVE)])
            self._record_ai_cursor(x, y, source)
            return {"ok": True, "mode": self.mode, "screen": [x, y]}

    def mouse_down(
        self,
        u: float,
        v: float,
        button: str = "left",
        hwnd: int | str | None = None,
        coord_space: str = "pod",
        modifiers: dict | None = None,
        source: str = "agent",
    ) -> dict:
        btn_flag = {
            "left": MOUSEEVENTF_LEFTDOWN,
            "right": MOUSEEVENTF_RIGHTDOWN,
            "middle": MOUSEEVENTF_MIDDLEDOWN,
        }.get(button, MOUSEEVENTF_LEFTDOWN)
        with self._lock:
            self._check_input_allowed(source, check_cursor_collision=(source != "human"))
            x, y = self._uv_to_screen(u, v, hwnd=hwnd, coord_space=coord_space)
            _send_inputs([
                _make_mouse_input(x, y, MOUSEEVENTF_MOVE),
                _make_mouse_input(x, y, btn_flag),
            ])
            self._record_ai_cursor(x, y, source)
            return {"ok": True, "mode": self.mode, "screen": [x, y], "button": button}

    def mouse_up(
        self,
        u: float,
        v: float,
        button: str = "left",
        hwnd: int | str | None = None,
        coord_space: str = "pod",
        modifiers: dict | None = None,
        source: str = "agent",
    ) -> dict:
        btn_flag = {
            "left": MOUSEEVENTF_LEFTUP,
            "right": MOUSEEVENTF_RIGHTUP,
            "middle": MOUSEEVENTF_MIDDLEUP,
        }.get(button, MOUSEEVENTF_LEFTUP)
        with self._lock:
            self._check_input_allowed(source, check_cursor_collision=False)
            x, y = self._uv_to_screen(u, v, hwnd=hwnd, coord_space=coord_space)
            _send_inputs([
                _make_mouse_input(x, y, MOUSEEVENTF_MOVE),
                _make_mouse_input(x, y, btn_flag),
            ])
            self._record_ai_cursor(x, y, source)
            return {"ok": True, "mode": self.mode, "screen": [x, y], "button": button}

    def click(
        self,
        u: float,
        v: float,
        button: str = "left",
        double: bool = False,
        hwnd: int | str | None = None,
        coord_space: str = "pod",
        modifiers: dict | None = None,
        source: str = "agent",
    ) -> dict:
        down_f, up_f = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        }.get(button, (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP))
        with self._lock:
            self._check_input_allowed(source, check_cursor_collision=(source != "human"))
            x, y = self._uv_to_screen(u, v, hwnd=hwnd, coord_space=coord_space)
            events = [
                _make_mouse_input(x, y, MOUSEEVENTF_MOVE),
                _make_mouse_input(x, y, down_f),
                _make_mouse_input(x, y, up_f),
            ]
            _send_inputs(events)
            if double:
                time.sleep(0.05)
                _send_inputs([
                    _make_mouse_input(x, y, down_f),
                    _make_mouse_input(x, y, up_f),
                ])
            self._record_ai_cursor(x, y, source)
            return {"ok": True, "mode": self.mode, "screen": [x, y], "button": button, "double": double}

    def drag(
        self,
        u1: float,
        v1: float,
        u2: float,
        v2: float,
        button: str = "left",
        steps: int = 10,
        duration: float = 0.25,
        hwnd: int | str | None = None,
        coord_space: str = "pod",
        source: str = "agent",
    ) -> dict:
        down_f, up_f = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        }.get(button, (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP))
        with self._lock:
            self._check_input_allowed(source, check_cursor_collision=(source != "human"))
            x1, y1 = self._uv_to_screen(u1, v1, hwnd=hwnd, coord_space=coord_space)
            x2, y2 = self._uv_to_screen(u2, v2, hwnd=hwnd, coord_space=coord_space)
            _send_inputs([_make_mouse_input(x1, y1, MOUSEEVENTF_MOVE), _make_mouse_input(x1, y1, down_f)])
            n = max(2, min(60, int(steps)))
            dt = max(0.005, float(duration) / n)
            for i in range(1, n + 1):
                t = i / n
                ix = int(round(x1 + (x2 - x1) * t))
                iy = int(round(y1 + (y2 - y1) * t))
                _send_inputs([_make_mouse_input(ix, iy, MOUSEEVENTF_MOVE)])
                time.sleep(dt)
            _send_inputs([_make_mouse_input(x2, y2, up_f)])
            self._record_ai_cursor(x2, y2, source)
            return {"ok": True, "mode": self.mode, "from": [x1, y1], "to": [x2, y2]}

    def wheel(
        self,
        u: float = 0.5,
        v: float = 0.5,
        delta: int = -120,
        hwnd: int | str | None = None,
        coord_space: str = "pod",
        modifiers: dict | None = None,
        source: str = "agent",
    ) -> dict:
        with self._lock:
            self._check_input_allowed(source, check_cursor_collision=(source != "human"))
            x, y = self._uv_to_screen(u, v, hwnd=hwnd, coord_space=coord_space)
            _send_inputs([
                _make_mouse_input(x, y, MOUSEEVENTF_MOVE),
                _make_mouse_input(x, y, MOUSEEVENTF_WHEEL, mouse_data=int(delta)),
            ])
            self._record_ai_cursor(x, y, source)
            return {"ok": True, "mode": self.mode, "screen": [x, y], "delta": delta}

    def set_modifiers(
        self,
        shift: Optional[bool] = None,
        ctrl: Optional[bool] = None,
        alt: Optional[bool] = None,
        hwnd: int | str | None = None,
        source: str = "agent",
    ) -> dict:
        with self._lock:
            self._check_input_allowed(source, check_cursor_collision=False)
            events: list[INPUT] = []
            for flag, vk in ((shift, VK_SHIFT), (ctrl, VK_CONTROL), (alt, VK_MENU)):
                if flag is not None:
                    events.append(_make_key_input(vk=vk, flags=0 if flag else KEYEVENTF_KEYUP))
            _send_inputs(events)
            return {"ok": True, "mode": self.mode}

    def type_text(
        self,
        text: str,
        hwnd: int | str | None = None,
        interval: float = 0.004,
        source: str = "agent",
    ) -> dict:
        with self._lock:
            self._check_input_allowed(source, check_cursor_collision=False)
            if hwnd:
                self.focus_window(hwnd)
            for ch in text:
                code = ord(ch)
                if code == 0x0A:
                    _send_inputs([_make_key_input(vk=0x0D), _make_key_input(vk=0x0D, flags=KEYEVENTF_KEYUP)])
                elif code == 0x09:
                    _send_inputs([_make_key_input(vk=0x09), _make_key_input(vk=0x09, flags=KEYEVENTF_KEYUP)])
                else:
                    # Handle UTF-16 surrogate pairs for Emoji / supplementary planes
                    utf16 = ch.encode("utf-16-le")
                    units = [int.from_bytes(utf16[i:i + 2], "little") for i in range(0, len(utf16), 2)]
                    ev: list[INPUT] = []
                    for u16 in units:
                        ev.append(_make_key_input(vk=0, scan=u16, flags=KEYEVENTF_UNICODE))
                        ev.append(_make_key_input(vk=0, scan=u16, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
                    _send_inputs(ev)
                if interval > 0:
                    time.sleep(interval)
            return {"ok": True, "mode": self.mode, "chars": len(text)}

    def hotkey(self, combo: str, hwnd: int | str | None = None, source: str = "agent") -> dict:
        with self._lock:
            self._check_input_allowed(source, check_cursor_collision=False)
            if hwnd:
                self.focus_window(hwnd)
            main_vk, ctrl, shift, alt = parse_hotkey(combo)
            mods: list[int] = []
            if ctrl:
                mods.append(VK_CONTROL)
            if shift:
                mods.append(VK_SHIFT)
            if alt:
                mods.append(VK_MENU)
            events: list[INPUT] = []
            for m in mods:
                events.append(_make_key_input(vk=m, flags=0))
            if main_vk:
                events.append(_make_key_input(vk=main_vk, flags=0))
                events.append(_make_key_input(vk=main_vk, flags=KEYEVENTF_KEYUP))
            for m in reversed(mods):
                events.append(_make_key_input(vk=m, flags=KEYEVENTF_KEYUP))
            _send_inputs(events)
            return {"ok": True, "mode": self.mode, "combo": combo}

    def clipboard_get(self) -> str:
        with self._lock:
            if not _OpenClipboard(None):
                return ""
            try:
                h = _GetClipboardData(CF_UNICODETEXT)
                if not h:
                    return ""
                ptr = _GlobalLock(h)
                if not ptr:
                    return ""
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    _GlobalUnlock(h)
            finally:
                _CloseClipboard()

    def clipboard_set(self, text: str) -> dict:
        with self._lock:
            data = (text + "\0").encode("utf-16-le")
            h = _GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h:
                raise OSError("GlobalAlloc failed for clipboard_set")
            ptr = _GlobalLock(h)
            if not ptr:
                _GlobalFree(h)
                raise OSError("GlobalLock failed for clipboard_set")
            ctypes.memmove(ptr, data, len(data))
            _GlobalUnlock(h)

            if not _OpenClipboard(None):
                _GlobalFree(h)
                raise OSError("OpenClipboard failed")
            try:
                _EmptyClipboard()
                if not _SetClipboardData(CF_UNICODETEXT, h):
                    _GlobalFree(h)
                    raise OSError("SetClipboardData failed")
            finally:
                _CloseClipboard()
            return {"ok": True, "mode": self.mode, "chars": len(text)}

    def paste_text(self, text: str, hwnd: int | str | None = None, source: str = "agent") -> dict:
        with self._lock:
            self._check_input_allowed(source, check_cursor_collision=False)
            if hwnd:
                self.focus_window(hwnd)
            self.clipboard_set(text)
            time.sleep(0.03)
            self.hotkey("ctrl+v", source=source)
            return {"ok": True, "mode": self.mode, "chars": len(text)}

    def invoke_menu_command(self, hwnd: int | str, command_id: int, source: str = "agent") -> dict:
        with self._lock:
            self._check_input_allowed(source, check_cursor_collision=False)
            h = _parse_hwnd(hwnd)
            if not h or not user32.IsWindow(h):
                raise ValueError(f"Invalid HWND: {hwnd}")
            user32.PostMessageW(h, WM_COMMAND, int(command_id), 0)
            return {"ok": True, "mode": self.mode, "hwnd": hex(h), "command_id": int(command_id)}

    # ------------------------------------------------------------------
    # Screenshot & Native C++ UIA (100% shared with AgentPod)
    # ------------------------------------------------------------------
    def uia_snapshot(
        self,
        hwnd: int | str | None = None,
        filter_text: str | None = None,
        max_nodes: int = 200,
        include_text: bool = False,
    ) -> dict:
        target = self._resolve_target_hwnd(hwnd)
        if not target:
            return {"ok": False, "error": "No visible window found on target host monitor"}
        res = self._uia_session.snapshot(
            root_hwnd=target,
            mon_rect=self.slot.rect(),
            filter_text=filter_text,
            max_elements=max_nodes,
            include_text=include_text,
        )
        if not res:
            return {"ok": False, "error": "Native C++ UIA snapshot failed"}
        res.setdefault("ok", True)
        res["mode"] = self.mode
        elems = res.get("elements") or []
        self._last_uia_snap = res
        self._last_uia_windows = self.list_windows()
        self._last_uia_nodes = elems
        return res

    def uia_diff(
        self,
        hwnd: int | str | None = None,
        filter_text: str | None = None,
        max_nodes: int = 200,
    ) -> dict:
        prev_snap = self._last_uia_snap
        prev_wins = list(self._last_uia_windows)
        curr_snap = self.uia_snapshot(hwnd=hwnd, filter_text=filter_text, max_nodes=max_nodes)
        if not curr_snap.get("ok"):
            return curr_snap
        diff = compute_uia_diff(prev_snap, curr_snap, prev_wins, self._last_uia_windows)
        diff["ok"] = True
        diff["mode"] = self.mode
        return diff

    def uia_act(
        self,
        ref: str,
        button: str = "left",
        double: bool = False,
        mode: str = "auto",
        source: str = "agent",
    ) -> dict:
        self._check_input_allowed(source, check_cursor_collision=(source != "human"))
        ref_str = str(ref) if str(ref).startswith("@") else f"@{ref}"
        if mode in ("auto", "pattern"):
            ok, method = self._uia_session.act_ref(ref_str, "auto")
            if ok:
                return {"ok": True, "mode": self.mode, "ref": ref_str, "method": method or "pattern"}
            if mode == "pattern":
                return {"ok": False, "mode": self.mode, "ref": ref_str, "error": "UIA pattern action unavailable"}
        node = next((n for n in self._last_uia_nodes if n.get("ref") == ref_str), None)
        if not node:
            raise ValueError(f"UIA ref {ref_str} not found; call pod_uia_snapshot first")
        return self.click(u=node["u"], v=node["v"], button=button, double=double, source=source)

    def uia_fill(
        self,
        ref: str,
        text: str,
        clear_first: bool = True,
        submit: bool = False,
        source: str = "agent",
    ) -> dict:
        self._check_input_allowed(source, check_cursor_collision=(source != "human"))
        ref_str = str(ref) if str(ref).startswith("@") else f"@{ref}"
        ok, method = self._uia_session.fill_ref(ref_str, text)
        if ok:
            if submit:
                self.hotkey("enter", source=source)
            return {"ok": True, "mode": self.mode, "ref": ref_str, "method": method or "ValuePattern"}
        node = next((n for n in self._last_uia_nodes if n.get("ref") == ref_str), None)
        if not node:
            raise ValueError(f"UIA ref {ref_str} not found; call pod_uia_snapshot first")
        self.click(u=node["u"], v=node["v"], source=source)
        time.sleep(0.05)
        if clear_first:
            self.hotkey("ctrl+a", source=source)
            time.sleep(0.03)
        self.paste_text(text, source=source)
        if submit:
            time.sleep(0.03)
            self.hotkey("enter", source=source)
        return {"ok": True, "mode": self.mode, "ref": ref_str, "method": "click+paste"}

    def screenshot(
        self,
        out_path: str | None = None,
        hwnd: int | str | None = None,
        max_width: int = 0,
        as_base64: bool = False,
        fmt: str = "PNG",
        quality: int = 90,
        annotate_uia: bool = False,
    ) -> dict:
        sx, sy, sw, sh = self.slot.rect()
        img = ImageGrab.grab(bbox=(sx, sy, sx + sw, sy + sh), all_screens=True)

        uia_nodes = []
        if annotate_uia:
            snap = self.uia_snapshot(hwnd=hwnd, max_nodes=120)
            if snap.get("ok"):
                uia_nodes = snap.get("elements") or []
                img = draw_som_overlay(img, uia_nodes, self.slot.rect())

        if max_width > 0 and img.width > max_width:
            nh = max(1, int(round(img.height * (max_width / img.width))))
            img = img.resize((max_width, nh), Image.Resampling.LANCZOS)

        fmt_u = fmt.upper()
        mime = "image/png" if fmt_u == "PNG" else "image/jpeg"
        buf = io.BytesIO()
        if fmt_u == "PNG":
            img.save(buf, format="PNG", optimize=True)
        else:
            img.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
        raw = buf.getvalue()

        if out_path:
            os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
            with open(out_path, "wb") as f:
                f.write(raw)

        res = {
            "ok": True,
            "mode": self.mode,
            "width": img.width,
            "height": img.height,
            "rect": [sx, sy, sw, sh],
            "mime": mime,
            "bytes": len(raw),
        }
        if annotate_uia:
            res["annotate_uia"] = True
            res["uia_count"] = len(uia_nodes)
            res["elements"] = uia_nodes
            res["uia_nodes"] = uia_nodes
        if as_base64:
            res["base64"] = base64.b64encode(raw).decode("ascii")
        return res

    def screenshot_bytes(self, max_width: int = 0, fmt: str = "JPEG", quality: int = 90) -> bytes:
        sx, sy, sw, sh = self.slot.rect()
        img = ImageGrab.grab(bbox=(sx, sy, sx + sw, sy + sh), all_screens=True)
        if max_width > 0 and img.width > max_width:
            nh = max(1, int(round(img.height * (max_width / img.width))))
            img = img.resize((max_width, nh), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        if fmt.upper() == "PNG":
            img.save(buf, format="PNG", optimize=True)
        else:
            img.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()

    # ------------------------------------------------------------------
    # Files / Export (Host Mode explicit guard)
    # ------------------------------------------------------------------
    def list_files(self, filter_ext: str | None = None, include_cache: bool = False, limit: int = 200) -> dict:
        return {
            "ok": True,
            "mode": self.mode,
            "message": "Host Mode runs directly on the host filesystem; no sandbox mirror exists.",
            "files": [],
        }

    def export_file(self, sandbox_path: str, host_dest: str) -> dict:
        return {
            "ok": False,
            "mode": self.mode,
            "error": "Host Mode operates directly on the host OS; files do not need sandbox export.",
        }

    def terminate(self, clean_files: bool = False):
        # Host Mode never blindly kills user desktop applications.
        pass

    def close(self, terminate_apps: bool = False, clean_files: bool = False):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._uia_session.close()
            except Exception:
                pass
