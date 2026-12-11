"""
AgentPod High-Speed Binary WebSocket Streaming & Ultra-Low-Latency Input Server (Phase 2).
- Downstream: Per-Monitor DXGI Producer fan-out -> raw binary JPEG frames up to 60 FPS with
  per-client last_seq tracking (zero 4K multi-tile frame stealing!) and slow-client backpressure drop.
- Upstream: Per-Pod FIFO Input Workers with latest-only mouse_move coalescing so busy Pod A
  never blocks Pod B and rapid 120Hz mouse moves never pile up lag.
- Security: Mandatory Host, Origin, and Bearer/query token validation on WebSocket upgrade.
"""
from __future__ import annotations

import asyncio
from collections import deque
import ctypes
from http import HTTPStatus
import json
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

import websockets

from .auth import is_allowed_ws_origin, is_valid_localhost_host, verify_token
from .dxgi_capture import APDX_NO_CHANGE, APDX_OK, DxgiMonitorPool
from .manager import PodManager

MAX_WS_WRITE_BUFFER = 2 * 1024 * 1024  # Drop frame if slow client has >2 MB queued (~5x 1080p frames)


class _PodInputWorker:
    """
    Dedicated per-Pod FIFO input executor with latest-only coalescing for mouse_move events.
    Guarantees strict down -> move -> up ordering without cross-Pod head-of-line blocking.
    """

    def __init__(self, pod_id: str):
        self.pod_id = pod_id
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._queue: deque[tuple[str, Callable]] = deque()
        self._closed = False
        self._thread = threading.Thread(
            target=self._run,
            name=f"ap_in_{pod_id[:16]}",
            daemon=True,
        )
        self._thread.start()

    def submit(self, kind: str, fn: Callable):
        with self._lock:
            if self._closed:
                return
            if kind == "mouse_move":
                # Coalesce consecutive mouse_move events to only the latest pointer coordinates
                if self._queue and self._queue[-1][0] == "mouse_move":
                    self._queue[-1] = (kind, fn)
                    return
            # Hard cap queue size to prevent unbounded memory growth if a target app hangs
            if len(self._queue) >= 128:
                # Drop oldest mouse_move if present
                for idx, (k, _) in enumerate(self._queue):
                    if k == "mouse_move":
                        del self._queue[idx]
                        break
            self._queue.append((kind, fn))
            self._cond.notify()

    def _run(self):
        while True:
            with self._lock:
                while not self._queue and not self._closed:
                    self._cond.wait(timeout=0.5)
                if self._closed and not self._queue:
                    break
                if not self._queue:
                    continue
                _kind, fn = self._queue.popleft()
            try:
                fn()
            except Exception:
                pass

    def close(self):
        with self._lock:
            self._closed = True
            self._queue.clear()
            self._cond.notify_all()
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)


