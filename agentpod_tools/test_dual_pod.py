import sys
sys.stdout.reconfigure(encoding="utf-8")

import ctypes
from ctypes import wintypes
import os
import subprocess
import threading
import time

from agentpod_ctl import (
    AgentPodSession,
    POINT,
    RECT,
    user32,
    find_windows_by_title_substring,
)
from virtual_display import list_active_displays

START_EXE = r"C:\Program Files\Sandboxie-Plus\Start.exe"

CF_UNICODETEXT = 13
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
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


def host_set_clipboard(text: str):
    data = (text + "\x00").encode("utf-16-le")
    for _ in range(10):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("Failed to open host clipboard")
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
    else:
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


def get_edit_text(root_hwnd: int) -> str:
    """Read text from classic Notepad Edit or Win11 RichEditD2DPT child via WM_GETTEXT."""
    WM_GETTEXT = 0x000D
    WM_GETTEXTLENGTH = 0x000E
    found = []
    EnumChildProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lp):
        cbuf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cbuf, 128)
        cls = cbuf.value
        if any(k in cls for k in ("Edit", "RichEdit")):
            length = user32.SendMessageW(hwnd, WM_GETTEXTLENGTH, 0, 0)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 2)
                user32.SendMessageW(hwnd, WM_GETTEXT, length + 1, buf)
                found.append((cls, buf.value))
            else:
                found.append((cls, ""))
        return True

    user32.EnumChildWindows(root_hwnd, EnumChildProc(cb), 0)
    for _cls, txt in found:
        if txt:
            return txt
    return found[0][1] if found else ""


def wait_for_pod_window(box_tag: str, existing_hwnds: set[int], timeout: float = 10.0) -> tuple[int, tuple[int, int, int, int]]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        # Sandboxie puts [#] in window title and Sandbox:<BoxName>: in class name!
        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        matches = []

        def cb(hwnd, _lp):
            if hwnd in existing_hwnds or not user32.IsWindowVisible(hwnd):
                return True
            cbuf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cbuf, 256)
            cls = cbuf.value
            if f"Sandbox:{box_tag}:" in cls and "Notepad" in cls:
                rc = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rc))
                if (rc.right - rc.left) > 100 and (rc.bottom - rc.top) > 100:
                    matches.append((hwnd, (rc.left, rc.top, rc.right, rc.bottom)))
            return True

        user32.EnumWindows(EnumWindowsProc(cb), 0)
        if matches:
            return matches[0]
        time.sleep(0.15)
    raise TimeoutError(f"Timed out waiting for Notepad window in {box_tag}")


def run_pod_worker(box_name: str, mon_rect: tuple[int, int, int, int], payload_text: str, results: dict):
    pod = AgentPodSession(box_name, mon_rect=mon_rect)
    try:
        # Terminate any leftover processes in this box
        subprocess.run([START_EXE, f"/box:{box_name}", "/terminate"], capture_output=True)
        time.sleep(0.3)

        # Launch App #1 (Notepad #1) inside Pod
        seen = set()
        subprocess.Popen([START_EXE, f"/box:{box_name}", "notepad.exe"])
        hwnd1, rc1 = wait_for_pod_window(box_name, seen)
        seen.add(hwnd1)

        # Check confinement: window must be inside assigned virtual monitor rect!
        mx, my, mw, mh = mon_rect
        confined1 = (rc1[0] >= mx - 20 and rc1[1] >= my - 20 and rc1[2] <= mx + mw + 20 and rc1[3] <= my + mh + 20)

        # Click inside Notepad #1, type payload, Ctrl+A, Ctrl+C (testing virtual GetKeyState + Pod Clipboard!)
        time.sleep(0.4)
        pod.click(hwnd1, 0.5, 0.5)
        time.sleep(0.2)
        focus1 = int(pod.shm.focus_hwnd) or hwnd1
        pod.type_text(focus1, payload_text)
        time.sleep(0.25)

        # Use real Ctrl+A then Ctrl+C (relies on SbieDll GetKeyState hook + Pod virtual clipboard!)
        pod.hotkey(focus1, ord("A"), ctrl=True)
        time.sleep(0.15)
        pod.hotkey(focus1, ord("C"), ctrl=True)
        time.sleep(0.25)
        copied_in_pod = pod.get_clipboard_text()

        # Launch App #2 (second Notepad in SAME Pod) and Ctrl+V from Pod clipboard!
        subprocess.Popen([START_EXE, f"/box:{box_name}", "notepad.exe"])
        hwnd2, rc2 = wait_for_pod_window(box_name, seen)
        seen.add(hwnd2)
        confined2 = (rc2[0] >= mx - 20 and rc2[1] >= my - 20 and rc2[2] <= mx + mw + 20 and rc2[3] <= my + mh + 20)

        time.sleep(0.4)
        pod.click(hwnd2, 0.5, 0.5)
        time.sleep(0.2)
        focus2 = int(pod.shm.focus_hwnd) or hwnd2
        pod.hotkey(focus2, ord("V"), ctrl=True)
        time.sleep(0.3)

        text1 = get_edit_text(hwnd1)
        text2 = get_edit_text(hwnd2)

        results[box_name] = {
            "hwnd1": hex(hwnd1),
            "rc1": rc1,
            "confined1": confined1,
            "hwnd2": hex(hwnd2),
            "rc2": rc2,
            "confined2": confined2,
            "expected": payload_text,
            "text1": text1,
            "pod_clipboard": copied_in_pod,
            "text2_pasted": text2,
            "clip_seq": int(pod.shm.clip_seq),
        }
    finally:
        subprocess.run([START_EXE, f"/box:{box_name}", "/terminate"], capture_output=True)
        pod.close()


