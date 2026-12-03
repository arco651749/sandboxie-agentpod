import sys
sys.stdout.reconfigure(encoding="utf-8")

import argparse
import ctypes
from ctypes import wintypes
import time

# Amyuni usbmmidd_v2 interface GUID: {b5ffd75f-da40-4353-8ff8-b6daf6f1d8ca}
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
IOCTL_PLUG_MONITOR = 0x23340C  # 2307084

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
CDS_UPDATEREGISTRY = 0x00000001
CDS_NORESET = 0x10000000
CDS_GLOBAL = 0x00000008
DM_POSITION = 0x00000020
DM_PELSWIDTH = 0x00080000
DM_PELSHEIGHT = 0x00100000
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


setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID), wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)
]
setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
    ctypes.c_void_p, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p,
    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
]
setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]

kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE
]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.DeviceIoControl.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
]
kernel32.DeviceIoControl.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

user32.EnumDisplayDevicesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DISPLAY_DEVICEW), wintypes.DWORD]
user32.EnumDisplayDevicesW.restype = wintypes.BOOL
user32.EnumDisplaySettingsW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DEVMODEW)]
user32.EnumDisplaySettingsW.restype = wintypes.BOOL
user32.ChangeDisplaySettingsExW.argtypes = [
    wintypes.LPCWSTR, ctypes.POINTER(DEVMODEW), wintypes.HWND, wintypes.DWORD, ctypes.c_void_p
]
user32.ChangeDisplaySettingsExW.restype = wintypes.LONG


def find_usbmmidd_device_path() -> str:
    hdev = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(GUID_DEVINTERFACE_USBMMIDD), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if not hdev or hdev == INVALID_HANDLE_VALUE:
        raise RuntimeError("usbmmidd device info list not found")
    try:
        ifdata = SP_DEVICE_INTERFACE_DATA()
        ifdata.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
        if not setupapi.SetupDiEnumDeviceInterfaces(
            hdev, None, ctypes.byref(GUID_DEVINTERFACE_USBMMIDD), 0, ctypes.byref(ifdata)
        ):
            raise RuntimeError("usbmmidd interface not found (is driver installed?)")

        req_size = wintypes.DWORD(0)
        setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(ifdata), None, 0, ctypes.byref(req_size), None)
        buf = ctypes.create_string_buffer(req_size.value)
        # cbSize for SP_DEVICE_INTERFACE_DETAIL_DATA_W on x64 is 8 (DWORD cbSize + WCHAR[1] aligned to 8)
        ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0] = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
        if not setupapi.SetupDiGetDeviceInterfaceDetailW(
            hdev, ctypes.byref(ifdata), buf, req_size.value, None, None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.wstring_at(ctypes.addressof(buf) + 4)
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)


def send_plug_ioctl(plug_in: bool):
    path = find_usbmmidd_device_path()
    h = kernel32.CreateFileW(path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None)
    if h == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        in_buf = (ctypes.c_ubyte * 4)(0x10 if plug_in else 0x00, 0x00, 0x00, 0x00)
        returned = wintypes.DWORD(0)
        ok = kernel32.DeviceIoControl(h, IOCTL_PLUG_MONITOR, in_buf, 4, None, 0, ctypes.byref(returned), None)
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(h)


