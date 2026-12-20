"""
Multi-Agent PodManager: orchestrates Sandboxie Box pool + Virtual Monitor Tile pool.
Discovers all AgentPod-enabled boxes from C:\\Windows\\Sandboxie.ini and binds each
AgentPod to 1 exclusive Box + 1 exclusive non-overlapping Virtual Monitor / Tile Slot.
"""
import os
import re
import threading

from .display_pool import DisplayPool, ensure_virtual_monitors, list_active_displays
from .host_pod import HostPod
from .pod import AgentPod

SANDBOXIE_INI_PATH = r"C:\Windows\Sandboxie.ini"


def discover_agentpod_boxes(ini_path: str = SANDBOXIE_INI_PATH) -> list[str]:
    """Parse Sandboxie.ini (UTF-16LE or UTF-8) and return all box names with AgentPod=y."""
    if not os.path.exists(ini_path):
        return []
    raw = open(ini_path, "rb").read()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        text = raw.decode("utf-16", errors="ignore")
    else:
        text = raw.decode("utf-8", errors="ignore")

    boxes: list[str] = []
    cur_section = None
    cur_enabled = True
    cur_agentpod = False

    def flush():
        if cur_section and cur_enabled and cur_agentpod:
            boxes.append(cur_section)

    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith(";"):
            continue
        m = re.match(r"^\[(.+?)\]$", s)
        if m:
            flush()
            cur_section = m.group(1).strip()
            cur_enabled = True
            cur_agentpod = False
            continue
        if "=" in s and cur_section:
            k, v = s.split("=", 1)
            kl, vl = k.strip().lower(), v.strip().lower()
            if kl == "enabled":
                cur_enabled = vl in ("y", "yes", "1", "true")
            elif kl == "agentpod":
                cur_agentpod = vl in ("y", "yes", "1", "true")
    flush()
    return boxes


