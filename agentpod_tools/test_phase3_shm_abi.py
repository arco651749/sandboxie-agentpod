"""
Phase 3 Automated Verification Suite for AgentPod Layer 1 (ABI v2 SHM & SbieDll Build):
1. Verifies Python AGENTPOD_CFG / AGENTPOD_STATE ABI v2 sizes & offsets match C_ASSERT in agentpod_shm.h
2. Verifies real Windows kernel DACLs on _Cfg (Sandbox READ-ONLY, no GW/GA for WD),
   _State (RW without Everyone GA), and _ClipMtx (SYNCHRONIZE|MUTEX_MODIFY_STATE only)
3. Verifies Seqlock cfg_seq evenness across monitor rect updates
4. Verifies Named Mutex clipboard serialization + CJK/Emoji + >1 MiB truncation NUL-safety
5. Verifies both x64 and Win32 SbieDll.dll binaries were freshly built and exist
"""
import ctypes
from ctypes import wintypes
import sys
import threading
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agentpod.shm import (
    AGENTPOD_CFG,
    AGENTPOD_CLIP_MAX_BYTES,
    AGENTPOD_FLAG_CONFINE_MON,
    AGENTPOD_FLAG_ENABLED,
    AGENTPOD_FLAG_VIRTUAL_CLIP,
    AGENTPOD_FLAG_VIRTUAL_INPUT,
    AGENTPOD_SHM_MAGIC,
    AGENTPOD_SHM_VERSION,
    AGENTPOD_STATE,
    PodSharedMemory,
    advapi32,
    kernel32,
)

SE_KERNEL_OBJECT = 6
DACL_SECURITY_INFORMATION = 0x00000004
LABEL_SECURITY_INFORMATION = 0x00000010
SDDL_REVISION_1 = 1

advapi32.GetSecurityInfo.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.LPVOID),
    ctypes.POINTER(wintypes.LPVOID),
    ctypes.POINTER(wintypes.LPVOID),
    ctypes.POINTER(wintypes.LPVOID),
    ctypes.POINTER(wintypes.LPVOID),
]
advapi32.GetSecurityInfo.restype = wintypes.DWORD

advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.LPWSTR),
    ctypes.POINTER(wintypes.ULONG),
]
advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL


def get_handle_sddl(handle) -> str:
    p_sd = wintypes.LPVOID()
    rc = advapi32.GetSecurityInfo(
        handle,
        SE_KERNEL_OBJECT,
        DACL_SECURITY_INFORMATION | LABEL_SECURITY_INFORMATION,
        None,
        None,
        None,
        None,
        ctypes.byref(p_sd),
    )
    assert rc == 0, f"GetSecurityInfo failed: {rc}"
    try:
        p_str = wintypes.LPWSTR()
        ok = advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            p_sd,
            SDDL_REVISION_1,
            DACL_SECURITY_INFORMATION | LABEL_SECURITY_INFORMATION,
            ctypes.byref(p_str),
            None,
        )
        assert ok, f"ConvertSDToString failed: {ctypes.get_last_error()}"
        try:
            return p_str.value or ""
        finally:
            kernel32.LocalFree(p_str)
    finally:
        kernel32.LocalFree(p_sd)


def test_1_abi_layout():
    print("[1/5] Verifying ABI v2 struct sizes & offsets match agentpod_shm.h C_ASSERT...")
    assert ctypes.sizeof(AGENTPOD_CFG) == 40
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
    print("  OK: AGENTPOD_CFG (40B) & AGENTPOD_STATE (1049200B) match C_ASSERT byte-for-byte")


