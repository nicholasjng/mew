# Typing

`mew.typing` holds the types for annotating benchmarks, reading results and writing memory and profiler managers.

```python
import mew
from mew.typing import BenchmarkResult


@mew.benchmark
def bench_sum(state: mew.State) -> None:
    for _ in state:
        sum(range(1000))


def slowest(rows: list[BenchmarkResult]) -> BenchmarkResult:
    return max(rows, key=lambda row: row["real_time"])
```

See [profiling](profiling.md) for how mew drives the managers, and the [result format](../results.md) for the rows.

```{eval-rst}
.. automodule:: mew.typing
   :members:
```
