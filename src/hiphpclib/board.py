"""Optional whole-GPU-board telemetry in W from a single ADLX helper on Windows x64."""
from __future__ import annotations

import hashlib
import math
import queue
import subprocess
import sys
import threading
import time
from contextlib import suppress

from ._amd_windows import _bridge
from .clocks import _address

__all__ = ["BoardMonitor"]
_SOURCE = "ADLX GPUTotalBoardPower"
_PREFIX = b"HIPHPCLIB-TBP1 "


class _Reader:
    """One outstanding request at a time. Discard the process on protocol or timeout errors."""

    def __init__(self, pci):
        domain, *bdf = _address(pci)
        if domain:
            raise OSError("ADLX board monitoring requires a single PCI segment 0000")
        args = list(map(str, bdf))
        exe = _bridge(board=True)
        self.sha256 = hashlib.sha256(exe.read_bytes()).hexdigest()
        self.messages = queue.Queue()
        self.child = subprocess.Popen(
            [str(exe), *args], cwd=exe.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.closed = False

        def pump():
            try:
                for line in self.child.stdout:
                    if line.startswith(_PREFIX):
                        self.messages.put(line[len(_PREFIX):].strip())
            finally:
                self.messages.put(None)

        try:
            threading.Thread(target=pump, daemon=True).start()
            msg = self._receive(15)
            if len(msg) != 5 or msg[:4] != ["READY", *args]:
                raise OSError("ADLX board helper PCI mismatch or invalid header")
            interval = int(msg[4])
            self.driver_interval_ms = interval if interval > 0 else None
        except BaseException:
            self.close()
            raise

    def _receive(self, timeout):
        try:
            line = self.messages.get(timeout=timeout)
        except queue.Empty as exc:
            raise OSError("ADLX board helper timed out") from exc
        if line is None:
            raise OSError("ADLX board helper exited")
        msg = line.decode("ascii").split()
        if msg[:1] == ["ERROR"]:
            raise OSError(" ".join(msg[1:]) or "ADLX board helper failed")
        return msg

    def read(self):
        self.child.stdin.write(b"read\n")
        self.child.stdin.flush()
        msg = self._receive(2)
        if len(msg) == 2 and msg[0] == "MISSING":
            return None, None, f"ADLX board power missing or nonpositive (status {int(msg[1])})"
        if len(msg) != 3 or msg[0] != "SAMPLE":
            raise OSError("Unexpected ADLX board power response")
        watts, stamp = float(msg[1]), int(msg[2])
        if not math.isfinite(watts) or watts <= 0 or stamp < -1:
            raise OSError("Invalid ADLX board reading")
        return watts, stamp if stamp >= 0 else None, None

    def close(self):
        if self.closed:
            return
        self.closed = True
        with suppress(OSError):
            self.child.stdin.close()
        try:
            self.child.wait(timeout=1)
        except subprocess.TimeoutExpired:
            with suppress(OSError):
                self.child.kill()
            with suppress(OSError, subprocess.TimeoutExpired):
                self.child.wait(timeout=2)
        with suppress(OSError):
            self.child.stdout.close()


class BoardMonitor:
    """Read board watts for an AMD GPU. A missing provider never blocks a workload.

    Host timestamps are Unix ns. driver_ms is ADLX TimeStamp in milliseconds when
    available. Poll cadence does not establish hardware update cadence. Treat this
    as GPU board telemetry only. No driver tuning or tracking settings are changed.
    """

    def __init__(self, pci: str, interval_ms: int = 100):
        if type(interval_ms) is not int or not 1 <= interval_ms <= 3_600_000:
            raise ValueError("Invalid board sampling interval")
        self.pci = pci
        self.interval_ms = interval_ms
        self.samples: list[dict] = []
        self._stop = threading.Event()
        self._thread = None
        self._reader = None
        self._started = False
        self._info = {}

    def _collect(self):
        start = time.time_ns()
        try:
            watts, driver_ms, reason = self._reader.read()
        except Exception as exc:
            # Do not let a reply to a timed-out request be treated as a fresh sample.
            watts, driver_ms, reason = None, None, str(exc) or type(exc).__name__
            self._stop.set()
        end = time.time_ns()
        if reason:
            self._info["last_read_error"] = reason
        self.samples.append(dict(start_ns=start, end_ns=end, unix_ns=(start + end) // 2,
                                 board_w=watts, driver_ms=driver_ms))

    def _loop(self):
        period = self.interval_ms / 1000
        target = time.monotonic() + period
        while not self._stop.wait(max(0.0, target - time.monotonic())):
            self._collect()
            target += period
            if target < time.monotonic():
                target = time.monotonic() + period

    def describe(self) -> dict:
        records = self.samples.copy()
        valid = sum(r["board_w"] is not None for r in records)
        result = dict(self._info, pci=self.pci, source=_SOURCE, unit="W", scope="GPU board",
                      time_basis="host read midpoint, Unix ns", interval_ms=self.interval_ms,
                      samples=len(records), valid_samples=valid, available=valid > 0)
        if not valid:
            result.setdefault("reason", result.get("last_read_error", "No board power readings"))
        return result

    def __enter__(self):
        if self._started:
            raise RuntimeError("Use a new BoardMonitor per session")
        self._started = True
        if sys.platform != "win32":
            self._info["reason"] = "ADLX board monitor requires 64-bit Windows"
            return self
        try:
            self._reader = _Reader(self.pci)
            self._info.update(bridge_sha256=self._reader.sha256,
                              driver_interval_ms=self._reader.driver_interval_ms)
            self._collect()
            if not self._stop.is_set():
                thread = threading.Thread(target=self._loop, daemon=True)
                thread.start()
                self._thread = thread
        except Exception as exc:
            self._info["reason"] = str(exc) or type(exc).__name__
            self._close()
        except BaseException:
            self._close()
            raise
        return self

    def _close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        if self._reader is not None:
            with suppress(Exception):
                self._reader.close()

    def __exit__(self, *_):
        self._close()
