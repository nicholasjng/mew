# Batching and clocks

This page covers very fast loop bodies, which need batching, and code whose cost doesn't show up as CPU time.

## Batching very fast bodies

Each iteration of `for _ in state` calls into Google Benchmark.
For bodies that take less than about 100 nanoseconds, that call is a large part of the measurement.
{meth}`state.batches(n) <mew.State.batches>` hands out iterations in batches of `n`, so the inner loop is plain Python:

```python
@mew.benchmark
def bench_add(state: mew.State) -> None:
    a, b = 1, 2
    for n in state.batches(1024):
        for _ in range(n):
            a + b
```

The last batch may exceed the iteration count by up to `n - 1`.
mew divides by the iterations that actually ran.

:::{warning}
Batched and ordinary loops have different overheads, so their times aren't comparable.
Keep one style per benchmark.
:::

## Wall-clock and CPU time

mew reports both wall-clock (`Real`) and CPU time per iteration.
For single-threaded code that only computes, the two are about equal.
When `Real` is higher, the body sleeps, waits for I/O, or waits for a lock.

Google Benchmark chooses the iteration count from CPU time.
When elapsed time is what matters, such as for work on a device or another thread, base the measurement on wall-clock time:

```python
@mew.benchmark(use_real_time=True)
def bench_wait(state: mew.State) -> None: ...
```

## Manual timing

Some code can only be timed by its own clock, such as a GPU kernel with an event timer.
With `use_manual_time=True`, call {meth}`~mew.State.set_iteration_time` once per iteration with the time in seconds:

```python
@mew.benchmark(use_manual_time=True)
def bench_kernel(state: mew.State) -> None:
    for _ in state:
        seconds = run_kernel()  # timed on the device
        state.set_iteration_time(seconds)
```

The manual time replaces the measured wall-clock time.

:::{note}
`use_manual_time` and `use_real_time` can't be combined.
:::
