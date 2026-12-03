"""
Automated integration test for AgentPod v0.1 plugin features:
  1. Validates UTF-8 JSON manifests (plugin.json, mcp_config.json, sidecar.json, package.json)
  2. Launches an isolated AgentPod Daemon on a temporary port (48389)
  3. Tests work_dir creation, GET /pods/<id>/files, and POST /pods/<id>/export
  4. Tests Per-Pod Human Takeover Lock:
       - Locking Pod 1 blocks source="agent" on Pod 1 (PAUSED_BY_HUMAN)
       - source="human" mouse-down / move / mouse-up still succeeds on locked Pod 1
       - source="agent" simultaneously succeeds on unlocked Pod 2 (zero cross-pod blocking)
       - Unlocking Pod 1 resumes source="agent" cleanly
  5. Tests agentpod.mcp_server stdio JSON-RPC handshake (initialize + tools/list -> 21 tools)
"""
import sys
sys.stdout.reconfigure(encoding="utf-8")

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

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from agentpod.manager import PodManager
from agentpod.server import make_handler


def http_req(base: str, method: str, path: str, body: dict | None = None):
    url = base + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_manifests():
    print("[1/4] Validating UTF-8 JSON plugin manifests...")
    manifests = [
        REPO_ROOT / "agentpod_plugin" / "plugin.json",
        REPO_ROOT / "agentpod_plugin" / "mcp_config.json",
        REPO_ROOT / "agentpod_plugin" / "sidecars" / "panel" / "sidecar.json",
        REPO_ROOT / "agentpod_plugin" / "sidecars" / "panel" / "package.json",
    ]
    for p in manifests:
        data = json.loads(p.read_text(encoding="utf-8"))
        assert isinstance(data, dict) and len(data) > 0, f"Empty manifest: {p}"
        print(f"  OK: {p.relative_to(REPO_ROOT)}")


