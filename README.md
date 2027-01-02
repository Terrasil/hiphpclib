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
  driver's system DLL, a present AMD GPU matching bus, device and function,
  and support for [GFXCLK in MHz](https://gpuopen-librariesandsdks.github.io/adl/adl__defines_8h_source.html).
  When one GPU exposes [multiple logical handles](https://gpuopen-librariesandsdks.github.io/adl/structAdapterInfo.html),
  the probe requires distinct indices and an identical nonzero ID from
  [ADL2_Adapter_ID_Get](https://gpuopen-librariesandsdks.github.io/adl/adapter_8h.html).
  The first verified handle returning a positive GFXCLK stays selected
  for that session. After enumeration, `describe()["gpu"]["adl"]` reports
  numeric adapter fields, candidate indices, the match decision and selected
  index. A missing selection means no working clock has been found yet.
  Driver paths, device strings and physical IDs are omitted.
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

## Programmatic frequency and voltage control

Use 64-bit Python on Windows or Linux. Discovery and planning do not change
hardware. A returned field has a readable setting and a known range. The driver
can still deny a write. Read the actual clock under load separately. A setting
or offset is not a measurement of voltage, frequency or energy.

```python
from hiphpclib import tuning

for vendor, target in tuning.targets():
    try:
        print(vendor, target, tuning.inspect(vendor, target))
    except (OSError, RuntimeError, ValueError) as error:
        print(vendor, target, error)
```

Select a physical GPU by full PCI address. `targets()` lists candidates and
can include integrated GPUs with no accessible settings. Use a known address
directly if system enumeration fails. Only use fields returned for the device.
All values are integers. Check `minimum`, `maximum`, `step` and `choices`.
A nonempty list of choices takes precedence over intermediate values.

| Platform | API and target | Clock setting | Voltage setting |
| --- | --- | --- | --- |
| AMD GPU, Windows x64 | [ADLX ManualGraphicsTuning2](https://gpuopen.com/manuals/adlx/adlx-sdk-references/adlx-interfaces/gpu-tuning/iadlxmanualgraphicstuning2/), domain 0000 | `max_frequency_offset_mhz` or `max_frequency_mhz` | `voltage_offset_mv` or `voltage_mv` when unambiguous |
| AMD GPU, Linux | [AMDGPU OverDrive](https://docs.kernel.org/gpu/amdgpu/thermal.html) | `frequency_offset_mhz` or `max_frequency_mhz` | `voltage_offset_mv` with explicit VDDGFX bounds |
| NVIDIA GPU, Windows and Linux | [NVML](https://docs.nvidia.com/deploy/nvml-api/), graphics P0 or legacy GPC | `frequency_offset_mhz` | NVML provider has no independent voltage control |
| NVIDIA GPU, Linux X11 | [NV-CONTROL](https://github.com/NVIDIA/nvidia-settings), local display and exact GPU UUID | Same NVML provider | `voltage_offset_uv` only if a writable GPUOverVoltageOffset range is exposed. May be positive only |
| Intel GPU, Windows and Linux | [Level Zero Sysman](https://oneapi-src.github.io/level-zero-spec/level-zero/latest/sysman/api/apis/frequency.html), single controllable GPU domain | `max_frequency_mhz` at a supported integer step | `voltage_offset_mv` only via the optional deprecated OC API, with an existing interpolative curve and a reversible setting |
| CPU, Windows | [PowrProf](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/options-for-perf-state-engine-maxfrequency), `cpu` with `ac` or `dc` | `max_frequency_mhz` in the active plan. Zero means no limit | Unavailable |
| CPU, Linux | [CPUFreq](https://docs.kernel.org/admin-guide/pm/cpufreq.html), `cpu` with `policyN` | `max_frequency_khz` for all CPUs in that policy | Unavailable |

Navi4+ uses signed offsets. A negative offset shifts a driver setting relative
to its base value. It is not a fixed clock or an absolute voltage. GPU support
depends on the card, firmware, drivers and privileges. Read-only sensors do
not imply tuning support. A GPU voltage change can lead to instability,
incorrect results, crashes or damage. Never assume every value in a driver
range is suitable. The runtime does not unlock hardware or change power caps.

### Drivers and build

- Windows AMD requires the display driver, MSVC x64 with the Windows SDK and
  the [official ADLX SDK](https://github.com/GPUOpen-LibrariesAndSDKs/ADLX).
  For a source checkout, clone ADLX next to the hiphpclib directory. For an
  installed package, set `HIPHPCLIB_ADLX_SDK` to the trusted checkout root
  containing `SDK`. The bridge builds on demand in the user's local app data.
  Alternatively set `HIPHPCLIB_ADLX_BRIDGE` to the absolute path of your
  trusted x64 build of `_adlx_bridge.cpp`. Use single-segment PCI systems
  with ADLX. A driver requesting a global reset is rejected.
- Linux AMD requires a supported readable table in `pp_od_clk_voltage` and
  write access for applying a setting. Manual mode is entered if required
  and restored afterwards. Use no other tuning tools or pending edits.
  Per-level and ambiguous legacy tables are excluded.
- NVIDIA requires the vendor NVML driver. Optional Linux voltage support
  also needs a local X display and `/usr/bin/nvidia-settings`.
- Intel requires the Level Zero loader with Sysman. The library preserves
  the minimum clock, voltage target and active OC mode. It does not enable OC.
- CPU limits are operating-system policies. Firmware, power source, other CPU
  classes and thermal controls can affect the outcome. Keep the same active
  power plan until the session ends.

### Scope, restore and recovery

Provide a trusted, unique journal path outside the source tree. No action
occurs when the following function is defined.

```python
def run_at_setting(vendor, target, field, value, journal_path, workload):
    request = {field: value}
    preview = tuning.plan(vendor, target, **request)
    with tuning.temporary(vendor, target, **request, expected_plan=preview,
                          journal=journal_path, confirm=True) as snapshot:
        return workload(snapshot["applied"])
```

`plan()` and `temporary()` refuse increases and positive offsets by default.
An increase requires `allow_increase=True` in both calls. No-op requests are
rejected. Multiple fields can be provided in one call. They are applied in
order, verified by read-back, then restored in reverse order. A failure can
occur between writes. Use `contextlib.ExitStack` with a separate journal
per target to group multiple devices. Locks protect sessions for the same
OS user. They cannot exclude other software or other users.

Restoration runs on normal exit and Python exceptions. A failed restoration
raises `tuning.RestoreError`. Stop using the device and check the settings.
Forced termination or power loss can interrupt cleanup. After checking that
the machine, adapter, driver and initial state still match, a trusted, pending
local journal can be replayed via `tuning.recover(journal_path, confirm=True)`.
It checks the reported identity and expected states, then verifies restoration.
Never use a downloaded journal or another machine's report for this purpose.
Keep the original file safe. A PCI address alone cannot distinguish replacement
hardware. No factory reset or automatic recovery at startup is performed.

## Read-only GPU board power

```python
from hiphpclib.board import BoardMonitor

with BoardMonitor(pci="0000:03:00.0", interval_ms=100) as board:
    do_work()
print(board.describe())
print(board.samples)
```

On Windows x64, the independent reader uses the same ADLX SDK installation
as the tuning provider. It builds a separate helper on first use. Alternatively
point `HIPHPCLIB_ADLX_BOARD` to a trusted absolute path to the executable
built from `_adlx_board.cpp`. The reader verifies the PCI address, checks
[metric support](https://gpuopen.com/manuals/adlx/adlx-sdk-references/adlx-interfaces/performance-monitoring/iadlxgpumetricssupport/issupportedgputotalboardpower/)
and requests [GPUTotalBoardPower](https://gpuopen.com/manuals/adlx/adlx-sdk-references/adlx-interfaces/performance-monitoring/iadlxgpumetrics/gputotalboardpower/)
in watts. It does not change any driver setting or sampling policy.

The midpoint of a host read is `unix_ns`. The optional ADLX timestamp
is `driver_ms`. A polling interval is not a guarantee of sensor freshness.
Unsupported drivers and platforms produce a diagnostic and no board watts.
This monitor does not infer a conversion from raw ADL channels. Keep GPU
board energy, ASIC energy and whole-system energy separate.
