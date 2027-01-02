"""Intel GPU control via the Level Zero Sysman loader (64-bit Windows/Linux).

ABI: oneapi-src/level-zero/include/{ze,zes}_api.h.
See https://oneapi-src.github.io/level-zero-spec/level-zero/latest/sysman/api/
Frequency ranges use MHz. Only legacy OC APIs offering a reversible offset on
an already enabled interpolative curve are used. No reset or mode change.
"""
from __future__ import annotations

import ctypes as ct
import math
import sys

from .clocks import _address
from .tuning import Control

_U = ct.c_uint32
_H = ct.c_void_p
_D = ct.c_double
_B = ct.c_uint8                     # ze_bool_t
_HEADER = [("stype", _U), ("pNext", _H)]
_MAX = "max_frequency_mhz"
_MV = "voltage_offset_mv"


class _Device(ct.Structure):
    # Prefix of zes_device_properties_t followed by the inline
    # ze_device_properties_t prefix. No name or serial is used for matching.
    # Reserve space for the remaining core fields and device string arrays.
    _fields_ = _HEADER + [("core_stype", _U), ("core_next", _H),
                          ("type", _U), ("vendor", _U), ("tail", ct.c_byte * 4096)]


class _PCI(ct.Structure):
    _fields_ = _HEADER + [("address", _U * 4), ("gen", ct.c_int32),
                          ("width", ct.c_int32), ("bandwidth", ct.c_int64),
                          ("counters", _B * 3)]


class _Frequency(ct.Structure):
    _fields_ = _HEADER + [("type", _U), ("on_subdevice", _B), ("tile", _U),
                          ("control", _B), ("throttle", _B), ("low", _D), ("high", _D)]


class _Range(ct.Structure):
    _fields_ = [("low", _D), ("high", _D)]


class _OC(ct.Structure):
    _fields_ = _HEADER + [("supported", _B), ("factory_clock", _D), ("factory_v", _D),
                          ("max_clock", _D), ("min_offset", _D), ("max_offset", _D),
                          ("max_v", _D), ("tj", _B), ("icc", _B), ("hv_capable", _B),
                          ("hv_enabled", _B), ("extended", _B), ("fixed", _B)]


def _load():
    if ct.sizeof(_H) != 8:
        raise OSError("Sysman requires a 64-bit process")
    if sys.platform == "win32":
        return ct.WinDLL("ze_loader.dll", winmode=0x800)
    if sys.platform == "linux":
        return ct.CDLL("libze_loader.so.1")
    raise OSError("Level Zero control requires Windows or Linux")


def _call(lib, symbol, types, *args):
    try:
        fn = getattr(lib, symbol)
    except AttributeError as exc:
        raise OSError(f"Missing Level Zero function {symbol}") from exc
    fn.argtypes, fn.restype = types, _U
    status = fn(*args)
    if status:
        raise OSError(f"{symbol} failed with Level Zero status 0x{status:08x}")


def _enum(lib, name, parent=None, scalar=_H):
    count = _U()
    prefix = () if parent is None else (parent,)
    types = (_H,) * len(prefix) + (ct.POINTER(_U), ct.POINTER(scalar))
    _call(lib, name, types, *prefix, ct.byref(count), None)
    if count.value == 0:
        return ()
    if count.value > 65536:
        raise OSError(f"Invalid count from {name}")
    entries = (scalar * count.value)()
    _call(lib, name, types, *prefix, ct.byref(count), entries)
    if count.value != len(entries) or (scalar is _H and not all(entries)):
        raise OSError(f"Incomplete Level Zero enumeration: {name}")
    return tuple(entries)


def _get(lib, name, handle, result):
    _call(lib, name, (_H, ct.POINTER(type(result))), handle, ct.byref(result))
    return result


def _select(lib, address):
    matches = []
    for driver in _enum(lib, "zesDriverGet"):
        for dev in _enum(lib, "zesDeviceGet", driver):
            pci = _get(lib, "zesDevicePciGetProperties", dev, _PCI(stype=2))
            if tuple(pci.address) == address:
                matches.append(dev)
    if len(matches) != 1:
        raise OSError("Expected exactly one Sysman device at this PCI address")
    dev = matches[0]
    info = _get(lib, "zesDeviceGetProperties", dev, _Device(stype=1, core_stype=3))
    if info.type != 1 or info.vendor != 0x8086:  # ZE_DEVICE_TYPE_GPU, Intel
        raise OSError("Sysman could not verify Intel GPU identity")
    domains = []
    for domain in _enum(lib, "zesDeviceEnumFrequencyDomains", dev):
        props = _get(lib, "zesFrequencyGetProperties", domain, _Frequency(stype=9))
        if props.type == 0:  # ZES_FREQ_DOMAIN_GPU, never memory or media
            domains.append((domain, props))
    if len(domains) != 1 or not domains[0][1].control:
        raise OSError("No single controllable GPU frequency domain")
    return domains[0]


