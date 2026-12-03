"""
Live Verification & Benchmark for AgentPod Native C++ UIA Engine (agentpod_uia.dll),
Visual Memory Diff (compute_uia_diff), and Set-of-Mark (SoM) Screenshot Overlay.
"""
import io
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image
from agentpod.auth import load_token
from agentpod.uia_engine import PodUiaSession, compute_uia_diff, draw_som_overlay


def main():
    tok = load_token(48380)
    assert tok, "Daemon token for 48380 not found"

    req = urllib.request.Request(
        "http://127.0.0.1:48380/pods/chrome_live",
        headers={"Authorization": f"Bearer {tok}"},
    )
    pod_info = json.loads(urllib.request.urlopen(req, timeout=10).read().decode("utf-8"))
    wins = pod_info["windows"]
    assert wins, "No open windows in chrome_live"
    hwnd = wins[0]["hwnd_int"]
    mon_rect = tuple(pod_info["slot"]["rect"])

    sess = PodUiaSession()
    assert sess.available, "agentpod_uia.dll failed to load!"

    # 1. Benchmark native C++ CUIAutomation8 + IUIAutomationCacheRequest snapshot
    t0 = time.perf_counter()
    snap1 = sess.snapshot(hwnd, mon_rect, max_elements=150)
    dt_ms = (time.perf_counter() - t0) * 1000.0
    assert snap1 and snap1["ok"], f"Snapshot failed: {snap1}"
    print(
        f"[1/4] NATIVE UIA: engine={snap1['engine']}, elapsed_cpp={snap1['elapsed_ms']}ms, "
        f"total_py={dt_ms:.1f}ms, scanned={snap1['scanned']}, kept={snap1['count']}"
    )
    for el in snap1["elements"][:45]:
        extra = {k: el[k] for k in ("value", "toggle", "expand", "automation_id") if k in el}
        print(
            f"  {el['ref']:>4} [{el['type']:<10}] ({el['u']:.3f},{el['v']:.3f}) "
            f"{el['name'][:52]!r} {extra if extra else ''}"
        )

    # Verify we penetrated PAST Chrome's toolbar into the Google webpage DOM!
    web_names = [e["name"].lower() for e in snap1["elements"]]
    penetrated = any(
        any(kw in nm for kw in ("search", "gmail", "images", "lucky", "搜尋", "圖片"))
        for nm in web_names
    )
    assert penetrated, f"Native UIA did not penetrate into Google webpage DOM! Elements: {web_names}"
    print("  OK: Penetrated past Chrome wrapper into live Google webpage DOM!")

    # 2. Generate Set-of-Mark (SoM) annotated screenshot
    sreq = urllib.request.Request(
        "http://127.0.0.1:48380/pods/chrome_live/screenshot?format=PNG&max_width=1920&raw=1",
        headers={"Authorization": f"Bearer {tok}"},
    )
    img_bytes = urllib.request.urlopen(sreq, timeout=10).read()
    img = Image.open(io.BytesIO(img_bytes))
    som_img = draw_som_overlay(img, snap1["elements"], mon_rect)
    out_path = Path(
        r"D:\Users\arco0\.gemini\antigravity\brain\0c348a80-85d7-4db5-af05-a814f8a03273\scratch\chrome_som_live.png"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    som_img.save(out_path)
    print(f"[2/4] OK: Saved Set-of-Mark (SoM) annotated screenshot ({len(snap1['elements'])} badges) -> {out_path}")

    # 3. Verify Visual Memory diff (unchanged + simulated dialog/value change)
    snap2 = sess.snapshot(hwnd, mon_rect, max_elements=150)
    diff_same = compute_uia_diff(snap1, snap2, wins, wins)
    assert diff_same["ok"] is True
    print(
        f"[3/4] OK: Visual Memory diff (steady state) -> has_changes={diff_same['has_changes']}, "
        f"added={diff_same['added_count']}, removed={diff_same['removed_count']}, changed={diff_same['changed_count']}"
    )

    # Simulate a #32770 popup dialog + value change to prove diff catches both
    fake_wins = list(wins) + [{"hwnd": "0x99999", "class": "#32770", "title": "Save As"}]
    fake_snap = json.loads(json.dumps(snap2))
    if fake_snap["elements"]:
        fake_snap["elements"][0]["value"] = "NEW_VALUE_TEST"
    diff_chg = compute_uia_diff(snap1, fake_snap, wins, fake_wins)
    assert len(diff_chg["new_dialogs"]) == 1 and diff_chg["changed_count"] >= 1
    print(
        f"  OK: Visual Memory diff detected new #32770 dialog ({diff_chg['new_dialogs'][0]['title']!r}) "
        f"and {diff_chg['changed_count']} state change(s)!"
    )

    # 4. Test filter query on native UIA
    t1 = time.perf_counter()
    snap_filt = sess.snapshot(hwnd, mon_rect, filter_text="google", max_elements=50)
    dt_f = (time.perf_counter() - t1) * 1000.0
    print(f"[4/4] OK: Filtered snapshot('google') -> {snap_filt['count']} match(es) in {dt_f:.1f}ms")
    for el in snap_filt["elements"][:10]:
        print(f"  {el['ref']:>4} [{el['type']:<10}] ({el['u']:.3f},{el['v']:.3f}) {el['name'][:52]!r}")

    sess.close()
    print("\nALL NATIVE UIA + VISUAL MEMORY DIFF + SOM TESTS PASSED!")


if __name__ == "__main__":
    main()
