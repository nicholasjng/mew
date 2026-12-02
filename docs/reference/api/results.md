# Results

`read_results()` returns a file's rows as stored, and `run_summaries()` lists its runs, as in [analyzing results](../../recipes/analyzing-results.md).
`load_macros()` defines DuckDB table macros that read result files with every column typed.

```{eval-rst}
.. currentmodule:: mew.results

.. autofunction:: read_results
.. autofunction:: run_summaries

.. autoclass:: RunSummary
   :members:

.. autofunction:: load_macros
```

## DuckDB macros

`load_macros()` runs `mew/results.sql`, which ships with mew, on a DuckDB connection.
Each macro takes what `read_json` takes: a path, a glob, or a list of paths.

| Macro | Rows |
| --- | --- |
| `mew_rows(src)` | One per stored row, with the columns of the [result format](../results.md). |
| `mew_counters(src)` | One per counter, with every column of its row except `counters`, and `counter`, `value` and `format`. |

`mew_rows` casts the columns whose shape mew owns, whatever a file holds:

| Column | Type |
| --- | --- |
| `counters` | `STRUCT(name VARCHAR, value DOUBLE, format STRUCT(one_k BIGINT, rate BOOLEAN, inverted BOOLEAN, exponent BOOLEAN))[]` |
| `memory` | `STRUCT(peak_bytes BIGINT, total_allocations BIGINT, iterations BIGINT, allocations_per_iteration DOUBLE, total_bytes BIGINT, net_heap_growth BIGINT)` |

A field a file never wrote is `NULL`, as is a NaN counter.
`params`, `context` and `cpu_profile` hold keys your benchmarks, setup and profilers choose, so DuckDB infers them.
A row of a result schema other than `v1` fails the query with `mew: unsupported result schema`.
