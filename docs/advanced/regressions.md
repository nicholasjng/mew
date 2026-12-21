# Gating on regressions

`mew compare --gate` turns a comparison into a pass or fail check, for example to stop a pull request that makes code slower.
`mew report` shows how a whole history of runs changed over time.

## The gate

```console
$ mew compare --gate baseline.json candidate.json
$ mew compare --gate=5% baseline.json candidate.json
```

With `--gate`, `mew compare` prints a verdict for each benchmark to standard error and exits with code 3 when any benchmark got slower than the threshold allows.
With [`--format markdown`](../basics/comparing.md#markdown), the verdicts go into the document on standard output instead.
The threshold is 5% unless the configuration below sets another.
A percentage after `--gate=` overrides either, and needs its `%` sign.

:::{note}
The gate looks only at the median delta and the threshold.
It ignores significance markers and noise warnings.
Check those when a gate fails, as described in [trusting the numbers](../basics/reliability.md).
:::

The gate also fails if a benchmark that the baseline measured raised or called `state.skip_with_error()` in the candidate.
One failed repetition in any selected run suffices, even if other repetitions succeeded.

A benchmark whose [version](../basics/comparing.md#benchmark-versions) changed isn't gated.
The verdicts list it as `CHANGED`, and it doesn't affect the exit code.

## Allowing expected drift

Some benchmarks vary more than others, or are tracked elsewhere.
Rules in `pyproject.toml` give them their own threshold:

```toml
[tool.mew.regressions]
default-threshold = 5.0

[[tool.mew.regressions.allow]]
pattern = "benchmarks/bench_io.py::*"
threshold = 15.0
reason = "I/O varies more on this runner."

[[tool.mew.regressions.allow]]
pattern = "*[dataset=remote]"
threshold = inf
reason = "Network timing is tracked separately."
```

Patterns match benchmark names with `*` and `?` wildcards, and brackets match literally.
Every rule needs a `threshold` in percent and a `reason`.
A threshold of `inf` exempts the matching benchmarks, also when they fail.

| Verdict | Meaning |
| --- | --- |
| `OK` | Within the threshold |
| `REGRESSED` | Over the threshold, which fails the gate |
| `ALLOWED_OVER` | Over the default threshold, but within a rule's |
| `CHANGED` | Its version changed, so it isn't gated |
| `FAILED` | It raised or skipped with an error, which fails the gate |

:::{warning}
A benchmark missing from the candidate, or skipped with `state.skip_with_message()`, only prints a warning.
A passing gate doesn't prove that every benchmark ran.
:::

## History reports

`mew report` writes a single HTML page from an archive of appended runs:

```console
$ mew run --repetitions 5 --append -o history.jsonl.gz
$ mew report history.jsonl.gz
```

It writes the page to `history.html`, unless `-o` names another file.

The page shows a chart of the whole suite and one per benchmark, for each machine and metric.
It also lists the *steps* in the selected range, lasting changes rather than single slow runs.

`mew report` takes further settings from the project it runs in:

- Runs are ordered along the first-parent history of `--revision`, `HEAD` by default, rather than by date.
- `[tool.mew.regressions]` sets the size a step must have, and `[[tool.mew.counters]]` sets which direction is better for each counter.
- Commits link to the forge named in `[project.urls]` or by the `origin` remote.

:::{note}
`mew report` orders runs by the commit they measured.
When the code under test lives in another checkout, record its commit in the [setup file](../reference/configuration.md#setup-file) with `{"vcs": mew.vcs_context(path)}`.
Without a commit, the page orders runs by date.
:::

A step needs about five runs before and after it, so the first step can appear after about ten runs.
