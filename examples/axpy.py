"""Compile and check a vector operation using the requested native backend."""

import argparse
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from hiphpclib.native import BACKENDS, compile_backend


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=BACKENDS, default="cpu")
    parser.add_argument("--arch", help="Target GPU architecture, e.g. gfx1100 or sm_86")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--list", action="store_true", help="Show available devices")
    group.add_argument("--device", type=int, default=0, help="Local device index")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        name = "axpy.exe" if os.name == "nt" else "axpy"
        executable = Path(directory) / name
        source = Path(__file__).with_suffix(".cpp")
        compile_backend(source, executable, args.backend, args.arch)
        option = "--list" if args.list else str(args.device)
        subprocess.run([str(executable), option], check=True)


if __name__ == "__main__":
    main()