def _clock(lib, domain, props):
    if not hasattr(lib, "zesFrequencySetRange"):
        raise OSError("No Sysman frequency setter")
    limits = _get(lib, "zesFrequencyGetRange", domain, _Range())
    available = _enum(lib, "zesFrequencyGetAvailableClocks", domain, _D)
    if (not 0 < props.low <= props.high or not math.isfinite(props.high)
            or not math.isfinite(limits.low) or limits.low < 0
            or not limits.high.is_integer()):
        raise OSError("Cannot restore this GPU clock range exactly")
    # Keep the existing minimum intact. Ignore fractional frequencies rather
    # than round a user request or the previous frequency during rollback.
    steps = tuple(sorted({int(v) for v in available if v.is_integer()
                          and max(props.low, limits.low) <= v <= props.high}))
    if limits.high not in steps or len(steps) < 2:
        raise OSError("Unsupported or non-restorable Sysman frequency range")
    return Control(_MAX, int(limits.high), steps[0], steps[-1], choices=steps), limits.low


def _voltage(lib, domain):
    # The legacy API is optional (deprecated since Sysman 1.8). Preserve
    # the independent voltage target in volts, even when changing the offset.
    if not hasattr(lib, "zesFrequencyOcSetVoltageTarget"):
        return None
    caps = _get(lib, "zesFrequencyOcGetCapabilities", domain, _OC(stype=0x1C))
    if not caps.supported or caps.hv_enabled:
        return None
    if _get(lib, "zesFrequencyOcGetMode", domain, _U()).value != 2:
        return None  # ZES_OC_MODE_INTERPOLATIVE must already be active
    target, offset = _D(), _D()
    _call(lib, "zesFrequencyOcGetVoltageTarget", (_H, ct.POINTER(_D), ct.POINTER(_D)),
          domain, ct.byref(target), ct.byref(offset))
    # Refuse unknown/ambiguous units, malformed bounds, or a fractional mV
    # snapshot. Do not silently round a previous setting or enable high volts.
    if not (0 < target.value <= caps.max_v < 3 and
            -1 < caps.min_offset <= offset.value <= caps.max_offset < 1 and
            caps.min_offset < caps.max_offset and target.value + caps.min_offset > 0):
        return None
    mv = [v * 1000 for v in (caps.min_offset, offset.value, caps.max_offset)]
    if not all(abs(v - round(v)) < 1e-7 for v in mv):
        return None
    low, current, high = map(round, mv)
    return Control(_MV, current, low, high), target.value


class IntelGPU:
    """One PCI-verified Intel GPU. Multi-domain devices are not implicitly pooled."""

    name = "intel-sysman"

    def __init__(self, target: str):
        self._address = _address(target)
        self._lib = _load()
        _call(self._lib, "zesInit", (_U,), 0)

    def read(self) -> dict[str, Control]:
        d, props = _select(self._lib, self._address)
        controls = {}
        try:
            controls[_MAX] = _clock(self._lib, d, props)[0]
        except OSError as exc:
            clock_error = exc
        try:
            oc = _voltage(self._lib, d)
        except OSError:
            oc = None
        if oc is not None:
            controls[_MV] = oc[0]
        if not controls:
            raise clock_error
        return controls

    def write(self, name: str, value: int) -> None:
        if type(value) is not int or name not in (_MAX, _MV):
            raise ValueError("Invalid Intel control request")
        d, props = _select(self._lib, self._address)
        if name == _MAX:
            control, low = _clock(self._lib, d, props)
            if value not in control.choices:
                raise ValueError("Unsupported Intel GPU clock")
            _call(self._lib, "zesFrequencySetRange", (_H, ct.POINTER(_Range)),
                  d, ct.byref(_Range(low, value)))
        else:
            oc = _voltage(self._lib, d)
            if oc is None:
                raise OSError("No reversible Intel GPU voltage offset")
            control, target = oc
            if not control.minimum <= value <= control.maximum:
                raise ValueError("Unsupported Intel GPU offset")
            _call(self._lib, "zesFrequencyOcSetVoltageTarget", (_H, _D, _D),
                  d, target, value / 1000)
