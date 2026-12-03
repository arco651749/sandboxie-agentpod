"""
Low-level Win32 bindings, AGENTPOD_SHM ABI layout (matching Sandboxie/core/dll/agentpod_shm.h),
keyboard VK parsing, desktop attachment, and taskbar hiding helpers.
"""
import ctypes
from ctypes import wintypes
import threading

AGENTPOD_SHM_MAGIC          = 0x444F5041  # 'APOD'
AGENTPOD_SHM_VERSION        = 1
AGENTPOD_FLAG_ENABLED       = 0x00000001
AGENTPOD_FLAG_CONFINE_MON   = 0x00000002
AGENTPOD_FLAG_VIRTUAL_INPUT = 0x00000004
AGENTPOD_FLAG_VIRTUAL_CLIP  = 0x00000008
AGENTPOD_FLAG_HIDE_TASKBAR  = 0x00000010
AGENTPOD_CLIP_MAX_BYTES     = 1024 * 1024
AGENTPOD_SHM_PREFIX         = "Local\\SbieAgentPod_"

CF_TEXT        = 1
CF_UNICODETEXT = 13

# Win32 window messages
WM_ACTIVATE      = 0x0006
WM_SETFOCUS      = 0x0007
WM_KILLFOCUS     = 0x0008
WM_CLOSE         = 0x0010
WM_SETCURSOR     = 0x0020
WM_MOUSEACTIVATE = 0x0021
WM_NCHITTEST     = 0x0084
WM_NCACTIVATE    = 0x0086
WM_KEYDOWN       = 0x0100
WM_KEYUP         = 0x0101
WM_CHAR          = 0x0102
WM_SYSKEYDOWN    = 0x0104
WM_SYSKEYUP      = 0x0105
WM_MOUSEMOVE     = 0x0200
WM_LBUTTONDOWN   = 0x0201
WM_LBUTTONUP     = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONDOWN   = 0x0204
WM_RBUTTONUP     = 0x0205
WM_MBUTTONDOWN   = 0x0207
WM_MBUTTONUP     = 0x0208
WM_MOUSEWHEEL    = 0x020A

WA_INACTIVE = 0
WA_ACTIVE   = 1
MK_LBUTTON  = 0x0001
MK_RBUTTON  = 0x0002
MK_SHIFT    = 0x0004
MK_CONTROL  = 0x0008
MK_MBUTTON  = 0x0010

VK_LBUTTON  = 0x01
VK_RBUTTON  = 0x02
VK_MBUTTON  = 0x04
VK_BACK     = 0x08
VK_TAB      = 0x09
VK_RETURN   = 0x0D
VK_SHIFT    = 0x10
VK_CONTROL  = 0x11
VK_MENU     = 0x12
VK_ESCAPE   = 0x1B
VK_SPACE    = 0x20
VK_PRIOR    = 0x21
VK_NEXT     = 0x22
VK_END      = 0x23
VK_HOME     = 0x24
VK_LEFT     = 0x25
VK_UP       = 0x26
VK_RIGHT    = 0x27
VK_DOWN     = 0x28
VK_INSERT   = 0x2D
VK_DELETE   = 0x2E
VK_LSHIFT   = 0xA0
VK_LCONTROL = 0xA2
VK_LMENU    = 0xA4

KEY_NAME_TO_VK: dict[str, int] = {
    "backspace": VK_BACK, "bs": VK_BACK,
    "tab": VK_TAB,
    "enter": VK_RETURN, "return": VK_RETURN,
    "shift": VK_SHIFT, "ctrl": VK_CONTROL, "control": VK_CONTROL, "alt": VK_MENU,
    "esc": VK_ESCAPE, "escape": VK_ESCAPE,
    "space": VK_SPACE,
    "pageup": VK_PRIOR, "pgup": VK_PRIOR,
    "pagedown": VK_NEXT, "pgdn": VK_NEXT,
    "end": VK_END, "home": VK_HOME,
    "left": VK_LEFT, "up": VK_UP, "right": VK_RIGHT, "down": VK_DOWN,
    "insert": VK_INSERT, "ins": VK_INSERT,
    "delete": VK_DELETE, "del": VK_DELETE,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77,
    "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, "\\": 0xDC,
    ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "`": 0xC0,
}
for _c in "abcdefghijklmnopqrstuvwxyz":
    KEY_NAME_TO_VK[_c] = ord(_c.upper())
