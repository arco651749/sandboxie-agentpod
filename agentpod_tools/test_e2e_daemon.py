"""
End-to-End Integration Test for the full AgentPod Platform:
  - Starts AgentPod HTTP Daemon on a test port (48389)
  - Verifies /pool, /dashboard, and MCP stdio server (initialize + tools/list)
  - Concurrently spins up 2 Agents:
      * agent_alpha: opens httpbin.org/forms/post in Chrome -> UIA snapshot -> fills Customer name & Telephone
                     with Unicode text via @Ref + isolated clipboard -> clicks Submit order -> captures result
      * agent_beta : concurrently opens example.com in Chrome -> Ctrl+L + paste + Enter to iana.org -> captures result
  - Tears down both Pods cleanly.
"""
import sys
sys.stdout.reconfigure(encoding="utf-8")

import base64
import json
import os
import subprocess
import threading
import time
import urllib.request

PORT = 48389
BASE = f"http://127.0.0.1:{PORT}"
OUT_DIR = r"D:\Users\arco0\.gemini\antigravity\brain\0c348a80-85d7-4db5-af05-a814f8a03273\scratch"
os.makedirs(OUT_DIR, exist_ok=True)


def api(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def save_shot(pod_id: str, filename: str) -> tuple[str, int, int]:
    res = api("GET", f"/pods/{pod_id}/screenshot?format=PNG")
    out = os.path.join(OUT_DIR, filename)
    with open(out, "wb") as f:
        f.write(base64.b64decode(res["base64"]))
    return out, res["width"], res["height"]


def run_agent_alpha(results: dict):
    try:
        pod = api("POST", "/pods", {"pod_id": "agent_alpha"})
        api("POST", "/pods/agent_alpha/launch-chrome", {"url": "https://httpbin.org/forms/post"})
        time.sleep(4.0)

        # Scan full UIA tree to find form inputs & Submit button inside sandboxed Chrome!
        uia = api("POST", "/pods/agent_alpha/uia", {"max_nodes": 400})
        elements = uia.get("elements", [])
        name_ref = None
        tel_ref = None
        submit_ref = None
        for el in elements:
            nm = el["name"].lower()
            tp = el["type"]
            if tp == "Edit" and ("customer" in nm or "name" in nm) and not name_ref:
                name_ref = el["ref"]
            elif tp == "Edit" and ("telephone" in nm or "phone" in nm) and not tel_ref:
                tel_ref = el["ref"]
            elif tp == "Button" and "submit" in nm and not submit_ref:
                submit_ref = el["ref"]

        filled = {}
        if name_ref:
            api("POST", "/pods/agent_alpha/uia/fill", {"ref": name_ref, "text": "AgentPod 測試員 Alpha"})
            filled["name_ref"] = name_ref
        if tel_ref:
            api("POST", "/pods/agent_alpha/uia/fill", {"ref": tel_ref, "text": "0912-345-678"})
            filled["tel_ref"] = tel_ref

        shot_before = save_shot("agent_alpha", "e2e_alpha_filled.png")

        submitted = False
        if submit_ref:
            api("POST", "/pods/agent_alpha/uia/act", {"ref": submit_ref})
            submitted = True
            time.sleep(3.0)

        shot_after = save_shot("agent_alpha", "e2e_alpha_submitted.png")
        wins = api("GET", "/pods/agent_alpha/windows")

        results["agent_alpha"] = {
            "slot": pod["slot"],
            "uia_count": uia.get("count"),
            "found_refs": {"name": name_ref, "tel": tel_ref, "submit": submit_ref},
            "filled": filled,
            "submitted": submitted,
            "windows": [{"title": w["title"], "rect": w["rect"]} for w in wins],
            "shot_before": shot_before[0],
            "shot_after": shot_after[0],
        }
    except Exception as e:
        results["agent_alpha"] = {"error": repr(e)}


def run_agent_beta(results: dict):
    try:
        pod = api("POST", "/pods", {"pod_id": "agent_beta"})
        api("POST", "/pods/agent_beta/launch-chrome", {"url": "https://example.com"})
        time.sleep(3.5)

        # Click page once to prime Chrome's internal focus, then Ctrl+L -> paste -> Enter
        api("POST", "/pods/agent_beta/click", {"u": 0.5, "v": 0.5})
        time.sleep(0.15)
        api("POST", "/pods/agent_beta/hotkey", {"combo": "ctrl+l"})
        time.sleep(0.2)
        api("POST", "/pods/agent_beta/paste", {"text": "https://www.iana.org/help/example-domains"})
        time.sleep(0.2)
        api("POST", "/pods/agent_beta/hotkey", {"combo": "enter"})
        time.sleep(4.0)

        shot = save_shot("agent_beta", "e2e_beta_navigated.png")
        wins = api("GET", "/pods/agent_beta/windows")
        results["agent_beta"] = {
            "slot": pod["slot"],
            "windows": [{"title": w["title"], "rect": w["rect"]} for w in wins],
            "shot": shot[0],
        }
    except Exception as e:
        results["agent_beta"] = {"error": repr(e)}


def verify_mcp_handshake() -> dict:
    env = dict(os.environ)
    env["AGENTPOD_URL"] = BASE
    p = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "agentpod.mcp_server"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env
    )
    try:
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "pod_list", "arguments": {}}},
        ]
        for r in reqs:
            p.stdin.write(json.dumps(r) + "\n")
        p.stdin.flush()
        p.stdin.close()
        out = p.stdout.read().strip().splitlines()
        parsed = [json.loads(line) for line in out if line.strip()]
        return {
            "init_server": parsed[0]["result"]["serverInfo"],
            "tool_count": len(parsed[1]["result"]["tools"]),
            "pod_list_call_ok": not parsed[2]["result"].get("isError", False),
        }
    finally:
        p.terminate()
        p.wait(timeout=3)


def main():
    daemon = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "agentpod.server", "--port", str(PORT)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    try:
        # Wait for daemon ready
        for _ in range(30):
            try:
                if api("GET", "/health").get("ok"):
                    break
            except Exception:
                time.sleep(0.2)
        else:
            raise RuntimeError("Daemon failed to start")

        pool = api("GET", "/pool")
        dash_html = urllib.request.urlopen(BASE + "/dashboard", timeout=5).read().decode("utf-8")
        mcp_info = verify_mcp_handshake()

        results = {}
        t1 = threading.Thread(target=run_agent_alpha, args=(results,))
        t2 = threading.Thread(target=run_agent_beta, args=(results,))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        summary = {
            "pool_boxes": pool["boxes_total"],
            "pool_slots": pool["slots"],
            "dashboard_ok": "AgentPod Multi-Agent Monitor Wall" in dash_html,
            "mcp_verified": mcp_info,
            "daemon_poll": daemon.poll(),
            "agents": results,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        try:
            api("DELETE", "/pods")
        except Exception:
            pass
        if daemon.poll() is not None and daemon.stdout:
            print("DAEMON_EXITED_EARLY:", daemon.poll(), daemon.stdout.read())
        daemon.terminate()
        try:
            daemon.wait(timeout=5)
        except Exception:
            daemon.kill()


if __name__ == "__main__":
    main()
