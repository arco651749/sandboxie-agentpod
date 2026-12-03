"""
Heavy Multi-Framework Compatibility & Red-Team Stress Suite for AgentPod.
Tests 6 major desktop applications across 6 distinct GUI toolkits concurrently in 3 batches:
  Batch 1: Firefox (Gecko/XUL)         + VS Code (Electron/Chromium)
  Batch 2: Blender 5.2 (GHOST/OpenGL)  + FreeCAD 1.1 (Qt/Coin3D)
  Batch 3: KiCad 10.0 (wxWidgets/GL)   + LabVIEW 2022 64-bit (NI Native)
"""
import sys
sys.stdout.reconfigure(encoding="utf-8")

import argparse
import base64
import ctypes
from ctypes import wintypes
import io
import json
import os
import subprocess
import threading
import time
import urllib.request
from PIL import Image

PORT = 48391
BASE = f"http://127.0.0.1:{PORT}"
OUT_DIR = r"D:\Users\arco0\.gemini\antigravity\brain\0c348a80-85d7-4db5-af05-a814f8a03273\scratch\heavy"
os.makedirs(OUT_DIR, exist_ok=True)

APPS = {
    "firefox": r"C:\Program Files\Mozilla Firefox\firefox.exe",
    "vscode":  r"D:\Users\arco0\AppData\Local\Programs\Microsoft VS Code\Code.exe",
    "blender": r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe",
    "freecad": r"C:\Program Files\FreeCAD 1.1\bin\freecad.exe",
    "kicad":   r"C:\Program Files\KiCad\10.0\bin\kicad.exe",
    "labview": r"C:\Program Files\National Instruments\LabVIEW 2022\LabVIEW.exe",
}


def api(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"HTTP {e.code} on {method} {path}: {err_body}")


def grab(pod_id: str, filename: str) -> tuple[str, Image.Image, float]:
    res = api("GET", f"/pods/{pod_id}/screenshot?format=PNG")
    raw = base64.b64decode(res["base64"])
    out = os.path.join(OUT_DIR, filename)
    with open(out, "wb") as f:
        f.write(raw)
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    small = img.resize((160, 90))
    b = small.tobytes()
    non_black = sum(1 for i in range(0, len(b), 3) if (b[i] + b[i + 1] + b[i + 2]) > 18) / (len(b) // 3)
    return out, img, round(non_black, 3)


def img_diff_pct(img1: Image.Image, img2: Image.Image) -> float:
    s1 = img1.resize((320, 180)).tobytes()
    s2 = img2.resize((320, 180)).tobytes()
    n = len(s1) // 3
    changed = 0
    for i in range(0, len(s1), 3):
        if abs(s1[i] - s2[i]) + abs(s1[i + 1] - s2[i + 1]) + abs(s1[i + 2] - s2[i + 2]) > 25:
            changed += 1
    return round(changed * 100.0 / n, 2)


def wait_windows(pod_id: str, timeout: float = 25.0, min_w: int = 300) -> list[dict]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        wins = api("GET", f"/pods/{pod_id}/windows")
        big = [w for w in wins if w["width"] >= min_w and w["height"] >= 200]
        if big:
            return wins
        time.sleep(0.5)
    return api("GET", f"/pods/{pod_id}/windows")


def check_confined(wins: list[dict], slot_rect: list[int]) -> bool:
    if not wins:
        return False
    sx, sy, sw, sh = slot_rect
    for w in wins:
        l, t, r, b = w["rect"]
        # Allow 20px border/drop-shadow tolerance
        if l < sx - 25 or t < sy - 25 or r > sx + sw + 25 or b > sy + sh + 25:
            return False
    return True


def test_firefox(results: dict):
    pid = "pod_firefox"
    try:
        pod = api("POST", "/pods", {"pod_id": pid})
        slot_rect = pod["slot"]["rect"]
        api("POST", f"/pods/{pid}/launch", {
            "exe": APPS["firefox"],
            "args": ["-no-remote", "-profile", r"C:\pod_ff_profile", "https://httpbin.org/forms/post"],
            "wait_window_sec": 0,
        })
        wins = wait_windows(pid, timeout=25.0)
        time.sleep(5.0)
        wins = api("GET", f"/pods/{pid}/windows")
        p1, img1, nb1 = grab(pid, "ff_1_initial.png")

        # UIA inspection
        uia = api("POST", f"/pods/{pid}/uia", {"max_nodes": 300})

        # Copy page text via Ctrl+A -> Ctrl+C, then navigate via Ctrl+L -> paste -> Enter
        api("POST", f"/pods/{pid}/click", {"u": 0.5, "v": 0.5})
        time.sleep(0.25)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+a"})
        time.sleep(0.2)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+c"})
        time.sleep(0.35)
        copied = api("GET", f"/pods/{pid}/clipboard").get("text", "")

        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+l"})
        time.sleep(0.25)
        api("POST", f"/pods/{pid}/paste", {"text": "https://example.com"})
        time.sleep(0.25)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "enter"})
        time.sleep(4.5)

        wins2 = api("GET", f"/pods/{pid}/windows")
        p2, img2, nb2 = grab(pid, "ff_2_after.png")

        results["firefox"] = {
            "slot": slot_rect,
            "confined": check_confined(wins2, slot_rect),
            "windows_before": [{"title": w["title"], "rect": w["rect"]} for w in wins],
            "windows_after": [{"title": w["title"], "rect": w["rect"]} for w in wins2],
            "non_black": [nb1, nb2],
            "diff_pct": img_diff_pct(img1, img2),
            "uia_count": uia.get("count"),
            "uia_sample": [f"{e['ref']} {e['type']}:{e['name']}" for e in uia.get("elements", [])[:12]],
            "copied_len": len(copied),
            "copied_preview": copied[:120],
            "shots": [p1, p2],
        }
    except Exception as e:
        results["firefox"] = {"error": repr(e)}


