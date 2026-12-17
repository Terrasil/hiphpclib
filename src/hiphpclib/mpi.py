"""MPI request loop and application-independent task execution."""

from __future__ import annotations

import pickle
from collections.abc import Callable

from .tasks import execute_batch


class MpiSession:
    """Rank zero coordinates independent tasks or user-defined collective commands. Peers wait for explicit commands."""

    def __init__(self, comm, mpi):
        self.comm = comm
        self.size = comm.size
        self.handlers = {"tasks": self._run_tasks}
        self.hosts = comm.allgather(mpi.Get_processor_name())
        self.version = mpi.Get_library_version().strip("\x00\n ")

    def topology(self, nodes: list[dict]) -> dict:
        return {
            "size": self.size,
            "hosts": len(set(self.hosts)),
            "nodes": nodes,
            "mpi": self.version,
        }

    def _run_tasks(self, batches: list[bytes] | None = None) -> bytes:
        payload = self.comm.scatter(batches, root=0)
        return execute_batch(payload)

    def register(self, command: str, operation: Callable) -> None:
        """Register the same application-specific operation on all ranks."""
        if not command or command in self.handlers or command == "stop" or not callable(operation):
            raise ValueError(f"Invalid or duplicate operation {command!r}")
        self.handlers[command] = operation

    def close(self) -> None:
        """Release per-rank resources. Subclasses can override this hook."""

    def _respond(self, command: str, args: tuple) -> list | None:
        try:
            # Test serialization before the collective. A bad user result must
            # not strand the other ranks in gather.
            result = self.handlers[command](*args)
            data = result if command == "tasks" else pickle.dumps(result, protocol=5)
            response = (data, None)
        except (Exception, SystemExit) as error:
            response = (None, f"rank {self.comm.rank}: {type(error).__name__}: {error}")
        return self.comm.gather(response, root=0)

    def request(self, command: str, *args) -> list:
        if command in ("stop", "tasks") or command not in self.handlers:
            raise ValueError(f"Unknown operation {command!r}")
        return self._dispatch(command, args, args)

    def scatter_tasks(self, batches: list[bytes]) -> list[bytes]:
        if len(batches) != self.size:
            raise ValueError("Expected one batch per MPI rank")
        # Broadcast only the command. Each rank receives its own data by scatter.
        return self._dispatch("tasks", (), (batches,))

    def _dispatch(self, command: str, peer_args: tuple, root_args: tuple) -> list:
        if self.comm.rank != 0:
            raise RuntimeError("Only rank 0 can issue commands")
        encoded = pickle.dumps(peer_args, protocol=5)
        self.comm.bcast((command, encoded), root=0)
        responses = self._respond(command, root_args)
        errors = [error for _, error in responses if error]
        if errors:
            raise RuntimeError(" | ".join(errors))
        if command == "tasks":
            return [payload for payload, _ in responses]
        return [pickle.loads(payload) for payload, _ in responses]

    def serve(self) -> int:
        try:
            while True:
                command, payload = self.comm.bcast(None, root=0)
                if command == "stop":
                    return payload[0]
                try:
                    args = pickle.loads(payload)
                except Exception as error:
                    self.comm.gather((None, f"rank {self.comm.rank}: {error}"), root=0)
                    continue
                self._respond(command, args)
        finally:
            self.close()

    def finish(self, status: int) -> None:
        try:
            self.close()
        finally:
            self.comm.bcast(("stop", (status,)), root=0)


def launch(
    coordinator: Callable[[MpiSession], int | None], *, session_type: type[MpiSession] = MpiSession
) -> int:
    try:
        from mpi4py import MPI
    except (ImportError, RuntimeError) as error:
        raise RuntimeError("Install MPI and mpi4py to use distributed execution") from error

    comm = MPI.COMM_WORLD
    session = session_type(comm, MPI)
    if comm.rank:
        return session.serve()
    status = 1
    try:
        status = coordinator(session) or 0
    except SystemExit as error:
        status = error.code if isinstance(error.code, int) else 1
    except KeyboardInterrupt:
        # A rank interrupted inside a collective cannot rejoin the control loop.
        comm.Abort(130)
        raise
    finally:
        session.finish(status)
    return status
