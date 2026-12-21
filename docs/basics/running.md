# Running benchmarks

This page covers how `mew run` finds and selects benchmarks, and how long it measures each one.

## Discovery and names

`mew run` without arguments searches `benchmarks/` for files named `bench_*.py` or `*_bench.py`.
Both are [configurable](../reference/configuration.md).

A benchmark's name is its file's path relative to the project root, followed by `::` and the function's name, as in `benchmarks/bench_sort.py::bench_sorted`.
The project root is the nearest directory above the file that has a `pyproject.toml`, or otherwise the repository root.
Pass `name` to the decorator to choose a name yourself:

```python
@mew.benchmark(name="sort-descending")
def bench_sorted(state: mew.State) -> None: ...
```

:::{note}
`mew compare` matches results by name.
Renaming a benchmark, or relabeling its cases, starts a new history for it.
:::

## Selecting benchmarks

`mew list` prints the names of the benchmarks a `mew run` with the same arguments would run.
Both commands take the same selectors:

```console
$ mew run benchmarks/bench_sort.py
$ mew run 'benchmarks/bench_sort.py::n=1000'
$ mew run -k 'sort|search'
$ mew run -F -k 'bench_sorted[n=1000]'
$ mew run -t hot-path
```

- A path selects the benchmarks in a file or directory, and a filter after `::` narrows them down.
- `-k` selects benchmarks whose names match a regular expression.
- `-F` makes `-k` plain text, so brackets in a case label match as written.
- `-t` selects benchmarks by tag.

Several paths or tags select the union of their benchmarks, and `-k` narrows that selection.
Tags are set on the decorator, as a single string or a tuple:

```python
@mew.benchmark(tags=("sort", "hot-path"))
def bench_sorted(state: mew.State) -> None: ...
```

The path `-` reads selectors from standard input, one per line.
This lets you filter the output of `mew list` and pass it back in:

```console
$ mew list -k sort | grep -v large | mew run -
```

For custom names, use `mew list --selectors`.
Each line contains `<file>::=<name>`, which matches the full name literally, including a case label.

```console
$ mew list --selectors -t sort | mew run -
```

## Run length

By default, mew measures each benchmark for at least half a second.
Three options control how long a run takes:

```console
$ mew run --min-time 1s --min-warmup-time 200ms --repetitions 10
```

- `--min-time` sets the minimum measurement time, as `0.5`, `500ms`, or `1m`, or a fixed iteration count, as `100x`.
- `--min-warmup-time` runs the benchmark unmeasured for the given time first.
- `--repetitions`, or `-r`, repeats the whole measurement to show how much it varies.

A longer measurement reduces sampling error, but not drift in clock speed or load.
Repetitions show that drift, as explained in [trusting the numbers](reliability.md).

## Options per benchmark

The same options can be set on the decorator, together with `iterations` and `threads`.
{class}`mew.typing.BenchmarkOptions` lists them all:

```python
@mew.benchmark(iterations=100)
def bench_expensive(state: mew.State) -> None: ...
```

An option on the decorator takes precedence over the command line, since it describes this particular benchmark.

:::{note}
The exception is a fixed iteration count such as `--min-time 100x`.
It overrides a time-based `min_time` on the decorator, but not the decorator's `iterations`.
:::

## Failed benchmarks

A benchmark that raises or calls `state.skip_with_error()` doesn't stop the others.
`mew run` finishes the suite, saves the results, and then exits with code 4.
A benchmark skipped with `state.skip_with_message()` doesn't count as failed.

## Timeouts

```console
$ mew run --timeout 30s
```

Limit each benchmark call to 30 seconds of elapsed time.
The limit includes setup, teardown and time spent in `state.pause()`.
Workers in a threaded call share a deadline.
Each calibration, warm-up, repetition, dry run and profiling call gets a fresh limit.
Choose a limit comfortably above the expected elapsed time, since `--min-time` can count CPU time or manual time.

On expiry, mew prints the case name to standard error and stops the entire process with status 5.
Python cleanup handlers and reporter finalizers do not run.
Captured output and pending results may be lost.
Flushed rows in plain JSONL remain readable.
A JSON document or gzip stream may be incomplete.

The default is unlimited.
`--timeout` overrides `timeout` in `[tool.mew]`.
The Python API ignores this setting.
Keep a separate CI job limit for hangs outside benchmark calls, such as during imports or reporting.

## Checking that a suite runs

`--dry-run`, or `-n`, runs each benchmark once, for one iteration, whatever its options say:

```console
$ mew run --dry-run
```

CI can check a suite with it in seconds, since a [failed benchmark](#failed-benchmarks) sets the exit code.
A dry run measures nothing worth keeping, so it saves no result files.

## Output

mew captures anything the benchmarks print, including output from native code, and prints it to standard error after the run.
This keeps the results table intact.
Pass `--no-capture` to see the output live, for example when debugging a crash.

With `--repetitions`, `--summary-only` shows only the summary of each benchmark's repetitions.
Result files still keep every repetition.

Next, [save the results](results.md) to compare them later.
