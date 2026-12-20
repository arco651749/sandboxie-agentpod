"""
Single AgentPod instance controller: manages multiple concurrent apps inside ONE Sandboxie Box
confined to ONE Virtual Monitor / Logical Tile Slot, with its own isolated virtual mouse,
keyboard, focus, capture, clipboard, on-demand screenshot, and cross-sandbox UIA @Ref cache.
"""
import base64
import ctypes
from ctypes import wintypes
import io
import msvcrt
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from PIL import Image

from .display_pool import TileSlot
from .uia_engine import PodUiaSession, compute_uia_diff, draw_som_overlay
from .shm import (
    BS_GROUPBOX,
    EM_SETSEL,
    GA_ROOT,
    GW_CHILD,
    GW_HWNDNEXT,
    GWL_EXSTYLE,
    GWL_STYLE,
    MK_CONTROL,
    MK_LBUTTON,
    MK_MBUTTON,
    MK_RBUTTON,
    MK_SHIFT,
    POINT,
    RECT,
    SWP_NOACTIVATE,
    SWP_NOMOVE,
    SWP_NOSIZE,
    HWND_TOP,
    VK_CONTROL,
    VK_LBUTTON,
    VK_LCONTROL,
    VK_LMENU,
    VK_LSHIFT,
    VK_MBUTTON,
    VK_MENU,
    VK_RBUTTON,
    VK_SHIFT,
    WA_ACTIVE,
    WA_INACTIVE,
    WM_ACTIVATE,
    WM_CHAR,
    WM_CLOSE,
    WM_KEYDOWN,
    WM_KEYUP,
    WM_KILLFOCUS,
    WM_LBUTTONDBLCLK,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    WM_MBUTTONDOWN,
    WM_MBUTTONUP,
    WM_MOUSEACTIVATE,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
    WM_NCACTIVATE,
    WM_NCHITTEST,
    WM_PASTE,
    WM_COPY,
    WM_CUT,
    WM_UNDO,
    WM_RBUTTONDOWN,
    WM_RBUTTONUP,
    WM_SETCURSOR,
    WM_SETFOCUS,
    WM_SYSKEYDOWN,
    WM_SYSKEYUP,
    WS_CAPTION,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TRANSPARENT,
    WS_POPUP,
    PodSharedMemory,
    attach_input_desktop,
    gdi32,
    hide_window_from_taskbar,
    make_key_lparam,
    make_lparam,
    parse_hotkey,
    user32,
)

START_EXE = r"C:\Program Files\Sandboxie-Plus\Start.exe"
SBIEDLL_PATH = r"C:\Program Files\Sandboxie-Plus\SbieDll.dll"
DEFAULT_CHROME_EXE = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
DEFAULT_WORK_ROOT = os.environ.get("AGENTPOD_WORK_ROOT") or (
    r"D:\AgentPod_Work" if os.path.exists("D:\\") else r"C:\AgentPod_Work"
)

_sbie_dll = None
_sbie_dll_tried = False
_pid_box_cache: dict[int, tuple[str, float]] = {}

# Win32 Non-Client hit-test, SysCommand & Native Menu constants/APIs
_HTCLIENT = 1
_HTCAPTION = 2
_HTSYSMENU = 3
_HTMENU = 5
_HTMINBUTTON = 8
_HTMAXBUTTON = 9
_HTCLOSE = 20

_WM_COMMAND = 0x0111
_WM_SYSCOMMAND = 0x0112
_WM_INITMENUPOPUP = 0x0117
_WM_RBUTTONDBLCLK = 0x0206
_WM_MBUTTONDBLCLK = 0x0209
_GCL_STYLE = -26
_CS_DBLCLKS = 0x0008

_SC_MINIMIZE = 0xF020
_SC_MAXIMIZE = 0xF030
_SC_CLOSE = 0xF060
_SC_RESTORE = 0xF120

_MF_BYPOSITION = 0x0400
_MF_GRAYED = 0x0001
_MF_DISABLED = 0x0002
_MF_CHECKED = 0x0008
_MF_POPUP = 0x0010
_MF_SEPARATOR = 0x0800
_SMTO_ABORTIFHUNG = 0x0002

_nc_user32 = ctypes.WinDLL("user32", use_last_error=True)
_nc_user32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
]
_nc_user32.SendMessageTimeoutW.restype = wintypes.LPARAM
_nc_user32.IsZoomed.argtypes = [wintypes.HWND]
_nc_user32.IsZoomed.restype = wintypes.BOOL
_nc_user32.WindowFromPoint.argtypes = [POINT]
_nc_user32.WindowFromPoint.restype = wintypes.HWND
_nc_user32.GetMenu.argtypes = [wintypes.HWND]
_nc_user32.GetMenu.restype = wintypes.HMENU
_nc_user32.GetSubMenu.argtypes = [wintypes.HMENU, ctypes.c_int]
_nc_user32.GetSubMenu.restype = wintypes.HMENU
_nc_user32.GetMenuItemCount.argtypes = [wintypes.HMENU]
_nc_user32.GetMenuItemCount.restype = ctypes.c_int
_nc_user32.GetMenuItemID.argtypes = [wintypes.HMENU, ctypes.c_int]
_nc_user32.GetMenuItemID.restype = wintypes.UINT
_nc_user32.GetMenuState.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
_nc_user32.GetMenuState.restype = wintypes.UINT
_nc_user32.GetMenuStringW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.LPWSTR, ctypes.c_int, wintypes.UINT]
_nc_user32.GetMenuStringW.restype = ctypes.c_int
_nc_user32.MenuItemFromPoint.argtypes = [wintypes.HWND, wintypes.HMENU, POINT]
_nc_user32.MenuItemFromPoint.restype = ctypes.c_int
_nc_user32.GetMenuItemRect.argtypes = [wintypes.HWND, wintypes.HMENU, wintypes.UINT, ctypes.POINTER(RECT)]
_nc_user32.GetMenuItemRect.restype = wintypes.BOOL
_nc_user32.GetDoubleClickTime.argtypes = []
_nc_user32.GetDoubleClickTime.restype = wintypes.UINT
_nc_user32.GetClassLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_nc_user32.GetClassLongPtrW.restype = ctypes.c_size_t


def _nc_hittest(root: int, sx: int, sy: int) -> int:
    if not root:
        return _HTCLIENT
    res = ctypes.c_size_t(0)
    ok = _nc_user32.SendMessageTimeoutW(
        root, WM_NCHITTEST, 0, make_lparam(sx, sy), _SMTO_ABORTIFHUNG, 150, ctypes.byref(res)
    )
    if not ok:
        return _HTCLIENT
    return ctypes.c_ssize_t(res.value).value


def _dispatch_nc_syscommand(root: int, ht: int, sx: int, sy: int) -> str | None:
    lp = make_lparam(sx, sy)
    if ht == _HTCLOSE:
        user32.PostMessageW(root, _WM_SYSCOMMAND, _SC_CLOSE, lp)
        return "SC_CLOSE"
    if ht == _HTMINBUTTON:
        user32.PostMessageW(root, _WM_SYSCOMMAND, _SC_MINIMIZE, lp)
        return "SC_MINIMIZE"
    if ht == _HTMAXBUTTON:
        cmd = _SC_RESTORE if _nc_user32.IsZoomed(root) else _SC_MAXIMIZE
        user32.PostMessageW(root, _WM_SYSCOMMAND, cmd, lp)
        return "SC_RESTORE" if cmd == _SC_RESTORE else "SC_MAXIMIZE"
    return None


def _clean_menu_text(raw: str) -> tuple[str, str]:
    """Split 'Save &As...\tCtrl+Shift+S' -> ('Save As...', 'Ctrl+Shift+S')."""
    if "\t" in raw:
        label_part, shortcut = raw.split("\t", 1)
    else:
        label_part, shortcut = raw, ""
    # Replace && -> sentinel, strip single &, restore &
    clean = label_part.replace("&&", "\x00").replace("&", "").replace("\x00", "&")
    return clean.strip(), shortcut.strip()


def _read_menu_items(root: int, hmenu: int, menu_pos: int = 0, depth: int = 0) -> list[dict]:
    if not hmenu or depth > 3:
        return []
    # Ask the app (e.g. wxWidgets / KiCad / MFC) to update enabled/checked states
    res = ctypes.c_size_t(0)
    _nc_user32.SendMessageTimeoutW(
        root, _WM_INITMENUPOPUP, hmenu, menu_pos & 0xFFFF, _SMTO_ABORTIFHUNG, 200, ctypes.byref(res)
    )
    count = _nc_user32.GetMenuItemCount(hmenu)
    if count <= 0:
        return []
    items: list[dict] = []
    for i in range(min(count, 80)):
        state = _nc_user32.GetMenuState(hmenu, i, _MF_BYPOSITION)
        if state == 0xFFFFFFFF:
            continue
        if state & _MF_SEPARATOR:
            items.append({"type": "separator"})
            continue
        buf = ctypes.create_unicode_buffer(256)
        _nc_user32.GetMenuStringW(hmenu, i, buf, 256, _MF_BYPOSITION)
        label, shortcut = _clean_menu_text(buf.value)
        enabled = not bool(state & (_MF_GRAYED | _MF_DISABLED))
        checked = bool(state & _MF_CHECKED)
        sub = _nc_user32.GetSubMenu(hmenu, i)
        if sub:
            if not label:
                continue
            sub_items = _read_menu_items(root, sub, menu_pos=i, depth=depth + 1)
            items.append({
                "type": "submenu",
                "label": label,
                "enabled": enabled,
                "items": sub_items,
            })
        else:
            cmd_id = _nc_user32.GetMenuItemID(hmenu, i)
            if not label and cmd_id in (0, 0xFFFFFFFF):
                items.append({"type": "separator"})
                continue
            if cmd_id in (0, 0xFFFFFFFF):
                continue
            items.append({
                "type": "item",
                "id": int(cmd_id),
                "label": label,
                "shortcut": shortcut,
                "enabled": enabled,
                "checked": checked,
            })
    return items


def _query_pid_box(pid: int) -> str:
    """Query Sandboxie driver via SbieDll for the box name owning `pid` (empty if unsandboxed)."""
    global _sbie_dll, _sbie_dll_tried
    if not pid:
        return ""
    now = time.time()
    cached = _pid_box_cache.get(pid)
    if cached is not None and (now - cached[1]) < 5.0:
        return cached[0]
    if not _sbie_dll_tried:
        _sbie_dll_tried = True
        try:
            if os.path.isfile(SBIEDLL_PATH):
                dll = ctypes.WinDLL(SBIEDLL_PATH)
                dll.SbieApi_QueryProcess.argtypes = [
                    ctypes.c_void_p,
                    wintypes.LPWSTR,
                    wintypes.LPWSTR,
                    wintypes.LPWSTR,
                    ctypes.POINTER(wintypes.ULONG),
                ]
                dll.SbieApi_QueryProcess.restype = wintypes.LONG
                _sbie_dll = dll
        except Exception:
            _sbie_dll = None
    box = ""
    if _sbie_dll is not None:
        try:
            buf = ctypes.create_unicode_buffer(64)
            rc = _sbie_dll.SbieApi_QueryProcess(ctypes.c_void_p(pid), buf, None, None, None)
            if rc == 0:
                box = buf.value
        except Exception:
            box = ""
    if len(_pid_box_cache) > 1024:
        _pid_box_cache.clear()
    _pid_box_cache[pid] = (box, now)
    return box


