import sys
sys.stdout.reconfigure(encoding="utf-8")

import argparse
import ctypes
from ctypes import wintypes
import mmap
import os
import subprocess
import time

# ---------------------------------------------------------------------------
# Constants matching Sandboxie/core/dll/agentpod_shm.h
# ---------------------------------------------------------------------------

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

WM_ACTIVATE      = 0x0006
WM_SETFOCUS      = 0x0007
WM_KILLFOCUS     = 0x0008
WM_NCACTIVATE    = 0x0086
WM_NCHITTEST     = 0x0084
WM_SETCURSOR     = 0x0020
WM_MOUSEACTIVATE = 0x0021
WM_KEYDOWN       = 0x0100
WM_KEYUP         = 0x0101
WM_CHAR          = 0x0102
WM_SYSKEYDOWN    = 0x0104
WM_SYSKEYUP      = 0x0105
WM_MOUSEMOVE     = 0x0200
WM_LBUTTONDOWN   = 0x0201
WM_LBUTTONUP     = 0x0202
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
VK_LCONTROL = 0xA2
VK_LSHIFT   = 0xA0
VK_LMENU    = 0xA4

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
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetForegroundWindow.restype = wintypes.HWND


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


class AgentPodSession:
    """Host-side controller for one Sandboxie AgentPod via Low-Integrity Shared Memory."""

    def __init__(self, box_name: str, mon_rect: tuple[int, int, int, int] | None = None, hide_taskbar: bool = False):
        self.box_name = box_name
        self.shm_name = f"{AGENTPOD_SHM_PREFIX}{box_name}"
        self.hmap = None
        self.view_addr = None
        self.shm = None
        self._open_or_create_shm(mon_rect, hide_taskbar)

    def _open_or_create_shm(self, mon_rect, hide_taskbar: bool):
        p_sd = wintypes.LPVOID()
        # Allow Everyone full access + Low Integrity label so Chrome/Sandboxie children can read/write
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
            INVALID_HANDLE_VALUE,
            ctypes.byref(sa),
            PAGE_READWRITE,
            0,
            ctypes.sizeof(AGENTPOD_SHM),
            self.shm_name,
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
            x, y, w, h = mon_rect
            self.shm.mon_left = x
            self.shm.mon_top = y
            self.shm.mon_right = x + w
            self.shm.mon_bottom = y + h
            self.shm.cursor_x = x + w // 2
            self.shm.cursor_y = y + h // 2
            self.shm.last_msg_x = self.shm.cursor_x
            self.shm.last_msg_y = self.shm.cursor_y
            self.shm.seq += 1

    def close(self):
        if self.view_addr:
            kernel32.UnmapViewOfFile(self.view_addr)
            self.view_addr = None
            self.shm = None
        if self.hmap:
            kernel32.CloseHandle(self.hmap)
            self.hmap = None

    def get_clipboard_text(self) -> str:
        if self.shm.clip_size == 0:
            return ""
        raw = bytes(self.shm.clip_data[: self.shm.clip_size])
        if self.shm.clip_format == CF_UNICODETEXT:
            return raw.decode("utf-16-le", errors="ignore").rstrip("\x00")
        return raw.decode("mbcs", errors="ignore").rstrip("\x00")

    def set_clipboard_text(self, text: str):
        data = (text + "\x00").encode("utf-16-le")
        if len(data) > AGENTPOD_CLIP_MAX_BYTES:
            data = data[: AGENTPOD_CLIP_MAX_BYTES - 2] + b"\x00\x00"
        ctypes.memmove(ctypes.addressof(self.shm.clip_data), data, len(data))
        self.shm.clip_format = CF_UNICODETEXT
        self.shm.clip_size = len(data)
        self.shm.clip_seq += 1

    def _deepest_child(self, root_hwnd: int, sx: int, sy: int) -> tuple[int, int, int]:
        cur = root_hwnd
        for _ in range(12):
            pt = POINT(sx, sy)
            user32.ScreenToClient(cur, ctypes.byref(pt))
            child = user32.ChildWindowFromPointEx(cur, pt, 0x0001 | 0x0002)  # CWP_SKIPINVISIBLE | CWP_SKIPDISABLED
            if not child or child == cur:
                return cur, pt.x, pt.y
            cur = child
        pt = POINT(sx, sy)
        user32.ScreenToClient(cur, ctypes.byref(pt))
        return cur, pt.x, pt.y

    def focus_window(self, root_hwnd: int, focus_hwnd: int | None = None):
        prev_fg = int(self.shm.fg_hwnd)
        target_focus = focus_hwnd if focus_hwnd else root_hwnd
        self.shm.fg_hwnd = root_hwnd
        self.shm.active_hwnd = root_hwnd
        self.shm.focus_hwnd = target_focus
        self.shm.seq += 1

        if prev_fg and prev_fg != root_hwnd and user32.IsWindow(prev_fg):
            user32.SendNotifyMessageW(prev_fg, WM_ACTIVATE, WA_INACTIVE, root_hwnd)
            user32.SendNotifyMessageW(prev_fg, WM_NCACTIVATE, 0, 0)

        user32.SetWindowPos(root_hwnd, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        user32.SendNotifyMessageW(root_hwnd, WM_NCACTIVATE, 1, 0)
        user32.SendNotifyMessageW(root_hwnd, WM_ACTIVATE, WA_ACTIVE, prev_fg)
        user32.SendNotifyMessageW(target_focus, WM_SETFOCUS, 0, 0)

    def _set_vk(self, vk: int, down: bool):
        if down:
            self.shm.key_state[vk] = 0x80
            self.shm.key_pressed_since[vk] = 1
        else:
            self.shm.key_state[vk] = 0x00
        self.shm.seq += 1

    def click(self, root_hwnd: int, rel_x: float, rel_y: float, button: str = "left"):
        rc = RECT()
        user32.GetWindowRect(root_hwnd, ctypes.byref(rc))
        sx = int(rc.left + (rc.right - rc.left) * rel_x)
        sy = int(rc.top + (rc.bottom - rc.top) * rel_y)

        self.shm.cursor_x = sx
        self.shm.cursor_y = sy
        self.shm.last_msg_x = sx
        self.shm.last_msg_y = sy
        self.shm.seq += 1

        target, cx, cy = self._deepest_child(root_hwnd, sx, sy)
        self.focus_window(root_hwnd, target)

        screen_lp = make_lparam(sx, sy)
        client_lp = make_lparam(cx, cy)

        if button == "right":
            vk, msg_down, msg_up, mk = VK_RBUTTON, WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON
        elif button == "middle":
            vk, msg_down, msg_up, mk = VK_MBUTTON, WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON
        else:
            vk, msg_down, msg_up, mk = VK_LBUTTON, WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON

        user32.PostMessageW(target, WM_NCHITTEST, 0, screen_lp)
        user32.PostMessageW(target, WM_SETCURSOR, target, make_lparam(1, WM_MOUSEMOVE))
        user32.PostMessageW(target, WM_MOUSEMOVE, 0, client_lp)
        user32.PostMessageW(target, WM_MOUSEACTIVATE, root_hwnd, make_lparam(1, msg_down))

        self._set_vk(vk, True)
        user32.PostMessageW(target, msg_down, mk, client_lp)
        time.sleep(0.03)
        self._set_vk(vk, False)
        user32.PostMessageW(target, msg_up, 0, client_lp)

    def type_text(self, target_hwnd: int, text: str):
        for ch in text:
            user32.PostMessageW(target_hwnd, WM_CHAR, ord(ch), 1)
            time.sleep(0.005)

    def hotkey(self, target_hwnd: int, vk: int, ctrl: bool = False, shift: bool = False, alt: bool = False):
        if ctrl:
            self._set_vk(VK_CONTROL, True)
            self._set_vk(VK_LCONTROL, True)
            user32.PostMessageW(target_hwnd, WM_KEYDOWN, VK_CONTROL, make_key_lparam(VK_CONTROL, False))
        if shift:
            self._set_vk(VK_SHIFT, True)
            self._set_vk(VK_LSHIFT, True)
            user32.PostMessageW(target_hwnd, WM_KEYDOWN, VK_SHIFT, make_key_lparam(VK_SHIFT, False))
        if alt:
            self._set_vk(VK_MENU, True)
            self._set_vk(VK_LMENU, True)
            user32.PostMessageW(target_hwnd, WM_SYSKEYDOWN, VK_MENU, make_key_lparam(VK_MENU, False, alt=True))

        self._set_vk(vk, True)
        down_msg = WM_SYSKEYDOWN if alt else WM_KEYDOWN
        up_msg = WM_SYSKEYUP if alt else WM_KEYUP
        user32.PostMessageW(target_hwnd, down_msg, vk, make_key_lparam(vk, False, alt=alt))
        time.sleep(0.025)
        self._set_vk(vk, False)
        user32.PostMessageW(target_hwnd, up_msg, vk, make_key_lparam(vk, True, alt=alt))

        if alt:
            self._set_vk(VK_MENU, False)
            self._set_vk(VK_LMENU, False)
            user32.PostMessageW(target_hwnd, WM_KEYUP, VK_MENU, make_key_lparam(VK_MENU, True))
        if shift:
            self._set_vk(VK_SHIFT, False)
            self._set_vk(VK_LSHIFT, False)
            user32.PostMessageW(target_hwnd, WM_KEYUP, VK_SHIFT, make_key_lparam(VK_SHIFT, True))
        if ctrl:
            self._set_vk(VK_CONTROL, False)
            self._set_vk(VK_LCONTROL, False)
            user32.PostMessageW(target_hwnd, WM_KEYUP, VK_CONTROL, make_key_lparam(VK_CONTROL, True))


def find_windows_by_title_substring(substr: str) -> list[tuple[int, str, str, tuple[int, int, int, int]]]:
    results = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        tbuf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, tbuf, 256)
        title = tbuf.value
        if substr.lower() in title.lower():
            cbuf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cbuf, 128)
            rc = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rc))
            results.append((hwnd, title, cbuf.value, (rc.left, rc.top, rc.right, rc.bottom)))
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return results