def list_active_displays() -> list[dict]:
    displays = []
    idx = 0
    while True:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        if not user32.EnumDisplayDevicesW(None, idx, ctypes.byref(dd), 0):
            break
        idx += 1
        if not (dd.StateFlags & DISPLAY_DEVICE_ACTIVE):
            continue
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if not user32.EnumDisplaySettingsW(dd.DeviceName, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
            continue
        displays.append({
            "name": dd.DeviceName,
            "adapter": dd.DeviceString,
            "primary": bool(dd.StateFlags & DISPLAY_DEVICE_PRIMARY_DEVICE),
            "is_virtual": ("USB Mobile Monitor" in dd.DeviceString) or ("Virtual" in dd.DeviceString),
            "x": dm.dmPosition.x,
            "y": dm.dmPosition.y,
            "w": dm.dmPelsWidth,
            "h": dm.dmPelsHeight,
        })
    return displays


def arrange_virtual_displays(width: int = 1280, height: int = 720):
    displays = list_active_displays()
    primary = next((d for d in displays if d["primary"]), None)
    virtuals = [d for d in displays if d["is_virtual"] and not d["primary"]]
    if not primary or not virtuals:
        return displays

    # Place virtual monitors far above-right of primary so mouse doesn't accidentally drift in
    cur_x = primary["x"] + primary["w"] + 200
    base_y = -height - 200

    changed = False
    for i, vd in enumerate(virtuals):
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if not user32.EnumDisplaySettingsW(vd["name"], ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
            continue
        dm.dmFields = DM_POSITION | DM_PELSWIDTH | DM_PELSHEIGHT
        dm.dmPosition.x = cur_x + i * width
        dm.dmPosition.y = base_y
        dm.dmPelsWidth = width
        dm.dmPelsHeight = height
        res = user32.ChangeDisplaySettingsExW(
            vd["name"], ctypes.byref(dm), None, CDS_UPDATEREGISTRY | CDS_GLOBAL | CDS_NORESET, None
        )
        if res == 0:
            changed = True
        else:
            # Fallback: keep driver's current resolution, only move position
            dm2 = DEVMODEW()
            dm2.dmSize = ctypes.sizeof(DEVMODEW)
            user32.EnumDisplaySettingsW(vd["name"], ENUM_CURRENT_SETTINGS, ctypes.byref(dm2))
            dm2.dmFields = DM_POSITION
            dm2.dmPosition.x = cur_x + i * dm2.dmPelsWidth
            dm2.dmPosition.y = -dm2.dmPelsHeight - 200
            if user32.ChangeDisplaySettingsExW(
                vd["name"], ctypes.byref(dm2), None, CDS_UPDATEREGISTRY | CDS_GLOBAL | CDS_NORESET, None
            ) == 0:
                changed = True

    if changed:
        user32.ChangeDisplaySettingsExW(None, None, None, 0, None)
        time.sleep(0.5)
    return list_active_displays()


def ensure_virtual_count(target_count: int, width: int = 1280, height: int = 720):
    target_count = max(0, min(4, target_count))
    for _ in range(8):
        cur = [d for d in list_active_displays() if d["is_virtual"]]
        if len(cur) == target_count:
            break
        if len(cur) < target_count:
            send_plug_ioctl(True)
        else:
            send_plug_ioctl(False)
        time.sleep(0.8)
    if target_count > 0:
        return arrange_virtual_displays(width, height)
    return list_active_displays()


def main():
    ap = argparse.ArgumentParser(description="AgentPod Multi-Virtual-Display Manager (usbmmidd_v2)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p_set = sub.add_parser("set", help="Set exact count of active virtual monitors (0..4)")
    p_set.add_argument("count", type=int)
    p_set.add_argument("--width", type=int, default=1280)
    p_set.add_argument("--height", type=int, default=720)

    args = ap.parse_args()
    if args.cmd == "status":
        for d in list_active_displays():
            tag = "PRIMARY" if d["primary"] else ("VIRTUAL" if d["is_virtual"] else "EXTRA")
            print(f"[{tag:7}] {d['name']:12} ({d['x']:5},{d['y']:5}) {d['w']}x{d['h']}  {d['adapter']}")
    elif args.cmd == "set":
        ds = ensure_virtual_count(args.count, args.width, args.height)
        for d in ds:
            tag = "PRIMARY" if d["primary"] else ("VIRTUAL" if d["is_virtual"] else "EXTRA")
            print(f"[{tag:7}] {d['name']:12} ({d['x']:5},{d['y']:5}) {d['w']}x{d['h']}  {d['adapter']}")


if __name__ == "__main__":
    main()
