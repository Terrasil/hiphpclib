"""Read-only, best-effort clock telemetry. Timestamps refer to host reads."""

from __future__ import annotations

import ctypes as ct
import json
import math
import queue
import re
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from statistics import fmean

__all__ = ["ClockMonitor"]


def _address(pci: str) -> tuple[int, int, int, int]:
    m = re.fullmatch(r"([0-9a-f]{4}):([0-9a-f]{2}):([01][0-9a-f])\.([0-7])", pci, re.I)
    if not m:
        raise ValueError("Expected PCI domain:bus:device.function")
    return tuple(int(part, 16) for part in m.groups())


def _positive(value):
    if not math.isfinite(value) or value <= 0:
        raise ValueError("No positive frequency reported")
    return float(value)


def _linux_cpu(root=Path("/sys/devices/system/cpu/cpufreq")):
    paths = sorted(root.glob("policy[0-9]*/scaling_cur_freq"))
    if not paths:
        raise OSError("CPUFreq unavailable")
    return lambda: fmean(_positive(int(p.read_text())) for p in paths)/1000


def _linux_gpu(pci, root=Path("/sys/bus/pci/devices")):
    _address(pci)
    files = [p for p in (root/pci.lower()/"hwmon").glob("hwmon*/freq1_input")
             if (p.parent/"name").read_text().strip() == "amdgpu"]
    if len(files) != 1:
        raise OSError("No unique amdgpu frequency sensor for this PCI address")
    return lambda: int(files[0].read_text())/1_000_000


def _bind(lib, name, args, result=ct.c_int):
    fn = getattr(lib, name)
    fn.argtypes, fn.restype = args, result
    return fn


def _windows_cpu():
    # POWER_INFORMATION_LEVEL.ProcessorInformation, PROCESSOR_POWER_INFORMATION.
    kernel = ct.WinDLL("kernel32.dll", winmode=0x800)
    count = _bind(kernel, "GetActiveProcessorCount", [ct.c_ushort], ct.c_uint)(0xffff)
    if not 1 <= count <= 64:
        raise OSError("Expected one processor group")
    power = ct.WinDLL("powrprof.dll", winmode=0x800)
    query = _bind(power, "CallNtPowerInformation",
                  [ct.c_int, ct.c_void_p, ct.c_uint, ct.c_void_p, ct.c_uint])
    records = (ct.c_uint32 * 6 * count)()

    def read():
        ct.memset(records, 0, ct.sizeof(records))
        status = query(11, None, 0, ct.byref(records), ct.sizeof(records))
        if status != 0:
            raise OSError(f"ProcessorInformation returned {status}")
        return fmean(_positive(row[2]) for row in records)
    return read


# Windows x64 ADL SDK. AdapterInfo contains six char[ADL_MAX_PATH] buffers.
# https://gpuopen-librariesandsdks.github.io/adl/adl__structures_8h_source.html
class _Adapter(ct.Structure):
    _fields_ = [
        ("size", ct.c_int), ("index", ct.c_int), ("udid", ct.c_char * 256),
        ("bus", ct.c_int), ("device", ct.c_int), ("function", ct.c_int),
        ("vendor", ct.c_int), ("name", ct.c_char * 256), ("display", ct.c_char * 256),
        ("present", ct.c_int), ("exists", ct.c_int), ("driver", ct.c_char * 256),
        ("driver_ext", ct.c_char * 256), ("pnp", ct.c_char * 256), ("os_index", ct.c_int),
    ]


class _Sensor(ct.Structure):
    _fields_ = [("supported", ct.c_int), ("value", ct.c_int)]


class _Log(ct.Structure):
    _fields_ = [("size", ct.c_int), ("sensors", _Sensor * 256)]


# ADLSensorType in adl_defines.h. Preserve signed sensor integers unmodified,
# separately from clock validity. There is no system-wide power sensor here.
_ADL_EXTRA = {
    "gpu_board_power_raw": (73, "PMLOG_BOARD_POWER", "raw"),
    "gpu_asic_power_raw": (23, "PMLOG_ASIC_POWER", "raw"),
    "gpu_edge_c": (8, "PMLOG_TEMPERATURE_EDGE", "degC"),
    "gpu_hotspot_c": (27, "PMLOG_TEMPERATURE_HOTSPOT", "degC"),
}


