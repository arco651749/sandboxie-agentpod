"""
Targeted Verification:
  1. Firefox: auto-dismiss Terms of Use modal via UIA (@Continue) -> Ctrl+A/C verifying fixed OLE clipboard
              (no binary garbage) -> Ctrl+L + paste + Enter navigation to example.com.
  2. LabVIEW 2022 64-bit: wait up to 45s for splash screen to finish and main welcome window to appear
              -> Ctrl+N to create a new VI (Front Panel + Block Diagram dual-window confinement!).
"""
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

PORT = 48393
BASE = f"http://127.0.0.1:{PORT}"
OUT_DIR = r"D:\Users\arco0\.gemini\antigravity\brain\0c348a80-85d7-4db5-af05-a814f8a03273\scratch\heavy"
os.makedirs(OUT_DIR, exist_ok=True)

FIREFOX_EXE = r"C:\Program Files\Mozilla Firefox\firefox.exe"
LABVIEW_EXE = r"C:\Program Files\National Instruments\LabVIEW 2022\LabVIEW.exe"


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


def check_confined(wins: list[dict], slot_rect: list[int]) -> bool:
    if not wins:
        return False
    sx, sy, sw, sh = slot_rect
    for w in wins:
        l, t, r, b = w["rect"]
        if l < sx - 25 or t < sy - 25 or r > sx + sw + 25 or b > sy + sh + 25:
            return False
    return True


def run_firefox(results: dict):
    pid = "pod_ff_fix"
    try:
        # Use M2_T00 (DISPLAY8) so Task Manager on DISPLAY7 doesn't overlap
        pod = api("POST", "/pods", {"pod_id": pid, "slot": "M2_T00"})
        slot = pod["slot"]["rect"]
        api("POST", f"/pods/{pid}/launch", {
            "exe": FIREFOX_EXE,
            "args": ["-no-remote", "-profile", r"C:\pod_ff_fix_prof", "https://httpbin.org/forms/post"],
            "wait_window_sec": 0,
        })
        for _ in range(40):
            if api("GET", f"/pods/{pid}/windows"):
                break
            time.sleep(0.5)
        time.sleep(5.0)

        # Auto-dismiss "Welcome to Firefox" Continue button if present via UIA
        uia1 = api("POST", f"/pods/{pid}/uia", {"max_nodes": 150})
        dismissed_welcome = False
        for el in uia1.get("elements", []):
            if el["type"] == "Button" and "continue" in el["name"].lower():
                api("POST", f"/pods/{pid}/uia/act", {"ref": el["ref"]})
                dismissed_welcome = True
                time.sleep(1.5)
                break

        p1, img1 = grab(pid, "ff_fix_1_page.png")

        # Click page -> Ctrl+A -> Ctrl+C to test fixed OLE clipboard!
        api("POST", f"/pods/{pid}/click", {"u": 0.4, "v": 0.4})
        time.sleep(0.25)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+a"})
        time.sleep(0.25)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+c"})
        time.sleep(0.45)
        copied = api("GET", f"/pods/{pid}/clipboard").get("text", "")

        # Navigate to example.com via Ctrl+L -> paste -> Enter
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+l"})
        time.sleep(0.25)
        api("POST", f"/pods/{pid}/paste", {"text": "https://example.com"})
        time.sleep(0.25)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "enter"})
        time.sleep(4.5)

        p2, img2 = grab(pid, "ff_fix_2_nav.png")
        wins2 = api("GET", f"/pods/{pid}/windows")
        results["firefox"] = {
            "slot": slot,
            "confined": check_confined(wins2, slot),
            "dismissed_welcome": dismissed_welcome,
            "copied_len": len(copied),
            "copied_preview": copied[:140],
            "copied_is_clean_text": ("Customer name" in copied or "Pizza" in copied),
            "windows_after": [{"title": w["title"], "rect": w["rect"]} for w in wins2],
            "diff_pct": diff_pct(img1, img2),
            "shots": [p1, p2],
        }
    except Exception as e:
        results["firefox"] = {"error": repr(e)}


def run_labview(results: dict):
    pid = "pod_lv_full"
    try:
        # Use M2_T01 (DISPLAY8 top-right tile!) to completely avoid DISPLAY7 overlap
        pod = api("POST", "/pods", {"pod_id": pid, "slot": "M2_T01"})
        slot = pod["slot"]["rect"]
        api("POST", f"/pods/{pid}/launch", {
            "exe": LABVIEW_EXE,
            "args": [],
            "wait_window_sec": 0,
        })

        # Wait up to 45s for LabVIEW splash to finish and main welcome/start window to appear
        deadline = time.time() + 45.0
        ready_wins = []
        while time.time() < deadline:
            wins = api("GET", f"/pods/{pid}/windows")
            # Main window has title containing 'LabVIEW' (splash typically has empty title)
            named = [w for w in wins if "LabVIEW" in w["title"] and w["width"] >= 400]
            splash = [w for w in wins if not w["title"].strip()]
            if named and not splash:
                ready_wins = wins
                break
            time.sleep(1.0)

        time.sleep(2.0)
        wins_before = api("GET", f"/pods/{pid}/windows")
        p1, img1 = grab(pid, "lv_full_1_ready.png")
        uia = api("POST", f"/pods/{pid}/uia", {"max_nodes": 200})

        # Focus LabVIEW main window & press Ctrl+N to create a new VI (Front Panel + Block Diagram!)
        if wins_before:
            api("POST", f"/pods/{pid}/focus", {"hwnd": wins_before[0]["hwnd"]})
            time.sleep(0.3)
        api("POST", f"/pods/{pid}/click", {"u": 0.5, "v": 0.5})
        time.sleep(0.3)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+n"})
        time.sleep(3.5)

        wins_after = api("GET", f"/pods/{pid}/windows")
        p2, img2 = grab(pid, "lv_full_2_newvi.png")
        results["labview"] = {
            "slot": slot,
            "confined": check_confined(wins_after, slot),
            "windows_before": [{"title": w["title"], "rect": w["rect"]} for w in wins_before],
            "windows_after": [{"title": w["title"], "rect": w["rect"]} for w in wins_after],
            "uia_count": uia.get("count"),
            "uia_sample": [f"{e['ref']} {e['type']}:{e['name']}" for e in uia.get("elements", [])[:12]],
            "diff_pct": diff_pct(img1, img2),
            "shots": [p1, p2],
        }
    except Exception as e:
        results["labview"] = {"error": repr(e)}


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
        pool = api("GET", "/pool")
        results = {"pool_boxes_count": len(pool["boxes_total"]), "pool_boxes": pool["boxes_total"]}
        t1 = threading.Thread(target=run_firefox, args=(results,))
        t2 = threading.Thread(target=run_labview, args=(results,))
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
