"""
Phase 1 Automated Security & Crash-Hardening Verification Suite for AgentPod.
Tests:
  1. Bearer token authentication (HTTP 401 on missing/invalid token, 200 on valid token)
  2. DNS Rebinding protection (403 on non-localhost Host) & zero wildcard CORS
  3. Simple POST CSRF protection (400 on text/plain Content-Type)
  4. WebSocket CSWSH protection (401 on missing token, 403 on evil Origin, OK on valid token)
  5. Zero dynamic innerHTML in Dashboard HTML & Sidecar app.js
  6. NTFS Directory Junction escape blocked in export_file() + arbitrary host_dest blocked
  7. Start.exe option injection, profile_name traversal, host_profile escape, browser URL flag injection
  8. Concurrent Pod.close() vs active Pod operations (0 native Access Violation crashes)
  9. MCP server stdio handshake (22 tools) + authenticated error propagation (isError=True)
"""
import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import websockets

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from agentpod.auth import generate_and_save_token
from agentpod.manager import PodManager
from agentpod.server import DASHBOARD_HTML, make_handler
from agentpod.ws_stream import WebSocketStreamServer

TEST_HTTP_PORT = 48396
TEST_WS_PORT = 48397


def http_raw(url: str, method: str = "GET", headers: dict | None = None, body: bytes | None = None):
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", errors="replace")


def test_xss_free_sources():
    print("[1/6] Checking Dashboard HTML & Sidecar app.js for dynamic innerHTML...")
    assert ".innerHTML" not in DASHBOARD_HTML, "DASHBOARD_HTML still contains .innerHTML!"
    app_js = (REPO_ROOT / "agentpod_plugin" / "sidecars" / "panel" / "app.js").read_text(encoding="utf-8")
    assert ".innerHTML" not in app_js, "Sidecar app.js still contains .innerHTML!"
    print("  OK: Zero .innerHTML found in Dashboard HTML and Sidecar app.js")


