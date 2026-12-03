"""
End-to-End Dual-Pod Concurrent Zero-Interference Verification Suite.
Launches 2 Pods (AgentPod_1 on Virtual Monitor 1, AgentPod_2 on Virtual Monitor 2),
each running 2 independent GUI apps concurrently, verifying:
  1. Window confinement to each Pod's Virtual Monitor (even when app requests 100,100)
  2. Virtual GetCursorPos, GetMessagePos, SetCapture/GetCapture, GetForegroundWindow
  3. Virtual GetKeyState(VK_CONTROL) + real Ctrl+C -> cross-app Ctrl+V inside the SAME Pod
  4. Total clipboard isolation between Pod 1, Pod 2, and Host
  5. Host Zero-Interference: 0 cursor drift, 0 foreground steal, 0 host clipboard change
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

from agentpod_ctl import AgentPodSession, POINT, RECT, user32, find_windows_by_title_substring
from virtual_display import list_active_displays

START_EXE = r"C:\Program Files\Sandboxie-Plus\Start.exe"
PROBE_SCRIPT = r"D:\AntiGravity\sandboxie-plus\agentpod_tools\pod_probe_app.py"
PYTHON_EXE = sys.executable
WM_USER_DUMP = 0x0401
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


def wait_for_pod_window(title_substr: str, timeout: float = 10.0) -> tuple[int, tuple[int, int, int, int]]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        wins = find_windows_by_title_substring(title_substr)
        for hwnd, _title, _cls, rc in wins:
            if (rc[2] - rc[0]) > 100 and (rc[3] - rc[1]) > 100:
                return hwnd, rc
        time.sleep(0.08)
    raise TimeoutError(f"Timed out waiting for window {title_substr!r}")


def read_sandbox_report(box_name: str, report_rel: str) -> dict:
    # Sandboxed files written to D:\AntiGravity\... are redirected to C:\Sandbox\<user>\<box>\drive\D\...
    user = os.environ.get("USERNAME", "")
    sb_path = rf"C:\Sandbox\{user}\{box_name}\drive\D\AntiGravity\sandboxie-plus\agentpod_tools\{report_rel}"
    for path in (sb_path, os.path.join(r"D:\AntiGravity\sandboxie-plus\agentpod_tools", report_rel)):
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    return {"error": f"report not found at {sb_path}"}


def attach_input_desktop():
    hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
    if hdesk:
        user32.SetThreadDesktop(hdesk)


def run_pod_worker(box_name: str, mon_rect: tuple[int, int, int, int], secret: str, results: dict):
    attach_input_desktop()
    pod = AgentPodSession(box_name, mon_rect=mon_rect)
    try:
        subprocess.run([START_EXE, f"/box:{box_name}", "/terminate"], capture_output=True)
        time.sleep(0.2)

        t1 = f"Probe_{box_name}_App1"
        t2 = f"Probe_{box_name}_App2"
        r1_file = f"report_{box_name}_1.json"
        r2_file = f"report_{box_name}_2.json"
        r1_arg = rf"D:\AntiGravity\sandboxie-plus\agentpod_tools\{r1_file}"
        r2_arg = rf"D:\AntiGravity\sandboxie-plus\agentpod_tools\{r2_file}"

        # Launch App 1 (tries to open at 100,100 on primary screen!)
        subprocess.Popen([START_EXE, f"/box:{box_name}", PYTHON_EXE, "-X", "utf8", PROBE_SCRIPT, t1, r1_arg])
        hwnd1, rect1 = wait_for_pod_window(t1)

        # Click App 1 (triggers GetCursorPos + GetMessagePos + SetCapture), type secret, Ctrl+C
        pod.click(hwnd1, 0.25, 0.25)
        time.sleep(0.1)
        # Send click directly to main window too to trigger WndProc WM_LBUTTONDOWN probe
        user32.PostMessageW(hwnd1, 0x0201, 1, 0x00100010)
        time.sleep(0.05)
        pod.type_text(hwnd1, secret)
        time.sleep(0.1)
        pod.hotkey(hwnd1, ord("C"), ctrl=True)
        time.sleep(0.15)
        user32.SendMessageW(hwnd1, WM_USER_DUMP, 0, 0)

        # Launch App 2 in the SAME Pod (multi-app inside 1 AgentPod!)
        subprocess.Popen([START_EXE, f"/box:{box_name}", PYTHON_EXE, "-X", "utf8", PROBE_SCRIPT, t2, r2_arg])
        hwnd2, rect2 = wait_for_pod_window(t2)

        # Switch focus to App 2 inside this Pod & press Ctrl+V (reads Pod's isolated clipboard!)
        pod.focus_window(hwnd2, hwnd2)
        time.sleep(0.1)
        pod.hotkey(hwnd2, ord("V"), ctrl=True)
        time.sleep(0.15)
        user32.SendMessageW(hwnd2, WM_USER_DUMP, 0, 0)
        time.sleep(0.1)

        rep1 = read_sandbox_report(box_name, r1_file)
        rep2 = read_sandbox_report(box_name, r2_file)
        mx, my, mw, mh = mon_rect
        confined1 = (rect1[0] >= mx and rect1[1] >= my and rect1[2] <= mx + mw and rect1[3] <= my + mh)
        confined2 = (rect2[0] >= mx and rect2[1] >= my and rect2[2] <= mx + mw and rect2[3] <= my + mh)

        results[box_name] = {
            "assigned_monitor": mon_rect,
            "app1_rect": rect1,
            "app1_confined": confined1,
            "app2_rect": rect2,
            "app2_confined": confined2,
            "app1_report": rep1,
            "app2_report": rep2,
            "shm_clipboard": pod.get_clipboard_text(),
        }
    finally:
        subprocess.run([START_EXE, f"/box:{box_name}", "/terminate"], capture_output=True)
        pod.close()


def main():
    attach_input_desktop()
    displays = list_active_displays()
    virtuals = [d for d in displays if d["is_virtual"] and not d["primary"]]
    if len(virtuals) < 2:
        raise RuntimeError(f"Need >= 2 virtual monitors, found {len(virtuals)}")

    # Use 1920x1080 on Virtual Monitor 1 and 1920x1080 tile on Virtual Monitor 2
    r1 = (virtuals[0]["x"], virtuals[0]["y"], 1920, 1080)
    r2 = (virtuals[1]["x"], virtuals[1]["y"], 1920, 1080)

    host_sentinel = "HOST_CLIPBOARD_SACRED_999"
    host_set_clipboard(host_sentinel)
    fg_before = user32.GetForegroundWindow() or 0
    pt_before = POINT()
    user32.GetCursorPos(ctypes.byref(pt_before))

    results = {}
    t1 = threading.Thread(target=run_pod_worker, args=("AgentPod_1", r1, "POD1_ALPHA_111", results))
    t2 = threading.Thread(target=run_pod_worker, args=("AgentPod_2", r2, "POD2_BETA_222", results))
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
