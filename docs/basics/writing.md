# Writing benchmarks

This page shows how to define a benchmark and what belongs in its timed loop.

## Defining a benchmark

A benchmark is a function decorated with {func}`mew.benchmark`.
It takes a single {class}`mew.State` argument:

```python
import mew


@mew.benchmark
def bench_sorted(state: mew.State) -> None:
    data = list(range(1000, 0, -1))
    for _ in state:
        sorted(data)
```

The `for` loop over `state` is the *timed loop*.
mew times only the code inside it, so building `data` beforehand doesn't count.
Each pass through the loop is one **iteration**.

Save the file as `benchmarks/bench_sort.py` and run it:

```console
$ mew run
mew · cpu=Apple M1 Pro cpus=10 scaling=disabled
Benchmark                              │        Iters │       Real │        CPU
───────────────────────────────────────────────────────────────────────────────
benchmarks/bench_sort.py::bench_sorted │      178,525 │    3.92 us │    3.92 us
```

mew chose 178,525 iterations, enough to run for half a second, and reports the wall-clock (`Real`) and CPU time per iteration.
Running the whole benchmark again gives another measurement, called a **repetition**.

:::{note}
Google Benchmark may call the function several times while it chooses the iteration count.
The setup before the loop must therefore work on every call.
:::

## What belongs inside the loop

Create the input inside the loop only if creating it is part of the operation you want to measure.
Keep correctness checks outside the loop.

:::{warning}
Python folds constant expressions such as `2 + 3` at compile time.
A loop over such an expression measures nothing but the loop itself.
Operate on variables defined before the loop instead.
:::

## Resetting inputs that change

Some operations modify their input.
Measured directly, `data.sort()` sorts an already sorted list from the second iteration on.
{meth}`state.pause() <mew.State.pause>` stops the clock for the duration of a `with` block, so each iteration can get a fresh copy:

```python
@mew.benchmark
def bench_inplace_sort(state: mew.State) -> None:
    original = list(range(1000, 0, -1))
    for _ in state:
        with state.pause():
            data = original.copy()
        data.sort()
```

The clock resumes when the block exits, even on an exception.

:::{note}
Each pause costs tens of nanoseconds of wall-clock time, and more CPU time.
Use it only around work that takes much longer than that.
The [`State` reference](../reference/api/state.md) covers the details, such as nested pauses.
:::

## Matching the workload

Measure with the sizes, types, and value distributions your application sees.
Sorting a descending list, for example, exercises different code than sorting a shuffled one.
To measure several inputs, [parametrize the benchmark](parametrizing.md).

Repeated calls also run warm.
Caches stay filled, the allocator reuses memory, and a memoized function returns its first result from then on.
To measure a cold call, reset the caches in a `state.pause()` block inside the loop.

Two kinds of code need extra care:

- **JIT-compiled code:** compile it and call it once before the loop, so that compilation isn't measured.
- **Asynchronous code:** wait for the result in every iteration, or the benchmark only measures how fast work is submitted.

## Reporting throughput

For code that processes many items per call, a rate is often easier to read than a time:

```python
@mew.benchmark
def bench_sum(state: mew.State) -> None:
    data = list(range(1000))
    for _ in state:
        sum(data)
    state.set_items_processed(state.iterations * len(data))
```

mew prints the rate below the benchmark's row:

```console
$ mew run benchmarks/bench_sum.py
mew · cpu=Apple M1 Pro cpus=10 scaling=disabled
Benchmark                          │        Iters │       Real │        CPU
───────────────────────────────────────────────────────────────────────────
benchmarks/bench_sum.py::bench_sum │      295,766 │    2.36 us │    2.36 us
  items_per_second=423.868M/s
```

{meth}`~mew.State.set_bytes_processed` does the same for bytes.
To record other values, see [custom counters](../advanced/counters.md).

Next, [parametrize a benchmark](parametrizing.md) to measure it on several inputs.
