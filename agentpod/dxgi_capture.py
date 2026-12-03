"""
AgentPod Native DXGI Desktop Duplication Pool.
Wraps agentpod/native/agentpod_dxgi.dll for ~4-5ms GPU tile capture + WIC JPEG encoding
across multiple virtual displays (including 4K multi-tile slices).
"""
from __future__ import annotations

import ctypes
import os
import threading
from pathlib import Path
from typing import Optional

APDX_OK = 1
APDX_NO_CHANGE = 0
APDX_ERR_LOST = -1
APDX_ERR_INVALID = -2
APDX_ERR_FAILED = -3
APDX_ERR_BUF_SMALL = -4


class _DxgiMonitorSession:
    def __init__(self, dll: ctypes.WinDLL, monitor_name: str):
        self.dll = dll
        self.monitor_name = monitor_name
        self.lock = threading.Lock()
        self.handle: Optional[int] = None
        self.mon_rect = (0, 0, 0, 0)
        self.buf = ctypes.create_string_buffer(2 * 1024 * 1024)
        self.out_size = ctypes.c_int(0)
        self.has_captured_once = False
        self._open_unlocked()

    def _open_unlocked(self) -> bool:
        if self.handle:
            try:
                self.dll.dxgi_destroy(self.handle)
            except Exception:
                pass
            self.handle = None
        rect = (ctypes.c_int * 4)()
        h = self.dll.dxgi_create(self.monitor_name, rect)
        if not h:
            return False
        self.handle = h
        self.mon_rect = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
        self.has_captured_once = False
        return True

    def capture_tile_jpeg(
        self,
        tile_rect: tuple[int, int, int, int],
        max_width: int = 1280,
        quality: int = 75,
        timeout_ms: int = 16,
        force_encode: bool = False,
    ) -> tuple[int, Optional[bytes]]:
        """
        Returns (status_code, jpeg_bytes_or_None).
        status_code == APDX_OK -> new (or forced cached) JPEG bytes ready to send
        status_code == APDX_NO_CHANGE -> idle desktop, 0% CPU work
        """
        with self.lock:
            if not self.handle and not self._open_unlocked():
                return APDX_ERR_LOST, None

            tx, ty, tw, th = tile_rect
            mx, my, mw, mh = self.mon_rect
            if tw == mw and th == mh:
                rel_x, rel_y = 0, 0
            else:
                rel_x = max(0, min(tx - mx, max(0, mw - tw)))
                rel_y = max(0, min(ty - my, max(0, mh - th)))

            rc = self.dll.dxgi_capture_tile_jpeg(
                self.handle,
                int(rel_x),
                int(rel_y),
                int(tw),
                int(th),
                int(max_width),
                int(quality),
                int(timeout_ms),
                1 if force_encode else 0,
                self.buf,
                len(self.buf),
                ctypes.byref(self.out_size),
            )
            if rc == APDX_ERR_BUF_SMALL and self.out_size.value > len(self.buf):
                self.buf = ctypes.create_string_buffer(self.out_size.value + 256 * 1024)
                rc = self.dll.dxgi_capture_tile_jpeg(
                    self.handle,
                    int(rel_x),
                    int(rel_y),
                    int(tw),
                    int(th),
                    int(max_width),
                    int(quality),
                    0,
                    1,
                    self.buf,
                    len(self.buf),
                    ctypes.byref(self.out_size),
                )
            elif rc == APDX_ERR_LOST:
                self._open_unlocked()
                return APDX_ERR_LOST, None

            if rc == APDX_OK and self.out_size.value > 0:
                self.has_captured_once = True
                return APDX_OK, self.buf.raw[: self.out_size.value]
            return rc, None

    def close(self):
        with self.lock:
            if self.handle:
                try:
                    self.dll.dxgi_destroy(self.handle)
                except Exception:
                    pass
                self.handle = None


class DxgiMonitorPool:
    """Manages one reusable DXGI Desktop Duplication session per virtual/physical monitor."""

    def __init__(self):
        self._lock = threading.Lock()
        self._sessions: dict[str, _DxgiMonitorSession] = {}
        self._dll: Optional[ctypes.WinDLL] = None
        self.available = False
        self._load_dll()

    def _load_dll(self):
        dll_path = Path(__file__).resolve().parent / "native" / "agentpod_dxgi.dll"
        if not dll_path.is_file():
            return
        try:
            dll = ctypes.WinDLL(str(dll_path))
            dll.dxgi_create.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
            dll.dxgi_create.restype = ctypes.c_void_p
            dll.dxgi_destroy.argtypes = [ctypes.c_void_p]
            dll.dxgi_destroy.restype = None
            dll.dxgi_capture_tile_jpeg.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_int),
            ]
            dll.dxgi_capture_tile_jpeg.restype = ctypes.c_int
            self._dll = dll
            self.available = True
        except Exception as e:
            print(f"[AgentPod DXGI] Failed to load {dll_path}: {e}")
            self.available = False

    def _get_session(self, monitor_name: str) -> Optional[_DxgiMonitorSession]:
        if not self.available or not self._dll:
            return None
        key = monitor_name.upper()
        with self._lock:
            sess = self._sessions.get(key)
            if sess is None:
                sess = _DxgiMonitorSession(self._dll, monitor_name)
                if sess.handle:
                    self._sessions[key] = sess
                else:
                    return None
            return sess

    def capture_tile_jpeg(
        self,
        monitor_name: str,
        tile_rect: tuple[int, int, int, int],
        max_width: int = 1280,
        quality: int = 75,
        timeout_ms: int = 16,
        force_encode: bool = False,
    ) -> tuple[int, Optional[bytes]]:
        sess = self._get_session(monitor_name)
        if sess is None:
            return APDX_ERR_FAILED, None
        return sess.capture_tile_jpeg(
            tile_rect=tile_rect,
            max_width=max_width,
            quality=quality,
            timeout_ms=timeout_ms,
            force_encode=force_encode,
        )

    def close_all(self):
        with self._lock:
            for s in self._sessions.values():
                s.close()
            self._sessions.clear()
