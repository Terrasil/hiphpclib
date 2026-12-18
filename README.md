# HIPHPCLib

**HIP High-Performance Computing Library**

HIPHPCLib is a Python library for distributing tasks, measuring execution time and energy consumption, and performing multi-objective optimization on systems with CPUs and GPUs. It also includes a C++17 header for sharing code between HIP and CUDA. HIP stands for [Heterogeneous-compute Interface for Portability](https://rocm.blogs.amd.com/software-tools-optimization/hipify/README.html).

## Installation and first example

Python 3.11 or later is all you need to run Python tasks locally. Activate your Python environment and run the following command from the root of the library repository.

```bash
python -m pip install .
```

You can now import the package from any directory. If you plan to modify the library, use `python -m pip install -e .` for an editable installation.

```python
from math import sqrt

from hiphpclib import map_tasks

if __name__ == "__main__":
    results = map_tasks(sqrt, [4, 9, 16, 25], workers=2)
    print(results)
```

## Library overview

| Interface | Purpose |
| --- | --- |
| [map_tasks](docs/zadania.md) | Distribute independent tasks across local processes or MPI ranks with configurable weights per rank. Results retain the input order. |
| [optimize](docs/optymalizacja.md) | Benchmark user-defined functions with warm-up runs and repeated measurements, compute medians, apply constraints, and identify the Pareto front. |
| `Device`, `Plan`, `partition`, `weights` | Describe devices, derive workload shares from execution times, and partition indices deterministically. |
| [create_meter, discover](docs/energia.md) | Read CPU and GPU energy counters or an external energy meter. |
| [MpiSession, launch](docs/klaster.md) | Coordinate MPI ranks, run local operations on each rank, and extend the command protocol in your application. |
| [compile_backend, include_dir](docs/native.md) | Compile external C++17 programs and GPU code, and locate the shared HIP and CUDA header. |

## Examples

After installation, run these commands from the repository root.

```bash
python -m examples.tasks --workers 2
python -m examples.optimize
python -m examples.axpy --backend cpu
```

The AXPY example requires a compiler. To run it on a GPU, install the appropriate SDK and select `--backend amd`, `--backend cuda`, or `--backend nvidia`. Your application supplies the GPU code. Passing a Python function to `map_tasks` does not compile it for the GPU.

## MPI

Once your MPI environment is ready, install the optional dependency. The Open MPI task example launches two ranks and assigns three times as many tasks to rank 1 as to rank 0.

```bash
python -m pip install ".[mpi]"
mpiexec -n 2 --bind-to none python -m examples.tasks --mpi --weights 1 3
mpiexec -n 2 --bind-to none python -m examples.optimize --mpi
```

## Tests

```bash
python -m unittest discover -s tests -v
python tests/mpi_tasks.py
```

The second command requires three MPI process slots. For correctness tests on a single host with Open MPI, you can set `MPIEXEC_FLAGS="--bind-to none --oversubscribe"`.
