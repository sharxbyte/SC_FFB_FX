"""
Direct HID access to USB PID (force feedback) devices on Windows, via ctypes.

We only use one thing from the PID spec: the "Device Gain" output report
(Usage Page 0x0F Physical Interface Device, Usage 0x7E "Device Gain").
It is a master multiplier the stick's firmware applies to every playing
effect, so writing it from a background process scales whatever force
feedback the game is sending, without touching the game's own effects.

The report ID and value range are read from the device's own HID descriptor
(preparsed data), so nothing is hard-coded to a specific stick.

Works with any HID PID-compliant force feedback device that uses the Windows
inbox PID driver (MS SideWinder FFB2, VPforce Rhino, Moza, Simucube, most
DirectInput FFB sticks/wheels). Devices driven by proprietary vendor drivers
that don't expose the PID collection over HID won't be found.

Run `python ffb_hid.py` to list devices, `--pulse` to test, `-v` for detail.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from dataclasses import dataclass

# --------------------------------------------------------------------------
# Win32 / HID API bindings
# --------------------------------------------------------------------------
setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
hid = ctypes.WinDLL("hid", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

USAGE_PAGE_PID = 0x0F
USAGE_DEVICE_GAIN = 0x7E
HIDP_OUTPUT = 1
HIDP_FEATURE = 2
HIDP_STATUS_SUCCESS = 0x00110000

DIGCF_PRESENT = 0x02
DIGCF_DEVICEINTERFACE = 0x10
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x1
FILE_SHARE_WRITE = 0x2
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = wt.HANDLE(-1).value


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("InterfaceClassGuid", GUID),
                ("Flags", wt.DWORD), ("Reserved", ctypes.c_void_p)]


class HIDD_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Size", wt.ULONG), ("VendorID", wt.USHORT),
                ("ProductID", wt.USHORT), ("VersionNumber", wt.USHORT)]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [("Usage", wt.USHORT), ("UsagePage", wt.USHORT),
                ("InputReportByteLength", wt.USHORT),
                ("OutputReportByteLength", wt.USHORT),
                ("FeatureReportByteLength", wt.USHORT),
                ("Reserved", wt.USHORT * 17),
                ("NumberLinkCollectionNodes", wt.USHORT),
                ("NumberInputButtonCaps", wt.USHORT),
                ("NumberInputValueCaps", wt.USHORT),
                ("NumberInputDataIndices", wt.USHORT),
                ("NumberOutputButtonCaps", wt.USHORT),
                ("NumberOutputValueCaps", wt.USHORT),
                ("NumberOutputDataIndices", wt.USHORT),
                ("NumberFeatureButtonCaps", wt.USHORT),
                ("NumberFeatureValueCaps", wt.USHORT),
                ("NumberFeatureDataIndices", wt.USHORT)]


class HIDP_VALUE_CAPS(ctypes.Structure):
    _fields_ = [("UsagePage", wt.USHORT), ("ReportID", ctypes.c_ubyte),
                ("IsAlias", wt.BOOLEAN), ("BitField", wt.USHORT),
                ("LinkCollection", wt.USHORT), ("LinkUsage", wt.USHORT),
                ("LinkUsagePage", wt.USHORT), ("IsRange", wt.BOOLEAN),
                ("IsStringRange", wt.BOOLEAN), ("IsDesignatorRange", wt.BOOLEAN),
                ("IsAbsolute", wt.BOOLEAN), ("HasNull", wt.BOOLEAN),
                ("Reserved", ctypes.c_ubyte), ("BitSize", wt.USHORT),
                ("ReportCount", wt.USHORT), ("Reserved2", wt.USHORT * 5),
                ("UnitsExp", wt.ULONG), ("Units", wt.ULONG),
                ("LogicalMin", wt.LONG), ("LogicalMax", wt.LONG),
                ("PhysicalMin", wt.LONG), ("PhysicalMax", wt.LONG),
                # NotRange view of the union: Usage is the first USHORT
                ("Usage", wt.USHORT), ("_u", wt.USHORT * 7)]


setupapi.SetupDiGetClassDevsW.restype = wt.HANDLE
setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wt.LPCWSTR, wt.HWND, wt.DWORD]
setupapi.SetupDiEnumDeviceInterfaces.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID),
                                                 wt.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [wt.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
                                                      ctypes.c_void_p, wt.DWORD,
                                                      ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wt.HANDLE]

kernel32.CreateFileW.restype = wt.HANDLE
kernel32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p,
                                 wt.DWORD, wt.DWORD, wt.HANDLE]
kernel32.WriteFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD,
                               ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
kernel32.CloseHandle.argtypes = [wt.HANDLE]

hid.HidD_GetHidGuid.argtypes = [ctypes.POINTER(GUID)]
hid.HidD_GetAttributes.argtypes = [wt.HANDLE, ctypes.POINTER(HIDD_ATTRIBUTES)]
hid.HidD_GetProductString.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.ULONG]
hid.HidD_GetPreparsedData.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
hid.HidD_SetOutputReport.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.ULONG]
hid.HidD_SetFeature.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.ULONG]
hid.HidP_GetCaps.restype = ctypes.c_long
hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
hid.HidP_GetSpecificValueCaps.restype = ctypes.c_long
hid.HidP_GetSpecificValueCaps.argtypes = [ctypes.c_int, wt.USHORT, wt.USHORT, wt.USHORT,
                                          ctypes.POINTER(HIDP_VALUE_CAPS),
                                          ctypes.POINTER(wt.USHORT), ctypes.c_void_p]
hid.HidP_SetUsageValue.restype = ctypes.c_long
hid.HidP_SetUsageValue.argtypes = [ctypes.c_int, wt.USHORT, wt.USHORT, wt.USHORT, wt.ULONG,
                                   ctypes.c_void_p, ctypes.c_void_p, wt.ULONG]


# --------------------------------------------------------------------------
# Enumeration
# --------------------------------------------------------------------------
def _hid_interface_paths() -> list[str]:
    guid = GUID()
    hid.HidD_GetHidGuid(ctypes.byref(guid))
    return interface_paths(guid)


def interface_paths(guid: GUID) -> list[str]:
    """Device paths of every present interface of one class."""
    info = setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None,
                                         DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    paths = []
    try:
        i = 0
        while True:
            ifd = SP_DEVICE_INTERFACE_DATA()
            ifd.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
            if not setupapi.SetupDiEnumDeviceInterfaces(info, None, ctypes.byref(guid), i,
                                                        ctypes.byref(ifd)):
                break
            i += 1
            needed = wt.DWORD()
            setupapi.SetupDiGetDeviceInterfaceDetailW(info, ctypes.byref(ifd), None, 0,
                                                      ctypes.byref(needed), None)
            buf = ctypes.create_string_buffer(needed.value)
            # cbSize of SP_DEVICE_INTERFACE_DETAIL_DATA_W: 8 on x64, 6 on x86
            ctypes.c_uint32.from_buffer(buf).value = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            if setupapi.SetupDiGetDeviceInterfaceDetailW(info, ctypes.byref(ifd), buf, needed,
                                                         None, None):
                paths.append(ctypes.wstring_at(ctypes.addressof(buf) + 4))
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(info)
    return paths


@dataclass
class GainCaps:
    report_type: int      # HIDP_OUTPUT or HIDP_FEATURE
    report_id: int
    logical_min: int
    logical_max: int
    report_len: int


# Virtual / feeder devices that expose PID descriptors but have no motors.
# Skipped unless explicitly included.
VIRTUAL_VIDPIDS = {
    (0x1234, 0xBEAD),   # vJoy
}
VIRTUAL_NAME_HINTS = ("vjoy", "virtual", "vigem", "vxbox", "emulated")


class PIDDevice:
    """An open HID PID device we can write Device Gain reports to."""

    def __init__(self, path: str, handle, vid: int, pid: int, product: str,
                 preparsed, caps: GainCaps):
        self.path, self.handle = path, handle
        self.vid, self.pid, self.product = vid, pid, product
        self._pp, self.caps = preparsed, caps
        self.last_error: str | None = None

    @property
    def vidpid(self) -> str:
        return f"{self.vid:04X}:{self.pid:04X}"

    def __repr__(self):
        kind = "output" if self.caps.report_type == HIDP_OUTPUT else "feature"
        return (f"<PIDDevice {self.vidpid} '{self.product}' gain {kind} report "
                f"id={self.caps.report_id} range={self.caps.logical_min}..{self.caps.logical_max}>")

    def set_gain(self, fraction: float) -> bool:
        """Set device master gain, 0.0 .. 1.0. Returns True on success."""
        if not self.handle:
            self.last_error = "device closed"
            return False
        fraction = min(1.0, max(0.0, fraction))
        c = self.caps
        value = round(c.logical_min + fraction * (c.logical_max - c.logical_min))
        buf = (ctypes.c_ubyte * c.report_len)()
        buf[0] = c.report_id
        st = hid.HidP_SetUsageValue(c.report_type, USAGE_PAGE_PID, 0, USAGE_DEVICE_GAIN, value,
                                    self._pp, buf, c.report_len)
        if st != HIDP_STATUS_SUCCESS:
            self.last_error = f"HidP_SetUsageValue status 0x{st & 0xFFFFFFFF:08X}"
            return False
        if c.report_type == HIDP_FEATURE:
            if hid.HidD_SetFeature(self.handle, buf, c.report_len):
                return True
        else:
            written = wt.DWORD()
            if kernel32.WriteFile(self.handle, buf, c.report_len, ctypes.byref(written), None):
                return True
            if hid.HidD_SetOutputReport(self.handle, buf, c.report_len):  # control pipe fallback
                return True
        self.last_error = f"write failed, WinError {ctypes.get_last_error()}"
        return False

    def close(self):
        if self._pp:
            hid.HidD_FreePreparsedData(self._pp)
            self._pp = None
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None


def _parse_vidpid(s: str) -> tuple[int, int | None]:
    """'045E:001B' -> (0x045E, 0x001B); '045E' or '045E:*' -> (0x045E, None)."""
    v, _, p = s.strip().partition(":")
    return int(v, 16), (int(p, 16) if p and p != "*" else None)


def _matches(vid: int, pid: int, patterns) -> bool:
    for pat in patterns:
        pv, pp = _parse_vidpid(pat)
        if pv == vid and (pp is None or pp == pid):
            return True
    return False


def _gain_caps(pp, caps: HIDP_CAPS) -> GainCaps | None:
    """Find the Device Gain usage. The PID spec puts it in an Output report;
    some firmwares expose it as a Feature report instead."""
    for rtype, rlen in ((HIDP_OUTPUT, caps.OutputReportByteLength),
                        (HIDP_FEATURE, caps.FeatureReportByteLength)):
        if not rlen:
            continue
        vc = (HIDP_VALUE_CAPS * 4)()
        n = wt.USHORT(4)
        st = hid.HidP_GetSpecificValueCaps(rtype, USAGE_PAGE_PID, 0, USAGE_DEVICE_GAIN,
                                           vc, ctypes.byref(n), pp)
        if st == HIDP_STATUS_SUCCESS and n.value:
            v = vc[0]
            lmin, lmax = v.LogicalMin, v.LogicalMax
            if lmax <= lmin:  # unsigned field reported with sign bit set
                lmin, lmax = 0, (1 << v.BitSize) - 1
            return GainCaps(rtype, v.ReportID, lmin, lmax, rlen)
    return None


def _is_virtual(vid: int, pid: int, product: str, path: str) -> bool:
    return ((vid, pid) in VIRTUAL_VIDPIDS
            or any(k in product.lower() for k in VIRTUAL_NAME_HINTS)
            or "#hidclass" in path.lower())   # root-enumerated HID, no physical bus


def find_pid_devices(include=None, exclude=None, include_virtual: bool = False,
                     verbose: bool = False) -> list[PIDDevice]:
    """Open every present HID interface that has a PID Device Gain usage.

    include: list of 'VID:PID' / 'VID' patterns; if non-empty, only these are used
             (and they're used even if they look virtual).
    exclude: list of patterns to skip.
    include_virtual: also use vJoy and similar virtual devices.
    """
    include, exclude = list(include or []), list(exclude or [])
    found = []
    for path in _hid_interface_paths():
        h = kernel32.CreateFileW(path, GENERIC_READ | GENERIC_WRITE,
                                 FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None)
        if h == INVALID_HANDLE_VALUE or h is None:
            # Keyboards/mice and system-owned collections can't be opened; that's normal.
            if verbose:
                print(f"  cannot open (WinError {ctypes.get_last_error()}): {path}")
            continue
        keep = False
        pp = ctypes.c_void_p()
        try:
            attrs = HIDD_ATTRIBUTES(Size=ctypes.sizeof(HIDD_ATTRIBUTES))
            if not hid.HidD_GetAttributes(h, ctypes.byref(attrs)):
                continue
            vid, pid = attrs.VendorID, attrs.ProductID
            if include and not _matches(vid, pid, include):
                continue
            if _matches(vid, pid, exclude):
                continue
            if not hid.HidD_GetPreparsedData(h, ctypes.byref(pp)):
                continue
            caps = HIDP_CAPS()
            hid.HidP_GetCaps(pp, ctypes.byref(caps))
            gc = _gain_caps(pp, caps)
            if gc is None:
                if verbose:
                    print(f"  {vid:04X}:{pid:04X} no PID Device Gain: {path}")
                continue
            name = ctypes.create_unicode_buffer(128)
            hid.HidD_GetProductString(h, name, ctypes.sizeof(name))
            product = name.value or "unknown"
            if not include and not include_virtual and _is_virtual(vid, pid, product, path):
                if verbose:
                    print(f"  skipping virtual device {vid:04X}:{pid:04X} '{product}'")
                continue
            found.append(PIDDevice(path, h, vid, pid, product, pp, gc))
            keep = True
        finally:
            if not keep:
                if pp:
                    hid.HidD_FreePreparsedData(pp)
                kernel32.CloseHandle(h)
    return found


if __name__ == "__main__":
    import sys
    import time
    print("Scanning HID devices for force feedback (PID Device Gain) support...")
    devs = find_pid_devices(include_virtual="--virtual" in sys.argv, verbose="-v" in sys.argv)
    if not devs:
        print("No force feedback (HID PID) devices found or openable.")
        print("If HidHide is hiding them, whitelist python.exe in HidHide Configuration Client.")
    for d in devs:
        print(" ", d)
        print("    ", d.path)
    if "--pulse" in sys.argv:
        print("Setting gain 25% -> 100% on each device (hold a stick with an effect active to feel it)")
        for g in (0.25, 1.0):
            for d in devs:
                ok = d.set_gain(g)
                print(f"   {d.product}: gain {g:.0%} {'ok' if ok else d.last_error}")
            time.sleep(1.5)
    for d in devs:
        d.close()
