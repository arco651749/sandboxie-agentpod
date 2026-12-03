"""
AgentPod Native C++ UIA Engine Wrapper, Visual Memory Diff, and Set-of-Mark (SoM) Overlay.
- Loads agentpod/native/agentpod_uia.dll (CUIAutomation8 + IUIAutomationCacheRequest + Web Wrapper Skip).
- Provides per-Pod PodUiaSession for O(1) dual-track Pattern actions (Invoke/Value/Toggle/Expand/Select).
- Computes compact Visual Memory diffs (new #32770 dialogs, added/removed @Refs, state transitions).
- Draws crisp high-contrast @1..@N Set-of-Mark bounding-box overlays onto PIL screenshots.
"""
from __future__ import annotations

import ctypes
import json
import threading
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

APUIA_OK            =  1
APUIA_FALLBACK      =  0
APUIA_ERR_INVALID   = -2
APUIA_ERR_FAILED    = -3
APUIA_ERR_BUF_SMALL = -4

_dll_lock = threading.Lock()
_dll_loaded = False
_uia_dll: Optional[ctypes.WinDLL] = None


def _get_uia_dll() -> Optional[ctypes.WinDLL]:
    global _dll_loaded, _uia_dll
    if _dll_loaded:
        return _uia_dll
    with _dll_lock:
        if _dll_loaded:
            return _uia_dll
        dll_path = Path(__file__).resolve().parent / "native" / "agentpod_uia.dll"
        if dll_path.is_file():
            try:
                dll = ctypes.WinDLL(str(dll_path))
                dll.uia_session_create.argtypes = []
                dll.uia_session_create.restype = ctypes.c_void_p
                dll.uia_session_destroy.argtypes = [ctypes.c_void_p]
                dll.uia_session_destroy.restype = None
                dll.uia_snapshot_json.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_uint64,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_char_p,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_char_p,
                    ctypes.c_int,
                    ctypes.POINTER(ctypes.c_int),
                ]
                dll.uia_snapshot_json.restype = ctypes.c_int
                dll.uia_act_ref.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_int,
                    ctypes.c_char_p,
                    ctypes.c_char_p,
                    ctypes.c_int,
                ]
                dll.uia_act_ref.restype = ctypes.c_int
                dll.uia_fill_ref.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_int,
                    ctypes.c_char_p,
                    ctypes.c_char_p,
                    ctypes.c_int,
                ]
                dll.uia_fill_ref.restype = ctypes.c_int
                _uia_dll = dll
            except Exception as e:
                print(f"[AgentPod UIA] Failed to load {dll_path}: {e}")
                _uia_dll = None
        _dll_loaded = True
        return _uia_dll


def native_uia_available() -> bool:
    return _get_uia_dll() is not None


def _parse_ref_index(ref: str) -> int:
    s = (ref or "").strip()
    if s.startswith("@"):
        s = s[1:]
    if not s.isdigit():
        return -1
    idx = int(s)
    return idx if idx > 0 else -1