def _decode_log(data):
    clock = data.sensors[1]  # PMLOG_CLK_GFXCLK (MHz)
    values = {"gpu_mhz": float(clock.value) if clock.supported == 1 and clock.value > 0 else None}
    for key, (index, _, _) in _ADL_EXTRA.items():
        field = data.sensors[index]
        values[key] = field.value if field.supported == 1 else None
    return values


def _adapter_indices(adapters, pci, identify, diagnostics):
    """Validate physical identity before trying any of the logical display handles."""
    diagnostics.update(
        target_pci=pci, match="unresolved", selected_index=None, candidate_indices=[],
        adapters=[dict(index=a.index, vendor=a.vendor, present=a.present, exists=a.exists,
                       bus=a.bus, device=a.device, function=a.function) for a in adapters],
    )

    def reject(code, reason):
        diagnostics["match"] = code
        raise ValueError(reason)

    domain, bus, device, function = _address(pci)
    if domain:
        reject("unsupported_domain", "ADL cannot match nonzero PCI domains")
    matches = [a for a in adapters if a.present == 1 and
               (a.bus, a.device, a.function) == (bus, device, function)]
    indices = sorted(a.index for a in matches)
    diagnostics["candidate_indices"] = indices
    if not matches:
        reject("no_present_match", f"No present ADL adapter at {pci}")
    if any(a.vendor not in (1002, 0x1002) for a in matches):
        reject("unexpected_vendor", f"Non-AMD or unknown ADL vendor at {pci}")
    if indices[0] < 0 or any(sum(a.index == i and a.present == 1 for a in adapters) != 1
                             for i in indices):
        reject("invalid_index", f"Invalid or repeated ADL index at {pci}")
    if len(indices) == 1:
        diagnostics["match"] = "unique_bdf"
        return indices

    # ADL can expose multiple display controllers for one GPU. Equal bus
    # numbers or model names alone cannot prove that they share a sensor.
    if identify is None:
        reject("id_unavailable", "Multiple ADL handles require ADL2_Adapter_ID_Get")
    try:
        ids = [identify(i) for i in indices]
    except (AttributeError, OSError) as exc:
        diagnostics["match"] = "id_unavailable"
        raise ValueError(f"Cannot verify ADL aliases at {pci}: {exc}") from exc
    if not all(ids) or len(set(ids)) != 1:
        reject("id_conflict", f"Missing or conflicting ADL physical IDs at {pci}")
    diagnostics["match"] = "same_bdf_and_nonzero_adapter_id"
    return indices


def _adapter_index(adapters, pci):
    return _adapter_indices(adapters, pci, None, {})[0]


def _check(status):
    if status != 0:
        raise OSError(f"ADL status {status}")


