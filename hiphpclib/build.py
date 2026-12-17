"""Compile one isolated executable per backend, keeping the CPU build independent."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
BIN = BUILD / "bin"
BACKENDS = ("cpu", "amd", "nvidia", "cuda")


def binary(backend: str) -> Path:
    suffix = ".exe" if os.name == "nt" else ""
    return BIN / f"hiphpclib_{backend}{suffix}"


def compile_worker(target: str, arch: str | None = None) -> None:
    BIN.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    if target == "cpu":
        if arch:
            raise ValueError("--arch applies to GPU builds only")
        if shutil.which("cmake"):
            configure = ["cmake", "-S", ".", "-B", "build", "-DCMAKE_BUILD_TYPE=Release"]
            subprocess.run(configure, cwd=ROOT, check=True)
            command = ["cmake", "--build", "build", "--config", "Release", "--parallel"]
        else:
            compiler = env.get("CXX", "g++")
            command = [
                compiler,
                "-O3",
                "-std=c++17",
                "-ffp-contract=off",
                "-pthread",
                "native/cpu.cpp",
                "-o",
                str(binary(target).relative_to(ROOT)),
            ]
    elif target == "cuda":
        command = ["nvcc", "-DHIPHPCLIB_CUDA", "-std=c++17", "-O3", "--fmad=false"]
        if arch:
            command.append(f"-arch={arch}")
        command.extend(["native/gpu.cu", "-o", str(binary(target).relative_to(ROOT))])
    else:
        env["HIP_PLATFORM"] = target
        language = "hip" if target == "amd" else "cu"
        command = ["hipcc", "-std=c++17", "-O3", "-x", language]
        command.append("-ffp-contract=off" if target == "amd" else "--fmad=false")
        if arch:
            option = "--offload-arch" if target == "amd" else "-arch"
            command.append(f"{option}={arch}")
        command.extend(["native/gpu.cu", "-o", str(binary(target).relative_to(ROOT))])
    subprocess.run(command, cwd=ROOT, env=env, check=True)
    metadata = {
        "command": command,
        "platform": platform.platform(),
        "target": target,
        "arch": arch,
    }
    cache = BUILD / "CMakeCache.txt"
    if target == "cpu" and command[0] == "cmake":
        info = BUILD / "compiler.txt"
        metadata["compiler"] = info.read_text(encoding="utf-8").strip()
        metadata["cmake"] = [
            line
            for line in cache.read_text(encoding="utf-8").splitlines()
            if line.startswith(
                ("CMAKE_CXX_COMPILER:", "CMAKE_CXX_FLAGS:", "CMAKE_CXX_FLAGS_RELEASE:")
            )
        ]
    else:
        version = subprocess.run(
            [command[0], "--version"], env=env, capture_output=True, check=False
        )
        metadata["compiler"] = version.stdout.decode(errors="replace").strip()
    binary(target).with_suffix(".json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(f"Built {binary(target)}")