def test_vscode(results: dict):
    pid = "pod_vscode"
    try:
        pod = api("POST", "/pods", {"pod_id": pid})
        slot_rect = pod["slot"]["rect"]
        api("POST", f"/pods/{pid}/launch", {
            "exe": APPS["vscode"],
            "args": [
                "--user-data-dir", r"C:\pod_vsc_data",
                "--extensions-dir", r"C:\pod_vsc_ext",
                "--new-window",
                "--disable-workspace-trust",
                "--skip-welcome",
            ],
            "wait_window_sec": 0,
        })
        wins = wait_windows(pid, timeout=25.0)
        time.sleep(6.0)
        wins = api("GET", f"/pods/{pid}/windows")
        p1, img1, nb1 = grab(pid, "vsc_1_initial.png")

        uia = api("POST", f"/pods/{pid}/uia", {"max_nodes": 250})

        # Focus window -> Ctrl+N (new untitled file) -> paste code -> Ctrl+A -> Ctrl+C -> Ctrl+Shift+P (Command Palette)
        api("POST", f"/pods/{pid}/click", {"u": 0.5, "v": 0.5})
        time.sleep(0.3)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+n"})
        time.sleep(0.8)
        payload = "print('AgentPod VS Code 測試成功 12345')"
        api("POST", f"/pods/{pid}/paste", {"text": payload})
        time.sleep(0.4)
        api("POST", f"/pods/{pid}/clipboard", {"text": "CLEARED"})
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+a"})
        time.sleep(0.2)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+c"})
        time.sleep(0.4)
        copied = api("GET", f"/pods/{pid}/clipboard").get("text", "")

        # Open Command Palette
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+shift+p"})
        time.sleep(0.8)
        p2, img2, nb2 = grab(pid, "vsc_2_after.png")
        wins2 = api("GET", f"/pods/{pid}/windows")

        results["vscode"] = {
            "slot": slot_rect,
            "confined": check_confined(wins2, slot_rect),
            "windows": [{"title": w["title"], "rect": w["rect"]} for w in wins2],
            "non_black": [nb1, nb2],
            "diff_pct": img_diff_pct(img1, img2),
            "uia_count": uia.get("count"),
            "uia_sample": [f"{e['ref']} {e['type']}:{e['name']}" for e in uia.get("elements", [])[:12]],
            "expected_payload": payload,
            "copied_back": copied,
            "clipboard_roundtrip_ok": payload in copied,
            "shots": [p1, p2],
        }
    except Exception as e:
        results["vscode"] = {"error": repr(e)}