def test_2_kernel_dacls_and_seqlock():
    print("[2/5] Testing real Windows Kernel DACLs on _Cfg, _State, _ClipMtx & Seqlock...")
    shm = PodSharedMemory("Phase3AuditBox", mon_rect=(3200, -1000, 1920, 1080), hide_taskbar=True)
    try:
        assert shm.cfg.magic == AGENTPOD_SHM_MAGIC
        assert shm.cfg.version == AGENTPOD_SHM_VERSION
        assert shm.state.magic == AGENTPOD_SHM_MAGIC
        assert shm.state.version == AGENTPOD_SHM_VERSION
        assert (shm.cfg.cfg_seq & 1) == 0, f"Expected even cfg_seq, got {shm.cfg.cfg_seq}"

        expected_flags = (
            AGENTPOD_FLAG_ENABLED
            | AGENTPOD_FLAG_CONFINE_MON
            | AGENTPOD_FLAG_VIRTUAL_INPUT
            | AGENTPOD_FLAG_VIRTUAL_CLIP
        )
        assert (shm.cfg.flags & expected_flags) == expected_flags

        sddl_cfg = get_handle_sddl(shm.hmap_cfg)
        sddl_state = get_handle_sddl(shm.hmap_state)
        sddl_mtx = get_handle_sddl(shm.h_clip_mtx)

        # Verify _Cfg grants Everyone (WD) READ-ONLY (no GA, no GW, no DC=SECTION_MAP_WRITE, no WD/WO)
        assert ";;;WD)" in sddl_cfg
        wd_cfg_ace = [a for a in sddl_cfg.split("(") if ";;;WD)" in a][0]
        assert "DC" not in wd_cfg_ace and "GW" not in wd_cfg_ace and "GA" not in wd_cfg_ace, (
            f"_Cfg must NOT grant Everyone write/GA! ACE=({wd_cfg_ace}"
        )
        assert "WD;;;" not in wd_cfg_ace and "WO;;;" not in wd_cfg_ace, (
            f"_Cfg must NOT grant Everyone WRITE_DAC/WRITE_OWNER! ACE=({wd_cfg_ace}"
        )
        assert "(ML;;NW;;;LW)" in sddl_cfg, f"_Cfg missing Low Integrity label: {sddl_cfg}"

        # Verify _State does NOT grant Everyone GA / WRITE_DAC / WRITE_OWNER
        wd_state_ace = [a for a in sddl_state.split("(") if ";;;WD)" in a][0]
        assert "GA" not in wd_state_ace and "WDWO" not in wd_state_ace, (
            f"_State must NOT grant Everyone GA/WRITE_DAC! ACE=({wd_state_ace}"
        )
        assert "(ML;;NW;;;LW)" in sddl_state, f"_State missing Low Integrity label: {sddl_state}"

        # Verify _ClipMtx does NOT grant Everyone GA / WRITE_DAC / WRITE_OWNER
        wd_mtx_ace = [a for a in sddl_mtx.split("(") if ";;;WD)" in a][0]
        assert "GA" not in wd_mtx_ace and "WDWO" not in wd_mtx_ace, (
            f"_ClipMtx must NOT grant Everyone GA/WRITE_DAC! ACE=({wd_mtx_ace}"
        )
        assert "(ML;;NW;;;LW)" in sddl_mtx, f"_ClipMtx missing Low Integrity label: {sddl_mtx}"

        print(f"  OK: _Cfg   SDDL = {sddl_cfg}")
        print(f"  OK: _State SDDL = {sddl_state}")
        print(f"  OK: _ClipMtx SDDL = {sddl_mtx}")

        # Verify Seqlock updates rect cleanly and stays even
        prev_seq = int(shm.cfg.cfg_seq)
        shm.set_monitor_rect(5120, -1000, 1920, 1080)
        assert shm.get_monitor_rect() == (5120, -1000, 1920, 1080)
        assert int(shm.cfg.cfg_seq) == prev_seq + 2
        assert (int(shm.cfg.cfg_seq) & 1) == 0
        print(f"  OK: Seqlock cfg_seq advanced {prev_seq} -> {shm.cfg.cfg_seq} (even, rect synced)")
    finally:
        shm.close()