def _is_non_activating_popup(hwnd: int) -> bool:
    """
    Return True for transient popup menus / dropdowns (Qt QMenu/QComboBox popups,
    Win32 #32768 menus, ComboLBox dropdowns, WS_EX_NOACTIVATE overlays) that must NOT
    receive WM_ACTIVATE or deactivate their owner window on click — otherwise Qt/Win32
    immediately dismisses the popup before WM_LBUTTONDOWN is processed.
    """
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
    if ex & WS_EX_NOACTIVATE:
        return True
    cbuf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, cbuf, 128)
    cls = cbuf.value
    if cls.startswith("Sandbox:"):
        parts = cls.split(":", 2)
        if len(parts) == 3:
            cls = parts[2]
    if cls in ("#32768", "ComboLBox", "DropDown") or "Popup" in cls or "Menu" in cls:
        return True
    style = user32.GetWindowLongW(hwnd, GWL_STYLE) & 0xFFFFFFFF
    if (style & WS_POPUP) and ((style & WS_CAPTION) != WS_CAPTION) and (ex & WS_EX_TOOLWINDOW):
        return True
    return False

_SAFE_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_HOST_PROFILE_RE = re.compile(r"^[A-Za-z0-9 ._()-]{1,128}$")
_SAFE_URL_SCHEME_RE = re.compile(r"^(?:https?://|about:|chrome://|file://)", re.IGNORECASE)
_DANGEROUS_BROWSER_FLAGS = (
    "--user-data-dir",
    "--no-sandbox",
    "--gpu-launcher",
    "--utility-cmd-prefix",
    "--renderer-cmd-prefix",
    "--load-extension",
    "--disable-extensions-except",
    "--remote-debugging-port",
    "--remote-debugging-pipe",
)

FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_kernel32 = ctypes.windll.kernel32
_kernel32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetFileAttributesW.restype = wintypes.DWORD
_kernel32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
_kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD


def _is_reparse_point(path: str) -> bool:
    attrs = _kernel32.GetFileAttributesW(path)
    if attrs == 0xFFFFFFFF:
        return False
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def _has_reparse_ancestor(path: str, stop_at: str | None = None) -> bool:
    cur = os.path.abspath(path)
    stop_norm = os.path.abspath(stop_at).lower() if stop_at else None
    while True:
        if os.path.exists(cur) and _is_reparse_point(cur):
            return True
        if stop_norm and cur.lower() == stop_norm:
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return False


def _final_path_from_handle(fd: int) -> str:
    handle = msvcrt.get_osfhandle(fd)
    buf = ctypes.create_unicode_buffer(1024)
    n = _kernel32.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
    if n == 0:
        raise OSError("GetFinalPathNameByHandleW failed")
    if n >= len(buf):
        buf = ctypes.create_unicode_buffer(n + 1)
        n = _kernel32.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
        if n == 0:
            raise OSError("GetFinalPathNameByHandleW failed")
    p = buf.value
    if p.startswith("\\\\?\\UNC\\"):
        return "\\\\" + p[8:]
    if p.startswith("\\\\?\\"):
        return p[4:]
    return p


def _path_is_within(path: str, root: str) -> bool:
    p_norm = os.path.normcase(os.path.abspath(path))
    r_norm = os.path.normcase(os.path.abspath(root))
    return p_norm == r_norm or p_norm.startswith(r_norm.rstrip("\\/") + os.sep)


def _allowed_export_roots(work_dir: str) -> list[str]:
    roots = [
        os.path.realpath(DEFAULT_WORK_ROOT),
        os.path.realpath(work_dir),
        os.path.realpath(tempfile.gettempdir()),
    ]
    extra = os.environ.get("AGENTPOD_EXPORT_ROOT", "")
    for item in re.split(r"[;,]", extra):
        item = item.strip()
        if item:
            roots.append(os.path.realpath(item))
    return roots


def _validate_profile_name(profile_name: str) -> str:
    if not isinstance(profile_name, str) or not _SAFE_PROFILE_NAME_RE.match(profile_name):
        raise ValueError(f"Invalid profile_name {profile_name!r}; allowed: [A-Za-z0-9_-] (1..64)")
    return profile_name


def _validate_browser_url(url: str) -> str:
    u = (url or "about:blank").strip()
    if not u:
        return "about:blank"
    if u.startswith("-") or "\x00" in u or "\r" in u or "\n" in u:
        raise ValueError(f"Refusing unsafe browser URL: {u!r}")
    if not _SAFE_URL_SCHEME_RE.match(u):
        raise ValueError(f"Unsupported URL scheme (allowed http/https/about/chrome/file): {u!r}")
    return u