@contextmanager
def _adl(pci, diagnostics=None):
    if diagnostics is None:
        diagnostics = {}
    if sys.platform != "win32" or ct.sizeof(ct.c_void_p) != 8:
        raise OSError("ADL probe requires 64-bit Windows")
    # Only load system DLLs. No control/tuning methods. ADL's creation callback
    # is mandatory, but all queried output buffers here are caller-allocated.
    lib = ct.WinDLL("atiadlxx.dll", winmode=0x800)
    crt = ct.CDLL("ucrtbase.dll", winmode=0x800)
    handle, num = ct.c_void_p(), ct.c_int()
    malloc = _bind(crt, "malloc", [ct.c_size_t], ct.c_void_p)
    allocator = ct.WINFUNCTYPE(ct.c_void_p, ct.c_int)
    allocate = allocator(lambda n: malloc(n) if n > 0 else None)
    create = _bind(lib, "ADL2_Main_Control_Create",
                   [allocator, ct.c_int, ct.POINTER(ct.c_void_p)])
    destroy = _bind(lib, "ADL2_Main_Control_Destroy", [ct.c_void_p])
    count = _bind(lib, "ADL2_Adapter_NumberOfAdapters_Get",
                  [ct.c_void_p, ct.POINTER(ct.c_int)])
    info = _bind(lib, "ADL2_Adapter_AdapterInfo_Get",
                 [ct.c_void_p, ct.POINTER(_Adapter), ct.c_int])
    _check(create(allocate, 1, ct.byref(handle)))
    if not handle.value:
        raise OSError("Missing ADL context")
    try:
        _check(count(handle, ct.byref(num)))
        if not 1 <= num.value <= 250:
            raise OSError("Invalid ADL adapter count")
        devices = (_Adapter * num.value)()
        for device in devices:
            device.size = ct.sizeof(_Adapter)
        _check(info(handle, devices, ct.sizeof(devices)))

        def identify(index):
            get_id = _bind(lib, "ADL2_Adapter_ID_Get",
                           [ct.c_void_p, ct.c_int, ct.POINTER(ct.c_int)])
            physical_id = ct.c_int()
            _check(get_id(handle, index, ct.byref(physical_id)))
            return physical_id.value

        indices = _adapter_indices(devices, pci, identify, diagnostics)
        query = _bind(lib, "ADL2_New_QueryPMLogData_Get",
                      [ct.c_void_p, ct.c_int, ct.POINTER(_Log)])

        def read():
            # Retry on each tick until the first working clock. Then pin its
            # handle for the rest of the session. Never merge sensor records.
            selected = diagnostics["selected_index"]
            fallback, errors = None, []
            candidates = indices if selected is None else [selected]
            for index in candidates:
                data = _Log(size=ct.sizeof(_Log))
                status = query(handle, index, ct.byref(data))
                if status:
                    errors.append(f"index {index}: ADL status {status}")
                    continue
                values = _decode_log(data)
                if values["gpu_mhz"] is not None:
                    diagnostics["selected_index"] = index
                    return values
                if fallback is None or all(x is None for x in fallback.values()):
                    fallback = values
            if fallback is not None:
                return fallback
            raise OSError(", ".join(errors))
        yield read
    finally:
        destroy(handle)


def _serve(pci):
    """Keep the optional display-driver DLL out of the application's process."""
    diagnostics = {}
    try:
        with _adl(pci, diagnostics) as read:
            print(json.dumps({"adl": diagnostics}), flush=True)
            for _ in sys.stdin:
                try:
                    values = read()
                    print(json.dumps(dict(values, selected_index=diagnostics["selected_index"])),
                          flush=True)
                except (OSError, ValueError) as e:
                    print(json.dumps(str(e)), flush=True)
    except Exception as e:
        print(json.dumps({"error": str(e), "adl": diagnostics}), flush=True)


