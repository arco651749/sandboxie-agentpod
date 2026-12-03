"""
AgentPod High-Speed Binary WebSocket Streaming & Ultra-Low-Latency Input Server.
Runs alongside the HTTP Daemon (default ws://127.0.0.1:48381):
  - Downstream: Raw binary JPEG frames driven by DXGI Desktop Duplication (up to 60 FPS, 0% CPU when idle).
  - Upstream: Instant JSON human mouse/keyboard/wheel/paste/lock events with zero HTTP overhead.
"""
from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import websockets

from .dxgi_capture import APDX_NO_CHANGE, APDX_OK, DxgiMonitorPool
from .manager import PodManager


class WebSocketStreamServer:
    def __init__(self, manager: PodManager, host: str = "127.0.0.1", port: int = 48381):
        self.manager = manager
        self.host = host
        self.port = port
        self.dxgi = DxgiMonitorPool()
        self._capture_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ap_dxgi")
        # Single-worker FIFO executor guarantees strict ordering for rapid down->move->up & key combos
        self._input_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ap_input")
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event: Optional[asyncio.Event] = None

    def start(self):
        self._thread = threading.Thread(target=self._run_thread, name="AgentPodWS", daemon=True)
        self._thread.start()

    def stop(self):
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)
        self.dxgi.close_all()
        self._capture_pool.shutdown(wait=False)
        self._input_pool.shutdown(wait=False)

    def _run_thread(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._stop_event = asyncio.Event()
        try:
            self._loop.run_until_complete(self._serve())
        except Exception as e:
            print(f"[AgentPod WS] Server stopped with error: {e}")

    async def _serve(self):
        async with websockets.serve(
            self._handle_client,
            self.host,
            self.port,
            max_size=4 * 1024 * 1024,
            ping_interval=20,
            ping_timeout=20,
        ):
            backend = "DXGI GPU" if self.dxgi.available else "GDI fallback"
            print(f"[AgentPod] WebSocket 60FPS stream listening on ws://{self.host}:{self.port} ({backend})")
            assert self._stop_event is not None
            await self._stop_event.wait()

    async def _handle_client(self, ws):
        state = {
            "pod_id": None,
            "fps": 60,
            "max_width": 1280,
            "quality": 75,
            "force_next": True,
            "paused": False,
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
            state["max_width"] = max(320, min(1920, int(msg.get("max_width", 1280))))
            state["quality"] = max(30, min(95, int(msg.get("quality", 75))))
            state["paused"] = False
            state["force_next"] = True
            await ws.send(json.dumps({
                "event": "subscribed",
                "pod_id": pod_id,
                "fps": state["fps"],
                "backend": "dxgi" if self.dxgi.available else "gdi",
            }))
            return

        if action == "unsubscribe" or action == "pause":
            state["paused"] = True
            return

        if action == "resume":
            state["paused"] = False
            state["force_next"] = True
            return

        if action == "list_pods":
            loop = asyncio.get_running_loop()
            pods = await loop.run_in_executor(self._input_pool, self.manager.list_pods)
            await ws.send(json.dumps({"event": "pods", "data": pods}, ensure_ascii=False))
            return

        # Ultra-low-latency direct human input actions (fire-and-forget or ack on error)
        pod_id = msg.get("pod_id") or state.get("pod_id")
        if not pod_id:
            return
        try:
            pod = self.manager.get_pod(pod_id)
        except KeyError:
            return

        src = msg.get("source", "human")
        loop = asyncio.get_running_loop()

        def _exec_input():
            if action == "mouse_move":
                pod.move(float(msg["u"]), float(msg["v"]), source=src)
            elif action == "mouse_down":
                pod.mouse_down(float(msg["u"]), float(msg["v"]), button=msg.get("button", "left"), source=src)
            elif action == "mouse_up":
                pod.mouse_up(float(msg["u"]), float(msg["v"]), button=msg.get("button", "left"), source=src)
            elif action == "click":
                pod.click(
                    float(msg["u"]),
                    float(msg["v"]),
                    button=msg.get("button", "left"),
                    double=bool(msg.get("double", False)),
                    source=src,
                )
            elif action == "wheel":
                pod.wheel(
                    float(msg.get("u", 0.5)),
                    float(msg.get("v", 0.5)),
                    delta=int(msg.get("delta", -120)),
                    source=src,
                )
            elif action == "hotkey":
                pod.hotkey(str(msg["combo"]), source=src)
            elif action == "type":
                pod.type_text(str(msg["text"]), interval=0.0, source=src)
            elif action == "paste":
                pod.paste_text(str(msg["text"]), source=src)
            elif action == "human_lock":
                return pod.set_human_lock(bool(msg.get("locked", False)))
            return None

        try:
            res = await loop.run_in_executor(self._input_pool, _exec_input)
            if action == "human_lock" and res:
                await ws.send(json.dumps({"event": "human_lock", "data": res}))
        except Exception as e:
            try:
                await ws.send(json.dumps({"event": "error", "action": action, "error": str(e)}))
            except Exception:
                pass

    def _capture_one_frame(self, pod_id: str, max_width: int, quality: int, timeout_ms: int, force_initial: bool) -> Optional[bytes]:
        try:
            pod = self.manager.get_pod(pod_id)
        except KeyError:
            return None

        slot = pod.slot
        if self.dxgi.available and slot.monitor_name:
            rc, data = self.dxgi.capture_tile_jpeg(
                monitor_name=slot.monitor_name,
                tile_rect=slot.rect(),
                max_width=max_width,
                quality=quality,
                timeout_ms=timeout_ms,
                force_encode=force_initial,
            )
            if rc == APDX_OK and data:
                return data
            if rc == APDX_NO_CHANGE:
                if force_initial:
                    # DXGI hasn't seen a first repaint yet on a static virtual monitor:
                    # send 1 immediate GDI snapshot so user never waits on a black canvas!
                    res = pod.screenshot(max_width=max_width, as_base64=True, fmt="JPEG")
                    if res.get("ok") and res.get("base64"):
                        return base64.b64decode(res["base64"])
                return None

        # Fallback to fast lock-free SRCCOPY GDI capture
        res = pod.screenshot(max_width=max_width, as_base64=True, fmt="JPEG")
        if res.get("ok") and res.get("base64"):
            return base64.b64decode(res["base64"])
        return None

    async def _stream_loop(self, ws, state: dict):
        loop = asyncio.get_running_loop()
        while True:
            pod_id = state["pod_id"]
            if not pod_id or state["paused"]:
                await asyncio.sleep(0.05)
                continue

            fps = state["fps"]
            frame_budget = 1.0 / max(1, fps)
            t0 = time.perf_counter()
            force_initial = bool(state["force_next"])
            # Wait up to frame budget inside DXGI AcquireNextFrame (event-driven, 0% CPU when static!)
            timeout_ms = 5 if force_initial else min(25, max(4, int(frame_budget * 1000)))

            jpeg_bytes = await loop.run_in_executor(
                self._capture_pool,
                self._capture_one_frame,
                pod_id,
                state["max_width"],
                state["quality"],
                timeout_ms,
                force_initial,
            )

            if jpeg_bytes:
                state["force_next"] = False
                await ws.send(jpeg_bytes)

            elapsed = time.perf_counter() - t0
            sleep_sec = frame_budget - elapsed
            if sleep_sec > 0.001:
                await asyncio.sleep(sleep_sec)
            elif not jpeg_bytes:
                await asyncio.sleep(0.004)
