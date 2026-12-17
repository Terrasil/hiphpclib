"""A small protocol for long-lived native processes on one machine."""

from __future__ import annotations

import subprocess
import sys
import time
from contextlib import ExitStack
from dataclasses import dataclass

from .build import binary
from .config import ALGORITHMS, SCENES, Candidate, Device, Frame, Plan
from .energy import create_meter
from .images import PIXEL_BYTES


def partition(count: int, devices: tuple[Device, ...]) -> list[list[int]]:
    """Smooth weighted round robin over positions in the requested row list."""
    if count < len(devices) or not devices:
        raise ValueError("Too few rows for the device plan")
    total = sum(device.weight for device in devices)
    credits = [0] * len(devices)
    groups = [[] for _ in devices]
    for row in range(count):
        for index, device in enumerate(devices):
            credits[index] += device.weight
        winner = max(range(len(devices)), key=credits.__getitem__)
        groups[winner].append(row)
        credits[winner] -= total
    if any(not group for group in groups):
        raise ValueError("A device would be idle. Increase the row count or adjust weights.")
    return groups


class Worker:
    def __init__(self, device: Device):
        self.device = device
        path = binary(device.backend)
        if not path.is_file():
            raise RuntimeError(f"Missing worker. Run python run.py build {device.backend}")
        self.process = subprocess.Popen(
            [str(path), str(device.index)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self.input = self.process.stdin
        self.output = self.process.stdout
        try:
            self.description = self.response("READY 2 ")
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self.process.poll() is None:
            try:
                self.send("quit")
                self.process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                self.process.kill()
                self.process.wait()
        self.input.close()
        self.output.close()

    def send(self, command: str) -> None:
        self.input.write((command + "\n").encode("ascii"))
        self.input.flush()

    def response(self, prefix: str) -> str:
        line = self.output.readline().decode("utf-8", errors="replace").rstrip()
        if not line.startswith(prefix):
            raise RuntimeError(f"{self.device.key} worker stopped or sent invalid reply {line!r}")
        return line[len(prefix) :]

    def pixels(self, size: int) -> bytes:
        self.send("read")
        data = self.output.read(size)
        if len(data) != size:
            raise RuntimeError(f"Incomplete image from {self.device.key}")
        return data


@dataclass(frozen=True)
class Timing:
    batch_ms: float
    worker_ms: dict[str, float]
    domains_j: dict[str, float]
    collect_ms: float | None = None
    remote_bytes: int = 0


class Pool(ExitStack):
    def __init__(self):
        super().__init__()
        if sys.byteorder != "little":
            raise RuntimeError("The binary image protocol requires a little-endian host")
        self.workers: dict[str, Worker] = {}
        self.active: list[tuple[Worker, list[int]]] = []
        self.width = 0
        self.cluster = None
        self.meter = create_meter([])

    @property
    def inventory(self) -> dict:
        from .records import worker_metadata

        return worker_metadata(self)

    @property
    def meter_info(self) -> dict:
        return self.meter.describe()

    @property
    def row_counts(self) -> dict[str, int]:
        return {worker.device.key: len(rows) for worker, rows in self.active}

    def open(self, plans: tuple[Plan, ...], sources: tuple[str, ...] = ()) -> None:
        self.meter = create_meter(list(sources))
        for plan in plans:
            for device in plan.devices:
                if device.key not in self.workers:
                    worker = Worker(device)
                    self.callback(worker.close)
                    self.workers[device.key] = worker

    def prepare(self, scene: Frame, candidate: Candidate, rows: list[int], seed: int) -> None:
        devices = candidate.plan.devices
        groups = partition(len(rows), devices)
        shards = list(zip(devices, groups, strict=True))
        self.prepare_shards(scene, candidate, rows, seed, shards)

    def prepare_shards(
        self,
        scene: Frame,
        candidate: Candidate,
        rows: list[int],
        seed: int,
        shards: list[tuple[Device, list[int]]],
    ) -> None:
        self.width = scene.width
        self.active.clear()
        if isinstance(scene.scene, str):
            scene_id = SCENES.index(scene.scene)
            geometry = ""
        else:
            scene_id = len(SCENES)
            geometry = " " + scene.scene.payload
        for device, positions in shards:
            worker = self.workers[device.key]
            fields = (
                scene.width,
                scene.height,
                candidate.samples,
                candidate.depth,
                scene_id,
                ALGORITHMS.index(scene.algorithm),
                seed,
                device.tuning,
                len(positions),
            )
            requested = " ".join(str(rows[index]) for index in positions)
            header = " ".join(map(str, fields))
            worker.send(f"prepare {header} {requested}{geometry}")
            worker.response("OK")
            self.active.append((worker, positions))

    def render(self, batch: int, measured: bool = False) -> Timing:
        # Send all requests before waiting for any completion. The outer wall
        # clock includes dispatch, the slowest shard, GPU readback and barriers.
        if measured:
            self.meter.start()
        start = time.perf_counter_ns()
        for worker, _ in self.active:
            worker.send(f"render {batch}")
        durations = {}
        for worker, _ in self.active:
            durations[worker.device.key] = float(worker.response("DONE "))
        elapsed = (time.perf_counter_ns() - start) / 1e6
        energy = self.meter.stop() if measured else {}
        return Timing(elapsed, durations, energy)

    def image(self) -> bytes | bytearray:
        stride = self.width * PIXEL_BYTES
        count = sum(len(positions) for _, positions in self.active)
        if len(self.active) == 1:
            return self.active[0][0].pixels(count * stride)
        result = bytearray(count * stride)
        for worker, positions in self.active:
            data = worker.pixels(len(positions) * stride)
            for i, index in enumerate(positions):
                result[index * stride : (index + 1) * stride] = data[i * stride : (i + 1) * stride]
        return result
