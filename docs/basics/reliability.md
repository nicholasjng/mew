# Trusting the numbers

A difference between two runs can come from the code, from the machine, or from ordinary variation.
This page shows how to keep the machine's influence small and how to tell variation from a real change.

:::{tip}
Before changing any code, run the baseline twice and compare the two runs to see how much it varies on its own.
:::

## Keeping the environment comparable

Run both sides on the same machine, with the same interpreter, dependencies, and inputs.
mew records the machine and interpreter in every row, and `mew compare` warns when the files differ in CPU model, CPU count, frequency scaling, or a `host` field your suite records.

:::{warning}
Don't blindly trust a comparison that shows these warnings.
:::

`scaling=enabled` in the header of `mew run` means the CPU can change its frequency during the measurement.
On Linux, set the frequency governor to `performance`, for example with `cpupower`.

## Repeating and interleaving

Repetitions show how much a measurement varies.
With `--random-interleaving`, mew shuffles the repetitions of all selected benchmarks, so that drift in load or temperature spreads over all of them evenly:

```console
$ mew run --repetitions 10 --random-interleaving -o baseline.json
```

Interleaving works within one process.
To alternate between two environments, see [comparing implementations](../advanced/processes.md).

## Reading the spread

Every value in a comparison carries its coefficient of variation, the standard deviation over the mean, as `±N%`:

```text
Benchmark   │      baseline │             head │                Δ% │ speedup
────────────────────────────────────────────────────────────────────────────
bench_parse │ 1.20 us ±3.1% │ 1.44 us ±26% (!) │           +20.00% │  ×0.833
bench_load  │ 3.10 us ±1.2% │ 3.72 us ±0.9%    │ +20.00% (signif.) │  ×0.833
```

A spread above 25% is flagged with `(!)`.
Treat such a delta as inconclusive, and improve the environment or collect more repetitions.

## Significance

With at least two repetitions per side, mew runs a Mann-Whitney U test and marks deltas with p < 0.05 as `(signif.)`, or with `▲` or `▼` in the compact layout.

:::{note}
Small samples can't reach significance.
With three repetitions per side nothing can be marked, and four per side is the fewest that can.
:::

A delta without a marker can still be real, especially with few repetitions.
A significant delta can also be too small to matter.

Next, the advanced guides cover [running from Python](../advanced/python.md), [gating on regressions](../advanced/regressions.md), and [profiling](../advanced/profiling.md).