def test_daemon_features():
    print("[2/4] Starting isolated in-process AgentPod Daemon on port 48389...")
    manager = PodManager(min_tile_w=1280, min_tile_h=720, auto_mount_monitors=0)
    httpd = ThreadingHTTPServer(("127.0.0.1", 48389), make_handler(manager))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = "http://127.0.0.1:48389"
    tmp_export_dir = Path(tempfile.mkdtemp(prefix="agentpod_export_test_"))
    p1_work_file = None

    try:
        st, health = http_req(base, "GET", "/health")
        assert st == 200 and health["ok"] is True

        # Create 2 concurrent pods
        st, p1 = http_req(base, "POST", "/pods", {"pod_id": "verify_p1"})
        assert st == 201 and p1["pod_id"] == "verify_p1"
        assert "work_dir" in p1 and "sandbox_root" in p1
        print(f"  Created Pod 1: box={p1['box_name']} slot={p1['slot']['slot_id']} work_dir={p1['work_dir']}")

        st, p2 = http_req(base, "POST", "/pods", {"pod_id": "verify_p2"})
        assert st == 201 and p2["pod_id"] == "verify_p2"
        print(f"  Created Pod 2: box={p2['box_name']} slot={p2['slot']['slot_id']} work_dir={p2['work_dir']}")

        # Launch a lightweight 64-bit native Win32 Tk window inside both Pods
        tk_cmd = "import tkinter as tk; r=tk.Tk(); r.title('AgentPodVerify'); r.geometry('600x400'); r.mainloop()"
        st, l1 = http_req(base, "POST", "/pods/verify_p1/launch", {
            "exe": sys.executable, "args": ["-c", tk_cmd], "wait_window_sec": 6.0,
        })
        assert st == 200 and l1["ok"] is True, f"p1 launch failed: {l1}"
        st, l2 = http_req(base, "POST", "/pods/verify_p2/launch", {
            "exe": sys.executable, "args": ["-c", tk_cmd], "wait_window_sec": 6.0,
        })
        assert st == 200 and l2["ok"] is True, f"p2 launch failed: {l2}"
        st, w1 = http_req(base, "GET", "/pods/verify_p1/windows")
        st, w2 = http_req(base, "GET", "/pods/verify_p2/windows")
        assert len(w1) >= 1 and len(w2) >= 1, f"Expected real windows in both pods, got w1={w1}, w2={w2}"
        print(f"  Launched 64-bit Tk windows in both Pods (p1={w1[0]['hwnd']} rect={w1[0]['rect']}, p2={w2[0]['hwnd']} rect={w2[0]['rect']})")

        # Test files + export + path-traversal guard
        print("[3/4] Testing GET /files, POST /export, path guard, and Per-Pod Human Lock...")
        p1_work_file = Path(p1["work_dir"]) / "agentpod_verify_artifact.txt"
        p1_work_file.write_text("Hello AgentPod UTF-8 測試產出!", encoding="utf-8")

        st, flist = http_req(base, "GET", "/pods/verify_p1/files")
        assert st == 200 and flist["ok"] is True
        found_work = [f for f in flist["work_files"] if f["host_path"].lower() == str(p1_work_file).lower()]
        assert len(found_work) == 1, f"Expected work_dir file in listing, got: {flist['work_files'][:5]}"
        print(f"  GET /files OK: found {found_work[0]['host_path']} (work={len(flist['work_files'])}, sandbox={len(flist['sandbox_files'])})")

        export_dest = tmp_export_dir / "exported_copy.txt"
        st, exp = http_req(base, "POST", "/pods/verify_p1/export", {
            "sandbox_path": str(p1_work_file),
            "host_dest": str(export_dest),
        })
        assert st == 200 and exp["ok"] is True, f"Export failed: {exp}"
        assert export_dest.read_text(encoding="utf-8") == "Hello AgentPod UTF-8 測試產出!"
        print(f"  POST /export OK: {exp['dest']} ({exp['size']} bytes)")

        # Security check: refusing export outside sandbox/work_dir
        st, denied = http_req(base, "POST", "/pods/verify_p1/export", {
            "sandbox_path": r"C:\Windows\win.ini",
            "host_dest": str(tmp_export_dir / "stolen.ini"),
        })
        assert st >= 400 and denied["ok"] is False and "Refusing to export" in denied.get("error", ""), f"Expected export denial, got ({st}): {denied}"
        print("  Export Security Guard OK: refused path outside Pod sandbox/work_dir")

        # Lock Pod 1 for Human Takeover
        st, lk = http_req(base, "POST", "/pods/verify_p1/human-lock", {"locked": True})
        assert st == 200 and lk["ok"] is True and lk["human_locked"] is True

        # Agent input on locked Pod 1 MUST be blocked with HTTP 423 + PAUSED_BY_HUMAN
        st, blocked = http_req(base, "POST", "/pods/verify_p1/click", {"u": 0.5, "v": 0.5, "source": "agent"})
        assert st == 423 and blocked["ok"] is False and blocked.get("code") == "PAUSED_BY_HUMAN", f"Expected HTTP 423 PAUSED_BY_HUMAN, got ({st}): {blocked}"
        print("  Per-Pod Lock OK: Agent click on Pod 1 cleanly returned HTTP 423 PAUSED_BY_HUMAN")

        # Human input on locked Pod 1 MUST succeed (mouse-down, move, mouse-up)
        st, h_down = http_req(base, "POST", "/pods/verify_p1/mouse-down", {"u": 0.4, "v": 0.4, "button": "left", "source": "human"})
        assert st == 200 and h_down["ok"] is True, f"Human mouse-down failed: {h_down}"
        st, h_move = http_req(base, "POST", "/pods/verify_p1/move", {"u": 0.5, "v": 0.5, "source": "human"})
        assert st == 200 and h_move["ok"] is True, f"Human move failed: {h_move}"
        st, h_up = http_req(base, "POST", "/pods/verify_p1/mouse-up", {"u": 0.5, "v": 0.5, "button": "left", "source": "human"})
        assert st == 200 and h_up["ok"] is True, f"Human mouse-up failed: {h_up}"
        print("  Human Takeover OK: mouse-down/move/mouse-up succeeded on locked Pod 1")

        # Agent input on unlocked Pod 2 MUST simultaneously succeed!
        st, p2_ok = http_req(base, "POST", "/pods/verify_p2/click", {"u": 0.5, "v": 0.5, "source": "agent"})
        assert st == 200 and p2_ok["ok"] is True, f"Pod 2 should NOT be blocked! Got: {p2_ok}"
        print("  Zero Cross-Pod Interference OK: Agent click on Pod 2 succeeded while Pod 1 was human-locked")

        # Unlock Pod 1 -> Agent input resumes
        st, ulk = http_req(base, "POST", "/pods/verify_p1/human-lock", {"locked": False})
        assert st == 200 and ulk["ok"] is True and ulk["human_locked"] is False
        st, resumed = http_req(base, "POST", "/pods/verify_p1/click", {"u": 0.5, "v": 0.5, "source": "agent"})
        assert st == 200 and resumed["ok"] is True, f"Pod 1 unlock did not resume Agent: {resumed}"
        print("  Unlock OK: Agent click on Pod 1 resumed immediately after human release")

    finally:
        if p1_work_file and p1_work_file.exists():
            try:
                p1_work_file.unlink()
            except Exception:
                pass
        shutil.rmtree(tmp_export_dir, ignore_errors=True)
        manager.destroy_all(clean_files=False)
        httpd.shutdown()
        httpd.server_close()


def test_mcp_handshake():
    print("[4/4] Verifying agentpod.mcp_server stdio JSON-RPC handshake (21 tools)...")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONUTF8"] = "1"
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
    try:
        req1 = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
        req2 = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
        out, err = proc.communicate(req1 + req2, timeout=10)
        assert proc.returncode == 0, f"MCP exited {proc.returncode}: {err}"
        lines = [json.loads(ln) for ln in out.strip().splitlines() if ln.strip()]
        assert len(lines) == 2, f"Expected 2 JSON-RPC responses, got {len(lines)}"
        assert lines[0]["result"]["serverInfo"]["name"] == "agentpod-mcp"
        tools = lines[1]["result"]["tools"]
        names = [t["name"] for t in tools]
        assert len(names) == 21, f"Expected 21 tools, got {len(names)}: {names}"
        for expected in ("pod_files", "pod_export", "pod_create", "pod_screenshot", "pod_uia_snapshot", "pod_paste"):
            assert expected in names, f"Missing expected tool: {expected}"
        print(f"  MCP Handshake OK: {len(names)} tools registered ({', '.join(names[:5])}, ..., {', '.join(names[-3:])})")
    finally:
        if proc.poll() is None:
            proc.kill()


if __name__ == "__main__":
    test_manifests()
    test_daemon_features()
    test_mcp_handshake()
    print("\nALL AGENTPOD PLUGIN & FEATURE TESTS PASSED!")
