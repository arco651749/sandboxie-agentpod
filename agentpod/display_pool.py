"""
Static Virtual Monitor Pool & Logical Tile Slot Allocator (Amyuni usbmmidd_v2).
Supports both 1-Pod-per-Monitor and Logical Tile Slicing (e.g., 2x2 tiles on a 4K virtual display),
allowing up to 8-16 concurrent non-overlapping AgentPods without hot-plugging displays mid-run.
"""
from dataclasses import dataclass
import ctypes
from ctypes import wintypes
import threading
import time


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


GUID_DEVINTERFACE_USBMMIDD = GUID(
    0xB5FFD75F,
    0xDA40,
    0x4353,
    (ctypes.c_ubyte * 8)(0x8F, 0xF8, 0xB6, 0xDA, 0xF6, 0xF1, 0xD8, 0xCA),
)

DIGCF_PRESENT = 0x00000002
DIGCF_DEVICEINTERFACE = 0x00000010
IOCTL_PLUG_MONITOR = 0x23340C
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
DISPLAY_DEVICE_ACTIVE = 0x00000001
DISPLAY_DEVICE_PRIMARY_DEVICE = 0x00000004


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", wintypes.DWORD),
        ("Reserved", ctypes.c_size_t),
    ]


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("DeviceName", wintypes.WCHAR * 32),
        ("DeviceString", wintypes.WCHAR * 128),
        ("StateFlags", wintypes.DWORD),
        ("DeviceID", wintypes.WCHAR * 128),
        ("DeviceKey", wintypes.WCHAR * 128),
    ]


class POINTL(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD),
        ("dmPosition", POINTL),
        ("dmDisplayOrientation", wintypes.DWORD),
        ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD),
        ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD),
        ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD),
        ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD),
    ]


_setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)

_setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
_setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
_setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID), wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)
]
_setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
_setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
    ctypes.c_void_p, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p,
    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
]
_setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
_setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]

_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE
]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.DeviceIoControl.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
]
_kernel32.DeviceIoControl.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

_user32.EnumDisplayDevicesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DISPLAY_DEVICEW), wintypes.DWORD]
_user32.EnumDisplayDevicesW.restype = wintypes.BOOL
_user32.EnumDisplaySettingsW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DEVMODEW)]
_user32.EnumDisplaySettingsW.restype = wintypes.BOOL
_user32.ChangeDisplaySettingsExW.argtypes = [
    wintypes.LPCWSTR, ctypes.POINTER(DEVMODEW), wintypes.HWND, wintypes.DWORD, ctypes.c_void_p
]
_user32.ChangeDisplaySettingsExW.restype = wintypes.LONG
_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
)
_user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), _MONITORENUMPROC, wintypes.LPARAM]
_user32.EnumDisplayMonitors.restype = wintypes.BOOL
_user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFOEXW)]
_user32.GetMonitorInfoW.restype = wintypes.BOOL

CDS_UPDATEREGISTRY = 0x00000001
CDS_GLOBAL = 0x00000008
CDS_NORESET = 0x10000000
DM_POSITION = 0x00000020


_usbmmidd_lock = threading.Lock()