class PodUiaSession:
    """Thread-safe native UIA session owned by one AgentPod instance."""

    def __init__(self):
        self._lock = threading.Lock()
        self._closed = False
        self._dll = _get_uia_dll()
        self._handle: Optional[int] = None
        if self._dll is not None:
            h = self._dll.uia_session_create()
            self._handle = int(h) if h else None

    @property
    def available(self) -> bool:
        return self._dll is not None and self._handle is not None and not self._closed

    def snapshot(
        self,
        root_hwnd: int,
        mon_rect: tuple[int, int, int, int],
        filter_text: Optional[str] = None,
        max_elements: int = 200,
        include_text: bool = False,
    ) -> Optional[dict]:
        with self._lock:
            if self._closed or not self._dll or not self._handle:
                return None
            h = self._handle
            dll = self._dll

            mx, my, mw, mh = mon_rect
            filt_b = filter_text.encode("utf-8") if filter_text else None
            cap = 256 * 1024
            buf = ctypes.create_string_buffer(cap)
            out_len = ctypes.c_int(0)

            rc = dll.uia_snapshot_json(
                h,
                ctypes.c_uint64(int(root_hwnd)),
                int(mx),
                int(my),
                int(mw),
                int(mh),
                filt_b,
                int(max_elements),
                1 if include_text else 0,
                buf,
                cap,
                ctypes.byref(out_len),
            )
            if rc == APUIA_ERR_BUF_SMALL and out_len.value > cap:
                cap = out_len.value + 16384
                buf = ctypes.create_string_buffer(cap)
                rc = dll.uia_snapshot_json(
                    h,
                    ctypes.c_uint64(int(root_hwnd)),
                    int(mx),
                    int(my),
                    int(mw),
                    int(mh),
                    filt_b,
                    int(max_elements),
                    1 if include_text else 0,
                    buf,
                    cap,
                    ctypes.byref(out_len),
                )
            if rc != APUIA_OK or out_len.value <= 0:
                return None
            raw = ctypes.string_at(ctypes.addressof(buf), out_len.value)
            return json.loads(raw.decode("utf-8"))

    def act_ref(self, ref: str, mode: str = "auto") -> tuple[bool, str]:
        idx = _parse_ref_index(ref)
        if idx <= 0:
            return False, ""
        with self._lock:
            if self._closed or not self._dll or not self._handle:
                return False, ""
            method_buf = ctypes.create_string_buffer(64)
            rc = self._dll.uia_act_ref(
                self._handle,
                idx,
                (mode or "auto").encode("utf-8"),
                method_buf,
                64,
            )
            method = method_buf.value.decode("utf-8", errors="ignore")
            return (rc == APUIA_OK), method

    def fill_ref(self, ref: str, text: str) -> tuple[bool, str]:
        idx = _parse_ref_index(ref)
        if idx <= 0:
            return False, ""
        with self._lock:
            if self._closed or not self._dll or not self._handle:
                return False, ""
            method_buf = ctypes.create_string_buffer(64)
            rc = self._dll.uia_fill_ref(
                self._handle,
                idx,
                text.encode("utf-8"),
                method_buf,
                64,
            )
            method = method_buf.value.decode("utf-8", errors="ignore")
            return (rc == APUIA_OK), method

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            h = self._handle
            self._handle = None
            if h and self._dll:
                try:
                    self._dll.uia_session_destroy(h)
                except Exception:
                    pass


def _element_key(el: dict) -> str:
    aid = el.get("automation_id") or ""
    name = el.get("name") or ""
    t = el.get("type") or ""
    rect = el.get("rect") or [0, 0, 0, 0]
    if aid:
        return f"{t}|id:{aid}"
    return f"{t}|nm:{name[:48]}|{rect[0] // 32},{rect[1] // 32}"


def compute_uia_diff(
    prev_snap: Optional[dict],
    curr_snap: dict,
    prev_windows: Optional[list[dict]] = None,
    curr_windows: Optional[list[dict]] = None,
) -> dict:
    """
    Visual Memory diff between previous and current UIA snapshots + window list.
    Highlights newly appeared #32770 / modal dialogs, added/removed @Refs, and state transitions.
    """
    prev_wins_by_hwnd = {w["hwnd"]: w for w in (prev_windows or [])}
    curr_wins_by_hwnd = {w["hwnd"]: w for w in (curr_windows or [])}

    new_windows = []
    new_dialogs = []
    for h, w in curr_wins_by_hwnd.items():
        if h not in prev_wins_by_hwnd:
            new_windows.append(w)
            cls = (w.get("class") or "").lower()
            if cls == "#32770" or "dialog" in cls:
                new_dialogs.append(w)

    closed_windows = [w for h, w in prev_wins_by_hwnd.items() if h not in curr_wins_by_hwnd]

    if not prev_snap:
        return {
            "ok": True,
            "baseline": True,
            "has_changes": True,
            "new_dialogs": new_dialogs,
            "new_windows": new_windows,
            "closed_windows": closed_windows,
            "added_count": len(curr_snap.get("elements") or []),
            "removed_count": 0,
            "changed_count": 0,
            "added": (curr_snap.get("elements") or [])[:60],
            "removed": [],
            "changed": [],
        }

    prev_els = {_element_key(e): e for e in (prev_snap.get("elements") or [])}
    curr_els = {_element_key(e): e for e in (curr_snap.get("elements") or [])}

    added = [e for k, e in curr_els.items() if k not in prev_els]
    removed = [
        {"type": e.get("type"), "name": e.get("name"), "prev_ref": e.get("ref")}
        for k, e in prev_els.items()
        if k not in curr_els
    ]
    changed = []
    tracked_fields = ("value", "toggle", "expand", "enabled", "selected", "name")
    for k, ce in curr_els.items():
        pe = prev_els.get(k)
        if not pe:
            continue
        deltas = {}
        for f in tracked_fields:
            pv = pe.get(f)
            cv = ce.get(f)
            if pv != cv:
                deltas[f] = {"before": pv, "after": cv}
        if deltas:
            changed.append({
                "ref": ce.get("ref"),
                "type": ce.get("type"),
                "name": ce.get("name"),
                "u": ce.get("u"),
                "v": ce.get("v"),
                "changes": deltas,
            })

    has_changes = bool(new_windows or closed_windows or added or removed or changed)
    return {
        "ok": True,
        "baseline": False,
        "has_changes": has_changes,
        "new_dialogs": new_dialogs,
        "new_windows": new_windows,
        "closed_windows": closed_windows,
        "added_count": len(added),
        "removed_count": len(removed),
        "changed_count": len(changed),
        "added": added[:80],
        "removed": removed[:40],
        "changed": changed[:60],
    }


