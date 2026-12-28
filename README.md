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
- `NativeProcess(argv, *, shutdown=None, env=None, stderr=None)` opens an executable with binary
  input and output streams and closes it on context exit. Applications
  define the protocol and may supply shutdown bytes. Pass a complete child
  environment mapping to isolate process settings. The parent stays unchanged.
  An optional open binary file receives diagnostics and remains owned by the caller.
- `include_dir()` locates `hiphpclib/runtime.hpp` for device enumeration,
  memory transfers and synchronization using HIP or CUDA.

Native builds need a suitable C++ compiler, hipcc or nvcc. Running GPU code
also requires compatible drivers and hardware.

## Read-only clock sampling

```python
import time
from hiphpclib.clocks import ClockMonitor

with ClockMonitor(pci="0000:03:00.0", interval_ms=200) as monitor:
    time.sleep(2)  # Replace with the workload.
print(monitor.describe())
print(monitor.samples)
```

Supply the physical PCI address reported for the selected GPU. Omit it for CPU
sampling alone. Use one monitor per session. The monitor only reads sensors.
It does not set clocks, voltage or power limits. On a missing or ambiguous
sensor it records `None` and reports the reason via `describe()`.

- On Windows, `cpu_mhz` averages [CurrentMhz](https://learn.microsoft.com/en-us/windows/win32/power/processor-power-information-str)
  for logical processors. This is a system throttle indicator. It can miss
  boost changes and does not establish a fixed physical clock.
- For AMD GPUs on 64-bit Windows, the optional
  [ADL2](https://gpuopen-librariesandsdks.github.io/adl/overdrive8_8h.html)
  probe runs in a separate Python process. It requires the installed AMD
  driver's system DLL, a unique present AMD adapter matching bus, device and
  function, and support for [GFXCLK in MHz](https://gpuopen-librariesandsdks.github.io/adl/adl__defines_8h_source.html).
  ADL lacks a segment field, so sampling is restricted to single-segment
  machines with PCI domain `0000`. Do not use ADL for multi-segment systems.
- On Linux, `cpu_mhz` averages [scaling_cur_freq](https://docs.kernel.org/admin-guide/pm/cpufreq.html)
  across CPUFreq policies and may reflect a requested state. `gpu_mhz` reads
  [amdgpu freq1_input](https://docs.kernel.org/gpu/amdgpu/thermal.html)
  from the specified PCI device and converts Hz to MHz.

Each observation includes `start_ns`, `end_ns` and their midpoint `unix_ns`,
all host Unix time in nanoseconds. Driver sensor updates can be slower than
the requested interval. A reading describes a host query and carries no
guarantee of hardware sample freshness. Keep read windows wholly inside the
interval being measured and check actual coverage. No frequencies are
extrapolated. Clock telemetry alone does not measure energy.

The same Windows ADL query also records optional GPU channels when the
driver marks them supported. Each channel is independent. A missing clock
reading does not suppress valid temperature or power readings.

| Field | AMD PMLOG sensor index | Stored value |
| --- | ---: | --- |
| `gpu_board_power_raw` | 73 | Raw board sensor integer |
| `gpu_asic_power_raw` | 23 | Raw ASIC sensor integer |
| `gpu_edge_c` | 8 | Die edge temperature in °C |
| `gpu_hotspot_c` | 27 | Die hotspot temperature in °C |

The power channels retain their driver values without conversion. Verify
their scope, units, scaling and accuracy on the actual device before use.
Neither channel measures wall energy. Their scopes can overlap. Do not sum
them. The optional sensor metadata reports separate coverage counts.
