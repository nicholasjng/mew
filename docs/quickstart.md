# Quickstart

## Install

Install the `mew-bench` package in the environment that contains the code you want to measure.

```console
$ pip install mew-bench
$ uv add --dev mew-bench        # in a uv project, then prefix commands with `uv run`
```

Since mew is released as `mew-bench` on PyPI, running it with `uvx` needs the package named:

```console
$ uvx --from mew-bench mew compare base.json head.json
```

mew requires Python 3.11 or later.
Pre-built wheels exist for macOS ARM, Linux ARM64 and x86, and Windows ARM64 and x86.
Any other platforms need CMake 3.21 or later and a C++20 compiler to build from source.
To enable builtin profilers, install either of the following extras:

| Extra | Pulls in | Enables |
| --- | --- | --- |
| `cpu` | `pyinstrument` | `mew run --cpu-profiler sample` before Python 3.15 |
| `memory` | `memray` (Linux and macOS) | `mew run --memory-profiler memray` |

You can check the installation in the CLI:

```console
$ mew --version
mew 0.5.0 (Google Benchmark v1.10.0-36-ge3dbee68+mew)
```

The trailing identifier names the Google Benchmark commit the extension was built against, with `+mew` marking [mew's patches](development/building.md#google-benchmark-patches).

## Writing a benchmark

Save this as `benchmarks/bench_sort.py`:

```python
import mew


@mew.benchmark
def bench_sorted(state: mew.State) -> None:
    data = list(range(1000, 0, -1))
    for _ in state:
        sorted(data)
```

The input is built before the loop, so each iteration measures sorting an existing list.
`sorted` returns a new list and leaves the input unchanged, so every iteration sorts the same descending values.

## Run and compare

From the project directory:

```console
$ mew list
$ mew run
```

mew discovers `bench_*.py` and `*_bench.py` files under `benchmarks/` by default.
The table shows the registered name, the iteration count, and wall-clock (`Real`) and CPU time per iteration.
Google Benchmark chooses enough iterations to reach the minimum measurement time, half a second by default.
In the case above, the reported time includes the Python loop and the call to `sorted`.

## Saving and comparing results

Collect repetitions so you can see how much the measurements vary:

```console
$ mew run --repetitions 10 -o baseline.json
```

After changing the code under test, measure again on the same machine and compare:

```console
$ mew run --repetitions 10 -o candidate.json
$ mew compare baseline.json candidate.json
```

The first file is the baseline against which all numbers are compared.
The comparison reduces each benchmark's repetitions to their median and shows their spread as `±N%`.
A positive time delta means the candidate is slower.
Read [trusting your numbers](guide/writing-benchmarks.md#trust-the-numbers) before treating a small difference as an improvement.

## Try more inputs

Replace the decorator with a parametrized one, one case per dictionary:

```python
@mew.parametrize([{"n": 10}, {"n": 100}, {"n": 1000}])
def bench_sorted(state: mew.State, n: int) -> None:
    data = list(range(n, 0, -1))
    for _ in state:
        sorted(data)
```

Each case becomes a separate result, such as `bench_sorted[n=1000]`.
Once again, you can inspect the cases with `mew list`.

Continue with [writing and measuring benchmarks](guide/writing-benchmarks.md), [comparing and gating](guide/comparing.md), or [the recipes](recipes/index.md).
