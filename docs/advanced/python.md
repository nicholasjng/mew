# Using mew from Python

Scripts can drive mew directly instead of through the CLI.
This page shows how to run and select benchmarks, receive their results, and compare result files from Python.

## Running benchmarks

The decorators register each benchmark in {data}`mew.REGISTRY` when its module is imported.
{func}`mew.run` runs the registered benchmarks and passes their results to reporters:

```python
from pathlib import Path

import mew


@mew.parametrize([{"n": 100}, {"n": 1000}], tags="sort")
def bench_sorted(state: mew.State, n: int) -> None:
    data = list(range(n, 0, -1))
    for _ in state:
        sorted(data)


if __name__ == "__main__":
    count = mew.run(
        reporter=[
            mew.RichReporter(),
            mew.JSONReporter(output=Path("results.json")),
        ],
        min_time="500ms",
        repetitions=10,
        run_name="baseline",
    )
    if count == 0:
        raise SystemExit("No benchmarks selected")
```

{func}`mew.run` runs every registered benchmark by default and returns how many it ran.
The `__main__` guard lets `mew run` import the same file without starting a second run.

:::{note}
Python doesn't discover benchmark files, so import the modules yourself.
`[tool.mew]` configuration applies only to the CLI, and {func}`mew.run` takes everything else as arguments.
:::

## Selecting benchmarks

{meth}`mew.Registry.filter` selects registered benchmarks by name or tag:

```python
entries = mew.REGISTRY.filter(pattern="bench_sorted[n=1000]", literal=True)
mew.run(entries, repetitions=5)
```

The pattern is a regular expression searched within each name, unless `literal=True` makes it plain text.
`tags=["sort"]` selects by tag, and several tags select benchmarks that have any of them.

:::{warning}
Python imports a module only once per process.
After clearing the registry, importing a benchmark module again does not register its benchmarks again.
:::

## Recording context

`context` stores your own fields with every result:

```python
mew.run(
    run_name="before",
    context={"dataset": {"name": "uniform", "size": 1000}},
)
```

mew stores them next to the machine, interpreter, and version control fields it records itself, with user keys taking precedence.
Nested dictionaries and lists are kept.
A value that JSON can't represent is stored as the name of its type.

The commit information comes from {func}`mew.vcs_context` of the working directory.
When the code under test lives in another checkout, record its commit with `{"vcs": mew.vcs_context(path)}`.

## Receiving results

A reporter subclasses {class}`mew.Reporter` and defines `report_context()` and `report_results()`.
This one keeps the results in memory:

```python
import mew
from mew.typing import BenchmarkResult


class Collector(mew.Reporter):
    def __init__(self):
        self.rows: list[BenchmarkResult] = []

    def report_context(self, context):
        pass

    def report_results(self, results):
        self.rows.extend(results)


collector = Collector()
mew.run(reporter=collector)
for row in collector.rows:
    if row["skip"] is None:
        print(row["name"], row["real_time"], "ns")
```

Each row is one repetition of one benchmark, with times in nanoseconds.
Its `name` includes the case label and the thread count, so group repetitions by name.
A skipped benchmark has a `skip` entry with a `reason` and a `message` instead of `None`.

To read a saved result file, use {func}`mew.results.read_results`.
The [reporter reference](../reference/api/reporters.md) documents the full interface.

## Comparing results

{func}`mew.compare.compare` prints the same comparison as `mew compare` and returns its exit status.
Pass a {class}`~mew.regressions.RegressionConfig` to [gate on regressions](regressions.md):

```python
from mew.compare import compare
from mew.regressions import RegressionConfig

status = compare(
    ["baseline.json", "candidate.json"],
    regressions=RegressionConfig(default_threshold=5.0),
)
raise SystemExit(status)
```

`compare()` returns `0` for a passing comparison, `1` when the files share no benchmark, and `3` for a regression or a benchmark that newly failed.
File and argument errors raise exceptions.
To profile from Python, see [profiling](profiling.md#profiling-from-python).
