"""
Low-level Win32 bindings, ABI v2 AGENTPOD_CFG / AGENTPOD_STATE layout
(matching Sandboxie/core/dll/agentpod_shm.h), keyboard VK parsing,
desktop attachment, and taskbar hiding helpers.
"""
import ctypes
from ctypes import wintypes
import threading

AGENTPOD_SHM_MAGIC          = 0x444F5041  # 'APOD'
AGENTPOD_SHM_INIT_MAGIC     = 0x54494E49  # 'INIT'
AGENTPOD_SHM_VERSION        = 2
AGENTPOD_FLAG_ENABLED       = 0x00000001
AGENTPOD_FLAG_CONFINE_MON   = 0x00000002
AGENTPOD_FLAG_VIRTUAL_INPUT = 0x00000004
AGENTPOD_FLAG_VIRTUAL_CLIP  = 0x00000008
AGENTPOD_FLAG_HIDE_TASKBAR  = 0x00000010
AGENTPOD_CLIP_MAX_BYTES     = 1024 * 1024
AGENTPOD_SHM_PREFIX         = "Local\\SbieAgentPod_"
AGENTPOD_CFG_SUFFIX         = "_Cfg"
AGENTPOD_STATE_SUFFIX       = "_State"
AGENTPOD_CLIPMTX_SUFFIX     = "_ClipMtx"

# Least-privilege SDDLs using Windows Vista+ OWNER RIGHTS (OW = S-1-3-4) override:
# The Host Daemon receives full RW access on the initial handle returned by CreateFileMappingW/CreateMutexW,
# while explicit OW ACEs strip implicit WRITE_DAC / write privileges from any subsequent Open*() call
# made by same-user Medium-IL sandboxed processes!
# _Cfg: Strictly READ-ONLY for OW & WD (sandbox gets ERROR_ACCESS_DENIED=5 on FILE_MAP_WRITE or WRITE_DAC)
SDDL_CFG_RO   = "D:(A;;GR;;;OW)(A;;GR;;;WD)(A;;GA;;;SY)S:(ML;;NW;;;LW)"
# _State: Strictly RW only for OW & WD (sandbox gets ERROR_ACCESS_DENIED=5 on FILE_MAP_ALL_ACCESS / WRITE_DAC)
SDDL_STATE_RW = "D:(A;;GRGW;;;OW)(A;;GRGW;;;WD)(A;;GA;;;SY)S:(ML;;NW;;;LW)"
# _ClipMtx: Strictly SYNCHRONIZE | MUTEX_MODIFY_STATE (0x00100001) for OW & WD
SDDL_CLIP_MTX = "D:(A;;0x00100001;;;OW)(A;;0x00100001;;;WD)(A;;GA;;;SY)S:(ML;;NW;;;LW)"

CF_TEXT        = 1
CF_OEMTEXT     = 7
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
WM_CUT           = 0x0300
WM_COPY          = 0x0301
WM_PASTE         = 0x0302
WM_UNDO          = 0x0304
EM_SETSEL        = 0x00B1

GW_HWNDNEXT       = 2
GW_CHILD          = 5
GA_ROOT           = 2
GWL_STYLE         = -16
GWL_EXSTYLE       = -20
WS_POPUP          = 0x80000000
WS_CAPTION        = 0x00C00000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW  = 0x00000080
WS_EX_NOACTIVATE  = 0x08000000
BS_GROUPBOX       = 0x7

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
WAIT_OBJECT_0 = 0x00000000
WAIT_ABANDONED = 0x00000080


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


class AGENTPOD_CFG(ctypes.Structure):
    _pack_ = 8
    _fields_ = [
        ("magic", wintypes.ULONG),
        ("version", wintypes.ULONG),
        ("flags", wintypes.ULONG),
        ("cfg_seq", wintypes.ULONG),
        ("mon_left", wintypes.LONG),
        ("mon_top", wintypes.LONG),
        ("mon_right", wintypes.LONG),
        ("mon_bottom", wintypes.LONG),
        ("_reserved0", wintypes.ULONG),
        ("_reserved1", wintypes.ULONG),
    ]


