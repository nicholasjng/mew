# CLI reference

The command sections below are generated from `mew … --help`.
`python -m mew` runs the same command with the interpreter you name.
For examples, see [running benchmarks](../basics/running.md), [saving results](../basics/results.md), and [comparing results](../basics/comparing.md).

(exit-codes)=
## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success. |
| `1` | No benchmark was selected or runnable, a `mew show` filter matched nothing, or the files being compared share no benchmark. |
| `2` | Usage, configuration, import, environment, or result-file error, explained on stderr. |
| `3` | `mew compare --gate` found a regression, or a benchmark that newly failed. |
| `4` | `mew run` ran a benchmark that raised or called `state.skip_with_error()`. The others still run, and result files are complete. |
| `5` | A benchmark timed out. The run stopped and results may be incomplete. |
| `141` | Standard output closed early, as `mew run \| head` does: mew stops and closes its result files, as a shell reports for a process SIGPIPE ends. |

## Shell completions

`mew completions bash`, `zsh`, or `fish` prints a completion script:

```console
$ mew completions fish > ~/.config/fish/completions/mew.fish
```

Completions cover commands, flags, paths, and fixed choices.
They never import benchmarks, so they do not complete benchmark names.

(cli-root)=
## `mew`

```{literalinclude} ../_generated/cli-help-root.txt
:language: console
```

(cli-list)=
## `mew list`

```{literalinclude} ../_generated/cli-help-list.txt
:language: console
```

(cli-run)=
## `mew run`

```{literalinclude} ../_generated/cli-help-run.txt
:language: console
```

(cli-compare)=
## `mew compare`

```{literalinclude} ../_generated/cli-help-compare.txt
:language: console
```

(cli-show)=
## `mew show`

```{literalinclude} ../_generated/cli-help-show.txt
:language: console
```

(cli-log)=
## `mew log`

```{literalinclude} ../_generated/cli-help-log.txt
:language: console
```

(cli-report)=
## `mew report`

```{literalinclude} ../_generated/cli-help-report.txt
:language: console
```

(cli-completions)=
## `mew completions`

```{literalinclude} ../_generated/cli-help-completions.txt
:language: console
```
