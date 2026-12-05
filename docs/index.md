# mew

mew measures the cost of Python code using [Google Benchmark](https://github.com/google/benchmark).
Write a function, put the work you want to measure inside its loop, and run it from Python or the command line.

```python
import mew


@mew.benchmark
def bench_sorted(state: mew.State) -> None:
    data = list(range(1000, 0, -1))
    for _ in state:
        sorted(data)
```

Save this as `benchmarks/bench_sort.py` and run `mew run`.
mew chooses an iteration count and reports the time per iteration.

## Where to start

If you're new to mew, install it, work through the quickstart, and then read the basics in order.
They cover writing, running, saving, and comparing benchmarks, and how to tell a real difference from noise.

The advanced guides can be read in any order:

- [Using mew from Python](advanced/python.md): drive runs, reporters, and comparisons from scripts.
- [Batching and clocks](advanced/timing.md): very fast loop bodies, wall-clock time, and manual timing.
- [Multithreaded benchmarks](advanced/threads.md): run a body on several threads at once.
- [Custom counters](advanced/counters.md): record and compare numbers other than time.
- [Gating on regressions](advanced/regressions.md): fail CI on slowdowns and publish a history report.
- [Profiling](advanced/profiling.md) and [profiling native code](advanced/native-profiling.md): find where time and memory go.
- [Comparing implementations](advanced/processes.md): measure alternatives in separate processes.

The [recipes](recipes/index.md) cover running mew in production.

```{toctree}
:caption: Basics
:maxdepth: 1

installation
quickstart
basics/writing
basics/parametrizing
basics/running
basics/results
basics/comparing
basics/reliability
```

```{toctree}
:caption: Advanced
:maxdepth: 1

advanced/python
advanced/timing
advanced/threads
advanced/counters
advanced/regressions
advanced/profiling
advanced/native-profiling
advanced/processes
```

```{toctree}
:caption: Recipes
:maxdepth: 1

recipes/index
recipes/ci-gate
recipes/git-history
recipes/history-report
recipes/analyzing-results
```

```{toctree}
:caption: Reference
:maxdepth: 1

reference/api/index
reference/cli
reference/configuration
reference/results
```

```{toctree}
:caption: Development
:maxdepth: 1

development/building
development/contributing
changelog
```
