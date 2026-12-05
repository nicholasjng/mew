# Analyze saved results

Use an appendable archive when you want to track many runs or ask more than "this file against that one".
JSONL stores a complete result row on each line, including its run and context:

```console
$ mew run --run-name nightly --append -o history.jsonl.gz
```

`mew compare` treats an archive as one sample and pools every run in it, or every run [`--where`](../basics/results.md#selecting-rows) selects.
For anything else, query the archive directly, or extract runs into files `mew compare` reads.

The [result format](../reference/results.md) documents every field a row carries.

## Read one run in Python

```python
from statistics import median

from mew.results import read_results, run_summaries

newest = run_summaries("history.jsonl.gz")[0]
rows = [
    row
    for row in read_results("history.jsonl.gz", where={"run.id": newest.id})
    if row["skip"] is None
]
for name in sorted({row["name"] for row in rows}):
    print(name, median(row["real_time"] for row in rows if row["name"] == name), "ns")
```

`read_results()` reads JSON, JSONL, and compressed JSONL, and returns rows as stored, including skipped rows.
Its `where` takes the same conditions as [`--where`](../basics/results.md#selecting-rows), by path.
`run_summaries()` lists the runs newest first, as `mew log` prints them, and takes `where` too.

## Summarize a history with SQL

[DuckDB](https://duckdb.org/docs/stable/data/json/overview.html) queries a JSONL archive directly, including gzip-compressed files.
Install it separately.
Nested blocks arrive as structs.

DuckDB infers each column's type from the values it reads, so an archive that never recorded a counter reads `counters` as untyped JSON, and arithmetic on it fails:

```sql
SELECT c.value + 1 FROM 'history.jsonl.gz', unnest(counters) AS t(c);
-- Binder Error: No function matches the given name and argument types '+(JSON, INTEGER_LITERAL)'
```

{func}`mew.results.load_macros` defines table macros that type `counters` and `memory` in every archive:

```python
import duckdb

import mew.results

con = mew.results.load_macros(duckdb.connect())
con.sql("SELECT name, memory.peak_bytes FROM mew_rows('history.jsonl.gz')")
```

In the DuckDB CLI, read the macros' file from mew's install, such as in a shell alias:

```console
$ duckdb -cmd ".read $(python -c 'import importlib.resources as r; print(r.files("mew") / "results.sql")')"
```

The [macro reference](../reference/api/results.md#duckdb-macros) lists their columns and types.

For the [JAX history recipe](git-history.md), summarize repetitions per commit and run:

```sql
SELECT
    context.vcs.commit AS commit,
    run.id AS run_id,
    min(run.date) AS measured_at,
    name,
    median(real_time) AS median_ns,
    count(*) AS repetitions
FROM mew_rows('history.jsonl.gz')
WHERE skip IS NULL
GROUP BY commit, run_id, name
ORDER BY measured_at;
```

Keeping `run_id` in the grouping makes repeated measurements of a commit visible.
Group by the full `run.id` or the commit, never by a prefix of the id: run ids start with their timestamp, so runs a second apart share their first characters.
Only pool those runs after checking that they used the same environment and workload.
Swap `median` for `quantile_cont(real_time, 0.95)` or any other aggregate: `mew compare` always uses the median.

`mew_counters` has a row per counter, named `counter`, since `name` is the benchmark's.
Throughput per commit:

```sql
SELECT context.vcs.commit AS commit, name, median(value) AS bytes_per_second
FROM mew_counters('history.jsonl.gz')
WHERE skip IS NULL AND counter = 'bytes_per_second'
GROUP BY ALL
ORDER BY name, min(run.date);
```

Memory figures are a number, or `NULL` for a run without a memory profiler:

```sql
SELECT context.vcs.commit AS commit, name, max(memory.peak_bytes) AS peak_bytes
FROM mew_rows('history.jsonl.gz')
GROUP BY ALL;
```

Context and parameters are available the same way, such as `context.dataset.size` or `params.n`.
DuckDB infers their types, so cast a parameter when files disagree on it: `params.n::BIGINT`.
Function names never contain `[`, so `split_part(name, '[', 1)` recovers the family of a parametrized case.

(select-runs)=
## Select runs

`mew log --where` and `mew show --where` narrow an archive to the runs you name, and `mew compare --where` pools only those runs in every file.
To compare two runs of one archive, name each by the start of its id, as `mew log` prints it:

```console
$ mew log history.jsonl.gz
$ mew compare history.jsonl.gz@01a23295 history.jsonl.gz@01a233f0
```
A glob selects a run by its id's prefix, as `mew log` shows it: `where={"run.id": "01a0c787*"}`.

(extract-a-run-or-convert-to-parquet)=
## Extract a run or convert to Parquet

Export runs to a JSONL file that `mew compare` reads:

```sql
COPY (SELECT * FROM 'history.jsonl.gz' WHERE run.name = 'before')
    TO 'before.jsonl' (FORMAT JSON);
COPY (SELECT * FROM 'history.jsonl.gz' WHERE starts_with(run.id::VARCHAR, '01a0c787'))
    TO 'run.jsonl' (FORMAT JSON);
```

DuckDB infers `run.id` as a UUID, which is why the cast is needed.

Convert one archive or several to Parquet for later queries:

```sql
COPY (FROM 'history.jsonl') TO 'history.parquet';
COPY (FROM read_json_auto(['a.jsonl', 'b.jsonl.gz'], union_by_name=true)) TO 'archive.parquet';
```

## Load a dataframe

Install the reader you use separately:

```python
import pandas as pd

df = pd.read_json("history.jsonl.gz", lines=True)
```

```python
import polars as pl

df = pl.read_ndjson("history.jsonl")
```

Decompress the archive first when using Polars.
