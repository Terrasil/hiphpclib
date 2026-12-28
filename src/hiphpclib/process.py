"""Manage a persistent child process with application-defined binary I/O."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from typing import IO


class NativeProcess(AbstractContextManager):
    """Own a child's streams and lifetime. The caller defines the wire protocol."""

    def __init__(
        self,
        argv: Sequence[str | os.PathLike[str]],
        *,
        shutdown: bytes | None = None,
        env: Mapping[str, str] | None = None,
        stderr: IO[bytes] | None = None,
    ):
        if not argv or isinstance(argv, (str, bytes)):
            raise ValueError("Provide the executable and its arguments as a sequence")
        if shutdown is not None and not isinstance(shutdown, bytes):
            raise TypeError("shutdown must be bytes or None")
        self._shutdown = shutdown
        self.process = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, stderr=stderr
        )
        self.input = self.process.stdin
        self.output = self.process.stdout

    def close(self) -> None:
        """Send an optional shutdown message, close stdin and reap the child."""
        if self.process.poll() is None:
            try:
                if not self.input.closed:
                    if self._shutdown:
                        self.input.write(self._shutdown)
                    self.input.close()
                self.process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                self.process.kill()
                self.process.wait()
        try:
            self.input.close()
        except BrokenPipeError:
            pass
        finally:
            self.output.close()

    def __exit__(self, *exc_info) -> None:
        self.close()
