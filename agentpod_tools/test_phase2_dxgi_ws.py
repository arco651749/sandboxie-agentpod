"""
Phase 2 Automated Verification Suite for AgentPod:
1. Native agentpod_dxgi.dll Producer-Consumer + Zero-Copy 1080p Q90 benchmark & 2-consumer concurrency + close_all() UAF test
2. _PodInputWorker Per-Pod FIFO + latest-only mouse_move coalescing
3. Live WebSocket pod_closed event push on DELETE /pods/<id> + clean server stop
4. DisplayPool in-place TileSlot refresh + on_slot_moved callback + Pod._to_screen_coords clamping
5. Frontend annotator.js vector stack + plugin.json / SKILL.md 22-tool sync static audit
"""
import asyncio
import ctypes
import json
import re
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import websockets

from http.server import ThreadingHTTPServer
from agentpod.auth import generate_and_save_token
from agentpod.display_pool import DisplayPool, TileSlot, list_active_displays
from agentpod.dxgi_capture import APDX_NO_CHANGE, APDX_OK, DxgiMonitorPool
from agentpod.manager import PodManager
from agentpod.pod import AgentPod
from agentpod.server import make_handler
from agentpod.ws_stream import WebSocketStreamServer, _PodInputWorker


def test_1_dxgi_producer_consumer():
    print("[1/5] Testing native agentpod_dxgi.dll Producer-Consumer & 1080p Q90 benchmark...")
    pool = DxgiMonitorPool()
    assert pool.available, "agentpod_dxgi.dll failed to load!"

    # Pick first available monitor from list_active_displays (prefer virtual or fallback to primary)
    mons = list_active_displays()
    assert mons, "No monitors detected!"
    target = next((m for m in mons if not m["primary"]), mons[0])
    tile_w = min(1920, target["w"])
    tile_h = min(1080, target["h"])
    tile_rect = (target["x"], target["y"], tile_w, tile_h)
    dev_name = target["name"]
    print(f"  Target monitor: {dev_name} ({target['w']}x{target['h']}) tile={tile_w}x{tile_h}")

    # Warm up producer + first force_encode frame
    enc_buf = (ctypes.c_ubyte * (2 * 1024 * 1024))()
    first_data = None
    first_seq = 0
    for _ in range(30):
        rc, seq, data = pool.wait_and_encode_tile(
            dev_name,
            tile_rect,
            last_seq=0,
            max_width=1920,
            quality=90,
            wait_timeout_sec=0.1,
            force_encode=True,
            enc_buf=enc_buf,
        )
        if rc == APDX_OK and data:
            first_data = data
            first_seq = seq
            break
        time.sleep(0.05)

    assert first_data is not None and len(first_data) > 500, f"DXGI failed to capture initial frame on {dev_name}"
    assert first_data[:2] == b"\xff\xd8" and first_data[-2:] == b"\xff\xd9", "Invalid JPEG SOI/EOI markers"

    # Benchmark 20 unscaled zero-copy encodes
    latencies = []
    sizes = []
    for _ in range(20):
        t0 = time.perf_counter()
        rc, seq, data = pool.wait_and_encode_tile(
            dev_name,
            tile_rect,
            last_seq=first_seq,
            max_width=1920,
            quality=90,
            wait_timeout_sec=0.005,
            force_encode=True,
            enc_buf=enc_buf,
        )
        dt_ms = (time.perf_counter() - t0) * 1000.0
        assert rc == APDX_OK and data and data[:2] == b"\xff\xd8", f"Encode failed rc={rc}"
        latencies.append(dt_ms)
        sizes.append(len(data))

    avg_ms = sum(latencies) / len(latencies)
    min_ms = min(latencies)
    max_ms = max(latencies)
    avg_kb = (sum(sizes) / len(sizes)) / 1024.0
    print(f"  OK: {tile_w}x{tile_h} Q90 encode -> avg={avg_ms:.2f}ms (min={min_ms:.2f}ms, max={max_ms:.2f}ms), avg_size={avg_kb:.1f} KB")

    # Concurrent 2-consumer test + concurrent close_all() UAF stress test
    errors = []
    counts = [0, 0]

    def consumer(idx: int):
        local_buf = (ctypes.c_ubyte * (2 * 1024 * 1024))()
        last_s = 0
        try:
            for _ in range(15):
                rc, s, data = pool.wait_and_encode_tile(
                    dev_name,
                    tile_rect,
                    last_seq=last_s,
                    max_width=1920,
                    quality=90,
                    wait_timeout_sec=0.02,
                    force_encode=True,
                    enc_buf=local_buf,
                )
                if rc == APDX_OK and data:
                    assert data[:2] == b"\xff\xd8"
                    counts[idx] += 1
                    last_s = s
                elif rc not in (APDX_NO_CHANGE, APDX_OK):
                    # Closed mid-loop is expected during close_all()
                    break
        except Exception as e:
            errors.append(e)

    t1 = threading.Thread(target=consumer, args=(0,))
    t2 = threading.Thread(target=consumer, args=(1,))
    t1.start()
    t2.start()
    time.sleep(0.08)
    # Trigger close_all() while both consumers are mid-encode to verify zero UAF/crash
    pool.close_all()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)
    assert not errors, f"Concurrent consumer errors: {errors}"
    assert counts[0] > 0 and counts[1] > 0, f"Expected both consumers to receive frames, got {counts}"
    print(f"  OK: Dual concurrent consumers succeeded (frames={counts}) + concurrent close_all() had 0 crashes")