def test_http_ws_security_and_hardening():
    print("[2/6] Starting hardened test Daemon (HTTP 48396 + WS 48397)...")
    token = generate_and_save_token(TEST_HTTP_PORT)
    manager = PodManager(min_tile_w=1280, min_tile_h=720, auto_mount_monitors=0)
    ws_srv = WebSocketStreamServer(manager, host="127.0.0.1", port=TEST_WS_PORT, auth_token=token)
    ws_srv.start()
    httpd = ThreadingHTTPServer(
        ("127.0.0.1", TEST_HTTP_PORT),
        make_handler(manager, ws_port=TEST_WS_PORT, dxgi_available=ws_srv.dxgi.available, auth_token=token),
    )
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    time.sleep(0.5)

    base = f"http://127.0.0.1:{TEST_HTTP_PORT}"
    auth_h = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    tmp_dir = Path(tempfile.mkdtemp(prefix="agentpod_p1_test_"))
    junction_dir = None
    work_file = None

    try:
        # 1. Health check OK without auth, NO wildcard CORS
        st, hdrs, body = http_raw(f"{base}/health")
        assert st == 200 and json.loads(body)["auth_required"] is True
        assert "Access-Control-Allow-Origin" not in hdrs, f"Wildcard CORS leaked: {hdrs}"

        # 2. Missing / bad auth -> 401
        st, _, _ = http_raw(f"{base}/pods")
        assert st == 401, f"Expected 401 without token, got {st}"
        st, _, _ = http_raw(f"{base}/pods", headers={"Authorization": "Bearer wrong_token"})
        assert st == 401, f"Expected 401 with bad token, got {st}"

        # 3. DNS Rebinding Host header -> 403
        st, _, _ = http_raw(f"{base}/pods", headers={"Host": "evil.attacker.com", "Authorization": f"Bearer {token}"})
        assert st == 403, f"Expected 403 on evil Host header, got {st}"

        # 4. Simple POST CSRF (text/plain) -> 400
        st, _, _ = http_raw(
            f"{base}/pods",
            method="POST",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "text/plain"},
            body=b'{"pod_id":"csrf_pod"}',
        )
        assert st == 400, f"Expected 400 on text/plain CSRF POST, got {st}"
        print("  OK: HTTP Auth (401), Host Rebinding (403), No CORS:*, CSRF text/plain (400)")

        # 5. WebSocket Auth & CSWSH Origin validation
        print("[3/6] Testing WebSocket Auth & CSWSH Origin protection...")

        async def test_ws():
            # Missing token -> rejected
            rejected_no_tok = False
            try:
                async with websockets.connect(f"ws://127.0.0.1:{TEST_WS_PORT}/"):
                    pass
            except Exception as e:
                rejected_no_tok = "401" in str(e) or "Unauthorized" in str(e) or isinstance(e, websockets.exceptions.InvalidStatus)
            assert rejected_no_tok, "WS without token was NOT rejected!"

            # Evil Origin even WITH valid token -> rejected 403
            rejected_origin = False
            try:
                async with websockets.connect(
                    f"ws://127.0.0.1:{TEST_WS_PORT}/?token={token}",
                    origin="https://evil.attacker.com",
                ):
                    pass
            except Exception as e:
                rejected_origin = "403" in str(e) or isinstance(e, websockets.exceptions.InvalidStatus)
            assert rejected_origin, "WS with evil Origin was NOT rejected!"

            # Valid token + allowed localhost Origin -> succeeds
            async with websockets.connect(
                f"ws://127.0.0.1:{TEST_WS_PORT}/?token={token}",
                origin="http://127.0.0.1:48390",
            ) as ws:
                await ws.send(json.dumps({"action": "list_pods"}))
                reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                assert reply.get("event") == "pods"

        asyncio.run(test_ws())
        print("  OK: WebSocket rejects missing token (401) & evil Origin (403), accepts valid token")

        # 6. Injection & Validation Tests
        print("[4/6] Testing injection guards & NTFS Junction escape defense...")
        # Invalid pod_id
        st, _, _ = http_raw(f"{base}/pods", "POST", auth_h, json.dumps({"pod_id": "../bad/id"}).encode())
        assert st == 400, f"Expected 400 on bad pod_id, got {st}"

        # Create valid pod
        st, _, body = http_raw(f"{base}/pods", "POST", auth_h, json.dumps({"pod_id": "sec_pod", "box": "AgentPod_7"}).encode())
        assert st == 201, f"Create pod failed ({st}): {body}"
        pod_info = json.loads(body)

        # Start.exe option injection
        st, _, _ = http_raw(f"{base}/pods/sec_pod/launch", "POST", auth_h, json.dumps({"exe": "/elevate"}).encode())
        assert st == 400, f"Expected 400 on /elevate exe injection, got {st}"

        # Chrome profile_name traversal
        st, _, _ = http_raw(f"{base}/pods/sec_pod/launch-chrome", "POST", auth_h, json.dumps({"profile": "../../evil"}).encode())
        assert st == 400, f"Expected 400 on profile traversal, got {st}"

        # Chrome host_profile arbitrary directory escape
        st, _, _ = http_raw(
            f"{base}/pods/sec_pod/launch-chrome", "POST", auth_h,
            json.dumps({"import_host_profile": True, "host_profile": r"C:\Windows"}).encode(),
        )
        assert st == 400, f"Expected 400 on host_profile escape, got {st}"

        # Chrome URL flag injection
        st, _, _ = http_raw(
            f"{base}/pods/sec_pod/launch-chrome", "POST", auth_h,
            json.dumps({"url": "--no-sandbox"}).encode(),
        )
        assert st == 400, f"Expected 400 on URL flag injection, got {st}"

        # Real NTFS Directory Junction escape inside work_dir -> MUST be blocked (403)
        junction_dir = Path(pod_info["work_dir"]) / "_test_evil_junction"
        if junction_dir.exists():
            subprocess.run(["cmd.exe", "/c", "rmdir", str(junction_dir)], capture_output=True)
        mk = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(junction_dir), r"C:\Windows"], capture_output=True, text=True)
        assert mk.returncode == 0, f"mklink /J failed: {mk.stderr}"

        st, _, b_junc = http_raw(
            f"{base}/pods/sec_pod/export", "POST", auth_h,
            json.dumps({"sandbox_path": str(junction_dir / "win.ini"), "host_dest": str(tmp_dir / "leaked.ini")}).encode(),
        )
        assert st == 403, f"NTFS Junction escape NOT blocked! ({st}): {b_junc}"

        # Arbitrary host_dest outside allowed roots -> MUST be blocked (403)
        work_file = Path(pod_info["work_dir"]) / "safe_out.txt"
        work_file.write_text("safe content", encoding="utf-8")
        st, _, b_dest = http_raw(
            f"{base}/pods/sec_pod/export", "POST", auth_h,
            json.dumps({"sandbox_path": str(work_file), "host_dest": r"C:\Windows\Temp\agentpod_denied.txt"}).encode(),
        )
        assert st == 403, f"Disallowed host_dest NOT blocked! ({st}): {b_dest}"

        # Legitimate export into %TEMP% -> MUST succeed (200)
        ok_dest = tmp_dir / "safe_copy.txt"
        st, _, b_ok = http_raw(
            f"{base}/pods/sec_pod/export", "POST", auth_h,
            json.dumps({"sandbox_path": str(work_file), "host_dest": str(ok_dest)}).encode(),
        )
        assert st == 200 and ok_dest.read_text(encoding="utf-8") == "safe content", f"Valid export failed ({st}): {b_ok}"
        print("  OK: Injection guards, NTFS Junction escape (403), disallowed host_dest (403), valid export (200)")

        # 7. Concurrent Pod.close() vs active SHM reads (0 native crash)
        print("[5/6] Stress-testing concurrent Pod.close() vs info()/clipboard_get()...")
        pod_obj = manager.get_pod("sec_pod")
        stop_flag = False
        errors = []

        def reader():
            while not stop_flag:
                try:
                    pod_obj.clipboard_get()
                except RuntimeError:
                    break
                except Exception as e:
                    errors.append(repr(e))
                    break

        rt = threading.Thread(target=reader, daemon=True)
        rt.start()
        time.sleep(0.05)
        st, _, _ = http_raw(f"{base}/pods/sec_pod", "DELETE", {"Authorization": f"Bearer {token}"})
        assert st == 200
        stop_flag = True
        rt.join(timeout=3)
        assert not errors, f"Unexpected reader errors during close: {errors}"
        print("  OK: Concurrent Pod.close() completed cleanly with 0 Access Violation crashes")

        # 8. MCP Handshake & Error Propagation (22 tools)
        print("[6/6] Testing MCP Server authenticated handshake (22 tools) & isError propagation...")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(REPO_ROOT)
        env["PYTHONUTF8"] = "1"
        env["AGENTPOD_URL"] = base
        env["AGENTPOD_TOKEN"] = token
        proc = subprocess.Popen(
            ["python.exe", "-X", "utf8", "-m", "agentpod.mcp_server"],
            cwd=str(REPO_ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        r1 = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
        r2 = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
        r3 = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "pod_windows", "arguments": {"pod_id": "nonexistent_pod"}}}) + "\n"
        out, err = proc.communicate(r1 + r2 + r3, timeout=10)
        assert proc.returncode == 0, f"MCP exited {proc.returncode}: {err}"
        resps = [json.loads(ln) for ln in out.strip().splitlines() if ln.strip()]
        tools = resps[1]["result"]["tools"]
        assert len(tools) == 23, f"Expected 23 MCP tools, got {len(tools)}"
        assert resps[2]["result"].get("isError") is True, f"Expected isError=True on 404, got: {resps[2]}"
        print(f"  OK: MCP Server verified ({len(tools)} tools, 404 properly returned isError=True)")

    finally:
        if junction_dir and junction_dir.exists():
            subprocess.run(["cmd.exe", "/c", "rmdir", str(junction_dir)], capture_output=True)
        if work_file and work_file.exists():
            try:
                work_file.unlink()
            except Exception:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)
        ws_srv.stop()
        manager.destroy_all(clean_files=False)
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    test_xss_free_sources()
    test_http_ws_security_and_hardening()
    print("\nALL PHASE 1 SECURITY & CRASH-HARDENING TESTS PASSED!")