class WebSocketStreamServer:
    def __init__(self, manager: PodManager, host: str = "127.0.0.1", port: int = 48381, auth_token: str = ""):
        self.manager = manager
        self.host = host
        self.port = port
        self.auth_token = auth_token
        self.dxgi = DxgiMonitorPool()
        self._capture_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="ap_dxgi_enc")
        self._query_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ap_ws_query")
        self._pod_workers_lock = threading.Lock()
        self._pod_workers: dict[str, _PodInputWorker] = {}
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event: Optional[asyncio.Event] = None

    def _get_pod_worker(self, pod_id: str) -> _PodInputWorker:
        with self._pod_workers_lock:
            w = self._pod_workers.get(pod_id)
            if w is None:
                w = _PodInputWorker(pod_id)
                self._pod_workers[pod_id] = w
            return w

    def _drop_pod_worker(self, pod_id: str):
        with self._pod_workers_lock:
            w = self._pod_workers.pop(pod_id, None)
        if w:
            w.close()

    def start(self):
        self._thread = threading.Thread(target=self._run_thread, name="AgentPodWS", daemon=True)
        self._thread.start()

    def stop(self):
        if self._loop and self._stop_event:
            try:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.5)
        self._capture_pool.shutdown(wait=True)
        self._query_pool.shutdown(wait=True)
        with self._pod_workers_lock:
            workers = list(self._pod_workers.values())
            self._pod_workers.clear()
        for w in workers:
            w.close()
        self.dxgi.close_all()

    def _run_thread(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._stop_event = asyncio.Event()
        try:
            self._loop.run_until_complete(self._serve())
        except Exception as e:
            print(f"[AgentPod WS] Server stopped with error: {e}")

    def _process_request(self, connection, request):
        # 1. Prevent DNS Rebinding via Host header
        host_hdr = request.headers.get("Host")
        if not is_valid_localhost_host(host_hdr):
            print(f"[AgentPod WS] Rejected Host={host_hdr!r}")
            return connection.respond(HTTPStatus.FORBIDDEN, "Forbidden Host\n")

        origin_hdr = request.headers.get("Origin")

        # 2. Verify high-entropy 256-bit local Bearer token (Authorization header or ?token= query param).
        #    When token auth is enabled, proving possession of the local user-ACL secret defeats CSWSH
        #    even when IDE WebViews (such as Antigravity Sidecar) use custom/internal Origin schemes.
        if self.auth_token:
            candidate = None
            auth_hdr = request.headers.get("Authorization", "")
            if auth_hdr.startswith("Bearer "):
                candidate = auth_hdr[7:].strip()
            if not candidate:
                parsed = urllib.parse.urlparse(request.path)
                qs = urllib.parse.parse_qs(parsed.query)
                candidate = qs.get("token", [None])[0]
            if not verify_token(candidate, self.auth_token):
                print(f"[AgentPod WS] Rejected Unauthorized Origin={origin_hdr!r}")
                return connection.respond(HTTPStatus.UNAUTHORIZED, "Unauthorized\n")
            return None

        # 3. Unauthenticated dev mode fallback: strictly enforce Origin allowlist
        if not is_allowed_ws_origin(origin_hdr):
            print(f"[AgentPod WS] Rejected Origin={origin_hdr!r} Host={host_hdr!r}")
            return connection.respond(HTTPStatus.FORBIDDEN, "Forbidden Origin\n")
        return None

    async def _serve(self):
        async with websockets.serve(
            self._handle_client,
            self.host,
            self.port,
            process_request=self._process_request,
            max_size=4 * 1024 * 1024,
            ping_interval=20,
            ping_timeout=20,
        ):
            backend = "DXGI GPU Producer" if self.dxgi.available else "GDI fallback"
            print(f"[AgentPod] WebSocket 60FPS stream listening on ws://{self.host}:{self.port} ({backend})")
            assert self._stop_event is not None
            await self._stop_event.wait()

    async def _handle_client(self, ws):
        state = {
            "pod_id": None,
            "fps": 60,
            "max_width": 1920,
            "quality": 90,
            "force_next": True,
            "paused": False,
            "last_seq": 0,
            "enc_buf": ctypes.create_string_buffer(2 * 1024 * 1024),
        }
        stream_task = asyncio.create_task(self._stream_loop(ws, state))
        try:
            async for raw in ws:
                if not isinstance(raw, str):
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if isinstance(msg, dict):
                    await self._dispatch_message(ws, state, msg)
        except websockets.ConnectionClosed:
            pass
        finally:
            stream_task.cancel()
            try:
                await stream_task
            except asyncio.CancelledError:
                pass

    async def _dispatch_message(self, ws, state: dict, msg: dict):
        action = msg.get("action", "")

        if action == "subscribe":
            pod_id = msg.get("pod_id") or None
            state["pod_id"] = pod_id
            state["fps"] = max(1, min(60, int(msg.get("fps", 60))))
            state["max_width"] = max(320, min(1920, int(msg.get("max_width", 1920))))
            state["quality"] = max(30, min(95, int(msg.get("quality", 90))))
            state["paused"] = False
            state["force_next"] = True
            state["last_seq"] = 0
            await ws.send(json.dumps({
                "event": "subscribed",
                "pod_id": pod_id,
                "fps": state["fps"],
                "backend": "dxgi" if self.dxgi.available else "gdi",
            }))
            return

        if action in ("unsubscribe", "pause"):
            state["paused"] = True
            return

        if action == "resume":
            state["paused"] = False
            state["force_next"] = True
            return

        if action == "list_pods":
            loop = asyncio.get_running_loop()
            pods = await loop.run_in_executor(self._query_pool, self.manager.list_pods)
            await ws.send(json.dumps({"event": "pods", "data": pods}, ensure_ascii=False))
            return

        # Ultra-low-latency Per-Pod FIFO input dispatch
        pod_id = msg.get("pod_id") or state.get("pod_id")
        if not pod_id:
            return
        try:
            pod = self.manager.get_pod(pod_id)
        except KeyError:
            self._drop_pod_worker(pod_id)
            return

        src = msg.get("source", "human")
        loop = asyncio.get_running_loop()
        worker = self._get_pod_worker(pod_id)

        def _exec_input():
            try:
                res = None
                if action == "mouse_move":
                    pod.move(
                        float(msg["u"]),
                        float(msg["v"]),
                        modifiers=msg.get("modifiers"),
                        source=src,
                    )
                elif action == "mouse_down":
                    res = pod.mouse_down(
                        float(msg["u"]),
                        float(msg["v"]),
                        button=msg.get("button", "left"),
                        modifiers=msg.get("modifiers"),
                        source=src,
                    )
                elif action == "mouse_up":
                    pod.mouse_up(
                        float(msg["u"]),
                        float(msg["v"]),
                        button=msg.get("button", "left"),
                        modifiers=msg.get("modifiers"),
                        source=src,
                    )
                elif action == "click":
                    res = pod.click(
                        float(msg["u"]),
                        float(msg["v"]),
                        button=msg.get("button", "left"),
                        double=bool(msg.get("double", False)),
                        modifiers=msg.get("modifiers"),
                        source=src,
                    )
                elif action == "wheel":
                    pod.wheel(
                        float(msg.get("u", 0.5)),
                        float(msg.get("v", 0.5)),
                        delta=int(msg.get("delta", -120)),
                        modifiers=msg.get("modifiers"),
                        source=src,
                    )
                elif action == "modifiers":
                    pod.set_modifiers(
                        shift=msg.get("shift"),
                        ctrl=msg.get("ctrl"),
                        alt=msg.get("alt"),
                        source=src,
                    )
                elif action == "hotkey":
                    pod.hotkey(str(msg["combo"]), source=src)
                elif action == "type":
                    pod.type_text(str(msg["text"]), interval=0.0, source=src)
                elif action == "paste":
                    pod.paste_text(str(msg["text"]), source=src)
                elif action == "human_lock":
                    res = pod.set_human_lock(bool(msg.get("locked", False)))
                elif action == "menu_command":
                    res = pod.invoke_menu_command(
                        hwnd=msg["hwnd"],
                        command_id=int(msg["command_id"]),
                        source=src,
                    )

                if action == "human_lock" and res:
                    asyncio.run_coroutine_threadsafe(
                        ws.send(json.dumps({"event": "human_lock", "data": res})),
                        loop,
                    )
                elif isinstance(res, dict) and res.get("native_menu") and res["native_menu"].get("items"):
                    asyncio.run_coroutine_threadsafe(
                        ws.send(json.dumps({
                            "event": "native_menu",
                            "pod_id": pod_id,
                            "data": res["native_menu"],
                        }, ensure_ascii=False)),
                        loop,
                    )
            except Exception as e:
                asyncio.run_coroutine_threadsafe(
                    ws.send(json.dumps({"event": "error", "action": action, "error": str(e)})),
                    loop,
                )

        worker.submit(action, _exec_input)

    def _capture_one_frame(
        self,
        pod_id: str,
        last_seq: int,
        max_width: int,
        quality: int,
        wait_sec: float,
        force_initial: bool,
        enc_buf: ctypes.Array,
    ) -> tuple[str, int, Optional[bytes]]:
        """Returns (status: 'ok'|'none'|'closed', new_seq, jpeg_bytes)."""
        try:
            pod = self.manager.get_pod(pod_id)
        except KeyError:
            self._drop_pod_worker(pod_id)
            return "closed", last_seq, None

        slot = pod.slot
        if self.dxgi.available and slot.monitor_name:
            rc, new_seq, data = self.dxgi.wait_and_encode_tile(
                monitor_name=slot.monitor_name,
                tile_rect=slot.rect(),
                last_seq=last_seq,
                max_width=max_width,
                quality=quality,
                wait_timeout_sec=wait_sec,
                force_encode=force_initial,
                enc_buf=enc_buf,
            )
            if rc == APDX_OK and data:
                return "ok", new_seq, data
            if rc == APDX_NO_CHANGE:
                if force_initial:
                    # Static monitor hasn't painted yet: send 1 immediate GDI JPEG directly (no Base64 roundtrip)
                    raw = pod.screenshot_bytes(max_width=max_width, fmt="JPEG", quality=quality)
                    if raw:
                        return "ok", new_seq, raw
                return "none", new_seq, None

        # Fallback to fast lock-free SRCCOPY GDI capture (respects quality, zero Base64 overhead)
        raw = pod.screenshot_bytes(max_width=max_width, fmt="JPEG", quality=quality)
        if raw:
            return "ok", last_seq, raw
        return "none", last_seq, None

    async def _stream_loop(self, ws, state: dict):
        loop = asyncio.get_running_loop()
        while True:
            pod_id = state["pod_id"]
            if not pod_id or state["paused"]:
                await asyncio.sleep(0.05)
                continue

            # Backpressure protection: skip encoding if client TCP write buffer is backed up
            transport = getattr(ws, "transport", None)
            if transport is not None and transport.get_write_buffer_size() > MAX_WS_WRITE_BUFFER:
                await asyncio.sleep(0.03)
                continue

            fps = state["fps"]
            frame_budget = 1.0 / max(1, fps)
            t0 = time.perf_counter()
            force_initial = bool(state["force_next"])
            wait_sec = 0.005 if force_initial else min(0.03, max(0.008, frame_budget))

            status, new_seq, jpeg_bytes = await loop.run_in_executor(
                self._capture_pool,
                self._capture_one_frame,
                pod_id,
                state["last_seq"],
                state["max_width"],
                state["quality"],
                wait_sec,
                force_initial,
                state["enc_buf"],
            )

            if status == "closed":
                state["pod_id"] = None
                state["last_seq"] = 0
                try:
                    await ws.send(json.dumps({"event": "pod_closed", "pod_id": pod_id}))
                except Exception:
                    break
                continue

            state["last_seq"] = new_seq
            if jpeg_bytes:
                state["force_next"] = False
                await ws.send(jpeg_bytes)

            elapsed = time.perf_counter() - t0
            sleep_sec = frame_budget - elapsed
            if sleep_sec > 0.001:
                await asyncio.sleep(sleep_sec)
            elif not jpeg_bytes:
                await asyncio.sleep(0.004)
