# Python API reference

Use this section to look up signatures, options, and error behavior.
For a complete script, start with [using mew from Python](../../advanced/python.md).
The [result format](../results.md) documents the rows every reporter receives.

| Task | API |
| --- | --- |
| Register a benchmark or a family of inputs | {func}`mew.benchmark`, {func}`mew.parametrize`, {func}`mew.grid` |
| Control the loop, pause timing, or add counters | {class}`mew.State` |
| Select registered benchmarks | {data}`mew.REGISTRY`, {meth}`mew.Registry.filter` |
| Run benchmarks from a script | {func}`mew.run` |
| Save results or receive them in Python | {class}`mew.JSONReporter`, {class}`mew.JSONLReporter`, {class}`mew.Reporter` |
| Read result files or compare them | {func}`mew.results.read_results`, {func}`mew.compare.compare` |
| Record a revision or workload metadata | {func}`mew.vcs_context`, the `context` argument of {func}`mew.run` |
| Apply a regression threshold | {class}`mew.regressions.RegressionConfig` |
| Annotate benchmarks, results and managers | {mod}`mew.typing` |

```{toctree}
:maxdepth: 1

decorators
state
runner
reporters
compare
results
profiling
context
registry
config
regressions
typing
```

## Top-level re-exports

The names below are importable directly from `mew`.
Result files are read with `mew.results`, compared with `mew.compare`, regression rules in `mew.regressions`, profiler implementations in `mew.cpu` and `mew.memory`, and types for annotations in [`mew.typing`](typing.md).

```{eval-rst}
.. currentmodule:: mew

.. autosummary::

   benchmark
   parametrize
   grid
   State
   run
   Reporter
   RichReporter
   JSONReporter
   JSONLReporter
   Terminal
   MemoryManager
   ProfilerManager
   CounterFlags
   CounterOneK
   Registry
   Entry
   REGISTRY
   BENCHMARK_VERSION
   BENCHMARK_COMMIT
   vcs_context
   machine_context
```

## Build information

```{eval-rst}
.. py:data:: BENCHMARK_VERSION
   :type: str

   The Google Benchmark version the extension was built against, in ``git describe`` form with ``+mew`` marking mew's patches.

.. py:data:: BENCHMARK_COMMIT
   :type: str

   The full hash of the pinned Google Benchmark commit.
```
