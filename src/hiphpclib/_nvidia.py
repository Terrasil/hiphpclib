"""NVIDIA controls using the driver NVML and optional local Linux NV-CONTROL.

The P0 graphics offset is a setting in MHz, not a voltage or a clock lock.
Only the X driver can optionally supply the separate microvolt control here.
No X configuration, permission, persistent or power-limit changes are made.
"""
from __future__ import annotations

import ctypes as ct
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

from .clocks import _address
from .tuning import Control

_FREQ = "frequency_offset_mhz"
_VOLT = "voltage_offset_uv"
_NOT_SUPPORTED = 3
_GPU_UUID = re.compile(r"GPU-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


# nvmlPciInfo_t and nvmlClockOffset_v1_t from NVIDIA's nvml.h.
class _PCI(ct.Structure):
    _fields_ = [("legacy", ct.c_char * 16), ("domain", ct.c_uint), ("bus", ct.c_uint),
                ("device", ct.c_uint), ("device_id", ct.c_uint), ("subsystem", ct.c_uint),
                ("bdf", ct.c_char * 32)]


class _Offset(ct.Structure):
    _fields_ = [("version", ct.c_uint), ("type", ct.c_uint), ("pstate", ct.c_uint),
                ("value", ct.c_int), ("minimum", ct.c_int), ("maximum", ct.c_int)]


def _offset(value=0):
    # NVML_STRUCT_VERSION(ClockOffset, 1), NVML_CLOCK_GRAPHICS, NVML_PSTATE_0.
    return _Offset(ct.sizeof(_Offset) | (1 << 24), 0, 0, value, 0, 0)


def _library():
    if sys.platform == "linux":
        return ct.CDLL("libnvidia-ml.so.1")
    if sys.platform == "win32":
        try:
            return ct.CDLL("nvml.dll", winmode=0x800)  # DCH driver in System32
        except OSError:
            # Standard driver installations use the system Program Files folder.
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\Microsoft\Windows\CurrentVersion", 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                folder = winreg.QueryValueEx(key, "ProgramFilesDir")[0]
            dll = Path(folder) / "NVIDIA Corporation" / "NVSMI" / "nvml.dll"
            if not dll.is_absolute():
                raise OSError("Invalid NVSMI installation path")
            return ct.CDLL(str(dll), winmode=0x900)
    raise OSError("NVIDIA tuning requires Windows or Linux")


def _bind(lib, name, *args):
    try:
        fn = getattr(lib, name)
    except AttributeError as exc:
        raise OSError(f"NVML does not export {name}") from exc
    fn.argtypes = args
    fn.restype = ct.c_int
    return fn


def _check(status, op):
    if status:
        reason = {2: "invalid argument", 3: "unsupported", 4: "permission denied",
                  6: "device not found", 15: "GPU lost", 25: "ABI version mismatch"}
        raise OSError(f"NVML {op}: {reason.get(status, 'failed')} ({status})")


def _settings(display, *args):
    """Use a fixed executable and local X display only. Never edit Coolbits."""
    if not re.fullmatch(r":[0-9]+(?:\.[0-9]+)?", display):
        raise OSError("No local X display")
    try:
        result = subprocess.run(
            ["/usr/bin/nvidia-settings", "--ctrl-display", display, *args],
            env={**os.environ, "DISPLAY": display, "LC_ALL": "C"},
            stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
            text=True, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as exc:
        raise OSError("NV-CONTROL timeout") from exc
    if result.returncode or "ERROR:" in result.stderr or "ERROR:" in result.stdout:
        raise OSError("NV-CONTROL failed")
    return result.stdout.strip()


def _x_voltage(display, uuid):
    """Require one UUID-addressable GPU and an unambiguous integer range in µV."""
    if not display or not _GPU_UUID.fullmatch(uuid):
        return None
    target = f"[gpu:{uuid}]/"
    try:
        if _settings(display, "--terse", "--query", target+"GpuUUID").lower() != uuid.lower():
            return None
        text = _settings(display, "--query", target+"GPUOverVoltageOffset")
    except OSError:
        return None
    if "read-only" in text.lower():
        return None
    values = re.findall(r"Attribute 'GPUOverVoltageOffset'\s+\([^)]*\):\s*(-?\d+)\.", text)
    ranges = re.findall(r"valid values for 'GPUOverVoltageOffset' are in the range "
                        r"(-?\d+)\s+-\s+(-?\d+)\s+\(inclusive\)", " ".join(text.split()), re.I)
    if len(values) != 1 or len(ranges) != 1:
        return None
    low, high = map(int, ranges[0])
    now = int(values[0])
    if not -(2**31) <= low <= now <= high < 2**31 or low == high:
        return None
    return Control(_VOLT, now, low, high)


class NvidiaGPU:
    """Control one physical GPU selected by PCI ID. No driver writes on open/read."""

    name = "nvidia-nvml"

    def __init__(self, target: str):
        self._pci = _address(target)
        self._lib = lib = _library()
        self._gpu = ct.c_void_p()
        self._active = False
        self._display = os.environ.get("DISPLAY", "") if sys.platform == "linux" else ""
        self._uuid = ""
        self._shutdown = _bind(lib, "nvmlShutdown")
        get = _bind(lib, "nvmlDeviceGetHandleByPciBusId_v2", ct.c_char_p, ct.POINTER(ct.c_void_p))
        self._info = _bind(lib, "nvmlDeviceGetPciInfo_v3", ct.c_void_p, ct.POINTER(_PCI))
        self._get_uuid = _bind(lib, "nvmlDeviceGetUUID", ct.c_void_p, ct.c_char_p, ct.c_uint)
        _check(_bind(lib, "nvmlInit_v2")(), "init")
        self._active = True
        try:
            _check(get(target.encode("ascii"), ct.byref(self._gpu)), "PCI lookup")
            self._verify()
            # Keep the same API for the entire transaction, including recovery.
            self._modern = all(hasattr(lib, "nvmlDevice"+s+"ClockOffsets") for s in ("Get", "Set"))
            self._legacy = all(hasattr(lib, "nvmlDevice"+s) for s in (
                "GetGpcClkVfOffset", "GetGpcClkMinMaxVfOffset", "SetGpcClkVfOffset"))
            domain = "P0 graphics" if self._modern else "legacy GPC" if self._legacy else "unavailable"
            self.notes = {_FREQ: domain, _VOLT: (
                "Optional X11 GPUOverVoltageOffset, often positive only"
                if sys.platform == "linux" else "No independent voltage setting via NVML"
            )}
            uid = hashlib.sha256(self._uuid.lower().encode("ascii")).hexdigest()
            self.identity = f"{target}/{domain}/{uid}"
        except BaseException:
            self.close()
            raise

    def _verify(self):
        if not self._active or not self._gpu.value:
            raise OSError("No open NVML handle")
        pci = _PCI()
        _check(self._info(self._gpu, ct.byref(pci)), "PCI readback")
        bdf = pci.bdf.decode("ascii")
        if bdf.startswith("0000") and len(bdf) == 16:
            bdf = bdf[4:]  # NVML often renders an eight-digit domain
        if _address(bdf) != self._pci or (pci.domain, pci.bus, pci.device) != self._pci[:3]:
            raise OSError("NVML PCI identity mismatch")
        uuid = ct.create_string_buffer(96)
        _check(self._get_uuid(self._gpu, uuid, len(uuid)), "GPU UUID")
        value = uuid.value.decode("ascii")
        if not _GPU_UUID.fullmatch(value) or self._uuid and value != self._uuid:
            raise OSError("NVML UUID missing or changed")
        self._uuid = value

    def _frequency(self):
        lib, gpu = self._lib, self._gpu
        if self._modern:
            data = _offset()
            query = _bind(lib, "nvmlDeviceGetClockOffsets", ct.c_void_p, ct.POINTER(_Offset))
            rc = query(gpu, ct.byref(data))
            if rc == _NOT_SUPPORTED:
                return None
            _check(rc, "P0 graphics offset query")
            if data.version != _offset().version or data.type or data.pstate:
                raise OSError("Unexpected NVML offset domain or version")
            low, high, now = data.minimum, data.maximum, data.value
        elif self._legacy:
            ip = ct.POINTER(ct.c_int)
            limits = _bind(lib, "nvmlDeviceGetGpcClkMinMaxVfOffset", ct.c_void_p, ip, ip)
            query = _bind(lib, "nvmlDeviceGetGpcClkVfOffset", ct.c_void_p, ip)
            a, b, cur = ct.c_int(), ct.c_int(), ct.c_int()
            rc = limits(gpu, ct.byref(a), ct.byref(b))
            if rc == _NOT_SUPPORTED:
                return None
            _check(rc, "GPC offset limits")
            rc = query(gpu, ct.byref(cur))
            if rc == _NOT_SUPPORTED:
                return None
            _check(rc, "GPC offset query")
            low, high, now = a.value, b.value, cur.value
        else:
            return None
        if not low <= now <= high:
            raise OSError("Inconsistent NVML frequency range")
        return Control(_FREQ, now, low, high) if low < high else None

    def read(self) -> dict[str, Control]:
        self._verify()
        return {item.name: item for item in
                (self._frequency(), _x_voltage(self._display, self._uuid)) if item is not None}

    def write(self, name: str, value: int) -> None:
        self._verify()
        if name == _FREQ:
            control = self._frequency()
        elif name == _VOLT:
            control = _x_voltage(self._display, self._uuid)
        else:
            raise ValueError(f"Unknown NVIDIA setting {name}")
        if control is None or type(value) is not int or not control.minimum <= value <= control.maximum:
            raise ValueError(f"Unsupported NVIDIA setting or out of range: {name}")
        if name == _VOLT:
            _settings(self._display, "--assign", f"[gpu:{self._uuid}]/GPUOverVoltageOffset={value}")
        else:
            if self._modern:
                setter = _bind(self._lib, "nvmlDeviceSetClockOffsets", ct.c_void_p, ct.POINTER(_Offset))
                rc = setter(self._gpu, ct.byref(_offset(value)))
            else:
                setter = _bind(self._lib, "nvmlDeviceSetGpcClkVfOffset", ct.c_void_p, ct.c_int)
                rc = setter(self._gpu, value)
            _check(rc, "set graphics offset")
        actual = self.read().get(name)
        if actual is None or actual.value != value:
            raise OSError(f"NVIDIA {name} readback failed")

    def close(self):
        if self._active:
            self._active = False
            _check(self._shutdown(), "shutdown")
