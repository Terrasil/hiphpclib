# HIPHPCLib

HIPHPCLib is a Python 3.11+ runtime for application-defined tasks. It can
run Python functions locally or across MPI ranks, manage native processes
and compile application-provided CPU, HIP and CUDA programs.

## Install

```sh
python -m pip install .
```

For distributed runs, install a compatible MPI implementation and use
`python -m pip install ".[mpi]"` in the same environment on each node.
Local execution uses only the Python standard library.

## Python tasks

```python
from math import sqrt
from hiphpclib import map_tasks

if __name__ == "__main__":
    print(map_tasks(sqrt, [4, 9, 16, 25], workers=2))
```

The result order matches the input order. For multiprocessing, functions
and arguments must be serializable and importable by the worker processes.

## MPI

Save this program as `demo.py` and run `mpiexec -n 2 python demo.py`.

```python
from math import sqrt
from hiphpclib import map_tasks
from hiphpclib.mpi import launch


def compute(session):
    print(map_tasks(sqrt, [4, 9, 16, 25], session=session, weights=[1, 3]))


if __name__ == "__main__":
    raise SystemExit(launch(compute))
```

The coordinator assigns tasks using the supplied rank weights. Applications
can register their own collective operations on `MpiSession`.

## Native programs

- `compile_backend(source, output, backend, arch=None)` builds a C++17
  executable. Backends are `cpu`, `amd`, `nvidia` and `cuda`.
- `NativeProcess(argv, shutdown=None)` opens an executable with binary
  input and output streams and closes it on context exit. Applications
  define the protocol and may supply shutdown bytes.
- `include_dir()` locates `hiphpclib/runtime.hpp` for device enumeration,
  memory transfers and synchronization using HIP or CUDA.

Native builds need a suitable C++ compiler, hipcc or nvcc. Running GPU code
also requires compatible drivers and hardware.
