# Quickstart

Install mew in the environment that contains the code you want to measure:

```console
$ pip install mew-bench
```

mew requires Python 3.11 or later. The package imports as `mew` and installs the `mew` command.

## Write a benchmark

Save this as `benchmarks/bench_sort.py`:

```python
import mew


@mew.benchmark
def bench_sorted(state: mew.State) -> None:
    data = list(range(1000, 0, -1))
    for _ in state:
        sorted(data)
```

The loop measures sorting an existing list. Code before and after the loop is excluded from timing.

## Run and compare

From the project directory, list discovered benchmarks and run them:

```console
$ mew list
$ mew run --repetitions 10 -o baseline.json
```

mew discovers `bench_*.py` and `*_bench.py` under `benchmarks/` by default.
It chooses an iteration count and reports wall-clock and CPU time per iteration.

After changing the code, collect another run on the same machine and compare:

```console
$ mew run --repetitions 10 -o candidate.json
$ mew compare baseline.json candidate.json
```

The first file is the baseline. A positive time delta means the candidate is slower.
Repetitions show how much measurements vary.
Read [trusting the numbers](basics/reliability.md) before interpreting small changes.

## Measure several inputs

Use `parametrize` to register one benchmark case per input:

```python
@mew.parametrize([{"n": 100}, {"n": 1000}])
def bench_sorted(state: mew.State, n: int) -> None:
    data = list(range(n, 0, -1))
    for _ in state:
        sorted(data)
```

Each case appears separately, for example `bench_sorted[n=1000]`.
Continue with [writing benchmarks](basics/writing.md).