def test_blender(results: dict):
    pid = "pod_blender"
    try:
        pod = api("POST", "/pods", {"pod_id": pid})
        slot_rect = pod["slot"]["rect"]
        api("POST", f"/pods/{pid}/launch", {
            "exe": APPS["blender"],
            "args": ["--window-geometry", str(slot_rect[0]), str(slot_rect[1]), str(slot_rect[2]), str(slot_rect[3])],
            "wait_window_sec": 0,
        })
        wins = wait_windows(pid, timeout=25.0)
        time.sleep(5.0)
        wins = api("GET", f"/pods/{pid}/windows")

        # Click to dismiss Splash Screen
        api("POST", f"/pods/{pid}/click", {"u": 0.25, "v": 0.5})
        time.sleep(0.6)
        p1, img1, nb1 = grab(pid, "blender_1_initial.png")

        uia = api("POST", f"/pods/{pid}/uia", {"max_nodes": 120})

        # Test 3D Viewport Middle-Mouse Drag (Orbit) + Wheel Zoom
        api("POST", f"/pods/{pid}/drag", {
            "u1": 0.45, "v1": 0.5, "u2": 0.68, "v2": 0.32,
            "button": "middle", "steps": 14, "duration": 0.4,
        })
        time.sleep(0.3)
        api("POST", f"/pods/{pid}/wheel", {"u": 0.45, "v": 0.5, "delta": 360})
        time.sleep(0.5)
        p2, img2, nb2 = grab(pid, "blender_2_orbited.png")

        # Test hotkey: Shift+A (Add menu) or X -> Enter (delete default cube)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "x"})
        time.sleep(0.4)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "enter"})
        time.sleep(0.5)
        p3, img3, nb3 = grab(pid, "blender_3_after_x.png")
        wins2 = api("GET", f"/pods/{pid}/windows")

        results["blender"] = {
            "slot": slot_rect,
            "confined": check_confined(wins2, slot_rect),
            "windows": [{"title": w["title"], "rect": w["rect"]} for w in wins2],
            "non_black": [nb1, nb2, nb3],
            "diff_orbit_pct": img_diff_pct(img1, img2),
            "diff_hotkey_pct": img_diff_pct(img2, img3),
            "uia_count": uia.get("count"),
            "shots": [p1, p2, p3],
        }
    except Exception as e:
        results["blender"] = {"error": repr(e)}


def test_freecad(results: dict):
    pid = "pod_freecad"
    try:
        pod = api("POST", "/pods", {"pod_id": pid})
        slot_rect = pod["slot"]["rect"]
        api("POST", f"/pods/{pid}/launch", {
            "exe": APPS["freecad"],
            "args": [],
            "wait_window_sec": 0,
        })
        wins = wait_windows(pid, timeout=30.0)
        time.sleep(5.0)
        wins = api("GET", f"/pods/{pid}/windows")
        p1, img1, nb1 = grab(pid, "freecad_1_initial.png")

        uia = api("POST", f"/pods/{pid}/uia", {"max_nodes": 250})

        # Focus & create new 3D document via Ctrl+N
        api("POST", f"/pods/{pid}/click", {"u": 0.5, "v": 0.5})
        time.sleep(0.3)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+n"})
        time.sleep(2.5)
        p2, img2, nb2 = grab(pid, "freecad_2_newdoc.png")
        wins2 = api("GET", f"/pods/{pid}/windows")

        results["freecad"] = {
            "slot": slot_rect,
            "confined": check_confined(wins2, slot_rect),
            "windows": [{"title": w["title"], "rect": w["rect"]} for w in wins2],
            "non_black": [nb1, nb2],
            "diff_pct": img_diff_pct(img1, img2),
            "uia_count": uia.get("count"),
            "uia_sample": [f"{e['ref']} {e['type']}:{e['name']}" for e in uia.get("elements", [])[:12]],
            "shots": [p1, p2],
        }
    except Exception as e:
        results["freecad"] = {"error": repr(e)}


