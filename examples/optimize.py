"""Trade numerical accuracy against execution time in midpoint integration."""

import argparse
import math

from hiphpclib import optimize

from .tasks import integrate


def evaluate(steps: int) -> dict[str, float]:
    approximation = integrate((0, steps, steps))
    return {"error": abs(approximation - math.pi)}


def compare(session=None) -> None:
    results = optimize(
        evaluate,
        [100, 500, 1000, 5000, 10000, 50000],
        objectives={"time_ms": "min", "error": "min"},
        limits={"error": 1e-7},
        warmup=1,
        repeats=5,
        session=session,
    )
    print("   steps     time (ms)      abs. error    feasible   Pareto")
    for result in results:
        elapsed = result.metrics["time_ms"]
        error = result.metrics["error"]
        print(
            f"{result.item:8d}  {elapsed:12.5f}  {error:14.5g}"
            f"  {str(result.feasible):>10}  {str(result.pareto):>7}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mpi", action="store_true")
    if parser.parse_args().mpi:
        from hiphpclib.mpi import launch

        raise SystemExit(launch(compare))
    compare()
