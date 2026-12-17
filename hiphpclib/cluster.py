"""Coordinator and rank service loop. Native workers never access network sockets."""

from __future__ import annotations

from contextlib import ExitStack

from .config import Candidate, Experiment, Frame, Plan, RenderConfig, sources_by_rank
from .diagnostics import doctor
from .rank import Rank
from .tasks import execute_batch
from .workers import Timing


def qualified(nodes: list[dict], field: str) -> dict:
    """Retain the MPI rank on counters, even when two hosts use equal sysfs paths."""
    return {
        f"r{rank}/{key}" if len(nodes) > 1 else key: value
        for rank, node in enumerate(nodes)
        for key, value in node[field].items()
    }


class ClusterPool(ExitStack):
    def __init__(self, session: MpiSession, config: Experiment | RenderConfig):
        super().__init__()
        self.session = session
        self.config = config
        self.cluster = None
        self.row_counts = {}
        self.inventory = {}
        self.meter_info = {}
        self._rendered = False

    def open(self, plans: tuple[Plan, ...], sources: tuple[str, ...] = ()) -> None:
        self.session.check_hosts(self.config, bool(sources))
        if sources and not isinstance(self.config, Experiment):
            raise ValueError("Energy measurement requires an experiment")
        meters = (
            sources_by_rank(self.config)
            if sources
            else {index: [] for index in range(self.session.size)}
        )
        self.callback(self.session.request, "close")
        nodes = self.session.request("open", plans, meters)
        if len({node["source_hash"] for node in nodes}) != 1:
            raise RuntimeError("Different source trees on MPI ranks. Deploy the same release.")
        self.meter_info = qualified(nodes, "meters")
        if set(self.meter_info) != set(sources):
            raise RuntimeError("MPI meter inventory differs from the configuration")
        for node in nodes:
            self.inventory.update(node.pop("workers"))
            node.pop("meters")
        self.cluster = self.session.topology(nodes)

    def prepare(self, scene: Frame, candidate: Candidate, rows: list[int], seed: int) -> None:
        self._rendered = False
        counts = self.session.request("prepare", scene, candidate, rows, seed)
        self.row_counts = {key: count for subset in counts for key, count in subset.items()}
        expected = {device.key for device in candidate.plan.devices}
        if set(self.row_counts) != expected or sum(self.row_counts.values()) != len(rows):
            raise RuntimeError("Incomplete row distribution")

    def render(self, batch: int, measured: bool = False) -> Timing:
        nodes = self.session.request("render", batch, measured)
        root = nodes[0]
        self._rendered = True
        durations = {key: ms for node in nodes for key, ms in node["worker_ms"].items()}
        energy = qualified(nodes, "domains_j")
        if measured and set(energy) != set(self.meter_info):
            raise RuntimeError("Incomplete MPI energy measurement")
        return Timing(root["batch_ms"], durations, energy, root["collect_ms"], root["remote_bytes"])

    def image(self) -> bytes:
        if not self._rendered:
            raise RuntimeError("Render before requesting the assembled image")
        # A caller may retain the reference while the next run reuses the buffer.
        return bytes(self.session.local.output)


class MpiSession:
    """Rank zero owns the search and output. Peers wait for explicit commands."""

    def __init__(self, comm, mpi):
        self.comm = comm
        self.size = comm.size
        self.local = Rank(comm, mpi)
        self.hosts = comm.allgather(mpi.Get_processor_name())
        self.version = mpi.Get_library_version().strip("\x00\n ")

    def topology(self, nodes: list[dict]) -> dict:
        return {
            "size": self.size,
            "hosts": len(set(self.hosts)),
            "nodes": nodes,
            "mpi": self.version,
        }

    def check_hosts(self, config: Experiment | RenderConfig, metered: bool) -> None:
        if len(set(self.hosts)) == self.size:
            return
        if config.cluster.distinct_hosts:
            raise ValueError("distinct_hosts requires a different host for each MPI rank")
        if metered:
            raise ValueError("Use one MPI rank per host to avoid duplicate energy counters")

    def pool(self, config: Experiment | RenderConfig) -> ClusterPool:
        return ClusterPool(self, config)

    def doctor(self) -> dict:
        return self.topology(self.request("doctor"))

    def _run_tasks(self, batches: list[bytes] | None = None) -> bytes:
        payload = self.comm.scatter(batches, root=0)
        return execute_batch(payload)

    def _perform(self, command: str, args: tuple):
        if command == "doctor":
            return {"rank": self.comm.rank, "host": self.hosts[self.comm.rank], **doctor()}
        handlers = {
            "open": self.local.open,
            "prepare": self.local.prepare,
            "render": self.local.render,
            "close": self.local.close,
            "tasks": self._run_tasks,
        }
        return handlers[command](*args)

    def _respond(self, command: str, args: tuple) -> list | None:
        try:
            response = (self._perform(command, args), None)
        except Exception as error:
            response = (None, f"rank {self.comm.rank}: {type(error).__name__}: {error}")
        return self.comm.gather(response, root=0)

    def request(self, command: str, *args) -> list:
        return self._dispatch(command, args, args)

    def scatter_tasks(self, batches: list[bytes]) -> list[bytes]:
        if len(batches) != self.size:
            raise ValueError("Expected one batch per MPI rank")
        # Broadcast only the command. Each rank receives its own data by scatter.
        return self._dispatch("tasks", (), (batches,))

    def _dispatch(self, command: str, peer_args: tuple, root_args: tuple) -> list:
        if self.comm.rank != 0:
            raise RuntimeError("Only rank 0 can issue commands")
        self.comm.bcast((command, peer_args), root=0)
        responses = self._respond(command, root_args)
        errors = [error for _, error in responses if error]
        if errors:
            raise RuntimeError(" | ".join(errors))
        return [payload for payload, _ in responses]

    def serve(self) -> int:
        try:
            while True:
                command, args = self.comm.bcast(None, root=0)
                if command == "stop":
                    return args[0]
                self._respond(command, args)
        finally:
            self.local.close()

    def finish(self, status: int) -> None:
        self.local.close()
        self.comm.bcast(("stop", (status,)), root=0)
