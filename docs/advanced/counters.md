# Custom counters

Counters attach extra numbers to a result, such as cache misses, items processed, or bytes written.
mew shows them below the benchmark's row and stores them in its `counters` field.

## Setting a counter

{meth}`~mew.State.set_counter` records a named value.
Set it after the loop, from values the loop collected:

```python
@mew.benchmark
def bench_lookup(state: mew.State) -> None:
    cache = make_cache()
    misses = 0
    for _ in state:
        misses += cache.lookup(random_key())
    state.set_counter("misses", misses, flags=mew.CounterFlags.kAvgIterations)
```

{meth}`~mew.State.set_items_processed` and {meth}`~mew.State.set_bytes_processed` are shortcuts for the common `items_per_second` and `bytes_per_second` rates.

## Flags

{class}`mew.CounterFlags` controls how Google Benchmark normalizes a counter before reporting it.
Combine flags with `|`:

| Flag | Reported value |
| --- | --- |
| `kDefaults` | The value as set |
| `kIsRate` | Divided by the elapsed time, as a rate per second |
| `kAvgIterations` | Divided by the number of iterations |
| `kIsIterationInvariant` | Multiplied by the number of iterations |
| `kAvgThreads` | Divided by the number of threads |
| `kInvert` | Inverted, so a rate becomes a time per item |

`kAvgThreadsRate`, `kIsIterationInvariantRate`, and `kAvgIterationsRate` combine the respective flag with `kIsRate`.
Pass `one_k=mew.CounterOneK.kIs1024` to show the value with binary prefixes, which suits byte counts.

:::{note}
`kIsRate` divides by CPU time, unless the benchmark uses `use_real_time` or `use_manual_time`.
If a run takes no measurable CPU time, as can happen with a coarse clock, the rate is infinite and result files store it as `null`.
:::

## Comparing counters

`mew compare --metric counters.<name>` compares a counter:

```console
$ mew compare -m counters.items_per_second baseline.json candidate.json
```

`items_per_second` and `bytes_per_second` are higher-is-better.
Give other counters a direction in `pyproject.toml`, where the first matching rule applies:

```toml
[[tool.mew.counters]]
pattern = "*_misses"
higher-is-better = false
```

A counter without a direction compares as a plain ratio.
Benchmarks that do not set the counter are left out.

:::{warning}
[Gating](regressions.md) on a counter without a direction is an error.
:::