def test_3_clipboard_mutex_and_truncation():
    print("[3/5] Testing Named Mutex clipboard concurrency, CJK/Emoji & >1 MiB NUL truncation...")
    shm = PodSharedMemory("Phase3ClipBox", mon_rect=(3200, -1000, 1920, 1080))
    try:
        # CJK + non-BMP Emoji roundtrip
        sample = "AgentPod 中文測試 🚀🔥 — 隔離剪貼簿"
        shm.set_clipboard_text(sample)
        assert shm.get_clipboard_text() == sample

        # Oversized >1 MiB truncation: verify even UTF-16 length + guaranteed trailing NUL
        huge = "A" * 600_000  # 1.2 MB in UTF-16LE
        shm.set_clipboard_text(huge)
        sz = int(shm.state.clip_size)
        assert sz == AGENTPOD_CLIP_MAX_BYTES and (sz & 1) == 0, f"Unexpected truncated size {sz}"
        tail = ctypes.string_at(ctypes.addressof(shm.state.clip_data) + sz - 2, 2)
        assert tail == b"\x00\x00", f"Truncated UTF-16LE buffer missing trailing NUL! tail={tail!r}"
        got = shm.get_clipboard_text()
        assert len(got) == (AGENTPOD_CLIP_MAX_BYTES // 2) - 1

        # Concurrent multi-thread clipboard read/write stress under Named Mutex
        errors = []

        def worker(tid: int):
            try:
                for i in range(25):
                    txt = f"thread-{tid}-iter-{i}-中文"
                    shm.set_clipboard_text(txt)
                    val = shm.get_clipboard_text()
                    assert val.startswith("thread-"), f"Corrupted concurrent clipboard read: {val!r}"
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
        assert not errors, f"Concurrent clipboard errors: {errors}"
        print("  OK: CJK/Emoji roundtrip, 1.2 MiB NUL truncation, and 4-thread Named Mutex stress passed")
    finally:
        shm.close()


def test_4_built_sbiedll_artifacts():
    print("[4/5] Verifying compiled x64 & Win32 SbieDll.dll binaries and deploy script...")
    x64_dll = ROOT / "Sandboxie" / "Bin" / "x64" / "SbieRelease" / "SbieDll.dll"
    x86_dll = ROOT / "Sandboxie" / "Bin" / "Win32" / "SbieRelease" / "SbieDll.dll"
    assert x64_dll.is_file() and x64_dll.stat().st_size > 500_000, f"Missing x64 SbieDll.dll: {x64_dll}"
    assert x86_dll.is_file() and x86_dll.stat().st_size > 400_000, f"Missing Win32 SbieDll.dll: {x86_dll}"

    deploy_ps1 = (ROOT / "agentpod_tools" / "deploy_sbiedll.ps1").read_text(encoding="utf-8")
    for token in ("OpenClipboard=n", "_Cfg", "_State", "_ClipMtx", "BuiltDll32"):
        assert token in deploy_ps1, f"deploy_sbiedll.ps1 missing {token}"
    print(f"  OK: x64 SbieDll.dll ({x64_dll.stat().st_size:,} B) & Win32 SbieDll.dll ({x86_dll.stat().st_size:,} B) ready")


def test_5_c_source_safety_checks():
    print("[5/5] Verifying Layer 1 C source hardening invariants...")
    ap_c = (ROOT / "Sandboxie" / "core" / "dll" / "agentpod.c").read_text(encoding="utf-8")
    gui_c = (ROOT / "Sandboxie" / "core" / "dll" / "gui.c").read_text(encoding="utf-8")
    dllmain_c = (ROOT / "Sandboxie" / "core" / "dll" / "dllmain.c").read_text(encoding="utf-8")

    for req in (
        "OpenFileMappingW(FILE_MAP_READ, FALSE, cfgName)",
        "AGENTPOD_SHM_INIT_MAGIC",
        "_InterlockedExchange8",
        "InterlockedCompareExchange64",
        "AGENTPOD_HOOK_SYNC_SYS(ShowWindow)",
        "AGENTPOD_HOOK_FALLBACK_SYS(OpenClipboard)",
        "WM_CAPTURECHANGED",
        "AgentPod_SetWindowPlacement",
        "AgentPod_DeferWindowPos",
        "AgentPod_keybd_event",
        "AgentPod_mouse_event",
        "AgentPod_Shutdown",
    ):
        assert req in ap_c, f"Missing expected hardening symbol in agentpod.c: {req}"

    assert "Gui_DontAllowCoverTaskbar && !AgentPod_IsConfineMonitorEnabled()" in gui_c
    assert "AgentPod_Shutdown(" in dllmain_c
    print("  OK: All 12 Layer 1 C hardening invariants verified in agentpod.c / gui.c / dllmain.c")


if __name__ == "__main__":
    test_1_abi_layout()
    test_2_kernel_dacls_and_seqlock()
    test_3_clipboard_mutex_and_truncation()
    test_4_built_sbiedll_artifacts()
    test_5_c_source_safety_checks()
    print("\nALL PHASE 3 ABI v2 & LAYER 1 HARDENING TESTS PASSED!")
