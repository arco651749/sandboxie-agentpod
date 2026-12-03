"""
AgentPod Native DXGI Desktop Duplication Pool (Phase 2 Producer-Consumer Fan-Out).
- 1 dedicated background Producer thread per virtual/physical monitor polls DXGI AcquireNextFrame
  and updates a monotonic frame_seq, eliminating 4K multi-tile frame starvation & lock contention.
- Multiple Pods on the same 4K monitor (or multiple WS viewers watching the same Pod) independently
  wait on frame_seq and GPU-crop only their own Tile rect without stealing each other's frames.
- Uses ctypes.string_at() to copy ONLY the actual JPEG bytes (~60-100 KB) instead of cloning 2 MB buffers.
- Safe shutdown with _closed flag + exponential backoff on unplugged/lost monitors.
"""
from __future__ import annotations

import ctypes
import threading
import time
from pathlib import Path
from typing import Optional

APDX_OK = 1
APDX_NO_CHANGE = 0
APDX_ERR_LOST = -1
APDX_ERR_INVALID = -2
APDX_ERR_FAILED = -3
APDX_ERR_BUF_SMALL = -4


class _DxgiMonitorSession:
    """Dedicated per-monitor DXGI producer + thread-safe multi-tile encoder."""

    def __init__(self, dll: ctypes.WinDLL, monitor_name: str):
        self.dll = dll
        self.monitor_name = monitor_name
        self._state_lock = threading.Lock()
        self._cond = threading.Condition(self._state_lock)
        self._closed = False
        self._handle: Optional[int] = None
        self.mon_rect = (0, 0, 0, 0)
        self.latest_seq: int = 0
        self._active_waiters: int = 0
        self._in_flight_encodes: int = 0
        self._next_retry_at: float = 0.0
        self._retry_backoff: float = 0.5
        self._producer_thread = threading.Thread(
            target=self._producer_loop,
            name=f"ap_dxgi_prod_{monitor_name.replace(chr(92), '_')}",
            daemon=True,
        )
        self._producer_thread.start()

    def _open_handle(self) -> Optional[int]:
        now = time.monotonic()
        if now < self._next_retry_at:
            return None
        rect = (ctypes.c_int * 4)()
        h = self.dll.dxgi_create(self.monitor_name, rect)
        if not h:
            self._next_retry_at = now + self._retry_backoff
            self._retry_backoff = min(5.0, self._retry_backoff * 2.0)
            return None
        self._retry_backoff = 0.5
        self._next_retry_at = 0.0
        with self._state_lock:
            if self._closed:
                self.dll.dxgi_destroy(h)
                return None
            self._handle = h
            self.mon_rect = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
        return h

    def _close_handle(self):
        with self._state_lock:
            h = self._handle
            self._handle = None
            while self._in_flight_encodes > 0:
                self._cond.wait(timeout=0.05)
        if h:
            try:
                self.dll.dxgi_destroy(h)
            except Exception:
                pass

    def _producer_loop(self):
        seq_out = ctypes.c_uint64(0)
        while True:
            with self._state_lock:
                if self._closed:
                    break
                # Idle sleep when no consumer is subscribed to this monitor -> 0% CPU!
                if self._active_waiters <= 0:
                    self._cond.wait(timeout=0.25)
                    continue
                h = self._handle

            if not h:
                h = self._open_handle()
                if not h:
                    time.sleep(0.1)
                    continue

            rc = self.dll.dxgi_poll_frame(h, 16, ctypes.byref(seq_out))
            if rc == APDX_OK:
                with self._state_lock:
                    self.latest_seq = int(seq_out.value)
                    self._cond.notify_all()
            elif rc == APDX_ERR_LOST:
                self._close_handle()
                with self._state_lock:
                    self._cond.notify_all()
                time.sleep(0.05)
            elif rc == APDX_ERR_FAILED:
                self._close_handle()
                time.sleep(0.2)
            # APDX_NO_CHANGE: AcquireNextFrame already waited 16ms inside kernel

        self._close_handle()

    def wait_and_encode_tile(
        self,
        tile_rect: tuple[int, int, int, int],
        last_seq: int,
        max_width: int = 1920,
        quality: int = 90,
        wait_timeout_sec: float = 0.025,
        force_encode: bool = False,
        enc_buf: Optional[ctypes.Array] = None,
    ) -> tuple[int, int, Optional[bytes]]:
        """
        Consumer API: waits up to wait_timeout_sec for latest_seq > last_seq, then GPU-crops & JPEG-encodes
        tile_rect (absolute desktop coords [x, y, w, h]) without blocking other tiles' AcquireNextFrame.
        Returns (status_code, new_seq, jpeg_bytes_or_None).
        """
        with self._state_lock:
            if self._closed:
                return APDX_ERR_LOST, last_seq, None
            self._active_waiters += 1
            self._cond.notify_all()
            try:
                if (self.latest_seq == 0) or (not force_encode and self.latest_seq <= last_seq):
                    self._cond.wait(timeout=max(0.001, wait_timeout_sec))
                h = self._handle
                cur_seq = self.latest_seq
                if self._closed:
                    return APDX_ERR_LOST, last_seq, None
                if h and cur_seq > 0 and (cur_seq > last_seq or force_encode):
                    self._in_flight_encodes += 1
                else:
                    h = None
            finally:
                self._active_waiters -= 1

        if not h:
            if cur_seq == 0:
                return APDX_NO_CHANGE, last_seq, None
            return APDX_NO_CHANGE, last_seq, None

        try:
            buf = enc_buf if enc_buf is not None else ctypes.create_string_buffer(2 * 1024 * 1024)
            out_sz = ctypes.c_int(0)
            tx, ty, tw, th = tile_rect

            rc = self.dll.dxgi_encode_tile_abs_jpeg(
                h,
                int(tx),
                int(ty),
                int(tw),
                int(th),
                int(max_width),
                int(quality),
                buf,
                len(buf),
                ctypes.byref(out_sz),
            )
            if rc == APDX_ERR_BUF_SMALL and out_sz.value > len(buf):
                buf = ctypes.create_string_buffer(out_sz.value + 256 * 1024)
                rc = self.dll.dxgi_encode_tile_abs_jpeg(
                    h,
                    int(tx),
                    int(ty),
                    int(tw),
                    int(th),
                    int(max_width),
                    int(quality),
                    buf,
                    len(buf),
                    ctypes.byref(out_sz),
                )
            if rc == APDX_OK and out_sz.value > 0:
                # Copy ONLY the actual encoded JPEG length (not the whole 2 MB ctypes buffer!)
                jpeg_bytes = ctypes.string_at(ctypes.addressof(buf), out_sz.value)
                return APDX_OK, cur_seq, jpeg_bytes
            return rc, cur_seq if rc == APDX_NO_CHANGE else last_seq, None
        finally:
            with self._state_lock:
                self._in_flight_encodes -= 1
                if self._in_flight_encodes == 0:
                    self._cond.notify_all()

    def close(self):
        with self._state_lock:
            self._closed = True
            self._cond.notify_all()
        if self._producer_thread.is_alive():
            self._producer_thread.join(timeout=1.5)
        self._close_handle()


