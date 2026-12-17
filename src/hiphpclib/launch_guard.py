import os


def prevent_parallel_writers(message: str = "Call hiphpclib.mpi.launch when using MPI") -> None:
    for key in ("OMPI_COMM_WORLD_SIZE", "PMI_SIZE", "PMIX_JOB_SIZE", "MSMPI_SIZE"):
        value = os.environ.get(key, "")
        if value.isdigit() and int(value) > 1:
            raise RuntimeError(message)
