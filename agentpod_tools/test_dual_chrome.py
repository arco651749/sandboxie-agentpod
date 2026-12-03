"""
Real-World Stress Test: 2 Concurrent Sandboxed Chrome Instances on 2 Virtual Monitors.
Verifies:
  1. Monitor Confinement (both Chrome windows jailed inside their assigned Virtual Monitors)
  2. Virtual Input & Pod-Isolated Clipboard (Ctrl+L -> Ctrl+V -> Enter navigation, Ctrl+A -> Ctrl+C)
  3. Cross-Sandbox UI Automation (uiautomation tree inspection of browser & web DOM)
  4. Per-Virtual-Monitor Screenshot capture (GDI BitBlt -> PNG)
  5. Host Zero-Interference (0 foreground steal, 0 cursor drift, 0 host clipboard mutation)
"""
import sys
sys.stdout.reconfigure(encoding="utf-8")

import ctypes
from ctypes import wintypes
import json
import os
import subprocess
import threading
import time
from PIL import Image

from agentpod_ctl import (
    AgentPodSession,
    POINT,
    RECT,
    VK_RETURN,
    user32,
)
from virtual_display import list_active_displays

START_EXE = r"C:\Program Files\Sandboxie-Plus\Start.exe"
CHROME_EXE = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
OUT_DIR = r"D:\Users\arco0\.gemini\antigravity\brain\0c348a80-85d7-4db5-af05-a814f8a03273\scratch"
os.makedirs(OUT_DIR, exist_ok=True)

gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0
BI_RGB = 0
CF_UNICODETEXT = 13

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

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]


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


def attach_input_desktop():
    hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
    if hdesk:
        user32.SetThreadDesktop(hdesk)


def host_set_clipboard(text: str):
    data = (text + "\x00").encode("utf-16-le")
    for _ in range(10):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(0x0002, len(data))
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
    finally:
        user32.CloseClipboard()


def host_get_clipboard() -> str:
    for _ in range(10):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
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


def capture_region_png(x: int, y: int, w: int, h: int, out_path: str) -> tuple[bool, float]:
    """Capture virtual monitor region via GDI BitBlt and return (ok, non_black_ratio)."""
    hdc_screen = user32.GetDC(None)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
    old = gdi32.SelectObject(hdc_mem, hbmp)
    try:
        ok = gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, x, y, SRCCOPY | CAPTUREBLT)
        if not ok:
            return False, 0.0
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        buf = ctypes.create_string_buffer(w * h * 4)
        lines = gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if lines == 0:
            return False, 0.0
        img = Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
        img.save(out_path)
        # Estimate non-black pixel ratio on downscaled thumbnail
        small = img.resize((160, 90))
        raw = small.tobytes()
        total = len(raw) // 3
        non_black = sum(1 for i in range(0, len(raw), 3) if (raw[i] + raw[i + 1] + raw[i + 2]) > 15) / total
        return True, round(non_black, 3)
    finally:
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)


def find_sandbox_chrome_window(box_name: str, timeout: float = 20.0) -> tuple[int, str, tuple[int, int, int, int]]:
    deadline = time.time() + timeout
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    while time.time() < deadline:
        matches = []

        def cb(hwnd, _lp):
            if not user32.IsWindowVisible(hwnd):
                return True
            cbuf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cbuf, 256)
            cls = cbuf.value
            if f"Sandbox:{box_name}:" in cls and "Chrome_WidgetWin_1" in cls:
                tbuf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, tbuf, 256)
                title = tbuf.value
                rc = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rc))
                if title and (rc.right - rc.left) > 300 and (rc.bottom - rc.top) > 200:
                    matches.append((hwnd, title, (rc.left, rc.top, rc.right, rc.bottom)))
            return True

        user32.EnumWindows(EnumWindowsProc(cb), 0)
        if matches:
            return matches[0]
        time.sleep(0.25)
    raise TimeoutError(f"Timed out waiting for Chrome window in {box_name}")


def inspect_uia(hwnd: int) -> dict:
    """Walk cross-sandbox UIA tree of Chrome window using uiautomation."""
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        ctrl = auto.ControlFromHandle(hwnd)
        if not ctrl:
            return {"ok": False, "error": "ControlFromHandle returned None"}
        items = []
        max_nodes = 80
        stack = [(ctrl, 0)]
        visited = 0
        while stack and visited < max_nodes:
            node, depth = stack.pop()
            visited += 1
            name = (node.Name or "").strip()
            ctype = node.ControlTypeName
            if name and ctype in ("EditControl", "ButtonControl", "HyperlinkControl", "TextControl", "DocumentControl", "TabItemControl"):
                items.append({"depth": depth, "type": ctype, "name": name[:80]})
            if depth < 8:
                children = node.GetChildren()
                for ch in reversed(children[:25]):
                    stack.append((ch, depth + 1))
        return {"ok": True, "visited": visited, "sample_controls": items[:20]}


