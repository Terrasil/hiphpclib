"""Read-only discovery of CPU policies and candidate PCI accelerators."""
from __future__ import annotations

import ctypes as ct
import json
from pathlib import Path
import re
import subprocess
import sys

from .clocks import _address


_VENDORS = {0x1002: "amd", 0x10DE: "nvidia", 0x8086: "intel"}


def _linux(pci=Path("/sys/bus/pci/devices"),
           cpufreq=Path("/sys/devices/system/cpu/cpufreq")):
    try:
        policies = [p.name for p in cpufreq.iterdir()
                    if re.fullmatch(r"policy(?:0|[1-9][0-9]*)", p.name) and p.is_dir()]
    except FileNotFoundError:
        policies = []  # CPUFreq may be absent, e.g. in a virtual machine.
    result = [("cpu", p) for p in sorted(policies, key=lambda p: int(p[6:]))]
    try:
        nodes = sorted(pci.iterdir(), key=lambda p: p.name)
    except FileNotFoundError:
        if result:
            return result
        raise
    for node in nodes:
        try:
            code = int((node / "class").read_text(encoding="ascii"), 16)
            if code >> 16 not in (0x03, 0x12):  # Display or processing accelerator.
                continue
            vendor = _VENDORS.get(int((node / "vendor").read_text(encoding="ascii"), 16))
            if vendor:
                _address(node.name)
                result.append((vendor, node.name.lower()))
        except ValueError as exc:
            raise OSError(f"Invalid PCI metadata at {node}") from exc
    return result


# Use PCI class codes as well as the PnP class to include headless accelerators.
# Never interpolate user input or launch a command from a user-controlled PATH.
_PNP = r"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = $PSHOME + '\Modules'
$devices = @(Get-PnpDevice -PresentOnly)
if (!$devices.Count) { throw 'Empty PnP inventory' }
$rows = @(foreach ($dev in $devices) {
    $id = $dev.InstanceId
    if (!($id -match '^PCI\\VEN_(1002|10DE|8086)&')) { continue }
    $vendor = $Matches[1]
    if ($dev.Class -notin @('Display', 'ComputeAccelerator')) {
        $ids = @($dev.HardwareID) + @($dev.CompatibleID)
        if (!($ids -match '(?:&|\\)CC_[0-9A-F]{4}')) {
            $ids = (Get-PnpDeviceProperty -InstanceId $id -KeyName DEVPKEY_Device_CompatibleIds).Data
        }
        if (!($ids -match '(?:&|\\)CC_(03|12)[0-9A-F]{2}')) { continue }
    }
    $loc = (Get-PnpDeviceProperty -InstanceId $id -KeyName DEVPKEY_Device_LocationInfo).Data
    [pscustomobject]@{
        vendor = $vendor
        bus = (Get-PnpDeviceProperty -InstanceId $id -KeyName DEVPKEY_Device_BusNumber).Data
        address = (Get-PnpDeviceProperty -InstanceId $id -KeyName DEVPKEY_Device_Address).Data
        numbers = @([regex]::Matches($loc, '[0-9]+') | ForEach-Object { [int]$_.Value })
    }
})
ConvertTo-Json -InputObject $rows -Depth 4 -Compress
"""


def _powershell():
    get_dir = ct.WinDLL("kernel32.dll", winmode=0x800).GetSystemDirectoryW
    get_dir.argtypes, get_dir.restype = (ct.c_wchar_p, ct.c_uint), ct.c_uint
    buf = ct.create_unicode_buffer(32768)
    if not 0 < get_dir(buf, len(buf)) < len(buf):
        raise OSError("Cannot locate Windows system directory")
    return str(Path(buf.value) / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def _windows():
    try:
        proc = subprocess.run([_powershell(), "-NoLogo", "-NoProfile", "-NonInteractive",
                               "-Command", _PNP], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=30, check=True)
        rows = json.loads(proc.stdout)
    except (subprocess.SubprocessError, ValueError) as exc:
        raise OSError("Windows PnP inventory failed. Specify a verified target explicitly.") from exc
    if not isinstance(rows, list):
        raise OSError("Expected a list of Windows PnP devices")
    found = {}
    for row in rows:
        try:
            vendor = _VENDORS[int(row["vendor"], 16)]
            bus, packed, numbers = row["bus"], row["address"], row["numbers"]
            if not isinstance(numbers, list) or len(numbers) not in (3, 4):
                raise ValueError("Invalid PCI location")
            if any(type(x) is not int for x in (bus, packed, *numbers)):
                raise ValueError("Missing or non-integer PCI address")
            dev, fn = divmod(packed, 65536)
            # Windows LocationInfo adds the PCI segment before bus/device/function
            # on multi-segment systems. Verify the last three numbers independently.
            domain = numbers[0] if len(numbers) == 4 else 0
            if numbers[-3:] != [bus, dev, fn]:
                raise ValueError("Inconsistent PCI location")
            bdf = f"{domain:04x}:{bus:02x}:{dev:02x}.{fn}"
            _address(bdf)
        except (ValueError, KeyError, TypeError) as exc:
            raise OSError("Cannot verify Windows PCI address and vendor") from exc
        if bdf in found:
            raise OSError(f"Ambiguous Windows PCI address {bdf}")
        found[bdf] = vendor
    return [("cpu", "ac"), ("cpu", "dc")] + [(found[bdf], bdf) for bdf in sorted(found)]


def targets() -> list[tuple[str, str]]:
    """Return candidate (vendor, target) pairs. Query each driver's capabilities separately."""
    if sys.platform == "linux":
        return _linux()
    if sys.platform == "win32":
        return _windows()
    raise OSError(f"No hardware inventory provider for {sys.platform}")
