"""Windows x64. Isolate ADLX C++ interfaces and driver lifetime in a helper process."""

from __future__ import annotations

import hashlib
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from .clocks import _address
from .tuning import Control

_FIELDS = {
    "max_frequency_offset_mhz", "max_frequency_mhz", "voltage_offset_mv", "voltage_mv",
}
_SOURCE = Path(__file__).with_name("_adlx_bridge.cpp")
_NATIVE = ("SDK/ADLXHelper/Windows/Cpp/ADLXHelper.cpp", "SDK/Platform/Windows/WinAPIs.cpp")


def _sdk(*, board: bool = False) -> Path:
    setting = os.environ.get("HIPHPCLIB_ADLX_SDK")
    root = Path(setting) if setting else _SOURCE.resolve().parents[3] / "ADLX"
    root = root.resolve()
    headers = ("IPerformanceMonitoring.h",) if board else ("IGPUManualGFXTuning.h", "IGPUTuning.h")
    files = (*_NATIVE, "SDK/Include/ADLXDefines.h", *("SDK/Include/" + h for h in headers),
             "SDK/ADLXHelper/Windows/Cpp/ADLXHelper.h")
    if not all((root / file).is_file() for file in files):
        raise RuntimeError(
            "Missing AMD ADLX SDK. Set HIPHPCLIB_ADLX_SDK to the trusted ADLX checkout "
            "containing SDK, or HIPHPCLIB_ADLX_" + ("BOARD" if board else "BRIDGE") +
            " to the compiled helper."
        )
    return root


def _compiler(env: dict[str, str]) -> str | None:
    if env.get("VSCMD_ARG_TGT_ARCH", "").lower() not in {"x64", "amd64"}:
        return None
    for folder in env.get("PATH", "").split(os.pathsep):
        executable = Path(folder.strip('"')) / "cl.exe"
        if executable.is_absolute() and executable.is_file():
            return str(executable)
    return None