class DxgiMonitorPool:
    """Manages one reusable DXGI Producer session per virtual/physical monitor."""

    def __init__(self):
        self._lock = threading.Lock()
        self._closed = False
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
            dll.dxgi_get_rect.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
            dll.dxgi_get_rect.restype = ctypes.c_int
            dll.dxgi_poll_frame.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint64)]
            dll.dxgi_poll_frame.restype = ctypes.c_int
            dll.dxgi_encode_tile_abs_jpeg.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_int),
            ]
            dll.dxgi_encode_tile_abs_jpeg.restype = ctypes.c_int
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
                ctypes.c_void_p,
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
            if self._closed:
                return None
            sess = self._sessions.get(key)
            if sess is None:
                # Session creation is instant (D3D11 init runs asynchronously inside producer thread!)
                sess = _DxgiMonitorSession(self._dll, monitor_name)
                self._sessions[key] = sess
            return sess

    def wait_and_encode_tile(
        self,
        monitor_name: str,
        tile_rect: tuple[int, int, int, int],
        last_seq: int,
        max_width: int = 1920,
        quality: int = 90,
        wait_timeout_sec: float = 0.025,
        force_encode: bool = False,
        enc_buf: Optional[ctypes.Array] = None,
    ) -> tuple[int, int, Optional[bytes]]:
        sess = self._get_session(monitor_name)
        if sess is None:
            return APDX_ERR_FAILED, last_seq, None
        return sess.wait_and_encode_tile(
            tile_rect=tile_rect,
            last_seq=last_seq,
            max_width=max_width,
            quality=quality,
            wait_timeout_sec=wait_timeout_sec,
            force_encode=force_encode,
            enc_buf=enc_buf,
        )

    def capture_tile_jpeg(
        self,
        monitor_name: str,
        tile_rect: tuple[int, int, int, int],
        max_width: int = 1920,
        quality: int = 90,
        timeout_ms: int = 16,
        force_encode: bool = False,
    ) -> tuple[int, Optional[bytes]]:
        """Backwards-compatible single-shot wrapper over wait_and_encode_tile."""
        rc, _seq, data = self.wait_and_encode_tile(
            monitor_name=monitor_name,
            tile_rect=tile_rect,
            last_seq=0,
            max_width=max_width,
            quality=quality,
            wait_timeout_sec=max(0.005, timeout_ms / 1000.0),
            force_encode=force_encode,
        )
        return rc, data

    def close_all(self):
        with self._lock:
            self._closed = True
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for s in sessions:
            s.close()