def main():
    displays = list_active_displays()
    virtuals = [d for d in displays if d["is_virtual"] and not d["primary"]]
    if len(virtuals) < 2:
        raise RuntimeError(f"Need at least 2 active virtual monitors, found {len(virtuals)}. Run virtual_display.py set 2 first.")

    r1 = (virtuals[0]["x"], virtuals[0]["y"], virtuals[0]["w"], virtuals[0]["h"])
    r2 = (virtuals[1]["x"], virtuals[1]["y"], virtuals[1]["w"], virtuals[1]["h"])
    print(f"Pod 1 Monitor: {virtuals[0]['name']} {r1}")
    print(f"Pod 2 Monitor: {virtuals[1]['name']} {r2}")

    # Record host baseline BEFORE test
    host_sentinel = "HOST_CLIPBOARD_MUST_STAY_UNTOUCHED_999"
    host_set_clipboard(host_sentinel)
    fg_before = user32.GetForegroundWindow()
    pt_before = POINT()
    user32.GetCursorPos(ctypes.byref(pt_before))

    results = {}
    t1 = threading.Thread(target=run_pod_worker, args=("AgentPod_1", r1, "ALPHA_POD_1_SECRET_111", results))
    t2 = threading.Thread(target=run_pod_worker, args=("AgentPod_2", r2, "BETA_POD_2_SECRET_222", results))

    print("Launching AgentPod_1 and AgentPod_2 concurrently...")
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # Check host zero-interference invariants AFTER test
    fg_after = user32.GetForegroundWindow()
    pt_after = POINT()
    user32.GetCursorPos(ctypes.byref(pt_after))
    host_clip_after = host_get_clipboard()

    print("\n================ DUAL-POD CONCURRENT TEST REPORT ================")
    for box in ("AgentPod_1", "AgentPod_2"):
        res = results.get(box, {})
        print(f"\n[{box}]")
        for k, v in res.items():
            print(f"  {k}: {v}")

    print("\n[HOST ZERO-INTERFERENCE CHECKS]")
    print(f"  Host Foreground Unchanged : {fg_before == fg_after} (before=0x{(fg_before or 0):X}, after=0x{(fg_after or 0):X})")
    print(f"  Host Cursor Zero Drift    : {(pt_before.x, pt_before.y) == (pt_after.x, pt_after.y)} (before=({pt_before.x},{pt_before.y}), after=({pt_after.x},{pt_after.y}))")
    print(f"  Host Clipboard Untouched  : {host_clip_after == host_sentinel} (got={host_clip_after!r})")
    print("=================================================================")


if __name__ == "__main__":
    main()