def _msvc() -> tuple[str, dict[str, str]]:
    """Use an active x64 developer prompt or import its environment without shell arguments."""
    env = dict(os.environ)
    compiler = _compiler(env)
    if compiler:
        return compiler, env
    programs = Path(env.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    locator = programs / "Microsoft Visual Studio/Installer/vswhere.exe"
    error = "ADLX needs MSVC with Desktop development with C++. Use an x64 Developer Prompt."
    if not locator.is_file():
        raise RuntimeError(error)
    res = subprocess.run([str(locator), "-latest", "-products", "*", "-requires",
                          "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                          "-property", "installationPath", "-utf8"], capture_output=True, timeout=15)
    path = res.stdout.decode("utf-8-sig").strip()
    setup = Path(path) / "VC/Auxiliary/Build/vcvars64.bat"
    if res.returncode or not setup.is_absolute() or not setup.is_file():
        raise RuntimeError(error)
    # Keep the entire command constant. Paths, including percent signs, are not shell input.
    cmd = Path(env["SYSTEMROOT"]) / "System32/cmd.exe"
    res = subprocess.run([str(cmd), "/d", "/u", "/v:off", "/s", "/c",
                          r"call .\vcvars64.bat >nul && set"], env=env,
                         cwd=setup.parent, capture_output=True, timeout=60)
    if res.returncode:
        raise RuntimeError(error)
    env = {}
    for line in res.stdout.decode("utf-16-le").splitlines():
        key, sep, value = line.partition("=")
        if key and sep:
            env[key.upper()] = value
    compiler = _compiler(env)
    if not compiler:
        raise RuntimeError(error)
    return compiler, env


def _bridge(*, board: bool = False) -> Path:
    if sys.platform != "win32" or struct.calcsize("P") != 8:
        raise RuntimeError("The AMD ADLX backend requires 64-bit Windows.")
    variable = "HIPHPCLIB_ADLX_BOARD" if board else "HIPHPCLIB_ADLX_BRIDGE"
    supplied = os.environ.get(variable)
    if supplied:
        binary = Path(supplied)
        if not binary.is_absolute() or binary.suffix.lower() != ".exe" or not binary.is_file():
            raise RuntimeError(f"{variable} must point to a trusted absolute .exe file.")
        return binary.resolve()
    root = _sdk(board=board)
    source = _SOURCE.with_name("_adlx_board.cpp") if board else _SOURCE
    digest = hashlib.sha256(source.read_bytes())
    for path in sorted((root / "SDK").rglob("*")):
        if path.is_file() and path.suffix.lower() in {".h", ".hpp", ".cpp", ".inl"}:
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    if not os.environ.get("LOCALAPPDATA"):
        raise RuntimeError("ADLX helper build requires LOCALAPPDATA.")
    cache = Path(os.environ["LOCALAPPDATA"]) / "hiphpclib/adlx"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    prefix = "adlx-board" if board else "adlx"
    binary = cache / f"{prefix}-{digest.hexdigest()[:24]}.exe"
    if binary.is_file():
        return binary
    with tempfile.TemporaryDirectory(dir=cache) as directory:
        work = Path(directory)
        compiler, env = _msvc()
        build = [compiler, "/nologo", "/std:c++17", "/EHsc", "/utf-8", "/O2", "/MT",
                 "/DUNICODE", "/D_UNICODE", "/I" + str(root), "/I" + str(root / "SDK/Include"),
                 "/Feadlx.exe", str(source.resolve()), *(str(root / p) for p in _NATIVE),
                 "/link", "user32.lib", "advapi32.lib", "version.lib", "shell32.lib", "ole32.lib"]
        result = subprocess.run(build, env=env, cwd=work, capture_output=True, timeout=180)
        if result.returncode or not (work / "adlx.exe").is_file():
            log = (result.stdout + result.stderr).decode("utf-8", errors="replace")
            raise RuntimeError(f"MSVC could not build ADLX helper ({result.returncode}): {log[-1400:]}")
        try:
            (work / "adlx.exe").rename(binary)
        except FileExistsError:
            if not binary.is_file():
                raise
    return binary


class AMDWindows:
    """ADLX manual GFX tuning, addressed by BDF on single-PCI-domain systems."""

    name = "amd-adlx"

    def __init__(self, target: str):
        domain, *address = _address(target)
        if domain:
            raise ValueError("ADLX BDF mapping does not include PCI domains other than 0000")
        self._bdf = tuple(map(str, address))
        self._exe: Path | None = None

    def _invoke(self, *args: str) -> dict[str, Control]:
        if self._exe is None:
            self._exe = _bridge()
            self.notes = {"bridge_sha256": hashlib.sha256(self._exe.read_bytes()).hexdigest(),
                          "pci_domain": "0000", "requires_single_segment": True}
        try:
            result = subprocess.run([str(self._exe), *self._bdf, *args], cwd=self._exe.parent,
                                    timeout=30, capture_output=True)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("AMD ADLX helper timed out. Check the current driver settings.") from exc
        if result.returncode:
            reason = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"AMD ADLX helper ({result.returncode}): {reason[-600:]}")
        # Ignore possible local-codepage diagnostics outside one complete protocol frame.
        lines = result.stdout.splitlines()
        starts = [i for i, line in enumerate(lines) if line.startswith(b"HIPHPCLIB-ADLX1 ")]
        ends = [i for i, line in enumerate(lines) if line == b"HIPHPCLIB-ADLX1-END"]
        expected = " ".join(("HIPHPCLIB-ADLX1", *self._bdf)).encode("ascii")
        if (len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]
                or lines[starts[0]] != expected):
            raise RuntimeError("ADLX bridge protocol or PCI mismatch")
        controls = {}
        for line in lines[starts[0]+1:ends[0]]:
            name, *values = line.decode("ascii").split()
            if name not in _FIELDS or name in controls or len(values) != 4:
                raise RuntimeError("Unexpected ADLX control description")
            value, lo, hi, step = map(int, values)
            offset = "_offset_" in name
            if (lo >= hi or step < 1 or not lo <= value <= hi or (value - lo) % step
                    or (not (lo < 0 <= hi) if offset else lo <= 0)):
                raise RuntimeError(f"Ambiguous or invalid ADLX range for {name}")
            controls[name] = Control(name, value, lo, hi, step)
        if not controls:
            raise RuntimeError("ADLX reports no readable and restorable GPU controls")
        return controls

    def read(self) -> dict[str, Control]:
        return self._invoke("read")

    def write(self, name: str, value: int) -> None:
        if name not in _FIELDS or type(value) is not int:
            raise ValueError("Unknown AMD control or non-integer request")
        item = self.read().get(name)
        if (item is None or not item.minimum <= value <= item.maximum
                or (value - item.minimum) % item.step):
            raise ValueError(f"{name} unavailable or outside the reported ADLX range")
        if value == item.value:
            return
        after = self._invoke("set", name, str(item.value), str(value))
        if name not in after or after[name].value != value:
            raise RuntimeError(f"ADLX read-back mismatch for {name}")