for _d in "0123456789":
    KEY_NAME_TO_VK[_d] = ord(_d)

PAGE_READWRITE = 0x04
FILE_MAP_ALL_ACCESS = 0x000F001F
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
SDDL_REVISION_1 = 1
MAPVK_VK_TO_VSC = 0
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
HWND_TOP = 0


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class AGENTPOD_SHM(ctypes.Structure):
    _pack_ = 8
    _fields_ = [
        ("magic", wintypes.ULONG),
        ("version", wintypes.ULONG),
        ("flags", wintypes.ULONG),
        ("seq", wintypes.ULONG),

        ("mon_left", wintypes.LONG),
        ("mon_top", wintypes.LONG),
        ("mon_right", wintypes.LONG),
        ("mon_bottom", wintypes.LONG),

        ("cursor_x", wintypes.LONG),
        ("cursor_y", wintypes.LONG),
        ("last_msg_x", wintypes.LONG),
        ("last_msg_y", wintypes.LONG),
        ("cursor_clipped", wintypes.ULONG),
        ("clip_left", wintypes.LONG),
        ("clip_top", wintypes.LONG),
        ("clip_right", wintypes.LONG),
        ("clip_bottom", wintypes.LONG),

        ("fg_hwnd", ctypes.c_uint64),
        ("active_hwnd", ctypes.c_uint64),
        ("focus_hwnd", ctypes.c_uint64),
        ("capture_hwnd", ctypes.c_uint64),

        ("key_state", ctypes.c_ubyte * 256),
        ("key_pressed_since", ctypes.c_ubyte * 256),

        ("clip_lock", wintypes.LONG),
        ("clip_seq", wintypes.ULONG),
        ("clip_owner_hwnd", ctypes.c_uint64),
        ("clip_format", wintypes.ULONG),
        ("clip_size", wintypes.ULONG),
        ("clip_data", ctypes.c_ubyte * AGENTPOD_CLIP_MAX_BYTES),
    ]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.ULONG)
]
advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL

kernel32.CreateFileMappingW.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD,
    wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR
]
kernel32.CreateFileMappingW.restype = wintypes.HANDLE
kernel32.MapViewOfFile.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t
]
kernel32.MapViewOfFile.restype = ctypes.c_void_p
kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.LocalFree.argtypes = [wintypes.HLOCAL]

user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
user32.OpenInputDesktop.restype = wintypes.HANDLE
user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
user32.SetThreadDesktop.restype = wintypes.BOOL
user32.CloseDesktop.argtypes = [wintypes.HANDLE]
user32.CloseDesktop.restype = wintypes.BOOL

user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.SendNotifyMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendNotifyMessageW.restype = wintypes.BOOL
user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
user32.ScreenToClient.restype = wintypes.BOOL
user32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, POINT, wintypes.UINT]
user32.ChildWindowFromPointEx.restype = wintypes.HWND
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wintypes.UINT
]
user32.SetWindowPos.restype = wintypes.BOOL
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.BitBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD
]
gdi32.BitBlt.restype = wintypes.BOOL
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.GetDIBits.argtypes = [
    wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
    ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT
]
gdi32.GetDIBits.restype = ctypes.c_int

_tls_desktop = threading.local()


def attach_input_desktop() -> bool:
    """Attach the calling thread to WinSta0\\Default so Win32/UIA/BitBlt target real sandbox windows."""
    if getattr(_tls_desktop, "attached", False):
        return True
    hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
    if not hdesk:
        return False
    ok = bool(user32.SetThreadDesktop(hdesk))
    user32.CloseDesktop(hdesk)
    if ok:
        _tls_desktop.attached = True
    return ok