def test_2_pod_input_worker():
    print("[2/5] Testing _PodInputWorker Per-Pod FIFO & mouse_move coalescing...")
    worker = _PodInputWorker("test_coalesce_pod")
    events = []

    # Block the worker briefly on the first event so the next 50 moves pile up in queue
    gate = threading.Event()
    worker.submit("click", lambda: (gate.wait(timeout=1.0), events.append(("start", 0))))
    time.sleep(0.02)

    for i in range(1, 51):
        val = i
        worker.submit("mouse_move", lambda v=val: events.append(("move", v)))
    worker.submit("click", lambda: events.append(("final_click", 999)))

    gate.set()
    time.sleep(0.15)
    worker.close()

    moves = [v for k, v in events if k == "move"]
    assert len(moves) == 1 and moves[0] == 50, f"Expected 50 moves coalesced to [50], got {moves}"
    assert events[-1] == ("final_click", 999), f"Expected final_click last, got {events}"
    print(f"  OK: 50 queued mouse_move events coalesced into 1 latest event (x=50) while preserving click order")


def test_3_ws_pod_closed_and_clean_stop():
    print("[3/5] Testing WebSocket pod_closed notification on DELETE /pods/<id> & clean shutdown...")
    HTTP_PORT = 48398
    WS_PORT = 48399
    token = generate_and_save_token(HTTP_PORT)
    manager = PodManager(min_tile_w=1280, min_tile_h=720, auto_mount_monitors=0)
    ws_srv = WebSocketStreamServer(manager, host="127.0.0.1", port=WS_PORT, auth_token=token)
    ws_srv.start()
    httpd = ThreadingHTTPServer(
        ("127.0.0.1", HTTP_PORT),
        make_handler(manager, ws_port=WS_PORT, dxgi_available=ws_srv.dxgi.available, auth_token=token),
    )
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    time.sleep(0.4)
    base = f"http://127.0.0.1:{HTTP_PORT}"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    try:
        # Wait for health
        for _ in range(30):
            try:
                with urllib.request.urlopen(f"{base}/health", timeout=1) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.1)

        # Create a test pod
        req = urllib.request.Request(
            f"{base}/pods",
            data=json.dumps({"pod_id": "p2_ws_pod", "box": "AgentPod_8"}).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            assert r.status == 201, f"Expected 201, got {r.status}"

        got_pod_closed = []
        got_binary_frames = [0]

        async def _ws_watch():
            uri = f"ws://127.0.0.1:{WS_PORT}/?token={token}"
            async with websockets.connect(uri, origin=f"http://127.0.0.1:{HTTP_PORT}") as ws:
                await ws.send(json.dumps({"action": "subscribe", "pod_id": "p2_ws_pod", "fps": 30}))
                # Wait briefly for stream loop to start, then delete pod via HTTP in background thread
                def _delete_pod():
                    time.sleep(0.35)
                    dreq = urllib.request.Request(
                        f"{base}/pods/p2_ws_pod",
                        headers={"Authorization": f"Bearer {token}"},
                        method="DELETE",
                    )
                    with urllib.request.urlopen(dreq, timeout=15) as dr:
                        assert dr.status == 200

                dt = threading.Thread(target=_delete_pod)
                dt.start()

                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    try:
                        msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
                    except (asyncio.TimeoutError, websockets.ConnectionClosed):
                        break
                    if isinstance(msg, bytes):
                        if msg[:2] == b"\xff\xd8":
                            got_binary_frames[0] += 1
                    elif isinstance(msg, str):
                        data = json.loads(msg)
                        if data.get("event") == "pod_closed":
                            got_pod_closed.append(data)
                            break
                dt.join(timeout=5.0)

        asyncio.run(_ws_watch())
        assert got_binary_frames[0] >= 1, f"Expected >= 1 binary JPEG frame before delete, got {got_binary_frames[0]}"
        assert got_pod_closed and got_pod_closed[0].get("pod_id") == "p2_ws_pod", (
            f"Expected pod_closed event for p2_ws_pod, got {got_pod_closed}"
        )
        print(f"  OK: WebSocket received {got_binary_frames[0]} JPEG frame(s) & {got_pod_closed[0]} upon DELETE /pods/p2_ws_pod")
    finally:
        httpd.shutdown()
        httpd.server_close()
        ws_srv.stop()
        manager.destroy_all()
        time.sleep(0.2)
        alive_ap_threads = [t.name for t in threading.enumerate() if t.name.startswith("ap_in_p2_ws_pod")]
        assert not alive_ap_threads, f"Leaked worker threads after stop(): {alive_ap_threads}"
        print("  OK: Server & WebSocketStreamServer stopped cleanly with 0 leaked pod input worker threads")


def test_4_display_pool_and_coord_clamping():
    print("[4/5] Testing DisplayPool in-place TileSlot update & Pod._to_screen_coords clamping...")
    # Unit test Pod._to_screen_coords without needing a live Sandboxie box
    dummy = AgentPod.__new__(AgentPod)

    dummy.slot = TileSlot(slot_id="mock_0", monitor_name=r"\\.\DISPLAY6", x=3200, y=-1000, w=1920, h=1080)

    # Center
    assert dummy._to_screen_coords(0.5, 0.5) == (3200 + 960, -1000 + 540)
    # Out-of-bounds drag slight overshoot must clamp strictly inside [x, x+w-1] and [y, y+h-1]
    assert dummy._to_screen_coords(-0.08, 1.08) == (3200, -1000 + 1079)
    assert dummy._to_screen_coords(1.15, -0.15) == (3200 + 1919, -1000)
    # Pixel coordinates clamp
    assert dummy._to_screen_coords(9999, 9999) == (3200 + 1919, -1000 + 1079)
    assert dummy._to_screen_coords(100, 200) == (3300, -800)

    # Test DisplayPool in-place TileSlot update & callback
    moved_events = []
    dp = DisplayPool(on_slot_moved=lambda pod_id, sl: moved_events.append((pod_id, id(sl), sl.x, sl.y)))
    if dp.slots:
        s0 = dp.slots[0]
        orig_id = id(s0)
        s0.assigned_pod = "mock_pod_1"
        # Simulate that s0 had stale coordinates before refresh()
        s0.x += 123
        dp.refresh()
        assert id(dp.slots[0]) == orig_id, "DisplayPool.refresh() replaced TileSlot object instead of updating in-place!"
        assert any(ev[0] == "mock_pod_1" and ev[1] == orig_id for ev in moved_events), (
            f"on_slot_moved callback was not invoked on coordinate shift: {moved_events}"
        )
        print(f"  OK: TileSlot updated in-place (id preserved), on_slot_moved fired ({moved_events})")
    else:
        print("  OK: DisplayPool has 0 virtual slots currently; coordinate clamping passed")


def test_5_frontend_and_docs_static():
    print("[5/5] Verifying annotator.js vector stack & 22-tool plugin.json / SKILL.md sync...")
    annot_js = (ROOT / "agentpod_plugin" / "sidecars" / "panel" / "annotator.js").read_text(encoding="utf-8")
    assert "getImageData" not in annot_js, "annotator.js still uses raster getImageData!"
    assert "putImageData" not in annot_js, "annotator.js still uses raster putImageData!"
    assert "annotCanvas.width = 0" in annot_js and "annotCanvas.height = 0" in annot_js, (
        "annotator.js does not release backing store on exit()"
    )
    assert "/api/save-annotated-image" in annot_js, "annotator.js does not use /api/save-annotated-image for Ask AI!"

    plugin_json = json.loads((ROOT / "agentpod_plugin" / "plugin.json").read_text(encoding="utf-8"))
    skill_md = (ROOT / "agentpod_plugin" / "skills" / "agentpod" / "SKILL.md").read_text(encoding="utf-8")

    # Verify MCP server lists 23 tools and SKILL.md documents all of them
    mcp_src = (ROOT / "agentpod" / "mcp_server.py").read_text(encoding="utf-8")
    mcp_tools = set(re.findall(r'"name":\s*"(pod_[a-z0-9_]+)"', mcp_src))
    assert len(mcp_tools) == 23, f"Expected 23 MCP tools in mcp_server.py, found {len(mcp_tools)}: {sorted(mcp_tools)}"
    missing_in_skill = [t for t in sorted(mcp_tools) if t not in skill_md]
    assert not missing_in_skill, f"Tools missing from SKILL.md: {missing_in_skill}"
    assert "23" in plugin_json.get("description", ""), "plugin.json description does not reflect 23 tools"
    print(f"  OK: annotator.js uses pure vector undo (0 getImageData), all {len(mcp_tools)} MCP tools synced in SKILL.md & plugin.json")


if __name__ == "__main__":
    test_1_dxgi_producer_consumer()
    test_2_pod_input_worker()
    test_3_ws_pod_closed_and_clean_stop()
    test_4_display_pool_and_coord_clamping()
    test_5_frontend_and_docs_static()
    print("\nALL PHASE 2 VERIFICATION TESTS PASSED!")