class AGENTPOD_STATE(ctypes.Structure):
    _pack_ = 8
    _fields_ = [
        ("magic", wintypes.ULONG),
        ("version", wintypes.ULONG),
        ("seq", wintypes.ULONG),
        ("clip_rect_seq", wintypes.ULONG),

        ("cursor_x", wintypes.LONG),
        ("cursor_y", wintypes.LONG),
        ("last_msg_x", wintypes.LONG),
        ("last_msg_y", wintypes.LONG),
        ("cursor_clipped", wintypes.ULONG),
        ("clip_left", wintypes.LONG),
        ("clip_top", wintypes.LONG),
        ("clip_right", wintypes.LONG),
        ("clip_bottom", wintypes.LONG),
        ("_reserved0", wintypes.ULONG),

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


# Compile/import-time ABI layout verification matching C_ASSERT in agentpod_shm.h
assert ctypes.sizeof(AGENTPOD_CFG) == 40, f"AGENTPOD_CFG size mismatch: {ctypes.sizeof(AGENTPOD_CFG)}"
assert AGENTPOD_CFG.mon_left.offset == 16
assert AGENTPOD_CFG._reserved0.offset == 32
assert AGENTPOD_STATE._reserved0.offset == 52
assert AGENTPOD_STATE.fg_hwnd.offset == 56
assert AGENTPOD_STATE.key_state.offset == 88
assert AGENTPOD_STATE.key_pressed_since.offset == 344
assert AGENTPOD_STATE.clip_lock.offset == 600
assert AGENTPOD_STATE.clip_owner_hwnd.offset == 608
assert AGENTPOD_STATE.clip_data.offset == 624
assert ctypes.sizeof(AGENTPOD_STATE) == 624 + AGENTPOD_CLIP_MAX_BYTES

# Backwards-compat alias for callers inspecting the state struct type
AGENTPOD_SHM = AGENTPOD_STATE


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

# Opt the AgentPod Python process into Per-Monitor V2 DPI Awareness (-4) immediately so
# mixed-DPI setups (e.g. 175% primary display + 100% virtual display) never suffer
# coordinate virtualization in GetWindowRect / ScreenToClient / EnumDisplayMonitors.
try:
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_ssize_t]
    user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    user32.SetProcessDpiAwarenessContext(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
except Exception:
    pass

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
kernel32.CreateMutexW.argtypes = [ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
kernel32.ReleaseMutex.restype = wintypes.BOOL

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
user32.IsWindowEnabled.argtypes = [wintypes.HWND]
user32.IsWindowEnabled.restype = wintypes.BOOL
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wintypes.LONG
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


def _create_sa(sddl: str) -> tuple[SECURITY_ATTRIBUTES, wintypes.LPVOID]:
    p_sd = wintypes.LPVOID()
    ok = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, SDDL_REVISION_1, ctypes.byref(p_sd), None
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    sa = SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
    sa.lpSecurityDescriptor = p_sd
    sa.bInheritHandle = False
    return sa, p_sd


class PodSharedMemory:
    """
    ABI v2 Split Shared Memory Plane between Host Daemon and 1 Sandboxie Box:
      - _Cfg   : Host RW / Sandbox READ-ONLY (flags, monitor rect, Seqlock cfg_seq)
      - _State : Host RW / Sandbox RW (no Everyone GA) (cursor, focus, VK states, clipboard)
      - _ClipMtx: Cross-process Named Mutex serializing clipboard reads/writes safely
    """

    def __init__(self, box_name: str, mon_rect: tuple[int, int, int, int] | None = None, hide_taskbar: bool = False):
        self.box_name = box_name
        self.cfg_name = f"{AGENTPOD_SHM_PREFIX}{box_name}{AGENTPOD_CFG_SUFFIX}"
        self.state_name = f"{AGENTPOD_SHM_PREFIX}{box_name}{AGENTPOD_STATE_SUFFIX}"
        self.clip_mtx_name = f"{AGENTPOD_SHM_PREFIX}{box_name}{AGENTPOD_CLIPMTX_SUFFIX}"
        self.shm_name = self.state_name  # compat attribute

        self.hmap_cfg = None
        self.view_cfg = None
        self.cfg: AGENTPOD_CFG | None = None

        self.hmap_state = None
        self.view_state = None
        self.state: AGENTPOD_STATE | None = None
        self.shm: AGENTPOD_STATE | None = None  # alias to self.state for callers in pod.py

        self.h_clip_mtx = None
        self._open_or_create(mon_rect, hide_taskbar)

    def _create_mapping(self, name: str, size: int, sddl: str):
        sa, p_sd = _create_sa(sddl)
        try:
            hmap = kernel32.CreateFileMappingW(
                INVALID_HANDLE_VALUE, ctypes.byref(sa), PAGE_READWRITE, 0, size, name
            )
            err = ctypes.get_last_error()
        finally:
            kernel32.LocalFree(p_sd)
        if not hmap:
            raise ctypes.WinError(err)
        addr = kernel32.MapViewOfFile(hmap, FILE_MAP_ALL_ACCESS, 0, 0, size)
        if not addr:
            err = ctypes.get_last_error()
            kernel32.CloseHandle(hmap)
            raise ctypes.WinError(err)
        return hmap, addr

    def _open_or_create(self, mon_rect, hide_taskbar: bool):
        try:
            # 1. Control plane (_Cfg, sandbox read-only)
            self.hmap_cfg, self.view_cfg = self._create_mapping(
                self.cfg_name, ctypes.sizeof(AGENTPOD_CFG), SDDL_CFG_RO
            )
            self.cfg = AGENTPOD_CFG.from_address(self.view_cfg)

            if self.cfg.magic != AGENTPOD_SHM_MAGIC or self.cfg.version != AGENTPOD_SHM_VERSION:
                ctypes.memset(self.view_cfg, 0, ctypes.sizeof(AGENTPOD_CFG))
                self.cfg.magic = AGENTPOD_SHM_INIT_MAGIC
                self.cfg.version = AGENTPOD_SHM_VERSION
                self.cfg.flags = (
                    AGENTPOD_FLAG_ENABLED
                    | AGENTPOD_FLAG_CONFINE_MON
                    | AGENTPOD_FLAG_VIRTUAL_INPUT
                    | AGENTPOD_FLAG_VIRTUAL_CLIP
                    | (AGENTPOD_FLAG_HIDE_TASKBAR if hide_taskbar else 0)
                )
                self.cfg.cfg_seq = 2  # even = stable
                if mon_rect is not None:
                    x, y, w, h = mon_rect
                    self.cfg.mon_left = x
                    self.cfg.mon_top = y
                    self.cfg.mon_right = x + w
                    self.cfg.mon_bottom = y + h
                # Publish MAGIC last after all control fields are ready
                self.cfg.magic = AGENTPOD_SHM_MAGIC

            # 2. Mutable state plane (_State, sandbox RW without Everyone GA)
            self.hmap_state, self.view_state = self._create_mapping(
                self.state_name, ctypes.sizeof(AGENTPOD_STATE), SDDL_STATE_RW
            )
            self.state = AGENTPOD_STATE.from_address(self.view_state)
            self.shm = self.state

            if self.state.magic != AGENTPOD_SHM_MAGIC or self.state.version != AGENTPOD_SHM_VERSION:
                ctypes.memset(self.view_state, 0, ctypes.sizeof(AGENTPOD_STATE))
                self.state.magic = AGENTPOD_SHM_INIT_MAGIC
                self.state.version = AGENTPOD_SHM_VERSION
                self.state.clip_seq = 1
                self.state.seq = 1
                self.state.clip_rect_seq = 2
                self.state.magic = AGENTPOD_SHM_MAGIC

            # 3. Cross-process clipboard Named Mutex
            sa_m, p_sd_m = _create_sa(SDDL_CLIP_MTX)
            try:
                hmtx = kernel32.CreateMutexW(ctypes.byref(sa_m), False, self.clip_mtx_name)
                err_m = ctypes.get_last_error()
            finally:
                kernel32.LocalFree(p_sd_m)
            if not hmtx:
                raise ctypes.WinError(err_m)
            self.h_clip_mtx = hmtx

            if mon_rect is not None:
                self.set_monitor_rect(*mon_rect)
        except Exception:
            self.close()
            raise

    def _acquire_clip_lock(self, timeout_ms: int = 2000) -> bool:
        if not self.h_clip_mtx:
            return True
        r = kernel32.WaitForSingleObject(self.h_clip_mtx, timeout_ms)
        return r in (WAIT_OBJECT_0, WAIT_ABANDONED)

    def _release_clip_lock(self):
        if self.h_clip_mtx:
            kernel32.ReleaseMutex(self.h_clip_mtx)

    def set_monitor_rect(self, x: int, y: int, w: int, h: int):
        assert self.cfg is not None and self.state is not None
        # Seqlock write: odd -> write rect -> even
        cur = int(self.cfg.cfg_seq)
        if cur & 1:
            cur += 1
        self.cfg.cfg_seq = cur + 1
        self.cfg.mon_left = x
        self.cfg.mon_top = y
        self.cfg.mon_right = x + w
        self.cfg.mon_bottom = y + h
        self.cfg.cfg_seq = cur + 2

        cx = x + w // 2
        cy = y + h // 2
        self.state.cursor_x = cx
        self.state.cursor_y = cy
        self.state.last_msg_x = cx
        self.state.last_msg_y = cy
        self.state.seq += 1

    def get_monitor_rect(self) -> tuple[int, int, int, int]:
        assert self.cfg is not None
        return (
            int(self.cfg.mon_left),
            int(self.cfg.mon_top),
            int(self.cfg.mon_right - self.cfg.mon_left),
            int(self.cfg.mon_bottom - self.cfg.mon_top),
        )

    def set_vk(self, vk: int, down: bool):
        assert self.state is not None
        if 0 <= vk < 256:
            if down:
                self.state.key_state[vk] = 0x80
                self.state.key_pressed_since[vk] = 1
            else:
                self.state.key_state[vk] = 0x00
            self.state.seq += 1

    def get_clipboard_text(self) -> str:
        assert self.state is not None
        if not self._acquire_clip_lock():
            return ""
        try:
            size = int(self.state.clip_size)
            fmt = int(self.state.clip_format)
            if size <= 0 or size > AGENTPOD_CLIP_MAX_BYTES:
                return ""
            raw = ctypes.string_at(ctypes.addressof(self.state.clip_data), size)
        finally:
            self._release_clip_lock()

        if fmt == CF_UNICODETEXT:
            if len(raw) & 1:
                raw = raw[:-1]
            return raw.decode("utf-16-le", errors="ignore").split("\x00", 1)[0]
        if fmt in (CF_TEXT, CF_OEMTEXT):
            return raw.decode("mbcs", errors="ignore").split("\x00", 1)[0]
        return ""

    def set_clipboard_text(self, text: str):
        assert self.state is not None
        data = (text + "\x00").encode("utf-16-le")
        if len(data) > AGENTPOD_CLIP_MAX_BYTES:
            max_even = (AGENTPOD_CLIP_MAX_BYTES - 2) & ~1
            data = data[:max_even] + b"\x00\x00"
        if not self._acquire_clip_lock():
            raise TimeoutError("Timed out waiting for Pod clipboard mutex")
        try:
            ctypes.memmove(ctypes.addressof(self.state.clip_data), data, len(data))
            self.state.clip_format = CF_UNICODETEXT
            self.state.clip_size = len(data)
            self.state.clip_seq += 1
        finally:
            self._release_clip_lock()

    def close(self):
        if self.h_clip_mtx:
            kernel32.CloseHandle(self.h_clip_mtx)
            self.h_clip_mtx = None
        if self.view_state:
            kernel32.UnmapViewOfFile(self.view_state)
            self.view_state = None
            self.state = None
            self.shm = None
        if self.hmap_state:
            kernel32.CloseHandle(self.hmap_state)
            self.hmap_state = None
        if self.view_cfg:
            kernel32.UnmapViewOfFile(self.view_cfg)
            self.view_cfg = None
            self.cfg = None
        if self.hmap_cfg:
            kernel32.CloseHandle(self.hmap_cfg)
            self.hmap_cfg = None