def main():
    ap = argparse.ArgumentParser(description="AgentPod SHM Controller & Dual-Pod Spike Verifier")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("inspect", help="Inspect SHM state of a Pod")
    p_info.add_argument("box")

    p_clip = sub.add_parser("clip-set", help="Set virtual clipboard text for a Pod")
    p_clip.add_argument("box")
    p_clip.add_argument("text")

    p_clipg = sub.add_parser("clip-get", help="Get virtual clipboard text for a Pod")
    p_clipg.add_argument("box")

    args = ap.parse_args()
    pod = AgentPodSession(args.box)
    try:
        if args.cmd == "inspect":
            s = pod.shm
            print(f"Box={args.box} magic=0x{s.magic:X} ver={s.version} flags=0x{s.flags:X} seq={s.seq}")
            print(f"MonitorRect=({s.mon_left},{s.mon_top})-({s.mon_right},{s.mon_bottom})")
            print(f"Cursor=({s.cursor_x},{s.cursor_y}) LastMsg=({s.last_msg_x},{s.last_msg_y})")
            print(f"FG=0x{s.fg_hwnd:X} Active=0x{s.active_hwnd:X} Focus=0x{s.focus_hwnd:X} Capture=0x{s.capture_hwnd:X}")
            print(f"ClipSeq={s.clip_seq} ClipFmt={s.clip_format} ClipSize={s.clip_size} Text={pod.get_clipboard_text()!r}")
        elif args.cmd == "clip-set":
            pod.set_clipboard_text(args.text)
            print(f"OK clip_seq={pod.shm.clip_seq}")
        elif args.cmd == "clip-get":
            print(pod.get_clipboard_text())
    finally:
        pod.close()


if __name__ == "__main__":
    main()
