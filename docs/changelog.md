# Changelog

Versions follow [semantic versioning](https://semver.org/).
The [stability policy](reference/stability.md) says what counts as a break.

## Version 1.0.0 (Dec 22, 2026)

Starting with 1.0, breaking changes to the documented Python API, CLI flags and exit codes, or `[tool.mew]` configuration require a major release.

### Changed

- `[tool.mew]` rejects blank discovery paths, file patterns and setup paths, and conflicting spellings of the same profiler option.
  Move any `path::filter` selectors from `benchpaths` to the command line.
- Starting a second benchmark run while one is in progress raises `RuntimeError`.
  Benchmarks can still use multiple threads.
- `mew run` exits with status 1 when no benchmark runs.
- `mew compare --gate` now catches a failed candidate repetition even when other repetitions succeed.

### Added

- `mew run --timeout 30s` sets a wall-clock limit for each benchmark call.
  A timeout stops the process with status 5.
  You can also set `timeout` in `[tool.mew]`.
- `mew list --selectors` prints selectors you can pipe to `mew run -`, including for benchmarks with custom names.
- `mew compare --format markdown` and `compare(format="markdown")` print the comparison as GitHub-flavored Markdown, such as for a pull request comment or a CI job summary.
  The document has the full table, and the verdicts of `--gate` in place of the panel on standard error.

### Fixed

- `mew compare --gate` accepts result paths directly after the flag.
- The CLI rejects conflicting output paths before opening files and reports result-file errors with exit status 2.
- `mew show` handles null measurements in saved results.

## Version 0.6.0 (Dec 17, 2026)

### Breaking changes

- mew's types moved to the new public module `mew.typing`, as NumPy's live in `numpy.typing`.
  `mew` no longer exports `BenchmarkFn`, `BenchmarkResult`, `MemoryMetrics`, `ProfilerSummary`, `RunInfo` and `SkipInfo`.
  `mew.typing` also has `BenchmarkOptions`.
- `mew.api`, `mew.machine`, `mew.reporter` and `mew.runner` are private.
  Import their public names from `mew`, such as `mew.RichReporter`.
- Every public module lists its public names in `__all__`, and `mew.memory.Frame` is private.
- `mew run` exits 4 when a benchmark raises or calls `state.skip_with_error()`.
  It still runs the rest and saves the results.
- `mew compare --gate` fails when a benchmark the baseline measured failed in the candidate, where it only warned.
- `mew.MemoryManager`, `mew.ProfilerManager` and `mew.Reporter` are abstract classes, and mew only takes their subclasses.
  A subclass that lacks a required method fails when it is created.
- `mew.cpu.manager()` has no `sampler` option, and `mew.cpu.SAMPLERS` is gone.
  Create a `TachyonManager` or `PyinstrumentManager` to pick a sampler.
- `mew.regressions.CounterConfig` is gone.
  `compare(counters=)` takes `CounterRule`s, and `mew.config.Config.counters` is a tuple of them.
- `mew.regressions.render_panel()` is gone, as `compare()` prints the panel.
  `RegressionConfig.evaluate()` still classifies a delta.
- `compare(console=)` is `compare(terminal=)`, matching `RichReporter(terminal=)`.
- `mew.Entry` is frozen, and its `case_labels`, `case_params` and `cases` are private.
  The `fn` of a `@mew.parametrize` family is the decorated function itself.
- `mew report -o` only writes `.html` files.
  Given the archive's path, it overwrote the results with the page.
- `mew report` names the page after the archive, such as `history.html` for `history.jsonl.gz`, instead of `report.html`.

### Added

- `mew.results.load_macros(con)` defines the DuckDB table macros `mew_rows(src)` and `mew_counters(src)`.
  `mew_rows` reads result files with typed `counters` and `memory`, even from archives that never recorded them.
  `mew_counters` has one row per counter.
  The SQL ships as `mew/results.sql` for the DuckDB CLI's `.read`, and mew doesn't depend on DuckDB.
- `mew run --dry-run` (`-n`) and `mew.run(dry_run=True)` run each benchmark for one iteration to check that a suite runs.
  `mew run -n` saves no results.
- `python -m mew` runs the CLI.
- `-r` is short for `mew run --repetitions`, and `-w` for `--where` in `mew compare`, `show`, `log` and `report`.
- `mew.config.Preset`, the type of a profiler preset, is public.
- `mew.typing.PauseScope` and `BatchIter` name what `state.pause()` and `state.batches()` return.

### Changed

- Google Benchmark is pinned to `7a233d1` (v1.10.0-56).
- Type checkers see a benchmark's own signature through the decorators and check direct calls to it.
- `min_warmup_time` takes durations such as `"200ms"`, as `min_time` does.
- A memory manager's `stop()` may return floats, which mew rounds up, and `None` for a figure it didn't measure.
- The skip message of a benchmark that raised starts with the last line of its file in the traceback, as in `line 12: ValueError: boom`.
- Errors for a malformed manager result name what is wrong, such as a missing key.
- Errors for leaving the loop early or misusing `state.pause()` are shorter.
- `JSONReporter` and `JSONLReporter` take `output` as a string.
- mew registers its bindings in its own nanobind domain, apart from other extensions that bind Google Benchmark, such as `google_benchmark`.
- `mew compare` shortens a long file path in its title from the left to fit the terminal.

### Fixed

- `mew report` keeps machines with the same CPU but different OSes apart, such as CI runners.
- `mew report` finds steps in metrics with tied values, such as peak memory.
  It missed a 3× jump in whole numbers about one time in ten.
- `mew report` finds steps from 0 and shows them as `from 0` instead of `+Infinity%`.
  A 0 right before a step raised `ZeroDivisionError`.
- `mew report` reads commit subjects with a form feed or a carriage return.
- `mew report` reads the whole first-parent history, which a commit dated before the oldest run cut short.
  A `--baseline` before the oldest run reads relative to the first run instead of failing.
- `mew report` warns when the repository lacks the commits of some runs, as in a shallow clone, and the page names those commits.
- `mew report` leaves dirty runs out of sparklines and code-change marks.
- `mew report` shows another metric for a machine that didn't measure the selected one, such as memory, instead of no benchmarks.
- `mew report` skips malformed counters as `mew compare` does, instead of crashing.
- `mew report` dates its header from the oldest to the newest run, even with backfilled runs.
- `mew report` mutes the change between two picked points when their repetitions overlap.
- `mew report`'s page fits narrow screens.

## Version 0.5.0 (Dec 2, 2026)

### Breaking changes

- `mew run -o FILE` writes a result file in addition to standard output, as in Google Benchmark.
  Standard output always gets the table, or JSON with `--format`, and `-o -` is gone.
- `mew run -` reads selectors from standard input in place of `--stdin`.
  `mew list` takes `-` too.
- `mew run --no-capture` replaces `--capture=no`.
- `mew list` lists a family's cases as `mew run` runs them.
  `--show-cases`, `--show-tags` and the `mew ls` alias are gone.
- `mew compare --layout`, `--speedup` and `compare(speedup=)` are gone.
  The table takes the widest layout that fits, and `COLUMNS` sets the width, as for a CI log.
  `compare(layout=)` stays.
- `mew compare --gate[=<n>%]` replaces `--regression-threshold` and `--exit-non-zero-on-regression`.
  It prints the verdicts and exits 3 on a regression past the configured threshold or `<n>%`.
  A threshold alone no longer prints the verdicts.
- `read_results()`, `run_summaries()` and `RunSummary` moved from `mew.compare` to `mew.results`.
- `mew.State` is the extension's `State` class that benchmarks receive, not a protocol that mirrored it, so `isinstance(state, mew.State)` checks the real type.
  Using a `State` after its benchmark function returns is undefined behavior.
- `vcs_context()` returns the commit's fields, or `None` outside a work tree, instead of wrapping them in `{"vcs": ...}`.
  `{"vcs": mew.vcs_context(path)}` records another checkout's commit.
  Every run records the working copy's commit, so a setup file's `return mew.vcs_context()` can go.
- `mew show FILE` prints the file's newest run instead of every run in it.
  `--where` prints every run it selects, such as `--where 'run.id=*'`.

### Added

- Every row records its benchmark's `version`, a short hash of the function's code or the string given to the decorators' new `version=`.
  Formatting, comments, the docstring and decorators don't change the hash.
  `mew compare` marks a benchmark whose version differs from the baseline's with `≠` and doesn't gate it.
  It warns when the runs a file pools measured different versions.
- `mew report ARCHIVE` writes a self-contained HTML page of an archive's history, with a view per machine and metric.
  In the project's repository, it orders runs along the first-parent history of `-r/--revision` and names the commits a step could come from.
  A step must pass the regression threshold and twice the benchmark's noise.
  Picking two points shows the change between them and the commits in between.
  `--baseline` names the commit the suite chart reads 1× at, and `--where` selects rows as in `mew compare`.
  The page inlines uPlot, whose MIT license ships in `licenses/uplot.txt`.
- `mew compare FILE@ID` and `compare(["FILE@ID", ...])` pick the run of a file whose id starts with `ID`, as `mew log` shows it.
  Two runs of one archive compare without extracting them.

### Changed

- Every run records the working copy's commit as `context.vcs`, without a setup file.
  A `vcs` from a setup file or `run(context=)` wins, and `None` records none.
- `machine_context()` records `os` and `arch`, and `mew compare` warns when files differ in them.
  `mew report` labels a machine without a CPU name, such as Linux on Arm, by its architecture.
- The memory flame graphs' `index.html` lists each benchmark's peak memory and allocations.
  `MemrayManager` keeps one capture file per benchmark instead of one per repetition.
- `vcs_context()` records the `commit_date` in UTC.
- Building from source needs a C++20 compiler.
- `inspect.signature()` and `help()` show the parameters of `State.pause()` and of `PauseScope.__enter__()` and `__exit__()`.
- In jj, `vcs_context()` records `@-`, the commit the working copy builds on, as git records `HEAD`.
  The id of `@` changed with every snapshot.
  `change_id` is the parent's for a clean working copy and the working copy's own when it has edits.
- Google Benchmark is pinned to `e3dbee6` (v1.10.0-36), which skips the profiling passes of a skipped run.

### Fixed

- A reader that closes standard output early, as `mew run | head` does, stops mew quietly with exit code 141 and leaves its result files complete.
  mew printed a `BrokenPipeError` traceback and left a truncated `.json` file.
- On Windows, `MemrayManager` and `--memory-profiler memray` say memray doesn't run there instead of suggesting the `memory` extra.
- Result files write NaN and infinite values as `null`, as strict JSON parsers such as JavaScript's `JSON.parse` reject `NaN` and `Infinity`.

## Version 0.4.0 (Nov 23, 2026)

### Breaking changes

- `mew run --memory-iterations` and `run(memory_iterations=)` are gone.
  The memory pass runs Google Benchmark's 16 iterations, or fewer if the benchmark runs fewer.
- `mew compare` always reduces repetitions to their median, and `--statistic`, `[tool.mew] statistic` and `compare(statistic=)` are gone.
  For another reduction, query the result file, such as with DuckDB.
- `mew compare --key func` and `compare(key=)` are gone, so rows match by their full name.
  For an A/B comparison, run one benchmark file against each side.
- `mew.Fanout` is gone.
  Pass a list to `mew.run(reporter=[...])`.
- `mew compare --metric iterations` is gone.
  Google Benchmark picks the count to fill `min_time`, so it only mirrored the time.
- The JSON document is `{"benchmarks": [...]}`, and its rows carry `run` and `context` themselves, as in JSONL.
- `set_context()`, `update_context()`, `get_context()`, `clear_context()` and dotted context keys are gone.
  Pass `mew.run(context={...})`, or for `mew run` define `context()` in the `[tool.mew] setup` file, which runs once before the first benchmark.
  Benchmark files can no longer add context when imported.
- Context values JSON can't hold are stored as their type's qualified name instead of their `str()`, and paths as their string.
- Every row has `memory` and `cpu_profile`, which are `null` without a profiler, so DuckDB finds both columns in any file.
  Check `row["memory"] is not None` rather than `"memory" in row`.
- A row's `session` block is `run`, with an `id`, a `name` and a `date` in UTC with milliseconds, such as `2026-11-08T12:24:23.559Z`.
  `--session-tag` and `session_tag=` are `--run-name` and `run_name=`.
  `mew sessions` is `mew log`.
  `SessionInfo`, `SessionSummary` and `session_summaries()` are `RunInfo`, `RunSummary` and `run_summaries()`.
  `Reporter.report_runs()` is `report_results()`.
- `mew compare` and `mew show` no longer take `file@<tag>` or `file@latest`, and `latest` is a valid run name again.
  `mew compare` pools every run in a file and warns when the runs differ in machine, interpreter, mew version or commit.
  `mew show` prints each run.
  To compare runs of one archive, extract them first, such as with DuckDB.
- `session.mew_version` is `context.mew`, and `mew compare` warns when it differs.
- Result files use format v1, where every row starts with `"schema": "v1"`.
  mew rejects rows without it, such as those of files from earlier versions.
- A row's `name` is mew's addressable name, which was `benchmark`.
  Google Benchmark's `name` and `run_name`, `run_type`, `aggregate_name`, `family_index`, `per_family_instance_index`, `real_accumulated_time` and `cpu_accumulated_time` are gone.
  `repetition_index` is `repetition`.
- Times are always in nanoseconds, and `time_unit`, the `unit=` option and `mew.TimeUnit` are gone.
- `skipped` and `skip_message` are one `skip` record with a `message` and a `reason` of `"error"` or `"skipped"`.
  It is `null` for a measured row.
- The console's repetition summary lists benchmarks in the order they first reported instead of registration order.
- `cpu_profile.top_instructions`, `unspecialized_share`, `mew.cpu.TopInstruction`, `mew.cpu.reads_instructions()` and Tachyon's `top_k` option are gone.
  On free-threaded builds, Tachyon's flame graph still lists each frame's instructions.
- Allow rules take `threshold = inf` instead of `ignore = true`, and every rule needs a `threshold`.
  `Verdict.IGNORED` and `AllowRule.ignore` are gone, and an exempt benchmark past the default threshold shows as over-but-allowed.
- `@mew.product` is gone.
  Use `@mew.parametrize(mew.grid(...))`.
  Axes named like options, such as `threads`, are no longer taken as options.
- `mew run --cpu-profiler <preset>` replaces `--sample`, `--sampler`, `--sample-interval` and `--sample-top-k`, and `--memory-profiler <preset>` replaces `--profile-memory`.
  The built-in presets are `sample` and `memray`.
- `mew run --profile-dir DIR` replaces `--sample-html` and `--flamegraph`, and writes to `DIR/cpu` and `DIR/memory`.
- Memory profiling writes one flame graph per benchmark, `DIR/memory/<n>-<function>.html`, and an `index.html` that links them, instead of one report.
- `mew.ProfilerResultProvider` and `mew.PausableProfiler` are merged into `mew.ProfilerManager`.
- `manager.write_outputs(directory)` replaces `mew.cpu.write_html()` and `mew.memory.write_flamegraph()`.
  `mew.memory.manager()` is gone.
  Create a `mew.memory.MemrayManager()`, which raises `ImportError` without memray.
- Benchmark names are relative to the project root instead of the working directory.
  The project root is the nearest directory above the file with a `pyproject.toml`, else its repository root.
  Only a file outside both is named relative to the working directory.
- Rows no longer record `session.host`, and `SessionSummary.host` and the `Host` column of `mew sessions` are gone.
  To record a host, return it from the setup file's `context()`, or pass `mew run --context host=...` or `mew.run(context={"host": ...})`.
- A raising benchmark's `skip.message` is its exception's type and message plus notes, and the full traceback goes to stderr.
- `mew list --names-only` is gone.
  `mew run --stdin` takes `file.py::name` selectors, as `mew list` prints them.
- `-o stdout` is gone in favor of `-o -`.
  `--append` needs a `.jsonl` sink.
- `[tool.mew] capture` is gone.
- `State.range()` and `State.range_size` are gone, and a case's raw `name` drops `/case:N`.
- Abbreviated long options, such as `--rep`, are rejected.
- `python-files` patterns match file names only.
- Stacking `@benchmark` and `@parametrize` raises `ValueError`.
- `mew.gil_enabled()` and `mew.is_free_threaded_build()` are gone.
  Every row records both in `context.python`.
- `mew.memory.Capture`, `MemrayManager.captures` and `mew.regressions.report()` are gone.
  `render_panel()` returns the panel's text and exit code.
- `mew.compare.Sample` is private, and `mew.config.Config.project_root` is always a `Path`.
- mew no longer reads result files written by 0.2.0.
- On a GIL build, threaded benchmarks left out of the run no longer get a skipped row.
- `mew compare` takes the baseline first, as in `mew compare baseline.json head.json`.
  With more files, it gates the second.
- `mew compare --stddev` and `compare(show_stddev=)` are gone, as each value shows its spread.

### Added

- `mew run --context <path>=<value>` records a string in one run's context, over the setup file's `context()`.
  A dot nests into the hook's tables as in DuckDB, and a quoted key such as `'"a.b"=1'` keeps its dots.
- `mew log`, `mew show` and `mew compare` take `--where <path>=<glob>` to keep the rows whose value at a path, such as `run.name`, matches a glob.
  `read_results()`, `run_summaries()` and `compare()` take the same conditions as `where=`.
  No matching row exits 1.
- `mew compare --show-context <path>` shows context fields, by path or glob, above the table.
- Rows carry `params`, a family case's parameters.
  Values JSON can't hold are stored as their type's qualified name, such as `"torch.Tensor"`.
- `mew.grid(**axes)` gives every combination of some values as cases for `@parametrize`.
  Join grids with `+` or filter one for partial grids.
- `[tool.mew.profilers.<name>]` defines a profiler preset, a manager class and its options.
  `--cpu-profiler module:Class` and `--memory-profiler module:Class` run a class directly.
- `MemoryManager` and `ProfilerManager` have `write_outputs(directory)` for a custom manager's files.
- `mew show FILE` prints each run a result file holds as `mew run` printed it.
- `mew compare -m counters.<name>` compares and gates on a counter.
  `[[tool.mew.counters]]` rules set which direction is better.
- `mew compare --layout` lays out the table in full, with a compact cell per file, or with a line per file.
  It picks the widest that fits by default, and `--speedup` shows the speedup in the compact layout.

### Changed

- A relative selector that doesn't exist from the working directory is tried against the project root, so the names `mew list` prints select from any subdirectory.
- The documentation is reorganized around a quickstart, microbenchmark setup, the Python API and recipes.
- Discovery skips hidden directories, virtualenvs, `__pycache__`, `build`, `dist` and `node_modules`.
- `mew compare` computes exact Mann-Whitney p-values for up to 20 repetitions per side without ties.
- `mew compare` shows `—` for the ratio of a negative counter.
- A memory manager's `stop()` may return extra keys, which mew ignores.
- `mew compare` shows each value's spread inline as `±N%`, in red past 25%.
- `mew compare` shows each file's run name and date and how many runs it pooled above the comparison.
  Context values show only when `--show-context` names them, as a small change flips many.
  Lists and booleans read as `a, b` and `true` rather than Python's repr.
- `mew compare` reports skipped benchmarks with their reason instead of as missing.
- `mew compare` names a file prefix all rows share once, in the title.
- `mew compare` sums up the second file against the baseline under the table.
- Errors and warnings are shorter, as `mew: error: <what>: <problem>` and `mew: warning: …`, with a fix on a `hint:` line where one helps.
  The CLI prints mew's own Python warnings the same way, without a source location.
- A mistyped command or a value outside an option's fixed set reads `invalid command: 'rnu'` or `--format: invalid value 'jsn'`, with the closest match on a `hint:` line.
  Help shows such values as `(rich | json | jsonl)`.

### Fixed

- `mew log` shows run ids long enough to tell apart runs from the same minute.
- `MemrayManager` raised a `ResourceWarning` when it was garbage-collected.
- A benchmark defined by code without a module, as from `exec()`, is named `<unknown>::bench_x` instead of `None::bench_x`.
- Memory profiling on GIL builds saw only the arenas Python's allocator requested, not the objects in them.
  `peak_bytes` and allocation counts of object-heavy code were about 35x too low.
  Python's allocator is now traced on every build, so the memory pass slows down in proportion to the allocations.
- A profiler manager subclass that wraps `start()` named every capture after its own method.
- `mew compare` gave counter deltas against a negative or zero baseline the wrong sign.
- memray merged benchmarks whose loop runs in a shared helper, and Tachyon cut their stacks at the helper.
- Calling `mew.cli.main()` twice in one process leaked context values into the second run and dropped benchmarks registered before it.
- A failed `git status` recorded the tree as clean.
- `--min-time` accepted non-ASCII digits, such as `١٠x`, and ran 0 iterations.
- `interval = true` in a preset meant one second.
- `mew = []` in `pyproject.toml` silently loaded the defaults.
- A directory named `pyproject.toml` stopped the config search.
- A `--profile-dir` that isn't a directory, a `[tool]` or `[tool.mew]` that isn't a table, `@mew.benchmark("name")` and non-string `ids` gave tracebacks instead of an exit-2 message.
- Result files were read in the locale's encoding instead of UTF-8.
- Some read errors didn't name the file.
- `mew compare -k` with no match reported that the files didn't overlap.
- The regression panel didn't name the stricter rule that failed a benchmark.
- bash completion split file names with spaces.
  zsh and fish didn't complete `-h` and `--version`, and fish didn't complete the shells of `mew completions`.
- Usage errors on stderr were colored when stdout was a terminal.
- pyinstrument's `top_function` merged same-named functions from same-named files.

## Version 0.3.0 (Oct 21, 2026)

### Breaking changes

- Result files and the console no longer contain Google Benchmark's aggregate rows, and `report_aggregates_only` is gone.
  The console summarizes repeated benchmarks in a closing table.
- A row's `counters` is a list of records with a `name`, `value` and `format` instead of a mapping.
- `cpu_profile` has the same keys for every sampler, as `mew.cpu.CpuProfile` describes.
  `top_function` is a record that replaces `top_function_total_self_time`, and `sample_count` is an integer.
- mew exits 0 on success, 1 when nothing matched, 2 on a usage or environment error and 3 on a regression, which was 2.
  Many more errors exit 2 with one line.
- Library functions raise exceptions instead of `SystemExit`.
- Decorators and `mew.run()` check options alike, raising `TypeError` for a wrong type and `ValueError` for a bad value.
  Contradictory options, such as `iterations` with `min_time`, are rejected.
- Unknown keys in `[tool.mew]` tables are errors.
  Keys are dashed only, such as `python-files` and `default-threshold`.
- `set_context()` deep-copies values, and the last write wins for dotted keys.
- The session tag `latest` and empty tags are rejected.
- A memory manager's `stop()` must return `None` or a dict with `peak_bytes` and `total_allocations`.
- `mew.cpu.write_html()` takes the profiler manager.
- The console's `Label` column and `RichReporter(show_label=...)` are gone.
- Profiling passes run one thread, where `state.threads` is 1.
- `mew.run()` without a reporter prints mew's console table.
- `State.keep_running_batch()` is gone in favor of `state.batches()`.
- `mew.regressions.load_config()` is gone in favor of `mew.config.load().regressions`.

### Added

- `mew.cpu.TachyonManager` samples with Tachyon, Python 3.15's sampling profiler, also on free-threaded 3.15t.
  `--sampler` picks it.
- `cpu_profile` has `top_instructions` and `unspecialized_share` on free-threaded 3.15t.
- `mew run --summary-only` and `RichReporter(show_repetitions=False)` hide the repetitions.
- `mew run` captures what benchmarks print, native output included, and prints it after the run.
  `--capture=no` shows it live.
- The console shows counters below each row, formatted as Google Benchmark does.
  `CounterFlags.kStringifyExponent` is exposed.
- Every row records `context.python`, `context.cpu_model` and `session.mew_version`.
  `mew compare` warns when CPU models differ.
- `mew.gil_enabled()` tells whether the GIL is enabled.
- `mew.Terminal` is public.
- Decorators take `min_time` as `mew.run()` does, and durations take `ms` and `m`.
- A profiler's `get_result()` may return any JSON-serializable values.
- `mew.config.Config.regressions` holds the regression settings.
- mew supports Python 3.15 and ships a `cp315t` wheel.

### Changed

- The console table fits the terminal and scales times to a readable unit.
- `mew compare` names the baseline in the title and measures noise as the stddev over the mean.
- Google Benchmark is pinned to `00aed1d` (v1.10.0-4).
- On macOS, CPU time reads take about 110 ns instead of 510, with 42 ns resolution instead of 1 µs.
  Apple Silicon runs start about a second sooner.
- `vcs_context()` sees uncommitted edits in a jj checkout.

### Fixed

- After Ctrl-C or a failing reporter, benchmarks that didn't run appeared as `aborted` rows.
- Leaving the loop early reported near-zero time, and a second `for _ in state:` loop added time.
- Nested or leftover `state.pause()` scopes miscounted time, and `state.pause()` outside the loop added a raw clock reading.
- Failed or skipped benchmarks got profiling passes, and a pass that ended before its loop reported the previous benchmark's profile.
- A CPU report with no samples was silently not written.
- Memory profiling recorded no Python allocations on a free-threaded build with `PYTHON_GIL=1`.
- `allocations_per_iteration` was inflated for `state.batches()` loops.
- `default-threshold` overrode `--regression-threshold`.
- A benchmark's own `min_warmup_time` needed a `min_time` too.
- Allowlist patterns treated brackets as character classes.
- `state.set_label()` in a family merged its cases in `mew compare`.
- `mew compare` showed `×inf` for 0 against 0.
- The memory flame graph's header totals covered only the first benchmark.
- Piped console output was 80 columns wide.
- `.GZ` output paths weren't compressed.
- Symlinked benchmark files weren't discovered.
- A raising benchmark was reported twice.
- `--help` ignored `FORCE_COLOR`.
- Completions showed `%%`.
- On 3.14+, help mixed two color schemes.
- Wheels lacked the licenses of bundled code.
  The license expression is now `Apache-2.0 AND BSD-3-Clause AND MIT`.
- A build from `FETCHCONTENT_SOURCE_DIR_GOOGLEBENCHMARK` could skip mew's patches.
- The `mew.State` stub didn't match the runtime type.

## Version 0.2.0 (Sep 24, 2026)

### Breaking changes

- The `--variant` runner, `mew compare --by` and `--baseline`, `mew profile` with its perf, py-spy and xctrace adapters, dynamic shell completion, `[tool.mew.session-tag]` commands, `thread_range` and `dense_thread_range`, `mew compare --regressions-config` and custom comparison statistics are gone.
- Reporters receive plain `BenchmarkResult` dicts, and the `Run`, `RunType` and `BenchmarkName` wrappers are gone.
  An exception in a reporter or manager aborts the run.
- Rows carry separate `session` and `context` blocks.

### Added

- `mew.run()` takes custom memory and profiler managers that follow the `MemoryManager` and `ProfilerManager` protocols.
- `mew.machine_context()`, `mew.vcs_context()` and the `[tool.mew] setup` file record a run's context.
- `mew compare path@<tag>` and `path@latest` select a session of a file.
- `mew sessions FILE` lists a file's sessions.
- `mew compare` marks significant deltas with `(signif.)`.
- `threads=[1, 2, 4, 8]` runs once per thread count.
- `mew run --memory-iterations N` sets the iterations of the memory pass.
- Rows carry `benchmark`, the name `mew list` prints.
- `CounterFlags`, `CounterOneK` and `set_counter(one_k=...)` expose Google Benchmark's counter options.

### Fixed

- Thread counts were merged as repetitions in names and comparisons.
- Benchmarks missing from a history file could hide regressions.
- Path selectors' filters leaked beyond the selected path.
- Sessions with different time units weren't normalized before statistics.
- memray missed Python allocations on free-threaded CPython, and reported peak bytes as `total_bytes`.
- Invalid run options, thresholds and allow rules were silently accepted.
- Reusing a `JSONReporter` corrupted its output.
- pyinstrument's own frames showed in summaries, and it silently enabled the GIL on free-threaded Python.

## Version 0.1.1 (Jul 30, 2026)

- Fixed the documentation build.

## Version 0.1.0 (Jul 30, 2026)

First public release of mew, a microbenchmarking library and CLI for Python on [Google Benchmark](https://github.com/google/benchmark), with no runtime dependencies.

- `@mew.benchmark`, `@mew.parametrize` and `@mew.product` define benchmarks, with Google Benchmark's per-benchmark options and `State` API.
- `mew run`, `mew list`, `mew compare` with a regression gate, and `mew completions`.
- Console, JSON and JSONL reporters.
- CPU sampling with pyinstrument and memory profiling with memray.
- `[tool.mew]` configuration in `pyproject.toml`.
- Wheels for CPython 3.11, 3.12+ with the stable ABI and free-threaded 3.14t, on Linux, macOS arm64 and Windows amd64.