def make_lparam(low: int, high: int) -> int:
    return ((high & 0xFFFF) << 16) | (low & 0xFFFF)


def make_key_lparam(vk: int, is_up: bool = False, alt: bool = False) -> int:
    sc = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC) & 0xFF
    lp = 1 | (sc << 16)
    if alt:
        lp |= (1 << 29)
    if is_up:
        lp |= (1 << 30) | (1 << 31)
    return lp


def parse_hotkey(combo: str) -> tuple[int, bool, bool, bool]:
    """Parse 'ctrl+shift+t', 'enter', 'alt+f4' -> (vk, ctrl, shift, alt)."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    ctrl = shift = alt = False
    main_key = None
    for p in parts:
        if p in ("ctrl", "control"):
            ctrl = True
        elif p == "shift":
            shift = True
        elif p == "alt":
            alt = True
        else:
            main_key = p
    if not main_key:
        raise ValueError(f"Invalid hotkey combo (missing main key): {combo!r}")
    if main_key not in KEY_NAME_TO_VK:
        raise ValueError(f"Unsupported key name {main_key!r} in combo {combo!r}")
    return KEY_NAME_TO_VK[main_key], ctrl, shift, alt


_taskbar_lock = threading.Lock()


def hide_window_from_taskbar(hwnd: int) -> bool:
    """Thread-safe best-effort removal of a sandboxed window from host Taskbar via ITaskbarList::DeleteTab."""
    with _taskbar_lock:
        try:
            import comtypes

            CLSID_TaskbarList = comtypes.GUID("{56FDF344-FD6D-11d0-958A-006097C9A090}")
            IID_ITaskbarList = comtypes.GUID("{56FDF342-FD6D-11d0-958A-006097C9A090}")

            class ITaskbarList(comtypes.IUnknown):
                _iid_ = IID_ITaskbarList
                _methods_ = [
                    comtypes.COMMETHOD([], ctypes.HRESULT, "HrInit"),
                    comtypes.COMMETHOD([], ctypes.HRESULT, "AddTab", (["in"], wintypes.HWND, "hwnd")),
                    comtypes.COMMETHOD([], ctypes.HRESULT, "DeleteTab", (["in"], wintypes.HWND, "hwnd")),
                    comtypes.COMMETHOD([], ctypes.HRESULT, "ActivateTab", (["in"], wintypes.HWND, "hwnd")),
                    comtypes.COMMETHOD([], ctypes.HRESULT, "SetActiveAlt", (["in"], wintypes.HWND, "hwnd")),
                ]

            # Note: do not CoUninitialize() here on worker threads that may also run UIA COM
            comtypes.CoInitialize()
            tbl = comtypes.CoCreateInstance(CLSID_TaskbarList, interface=ITaskbarList)
            tbl.HrInit()
            tbl.DeleteTab(hwnd)
            return True
        except Exception:
            return False


class PodSharedMemory:
    """Low-Integrity Shared Memory plane shared between Host Daemon and all processes in 1 Sandboxie Box."""

    def __init__(self, box_name: str, mon_rect: tuple[int, int, int, int] | None = None, hide_taskbar: bool = False):
        self.box_name = box_name
        self.shm_name = f"{AGENTPOD_SHM_PREFIX}{box_name}"
        self.hmap = None
        self.view_addr = None
        self.shm: AGENTPOD_SHM | None = None
        self._open_or_create(mon_rect, hide_taskbar)

    def _open_or_create(self, mon_rect, hide_taskbar: bool):
        p_sd = wintypes.LPVOID()
        ok = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            "D:(A;;GA;;;WD)S:(ML;;NW;;;LW)", SDDL_REVISION_1, ctypes.byref(p_sd), None
        )
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

        sa = SECURITY_ATTRIBUTES()
        sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
        sa.lpSecurityDescriptor = p_sd
        sa.bInheritHandle = False

        hmap = kernel32.CreateFileMappingW(
            INVALID_HANDLE_VALUE, ctypes.byref(sa), PAGE_READWRITE,
            0, ctypes.sizeof(AGENTPOD_SHM), self.shm_name,
        )
        err = ctypes.get_last_error()
        kernel32.LocalFree(p_sd)
        if not hmap:
            raise ctypes.WinError(err)

        addr = kernel32.MapViewOfFile(hmap, FILE_MAP_ALL_ACCESS, 0, 0, ctypes.sizeof(AGENTPOD_SHM))
        if not addr:
            err = ctypes.get_last_error()
            kernel32.CloseHandle(hmap)
            raise ctypes.WinError(err)

        self.hmap = hmap
        self.view_addr = addr
        self.shm = AGENTPOD_SHM.from_address(addr)

        if self.shm.magic != AGENTPOD_SHM_MAGIC:
            ctypes.memset(addr, 0, ctypes.sizeof(AGENTPOD_SHM))
            self.shm.magic = AGENTPOD_SHM_MAGIC
            self.shm.version = AGENTPOD_SHM_VERSION
            self.shm.flags = (
                AGENTPOD_FLAG_ENABLED
                | AGENTPOD_FLAG_CONFINE_MON
                | AGENTPOD_FLAG_VIRTUAL_INPUT
                | AGENTPOD_FLAG_VIRTUAL_CLIP
                | (AGENTPOD_FLAG_HIDE_TASKBAR if hide_taskbar else 0)
            )
            self.shm.clip_seq = 1
            self.shm.seq = 1

        if mon_rect is not None:
            self.set_monitor_rect(*mon_rect)

    def set_monitor_rect(self, x: int, y: int, w: int, h: int):
        assert self.shm is not None
        self.shm.mon_left = x
        self.shm.mon_top = y
        self.shm.mon_right = x + w
        self.shm.mon_bottom = y + h
        self.shm.cursor_x = x + w // 2
        self.shm.cursor_y = y + h // 2
        self.shm.last_msg_x = self.shm.cursor_x
        self.shm.last_msg_y = self.shm.cursor_y
        self.shm.seq += 1

    def get_monitor_rect(self) -> tuple[int, int, int, int]:
        assert self.shm is not None
        return (
            int(self.shm.mon_left),
            int(self.shm.mon_top),
            int(self.shm.mon_right - self.shm.mon_left),
            int(self.shm.mon_bottom - self.shm.mon_top),
        )

    def set_vk(self, vk: int, down: bool):
        assert self.shm is not None
        if 0 <= vk < 256:
            if down:
                self.shm.key_state[vk] = 0x80
                self.shm.key_pressed_since[vk] = 1
            else:
                self.shm.key_state[vk] = 0x00
            self.shm.seq += 1

    def get_clipboard_text(self) -> str:
        assert self.shm is not None
        size = int(self.shm.clip_size)
        fmt = int(self.shm.clip_format)
        if size <= 0 or size > AGENTPOD_CLIP_MAX_BYTES:
            return ""
        raw = bytes(self.shm.clip_data[:size])
        if fmt == CF_UNICODETEXT:
            return raw.decode("utf-16-le", errors="ignore").rstrip("\x00")
        if fmt in (CF_TEXT, 7):  # 7 = CF_OEMTEXT
            return raw.decode("mbcs", errors="ignore").rstrip("\x00")
        return ""

    def set_clipboard_text(self, text: str):
        assert self.shm is not None
        data = (text + "\x00").encode("utf-16-le")
        if len(data) > AGENTPOD_CLIP_MAX_BYTES:
            data = data[: AGENTPOD_CLIP_MAX_BYTES - 2] + b"\x00\x00"
        ctypes.memmove(ctypes.addressof(self.shm.clip_data), data, len(data))
        self.shm.clip_format = CF_UNICODETEXT
        self.shm.clip_size = len(data)
        self.shm.clip_seq += 1

    def close(self):
        if self.view_addr:
            kernel32.UnmapViewOfFile(self.view_addr)
            self.view_addr = None
            self.shm = None
        if self.hmap:
            kernel32.CloseHandle(self.hmap)
            self.hmap = None
