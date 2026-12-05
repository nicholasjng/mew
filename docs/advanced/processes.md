# Comparing implementations

Some comparisons can't happen in one interpreter.
Examples are two libraries that link different versions of the same native library, a GIL build against a free-threaded one, or a release build against a sanitizer build.
In these cases, run each side in its own process, save each side to its own file, and compare the files.

## One benchmark file for both sides

Write the benchmarks once and let an environment variable pick the implementation.
Both sides then run the same code under the same names, so their results match up:

```python
# benchmarks/bench_engine.py
import importlib
import os

import mew

engine = importlib.import_module(os.environ["ENGINE"])  # "alpha" or "beta"


@mew.benchmark
def bench_scan(state: mew.State) -> None:
    table = engine.load("fixtures/orders.parquet")
    for _ in state:
        engine.scan(table)
```

Each process imports only its own implementation.
If the two APIs differ, map them onto one in this file, for example with small adapter functions.

## Alternating the sides

Run the sides in turn and append each round to that side's file:

```bash
for i in 1 2 3 4 5; do
    ENGINE=alpha mew run --repetitions 4 --context engine="alpha 1.5.3" --append -o alpha.jsonl
    ENGINE=beta  mew run --repetitions 4 --context engine="beta 2.0.0"  --append -o beta.jsonl
done
mew compare --show-context engine alpha.jsonl beta.jsonl
```

Alternating spreads drift in temperature and load over both sides.
Each file pools its five runs as 20 repetitions.
`--context` records which side a run measured, and `--show-context engine` adds it to the context table:

```text
      │ runs │ date                │ engine
────────────────────────────────────────────────
alpha │ 5    │ 2026-11-09 14:44:34 │ alpha 1.5.3
beta  │ 5    │ 2026-11-09 14:44:35 │ beta 2.0.0

Comparison of benchmarks/bench_engine.py (real_time, baseline alpha)
Benchmark  │           alpha │          beta │                 Δ% │ speedup
───────────────────────────────────────────────────────────────────────────
bench_scan │ 558.57 ns ±0.3% │ 2.05 us ±1.5% │ +267.67% (signif.) │  ×0.272
beta against alpha: 1 slower, 0 faster, 0 not significantly different
```

:::{warning}
Appended runs pool with any runs already in the file.
Start each experiment with fresh files.
:::

## Comparing Python builds

To compare interpreters, install mew and the benchmark's dependencies in both environments and run the same file in each:

```bash
for i in 1 2 3 4 5; do
    ENGINE=alpha .venv-gil/bin/mew run benchmarks/bench_engine.py --repetitions 4 --append -o gil.jsonl
    ENGINE=alpha .venv-ft/bin/mew run benchmarks/bench_engine.py --repetitions 4 --append -o ft.jsonl
done
mew compare --show-context python gil.jsonl ft.jsonl
```

`context.python` in every row records the Python version, whether the build is free-threaded, and whether the GIL is enabled at runtime.

:::{note}
An imported extension can enable the GIL on a free-threaded build.
Check `gil_enabled` in the context table before interpreting the result.
:::

## Profiling both sides

Profiling options apply per run, so give each side its own report directory:

```console
$ ENGINE=alpha mew run --memory-profiler memray --profile-dir profiles.alpha -o alpha.json
$ ENGINE=beta  mew run --memory-profiler memray --profile-dir profiles.beta  -o beta.json
$ mew compare --metric memory.allocations_per_iteration alpha.json beta.json
```

Compare allocations per iteration, since the faster side runs more iterations.
