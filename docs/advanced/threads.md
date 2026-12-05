# Multithreaded benchmarks

mew can run a benchmark's loop on several threads at once, to measure how code scales or behaves under contention.

## Running on several threads

`threads=4` runs the body on four threads at once, and `threads=[1, 2, 4]` runs it once at each count:

```python
@mew.benchmark(threads=[1, 2, 4])
def bench_parallel(state: mew.State) -> None:
    chunk = len(DATA) // state.threads
    part = DATA[state.thread_index * chunk : (state.thread_index + 1) * chunk]
    for _ in state:
        process(part)
```

Each thread gets its own `State`.
{attr}`~mew.State.threads` is the number of threads and {attr}`~mew.State.thread_index` the index of the current one, which the example uses to split the work.
The body must be thread-safe.
Each thread count gets its own result, named with a `/threads:N` suffix.

:::{important}
Threaded benchmarks need a free-threaded interpreter, CPython 3.14t or later.
On a GIL build, mew warns and leaves them out of the run.
`--strict` turns the warning into an error.
:::

## Counters

Counters set on several threads are summed.
Set each thread's own share, or set a counter that describes the whole run on the first thread only:

```python
if state.thread_index == 0:
    state.set_counter("tables", len(TABLES))
```

`CounterFlags.kAvgThreads` averages a counter over the threads instead.
[Custom counters](counters.md) lists the other flags.

## Profiling

Profiling passes run on a single thread, where `state.threads` is 1.
Allocations are tracked on that one thread only.