_SAFE_POD_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class PodManager:
    """Thread-safe pool orchestrator for N concurrent AgentPods."""

    def __init__(
        self,
        min_tile_w: int = 1280,
        min_tile_h: int = 720,
        auto_mount_monitors: int = 0,
        ini_path: str = SANDBOXIE_INI_PATH,
    ):
        self._lock = threading.RLock()
        self.ini_path = ini_path
        self.display_pool = DisplayPool(
            min_tile_w=min_tile_w,
            min_tile_h=min_tile_h,
            auto_mount=auto_mount_monitors,
            on_slot_moved=self._sync_pod_slot_shm,
        )
        self._pods: dict[str, AgentPod | HostPod] = {}
        self._box_to_pod: dict[str, str] = {}
        self._terminating_boxes: set[str] = set()
        self._host_pod_id: str | None = None

    def _sync_pod_slot_shm(self, pod_id: str, slot):
        with self._lock:
            pod = self._pods.get(pod_id)
        if pod is not None and getattr(pod, "mode", "pod") == "pod":
            try:
                from .shm import HWND_TOP, SWP_NOACTIVATE, user32
                SW_SHOWNOACTIVATE = 4
                with pod._lock:
                    if not pod._closed:
                        sx, sy, sw, sh = slot.rect()
                        pod.shm_plane.set_monitor_rect((sx, sy, sw, sh))
                        for w in pod.list_windows():
                            hwnd = w["hwnd_int"]
                            if user32.IsIconic(hwnd) or w["rect"][0] <= -30000:
                                user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                                user32.SetWindowPos(hwnd, HWND_TOP, sx, sy, sw, sh, SWP_NOACTIVATE)
            except Exception:
                pass

    def available_boxes(self) -> list[str]:
        return discover_agentpod_boxes(self.ini_path)

    def pool_status(self) -> dict:
        with self._lock:
            boxes = self.available_boxes()
            return {
                "boxes_total": boxes,
                "boxes_in_use": dict(self._box_to_pod),
                "boxes_free": [b for b in boxes if b not in self._box_to_pod],
                "slots": self.display_pool.status(),
                "active_pods": list(self._pods.keys()),
                "host_active": self._host_pod_id is not None,
                "host_pod_id": self._host_pod_id,
                "displays": list_active_displays(),
            }

    def mount_monitors(self, count: int) -> dict:
        with self._lock:
            ensure_virtual_monitors(count)
            slots = self.display_pool.refresh()
            return {"ok": True, "slots": [s.to_dict() for s in slots]}

    def create_pod(
        self,
        pod_id: str | None = None,
        preferred_box: str | None = None,
        preferred_slot: str | None = None,
        hide_taskbar: bool = True,
        mode: str = "pod",
        monitor: str | None = None,
    ) -> AgentPod | HostPod:
        mode_norm = (mode or "pod").strip().lower()
        if mode_norm not in ("pod", "host"):
            raise ValueError(f"Invalid mode {mode!r}; must be 'pod' or 'host'")

        with self._lock:
            if pod_id is not None:
                if not isinstance(pod_id, str) or not _SAFE_POD_ID_RE.match(pod_id):
                    raise ValueError(f"Invalid pod_id {pod_id!r}; allowed: [A-Za-z0-9._-] (1..64)")
                if pod_id in self._pods:
                    return self._pods[pod_id]

            if mode_norm == "host":
                if self._host_pod_id is not None and self._host_pod_id in self._pods:
                    if pod_id is None or pod_id == self._host_pod_id:
                        return self._pods[self._host_pod_id]
                    raise RuntimeError(
                        f"Only 1 Host Mode session can be active at a time (already active: {self._host_pod_id!r})."
                    )
                pid = pod_id or "host"
                if pid in self._pods:
                    raise RuntimeError(f"Pod ID {pid!r} is already in use")
                reserved_slot = None
                if monitor and monitor.strip().lower() == "virtual":
                    reserved_slot = self.display_pool.allocate(pid, preferred_slot=preferred_slot)
                try:
                    host_pod = HostPod(pod_id=pid, monitor=monitor, slot=reserved_slot)
                except Exception:
                    if reserved_slot is not None:
                        self.display_pool.release(pid)
                    raise
                self._pods[pid] = host_pod
                self._host_pod_id = pid
                return host_pod

            boxes = self.available_boxes()
            if not boxes:
                raise RuntimeError(
                    f"No AgentPod=y boxes configured in {self.ini_path}. "
                    "Run deploy_sbiedll.ps1 to provision AgentPod boxes."
                )

            # Choose an unused Sandboxie Box (never pick boxes currently terminating)
            busy_boxes = set(self._box_to_pod.keys()) | self._terminating_boxes
            chosen_box = None
            if preferred_box:
                if preferred_box not in boxes:
                    raise ValueError(f"Box {preferred_box!r} not configured with AgentPod=y")
                if preferred_box in busy_boxes:
                    raise RuntimeError(f"Box {preferred_box!r} is already allocated or terminating")
                chosen_box = preferred_box
            else:
                for b in boxes:
                    if b not in busy_boxes:
                        chosen_box = b
                        break
            if not chosen_box:
                raise RuntimeError(
                    f"All {len(boxes)} configured AgentPod boxes are in use: {list(self._box_to_pod.keys())}"
                )

            pid = pod_id or chosen_box.lower()
            slot = self.display_pool.allocate(pid, preferred_slot=preferred_slot)
            try:
                pod = AgentPod(pod_id=pid, box_name=chosen_box, slot=slot, hide_taskbar=hide_taskbar)
                # Ensure a clean slate free of zombie windows from any previous abrupt crash
                pod.terminate(clean_files=False)
            except Exception:
                self.display_pool.release(pid)
                raise

            self._pods[pid] = pod
            self._box_to_pod[chosen_box] = pid
            return pod

    def get_pod(self, pod_id: str) -> AgentPod:
        with self._lock:
            if pod_id not in self._pods:
                raise KeyError(f"Pod {pod_id!r} does not exist. Active pods: {list(self._pods.keys())}")
            return self._pods[pod_id]

    def list_pods(self) -> list[dict]:
        with self._lock:
            pods = list(self._pods.values())
        out = []
        for p in pods:
            try:
                out.append(p.info())
            except RuntimeError:
                # Pod closed concurrently during teardown
                pass
        return out

    def destroy_pod(self, pod_id: str, clean_files: bool = False) -> dict:
        with self._lock:
            pod = self._pods.pop(pod_id, None)
            if not pod:
                return {"ok": False, "error": f"Pod {pod_id!r} not found"}
            is_host = getattr(pod, "mode", "pod") == "host"
            if is_host:
                if self._host_pod_id == pod_id:
                    self._host_pod_id = None
            else:
                # Keep box & slot reserved in terminating state until pod.close() finishes
                self._terminating_boxes.add(pod.box_name)
        try:
            if is_host:
                pod.close(terminate_apps=False, clean_files=False)
            else:
                pod.close(terminate_apps=True, clean_files=clean_files)
        finally:
            with self._lock:
                if not is_host:
                    self._box_to_pod.pop(pod.box_name, None)
                    self._terminating_boxes.discard(pod.box_name)
                self.display_pool.release(pod_id)
        return {
            "ok": True,
            "pod_id": pod_id,
            "mode": "host" if is_host else "pod",
            "box_name": pod.box_name,
            "cleaned_files": False if is_host else clean_files,
        }

    def destroy_all(self, clean_files: bool = False) -> dict:
        with self._lock:
            ids = list(self._pods.keys())
        results = [self.destroy_pod(pid, clean_files=clean_files) for pid in ids]
        return {"ok": True, "destroyed": results}
