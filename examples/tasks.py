"""Numerical integration with independent tasks, locally or under MPI."""

import argparse
import math

from hiphpclib import map_tasks


def integrate(interval: tuple[int, int, int]) -> float:
    """Midpoint rule for 4 / (1 + x²) on a block of the unit interval."""
    first, stop, total = interval
    step = 1.0 / total
    samples = ((index + 0.5) * step for index in range(first, stop))
    return step * math.fsum(4.0 / (1.0 + x * x) for x in samples)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=1, help="Local process count")
    parser.add_argument("--mpi", action="store_true", help="Run through MPI")
    parser.add_argument("--weights", type=int, nargs="+", help="MPI weights in rank order")
    args = parser.parse_args()

    def calculate(session=None) -> None:
        total = 400_000
        block = 12_500
        intervals = [(i, min(i + block, total), total) for i in range(0, total, block)]
        partials = map_tasks(
            integrate, intervals, session=session, workers=args.workers, weights=args.weights
        )
        estimate = math.fsum(partials)
        print(f"pi = {estimate:.14f}")
        print(f"absolute error = {abs(estimate - math.pi):.3g}")

    if args.mpi:
        from hiphpclib.mpi import launch

        return launch(calculate)
    calculate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