class _AdlProcess:
    def __init__(self, pci):
        _address(pci)
        self.child = subprocess.Popen(
            [sys.executable, "-I", "-B", "-S", "-u", str(Path(__file__).resolve()), pci],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.messages = queue.Queue()

        def pump():
            try:
                for line in self.child.stdout:
                    self.messages.put(line.strip())
            finally:
                self.messages.put(None)

        try:
            threading.Thread(target=pump, daemon=True).start()
            msg = json.loads(self._receive(5))
            self.adl = msg["adl"]
            if "error" in msg:
                error = OSError(msg["error"])
                error.adl = self.adl
                raise error
        except BaseException:
            self.close()
            raise

    def _receive(self, timeout):
        try:
            msg = self.messages.get(timeout=timeout)
        except queue.Empty as e:
            self.close()
            raise OSError("ADL read timeout") from e
        if msg is None:
            raise OSError("ADL helper exited")
        return msg

    def __call__(self):
        if self.child.poll() is not None:
            raise OSError("ADL helper unavailable")
        self.child.stdin.write(b"read\n")
        self.child.stdin.flush()
        result = json.loads(self._receive(1))
        if isinstance(result, str):
            raise OSError(result)
        self.adl["selected_index"] = result.pop("selected_index")
        return result

    def close(self):
        with suppress(OSError):
            self.child.stdin.close()
        try:
            self.child.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait(timeout=1)
        self.child.stdout.close()


class ClockMonitor:
    """One read-only sampling session. Missing readings stay None, never interpolated."""

    def __init__(self, pci: str | None = None, interval_ms: int = 200):
        if type(interval_ms) is not int or not 1 <= interval_ms <= 3_600_000:
            raise ValueError("Invalid clock sampling interval")
        self.pci = pci
        self.interval_ms = interval_ms
        self.samples: list[dict] = []
        self._stop = threading.Event()
        self._thread = None
        self._readers = {}
        self._info = {"cpu": {}, "gpu": {}}

    def _open(self, key, source, factory, *args):
        self._info[key]["source"] = source
        try:
            self._readers[key] = factory(*args)
        except Exception as e:
            self._info[key]["reason"] = str(e)
            if isinstance(getattr(e, "adl", None), dict):
                self._info[key]["adl"] = e.adl

    def _collect(self):
        start = time.time_ns()
        item = {"cpu_mhz": None, "gpu_mhz": None, **dict.fromkeys(_ADL_EXTRA)}
        for key, fn in self._readers.items():
            try:
                value = fn()
                if key == "gpu" and isinstance(value, dict):
                    for field in _ADL_EXTRA:
                        item[field] = value.get(field)
                    value = value.get("gpu_mhz")
                    if value is None:
                        raise ValueError("ADL GFXCLK unavailable")
                item[key+"_mhz"] = _positive(value)
            except Exception as e:
                self._info[key]["last_read_error"] = str(e)
        end = time.time_ns()
        self.samples.append(dict(unix_ns=(start+end)//2, start_ns=start, end_ns=end, **item))

    def _loop(self):
        period = self.interval_ms/1000
        target = time.monotonic()+period
        while not self._stop.wait(max(0.0, target-time.monotonic())):
            self._collect()
            target += period
            if target < time.monotonic():
                target = time.monotonic()+period

    def describe(self) -> dict:
        records = self.samples.copy()
        result = dict(interval_ms=self.interval_ms, pci=self.pci, unit="MHz",
                      time_basis="host read midpoint, Unix ns", samples=len(records))
        result["optional_gpu_sensors"] = {
            field: dict(sensor=source, index=index, unit=unit,
                        valid_samples=sum(r.get(field) is not None for r in records))
            for field, (index, source, unit) in _ADL_EXTRA.items()
        }
        for key, info in self._info.items():
            n = sum(r[key+"_mhz"] is not None for r in records)
            result[key] = dict(info, available=n > 0, valid_samples=n)
        adl = getattr(self._readers.get("gpu"), "adl", None)
        if isinstance(adl, dict):
            result["gpu"]["adl"] = adl.copy()
        return result

    def __enter__(self):
        if self._thread is not None:
            raise RuntimeError("Use a new ClockMonitor per session")
        if sys.platform == "win32":
            self._open("cpu", "ProcessorInformation.CurrentMhz, logical processor mean", _windows_cpu)
            if self.pci is not None:
                self._open("gpu", "AMD ADL2 PMLOG_CLK_GFXCLK", _AdlProcess, self.pci)
        elif sys.platform == "linux":
            self._open("cpu", "CPUFreq scaling_cur_freq, policy mean", _linux_cpu)
            if self.pci is not None:
                self._open("gpu", "amdgpu hwmon freq1_input", _linux_gpu, self.pci)
        else:
            for info in self._info.values():
                info["reason"] = "Platform unavailable"
        if self.pci is None:
            self._info["gpu"]["reason"] = "No PCI address supplied"
        try:
            self._collect()
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()
        except BaseException:
            self._close_readers()
            raise
        return self

    def _close_readers(self):
        for fn in self._readers.values():
            if hasattr(fn, "close"):
                with suppress(Exception):
                    fn.close()

    def __exit__(self, *_):
        self._stop.set()
        self._thread.join()
        self._close_readers()


if __name__ == "__main__" and len(sys.argv) == 2:
    _serve(sys.argv[1])
