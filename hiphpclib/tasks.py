"""Ordered mapping of independent Python tasks locally or across MPI ranks."""

from __future__ import annotations

import pickle
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from typing import TYPE_CHECKING, TypeVar

from .execution import prevent_parallel_writers

if TYPE_CHECKING:
    from .cluster import MpiSession

T = TypeVar("T")
R = TypeVar("R")


def _batch_sizes(count: int, size: int, weights: Sequence[int] | None) -> list[int]:
    """Apportion whole tasks by largest remainder, breaking ties by rank."""
    shares = [1] * size if weights is None else list(weights)
    if len(shares) != size or any(type(w) is not int or w < 0 for w in shares):
        raise ValueError("Provide one non-negative integer weight per MPI rank")
    total = sum(shares)
    if total == 0:
        raise ValueError("At least one MPI rank needs a positive weight")

    sizes = [count * weight // total for weight in shares]
    residues = [count * weight % total for weight in shares]
    priority = sorted(range(size), key=residues.__getitem__, reverse=True)
    for rank in priority[: count - sum(sizes)]:
        sizes[rank] += 1
    return sizes


def _encode(value: object, description: str) -> bytes:
    try:
        return pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    except Exception as error:
        raise ValueError(f"Cannot serialize {description}: {error}") from error


def execute_batch(payload: bytes) -> bytes:
    """Decode and encode inside the rank's error handler, outside MPI collectives."""
    if not payload:
        return b""
    fn, offset, batch = pickle.loads(payload)
    outputs = []
    for index, item in enumerate(batch, start=offset):
        try:
            outputs.append(fn(item))
        except (Exception, SystemExit) as error:
            raise RuntimeError(f"task {index}: {type(error).__name__}: {error}") from error
    return _encode(outputs, "task results")


def _distributed_map(
    fn: Callable[[T], R],
    items: list[T],
    session: MpiSession,
    weights: Sequence[int] | None,
) -> list[R]:
    sizes = _batch_sizes(len(items), session.size, weights)
    if not items:
        return []

    # Finish serialization before sending the command. A bad input must not
    # leave other ranks waiting for a scatter that will never start.
    batches = []
    offset = 0
    for rank, count in enumerate(sizes):
        batch = items[offset : offset + count]
        payload = _encode((fn, offset, batch), f"tasks for rank {rank}") if batch else b""
        batches.append(payload)
        offset += count

    results = []
    for payload in session.scatter_tasks(batches):
        if payload:
            results.extend(pickle.loads(payload))
    return results


def map_tasks(
    fn: Callable[[T], R],
    items: Iterable[T],
    *,
    session: MpiSession | None = None,
    workers: int = 1,
    weights: Sequence[int] | None = None,
) -> list[R]:
    """Apply fn independently and return results in input order.

    With no session, use serial execution or a local process pool. Under MPI,
    call from the coordinator and optionally set one integer weight per rank.
    Tasks must be independent. Parallel modes require pickle-compatible data
    and callables available in each process.
    """
    if not callable(fn):
        raise TypeError("fn must be callable")
    if type(workers) is not int or workers < 1:
        raise ValueError("workers must be a positive integer")
    if session is not None:
        if workers != 1:
            raise ValueError("MPI runs one worker per rank")
        return _distributed_map(fn, list(items), session, weights)

    if weights is not None:
        raise ValueError("weights require an MPI session")
    prevent_parallel_writers()
    if workers == 1:
        return [fn(item) for item in items]
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn")) as pool:
        return list(pool.map(fn, items))
