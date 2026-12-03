"""
Single AgentPod instance controller: manages multiple concurrent apps inside ONE Sandboxie Box
confined to ONE Virtual Monitor / Logical Tile Slot, with its own isolated virtual mouse,
keyboard, focus, capture, clipboard, on-demand screenshot, and cross-sandbox UIA @Ref cache.
"""
import base64
import ctypes
from ctypes import wintypes
import io
import os
import shutil
import subprocess
import threading
import time
from PIL import Image

from .display_pool import TileSlot
from .shm import (
    MK_LBUTTON,
    MK_MBUTTON,
    MK_RBUTTON,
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
    WM_RBUTTONDOWN,
    WM_RBUTTONUP,
    WM_SETCURSOR,
    WM_SETFOCUS,
    WM_SYSKEYDOWN,
    WM_SYSKEYUP,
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
DEFAULT_CHROME_EXE = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
DEFAULT_WORK_ROOT = os.environ.get("AGENTPOD_WORK_ROOT", r"D:\AgentPod_Work")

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
        self._hidden_hwnds: set[int] = set()
        self._drag_target_hwnd: int = 0
        self._win_cache: list[dict] = []
        self._win_cache_ts: float = 0.0
        self.human_locked: bool = False
        self.last_human_input_ts: float = 0.0
        self.work_dir = os.path.join(DEFAULT_WORK_ROOT, box_name)
        os.makedirs(self.work_dir, exist_ok=True)
        user = os.environ.get("USERNAME", "")
        self.sandbox_root = rf"C:\Sandbox\{user}\{box_name}" if user else ""
        self.shm_plane = PodSharedMemory(box_name, mon_rect=slot.rect(), hide_taskbar=False)

    def _check_actor(self, source: str = "agent"):
        """Per-Pod human priority arbiter: pausing THIS Pod never blocks any other Pod."""
        if source == "human":
            self.last_human_input_ts = time.time()
            return
        if self.human_locked:
            raise RuntimeError(f"PAUSED_BY_HUMAN: Pod {self.pod_id} is manually locked for human takeover in Sidecar.")
        if (time.time() - self.last_human_input_ts) < 3.0:
            raise RuntimeError(f"PAUSED_BY_HUMAN: Human interacted with Pod {self.pod_id} <3s ago; AI yielding.")

    def set_human_lock(self, locked: bool) -> dict:
        with self._lock:
            self.human_locked = bool(locked)
            if not locked:
                self.last_human_input_ts = 0.0
            return {"ok": True, "pod_id": self.pod_id, "human_locked": self.human_locked}

    @property
    def shm(self):
        assert self.shm_plane.shm is not None
        return self.shm_plane.shm

    def info(self) -> dict:
        with self._lock:
            attach_input_desktop()
            wins = self.list_windows()
            return {
                "pod_id": self.pod_id,
                "box_name": self.box_name,
                "slot": self.slot.to_dict(),
                "work_dir": self.work_dir,
                "sandbox_root": self.sandbox_root,
                "human_locked": self.human_locked,
                "human_active": self.human_locked or ((time.time() - self.last_human_input_ts) < 3.0),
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
        with self._lock:
            attach_input_desktop()
            before = {w["hwnd_int"] for w in self.list_windows()}
            cmd = [START_EXE, f"/box:{self.box_name}", exe] + (args or [])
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

    def launch_chrome(
        self,
        url: str = "about:blank",
        chrome_exe: str = DEFAULT_CHROME_EXE,
        profile_name: str = "default",
        extra_args: list[str] | None = None,
        wait_window_sec: float = 12.0,
    ) -> dict:
        x, y, w, h = self.slot.rect()
        profile_dir = rf"C:\agentpod_chrome_{self.box_name}_{profile_name}"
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
            url,
        ]
        if extra_args:
            args.extend(extra_args)
        res = self.launch(chrome_exe, args=args, wait_window_sec=wait_window_sec)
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

    def launch_firefox(
        self,
        url: str = "about:blank",
        firefox_exe: str = r"C:\Program Files\Mozilla Firefox\firefox.exe",
        profile_name: str = "default",
        wait_window_sec: float = 12.0,
    ) -> dict:
        """Launch isolated Firefox with dedicated profile and -no-remote."""
        x, y, w, h = self.slot.rect()
        args = [
            "-no-remote",
            "-profile", rf"C:\agentpod_ff_{self.box_name}_{profile_name}",
            url,
        ]
        res = self.launch(firefox_exe, args=args, wait_window_sec=wait_window_sec)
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
                if not cls.startswith(prefix):
                    return True
                rc = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rc))
                w = rc.right - rc.left
                h = rc.bottom - rc.top
                if w < 50 or h < 30:
                    return True
                tbuf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, tbuf, 256)
                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                results.append({
                    "hwnd": hex(hwnd),
                    "hwnd_int": int(hwnd),
                    "pid": int(pid.value),
                    "title": tbuf.value,
                    "class": cls[len(prefix):],
                    "rect": [rc.left, rc.top, rc.right, rc.bottom],
                    "width": w,
                    "height": h,
                })
                return True

            user32.EnumWindows(EnumWindowsProc(cb), 0)
            if self.hide_taskbar:
                for w in results:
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
            root = self._resolve_hwnd(hwnd)
            target_focus = focus_child if (focus_child and user32.IsWindow(focus_child)) else root
            prev_fg = int(self.shm.fg_hwnd)
            prev_focus = int(self.shm.focus_hwnd)

            if prev_fg == root and prev_focus == target_focus:
                return {"ok": True, "hwnd": hex(root), "focus_hwnd": hex(target_focus), "cached": True}

            self.shm.fg_hwnd = root
            self.shm.active_hwnd = root
            self.shm.focus_hwnd = target_focus
            self.shm.seq += 1

            if prev_fg and prev_fg != root and user32.IsWindow(prev_fg):
                user32.SendNotifyMessageW(prev_fg, WM_ACTIVATE, WA_INACTIVE, root)
                user32.SendNotifyMessageW(prev_fg, WM_NCACTIVATE, 0, 0)

            user32.SetWindowPos(root, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            user32.SendNotifyMessageW(root, WM_NCACTIVATE, 1, 0)
            user32.SendNotifyMessageW(root, WM_ACTIVATE, WA_ACTIVE, prev_fg)
            user32.SendNotifyMessageW(target_focus, WM_SETFOCUS, 0, 0)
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

        if 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0:
            sx = int(round(bx + u * bw))
            sy = int(round(by + v * bh))
        else:
            # Treat values > 1.0 as pixel offsets relative to the Pod's Tile origin (or absolute if already inside Tile)
            if bx <= u < bx + bw and by <= v < by + bh:
                sx, sy = int(round(u)), int(round(v))
            else:
                sx, sy = int(round(bx + u)), int(round(by + v))
        return sx, sy

    def _hit_test_pod_window(self, sx: int, sy: int, explicit_hwnd: int | None = None) -> tuple[int, int, int, int]:
        """Return (root_hwnd, target_child_hwnd, client_x, client_y) for screen coords (sx, sy)."""
        if explicit_hwnd and user32.IsWindow(explicit_hwnd):
            root = explicit_hwnd
        else:
            # Fast path for 60Hz mouse move/hover: reuse cached Pod window list for 150ms
            wins = self._win_cache if (self._win_cache and (time.time() - self._win_cache_ts) < 0.15) else self.list_windows()
            root = 0
            for w in wins:
                l, t, r, b = w["rect"]
                if l <= sx < r and t <= sy < b and user32.IsWindow(w["hwnd_int"]):
                    root = w["hwnd_int"]
                    break
            if not root:
                root = self._resolve_hwnd(None)

        # If a window inside this Pod currently holds virtual mouse capture (e.g. mid-drag), deliver to it!
        cap = int(self.shm.capture_hwnd)
        if cap and user32.IsWindow(cap):
            pt = POINT(sx, sy)
            user32.ScreenToClient(cap, ctypes.byref(pt))
            return root, cap, pt.x, pt.y

        cur = root
        for _ in range(12):
            pt = POINT(sx, sy)
            user32.ScreenToClient(cur, ctypes.byref(pt))
            child = user32.ChildWindowFromPointEx(cur, pt, 0x0001 | 0x0002)
            if not child or child == cur:
                return root, cur, pt.x, pt.y
            cur = child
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

    def click(
        self,
        u: float,
        v: float,
        button: str = "left",
        double: bool = False,
        hwnd: int | str | None = None,
        coord_space: str = "pod",
        source: str = "agent",
    ) -> dict:
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            explicit = int(hwnd, 0) if isinstance(hwnd, str) else hwnd
            sx, sy = self._to_screen_coords(u, v, explicit, coord_space)
            self._update_cursor_shm(sx, sy)
            root, target, cx, cy = self._hit_test_pod_window(sx, sy, explicit)
            self.focus_window(root, target)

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
            user32.PostMessageW(target, WM_MOUSEACTIVATE, root, make_lparam(1, msg_down))

            self.shm_plane.set_vk(vk, True)
            user32.PostMessageW(target, msg_down, mk, client_lp)
            time.sleep(0.025)
            self.shm_plane.set_vk(vk, False)
            user32.PostMessageW(target, msg_up, 0, client_lp)

            if double and button == "left":
                time.sleep(0.04)
                self.shm_plane.set_vk(vk, True)
                user32.PostMessageW(target, WM_LBUTTONDBLCLK, mk, client_lp)
                time.sleep(0.025)
                self.shm_plane.set_vk(vk, False)
                user32.PostMessageW(target, WM_LBUTTONUP, 0, client_lp)

            return {"ok": True, "root": hex(root), "target": hex(target), "screen": [sx, sy], "client": [cx, cy]}

    def mouse_down(
        self,
        u: float,
        v: float,
        button: str = "left",
        hwnd: int | str | None = None,
        coord_space: str = "pod",
        source: str = "agent",
    ) -> dict:
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            explicit = int(hwnd, 0) if isinstance(hwnd, str) else hwnd
            sx, sy = self._to_screen_coords(u, v, explicit, coord_space)
            self._update_cursor_shm(sx, sy)
            root, target, cx, cy = self._hit_test_pod_window(sx, sy, explicit)
            self.focus_window(root, target)
            self._drag_target_hwnd = target

            if button == "right":
                vk, msg_down, mk = VK_RBUTTON, WM_RBUTTONDOWN, MK_RBUTTON
            elif button == "middle":
                vk, msg_down, mk = VK_MBUTTON, WM_MBUTTONDOWN, MK_MBUTTON
            else:
                vk, msg_down, mk = VK_LBUTTON, WM_LBUTTONDOWN, MK_LBUTTON

            client_lp = make_lparam(cx, cy)
            user32.PostMessageW(target, WM_NCHITTEST, 0, make_lparam(sx, sy))
            user32.PostMessageW(target, WM_SETCURSOR, target, make_lparam(1, WM_MOUSEMOVE))
            user32.PostMessageW(target, WM_MOUSEMOVE, 0, client_lp)
            user32.PostMessageW(target, WM_MOUSEACTIVATE, root, make_lparam(1, msg_down))
            self.shm_plane.set_vk(vk, True)
            user32.PostMessageW(target, msg_down, mk, client_lp)
            return {"ok": True, "root": hex(root), "target": hex(target), "screen": [sx, sy]}

    def mouse_up(
        self,
        u: float,
        v: float,
        button: str = "left",
        hwnd: int | str | None = None,
        coord_space: str = "pod",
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
                pt = POINT(sx, sy)
                user32.ScreenToClient(target, ctypes.byref(pt))
                cx, cy = pt.x, pt.y
            else:
                _root, target, cx, cy = self._hit_test_pod_window(sx, sy, explicit)
            self._drag_target_hwnd = 0

            if button == "right":
                vk, msg_up = VK_RBUTTON, WM_RBUTTONUP
            elif button == "middle":
                vk, msg_up = VK_MBUTTON, WM_MBUTTONUP
            else:
                vk, msg_up = VK_LBUTTON, WM_LBUTTONUP

            self.shm_plane.set_vk(vk, False)
            user32.PostMessageW(target, msg_up, 0, make_lparam(cx, cy))
            return {"ok": True, "target": hex(target), "screen": [sx, sy]}

    def move(self, u: float, v: float, hwnd: int | str | None = None, coord_space: str = "pod", source: str = "agent") -> dict:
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
            wparam = 0
            if self.shm.key_state[VK_LBUTTON] & 0x80:
                wparam |= MK_LBUTTON
            if self.shm.key_state[VK_RBUTTON] & 0x80:
                wparam |= MK_RBUTTON
            if self.shm.key_state[VK_MBUTTON] & 0x80:
                wparam |= MK_MBUTTON
            user32.PostMessageW(target, WM_MOUSEMOVE, wparam, make_lparam(cx, cy))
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
            root, target, cx1, cy1 = self._hit_test_pod_window(sx1, sy1, explicit)
            self.focus_window(root, target)

            user32.PostMessageW(target, WM_MOUSEMOVE, 0, make_lparam(cx1, cy1))
            self.shm_plane.set_vk(vk, True)
            user32.PostMessageW(target, msg_down, mk, make_lparam(cx1, cy1))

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
        source: str = "agent",
    ) -> dict:
        with self._lock:
            self._check_actor(source)
            attach_input_desktop()
            explicit = int(hwnd, 0) if isinstance(hwnd, str) else hwnd
            sx, sy = self._to_screen_coords(u, v, explicit, coord_space)
            self._update_cursor_shm(sx, sy)
            root, target, _cx, _cy = self._hit_test_pod_window(sx, sy, explicit)
            # WM_MOUSEWHEEL uses screen coords in lParam and signed wheel delta in HIWORD(wParam)
            wp = ((delta & 0xFFFF) << 16)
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
            for ch in text:
                if ch == "\n":
                    user32.PostMessageW(target, WM_KEYDOWN, 0x0D, make_key_lparam(0x0D, False))
                    user32.PostMessageW(target, WM_KEYUP, 0x0D, make_key_lparam(0x0D, True))
                else:
                    user32.PostMessageW(target, WM_CHAR, ord(ch), 1)
                if interval > 0:
                    time.sleep(interval)
            return {"ok": True, "target": hex(target), "chars": len(text)}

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
            # Ensure the owning window is virtually active (critical for newly launched Chrome/Electron)
            if int(self.shm.active_hwnd) != target and user32.IsWindow(target):
                self.focus_window(target, target)
            else:
                user32.SendNotifyMessageW(target, WM_NCACTIVATE, 1, 0)
                user32.SendNotifyMessageW(target, WM_ACTIVATE, WA_ACTIVE, 0)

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
            return self.shm_plane.get_clipboard_text()

    def clipboard_set(self, text: str) -> dict:
        with self._lock:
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
    ) -> dict:
        """Lock-free on-demand GDI capture of this Pod's Virtual Monitor / Tile (never blocks mouse/keyboard input)."""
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

        res: dict = {"ok": True, "width": img.width, "height": img.height, "rect": [x, y, w, h_px]}
        if out_path:
            os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
            img.save(out_path, format=fmt_up)
            res["path"] = out_path
        if as_base64 or not out_path:
            bio = io.BytesIO()
            save_kwargs = {"quality": 75} if fmt_up == "JPEG" else {}
            img.save(bio, format=fmt_up, **save_kwargs)
            res["mime"] = "image/jpeg" if fmt_up == "JPEG" else "image/png"
            res["base64"] = base64.b64encode(bio.getvalue()).decode("ascii")
        return res

    def uia_snapshot(
        self,
        hwnd: int | str | None = None,
        filter_text: str | None = None,
        max_nodes: int = 200,
    ) -> dict:
        """Cross-sandbox UIA tree snapshot assigning compact @1, @2, ... refs with Pod-normalized (u, v)."""
        import uiautomation as auto

        with self._lock:
            attach_input_desktop()
            root_hwnd = self._resolve_hwnd(hwnd)
            mx, my, mw, mh = self.slot.rect()
            interactive_types = {
                "EditControl", "ButtonControl", "HyperlinkControl", "CheckBoxControl",
                "RadioButtonControl", "ComboBoxControl", "MenuItemControl", "TabItemControl",
                "ListItemControl", "DocumentControl", "TextControl",
            }
            refs: dict[str, dict] = {}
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
                                entry = {
                                    "ref": ref,
                                    "type": ctype.replace("Control", ""),
                                    "name": name[:100],
                                    "u": u,
                                    "v": v,
                                    "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
                                    "hwnd": hex(root_hwnd),
                                }
                                refs[ref] = entry
                                items.append(entry)
                    if depth < 14:
                        try:
                            children = node.GetChildren()
                        except Exception:
                            children = []
                        for ch in reversed(children[:40]):
                            stack.append((ch, depth + 1))

            self._uia_refs = refs
            return {"ok": True, "hwnd": hex(root_hwnd), "visited": visited, "count": len(items), "elements": items}

    def uia_act(self, ref: str, button: str = "left", double: bool = False) -> dict:
        """Click/activate an element by its @Ref from the latest uia_snapshot."""
        with self._lock:
            if ref not in self._uia_refs:
                raise KeyError(f"Unknown ref {ref!r}. Call uia_snapshot first.")
            el = self._uia_refs[ref]
            res = self.click(el["u"], el["v"], button=button, double=double, hwnd=el["hwnd"], coord_space="pod")
            res["ref"] = ref
            res["element"] = el["name"]
            return res

    def uia_fill(self, ref: str, text: str, clear_first: bool = True, submit: bool = False) -> dict:
        """Focus a @Ref input element and fill Unicode text via this Pod's isolated clipboard."""
        with self._lock:
            if ref not in self._uia_refs:
                raise KeyError(f"Unknown ref {ref!r}. Call uia_snapshot first.")
            el = self._uia_refs[ref]
            self.click(el["u"], el["v"], hwnd=el["hwnd"], coord_space="pod")
            time.sleep(0.08)
            if clear_first:
                self.hotkey("ctrl+a", hwnd=el["hwnd"])
                time.sleep(0.04)
            self.paste_text(text, hwnd=el["hwnd"])
            if submit:
                time.sleep(0.05)
                self.hotkey("enter", hwnd=el["hwnd"])
            return {"ok": True, "ref": ref, "element": el["name"], "chars": len(text), "submitted": submit}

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

        # 1. Shared work volume (direct host pass-through via OpenFilePath)
        if os.path.isdir(self.work_dir):
            for root, _dirs, files in os.walk(self.work_dir):
                for fn in files:
                    if ext and not fn.lower().endswith(ext):
                        continue
                    fp = os.path.join(root, fn)
                    try:
                        st = os.stat(fp)
                        work_files.append({
                            "source": "work_dir",
                            "virtual_path": fp,
                            "host_path": fp,
                            "size": st.st_size,
                            "mtime": st.st_mtime,
                        })
                    except OSError:
                        pass

        # 2. Sandbox drive mirror (C:\Sandbox\<user>\<box>\drive\<L>\...)
        drive_root = os.path.join(self.sandbox_root, "drive") if self.sandbox_root else ""
        if drive_root and os.path.isdir(drive_root):
            for root, dirs, files in os.walk(drive_root):
                if not include_cache:
                    dirs[:] = [
                        d for d in dirs
                        if d.lower() not in skip_dirs and not any(d.lower().startswith(p) for p in skip_dirs if p.endswith("_"))
                    ]
                for fn in files:
                    if ext and not fn.lower().endswith(ext):
                        continue
                    fp = os.path.join(root, fn)
                    rel = os.path.relpath(fp, drive_root)
                    parts = rel.split(os.sep, 1)
                    virt = f"{parts[0]}:\\{parts[1]}" if len(parts) == 2 else rel
                    try:
                        st = os.stat(fp)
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
        Copy a file generated inside the sandbox (either virtual path like 'D:\\out\\a.pdf'
        or direct path under C:\\Sandbox\\<user>\\<box>\\...) to host_dest.
        """
        if not self.sandbox_root:
            raise RuntimeError("Sandbox root unknown")

        # Resolve virtual drive path (e.g. 'C:\foo\bar.txt') into sandbox mirror path
        cand = sandbox_path.strip()
        if len(cand) >= 3 and cand[1] == ":" and cand[2] in ("\\", "/"):
            drive_letter = cand[0].upper()
            sub = cand[3:].lstrip("\\/")
            mirror = os.path.abspath(os.path.join(self.sandbox_root, "drive", drive_letter, sub))
            src = mirror if os.path.exists(mirror) else os.path.abspath(cand)
        else:
            src = os.path.abspath(cand)

        sb_abs = os.path.abspath(self.sandbox_root)
        wk_abs = os.path.abspath(self.work_dir)
        if not (src.lower().startswith(sb_abs.lower() + os.sep) or src.lower().startswith(wk_abs.lower() + os.sep)):
            raise PermissionError(f"Refusing to export path outside this Pod's sandbox/work_dir: {src}")
        if not os.path.isfile(src):
            raise FileNotFoundError(f"Sandboxed file not found: {src}")

        dest = os.path.abspath(host_dest)
        if os.path.isdir(dest) or host_dest.endswith(("\\", "/")):
            os.makedirs(dest, exist_ok=True)
            dest = os.path.join(dest, os.path.basename(src))
        else:
            os.makedirs(os.path.dirname(dest), exist_ok=True)

        shutil.copy2(src, dest)
        return {"ok": True, "src": src, "dest": dest, "size": os.path.getsize(dest)}

    # -----------------------------------------------------------------------
    # Teardown
    # -----------------------------------------------------------------------

    def terminate(self, clean_files: bool = False):
        with self._lock:
            subprocess.run([START_EXE, f"/box:{self.box_name}", "/terminate"], capture_output=True)
            time.sleep(0.3)
            self._uia_refs.clear()
            self._hidden_hwnds.clear()
            if clean_files:
                user = os.environ.get("USERNAME", "")
                sb_dir = rf"C:\Sandbox\{user}\{self.box_name}"
                if user and os.path.isdir(sb_dir):
                    shutil.rmtree(sb_dir, ignore_errors=True)

    def close(self, terminate_apps: bool = True, clean_files: bool = False):
        if terminate_apps:
            self.terminate(clean_files=clean_files)
        self.shm_plane.close()