def _validate_extra_browser_args(extra_args: list[str] | None) -> list[str]:
    if not extra_args:
        return []
    clean: list[str] = []
    for a in extra_args:
        s = str(a)
        low = s.strip().lower()
        if any(low == f or low.startswith(f + "=") for f in _DANGEROUS_BROWSER_FLAGS):
            raise ValueError(f"Disallowed browser flag: {s!r}")
        clean.append(s)
    return clean

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0
BI_RGB = 0


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class AgentPod:
    """
    Isolated GUI Workspace for ONE AI Agent.
    Uses a per-Pod RLock so multiple Agents operating different Pods run 100% in parallel
    with zero global lock contention.
    """

    def __init__(self, pod_id: str, box_name: str, slot: TileSlot, hide_taskbar: bool = True):
        self.pod_id = pod_id
        self.box_name = box_name
        self.slot = slot
        self.hide_taskbar = hide_taskbar
        self.created_at = time.time()
        self._lock = threading.RLock()
        self._uia_refs: dict[str, dict] = {}
        self._uia_session = PodUiaSession()
        self._last_uia_snapshot: dict | None = None
        self._last_uia_windows: list[dict] | None = None
        self._last_uia_ts: float = 0.0
        self._hidden_hwnds: set[int] = set()
        self._drag_target_hwnd: int = 0
        self._nc_pressed: tuple[int, int] | None = None
        self._last_down_info: tuple[int, str, int, int, float] | None = None
        self._activated_root: int = 0
        self._win_cache: list[dict] = []
        self._win_cache_ts: float = 0.0
        self.human_locked: bool = False
        self.last_human_input_ts: float = 0.0
        self.work_dir = os.path.join(DEFAULT_WORK_ROOT, box_name)
        os.makedirs(self.work_dir, exist_ok=True)
        user = os.environ.get("USERNAME", "")
        self.sandbox_root = rf"C:\Sandbox\{user}\{box_name}" if user else ""
        self._closed: bool = False
        self.shm_plane = PodSharedMemory(box_name, mon_rect=slot.rect(), hide_taskbar=False)

    def _check_actor(self, source: str = "agent"):
        """Per-Pod human priority arbiter: human operates ONLY when explicit takeover (`human_locked`)
        is active; pausing THIS Pod never blocks any other Pod."""
        if source == "human":
            if not self.human_locked:
                raise RuntimeError(f"VIEW_ONLY: Pod {self.pod_id} is in view-only mode; click Takeover first.")
            self.last_human_input_ts = time.time()
            return
        if self.human_locked:
            raise RuntimeError(f"PAUSED_BY_HUMAN: Pod {self.pod_id} is manually locked for human takeover in Sidecar.")

    def set_human_lock(self, locked: bool) -> dict:
        with self._lock:
            self.human_locked = bool(locked)
            if not locked:
                self.last_human_input_ts = 0.0
                if not self._closed:
                    try:
                        target = int(self.shm.focus_hwnd) or int(self.shm.fg_hwnd)
                        if not (target and user32.IsWindow(target)):
                            target = 0
                        self._sync_modifiers({"shift": False, "ctrl": False, "alt": False}, target=target)
                    except Exception:
                        pass
            return {"ok": True, "pod_id": self.pod_id, "human_locked": self.human_locked}

    @property
    def shm(self):
        if self._closed or self.shm_plane.shm is None:
            raise RuntimeError(f"Pod {self.pod_id} is closed")
        return self.shm_plane.shm

    def info(self) -> dict:
        with self._lock:
            attach_input_desktop()
            wins = self.list_windows()
            return {
                "pod_id": self.pod_id,
                "mode": "pod",
                "box_name": self.box_name,
                "slot": self.slot.to_dict(),
                "work_dir": self.work_dir,
                "sandbox_root": self.sandbox_root,
                "human_locked": self.human_locked,
                "human_active": self.human_locked,
                "created_at": self.created_at,
                "window_count": len(wins),
                "fg_hwnd": hex(int(self.shm.fg_hwnd)),
                "cursor": [int(self.shm.cursor_x), int(self.shm.cursor_y)],
                "clipboard_len": int(self.shm.clip_size),
                "windows": wins,
            }

    # -----------------------------------------------------------------------
    # App & Window Lifecycle
    # -----------------------------------------------------------------------

    def launch(self, exe: str, args: list[str] | None = None, wait_window_sec: float = 0.0) -> dict:
        if not isinstance(exe, str) or not exe.strip():
            raise ValueError("exe must be a non-empty string")
        exe_clean = exe.strip()
        if exe_clean.startswith(("/", "-")) or any(c in exe_clean for c in ("\x00", "\r", "\n")):
            raise ValueError(f"Refusing unsafe exe argument (Start.exe option injection blocked): {exe_clean!r}")
        with self._lock:
            if self._closed:
                raise RuntimeError(f"Pod {self.pod_id} is closed")
            attach_input_desktop()
            before = {w["hwnd_int"] for w in self.list_windows()}
            cmd = [START_EXE, f"/box:{self.box_name}", exe_clean] + [str(a) for a in (args or [])]
            proc = subprocess.Popen(cmd)
            new_win = None
            if wait_window_sec > 0:
                deadline = time.time() + wait_window_sec
                while time.time() < deadline:
                    for w in self.list_windows():
                        if w["hwnd_int"] not in before:
                            new_win = w
                            break
                    if new_win:
                        break
                    time.sleep(0.2)
            if new_win and self.hide_taskbar:
                self._maybe_hide_taskbar(new_win["hwnd_int"])
            return {
                "ok": True,
                "launcher_pid": proc.pid,
                "exe": exe,
                "new_window": new_win,
            }

    def _import_host_chrome_profile(
        self,
        sandbox_profile_dir: str,
        host_profile: str = "Default",
        force_reimport: bool = False,
    ) -> dict:
        """
        Seed this Pod's sandbox Chrome profile from the host Chrome User Data
        (Local State + specified profile), skipping heavy caches and lock files.
        By default, preserves an already-initialized sandbox profile so in-sandbox
        logins / verifications are NOT overwritten on subsequent launches.
        """
        local_app = os.environ.get("LOCALAPPDATA", "")
        host_ud = os.path.join(local_app, "Google", "Chrome", "User Data") if local_app else ""
        if not isinstance(host_profile, str) or not _SAFE_HOST_PROFILE_RE.match(host_profile) or ".." in host_profile:
            raise ValueError(f"Invalid Chrome host_profile name: {host_profile!r}")
        host_prof_dir = os.path.realpath(os.path.join(host_ud, host_profile))
        if not host_ud or not _path_is_within(host_prof_dir, os.path.realpath(host_ud)) or not os.path.isdir(host_prof_dir):
            return {"imported": False, "reason": f"Host Chrome profile not found: {host_prof_dir}"}
        if not self.sandbox_root:
            return {"imported": False, "reason": "Sandbox root unknown"}

        # Map virtual sandbox path (e.g. C:\agentpod_chrome_...) -> C:\Sandbox\<user>\<box>\drive\C\agentpod_chrome_...
        drive_letter = sandbox_profile_dir[0].upper()
        sub = sandbox_profile_dir[3:].lstrip("\\/")
        dst_ud = os.path.abspath(os.path.join(self.sandbox_root, "drive", drive_letter, sub))
        if not _path_is_within(dst_ud, self.sandbox_root):
            raise PermissionError(f"Refusing profile mirror outside sandbox: {dst_ud}")
        dst_prof = os.path.join(dst_ud, "Default")
        if not force_reimport and os.path.isfile(os.path.join(dst_prof, "Preferences")):
            return {
                "imported": False,
                "preserved_existing": True,
                "sandbox_mirror": dst_ud,
                "reason": "Existing sandbox Chrome profile preserved (keeps verified login session)",
            }
        if force_reimport and os.path.isdir(dst_prof):
            shutil.rmtree(dst_prof, ignore_errors=True)
        os.makedirs(dst_prof, exist_ok=True)

        # Copy Local State (needed for extension & DPAPI key metadata)
        ls_src = os.path.join(host_ud, "Local State")
        if os.path.isfile(ls_src):
            try:
                shutil.copy2(ls_src, os.path.join(dst_ud, "Local State"))
            except OSError:
                pass

        skip_dirs = {
            "cache", "code cache", "gpucache", "dawngraphitecache", "dawnwebgpucache",
            "grshadercache", "shadercache", "service worker", "blob_storage",
            "optimization_guide_model_store", "site characteristics database",
            "crashpad", "indexeddb", "storage", "file system",
        }
        skip_files = {"lock", "lockfile", "singletonlock", "singletoncookie", "singletonsocket", "parent.lock"}
        copied = 0
        skipped_locked = 0

        for root, dirs, files in os.walk(host_prof_dir):
            dirs[:] = [d for d in dirs if d.lower() not in skip_dirs]
            rel = os.path.relpath(root, host_prof_dir)
            out_dir = dst_prof if rel == "." else os.path.join(dst_prof, rel)
            os.makedirs(out_dir, exist_ok=True)
            for fn in files:
                if fn.lower() in skip_files:
                    continue
                src_f = os.path.join(root, fn)
                dst_f = os.path.join(out_dir, fn)
                try:
                    shutil.copy2(src_f, dst_f)
                    copied += 1
                except OSError:
                    skipped_locked += 1

        return {
            "imported": True,
            "host_profile": host_prof_dir,
            "sandbox_mirror": dst_ud,
            "copied_files": copied,
            "skipped_locked": skipped_locked,
        }

    def launch_chrome(
        self,
        url: str = "about:blank",
        chrome_exe: str = DEFAULT_CHROME_EXE,
        profile_name: str = "default",
        import_host_profile: bool = False,
        host_profile: str = "Default",
        force_reimport: bool = False,
        extra_args: list[str] | None = None,
        wait_window_sec: float = 12.0,
    ) -> dict:
        profile_name = _validate_profile_name(profile_name)
        safe_url = _validate_browser_url(url)
        safe_extra = _validate_extra_browser_args(extra_args)
        x, y, w, h = self.slot.rect()
        profile_dir = rf"C:\agentpod_chrome_{self.box_name}_{profile_name}"
        import_info = None
        if import_host_profile:
            import_info = self._import_host_chrome_profile(
                profile_dir, host_profile=host_profile, force_reimport=force_reimport
            )
        args = [
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--hide-crash-restore-bubble",
            "--disable-session-crashed-bubble",
            "--disable-features=ChromeWhatsNewUI",
            "--force-renderer-accessibility",
            f"--window-position={x},{y}",
            f"--window-size={w},{h}",
            "--new-window",
        ]
        if safe_extra:
            args.extend(safe_extra)
        args.extend(["--", safe_url])
        res = self.launch(chrome_exe, args=args, wait_window_sec=wait_window_sec)
        if import_info is not None:
            res["profile_import"] = import_info
        if res.get("new_window"):
            # Ensure Chrome sits cleanly at full Tile bounds without stealing host focus
            hwnd = res["new_window"]["hwnd_int"]
            user32.SetWindowPos(hwnd, HWND_TOP, x, y, w, h, SWP_NOACTIVATE)
            time.sleep(0.25)
            self.focus_window(hwnd)
        return res

    def launch_vscode(
        self,
        workspace_path: str | None = None,
        vscode_exe: str = r"D:\Users\arco0\AppData\Local\Programs\Microsoft VS Code\Code.exe",
        profile_name: str = "default",
        wait_window_sec: float = 15.0,
    ) -> dict:
        """Launch isolated VS Code (Electron) with --no-sandbox required inside Sandboxie."""
        x, y, w, h = self.slot.rect()
        args = [
            "--no-sandbox",
            "--disable-gpu-sandbox",
            "--user-data-dir", rf"C:\agentpod_vsc_{self.box_name}_{profile_name}",
            "--extensions-dir", rf"C:\agentpod_vsc_ext_{self.box_name}_{profile_name}",
            "--new-window",
            "--disable-workspace-trust",
            "--skip-welcome",
            "--force-renderer-accessibility",
        ]
        if workspace_path:
            args.append(workspace_path)
        res = self.launch(vscode_exe, args=args, wait_window_sec=wait_window_sec)
        if res.get("new_window"):
            hwnd = res["new_window"]["hwnd_int"]
            user32.SetWindowPos(hwnd, HWND_TOP, x, y, w, h, SWP_NOACTIVATE)
            time.sleep(0.25)
            self.focus_window(hwnd)
        return res

    def _resolve_host_firefox_profile(self, host_profile: str = "") -> str:
        """Resolve the active default (or named) Firefox profile folder from profiles.ini."""
        appdata = os.environ.get("APPDATA", "")
        ff_root = os.path.join(appdata, "Mozilla", "Firefox") if appdata else ""
        if not ff_root or not os.path.isdir(ff_root):
            return ""
        if host_profile:
            if not isinstance(host_profile, str) or not _SAFE_HOST_PROFILE_RE.match(host_profile) or ".." in host_profile:
                raise ValueError(f"Invalid Firefox host_profile name: {host_profile!r}")
            profiles_root = os.path.realpath(os.path.join(ff_root, "Profiles"))
            cand = os.path.realpath(os.path.join(profiles_root, host_profile))
            if _path_is_within(cand, profiles_root) and os.path.isdir(cand):
                return cand
            return ""
        ini_path = os.path.join(ff_root, "profiles.ini")
        if os.path.isfile(ini_path):
            import configparser
            cp = configparser.ConfigParser()
            cp.read(ini_path, encoding="utf-8")
            # Prefer [Install*] Default=..., then [Profile*] Default=1
            for sec in cp.sections():
                if sec.startswith("Install") and cp.has_option(sec, "Default"):
                    rel = cp.get(sec, "Default").replace("/", os.sep)
                    cand = os.path.join(ff_root, rel)
                    if os.path.isdir(cand):
                        return cand
            for sec in cp.sections():
                if sec.startswith("Profile") and cp.get(sec, "Default", fallback="") == "1":
                    rel = cp.get(sec, "Path", fallback="").replace("/", os.sep)
                    is_rel = cp.get(sec, "IsRelative", fallback="1") == "1"
                    cand = os.path.join(ff_root, rel) if is_rel else rel
                    if os.path.isdir(cand):
                        return cand
        return ""

    def _import_host_firefox_profile(
        self,
        sandbox_profile_dir: str,
        host_profile: str = "",
        force_reimport: bool = False,
    ) -> dict:
        """
        Seed this Pod's sandbox Firefox profile from the host Firefox profile,
        skipping multi-GB caches/storage/locks and preserving existing sandbox state.
        """
        host_prof_dir = self._resolve_host_firefox_profile(host_profile)
        if not host_prof_dir:
            return {"imported": False, "reason": "Host Firefox profile not found"}
        if not self.sandbox_root:
            return {"imported": False, "reason": "Sandbox root unknown"}

        drive_letter = sandbox_profile_dir[0].upper()
        sub = sandbox_profile_dir[3:].lstrip("\\/")
        dst_prof = os.path.abspath(os.path.join(self.sandbox_root, "drive", drive_letter, sub))
        if not _path_is_within(dst_prof, self.sandbox_root):
            raise PermissionError(f"Refusing Firefox profile mirror outside sandbox: {dst_prof}")
        if not force_reimport and os.path.isfile(os.path.join(dst_prof, "prefs.js")):
            return {
                "imported": False,
                "preserved_existing": True,
                "sandbox_mirror": dst_prof,
                "reason": "Existing sandbox Firefox profile preserved",
            }
        if force_reimport and os.path.isdir(dst_prof):
            shutil.rmtree(dst_prof, ignore_errors=True)
        os.makedirs(dst_prof, exist_ok=True)

        skip_dirs = {
            "cache2", "startupcache", "shader-cache", "storage", "datareporting",
            "crashes", "minidumps", "saved-telemetry-pings", "sessionstore-backups",
            "thumbnails", "safebrowsing",
        }
        skip_files = {"parent.lock", "lock", ".parentlock", "sessionstore.jsonlz4", "compatibility.ini"}
        copied = 0
        skipped_locked = 0

        for root, dirs, files in os.walk(host_prof_dir):
            dirs[:] = [d for d in dirs if d.lower() not in skip_dirs]
            rel = os.path.relpath(root, host_prof_dir)
            out_dir = dst_prof if rel == "." else os.path.join(dst_prof, rel)
            os.makedirs(out_dir, exist_ok=True)
            for fn in files:
                if fn.lower() in skip_files:
                    continue
                src_f = os.path.join(root, fn)
                dst_f = os.path.join(out_dir, fn)
                try:
                    shutil.copy2(src_f, dst_f)
                    copied += 1
                except OSError:
                    skipped_locked += 1

        return {
            "imported": True,
            "host_profile": host_prof_dir,
            "sandbox_mirror": dst_prof,
            "copied_files": copied,
            "skipped_locked": skipped_locked,
        }

    def launch_firefox(
        self,
        url: str = "about:blank",
        firefox_exe: str = r"C:\Program Files\Mozilla Firefox\firefox.exe",
        profile_name: str = "default",
        import_host_profile: bool = False,
        host_profile: str = "",
        force_reimport: bool = False,
        wait_window_sec: float = 12.0,
    ) -> dict:
        """Launch isolated Firefox with dedicated profile and -no-remote."""
        profile_name = _validate_profile_name(profile_name)
        safe_url = _validate_browser_url(url)
        x, y, w, h = self.slot.rect()
        profile_dir = rf"C:\agentpod_ff_{self.box_name}_{profile_name}"
        import_info = None
        if import_host_profile:
            import_info = self._import_host_firefox_profile(
                profile_dir, host_profile=host_profile, force_reimport=force_reimport
            )
        args = [
            "-no-remote",
            "-profile", profile_dir,
            "-url", safe_url,
        ]
        res = self.launch(firefox_exe, args=args, wait_window_sec=wait_window_sec)
        if import_info is not None:
            res["profile_import"] = import_info
        if res.get("new_window"):
            hwnd = res["new_window"]["hwnd_int"]
            user32.SetWindowPos(hwnd, HWND_TOP, x, y, w, h, SWP_NOACTIVATE)
            time.sleep(0.25)
            self.focus_window(hwnd)
        return res

    def _maybe_hide_taskbar(self, hwnd: int):
        if hwnd not in self._hidden_hwnds:
            if hide_window_from_taskbar(hwnd):
                self._hidden_hwnds.add(hwnd)

    def list_windows(self) -> list[dict]:
        """Enumerate all visible top-level windows belonging strictly to this Pod's Sandboxie Box."""
        with self._lock:
            attach_input_desktop()
            prefix = f"Sandbox:{self.box_name}:"
            results = []
            EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

            def cb(hwnd, _lp):
                if not user32.IsWindowVisible(hwnd):
                    return True
                cbuf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, cbuf, 256)
                cls = cbuf.value
                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if cls.startswith(prefix):
                    clean_cls = cls[len(prefix):]
                elif cls.startswith("#"):
                    # Built-in Windows atom classes (e.g. #32770 File Open/Save dialogs,
                    # MessageBox, #32768 menus) are not prefixed by Sandboxie; verify ownership
                    # strictly via the Sandboxie driver's SbieApi_QueryProcess(pid).
                    if _query_pid_box(int(pid.value)).lower() != self.box_name.lower():
                        return True
                    clean_cls = cls
                else:
                    return True
                rc = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rc))
                w = rc.right - rc.left
                h = rc.bottom - rc.top
                if w < 50 or h < 20:
                    return True
                tbuf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, tbuf, 256)
                results.append({
                    "hwnd": hex(hwnd),
                    "hwnd_int": int(hwnd),
                    "pid": int(pid.value),
                    "title": tbuf.value,
                    "class": clean_cls,
                    "rect": [rc.left, rc.top, rc.right, rc.bottom],
                    "width": w,
                    "height": h,
                })
                return True

            user32.EnumWindows(EnumWindowsProc(cb), 0)
            if self.hide_taskbar:
                for w in results:
                    if not w["class"].startswith("#"):
                        self._maybe_hide_taskbar(w["hwnd_int"])
            self._win_cache = results
            self._win_cache_ts = time.time()
            return results

    def _resolve_hwnd(self, hwnd: int | str | None = None) -> int:
        if isinstance(hwnd, str):
            hwnd = int(hwnd, 0)
        if hwnd and user32.IsWindow(hwnd):
            return hwnd
        fg = int(self.shm.fg_hwnd)
        if fg and user32.IsWindow(fg):
            return fg
        wins = self.list_windows()
        if wins:
            return wins[0]["hwnd_int"]
        raise RuntimeError(f"Pod {self.pod_id} has no active window")

    def focus_window(self, hwnd: int | str, focus_child: int | None = None) -> dict:
        with self._lock:
            attach_input_desktop()
            raw = self._resolve_hwnd(hwnd)
            root = int(user32.GetAncestor(raw, GA_ROOT) or raw)
            if not user32.IsWindow(root):
                root = raw
            target_focus = focus_child if (focus_child and user32.IsWindow(focus_child)) else raw
            prev_fg = int(self.shm.fg_hwnd)
            prev_focus = int(self.shm.focus_hwnd)
            already_activated = (self._activated_root == root and prev_fg == root)

            if already_activated and prev_focus == target_focus:
                # Top-level rendered windows (Firefox / Chrome / Electron) have no Win32 child Edit
                # controls to disrupt, and Windows may have sent WM_ACTIVATE(WA_INACTIVE) after
                # background SW_SHOWNOACTIVATE launch; re-assert active+focus so browser user-gesture
                # gates (such as <input type="file"> file pickers) never silently block clicks.
                if target_focus == root:
                    user32.SendNotifyMessageW(root, WM_NCACTIVATE, 1, 0)
                    user32.SendNotifyMessageW(root, WM_ACTIVATE, WA_ACTIVE, 0)
                    user32.SendNotifyMessageW(root, WM_SETFOCUS, 0, 0)
                return {"ok": True, "hwnd": hex(root), "focus_hwnd": hex(target_focus), "cached": True}

            self.shm.fg_hwnd = root
            self.shm.active_hwnd = root
            self.shm.focus_hwnd = target_focus
            self.shm.seq += 1

            prev_focus_valid = bool(prev_focus and user32.IsWindow(prev_focus))
            if prev_focus_valid and prev_focus != target_focus:
                user32.SendNotifyMessageW(prev_focus, WM_KILLFOCUS, target_focus, 0)

            if not already_activated:
                if prev_fg and prev_fg != root and user32.IsWindow(prev_fg):
                    user32.SendNotifyMessageW(prev_fg, WM_ACTIVATE, WA_INACTIVE, root)
                    user32.SendNotifyMessageW(prev_fg, WM_NCACTIVATE, 0, 0)
                user32.SetWindowPos(root, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
                user32.SendNotifyMessageW(root, WM_NCACTIVATE, 1, 0)
                user32.SendNotifyMessageW(root, WM_ACTIVATE, WA_ACTIVE, prev_fg if prev_fg != root else 0)
                self._activated_root = root

            user32.SendNotifyMessageW(target_focus, WM_SETFOCUS, prev_focus if prev_focus_valid else 0, 0)
            return {"ok": True, "hwnd": hex(root), "focus_hwnd": hex(target_focus)}

    def close_window(self, hwnd: int | str) -> dict:
        with self._lock:
            attach_input_desktop()
            root = self._resolve_hwnd(hwnd)
            user32.PostMessageW(root, WM_CLOSE, 0, 0)
            return {"ok": True, "hwnd": hex(root)}

    # -----------------------------------------------------------------------
    # Coordinate & Hit-Testing Helpers
    # -----------------------------------------------------------------------

    def _to_screen_coords(self, u: float, v: float, hwnd: int | None = None, coord_space: str = "pod") -> tuple[int, int]:
        if coord_space == "window" and hwnd:
            rc = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rc))
            bx, by, bw, bh = rc.left, rc.top, max(1, rc.right - rc.left), max(1, rc.bottom - rc.top)
        else:
            bx, by, bw, bh = self.slot.rect()

        if -0.25 <= u <= 1.25 and -0.25 <= v <= 1.25:
            # Normalized [0..1] coordinates (clamped cleanly so border drags never flip into pixel mode!)
            cu = min(1.0, max(0.0, u))
            cv = min(1.0, max(0.0, v))
            sx = int(round(bx + cu * (bw - 1)))
            sy = int(round(by + cv * (bh - 1)))
        else:
            # Pixel coordinates (absolute if inside Tile bounds, otherwise relative to Tile origin)
            if bx <= u < bx + bw and by <= v < by + bh:
                sx, sy = int(round(u)), int(round(v))
            else:
                sx, sy = int(round(bx + u)), int(round(by + v))
            sx = max(bx, min(bx + bw - 1, sx))
            sy = max(by, min(by + bh - 1, sy))
        return sx, sy

    def _hit_test_pod_window(
        self,
        sx: int,
        sy: int,
        explicit_hwnd: int | None = None,
        fresh_windows: bool = False,
    ) -> tuple[int, int, int, int]:
        """Return (root_hwnd, target_child_hwnd, client_x, client_y) for screen coords (sx, sy)."""
        if explicit_hwnd and user32.IsWindow(explicit_hwnd):
            root = explicit_hwnd
        else:
            # Fast path for 60Hz mouse move/hover: reuse cached Pod window list for 150ms;
            # clicks/mouse_down pass fresh_windows=True so newly-opened popups are never missed.
            if not fresh_windows and self._win_cache and (time.time() - self._win_cache_ts) < 0.15:
                wins = self._win_cache
            else:
                wins = self.list_windows()
            pod_hwnds = {w["hwnd_int"] for w in wins}
            root = 0
            # Prefer Win32 WindowFromPoint for top-level hit-testing because it respects
            # per-pixel WS_EX_LAYERED alpha transparency (e.g. Qt/WPS drop-shadow overlays).
            wfp = _nc_user32.WindowFromPoint(POINT(sx, sy))
            if wfp:
                wfp_root = int(user32.GetAncestor(wfp, GA_ROOT) or wfp)
                if wfp_root in pod_hwnds and user32.IsWindow(wfp_root):
                    root = wfp_root
            if not root:
                for w in wins:
                    l, t, r, b = w["rect"]
                    if l <= sx < r and t <= sy < b and user32.IsWindow(w["hwnd_int"]):
                        ex_style = user32.GetWindowLongW(w["hwnd_int"], GWL_EXSTYLE)
                        if ex_style & WS_EX_TRANSPARENT:
                            continue
                        root = w["hwnd_int"]
                        break
            if not root:
                root = self._resolve_hwnd(None)

        # If a window inside this Pod currently holds virtual mouse capture (e.g. mid-drag), deliver to it!
        cap = int(self.shm.capture_hwnd)
        if cap and user32.IsWindow(cap) and user32.IsWindowVisible(cap):
            pt = POINT(sx, sy)
            user32.ScreenToClient(cap, ctypes.byref(pt))
            return root, cap, pt.x, pt.y

        # Walk visible, enabled child windows strictly in Win32 Z-order using screen-space rects.
        # (Win32 ChildWindowFromPointEx fails / returns NULL on themed #32770 / Explorer controls
        #  such as Open/Cancel buttons, File name Edit, and Address Bar ToolbarWindow32.)
        cur = root
        cbuf = ctypes.create_unicode_buffer(64)
        rc_child = RECT()
        for _ in range(16):
            child = user32.GetWindow(cur, GW_CHILD)
            found = 0
            while child:
                if user32.IsWindowVisible(child) and user32.IsWindowEnabled(child):
                    ex_style = user32.GetWindowLongW(child, GWL_EXSTYLE)
                    if not (ex_style & WS_EX_TRANSPARENT):
                        if user32.GetWindowRect(child, ctypes.byref(rc_child)):
                            if rc_child.left <= sx < rc_child.right and rc_child.top <= sy < rc_child.bottom:
                                user32.GetClassNameW(child, cbuf, 64)
                                # Skip Win32 GroupBox containers (BS_GROUPBOX) which are click-transparent
                                if cbuf.value == "Button" and (user32.GetWindowLongW(child, GWL_STYLE) & 0xF) == BS_GROUPBOX:
                                    child = user32.GetWindow(child, GW_HWNDNEXT)
                                    continue
                                found = int(child)
                                break
                child = user32.GetWindow(child, GW_HWNDNEXT)
            if not found or found == cur:
                break
            cur = found
        pt = POINT(sx, sy)
        user32.ScreenToClient(cur, ctypes.byref(pt))
        return root, cur, pt.x, pt.y

    # -----------------------------------------------------------------------
    # Virtual Mouse Operations (0 Physical Cursor Drift)
    # -----------------------------------------------------------------------

    def _update_cursor_shm(self, sx: int, sy: int):
        self.shm.cursor_x = sx
        self.shm.cursor_y = sy
        self.shm.last_msg_x = sx
        self.shm.last_msg_y = sy
        self.shm.seq += 1

    def _mouse_wparam(self) -> int:
        ks = self.shm.key_state
        wp = 0
        if ks[VK_LBUTTON] & 0x80:
            wp |= MK_LBUTTON
        if ks[VK_RBUTTON] & 0x80:
            wp |= MK_RBUTTON
        if ks[VK_MBUTTON] & 0x80:
            wp |= MK_MBUTTON
        if ks[VK_SHIFT] & 0x80:
            wp |= MK_SHIFT
        if ks[VK_CONTROL] & 0x80:
            wp |= MK_CONTROL
        return wp

    def _effective_modifiers(self, modifiers: dict | None, source: str) -> dict | None:
        """
        For explicit human takeover (`source == "human"`), also sample physical host
        Shift/Ctrl/Alt via GetAsyncKeyState so modifier+drag (e.g. Shift+MiddleDrag in CAD)
        works reliably even when the Sidecar WebView is unfocused, CJK IME intercepts Shift,
        or an older WebView instance hasn't reloaded yet. Never touches host state for AI agents.
        """
        if source != "human":
            return modifiers
        base = modifiers if isinstance(modifiers, dict) else {}
        return {
            "shift": bool(base.get("shift")) or bool(user32.GetAsyncKeyState(VK_SHIFT) & 0x8000),
            "ctrl": bool(base.get("ctrl")) or bool(user32.GetAsyncKeyState(VK_CONTROL) & 0x8000),
            "alt": bool(base.get("alt")) or bool(user32.GetAsyncKeyState(VK_MENU) & 0x8000),
        }

    def _sync_modifiers(self, modifiers: dict | None, target: int = 0) -> None:
        """Sync held Shift/Ctrl/Alt into virtual SHM key_state and emit WM_KEYDOWN/UP on transitions."""
        if not modifiers or not isinstance(modifiers, dict):
            return
        ks = self.shm.key_state
        valid_target = bool(target and user32.IsWindow(target))

        if "shift" in modifiers and modifiers["shift"] is not None:
            want = bool(modifiers["shift"])
            cur = bool(ks[VK_SHIFT] & 0x80)
            if want != cur:
                self.shm_plane.set_vk(VK_SHIFT, want)
                self.shm_plane.set_vk(VK_LSHIFT, want)
                if valid_target:
                    msg = WM_KEYDOWN if want else WM_KEYUP
                    user32.PostMessageW(target, msg, VK_SHIFT, make_key_lparam(VK_SHIFT, not want))

        if "ctrl" in modifiers and modifiers["ctrl"] is not None:
            want = bool(modifiers["ctrl"])
            cur = bool(ks[VK_CONTROL] & 0x80)
            if want != cur:
                self.shm_plane.set_vk(VK_CONTROL, want)
                self.shm_plane.set_vk(VK_LCONTROL, want)
                if valid_target:
                    msg = WM_KEYDOWN if want else WM_KEYUP
                    user32.PostMessageW(target, msg, VK_CONTROL, make_key_lparam(VK_CONTROL, not want))

        if "alt" in modifiers and modifiers["alt"] is not None:
            want = bool(modifiers["alt"])
            cur = bool(ks[VK_MENU] & 0x80)
            if want != cur:
                # Update SHM so GetKeyState(VK_MENU) / Qt::AltModifier sees Alt without
                # sending standalone WM_SYSKEYDOWN(VK_MENU) that activates Win32 menu bars.
                self.shm_plane.set_vk(VK_MENU, want)
                self.shm_plane.set_vk(VK_LMENU, want)

    def set_modifiers(
        self,
        shift: bool | None = None,
        ctrl: bool | None = None,
        alt: bool | None = None,
        hwnd: int | str | None = None,
        source: str = "agent",
    ) -> dict:
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            target = 0
            try:
                target = self._target_for_keys(hwnd)
            except Exception:
                target = 0
            mods: dict[str, bool] = {}
            if shift is not None:
                mods["shift"] = bool(shift)
            if ctrl is not None:
                mods["ctrl"] = bool(ctrl)
            if alt is not None:
                mods["alt"] = bool(alt)
            self._sync_modifiers(mods, target=target)
            ks = self.shm.key_state
            return {
                "ok": True,
                "shift": bool(ks[VK_SHIFT] & 0x80),
                "ctrl": bool(ks[VK_CONTROL] & 0x80),
                "alt": bool(ks[VK_MENU] & 0x80),
            }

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
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            explicit = int(hwnd, 0) if isinstance(hwnd, str) else hwnd
            sx, sy = self._to_screen_coords(u, v, explicit, coord_space)
            self._update_cursor_shm(sx, sy)
            root, target, cx, cy = self._hit_test_pod_window(sx, sy, explicit, fresh_windows=True)
            is_popup = _is_non_activating_popup(root)
            if not is_popup:
                self.focus_window(root, target)
            self._sync_modifiers(self._effective_modifiers(modifiers, source), target=target)

            screen_lp = make_lparam(sx, sy)
            client_lp = make_lparam(cx, cy)

            if button == "left" and not is_popup:
                ht = _nc_hittest(root, sx, sy)
                if ht in (_HTCLOSE, _HTMINBUTTON, _HTMAXBUTTON):
                    sc = _dispatch_nc_syscommand(root, ht, sx, sy)
                    return {
                        "ok": True,
                        "root": hex(root),
                        "target": hex(target),
                        "screen": [sx, sy],
                        "nc_hit": sc,
                    }
                if ht == _HTMENU:
                    menu_data = self._extract_native_menu(root, sx, sy)
                    if menu_data is not None:
                        return {
                            "ok": True,
                            "root": hex(root),
                            "target": hex(target),
                            "screen": [sx, sy],
                            "nc_hit": "HTMENU",
                            "native_menu": menu_data,
                        }

            if button == "right":
                vk, msg_down, msg_up = VK_RBUTTON, WM_RBUTTONDOWN, WM_RBUTTONUP
            elif button == "middle":
                vk, msg_down, msg_up = VK_MBUTTON, WM_MBUTTONDOWN, WM_MBUTTONUP
            else:
                vk, msg_down, msg_up = VK_LBUTTON, WM_LBUTTONDOWN, WM_LBUTTONUP

            user32.PostMessageW(target, WM_NCHITTEST, 0, screen_lp)
            user32.PostMessageW(target, WM_SETCURSOR, target, make_lparam(1, WM_MOUSEMOVE))
            user32.PostMessageW(target, WM_MOUSEMOVE, self._mouse_wparam(), client_lp)
            if not is_popup:
                user32.PostMessageW(target, WM_MOUSEACTIVATE, root, make_lparam(1, msg_down))

            self.shm_plane.set_vk(vk, True)
            user32.PostMessageW(target, msg_down, self._mouse_wparam(), client_lp)
            time.sleep(0.025)
            self.shm_plane.set_vk(vk, False)
            user32.PostMessageW(target, msg_up, self._mouse_wparam(), client_lp)

            if double and button == "left":
                time.sleep(0.04)
                self.shm_plane.set_vk(vk, True)
                user32.PostMessageW(target, WM_LBUTTONDBLCLK, self._mouse_wparam(), client_lp)
                time.sleep(0.025)
                self.shm_plane.set_vk(vk, False)
                user32.PostMessageW(target, WM_LBUTTONUP, self._mouse_wparam(), client_lp)

            return {"ok": True, "root": hex(root), "target": hex(target), "screen": [sx, sy], "client": [cx, cy]}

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
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            explicit = int(hwnd, 0) if isinstance(hwnd, str) else hwnd
            sx, sy = self._to_screen_coords(u, v, explicit, coord_space)
            self._update_cursor_shm(sx, sy)
            root, target, cx, cy = self._hit_test_pod_window(sx, sy, explicit, fresh_windows=True)
            is_popup = _is_non_activating_popup(root)
            if not is_popup:
                self.focus_window(root, target)
            self._drag_target_hwnd = target
            self._nc_pressed = None
            self._sync_modifiers(self._effective_modifiers(modifiers, source), target=target)

            if button == "left" and not is_popup:
                ht = _nc_hittest(root, sx, sy)
                if ht in (_HTCLOSE, _HTMINBUTTON, _HTMAXBUTTON):
                    self._nc_pressed = (root, ht)
                    self._drag_target_hwnd = 0
                    return {
                        "ok": True,
                        "root": hex(root),
                        "target": hex(target),
                        "screen": [sx, sy],
                        "nc_hit": ht,
                    }
                if ht == _HTMENU:
                    menu_data = self._extract_native_menu(root, sx, sy)
                    if menu_data is not None:
                        self._nc_pressed = (root, _HTMENU)
                        self._drag_target_hwnd = 0
                        return {
                            "ok": True,
                            "root": hex(root),
                            "target": hex(target),
                            "screen": [sx, sy],
                            "nc_hit": "HTMENU",
                            "native_menu": menu_data,
                        }

            if button == "right":
                vk, msg_down, msg_dbl = VK_RBUTTON, WM_RBUTTONDOWN, _WM_RBUTTONDBLCLK
            elif button == "middle":
                vk, msg_down, msg_dbl = VK_MBUTTON, WM_MBUTTONDOWN, _WM_MBUTTONDBLCLK
            else:
                vk, msg_down, msg_dbl = VK_LBUTTON, WM_LBUTTONDOWN, WM_LBUTTONDBLCLK

            # Synthesize Win32 native double-click (WM_*BUTTONDBLCLK) for Sidecar mouse_down streams
            now_ts = time.monotonic()
            is_dblclk = False
            if self._last_down_info is not None:
                prev_target, prev_btn, prev_sx, prev_sy, prev_ts = self._last_down_info
                dbl_ms = max(350, min(800, int(_nc_user32.GetDoubleClickTime() or 500)))
                if (
                    prev_target == target
                    and prev_btn == button
                    and (now_ts - prev_ts) * 1000.0 <= dbl_ms
                    and abs(sx - prev_sx) <= 6
                    and abs(sy - prev_sy) <= 6
                    and bool(_nc_user32.GetClassLongPtrW(target, _GCL_STYLE) & _CS_DBLCLKS)
                ):
                    msg_down = msg_dbl
                    is_dblclk = True
                    self._last_down_info = None
            if not is_dblclk:
                self._last_down_info = (target, button, sx, sy, now_ts)

            client_lp = make_lparam(cx, cy)
            user32.PostMessageW(target, WM_NCHITTEST, 0, make_lparam(sx, sy))
            user32.PostMessageW(target, WM_SETCURSOR, target, make_lparam(1, WM_MOUSEMOVE))
            user32.PostMessageW(target, WM_MOUSEMOVE, self._mouse_wparam(), client_lp)
            if not is_popup:
                user32.PostMessageW(target, WM_MOUSEACTIVATE, root, make_lparam(1, msg_down))
            self.shm_plane.set_vk(vk, True)
            user32.PostMessageW(target, msg_down, self._mouse_wparam(), client_lp)
            return {"ok": True, "root": hex(root), "target": hex(target), "screen": [sx, sy]}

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
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            explicit = int(hwnd, 0) if isinstance(hwnd, str) else hwnd
            sx, sy = self._to_screen_coords(u, v, explicit, coord_space)
            self._update_cursor_shm(sx, sy)

            if button == "left" and self._nc_pressed is not None:
                nc_root, nc_ht = self._nc_pressed
                self._nc_pressed = None
                self._drag_target_hwnd = 0
                self.shm_plane.set_vk(VK_LBUTTON, False)
                sc = None
                if nc_ht in (_HTCLOSE, _HTMINBUTTON, _HTMAXBUTTON) and user32.IsWindow(nc_root):
                    if _nc_hittest(nc_root, sx, sy) == nc_ht:
                        sc = _dispatch_nc_syscommand(nc_root, nc_ht, sx, sy)
                return {
                    "ok": True,
                    "target": hex(nc_root),
                    "screen": [sx, sy],
                    "nc_hit": sc or nc_ht,
                }

            if self._drag_target_hwnd and user32.IsWindow(self._drag_target_hwnd):
                target = self._drag_target_hwnd
                pt = POINT(sx, sy)
                user32.ScreenToClient(target, ctypes.byref(pt))
                cx, cy = pt.x, pt.y
            else:
                _root, target, cx, cy = self._hit_test_pod_window(sx, sy, explicit)
            self._drag_target_hwnd = 0
            self._sync_modifiers(self._effective_modifiers(modifiers, source), target=target)

            if button == "right":
                vk, msg_up = VK_RBUTTON, WM_RBUTTONUP
            elif button == "middle":
                vk, msg_up = VK_MBUTTON, WM_MBUTTONUP
            else:
                vk, msg_up = VK_LBUTTON, WM_LBUTTONUP

            self.shm_plane.set_vk(vk, False)
            user32.PostMessageW(target, msg_up, self._mouse_wparam(), make_lparam(cx, cy))
            return {"ok": True, "target": hex(target), "screen": [sx, sy]}

    def _extract_native_menu(self, root: int, sx: int, sy: int) -> dict | None:
        hm = _nc_user32.GetMenu(root)
        if not hm:
            return None
        idx = _nc_user32.MenuItemFromPoint(root, hm, POINT(sx, sy))
        if idx < 0:
            return None
        buf = ctypes.create_unicode_buffer(128)
        _nc_user32.GetMenuStringW(hm, idx, buf, 128, _MF_BYPOSITION)
        title, _ = _clean_menu_text(buf.value)

        sub = _nc_user32.GetSubMenu(hm, idx)
        if not sub:
            cmd_id = _nc_user32.GetMenuItemID(hm, idx)
            if cmd_id not in (0, 0xFFFFFFFF):
                user32.PostMessageW(root, _WM_COMMAND, cmd_id & 0xFFFF, 0)
                return {"hwnd": hex(root), "title": title, "direct_command": int(cmd_id), "items": []}
            return None

        items = _read_menu_items(root, sub, menu_pos=idx, depth=0)
        if not items:
            return None

        rc = RECT()
        if _nc_user32.GetMenuItemRect(root, hm, idx, ctypes.byref(rc)):
            ax, ay = rc.left, rc.bottom
        else:
            ax, ay = sx, sy
        bx, by, bw, bh = self.slot.rect()
        anchor_u = max(0.0, min(1.0, (ax - bx) / max(1, bw)))
        anchor_v = max(0.0, min(1.0, (ay - by) / max(1, bh)))
        return {
            "hwnd": hex(root),
            "menu_index": idx,
            "title": title,
            "anchor_u": round(anchor_u, 5),
            "anchor_v": round(anchor_v, 5),
            "items": items,
        }

    def invoke_menu_command(self, hwnd: int | str, command_id: int, source: str = "human") -> dict:
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            root = int(hwnd, 0) if isinstance(hwnd, str) else int(hwnd)
            if not root or not user32.IsWindow(root):
                return {"ok": False, "error": f"Invalid window handle: {hwnd}"}
            self.focus_window(root, root)
            cid = int(command_id) & 0xFFFF
            user32.PostMessageW(root, _WM_COMMAND, cid, 0)
            return {"ok": True, "hwnd": hex(root), "command_id": cid}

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
            self._check_actor(source)
            attach_input_desktop()
            explicit = int(hwnd, 0) if isinstance(hwnd, str) else hwnd
            sx, sy = self._to_screen_coords(u, v, explicit, coord_space)
            self._update_cursor_shm(sx, sy)
            if self._drag_target_hwnd and user32.IsWindow(self._drag_target_hwnd):
                target = self._drag_target_hwnd
                root = target
                pt = POINT(sx, sy)
                user32.ScreenToClient(target, ctypes.byref(pt))
                cx, cy = pt.x, pt.y
            else:
                root, target, cx, cy = self._hit_test_pod_window(sx, sy, explicit)
            self._sync_modifiers(self._effective_modifiers(modifiers, source), target=target)
            user32.PostMessageW(target, WM_MOUSEMOVE, self._mouse_wparam(), make_lparam(cx, cy))
            return {"ok": True, "root": hex(root), "target": hex(target), "screen": [sx, sy]}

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
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            explicit = int(hwnd, 0) if isinstance(hwnd, str) else hwnd
            sx1, sy1 = self._to_screen_coords(u1, v1, explicit, coord_space)
            sx2, sy2 = self._to_screen_coords(u2, v2, explicit, coord_space)

            if button == "right":
                vk, msg_down, msg_up, mk = VK_RBUTTON, WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON
            elif button == "middle":
                vk, msg_down, msg_up, mk = VK_MBUTTON, WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON
            else:
                vk, msg_down, msg_up, mk = VK_LBUTTON, WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON

            self._update_cursor_shm(sx1, sy1)
            root, target, cx1, cy1 = self._hit_test_pod_window(sx1, sy1, explicit, fresh_windows=True)
            if not _is_non_activating_popup(root):
                self.focus_window(root, target)

            user32.PostMessageW(target, WM_MOUSEMOVE, 0, make_lparam(cx1, cy1))
            self.shm_plane.set_vk(vk, True)
            user32.PostMessageW(target, msg_down, mk, make_lparam(cx1, cy1))
            try:
                steps = max(1, steps)
                dt = max(0.005, duration / steps)
                for i in range(1, steps + 1):
                    t = i / steps
                    sx = int(round(sx1 + (sx2 - sx1) * t))
                    sy = int(round(sy1 + (sy2 - sy1) * t))
                    self._update_cursor_shm(sx, sy)
                    pt = POINT(sx, sy)
                    user32.ScreenToClient(target, ctypes.byref(pt))
                    user32.PostMessageW(target, WM_MOUSEMOVE, mk, make_lparam(pt.x, pt.y))
                    time.sleep(dt)
            finally:
                pt_end = POINT(sx2, sy2)
                user32.ScreenToClient(target, ctypes.byref(pt_end))
                self.shm_plane.set_vk(vk, False)
                user32.PostMessageW(target, msg_up, 0, make_lparam(pt_end.x, pt_end.y))
            return {"ok": True, "root": hex(root), "target": hex(target), "from": [sx1, sy1], "to": [sx2, sy2]}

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
            self._check_actor(source)
            attach_input_desktop()
            explicit = int(hwnd, 0) if isinstance(hwnd, str) else hwnd
            sx, sy = self._to_screen_coords(u, v, explicit, coord_space)
            self._update_cursor_shm(sx, sy)
            root, target, _cx, _cy = self._hit_test_pod_window(sx, sy, explicit)
            self._sync_modifiers(self._effective_modifiers(modifiers, source), target=target)
            # WM_MOUSEWHEEL uses screen coords in lParam, wheel delta in HIWORD(wParam), and modifier flags in LOWORD
            mod_flags = self._mouse_wparam()
            wp = ((delta & 0xFFFF) << 16) | mod_flags
            lp = make_lparam(sx, sy)
            user32.PostMessageW(target, WM_MOUSEWHEEL, wp, lp)
            return {"ok": True, "target": hex(target), "screen": [sx, sy], "delta": delta}

    # -----------------------------------------------------------------------
    # Virtual Keyboard & Clipboard Operations
    # -----------------------------------------------------------------------

    def _target_for_keys(self, hwnd: int | str | None = None, prefer_root_for_chrome: bool = False) -> int:
        if hwnd is not None:
            return self._resolve_hwnd(hwnd)
        foc = int(self.shm.focus_hwnd)
        if foc and user32.IsWindow(foc):
            if prefer_root_for_chrome:
                cbuf = ctypes.create_unicode_buffer(128)
                user32.GetClassNameW(foc, cbuf, 128)
                if "Chrome_RenderWidgetHostHWND" in cbuf.value:
                    return self._resolve_hwnd(None)
            return foc
        return self._resolve_hwnd(None)

    def type_text(self, text: str, hwnd: int | str | None = None, interval: float = 0.004, source: str = "agent") -> dict:
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            target = self._target_for_keys(hwnd)
            normalized = text.replace("\r\n", "\n").replace("\r", "\n")
            for ch in normalized:
                if ch == "\n":
                    user32.PostMessageW(target, WM_KEYDOWN, 0x0D, make_key_lparam(0x0D, False))
                    user32.PostMessageW(target, WM_KEYUP, 0x0D, make_key_lparam(0x0D, True))
                else:
                    # Emit UTF-16 code units (properly handles non-BMP Emoji surrogate pairs!)
                    raw_u16 = ch.encode("utf-16-le")
                    for idx in range(0, len(raw_u16), 2):
                        unit = int.from_bytes(raw_u16[idx:idx + 2], "little")
                        user32.PostMessageW(target, WM_CHAR, unit, 1)
                if interval > 0:
                    time.sleep(interval)
            return {"ok": True, "target": hex(target), "chars": len(normalized)}

    def paste_text(self, text: str, hwnd: int | str | None = None, source: str = "agent") -> dict:
        """Instant Unicode/CJK/Emoji input using this Pod's isolated clipboard + Ctrl+V."""
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            target = self._target_for_keys(hwnd, prefer_root_for_chrome=True)
            self.shm_plane.set_clipboard_text(text)
            time.sleep(0.02)
            self.hotkey("ctrl+v", hwnd=target, source=source)
            return {"ok": True, "target": hex(target), "chars": len(text)}

    def hotkey(self, combo: str, hwnd: int | str | None = None, source: str = "agent") -> dict:
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            vk, ctrl, shift, alt = parse_hotkey(combo)
            target = self._target_for_keys(hwnd, prefer_root_for_chrome=True)
            root = int(user32.GetAncestor(target, GA_ROOT) or target)
            if not user32.IsWindow(root):
                root = target
            # Ensure the owning TOP-LEVEL window is virtually active without ever deactivating
            # the parent dialog when `target` is a child control (e.g. Address Bar or File name Edit).
            if int(self.shm.active_hwnd) != root and user32.IsWindow(root):
                self.focus_window(root, target)

            # Native Win32 Edit controls rely on kernel TranslateMessage for Ctrl+A/C/V/X/Z,
            # which does not consult SbieDll's user-mode GetKeyState hook; dispatch directly.
            if ctrl and not shift and not alt and user32.IsWindow(target):
                cbuf = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(target, cbuf, 64)
                if cbuf.value == "Edit" or cbuf.value.startswith("RichEdit"):
                    if vk == ord("A"):
                        user32.PostMessageW(target, EM_SETSEL, 0, -1)
                        return {"ok": True, "target": hex(target), "combo": combo}
                    if vk == ord("C"):
                        user32.PostMessageW(target, WM_COPY, 0, 0)
                        return {"ok": True, "target": hex(target), "combo": combo}
                    if vk == ord("V"):
                        user32.PostMessageW(target, WM_PASTE, 0, 0)
                        return {"ok": True, "target": hex(target), "combo": combo}
                    if vk == ord("X"):
                        user32.PostMessageW(target, WM_CUT, 0, 0)
                        return {"ok": True, "target": hex(target), "combo": combo}
                    if vk == ord("Z"):
                        user32.PostMessageW(target, WM_UNDO, 0, 0)
                        return {"ok": True, "target": hex(target), "combo": combo}

            try:
                if ctrl:
                    self.shm_plane.set_vk(VK_CONTROL, True)
                    self.shm_plane.set_vk(VK_LCONTROL, True)
                    user32.PostMessageW(target, WM_KEYDOWN, VK_CONTROL, make_key_lparam(VK_CONTROL, False))
                if shift:
                    self.shm_plane.set_vk(VK_SHIFT, True)
                    self.shm_plane.set_vk(VK_LSHIFT, True)
                    user32.PostMessageW(target, WM_KEYDOWN, VK_SHIFT, make_key_lparam(VK_SHIFT, False))
                if alt:
                    self.shm_plane.set_vk(VK_MENU, True)
                    self.shm_plane.set_vk(VK_LMENU, True)
                    user32.PostMessageW(target, WM_SYSKEYDOWN, VK_MENU, make_key_lparam(VK_MENU, False, alt=True))

                self.shm_plane.set_vk(vk, True)
                down_msg = WM_SYSKEYDOWN if alt else WM_KEYDOWN
                up_msg = WM_SYSKEYUP if alt else WM_KEYUP
                user32.PostMessageW(target, down_msg, vk, make_key_lparam(vk, False, alt=alt))
                time.sleep(0.025)
                self.shm_plane.set_vk(vk, False)
                user32.PostMessageW(target, up_msg, vk, make_key_lparam(vk, True, alt=alt))
            finally:
                self.shm_plane.set_vk(vk, False)
                if alt:
                    self.shm_plane.set_vk(VK_MENU, False)
                    self.shm_plane.set_vk(VK_LMENU, False)
                    user32.PostMessageW(target, WM_KEYUP, VK_MENU, make_key_lparam(VK_MENU, True))
                if shift:
                    self.shm_plane.set_vk(VK_SHIFT, False)
                    self.shm_plane.set_vk(VK_LSHIFT, False)
                    user32.PostMessageW(target, WM_KEYUP, VK_SHIFT, make_key_lparam(VK_SHIFT, True))
                if ctrl:
                    self.shm_plane.set_vk(VK_CONTROL, False)
                    self.shm_plane.set_vk(VK_LCONTROL, False)
                    user32.PostMessageW(target, WM_KEYUP, VK_CONTROL, make_key_lparam(VK_CONTROL, True))

            return {"ok": True, "target": hex(target), "combo": combo}

    def clipboard_get(self) -> str:
        with self._lock:
            if self._closed:
                raise RuntimeError(f"Pod {self.pod_id} is closed")
            return self.shm_plane.get_clipboard_text()

    def clipboard_set(self, text: str) -> dict:
        with self._lock:
            if self._closed:
                raise RuntimeError(f"Pod {self.pod_id} is closed")
            self.shm_plane.set_clipboard_text(text)
            return {"ok": True, "clip_seq": int(self.shm.clip_seq), "len": len(text)}

    # -----------------------------------------------------------------------
    # On-Demand Vision (Screenshot) & Cross-Sandbox UIA @Ref Perception
    # -----------------------------------------------------------------------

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
        """
        Lock-free on-demand GDI capture of this Pod's Virtual Monitor / Tile.
        When annotate_uia=True, paints Set-of-Mark (@1..@N) UIA bounding boxes & badges
        onto the image and returns the matched elements list alongside the image.
        """
        attach_input_desktop()
        if hwnd is not None:
            with self._lock:
                h = self._resolve_hwnd(hwnd)
            rc = RECT()
            user32.GetWindowRect(h, ctypes.byref(rc))
            x, y, w, h_px = rc.left, rc.top, max(1, rc.right - rc.left), max(1, rc.bottom - rc.top)
        else:
            x, y, w, h_px = self.slot.rect()

        hdc_screen = user32.GetDC(None)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h_px)
        old = gdi32.SelectObject(hdc_mem, hbmp)
        try:
            # Plain SRCCOPY avoids DWM layered-window pipeline flush (CAPTUREBLT causes ~1.7x lag & host stutter)
            if not gdi32.BitBlt(hdc_mem, 0, 0, w, h_px, hdc_screen, x, y, SRCCOPY):
                raise RuntimeError("BitBlt failed")
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h_px
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            buf = ctypes.create_string_buffer(w * h_px * 4)
            if gdi32.GetDIBits(hdc_mem, hbmp, 0, h_px, buf, ctypes.byref(bmi), DIB_RGB_COLORS) == 0:
                raise RuntimeError("GetDIBits failed")
            img = Image.frombuffer("RGB", (w, h_px), buf, "raw", "BGRX", 0, 1)
        finally:
            gdi32.SelectObject(hdc_mem, old)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_screen)

        fmt_up = fmt.upper()
        if max_width > 0 and img.width > max_width:
            nh = max(1, int(img.height * (max_width / img.width)))
            resample = Image.Resampling.BILINEAR if fmt_up == "JPEG" else Image.Resampling.LANCZOS
            img = img.resize((max_width, nh), resample)

        som_elements: list[dict] | None = None
        if annotate_uia:
            try:
                snap = self.uia_snapshot(hwnd=hwnd, max_nodes=120, include_text=False)
                som_elements = snap.get("elements") or []
                img = draw_som_overlay(img, som_elements, (x, y, w, h_px))
            except Exception:
                som_elements = []

        res: dict = {"ok": True, "width": img.width, "height": img.height, "rect": [x, y, w, h_px]}
        if annotate_uia:
            res["annotate_uia"] = True
            res["uia_count"] = len(som_elements or [])
            res["elements"] = som_elements or []
        if out_path:
            os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
            img.save(out_path, format=fmt_up)
            res["path"] = out_path
        if as_base64 or not out_path:
            bio = io.BytesIO()
            save_kwargs = {"quality": max(30, min(98, int(quality)))} if fmt_up == "JPEG" else {}
            img.save(bio, format=fmt_up, **save_kwargs)
            res["mime"] = "image/jpeg" if fmt_up == "JPEG" else "image/png"
            res["base64"] = base64.b64encode(bio.getvalue()).decode("ascii")
        return res

    def screenshot_bytes(self, max_width: int = 1920, fmt: str = "JPEG", quality: int = 90) -> bytes | None:
        """Fast raw-bytes GDI fallback capture without Base64 encode/decode overhead."""
        attach_input_desktop()
        x, y, w, h_px = self.slot.rect()
        hdc_screen = user32.GetDC(None)
        if not hdc_screen:
            return None
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h_px)
        if not hdc_mem or not hbmp:
            if hbmp:
                gdi32.DeleteObject(hbmp)
            if hdc_mem:
                gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_screen)
            return None
        old = gdi32.SelectObject(hdc_mem, hbmp)
        try:
            if not gdi32.BitBlt(hdc_mem, 0, 0, w, h_px, hdc_screen, x, y, SRCCOPY):
                return None
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h_px
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            buf = ctypes.create_string_buffer(w * h_px * 4)
            if gdi32.GetDIBits(hdc_mem, hbmp, 0, h_px, buf, ctypes.byref(bmi), DIB_RGB_COLORS) == 0:
                return None
            img = Image.frombuffer("RGB", (w, h_px), buf, "raw", "BGRX", 0, 1)
        finally:
            gdi32.SelectObject(hdc_mem, old)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_screen)

        fmt_up = fmt.upper()
        if max_width > 0 and img.width > max_width:
            nh = max(1, int(img.height * (max_width / img.width)))
            img = img.resize((max_width, nh), Image.Resampling.BILINEAR if fmt_up == "JPEG" else Image.Resampling.LANCZOS)
        bio = io.BytesIO()
        save_kwargs = {"quality": max(30, min(98, int(quality)))} if fmt_up == "JPEG" else {}
        img.save(bio, format=fmt_up, **save_kwargs)
        return bio.getvalue()

    def uia_snapshot(
        self,
        hwnd: int | str | None = None,
        filter_text: str | None = None,
        max_nodes: int = 200,
        include_text: bool = False,
    ) -> dict:
        """
        Lock-free cross-sandbox UIA tree snapshot assigning compact @1, @2, ... refs with Pod-normalized (u, v).
        Uses native C++ agentpod_uia.dll (CUIAutomation8 + IUIAutomationCacheRequest + Web Wrapper Skip)
        with automatic fallback to Python uiautomation if the DLL is unavailable.
        """
        with self._lock:
            if self._closed:
                raise RuntimeError(f"Pod {self.pod_id} is closed")
            attach_input_desktop()
            root_hwnd = self._resolve_hwnd(hwnd)
            mon_rect = self.slot.rect()

        # Run native UIA traversal OUTSIDE self._lock so streaming & human input never stall!
        snap: dict | None = None
        if self._uia_session.available:
            snap = self._uia_session.snapshot(
                root_hwnd=root_hwnd,
                mon_rect=mon_rect,
                filter_text=filter_text,
                max_elements=max(1, min(500, int(max_nodes))),
                include_text=bool(include_text),
            )

        if snap is None:
            # Fallback: legacy Python uiautomation traversal
            import uiautomation as auto

            mx, my, mw, mh = mon_rect
            interactive_types = {
                "EditControl", "ButtonControl", "HyperlinkControl", "CheckBoxControl",
                "RadioButtonControl", "ComboBoxControl", "MenuItemControl", "TabItemControl",
                "ListItemControl", "DocumentControl",
            }
            if include_text:
                interactive_types.add("TextControl")
            items: list[dict] = []
            filt = filter_text.lower() if filter_text else None
            with auto.UIAutomationInitializerInThread():
                ctrl = auto.ControlFromHandle(root_hwnd)
                if not ctrl:
                    return {"ok": False, "error": "ControlFromHandle failed"}
                stack = [(ctrl, 0)]
                visited = 0
                ref_idx = 1
                while stack and visited < max_nodes:
                    node, depth = stack.pop()
                    visited += 1
                    ctype = node.ControlTypeName
                    name = (node.Name or "").strip()
                    rect = node.BoundingRectangle
                    has_box = bool(rect and rect.right > rect.left and rect.bottom > rect.top)
                    if ctype in interactive_types and has_box and (name or ctype == "EditControl"):
                        if not filt or (filt in name.lower()) or (filt in ctype.lower()):
                            cx = (rect.left + rect.right) / 2.0
                            cy = (rect.top + rect.bottom) / 2.0
                            u = round((cx - mx) / max(1, mw), 4)
                            v = round((cy - my) / max(1, mh), 4)
                            if 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0:
                                ref = f"@{ref_idx}"
                                ref_idx += 1
                                items.append({
                                    "ref": ref,
                                    "type": ctype.replace("Control", ""),
                                    "name": name[:100],
                                    "u": u,
                                    "v": v,
                                    "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
                                    "hwnd": hex(root_hwnd),
                                })
                    if depth < 14:
                        try:
                            children = node.GetChildren()
                        except Exception:
                            children = []
                        for ch in reversed(children[:40]):
                            stack.append((ch, depth + 1))
            snap = {
                "ok": True,
                "engine": "python_fallback",
                "hwnd": hex(root_hwnd),
                "visited": visited,
                "count": len(items),
                "elements": items,
            }

        cur_wins = self.list_windows()
        refs = {el["ref"]: el for el in (snap.get("elements") or [])}
        with self._lock:
            self._uia_refs = refs
            self._last_uia_snapshot = snap
            self._last_uia_windows = cur_wins
            self._last_uia_ts = time.time()
        return snap

    def uia_diff(
        self,
        hwnd: int | str | None = None,
        filter_text: str | None = None,
        max_nodes: int = 200,
    ) -> dict:
        """
        Visual Memory diff: captures a fresh UIA snapshot and compares against the previous
        snapshot for this Pod, highlighting newly appeared #32770 dialogs, added/removed @Refs,
        and value/toggle/expand/enabled state changes.
        """
        with self._lock:
            prev_snap = self._last_uia_snapshot
            prev_wins = self._last_uia_windows
        curr_snap = self.uia_snapshot(hwnd=hwnd, filter_text=filter_text, max_nodes=max_nodes)
        with self._lock:
            curr_wins = self._last_uia_windows
        diff = compute_uia_diff(prev_snap, curr_snap, prev_wins, curr_wins)
        diff["engine"] = curr_snap.get("engine", "unknown")
        diff["elapsed_ms"] = curr_snap.get("elapsed_ms", 0)
        diff["total_elements"] = curr_snap.get("count", 0)
        return diff

    def uia_act(
        self,
        ref: str,
        button: str = "left",
        double: bool = False,
        mode: str = "auto",
        source: str = "agent",
    ) -> dict:
        """
        Dual-track semantic trigger on a @Ref from the latest uia_snapshot:
          1. Prefer native UIA Pattern (Invoke / Toggle / SelectionItem / ExpandCollapse / LegacyIAccessible)
             when button=='left' and not double and mode != 'click'.
          2. Automatically fall back to AgentPod virtual (u, v) click if Pattern is unsupported.
        """
        self._check_actor(source)
        with self._lock:
            if ref not in self._uia_refs:
                raise KeyError(f"Unknown ref {ref!r}. Call uia_snapshot first.")
            el = dict(self._uia_refs[ref])

        m = (mode or "auto").strip().lower()
        if m not in ("auto", "invoke", "toggle", "expand", "collapse", "select", "click"):
            raise ValueError(f"Unsupported uia_act mode {mode!r}; allowed: auto, invoke, toggle, expand, collapse, select, click")

        if button == "left" and not double and m != "click" and self._uia_session.available:
            ok, method = self._uia_session.act_ref(ref, mode=m)
            if ok:
                return {
                    "ok": True,
                    "ref": ref,
                    "element": el.get("name", ""),
                    "method": method,
                    "u": el["u"],
                    "v": el["v"],
                    "hwnd": el["hwnd"],
                }

        res = self.click(el["u"], el["v"], button=button, double=double, hwnd=el["hwnd"], coord_space="pod", source=source)
        res["ref"] = ref
        res["element"] = el.get("name", "")
        res["method"] = "virtual_click_fallback"
        return res

    def uia_fill(
        self,
        ref: str,
        text: str,
        clear_first: bool = True,
        submit: bool = False,
        source: str = "agent",
    ) -> dict:
        """
        Dual-track semantic fill on a @Ref input element:
          1. Prefer native UIA ValuePattern::SetValue (0ms instant fill with read-back verification)
             when clear_first=True.
          2. Automatically fall back to virtual click + Ctrl+A + isolated clipboard paste_text.
        """
        self._check_actor(source)
        with self._lock:
            if ref not in self._uia_refs:
                raise KeyError(f"Unknown ref {ref!r}. Call uia_snapshot first.")
            el = dict(self._uia_refs[ref])

        method = "virtual_paste_fallback"
        filled_natively = False
        if clear_first and self._uia_session.available:
            ok, pat_method = self._uia_session.fill_ref(ref, text)
            if ok:
                filled_natively = True
                method = pat_method or "ValuePattern"

        if not filled_natively:
            self.click(el["u"], el["v"], hwnd=el["hwnd"], coord_space="pod", source=source)
            time.sleep(0.08)
            if clear_first:
                self.hotkey("ctrl+a", hwnd=el["hwnd"], source=source)
                time.sleep(0.04)
            self.paste_text(text, hwnd=el["hwnd"], source=source)

        if submit:
            if filled_natively:
                # Focus element before sending Enter so web forms submit cleanly
                self.click(el["u"], el["v"], hwnd=el["hwnd"], coord_space="pod", source=source)
                time.sleep(0.04)
            else:
                time.sleep(0.05)
            self.hotkey("enter", hwnd=el["hwnd"], source=source)

        return {
            "ok": True,
            "ref": ref,
            "element": el.get("name", ""),
            "method": method,
            "chars": len(text),
            "submitted": submit,
        }

    # -----------------------------------------------------------------------
    # File Discovery & Export (Sandbox -> Host & Shared Work Volume)
    # -----------------------------------------------------------------------

    def list_files(self, filter_ext: str | None = None, include_cache: bool = False, limit: int = 200) -> dict:
        """
        List files produced inside this Pod's shared work_dir and sandbox drive mirror,
        filtering out noisy browser cache/profile directories by default.
        """
        skip_dirs = {
            "cache", "code cache", "gpucache", "dawngraphitecache", "dawnwebgpucache",
            "grshadercache", "shadercache", "service worker", "indexeddb", "local storage",
            "session storage", "blob_storage", "crashpad", "safebrowsing", "optimizationguide",
            "agentpod_chrome_", "agentpod_vsc_", "agentpod_ff_", "pod_chrome_", "pod_vsc_", "pod_ff_",
        }
        ext = filter_ext.lower() if filter_ext else None
        if ext and not ext.startswith("."):
            ext = "." + ext

        work_files: list[dict] = []
        sandbox_files: list[dict] = []

        # 1. Shared work volume (direct host pass-through via OpenFilePath) — never follow junctions/symlinks
        if os.path.isdir(self.work_dir) and not _is_reparse_point(self.work_dir):
            for root, dirs, files in os.walk(self.work_dir, followlinks=False):
                dirs[:] = [d for d in dirs if not _is_reparse_point(os.path.join(root, d))]
                for fn in files:
                    if ext and not fn.lower().endswith(ext):
                        continue
                    fp = os.path.join(root, fn)
                    if _is_reparse_point(fp):
                        continue
                    try:
                        st = os.lstat(fp)
                        work_files.append({
                            "source": "work_dir",
                            "virtual_path": fp,
                            "host_path": fp,
                            "size": st.st_size,
                            "mtime": st.st_mtime,
                        })
                    except OSError:
                        pass
                    if len(work_files) >= limit:
                        break
                if len(work_files) >= limit:
                    break

        # 2. Sandbox drive mirror (C:\Sandbox\<user>\<box>\drive\<L>\...) — never follow junctions/symlinks
        drive_root = os.path.join(self.sandbox_root, "drive") if self.sandbox_root else ""
        if drive_root and os.path.isdir(drive_root) and not _is_reparse_point(drive_root):
            for root, dirs, files in os.walk(drive_root, followlinks=False):
                dirs[:] = [
                    d for d in dirs
                    if not _is_reparse_point(os.path.join(root, d))
                    and (
                        include_cache
                        or (
                            d.lower() not in skip_dirs
                            and not any(d.lower().startswith(p) for p in skip_dirs if p.endswith("_"))
                        )
                    )
                ]
                for fn in files:
                    if ext and not fn.lower().endswith(ext):
                        continue
                    fp = os.path.join(root, fn)
                    if _is_reparse_point(fp):
                        continue
                    rel = os.path.relpath(fp, drive_root)
                    parts = rel.split(os.sep, 1)
                    virt = f"{parts[0]}:\\{parts[1]}" if len(parts) == 2 else rel
                    try:
                        st = os.lstat(fp)
                        sandbox_files.append({
                            "source": "sandbox",
                            "virtual_path": virt,
                            "host_path": fp,
                            "size": st.st_size,
                            "mtime": st.st_mtime,
                        })
                    except OSError:
                        pass
                    if len(sandbox_files) >= limit:
                        break
                if len(sandbox_files) >= limit:
                    break

        work_files.sort(key=lambda x: x["mtime"], reverse=True)
        sandbox_files.sort(key=lambda x: x["mtime"], reverse=True)
        return {
            "ok": True,
            "work_dir": self.work_dir,
            "sandbox_root": self.sandbox_root,
            "work_files": work_files[:limit],
            "sandbox_files": sandbox_files[:limit],
        }

    def export_file(self, sandbox_path: str, host_dest: str) -> dict:
        """
        Safely copy a file generated inside this Pod's sandbox or work_dir to an allowed host export root.
        Uses kernel handle resolution (GetFinalPathNameByHandleW) and reparse-point rejection to block
        NTFS Junction / symlink escapes and TOCTOU races.
        """
        if not self.sandbox_root:
            raise RuntimeError("Sandbox root unknown")
        if not isinstance(sandbox_path, str) or not sandbox_path.strip():
            raise ValueError("sandbox_path is required")
        if not isinstance(host_dest, str) or not host_dest.strip():
            raise ValueError("host_dest is required")

        # Resolve virtual drive path (e.g. 'C:\foo\bar.txt') into sandbox mirror path
        cand = sandbox_path.strip()
        if len(cand) >= 3 and cand[1] == ":" and cand[2] in ("\\", "/"):
            drive_letter = cand[0].upper()
            sub = cand[3:].lstrip("\\/")
            mirror = os.path.abspath(os.path.join(self.sandbox_root, "drive", drive_letter, sub))
            src = mirror if os.path.exists(mirror) else os.path.abspath(cand)
        else:
            src = os.path.abspath(cand)

        sb_real = os.path.realpath(self.sandbox_root)
        wk_real = os.path.realpath(self.work_dir)
        if not (_path_is_within(src, sb_real) or _path_is_within(src, wk_real)):
            raise PermissionError(f"Refusing to export path outside this Pod's sandbox/work_dir: {src}")
        if not os.path.exists(src):
            raise FileNotFoundError(f"Sandboxed file not found: {src}")
        if _is_reparse_point(src) or _has_reparse_ancestor(src, sb_real if _path_is_within(src, sb_real) else wk_real):
            raise PermissionError(f"Refusing to export symlink/junction reparse point: {src}")

        # Validate destination is strictly inside an allowed export root (prevents arbitrary host file overwrite)
        dest_raw = os.path.abspath(host_dest.strip())
        if os.path.isdir(dest_raw) or host_dest.strip().endswith(("\\", "/")):
            dest = os.path.join(dest_raw, os.path.basename(src))
        else:
            dest = dest_raw

        allowed_roots = _allowed_export_roots(self.work_dir)
        dest_parent_real = os.path.realpath(os.path.dirname(dest))
        dest_final_check = os.path.join(dest_parent_real, os.path.basename(dest))
        if not any(_path_is_within(dest_final_check, r) for r in allowed_roots):
            raise PermissionError(
                f"Refusing to write outside allowed export roots ({allowed_roots}): {dest}. "
                "Set AGENTPOD_EXPORT_ROOT to authorize additional host export folders."
            )
        if _has_reparse_ancestor(dest_parent_real) or (os.path.exists(dest) and _is_reparse_point(dest)):
            raise PermissionError(f"Refusing to write through symlink/junction destination: {dest}")

        # Open source handle once, verify kernel-resolved final path on the live handle, and stream copy (TOCTOU-free)
        with open(src, "rb") as src_f:
            real_handle_path = _final_path_from_handle(src_f.fileno())
            if not (_path_is_within(real_handle_path, sb_real) or _path_is_within(real_handle_path, wk_real)):
                raise PermissionError(f"Refusing to export resolved path outside Pod sandbox/work_dir: {real_handle_path}")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as dst_f:
                shutil.copyfileobj(src_f, dst_f, length=256 * 1024)

        return {"ok": True, "src": real_handle_path, "dest": dest, "size": os.path.getsize(dest)}

    # -----------------------------------------------------------------------
    # Teardown
    # -----------------------------------------------------------------------

    def terminate(self, clean_files: bool = False):
        with self._lock:
            subprocess.run([START_EXE, f"/box:{self.box_name}", "/terminate"], capture_output=True)
            time.sleep(0.3)
            self._uia_refs.clear()
            self._hidden_hwnds.clear()
            self._win_cache.clear()
            self._win_cache_ts = 0.0
            self._drag_target_hwnd = 0
            if clean_files:
                user = os.environ.get("USERNAME", "")
                sb_dir = rf"C:\Sandbox\{user}\{self.box_name}"
                if user and os.path.isdir(sb_dir):
                    shutil.rmtree(sb_dir, ignore_errors=True)

    def close(self, terminate_apps: bool = True, clean_files: bool = False):
        with self._lock:
            self._closed = True
            if terminate_apps:
                self.terminate(clean_files=clean_files)
            self._uia_session.close()
            self.shm_plane.close()
