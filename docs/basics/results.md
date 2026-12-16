# Saving results

`mew run` prints its results to the terminal.
To compare runs or keep a history, save them to a result file as well.

## Result files

`-o` writes the results to a file, in addition to the terminal:

```console
$ mew run --repetitions 10 -o baseline.json
```

The file extension selects the format:

| File | Format |
| --- | --- |
| `*.json` | One run as a `{"benchmarks": [...]}` document |
| `*.jsonl`, `*.jsonl.gz` | One self-contained row per line, so runs can be appended |

Each row holds one repetition of one benchmark, together with the machine, interpreter, and commit it ran on.
The [result format](../reference/results.md) documents every field.
To print JSON instead of the table, pass `--format json` or `--format jsonl`.

## Keeping a history

With a JSONL file, `--append` adds each run to the end of the file instead of replacing it.
`--run-name` gives the run a name, which the other commands show:

```console
$ mew run --run-name nightly --append -o history.jsonl
$ mew log history.jsonl
Id          │ Date                │ Name    │ Benchmarks │ Rows
───────────────────────────────────────────────────────────────
01a25531-b3 │ 2026-12-08T10:27:30 │ nightly │          1 │    1
01a25531-b2 │ 2026-12-08T10:27:30 │ nightly │          1 │    1
```

`mew log` lists the runs in a file, newest first.
`mew show` prints the newest run as `mew run` printed it.

:::{warning}
`mew compare` treats a file as one sample.
All runs in a file pool together as repetitions of the same measurement.
To compare runs from the same file, name each one as `FILE@ID`, with the start of its id from `mew log`:

```console
$ mew compare history.jsonl@01a25531-b2 history.jsonl@01a25531-b3
```
:::

## Recording context

`--context` records your own fields in the run's `context`, such as the dataset a run used.
A dot nests keys:

```console
$ mew run --context dataset.name=uniform -o results.json
```

To record the same fields on every run, define a `context()` function in the [setup file](../reference/configuration.md#setup-file).
Values passed with `--context` take precedence over it.

## Selecting rows

`mew log`, `mew show`, and `mew compare` take `--where <path>=<glob>`, or `-w`, to keep only the rows whose value at a path matches:

```console
$ mew log history.jsonl --where run.name=nightly
$ mew show history.jsonl --where 'context.vcs.commit=abc12*'
$ mew compare base.jsonl head.jsonl --where 'context.python.version=3.15.*'
```

Paths follow the [result format](../reference/results.md), with a dot between nested keys.
Quote a key that contains a dot, as in `context."a.b"`.
Strings match as written.
Numbers, booleans, and null match their JSON spelling, such as `true` or `null`.
Repeated `--where` options must all match.

:::{note}
A missing path, a list, or a table never matches.
When no row in a file matches, the command exits with code 1.
:::

Next, [compare two result files](comparing.md).