def arrange_virtual_monitors_diagonal(overlap_px: int = 80) -> list[dict]:
    """
    Place virtual monitors diagonally above-right of all physical displays
    (x = max physical right edge, y = -first_h + overlap_px) so windows on any
    physical monitor never spill over into AgentPod virtual monitors.
    """
    displays = list_active_displays()
    physicals = [d for d in displays if not d["is_virtual"]]
    virtuals = [d for d in displays if d["is_virtual"] and not d["primary"]]
    if not physicals or not virtuals:
        return displays

    cur_x = max(d["x"] + d["w"] for d in physicals)
    base_y = -virtuals[0]["h"] + overlap_px
    changed = False

    for vd in virtuals:
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if not _user32.EnumDisplaySettingsW(vd["name"], ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
            continue
        dm.dmFields = DM_POSITION
        dm.dmPosition.x = cur_x
        dm.dmPosition.y = base_y
        if _user32.ChangeDisplaySettingsExW(
            vd["name"], ctypes.byref(dm), None, CDS_UPDATEREGISTRY | CDS_GLOBAL | CDS_NORESET, None
        ) == 0:
            changed = True
        cur_x += vd["w"]

    if changed:
        _user32.ChangeDisplaySettingsExW(None, None, None, 0, None)
        time.sleep(0.5)
    return list_active_displays()


@dataclass
class TileSlot:
    slot_id: str
    monitor_name: str
    x: int
    y: int
    w: int
    h: int
    assigned_pod: str | None = None

    def rect(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.w, self.h)

    def to_dict(self) -> dict:
        return {
            "slot_id": self.slot_id,
            "monitor_name": self.monitor_name,
            "rect": [self.x, self.y, self.w, self.h],
            "assigned_pod": self.assigned_pod,
        }


def _get_monitor_work_rects() -> dict[str, tuple[tuple[int, int, int, int], tuple[int, int, int, int]]]:
    """Return {DEVICE_NAME_UPPER: ((mx, my, mw, mh), (wx, wy, ww, wh))} from EnumDisplayMonitors/rcWork."""
    result: dict[str, tuple[tuple[int, int, int, int], tuple[int, int, int, int]]] = {}

    def _cb(hmon, _hdc, _lprect, _lparam):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        if _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            m, w = mi.rcMonitor, mi.rcWork
            mw = max(1, m.right - m.left)
            mh = max(1, m.bottom - m.top)
            ww = max(1, w.right - w.left)
            wh = max(1, w.bottom - w.top)
            result[mi.szDevice.upper()] = ((m.left, m.top, mw, mh), (w.left, w.top, ww, wh))
        return True

    try:
        _user32.EnumDisplayMonitors(None, None, _MONITORENUMPROC(_cb), 0)
    except Exception:
        pass
    return result


def list_active_displays() -> list[dict]:
    work_map = _get_monitor_work_rects()
    displays = []
    idx = 0
    while True:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        if not _user32.EnumDisplayDevicesW(None, idx, ctypes.byref(dd), 0):
            break
        idx += 1
        if not (dd.StateFlags & DISPLAY_DEVICE_ACTIVE):
            continue
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if not _user32.EnumDisplaySettingsW(dd.DeviceName, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
            continue
        px, py = int(dm.dmPosition.x), int(dm.dmPosition.y)
        pw, ph = int(dm.dmPelsWidth), int(dm.dmPelsHeight)
        wx, wy, ww, wh = px, py, pw, ph
        wm = work_map.get(dd.DeviceName.upper())
        if wm is not None:
            (mx, my, mw, mh), (rx, ry, rw, rh) = wm
            sx = pw / mw if mw > 0 else 1.0
            sy = ph / mh if mh > 0 else 1.0
            wx = px + int(round((rx - mx) * sx))
            wy = py + int(round((ry - my) * sy))
            ww = max(1, min(pw - (wx - px), int(round(rw * sx))))
            wh = max(1, min(ph - (wy - py), int(round(rh * sy))))
        displays.append({
            "name": dd.DeviceName,
            "adapter": dd.DeviceString,
            "primary": bool(dd.StateFlags & DISPLAY_DEVICE_PRIMARY_DEVICE),
            "is_virtual": ("USB Mobile Monitor" in dd.DeviceString) or ("Virtual" in dd.DeviceString),
            "x": px,
            "y": py,
            "w": pw,
            "h": ph,
            "work_x": wx,
            "work_y": wy,
            "work_w": ww,
            "work_h": wh,
        })
    return displays


def _find_usbmmidd_device_path() -> str:
    hdev = _setupapi.SetupDiGetClassDevsW(
        ctypes.byref(GUID_DEVINTERFACE_USBMMIDD), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if not hdev or hdev == INVALID_HANDLE_VALUE:
        raise RuntimeError("usbmmidd driver not found")
    try:
        ifdata = SP_DEVICE_INTERFACE_DATA()
        ifdata.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
        if not _setupapi.SetupDiEnumDeviceInterfaces(
            hdev, None, ctypes.byref(GUID_DEVINTERFACE_USBMMIDD), 0, ctypes.byref(ifdata)
        ):
            raise RuntimeError("usbmmidd interface not found")
        req_size = wintypes.DWORD(0)
        _setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(ifdata), None, 0, ctypes.byref(req_size), None)
        buf = ctypes.create_string_buffer(req_size.value)
        ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0] = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
        if not _setupapi.SetupDiGetDeviceInterfaceDetailW(
            hdev, ctypes.byref(ifdata), buf, req_size.value, None, None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.wstring_at(ctypes.addressof(buf) + 4)
    finally:
        _setupapi.SetupDiDestroyDeviceInfoList(hdev)


def send_plug_ioctl(plug_in: bool):
    path = _find_usbmmidd_device_path()
    h = _kernel32.CreateFileW(
        path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
        None, OPEN_EXISTING, 0, None
    )
    if h == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        in_buf = (ctypes.c_ubyte * 4)(0x10 if plug_in else 0x00, 0x00, 0x00, 0x00)
        returned = wintypes.DWORD(0)
        if not _kernel32.DeviceIoControl(h, IOCTL_PLUG_MONITOR, in_buf, 4, None, 0, ctypes.byref(returned), None):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _kernel32.CloseHandle(h)


def ensure_virtual_monitors(target_count: int) -> list[dict]:
    """Ensure at least target_count (0..4) virtual monitors are mounted via usbmmidd_v2 without overshoot."""
    target_count = max(0, min(4, target_count))
    with _usbmmidd_lock:
        for _ in range(8):
            cur = [d for d in list_active_displays() if d["is_virtual"] and not d["primary"]]
            cur_n = len(cur)
            if cur_n == target_count:
                break
            send_plug_ioctl(cur_n < target_count)
            # Poll up to 3.0s for Windows WDDM to finish mounting/unmounting before issuing another IOCTL
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                time.sleep(0.2)
                now_n = len([d for d in list_active_displays() if d["is_virtual"] and not d["primary"]])
                if now_n != cur_n:
                    break
        return [d for d in list_active_displays() if d["is_virtual"] and not d["primary"]]


class DisplayPool:
    """
    Manages non-overlapping Virtual Monitor & Logical Tile slots.
    Updates existing TileSlot instances in-place by stable (monitor_name, row, col) key so
    running Pods never hold stale coordinates if a virtual display moves or resizes.
    """

    def __init__(self, min_tile_w: int = 1280, min_tile_h: int = 720, auto_mount: int = 0, on_slot_moved=None):
        self._lock = threading.RLock()
        self.min_tile_w = min_tile_w
        self.min_tile_h = min_tile_h
        self.on_slot_moved = on_slot_moved
        self.slots: list[TileSlot] = []
        self._slot_by_key: dict[tuple[str, int, int], TileSlot] = {}
        if auto_mount > 0:
            ensure_virtual_monitors(auto_mount)
        self.refresh()

    def refresh(self) -> list[TileSlot]:
        with self._lock:
            virtuals = [d for d in list_active_displays() if d["is_virtual"] and not d["primary"]]
            # Sort deterministically by virtual desktop position so existing leftmost monitors
            # keep stable M1/M2/... slot IDs even when WDDM renumbers DISPLAY6 -> DISPLAY7.
            virtuals.sort(key=lambda d: (d["x"], d["y"], d["name"]))
            old_by_slot_id = {s.slot_id: s for s in self.slots}
            reused_ids: set[int] = set()
            new_slots: list[TileSlot] = []
            new_by_key: dict[tuple[str, int, int], TileSlot] = {}
            moved_notifications: list[tuple[str, TileSlot]] = []

            for m_idx, mon in enumerate(virtuals, start=1):
                wx = mon.get("work_x", mon["x"])
                wy = mon.get("work_y", mon["y"])
                ww = mon.get("work_w", mon["w"])
                wh = mon.get("work_h", mon["h"])
                cols = max(1, min(2, ww // self.min_tile_w))
                rows = max(1, min(2, wh // self.min_tile_h))
                tw = ww // cols
                th = wh // rows
                mon_key = mon["name"].upper()
                for r in range(rows):
                    for c in range(cols):
                        slot_id = f"M{m_idx}_T{r}{c}"
                        nx = wx + c * tw
                        ny = wy + r * th
                        key = (mon_key, r, c)
                        existing = self._slot_by_key.get(key)
                        if existing is None or id(existing) in reused_ids:
                            cand = old_by_slot_id.get(slot_id)
                            existing = cand if (cand is not None and id(cand) not in reused_ids) else None
                        if existing is not None:
                            reused_ids.add(id(existing))
                            changed = (
                                existing.monitor_name != mon["name"]
                                or existing.x != nx
                                or existing.y != ny
                                or existing.w != tw
                                or existing.h != th
                            )
                            existing.slot_id = slot_id
                            existing.monitor_name = mon["name"]
                            existing.x = nx
                            existing.y = ny
                            existing.w = tw
                            existing.h = th
                            slot_obj = existing
                            if changed and existing.assigned_pod:
                                moved_notifications.append((existing.assigned_pod, existing))
                        else:
                            slot_obj = TileSlot(
                                slot_id=slot_id,
                                monitor_name=mon["name"],
                                x=nx,
                                y=ny,
                                w=tw,
                                h=th,
                                assigned_pod=None,
                            )
                        new_slots.append(slot_obj)
                        new_by_key[key] = slot_obj
            self.slots = new_slots
            self._slot_by_key = new_by_key
            snap = list(self.slots)

        if self.on_slot_moved:
            for pod_id, slot_obj in moved_notifications:
                try:
                    self.on_slot_moved(pod_id, slot_obj)
                except Exception:
                    pass
        return snap

    def allocate(self, pod_id: str, preferred_slot: str | None = None) -> TileSlot:
        with self._lock:
            # Always sync live monitor coordinates (e.g., if Windows or Desktop Cockpit moved a virtual monitor)
            self.refresh()
            # Reuse if already assigned to this pod
            for s in self.slots:
                if s.assigned_pod == pod_id:
                    return s
            if preferred_slot:
                for s in self.slots:
                    if s.slot_id == preferred_slot and s.assigned_pod is None:
                        s.assigned_pod = pod_id
                        return s
            for s in self.slots:
                if s.assigned_pod is None:
                    s.assigned_pod = pod_id
                    return s

            # No free slots (e.g. fresh Windows reboot with 0 virtual monitors, or all current slots busy):
            # auto-mount one additional usbmmidd virtual display (up to 4) and arrange diagonally!
            try:
                cur_virtuals = [d for d in list_active_displays() if d["is_virtual"] and not d["primary"]]
                if len(cur_virtuals) < 4:
                    ensure_virtual_monitors(len(cur_virtuals) + 1)
                    arrange_virtual_monitors_diagonal()
                    time.sleep(0.8)
                    self.refresh()
                    for s in self.slots:
                        if s.assigned_pod is None:
                            s.assigned_pod = pod_id
                            return s
            except Exception as e:
                print(f"[AgentPod DisplayPool] Auto-mount virtual monitor skipped/failed: {e}")

            raise RuntimeError(
                f"No free Virtual Monitor / Tile slots available (total={len(self.slots)}). "
                "Mount more virtual monitors or destroy idle Pods."
            )

    def release(self, pod_id: str):
        with self._lock:
            for s in self.slots:
                if s.assigned_pod == pod_id:
                    s.assigned_pod = None

    def status(self) -> list[dict]:
        with self._lock:
            return [s.to_dict() for s in self.slots]