_SOM_COLORS = {
    "Edit":        (0, 180, 255),   # Cyan-Blue
    "ComboBox":    (0, 180, 255),
    "Button":      (235, 55, 65),   # Crimson Red
    "SplitButton": (235, 55, 65),
    "Hyperlink":   (245, 145, 20),  # Amber Orange
    "CheckBox":    (30, 195, 95),   # Emerald Green
    "RadioButton": (30, 195, 95),
    "TabItem":     (165, 90, 245),  # Purple
    "MenuItem":    (220, 70, 190),  # Magenta
    "ListItem":    (70, 150, 240),  # Royal Blue
}


def draw_som_overlay(
    img: Image.Image,
    elements: list[dict],
    mon_rect: tuple[int, int, int, int],
) -> Image.Image:
    """
    Paint high-contrast Set-of-Mark (@1..@N) bounding boxes & badges onto a screenshot
    so VLMs can reference controls discretely without guessing floating-point (u, v) coords.
    """
    if not elements:
        return img

    out = img.copy()
    draw = ImageDraw.Draw(out)
    img_w, img_h = out.size
    mx, my, mw, mh = mon_rect
    sx = img_w / max(1.0, float(mw))
    sy = img_h / max(1.0, float(mh))

    try:
        font = ImageFont.truetype("arialbd.ttf", max(11, int(round(12 * (img_w / 1280.0)))))
    except Exception:
        font = ImageFont.load_default()

    occupied_badges: list[tuple[int, int, int, int]] = []

    for el in elements:
        rect = el.get("rect")
        ref = el.get("ref") or ""
        if not rect or len(rect) != 4 or not ref:
            continue
        x1 = max(0, min(img_w - 1, int(round((rect[0] - mx) * sx))))
        y1 = max(0, min(img_h - 1, int(round((rect[1] - my) * sy))))
        x2 = max(0, min(img_w - 1, int(round((rect[2] - mx) * sx))))
        y2 = max(0, min(img_h - 1, int(round((rect[3] - my) * sy))))
        if x2 - x1 < 4 or y2 - y1 < 4:
            continue

        color = _SOM_COLORS.get(el.get("type") or "", (235, 55, 65))
        draw.rectangle([x1, y1, x2, y2], outline=color, width=2)

        # Measure badge pill
        tb = draw.textbbox((0, 0), ref, font=font)
        tw = (tb[2] - tb[0]) + 8
        th = (tb[3] - tb[1]) + 4

        bx1 = x1
        by1 = y1 - th if y1 >= th else y1
        if bx1 + tw > img_w:
            bx1 = max(0, img_w - tw)
        if by1 + th > img_h:
            by1 = max(0, img_h - th)

        # Nudge badge slightly if colliding directly with an existing badge
        for _ in range(3):
            collides = any(
                not (bx1 + tw < ox1 or bx1 > ox2 or by1 + th < oy1 or by1 > oy2)
                for ox1, oy1, ox2, oy2 in occupied_badges
            )
            if not collides:
                break
            bx1 = min(img_w - tw, bx1 + tw + 2)

        occupied_badges.append((bx1, by1, bx1 + tw, by1 + th))
        draw.rectangle([bx1, by1, bx1 + tw, by1 + th], fill=color)
        draw.text((bx1 + 4, by1 + 1), ref, fill=(255, 255, 255), font=font)

    return out
