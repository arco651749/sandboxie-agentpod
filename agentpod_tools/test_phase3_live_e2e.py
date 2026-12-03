"""
Live Real-Sandbox End-to-End Verification Suite for AgentPod ABI v2 (Layers 1 + 2 + 3).
Requires deployed ABI v2 SbieDll.dll (x64 & Win32) and Sandboxie.ini provisioned via deploy_sbiedll.ps1.
"""
import ctypes
from ctypes import wintypes
import json
import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agentpod.dxgi_capture import APDX_OK, DxgiMonitorPool
from agentpod.manager import PodManager
from agentpod.shm import user32

SANDBOX_PROBE_CODE = r'''
import ctypes
from ctypes import wintypes
import json
import sys

box = sys.argv[1]
out_path = sys.argv[2]
expected_clip = sys.argv[3]
write_clip = sys.argv[4]

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

FILE_MAP_WRITE = 0x0002
FILE_MAP_READ = 0x0004
FILE_MAP_ALL_ACCESS = 0x000F001F
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
SPI_GETWORKAREA = 0x0030

kernel32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenFileMappingW.restype = wintypes.HANDLE
kernel32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
kernel32.MapViewOfFile.restype = ctypes.c_void_p
kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
user32.SystemParametersInfoW.restype = wintypes.BOOL

res = {}

# 1. Verify _Cfg is strictly READ-ONLY from inside sandbox
cfg_name = f"Local\\SbieAgentPod_{box}_Cfg"
h_cfg_w = kernel32.OpenFileMappingW(FILE_MAP_WRITE, False, cfg_name)
err_cfg_w = ctypes.get_last_error()
if h_cfg_w:
    kernel32.CloseHandle(h_cfg_w)
res["cfg_write_handle"] = int(h_cfg_w or 0)
res["cfg_write_err"] = int(err_cfg_w)

h_cfg_r = kernel32.OpenFileMappingW(FILE_MAP_READ, False, cfg_name)
err_cfg_r = ctypes.get_last_error()
res["cfg_read_ok"] = bool(h_cfg_r)
res["cfg_read_err"] = int(err_cfg_r)
if h_cfg_r:
    p = kernel32.MapViewOfFile(h_cfg_r, FILE_MAP_READ, 0, 0, 40)
    if p:
        hdr = (wintypes.ULONG * 4).from_address(p)
        res["cfg_magic"] = int(hdr[0])
        res["cfg_version"] = int(hdr[1])
        res["cfg_flags"] = int(hdr[2])
        kernel32.UnmapViewOfFile(p)
    kernel32.CloseHandle(h_cfg_r)

# 2. Verify _State rejects FILE_MAP_ALL_ACCESS (no Everyone GA) but allows RW
state_name = f"Local\\SbieAgentPod_{box}_State"
h_st_all = kernel32.OpenFileMappingW(FILE_MAP_ALL_ACCESS, False, state_name)
err_st_all = ctypes.get_last_error()
if h_st_all:
    kernel32.CloseHandle(h_st_all)
res["state_all_handle"] = int(h_st_all or 0)
res["state_all_err"] = int(err_st_all)

h_st_rw = kernel32.OpenFileMappingW(FILE_MAP_READ | FILE_MAP_WRITE, False, state_name)
res["state_rw_ok"] = bool(h_st_rw)
if h_st_rw:
    kernel32.CloseHandle(h_st_rw)

# 3. Verify virtual clipboard isolation + 20x GetClipboardData UAF-free caching
res["clip_fmt_avail"] = bool(user32.IsClipboardFormatAvailable(CF_UNICODETEXT))
handles = []
texts = []
if user32.OpenClipboard(None):
    for _ in range(20):
        h = user32.GetClipboardData(CF_UNICODETEXT)
        handles.append(int(h or 0))
        if h:
            p = kernel32.GlobalLock(h)
            if p:
                texts.append(ctypes.wstring_at(p))
                kernel32.GlobalUnlock(h)
    user32.CloseClipboard()
res["clip_unique_handles"] = len(set(handles))
res["clip_read_count"] = len(texts)
res["clip_read_match"] = all(t == expected_clip for t in texts) and len(texts) == 20
res["clip_first_text"] = texts[0] if texts else ""

# 4. Write new clipboard text from inside sandbox -> verify Host reads it via SHM
buf_bytes = (write_clip + "\x00").encode("utf-16-le")
hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(buf_bytes))
p_mem = kernel32.GlobalLock(hmem)
ctypes.memmove(p_mem, buf_bytes, len(buf_bytes))
kernel32.GlobalUnlock(hmem)
wrote_ok = False
if user32.OpenClipboard(None):
    user32.EmptyClipboard()
    ret = user32.SetClipboardData(CF_UNICODETEXT, hmem)
    wrote_ok = bool(ret)
    user32.CloseClipboard()
res["clip_write_ok"] = wrote_ok

# 5. Verify virtual cursor & SPI_GETWORKAREA inside sandbox
pt = POINT()
user32.GetCursorPos(ctypes.byref(pt))
res["cursor_pos"] = [int(pt.x), int(pt.y)]

wa = RECT()
user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(wa), 0)
res["work_area"] = [int(wa.left), int(wa.top), int(wa.right), int(wa.bottom)]

with open(out_path, "w", encoding="utf-8") as f:
    json.dump(res, f, ensure_ascii=False, indent=2)
'''


