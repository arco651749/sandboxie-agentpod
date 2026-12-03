import sys
sys.stdout.reconfigure(encoding="utf-8")

import base64
import io
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from PIL import Image

PORT = 48392
BASE = f"http://127.0.0.1:{PORT}"
OUT_DIR = r"D:\Users\arco0\.gemini\antigravity\brain\0c348a80-85d7-4db5-af05-a814f8a03273\scratch\heavy"
os.makedirs(OUT_DIR, exist_ok=True)

VSCODE_EXE = r"D:\Users\arco0\AppData\Local\Programs\Microsoft VS Code\Code.exe"
BLENDER_EXE = r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe"


def api(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} {path}: {e.read().decode('utf-8', errors='ignore')}")


def grab(pod_id: str, name: str) -> tuple[str, Image.Image]:
    res = api("GET", f"/pods/{pod_id}/screenshot?format=PNG")
    raw = base64.b64decode(res["base64"])
    out = os.path.join(OUT_DIR, name)
    with open(out, "wb") as f:
        f.write(raw)
    return out, Image.open(io.BytesIO(raw)).convert("RGB")


def diff_pct(i1: Image.Image, i2: Image.Image) -> float:
    s1 = i1.resize((320, 180)).tobytes()
    s2 = i2.resize((320, 180)).tobytes()
    changed = sum(
        1 for i in range(0, len(s1), 3)
        if abs(s1[i] - s2[i]) + abs(s1[i + 1] - s2[i + 1]) + abs(s1[i + 2] - s2[i + 2]) > 25
    )
    return round(changed * 100.0 / (len(s1) // 3), 2)


def run_vscode(results: dict):
    pid = "pod_vsc"
    try:
        pod = api("POST", "/pods", {"pod_id": pid})
        api("POST", f"/pods/{pid}/launch", {
            "exe": VSCODE_EXE,
            "args": [
                "--no-sandbox",
                "--disable-gpu-sandbox",
                "--user-data-dir", r"C:\pod_vsc_data2",
                "--extensions-dir", r"C:\pod_vsc_ext2",
                "--new-window",
                "--disable-workspace-trust",
                "--skip-welcome",
                "--force-renderer-accessibility",
            ],
            "wait_window_sec": 0,
        })
        # Wait up to 25s for VS Code window
        wins = []
        for _ in range(50):
            wins = api("GET", f"/pods/{pid}/windows")
            if wins:
                break
            time.sleep(0.5)
        if not wins:
            results["vscode"] = {"error": "still no window even with --no-sandbox"}
            return
        time.sleep(5.0)
        wins = api("GET", f"/pods/{pid}/windows")
        p1, img1 = grab(pid, "vsc_fixed_1.png")

        # Click window -> Ctrl+N -> paste code -> Ctrl+A -> Ctrl+C -> Ctrl+Shift+P
        api("POST", f"/pods/{pid}/click", {"u": 0.5, "v": 0.5})
        time.sleep(0.4)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+n"})
        time.sleep(1.0)
        payload = "print('AgentPod VS Code 測試成功 12345')"
        api("POST", f"/pods/{pid}/paste", {"text": payload})
        time.sleep(0.4)
        api("POST", f"/pods/{pid}/clipboard", {"text": "RESET"})
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+a"})
        time.sleep(0.2)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+c"})
        time.sleep(0.4)
        copied = api("GET", f"/pods/{pid}/clipboard").get("text", "")

        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+shift+p"})
        time.sleep(0.8)
        p2, img2 = grab(pid, "vsc_fixed_2.png")
        uia = api("POST", f"/pods/{pid}/uia", {"max_nodes": 200})

        results["vscode"] = {
            "slot": pod["slot"]["rect"],
            "windows": [{"title": w["title"], "rect": w["rect"]} for w in wins],
            "diff_pct": diff_pct(img1, img2),
            "copied": copied,
            "clipboard_roundtrip_ok": payload in copied,
            "uia_count": uia.get("count"),
            "shots": [p1, p2],
        }
    except Exception as e:
        results["vscode"] = {"error": repr(e)}


def run_blender(results: dict):
    pid = "pod_bl"
    try:
        pod = api("POST", "/pods", {"pod_id": pid})
        r = pod["slot"]["rect"]
        api("POST", f"/pods/{pid}/launch", {
            "exe": BLENDER_EXE,
            "args": ["--window-geometry", str(r[0]), str(r[1]), str(r[2]), str(r[3])],
            "wait_window_sec": 0,
        })
        for _ in range(40):
            if api("GET", f"/pods/{pid}/windows"):
                break
            time.sleep(0.5)
        # Give Blender 8s to finish GPU shader compilation
        time.sleep(8.0)
        # Click left viewport area to dismiss splash screen and hover over 3D viewport
        api("POST", f"/pods/{pid}/click", {"u": 0.35, "v": 0.5})
        time.sleep(0.5)
        p1, img1 = grab(pid, "bl_key_1_ready.png")

        # Hover inside 3D viewport -> Shift+A (Add menu)
        api("POST", f"/pods/{pid}/move", {"u": 0.45, "v": 0.5})
        time.sleep(0.15)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "shift+a"})
        time.sleep(0.6)
        p2, img2 = grab(pid, "bl_key_2_shifta.png")

        # Press Esc then X (Delete menu) -> click/Enter
        api("POST", f"/pods/{pid}/hotkey", {"combo": "esc"})
        time.sleep(0.3)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "x"})
        time.sleep(0.5)
        p3, img3 = grab(pid, "bl_key_3_x.png")

        results["blender_keys"] = {
            "diff_shifta_pct": diff_pct(img1, img2),
            "diff_x_pct": diff_pct(img1, img3),
            "shots": [p1, p2, p3],
        }
    except Exception as e:
        results["blender_keys"] = {"error": repr(e)}


def main():
    daemon = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "agentpod.server", "--port", str(PORT)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    try:
        for _ in range(30):
            try:
                if api("GET", "/health").get("ok"):
                    break
            except Exception:
                time.sleep(0.2)
        results = {}
        t1 = threading.Thread(target=run_vscode, args=(results,))
        t2 = threading.Thread(target=run_blender, args=(results,))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        print(json.dumps(results, ensure_ascii=False, indent=2))
    finally:
        try:
            api("DELETE", "/pods")
        except Exception:
            pass
        daemon.terminate()
        try:
            daemon.wait(timeout=5)
        except Exception:
            daemon.kill()


if __name__ == "__main__":
    main()