def run_chrome_pod(box_name: str, mon_rect: tuple[int, int, int, int], initial_url: str, nav_url: str | None, results: dict):
    attach_input_desktop()
    pod = AgentPodSession(box_name, mon_rect=mon_rect)
    try:
        subprocess.run([START_EXE, f"/box:{box_name}", "/terminate"], capture_output=True)
        time.sleep(0.3)

        profile_dir = rf"C:\pod_chrome_{box_name}"
        chrome_args = [
            START_EXE, f"/box:{box_name}",
            CHROME_EXE,
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-features=ChromeWhatsNewUI",
            "--force-renderer-accessibility",
            "--new-window",
            initial_url,
        ]
        subprocess.Popen(chrome_args)
        hwnd, title, rect = find_sandbox_chrome_window(box_name, timeout=25.0)

        # Wait for page render
        time.sleep(4.0)
        tbuf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, tbuf, 256)
        title_after_load = tbuf.value
        rc_obj = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rc_obj))
        rect = (rc_obj.left, rc_obj.top, rc_obj.right, rc_obj.bottom)

        mx, my, mw, mh = mon_rect
        confined = (rect[0] >= mx - 20 and rect[1] >= my - 20 and rect[2] <= mx + mw + 20 and rect[3] <= my + mh + 20)

        # 1. Screenshot initial page
        shot1_path = os.path.join(OUT_DIR, f"{box_name}_chrome_1.png")
        shot1_ok, shot1_nonblack = capture_region_png(mx, my, mw, mh, shot1_path)

        # 2. Cross-sandbox UIA inspection
        uia_info = {}
        try:
            uia_info = inspect_uia(hwnd)
        except Exception as e:
            uia_info = {"ok": False, "error": str(e)}

        # 3. Click page center -> Ctrl+A -> Ctrl+C to verify virtual GetKeyState + Pod Clipboard in real Chrome!
        pod.click(hwnd, 0.5, 0.5)
        time.sleep(0.3)
        pod.hotkey(hwnd, ord("A"), ctrl=True)
        time.sleep(0.2)
        pod.hotkey(hwnd, ord("C"), ctrl=True)
        time.sleep(0.4)
        copied_page1 = pod.get_clipboard_text()

        # 4. Optional Ctrl+L -> Ctrl+V -> Enter navigation test using Pod-isolated clipboard!
        nav_title = None
        shot2_path = None
        shot2_nonblack = None
        if nav_url:
            pod.set_clipboard_text(nav_url)
            pod.focus_window(hwnd, hwnd)
            time.sleep(0.2)
            pod.hotkey(hwnd, ord("L"), ctrl=True)
            time.sleep(0.25)
            pod.hotkey(hwnd, ord("V"), ctrl=True)
            time.sleep(0.25)
            pod.hotkey(hwnd, VK_RETURN)
            time.sleep(4.0)
            user32.GetWindowTextW(hwnd, tbuf, 256)
            nav_title = tbuf.value
            shot2_path = os.path.join(OUT_DIR, f"{box_name}_chrome_2.png")
            _, shot2_nonblack = capture_region_png(mx, my, mw, mh, shot2_path)

        results[box_name] = {
            "hwnd": hex(hwnd),
            "assigned_monitor": mon_rect,
            "chrome_rect": rect,
            "confined": confined,
            "title_initial": title_after_load,
            "shot1": {"path": shot1_path, "ok": shot1_ok, "non_black_ratio": shot1_nonblack},
            "uia": uia_info,
            "ctrl_a_c_copied_len": len(copied_page1),
            "ctrl_a_c_preview": copied_page1[:160],
            "nav_url": nav_url,
            "title_after_nav": nav_title,
            "shot2": {"path": shot2_path, "non_black_ratio": shot2_nonblack} if shot2_path else None,
        }
    except Exception as e:
        results[box_name] = {"error": repr(e)}
    finally:
        subprocess.run([START_EXE, f"/box:{box_name}", "/terminate"], capture_output=True)
        pod.close()


def main():
    attach_input_desktop()
    displays = list_active_displays()
    virtuals = [d for d in displays if d["is_virtual"] and not d["primary"]]
    if len(virtuals) < 2:
        raise RuntimeError(f"Need >= 2 virtual monitors, found {len(virtuals)}")

    r1 = (virtuals[0]["x"], virtuals[0]["y"], 1920, 1080)
    r2 = (virtuals[1]["x"], virtuals[1]["y"], 1920, 1080)

    host_sentinel = "HOST_CLIPBOARD_CHROME_TEST_777"
    host_set_clipboard(host_sentinel)
    fg_before = user32.GetForegroundWindow() or 0
    pt_before = POINT()
    user32.GetCursorPos(ctypes.byref(pt_before))

    results = {}
    t1 = threading.Thread(
        target=run_chrome_pod,
        args=("AgentPod_1", r1, "https://example.com", "https://www.iana.org/help/example-domains", results),
    )
    t2 = threading.Thread(
        target=run_chrome_pod,
        args=("AgentPod_2", r2, "https://httpbin.org/forms/post", None, results),
    )
    print("Launching 2 concurrent sandboxed Chrome instances on 2 Virtual Monitors...")
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    fg_after = user32.GetForegroundWindow() or 0
    pt_after = POINT()
    user32.GetCursorPos(ctypes.byref(pt_after))
    host_clip_after = host_get_clipboard()

    print(json.dumps(results, ensure_ascii=False, indent=2))
    print("\n================ HOST ZERO-INTERFERENCE VERIFICATION ================")
    print(f"  Host Foreground Unchanged : {fg_before == fg_after} (0x{fg_before:X} -> 0x{fg_after:X})")
    print(f"  Host Cursor Zero Drift    : {(pt_before.x, pt_before.y) == (pt_after.x, pt_after.y)} (({pt_before.x},{pt_before.y}) -> ({pt_after.x},{pt_after.y}))")
    print(f"  Host Clipboard Untouched  : {host_clip_after == host_sentinel} ({host_clip_after!r})")
    print("=====================================================================")


if __name__ == "__main__":
    main()