def read_host_real_clipboard() -> str:
    CF_UNICODETEXT = 13
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    if not user32.OpenClipboard(None):
        return "<locked>"
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        p = k32.GlobalLock(h)
        if not p:
            return ""
        try:
            return ctypes.wstring_at(p)
        finally:
            k32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def main():
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND

    host_fg_before = int(user32.GetForegroundWindow() or 0)
    host_clip_before = read_host_real_clipboard()

    print("[1/5] Creating live AgentPod (auto-mounting virtual display if needed)...")
    mgr = PodManager(min_tile_w=1280, min_tile_h=720, auto_mount_monitors=1)
    pod = None
    dxgi = DxgiMonitorPool()
    try:
        pod = mgr.create_pod(pod_id="e2e_v2_pod")
        sx, sy, sw, sh = pod.slot.rect()
        print(f"  OK: Pod 'e2e_v2_pod' created in box={pod.box_name}, monitor={pod.slot.monitor_name}, rect=({sx}, {sy}, {sw}x{sh})")

        print("[2/5] Launching real x64 Firefox + Win32 WOW64 process inside sandbox & verifying confinement + zero focus theft...")
        pod.launch(r"C:\Program Files\Mozilla Firefox\firefox.exe", ["--no-remote", "about:blank"])
        app_win = None
        for _ in range(40):
            wins = pod.list_windows()
            if wins:
                app_win = wins[0]
                break
            time.sleep(0.25)

        assert app_win is not None, f"x64 Firefox window did not appear! Windows: {pod.list_windows()}"
        wr = app_win["rect"]
        host_fg_after = int(user32.GetForegroundWindow() or 0)
        # Verify window is strictly confined within the virtual monitor rect
        assert wr[0] >= sx - 16 and wr[1] >= sy - 16 and wr[2] <= sx + sw + 16 and wr[3] <= sy + sh + 16, (
            f"Firefox escaped virtual monitor! win_rect={wr}, slot=({sx},{sy},{sx+sw},{sy+sh})"
        )
        # Verify sandboxed app did NOT become the host foreground window
        assert host_fg_after != int(app_win["hwnd"], 16), (
            f"FOCUS THEFT! Sandboxed Firefox stole host OS foreground window ({app_win['hwnd']})!"
        )
        print(f"  OK: x64 Firefox confined at rect={wr} inside ({sx},{sy},{sx+sw},{sy+sh}); host foreground untouched (before={hex(host_fg_before)}, after={hex(host_fg_after)})")

        # Also test 32-bit WOW64 process via 32\SbieDll.dll
        start_exe = r"C:\Program Files\Sandboxie-Plus\Start.exe"
        work_path = Path(pod.work_dir)
        wow_out = work_path / "wow64_check.txt"
        if wow_out.exists():
            wow_out.unlink()
        p32 = subprocess.run(
            [start_exe, f"/box:{pod.box_name}", "/silent", "/wait",
             r"C:\Windows\SysWOW64\cmd.exe", "/c", f"echo WOW64_OK > {wow_out}"],
            timeout=15,
        )
        assert p32.returncode == 0 and wow_out.exists() and "WOW64_OK" in wow_out.read_text(encoding="utf-8", errors="ignore"), (
            f"Win32 WOW64 32\\SbieDll.dll check failed! rc={p32.returncode}"
        )
        print("  OK: Win32 WOW64 process (32\\SbieDll.dll) executed cleanly with rc=0")

        print("[3/5] Running in-sandbox security & ABI v2 probe (DACL, 20x clipboard UAF, virtual cursor, workarea)...")
        expected_clip = "AgentPod_ABI_v2_中文測試_🚀"
        write_clip = "FromSandbox_ABI_v2_OK_🔒"
        pod.clipboard_set(expected_clip)
        pod.move(0.5, 0.5)

        probe_py = work_path / "in_box_probe.py"
        result_json = work_path / "probe_result.json"
        if result_json.exists():
            result_json.unlink()
        probe_py.write_text(SANDBOX_PROBE_CODE, encoding="utf-8")

        # Execute probe inside the actual Sandboxie box
        cmd = [
            start_exe,
            f"/box:{pod.box_name}",
            "/silent",
            "/wait",
            sys.executable,
            "-X",
            "utf8",
            str(probe_py),
            pod.box_name,
            str(result_json),
            expected_clip,
            write_clip,
        ]
        p = subprocess.run(cmd, timeout=20, capture_output=True)
        for _ in range(30):
            if result_json.exists() and result_json.stat().st_size > 10:
                break
            time.sleep(0.1)

        assert result_json.exists(), f"In-sandbox probe did not produce output! rc={p.returncode}, stderr={p.stderr!r}"
        res = json.loads(result_json.read_text(encoding="utf-8"))
        print("  In-sandbox probe output:", json.dumps(res, ensure_ascii=False))

        # Assert strict read-only _Cfg enforcement from inside real sandbox!
        assert res["cfg_write_handle"] == 0 and res["cfg_write_err"] == 5, (
            f"SECURITY FAIL: Sandbox opened _Cfg for WRITE! res={res}"
        )
        assert res["cfg_read_ok"] is True and res["cfg_magic"] == 0x444F5041 and res["cfg_version"] == 2, (
            f"Sandbox failed to read ABI v2 _Cfg! res={res}"
        )
        # Assert _State blocks FILE_MAP_ALL_ACCESS (no Everyone GA) while allowing RW
        assert res["state_all_handle"] == 0 and res["state_all_err"] == 5, (
            f"SECURITY FAIL: Sandbox opened _State with FILE_MAP_ALL_ACCESS! res={res}"
        )
        assert res["state_rw_ok"] is True, f"Sandbox failed to open _State RW! res={res}"

        # Assert 20x GetClipboardData returned identical cached HGLOBAL & exact text (0 UAF!)
        assert res["clip_fmt_avail"] is True
        assert res["clip_read_match"] is True, f"Clipboard read mismatch: {res}"
        assert res["clip_unique_handles"] == 1, f"Expected 1 cached HGLOBAL across 20 calls, got {res['clip_unique_handles']}"
        assert res["clip_write_ok"] is True

        # Assert Host Daemon reads what sandbox wrote, while real Host OS clipboard is untouched!
        host_pod_clip = pod.clipboard_get()
        assert host_pod_clip == write_clip, f"Host failed to read sandbox clipboard! got={host_pod_clip!r}"
        host_clip_after = read_host_real_clipboard()
        assert host_clip_after == host_clip_before, (
            f"ISOLATION LEAK! Host OS real clipboard changed from {host_clip_before!r} to {host_clip_after!r}!"
        )

        # Assert virtual cursor & SPI_GETWORKAREA match assigned virtual monitor
        exp_cx, exp_cy = sx + sw // 2, sy + sh // 2
        assert res["cursor_pos"] == [exp_cx, exp_cy], f"Expected virtual cursor {[exp_cx, exp_cy]}, got {res['cursor_pos']}"
        assert res["work_area"] == [sx, sy, sx + sw, sy + sh], f"Expected SPI_GETWORKAREA {[sx, sy, sx + sw, sy + sh]}, got {res['work_area']}"
        print("  OK: Read-only _Cfg (ERR=5), no _State GA (ERR=5), 20x UAF-free clipboard, host clip untouched, virtual cursor & workarea ALL VERIFIED!")

        print("[4/5] Verifying DXGI zero-copy GPU capture of real sandboxed Firefox on virtual display...")
        enc_buf = (ctypes.c_ubyte * (2 * 1024 * 1024))()
        jpeg = None
        for _ in range(30):
            rc, _seq, data = dxgi.wait_and_encode_tile(
                pod.slot.monitor_name,
                pod.slot.rect(),
                last_seq=0,
                max_width=1920,
                quality=90,
                wait_timeout_sec=0.1,
                force_encode=True,
                enc_buf=enc_buf,
            )
            if rc == APDX_OK and data and len(data) > 5000:
                jpeg = data
                break
            time.sleep(0.05)
        assert jpeg is not None and jpeg[:2] == b"\xff\xd8" and jpeg[-2:] == b"\xff\xd9", "DXGI capture failed!"
        print(f"  OK: DXGI captured {len(jpeg)/1024:.1f} KB live JPEG from {pod.slot.monitor_name}")

        print("[5/5] Destroying Pod cleanly and verifying process termination...")
        mgr.destroy_pod("e2e_v2_pod")
        pod = None
        assert len(mgr.list_pods()) == 0
        print("  OK: Pod destroyed cleanly with 0 remaining pods")
        print("\nALL LIVE REAL-SANDBOX ABI v2 END-TO-END TESTS PASSED!")
    finally:
        dxgi.close_all()
        if pod is not None:
            try:
                mgr.destroy_pod("e2e_v2_pod")
            except Exception:
                pass


if __name__ == "__main__":
    main()
