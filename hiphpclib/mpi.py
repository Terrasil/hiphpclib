"""MPI launcher and Python API. Only the coordinator executes the user callback."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable

from .cli import main
from .cluster import MpiSession


def launch(coordinator: Callable[[MpiSession], int | None]) -> int:
    try:
        from mpi4py import MPI
    except (ImportError, RuntimeError) as error:
        raise RuntimeError(
            "Install MPI and run python -m pip install -r requirements-mpi.txt"
        ) from error

    comm = MPI.COMM_WORLD
    session = MpiSession(comm, MPI)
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


if __name__ == "__main__":
    try:
        sys.exit(launch(main))
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"HIPHPCLib: {error}")
