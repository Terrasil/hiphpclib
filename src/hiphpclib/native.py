"""Compile one C++ source file for a selected host or GPU backend."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

BACKENDS = ("cpu", "amd", "nvidia", "cuda")


def include_dir() -> Path:
    """Return the directory to add to the C++ include search path."""
    return Path(__file__).resolve().parent / "include"


def build_command(
    source: Path,
    output: Path,
    backend: str,
    arch: str | None = None,
) -> list[str]:
    """Describe the command without running it. HIP targets also need HIP_PLATFORM."""
    if backend not in BACKENDS:
        raise ValueError(f"Unknown backend {backend!r}, expected one of {BACKENDS}")
    if backend == "cpu":
        if arch is not None:
            raise ValueError("arch applies to GPU builds only")
        compiler = os.environ.get("CXX", "g++")
        if Path(compiler).stem.lower() in {"cl", "clang-cl"}:
            return [
                compiler, "/nologo", "/O2", "/EHsc", "/std:c++17", "/fp:precise",
                "/I" + str(include_dir()), "/TP", str(source),
                "/Fo" + str(output) + ".obj", "/Fe" + str(output),
            ]
        command = [compiler, "-O3", "-std=c++17", "-ffp-contract=off", "-pthread", "-x", "c++"]
    elif backend == "cuda":
        command = ["nvcc", "-std=c++17", "-O3", "-x", "cu", "--fmad=false", "-DHIPHPCLIB_CUDA"]
    else:
        language = "hip" if backend == "amd" else "cu"
        command = ["hipcc", "-std=c++17", "-O3", "-x", language]
        command.append("-ffp-contract=off" if backend == "amd" else "--fmad=false")

    if arch is not None:
        if not arch or any(char.isspace() for char in arch):
            raise ValueError("Specify a single GPU architecture")
        flag = "--offload-arch" if backend == "amd" else "-arch"
        command.append(f"{flag}={arch}")
    return [*command, "-I", str(include_dir()), str(source), "-o", str(output)]


def compile_backend(
    source: Path,
    output: Path,
    backend: str,
    arch: str | None = None,
) -> list[str]:
    """Build a standalone executable, isolating the target selection to the compiler."""
    command = build_command(source, output, backend, arch)
    if not Path(source).is_file():
        raise FileNotFoundError(source)
    if Path(source).resolve() == Path(output).resolve():
        raise ValueError("Output must be different from the source file")
    env = os.environ.copy()
    if backend in ("amd", "nvidia"):
        env["HIP_PLATFORM"] = backend
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(command, env=env, check=True)
    return command
