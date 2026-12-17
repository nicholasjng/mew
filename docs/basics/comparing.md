# Comparing results

`mew compare` reads two or more result files and shows how the benchmarks they share changed.

## A first comparison

Record a baseline, change the code, and record a candidate on the same machine:

```console
$ mew run --repetitions 5 -o baseline.json
$ mew run --repetitions 5 -o candidate.json
$ mew compare baseline.json candidate.json
          │ date
───────────────────────────────
baseline  │ 2026-12-08 10:27:25
candidate │ 2026-12-08 10:27:27

Comparison of benchmarks/bench_sort.py (real_time, baseline baseline)
Benchmark            │        baseline │       candidate │     Δ% │ speedup
───────────────────────────────────────────────────────────────────────────
bench_labeled[large] │   3.92 us ±0.1% │   3.92 us ±0.2% │ +0.00% │  ×1.000
bench_labeled[small] │ 551.05 ns ±0.1% │ 549.95 ns ±0.2% │ -0.20% │  ×1.002
bench_sorted         │   3.93 us ±0.1% │   3.92 us ±0.3% │ -0.13% │  ×1.001
candidate against baseline: 0 slower, 0 faster, 3 not significantly different
```

The first file is the baseline, the second the candidate, and any further files are shown alongside them.
Each cell is the median of a benchmark's repetitions, with their spread as `±N%`.
A positive `Δ%` means the candidate is slower.
The last line counts the benchmarks that got significantly slower or faster.
[Trusting the numbers](reliability.md) explains the spread and the significance test.

## Context

The table above the comparison shows each file's run name, the date of its newest run, and how many runs it pools.
`--show-context` adds fields from the rows' `context`, by path or by glob:

```console
$ mew compare --show-context vcs.commit baseline.json candidate.json
$ mew compare --show-context 'python.*' baseline.json candidate.json
```

These fields are opt-in, because a single change, such as a new commit, changes many of them at once and would crowd the table.

## Matching benchmarks

Rows match by their full name, such as `benchmarks/bench_sort.py::bench_sorted[n=1000]`, with `/threads:N` appended for threaded runs.
Options such as `min_time` don't affect the match.

:::{note}
Only benchmarks present in both files are compared.
mew warns about benchmarks a file skipped, but a missing benchmark doesn't fail the comparison.
:::

### Benchmark versions

Each row also records a `version`, by default `sha256:` and a short hash of the benchmark function's code.
Formatting, comments, the docstring, and the decorator don't affect the hash.
`mew compare` marks a benchmark with `≠` when its version differs from the baseline's, because the code itself changed.

:::{note}
The hash doesn't cover the code the function calls.
Pass `version="2"`, or any other string, to the decorator when a change to a helper should count, or to keep a version across a refactor.
:::

## Metrics

`mew compare` compares `real_time` by default.
`--metric` selects another one:

| Metric | Better |
| --- | --- |
| `real_time`, `cpu_time` | Lower |
| `memory.peak_bytes`, `memory.allocations_per_iteration` | Lower, recorded with [`--memory-profiler`](../advanced/profiling.md#tracking-allocations) |
| `counters.<name>` | Set per counter, see [custom counters](../advanced/counters.md#comparing-counters) |

## Layouts

`mew compare` picks the widest of three layouts that fits the terminal:

| Layout | Shows |
| --- | --- |
| `full` | Each file's value, delta and speedup |
| `compact` | The baseline's values, then each file's delta, marked `▲` or `▼` where significant |
| `long` | A line per file under each benchmark |

The full layout needs about 37 columns per file and the compact one about 9.

:::{tip}
CI logs differ in width between runners.
Set `COLUMNS` to get the same layout on every runner.
:::

## Markdown

`--format markdown` prints the comparison as GitHub-flavored Markdown, to post in a pull request comment or a CI job summary.
It always has the full layout, as Markdown tables wrap and scroll rather than fit a terminal.
In GitHub Actions, append it to the job summary:

```console
$ mew compare --format markdown baseline.json candidate.json >> "$GITHUB_STEP_SUMMARY"
```

With [`--gate`](../advanced/regressions.md#the-gate), the verdicts are part of the document rather than printed to standard error.

Next, [trusting the numbers](reliability.md) explains when a difference is real.