def test_kicad(results: dict):
    pid = "pod_kicad"
    try:
        pod = api("POST", "/pods", {"pod_id": pid})
        slot_rect = pod["slot"]["rect"]
        api("POST", f"/pods/{pid}/launch", {
            "exe": APPS["kicad"],
            "args": [],
            "wait_window_sec": 0,
        })
        wins = wait_windows(pid, timeout=25.0)
        time.sleep(4.5)
        wins = api("GET", f"/pods/{pid}/windows")
        p1, img1, nb1 = grab(pid, "kicad_1_initial.png")

        uia = api("POST", f"/pods/{pid}/uia", {"max_nodes": 250})

        # Try clicking PCB Editor or Schematic Editor button if found via UIA, or press Ctrl+P / Ctrl+E
        clicked_ref = None
        for e in uia.get("elements", []):
            nm = e["name"].lower()
            if "pcb" in nm or "schematic" in nm or "電路" in nm or "配置" in nm:
                api("POST", f"/pods/{pid}/uia/act", {"ref": e["ref"]})
                clicked_ref = f"{e['ref']} ({e['name']})"
                break
        if not clicked_ref:
            api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+e"})
        time.sleep(3.5)
        p2, img2, nb2 = grab(pid, "kicad_2_after.png")
        wins2 = api("GET", f"/pods/{pid}/windows")

        results["kicad"] = {
            "slot": slot_rect,
            "confined": check_confined(wins2, slot_rect),
            "windows_before": [{"title": w["title"], "rect": w["rect"]} for w in wins],
            "windows_after": [{"title": w["title"], "rect": w["rect"]} for w in wins2],
            "non_black": [nb1, nb2],
            "diff_pct": img_diff_pct(img1, img2),
            "clicked_ref": clicked_ref,
            "uia_count": uia.get("count"),
            "uia_sample": [f"{e['ref']} {e['type']}:{e['name']}" for e in uia.get("elements", [])[:12]],
            "shots": [p1, p2],
        }
    except Exception as e:
        results["kicad"] = {"error": repr(e)}


def test_labview(results: dict):
    pid = "pod_labview"
    try:
        pod = api("POST", "/pods", {"pod_id": pid})
        slot_rect = pod["slot"]["rect"]
        api("POST", f"/pods/{pid}/launch", {
            "exe": APPS["labview"],
            "args": [],
            "wait_window_sec": 0,
        })
        wins = wait_windows(pid, timeout=35.0)
        time.sleep(6.0)
        wins = api("GET", f"/pods/{pid}/windows")
        p1, img1, nb1 = grab(pid, "labview_1_initial.png")

        uia = api("POST", f"/pods/{pid}/uia", {"max_nodes": 200})

        # Click window & try Ctrl+N (New VI: Front Panel + Block Diagram!)
        api("POST", f"/pods/{pid}/click", {"u": 0.5, "v": 0.5})
        time.sleep(0.3)
        api("POST", f"/pods/{pid}/hotkey", {"combo": "ctrl+n"})
        time.sleep(3.0)
        p2, img2, nb2 = grab(pid, "labview_2_after_ctrln.png")
        wins2 = api("GET", f"/pods/{pid}/windows")

        results["labview"] = {
            "slot": slot_rect,
            "confined": check_confined(wins2, slot_rect),
            "windows_before": [{"title": w["title"], "rect": w["rect"]} for w in wins],
            "windows_after": [{"title": w["title"], "rect": w["rect"]} for w in wins2],
            "non_black": [nb1, nb2],
            "diff_pct": img_diff_pct(img1, img2),
            "uia_count": uia.get("count"),
            "uia_sample": [f"{e['ref']} {e['type']}:{e['name']}" for e in uia.get("elements", [])[:12]],
            "shots": [p1, p2],
        }
    except Exception as e:
        results["labview"] = {"error": repr(e)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, choices=[1, 2, 3], required=True)
    args = ap.parse_args()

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
        else:
            raise RuntimeError("Daemon failed to start")

        batch_map = {
            1: (test_firefox, test_vscode),
            2: (test_blender, test_freecad),
            3: (test_kicad, test_labview),
        }
        fn1, fn2 = batch_map[args.batch]
        results = {}
        t1 = threading.Thread(target=fn1, args=(results,))
        t2 = threading.Thread(target=fn2, args=(results,))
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
