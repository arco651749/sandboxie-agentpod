"""
Deterministic Win32 GUI probe app launched INSIDE an AgentPod sandbox.
Deliberately requests CreateWindowExW at (100, 100) on the primary screen so we can
verify Monitor Confinement jails it into the assigned Virtual Monitor.
Also exposes a multi-line EDIT control and dumps inside-sandbox Win32 API readings
to a JSON file on exit or upon WM_USER+1.
"""
import sys
sys.stdout.reconfigure(encoding="utf-8")

import ctypes
from ctypes import wintypes
import json
import os

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE          = 0x10000000
WS_CHILD            = 0x40000000
ES_MULTILINE        = 0x0004
ES_AUTOVSCROLL      = 0x0040
SW_SHOWNORMAL       = 1
WM_DESTROY          = 0x0002
WM_SIZE             = 0x0005
WM_KEYDOWN          = 0x0100
WM_CHAR             = 0x0102
WM_LBUTTONDOWN      = 0x0201
WM_USER_DUMP        = 0x0401
VK_CONTROL          = 0x11
CF_UNICODETEXT      = 13
MONITOR_DEFAULTTONEAREST = 2

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]

class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]

class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND), ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD), ("pt", POINT),
    ]

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.BOOL]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetMessagePos.restype = wintypes.DWORD
user32.GetKeyState.argtypes = [ctypes.c_int]
user32.GetKeyState.restype = ctypes.c_short
user32.GetForegroundWindow.restype = wintypes.HWND
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
user32.SetFocus.argtypes = [wintypes.HWND]
user32.SetCapture.argtypes = [wintypes.HWND]
user32.GetCapture.restype = wintypes.HWND
user32.ReleaseCapture.restype = wintypes.BOOL
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]

state = {
    "ctrl_c_saw_ctrl_down": False,
    "ctrl_v_saw_ctrl_down": False,
    "capture_worked": False,
    "last_click_cursor": None,
    "last_click_msgpos": None,
    "fg_matched_self": False,
    "pasted_text": "",
    "typed_chars": "",
}

edit_hwnd = None
main_hwnd = None
report_path = sys.argv[2] if len(sys.argv) > 2 else None


def clip_set(hwnd, text: str):
    data = (text + "\x00").encode("utf-16-le")
    if user32.OpenClipboard(hwnd):
        try:
            user32.EmptyClipboard()
            h = kernel32.GlobalAlloc(0x0002, len(data))
            p = kernel32.GlobalLock(h)
            ctypes.memmove(p, data, len(data))
            kernel32.GlobalUnlock(h)
            user32.SetClipboardData(CF_UNICODETEXT, h)
        finally:
            user32.CloseClipboard()


def clip_get(hwnd) -> str:
    if not user32.OpenClipboard(hwnd):
        return ""
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        p = kernel32.GlobalLock(h)
        if not p:
            return ""
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def dump_report():
    if not report_path or not main_hwnd:
        return
    rc = RECT()
    user32.GetWindowRect(main_hwnd, ctypes.byref(rc))
    hmon = user32.MonitorFromWindow(main_hwnd, MONITOR_DEFAULTTONEAREST)
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
    pt = POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    fg = user32.GetForegroundWindow()
    state["window_rect"] = [rc.left, rc.top, rc.right, rc.bottom]
    state["monitor_work"] = [mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom]
    state["monitor_primary_flag"] = bool(mi.dwFlags & 1)
    state["cursor_pos"] = [pt.x, pt.y]
    state["fg_hwnd"] = int(fg or 0)
    state["main_hwnd"] = int(main_hwnd)
    state["fg_matched_self"] = (int(fg or 0) == int(main_hwnd))
    state["clipboard_now"] = clip_get(main_hwnd)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def wnd_proc(hwnd, msg, wparam, lparam):
    if msg == WM_LBUTTONDOWN:
        pt = POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        mp = user32.GetMessagePos()
        mx = ctypes.c_short(mp & 0xFFFF).value
        my = ctypes.c_short((mp >> 16) & 0xFFFF).value
        state["last_click_cursor"] = [pt.x, pt.y]
        state["last_click_msgpos"] = [mx, my]
        # Verify background SetCapture / GetCapture works!
        user32.SetCapture(hwnd)
        cap = user32.GetCapture()
        if cap == hwnd:
            state["capture_worked"] = True
        user32.ReleaseCapture()
        return 0
    elif msg == WM_CHAR:
        ch = chr(wparam)
        if ch.isprintable():
            state["typed_chars"] += ch
            if edit_hwnd:
                user32.SetWindowTextW(edit_hwnd, state["typed_chars"])
        return 0
    elif msg == WM_KEYDOWN:
        ctrl_down = bool(user32.GetKeyState(VK_CONTROL) & 0x8000)
        if wparam == ord("C") and ctrl_down:
            state["ctrl_c_saw_ctrl_down"] = True
            clip_set(hwnd, state["typed_chars"])
            return 0
        if wparam == ord("V") and ctrl_down:
            state["ctrl_v_saw_ctrl_down"] = True
            state["pasted_text"] = clip_get(hwnd)
            if edit_hwnd:
                user32.SetWindowTextW(edit_hwnd, state["pasted_text"])
            return 0
    elif msg == WM_USER_DUMP:
        dump_report()
        return 1
    elif msg == WM_DESTROY:
        dump_report()
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def main():
    global main_hwnd, edit_hwnd
    title = sys.argv[1] if len(sys.argv) > 1 else "AgentPodProbe"
    hinst = kernel32.GetModuleHandleW(None)
    cls_name = f"AgentPodProbeClass_{os.getpid()}"

    wc = WNDCLASSW()
    wc.lpfnWndProc = WNDPROC(wnd_proc)
    wc.hInstance = hinst
    wc.lpszClassName = cls_name
    user32.RegisterClassW(ctypes.byref(wc))

    # DELIBERATELY try to create window at (100, 100) on the PRIMARY screen!
    main_hwnd = user32.CreateWindowExW(
        0, cls_name, title, WS_OVERLAPPEDWINDOW | WS_VISIBLE,
        100, 100, 800, 500, None, None, hinst, None
    )
    edit_hwnd = user32.CreateWindowExW(
        0, "EDIT", "", WS_CHILD | WS_VISIBLE | ES_MULTILINE | ES_AUTOVSCROLL,
        10, 10, 760, 420, main_hwnd, None, hinst, None
    )
    user32.ShowWindow(main_hwnd, SW_SHOWNORMAL)
    dump_report()

    msg = MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    main()
