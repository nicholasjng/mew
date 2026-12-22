"""The ``mew`` command-line interface (CLI)."""

from __future__ import annotations

import argparse
import dataclasses
import difflib
import functools
import math
import os
import re
import sys
import traceback
import warnings
from collections.abc import Callable, Generator, Mapping
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, TextIO, cast

if TYPE_CHECKING:
    from _typeshed import SupportsWrite

import mew.config as _config
from mew import (
    BENCHMARK_VERSION,
    REGISTRY,
    Entry,
    JSONLReporter,
    JSONReporter,
    Reporter,
    RichReporter,
    __version__ as _mew_version,
    _completions,
    _managers,
    _paths,
    _registry,
)
from mew._console import (
    Table,
    Terminal,
    color_enabled,
    discard,
    error,
    overflow,
    plural,
    sgr,
    warn,
)
from mew._options import (
    check_count,
    check_run_name,
    check_strict,
    parse_min_time,
    parse_min_warmup_time,
    parse_timeout,
)
from mew._registry import compile_name_filter, longest_row_name, selected_cases
from mew._results import load_runs, result_format
from mew._runner import _run
from mew.results import run_summaries
from mew.typing import BenchmarkResult

__all__ = ["main"]

_VERSION = f"mew {_mew_version} (Google Benchmark {BENCHMARK_VERSION})"

#: A benchmark raised or called skip_with_error().
_FAILED_EXIT = 4
#: 128 + SIGPIPE (13), as a shell reports a process that SIGPIPE ends.
_SIGPIPE_EXIT = 141


def _load_config_or_exit() -> _config.Config:
    """Load the project config, turning a malformed ``[tool.mew]`` into a CLI error."""
    try:
        return _config.load()
    except ValueError as e:
        error(f"invalid config: {e}")
        raise SystemExit(2) from e


@contextmanager
def _usage_error(*errors: type[Exception]) -> Generator[None]:
    """Turn ``errors`` into a ``mew: error: ...`` message and exit 2.

    2 is the usage-or-environment code. Uncaught, they would exit 1, the code
    for "nothing matched", which a ``--where`` that matches no row exits with.
    """
    try:
        yield
    except errors as e:
        error(str(e))
        raise SystemExit(1 if isinstance(e, _paths.NoMatchError) else 2) from e


def _import_or_exit(path: Path) -> None:
    """Import a benchmark or setup file. If it raises, exit 2 after its traceback.

    The traceback shows what the file got wrong, e.g. an option a decorator
    rejects. Uncaught, it would exit 1, the code for "nothing matched".
    """
    try:
        _registry.import_file(path)
    except Exception as e:
        traceback.print_exc()
        error(f"cannot import {path}")
        raise SystemExit(2) from e


def _import_setup(cfg: _config.Config) -> None:
    """Import ``[tool.mew] setup`` before discovery, if configured.

    Imported first and unconditionally, so what it establishes -- shared
    fixtures, environment, its ``context()`` hook -- applies to every
    invocation, not only the ones that happen to select the file it was
    written next to.
    """
    if not cfg.setup:
        return
    path = cfg.project_root / cfg.setup  # an absolute setup replaces root
    if not path.is_file():
        error(f"invalid config: [tool.mew] setup: no such file or directory: {path}")
        raise SystemExit(2)
    _import_or_exit(path)


def _setup_context(cfg: _config.Config) -> dict[str, Any]:
    """Call the setup file's ``context()``, if it defines one, for the run's context.

    Called once ``mew run`` has discovered its benchmarks, so ``mew list`` never
    runs it. A hook that raises, or returns anything but a mapping with string
    keys, exits 2 before any benchmark runs.
    """
    if not cfg.setup:
        return {}
    path = cfg.project_root / cfg.setup
    # Already imported by discovery, so this returns the module without running it again.
    hook = getattr(_registry.import_file(path), "context", None)
    if not callable(hook):
        return {}
    try:
        value = hook()
    except Exception as e:
        traceback.print_exc()
        error(f"context() in {path} raised")
        raise SystemExit(2) from e
    if not isinstance(value, Mapping) or not all(isinstance(k, str) for k in value):
        error(f"context() in {path} must return a dict with string keys, got {value!r}")
        raise SystemExit(2)
    return dict(value)


def _collect(
    paths: list[str],
    *,
    cfg: _config.Config,
    pattern: str | None,
    tags: list[str],
    literal: bool = False,
) -> list[Entry]:
    """Resolve CLI path args into a filtered list of registered entries.

    Exits ``1`` (the shared "nothing matched" code) if nothing is selected,
    and ``2`` if a file fails to import.

    A ``-`` path reads selectors from stdin, one per line, as positional paths
    are, but always literal. A relative selector not found from the cwd is
    tried against the project root, since ``mew list`` prints names relative
    to it.
    """
    root = cfg.project_root
    stdin = "-" in paths
    paths = [p for p in paths if p != "-"]
    lines = [
        line.rstrip("\r\n") if "::=" in line else line.strip()
        for line in (sys.stdin if stdin else ())
        if line.strip()
    ]
    # Keep each filter with its path, or a.py::x and b.py::y would also select a.py::y and b.py::x.
    # Compiled before any import, so a bad pattern fails before benchmark code runs.
    with _usage_error(ValueError):
        selectors = [_registry.parse(p, fallback=root, literal=literal) for p in paths]
        selectors += [_registry.parse(line, fallback=root, literal=True) for line in lines if line]
        if pattern:
            compile_name_filter(pattern, literal=literal)
    # An empty stdin pipe must select nothing, not the whole suite.
    if not selectors and not stdin:
        # Resolved against pyproject.toml rather than the cwd, so a subdirectory works.
        # A missing benchpath means nothing to discover, not an error like a mistyped argument.
        selectors = [
            sel for p in cfg.benchpaths if (sel := _registry.parse(p, root=root)).path.exists()
        ]

    try:
        files = _registry.collect_files(selectors, file_patterns=cfg.python_files)
    except FileNotFoundError as e:
        # Relative to the cwd when inside it, as the user likely typed it.
        missing, cwd = e.args[0], Path.cwd()
        shown = missing.relative_to(cwd) if missing.is_relative_to(cwd) else missing
        error(f"no such file or directory: {shown}")
        raise SystemExit(2) from e

    REGISTRY.clear()
    _import_setup(cfg)
    for f in files:
        _import_or_exit(f)

    candidates = [
        # Unlike resolve(), abspath keeps a bench file symlinked into a benchpath inside it.
        (entry, Path(os.path.abspath(entry.file)) if entry.file else None)
        for entry in REGISTRY.filter(pattern, tags=tags, literal=literal)
    ]
    entries = _registry.select_entries(candidates, selectors)
    if not entries:
        error("no benchmarks found")
        raise SystemExit(1)
    return entries


_PATHS_HELP = (
    "Discover benchmarks in files, directories, or <path>::<filter> selectors. "
    "If <path> is '-', read literal selectors from standard input, one per line."
)


def list_(
    paths: list[str],
    *,
    pattern: str | None,
    literal: bool,
    tag: list[str],
    selectors: bool = False,
) -> None:
    """List discovered benchmarks without running them, a family's cases one by one."""
    with _registry.discovered():
        entries = _collect(
            paths,
            cfg=_load_config_or_exit(),
            pattern=pattern,
            tags=tag,
            literal=literal,
        )
        for e in entries:
            prefix = f"{e.file}::=" if selectors else ""
            if e._family is None:
                print(prefix + e.name)
            else:
                for _, name in selected_cases(e):
                    print(prefix + name)


def _build_reporters(
    outputs: list[str],
    *,
    stdout_format: str = "rich",
    show_memory: bool = False,
    show_cpu: bool = False,
    name_width: int | None = None,
    show_repetitions: bool = True,
    append: bool = False,
) -> list[Reporter]:
    """Reporters for stdout, in ``stdout_format``, and for each ``-o`` file, by its extension.

    Stdout always reports, as in Google Benchmark: a file adds to it.

    Raises :class:`ValueError` for an invalid output path and for
    ``append`` without a ``.jsonl`` file or with a ``.json`` one, which is a
    single streamed document.
    """
    if "-" in outputs:
        raise ValueError(
            "-o -: results always go to standard output\n"
            "hint: --format json or --format jsonl prints them as JSON"
        )
    formats = [result_format(raw) for raw in outputs]
    if append and ("jsonl" not in formats or "json" in formats):
        raise ValueError("--append needs a .jsonl or .jsonl.gz output and no .json output")

    reps: list[Reporter] = []
    seen: set[Path | tuple[int, int]] = set()
    for raw, fmt in zip(outputs, formats, strict=True):
        sink = Path(raw).resolve()
        # Existing outputs may be hard links. Resolve aliases of new paths too.
        try:
            info = sink.stat()
        except FileNotFoundError:
            key = sink
        else:
            key = (info.st_dev, info.st_ino)
        if key in seen:
            raise ValueError(f"duplicate output file: {raw}")
        seen.add(key)
        # Checked here, as files are only opened once the run starts.
        if not sink.parent.is_dir():
            raise ValueError(f"no such file or directory: {Path(raw).parent}")
        if sink.is_dir():
            raise ValueError(f"{raw}: is a directory")
        if fmt == "json":
            reps.append(JSONReporter(output=Path(raw)))
        elif fmt == "jsonl":
            reps.append(JSONLReporter(output=Path(raw), append=append))
        else:
            raise ValueError(f"{raw}: not a .json, .jsonl or .jsonl.gz file")
    # Stdout comes last, so if its reader leaves, the files already hold the rows.
    if stdout_format == "json":
        reps.append(JSONReporter(output=None))
    elif stdout_format == "jsonl":
        reps.append(JSONLReporter(output=None))
    else:
        reps.append(
            RichReporter(
                show_memory=show_memory,
                show_cpu=show_cpu,
                name_width=name_width,
                show_repetitions=show_repetitions,
            )
        )
    return reps


class _Failures(Reporter):
    """A reporter that keeps the names of the benchmarks that failed."""

    def __init__(self) -> None:
        self._names: dict[str, None] = {}  # an ordered set, as repetitions share a name

    @property
    def names(self) -> list[str]:
        return list(self._names)

    def report_context(self, context: dict[str, Any]) -> None:
        pass

    def report_results(self, results: list[BenchmarkResult]) -> None:
        failed = [r["name"] for r in results if r["skip"] and r["skip"]["reason"] == "error"]
        self._names.update(dict.fromkeys(failed))


def run(
    paths: list[str],
    *,
    pattern: str | None,
    literal: bool,
    tag: list[str],
    output: list[str],
    format: str,
    min_time: str | None,
    min_warmup_time: float | None,
    random_interleaving: bool,
    repetitions: int | None,
    summary_only: bool,
    run_name: str | None,
    context_args: list[tuple[tuple[str, ...], str]],
    append: bool,
    strict: bool,
    no_capture: bool,
    cpu_profiler: str | None,
    memory_profiler: str | None,
    profile_dir: Path | None,
    dry_run: bool,
    timeout: float | None,
) -> None:
    """Discover and run benchmarks."""
    # Checked before discovery, so a bad name fails before any benchmark file is imported.
    if run_name is not None:
        with _usage_error(TypeError, ValueError):
            check_run_name(run_name)
    if dry_run and (output or append):
        error("--dry-run cannot be used with -o or --append")
        raise SystemExit(2)
    if profile_dir is not None and cpu_profiler is None and memory_profiler is None:
        error("--profile-dir needs --cpu-profiler or --memory-profiler")
        raise SystemExit(2)
    if profile_dir is not None and profile_dir.exists() and not profile_dir.is_dir():
        # Checked now rather than after the suite has run.
        error(f"not a directory: {profile_dir}")
        raise SystemExit(2)
    cfg = _load_config_or_exit()
    with _registry.discovered(), ExitStack() as stack:
        entries = _collect(
            paths,
            cfg=cfg,
            pattern=pattern,
            tags=tag,
            literal=literal,
        )
        if strict:
            # Checked here rather than in mew.run, so it exits 2 like a profiler that can't run.
            with _usage_error(RuntimeError):
                check_strict(entries)
        # A bad preset, or a manager that can't run here, such as a sampler without its package.
        with _usage_error(ImportError, RuntimeError, ValueError):
            managers = _managers.load_all(
                {"cpu": cpu_profiler, "memory": memory_profiler},
                cfg.profilers,
                root=cfg.project_root,
                stack=stack,
            )
        profiler_manager = managers["cpu"].manager if "cpu" in managers else None
        memory_manager = managers["memory"].manager if "memory" in managers else None
        # --context is more specific than the setup file's context(), so it wins.
        context = _setup_context(cfg)
        for path, text in context_args:  # a dot nests
            _paths.set_path(context, path, text)
        if managers:
            # Recorded as provenance, so `mew compare` shows where files differ.
            context["profilers"] = {slot: m.record for slot, m in managers.items()}

        with _usage_error(ValueError, OSError):
            reporters = _build_reporters(
                output,
                stdout_format=format,
                show_memory=memory_manager is not None,
                show_cpu=profiler_manager is not None,
                name_width=longest_row_name(entries),
                show_repetitions=not summary_only,
                append=append,
            )

        failures = _Failures()
        reporters.append(failures)
        try:
            count = _run(
                entries,
                reporter=reporters,
                min_time=min_time,
                min_warmup_time=min_warmup_time,
                repetitions=repetitions,
                random_interleaving=random_interleaving,
                run_name=run_name,
                context=context,
                strict=strict,
                capture_output=not no_capture,
                memory_manager=memory_manager,
                profiler_manager=profiler_manager,
                dry_run=dry_run,
                timeout=cfg.timeout if timeout is None else timeout,
            )
        except BrokenPipeError:
            raise  # main() handles a closed stdout.
        except OSError as e:
            reason = e.strerror.lower() if e.strerror else str(e)
            error(f"{e.filename}: {reason}" if e.filename else reason)
            raise SystemExit(2) from e

        if not count:
            raise SystemExit(1)

        # Rendered from what the run already recorded, without running the suite again.
        if profile_dir is not None:
            # An unwritable directory ends in a one-line error too.
            with _usage_error(OSError):
                for slot, m in managers.items():
                    m.manager.write_outputs(profile_dir / slot)

        if names := failures.names:
            shown = ", ".join(names[:3]) + overflow(len(names), 3)
            error(f"{plural(len(names), 'benchmark')} failed: {shown}")
            raise SystemExit(_FAILED_EXIT)


def compare(
    files: list[str],
    *,
    metric: str,
    pattern: str | None,
    literal: bool,
    gate: float | bool | None,
    format: str,
    show_context: list[str],
    where_args: list[tuple[str, str]],
) -> None:
    """Compare benchmark result files. The first file is the baseline."""
    from mew.compare import compare as _compare

    cfg = _load_config_or_exit()
    # A bare `--gate` is True and uses the configured threshold, which a percentage overrides.
    regressions = None
    if gate is not None:
        regressions = cfg.regressions
        if gate is not True:
            regressions = dataclasses.replace(regressions, default_threshold=gate)

    with _usage_error(ValueError, OSError):
        code = _compare(
            files,
            metric=metric,
            pattern=pattern,
            literal=literal,
            regressions=regressions,
            counters=cfg.counters,
            format=format,
            show_context=show_context,
            where=_where(where_args),
        )
    if code:
        raise SystemExit(code)


def show(
    files: list[str],
    *,
    pattern: str | None,
    literal: bool,
    summary_only: bool,
    where_args: list[tuple[str, str]],
) -> None:
    """Print each file's newest run as ``mew run`` printed it, or every run ``--where`` selects."""
    where = _paths.parse_where(_where(where_args))
    with _usage_error(ValueError):
        name_filter = compile_name_filter(pattern, literal=literal) if pattern else None
    shown = 0
    for file in files:
        with _usage_error(ValueError, OSError):
            runs = load_runs(Path(file), where)
        if name_filter is not None:
            runs = [([r for r in rows if name_filter.search(r["name"])], ctx) for rows, ctx in runs]
        runs = [(rows, ctx) for rows, ctx in runs if rows]
        if not where_args:
            # An archive can hold hundreds of runs, so only show the newest without --where.
            runs = runs[-1:]
        named = False
        for rows, context in runs:  # oldest first, so the newest ends next to the prompt
            if shown:
                print()
            if len(files) > 1 and not named:
                print(file)
                named = True
            reporter = RichReporter(
                show_memory=any(r.get("memory") for r in rows),
                show_cpu=any(r.get("cpu_profile") for r in rows),
                name_width=max(len(r["name"]) for r in rows),
                show_repetitions=not summary_only,
            )
            reporter.report_context(context)
            reporter.report_results(rows)
            reporter.finalize()
            shown += len(rows)
    if not shown:
        error(f"no benchmarks match {pattern!r}")
        raise SystemExit(1)


def report(
    archive: Path,
    *,
    output: Path | None,
    revision: str | None,
    baseline: str | None,
    where_args: list[tuple[str, str]],
) -> None:
    """Write an HTML page of a result archive's history."""
    from mew._report import page_path, write

    cfg = _load_config_or_exit()
    output = output or page_path(archive)
    with _usage_error(ValueError, OSError):
        s = write(
            archive, output, cfg, revision=revision, baseline=baseline, where=_where(where_args)
        )
    size = f"{s.size / 1024:.0f} KiB"
    runs, machines, steps = (
        plural(s.runs, "run"),
        plural(s.machines, "machine"),
        plural(s.steps, "step"),
    )
    print(f"Wrote {output} ({size}): {runs} on {machines}, {steps} in real time")
    if not s.committed:
        warn(
            "no run recorded a commit, so the page orders runs by date\n"
            "hint: mew run records context.vcs in a git or jj working copy"
        )
    elif s.missing:
        warn(
            f"the page places {plural(s.missing, 'run')} by date, "
            "as the repository lacks their commits\n"
            "hint: fetch a shallow clone's history with git fetch --unshallow"
        )


def _unique_prefix_width(ids: list[str]) -> int:
    """The shortest prefix, of at least 8 characters, that tells ``ids`` apart.

    A UUIDv7 leads with its time, so runs from the same minute share 8 digits.
    """
    width, distinct = 8, len(set(ids))
    longest = max(map(len, ids), default=0)
    # A prefix ending in a UUID's hyphen is no more distinct, so go past it.
    while width < longest and (
        len({i[:width] for i in ids}) < distinct or ids[0][width - 1 : width] == "-"
    ):
        width += 1
    return width


def log(files: list[Path], *, where_args: list[tuple[str, str]]) -> None:
    """List the runs stored in result files, newest first."""
    term = Terminal()
    where = _where(where_args)
    for path in files:
        table = Table(title=str(path) if len(files) > 1 else None)
        table.add_column("Id")
        table.add_column("Date")
        table.add_column("Name", flex=True)
        table.add_column("Benchmarks", justify="right")
        table.add_column("Rows", justify="right")
        with _usage_error(ValueError, OSError):
            summaries = run_summaries(path, where=where)
        width = _unique_prefix_width([s.id for s in summaries if s.id])
        for s in summaries:
            table.add_row(
                (s.id or "-")[:width],
                (s.date or "-")[:19],
                s.name or "-",
                str(s.benchmarks),
                str(s.rows),
            )
        term.print(table)


class _CommandHelpFormatter(argparse.HelpFormatter):
    """Render git-style help with optional ANSI color."""

    def _format_action(self, action: argparse.Action) -> str:
        text = super()._format_action(action)
        if _is_command(action):
            _, _, text = text.partition("\n")  # strip the leading `<command>` line
        return text

    def _metavar(self, action: argparse.Action) -> str:
        return f"<{action.dest.replace('_', '-')}>"

    def _metavar_formatter(
        self, action: argparse.Action, default_metavar: str
    ) -> Callable[[int], tuple[str, ...]]:
        """Show a fixed set of values as ``(a | b | c)``, as git's help does."""
        if action.metavar is None and action.choices and not _is_command(action):
            shown = f"({' | '.join(map(str, action.choices))})"
            return lambda size: (shown,) * size
        return super()._metavar_formatter(action, default_metavar)

    def _get_default_metavar_for_optional(self, action: argparse.Action) -> str:
        return self._metavar(action)

    def _get_default_metavar_for_positional(self, action: argparse.Action) -> str:
        return self._metavar(action)


def _is_command(action: argparse.Action) -> bool:
    """Whether ``action`` picks the subcommand, whose choices are the commands."""
    return isinstance(action, argparse._SubParsersAction)


def _style_help(text: str) -> str:
    """Style headings, flags, and metavariables in laid-out help."""
    for pattern, style in (
        (r"(?m)^[A-Za-z][A-Za-z ]*:", "bold"),
        (r"(?<![\w-])--[A-Za-z][\w-]*", "cyan"),
        (r"(?<![\w-])-[A-Za-z](?![\w-])", "green"),
        (r"<[^>]+>", "yellow"),
        (r"\((?:[\w.-]+ \| )+[\w.-]+\)", "yellow"),  # a fixed set of values
    ):
        text = re.sub(pattern, lambda m, s=style: sgr(m.group(), s), text)
    return text


class _Parser(argparse.ArgumentParser):
    """Colors help and usage by the stream they go to: usage errors go to stderr.

    Subcommand parsers are this class too, as argparse makes them the parent's type.
    """

    def error(self, message: str) -> NoReturn:
        """Print the usage, then ``mew: error: <message>``, and exit 2.

        argparse's ``argument --flag: ...`` reads ``--flag: ...``.
        """
        self.print_usage(sys.stderr)
        self.exit(2, f"mew: error: {message.removeprefix('argument ')}\n")

    def _check_value(self, action: argparse.Action, value: Any) -> None:
        """Reject a value outside ``choices`` as git does, with a close match if any.

        Replaces argparse's ``invalid choice: ... (choose from ...)``, and its
        ``maybe you meant`` on 3.14+.
        """
        if action.choices is None or value in action.choices:
            return
        close = difflib.get_close_matches(str(value), [str(c) for c in action.choices], n=1)
        hint = f"\nhint: did you mean {close[0]!r}?" if close else ""
        if _is_command(action):
            raise argparse.ArgumentError(None, f"invalid command: {value!r}{hint}")
        raise argparse.ArgumentError(action, f"invalid value {value!r}{hint}")

    def print_help(self, file: SupportsWrite[str] | None = None) -> None:
        self._print_styled(self.format_help(), file)

    def print_usage(self, file: SupportsWrite[str] | None = None) -> None:
        self._print_styled(self.format_usage(), file)

    def _print_styled(self, text: str, file: SupportsWrite[str] | None) -> None:
        file = sys.stdout if file is None else file
        # Captured help and redirected output stay plain text.
        # color_enabled() copes with a stream that has no isatty().
        self._print_message(_style_help(text) if color_enabled(cast(TextIO, file)) else text, file)


def completions(shell: str) -> None:
    """Print a shell-completion script for ``shell`` to stdout."""
    sys.stdout.write(_completions.GENERATORS[shell](_build_parser()))


def _context_arg(value: str) -> tuple[tuple[str, ...], str]:
    """Parse a ``--context`` value: ``path=value``, split at the first ``=``.

    The value stays a string, whatever it looks like. A dot in the path nests,
    as it does in ``--where`` and DuckDB, and a quoted key keeps its dots.
    """
    try:
        return _paths.split_assignment(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def _where_arg(value: str) -> tuple[str, str]:
    """Parse a ``--where`` value: ``path=glob``, the path checked but kept as written."""
    path, glob = _context_arg(value)
    return _paths.format_path(path), glob


def _where(conditions: list[tuple[str, str]]) -> dict[str, str]:
    """``--where`` conditions by path. A path given twice is a usage error."""
    where: dict[str, str] = {}
    for path, glob in conditions:
        if path in where:
            error(f"--where: {path} given twice")
            raise SystemExit(2)
        where[path] = glob
    return where


def _warmup_seconds(value: str) -> float:
    """Parse a ``--min-warmup-time`` value, such as ``0.2``, ``200ms`` or ``1m``, into seconds."""
    try:
        return parse_min_warmup_time(value)
    except ValueError:
        # ArgumentTypeError exits 2 as a usage error.
        # SystemExit would exit 1, the code for nothing matched.
        raise argparse.ArgumentTypeError(f"expected a duration, got {value!r}") from None


def _timeout(value: str) -> float:
    try:
        return parse_timeout(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


def _min_time(value: str) -> str:
    """Validate a duration or an ``Nx`` fixed-iteration count for --min-time."""
    try:
        return parse_min_time(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e).removeprefix("min_time: ")) from e


def _repetitions(value: str) -> int:
    try:
        parsed = int(value)
        if parsed < 1:
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}") from None
    try:
        check_count(parsed, "repetitions")
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e).removeprefix("repetitions ")) from e
    return parsed


def _gate_threshold(value: str) -> float | bool:
    """Parse a percentage or select the configured threshold."""
    if value == "default":
        return True
    try:
        if not value.endswith("%"):
            raise ValueError
        parsed = float(value[:-1])
        if not math.isfinite(parsed) or parsed < 0:
            raise ValueError
        return parsed
    except ValueError:
        hint = "" if "%" in value else "\nhint: write --gate=<n>%"
        raise argparse.ArgumentTypeError(f"expected <n>%, got {value!r}{hint}") from None


def _add_filter_args(p: argparse.ArgumentParser, *, verb: str) -> None:
    """Add the coupled ``-k/--pattern`` + ``-F/--literal`` pair.

    ``-F`` only means anything alongside ``-k``, so the two are always registered
    together. Only the help's verb differs per command.
    """
    p.add_argument(
        "-k", "--pattern", metavar="<regex>", help=f"{verb} benchmarks whose name matches <regex>."
    )
    p.add_argument(
        "-F", "--literal", action="store_true", help="Treat <regex> as a literal string."
    )


def _add_where_arg(p: argparse.ArgumentParser, *, verb: str) -> None:
    p.add_argument(
        "-w",
        "--where",
        dest="where_args",
        action="append",
        default=[],
        type=_where_arg,
        metavar="<path>=<glob>",
        help=f"{verb} only rows whose value at <path> matches <glob>. <path> is a field such as "
        "run.name or context.vcs.commit. May be repeated for other paths, which must all match.",
    )


def _add_summary_only_arg(p: argparse.ArgumentParser) -> None:
    """Add ``--summary-only`` (identical across run and show)."""
    p.add_argument(
        "--summary-only",
        action="store_true",
        help="Show repeated benchmarks only in the closing summary.",
    )


def _add_tag_arg(p: argparse.ArgumentParser) -> None:
    """Add the shared ``-t/--tag`` filter (identical across list and run)."""
    p.add_argument(
        "-t",
        "--tag",
        action="append",
        default=[],
        help="Select benchmarks tagged <tag>. May be repeated to match any of the tags.",
    )


def _add_command(
    sub: argparse._SubParsersAction, name: str, *, help: str
) -> argparse.ArgumentParser:
    """Add a subcommand parser with mew's help formatter and ``-h/--help``."""
    p = sub.add_parser(
        name,
        help=help,
        formatter_class=_CommandHelpFormatter,
        add_help=False,
        allow_abbrev=False,
    )
    p.add_argument("-h", "--help", action="help", help="Show this help.")
    return p


def _add_list_cmd(sub: argparse._SubParsersAction) -> None:
    p = _add_command(sub, "list", help="List discovered benchmarks.")
    p.add_argument("paths", nargs="*", default=[], metavar="<path>", help=_PATHS_HELP)
    _add_filter_args(p, verb="List")
    _add_tag_arg(p)
    p.add_argument(
        "--selectors",
        action="store_true",
        help="Print exact file selectors for use with mew run -, including custom names.",
    )
    p.set_defaults(_func=list_)


def _add_run_cmd(sub: argparse._SubParsersAction) -> None:
    p = _add_command(sub, "run", help="Discover and run benchmarks.")
    p.add_argument("paths", nargs="*", default=[], metavar="<path>", help=_PATHS_HELP)
    _add_filter_args(p, verb="Run")
    _add_tag_arg(p)
    p.add_argument(
        "-o",
        "--output",
        action="append",
        default=[],
        metavar="<file>",
        help="Also write results to <file>, which must end in .json, .jsonl or .jsonl.gz. "
        "May be repeated.",
    )
    p.add_argument(
        "--format",
        default="rich",
        choices=("rich", "json", "jsonl"),
        help="Set the format of standard output. The default is rich, a table.",
    )
    p.add_argument(
        "--timeout",
        type=_timeout,
        metavar="<time>",
        help="Stop the run with status 5 if a benchmark call exceeds <time> of wall-clock time, "
        "including setup and paused timing. Overrides [tool.mew] timeout. No limit by default.",
    )
    p.add_argument(
        "--min-time",
        type=_min_time,
        metavar="<time>",
        help="Run each benchmark for at least <time>, such as 500ms, or for a fixed number of "
        "iterations, such as 100x. The default is 0.5s.",
    )
    p.add_argument(
        "--min-warmup-time",
        type=_warmup_seconds,
        metavar="<time>",
        help="Warm up each benchmark for at least <time> before measuring it.",
    )
    p.add_argument(
        "-r",
        "--repetitions",
        type=_repetitions,
        metavar="<n>",
        help="Repeat each benchmark <n> times.",
    )
    p.add_argument(
        "--random-interleaving",
        action="store_true",
        help="Run the repetitions of all benchmarks in random order.",
    )
    _add_summary_only_arg(p)
    p.add_argument(
        "--run-name",
        metavar="<name>",
        help="Set the name that `mew log` and `mew compare` show for this run.",
    )
    p.add_argument(
        "--context",
        dest="context_args",
        action="append",
        default=[],
        type=_context_arg,
        metavar="<path>=<value>",
        help="Record the string <value> at <path> in the run's context. A dot in <path> nests. "
        "Overrides the setup file's context(). May be repeated.",
    )
    p.add_argument(
        "--append",
        action="store_true",
        help="Append this run to the JSONL output files instead of overwriting them.",
    )
    p.add_argument(
        "--strict",
        action="store_true",
        help="Fail instead of skipping threaded benchmarks that this Python can't run.",
    )
    p.add_argument(
        "--no-capture",
        action="store_true",
        help="Show what benchmarks print while they run instead of afterwards.",
    )
    p.add_argument(
        "--cpu-profiler",
        metavar="<preset>",
        help="Profile CPU time in an extra, untimed pass. <preset> is the built-in 'sample', "
        "a name from [tool.mew.profilers], or a module:Class spec.",
    )
    p.add_argument(
        "--memory-profiler",
        metavar="<preset>",
        help="Profile memory in an extra, untimed pass. <preset> is the built-in 'memray', "
        "a name from [tool.mew.profilers], or a module:Class spec.",
    )
    p.add_argument(
        "--profile-dir",
        type=Path,
        metavar="<dir>",
        help="Write profiler reports to <dir>/cpu and <dir>/memory.",
    )
    p.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Run each benchmark once to check that the suite works, without saving results.",
    )
    p.set_defaults(_func=run)


def _add_compare_cmd(sub: argparse._SubParsersAction) -> None:
    p = _add_command(sub, "compare", help="Compare benchmark result files.")
    p.add_argument(
        "files",
        nargs="+",
        metavar="<file>",
        help="Compare result files against the first one, the baseline. All runs in a file are "
        "pooled. Use <file>@<id> for only the run whose ID starts with <id>.",
    )
    p.add_argument(
        "-m",
        "--metric",
        default="real_time",
        help="Compare by <metric>, such as cpu_time, memory.peak_bytes or counters.<name>. "
        "The default is real_time.",
    )
    _add_filter_args(p, verb="Compare")
    p.add_argument(
        "--gate",
        nargs="?",
        const=True,
        type=_gate_threshold,
        metavar="<n%>",
        help="Print a verdict on each benchmark. Exit with status 3 if one regressed by more than "
        "<n%%> or newly failed. The default is the threshold in [tool.mew.regressions], or 5%%.",
    )
    p.add_argument(
        "--format",
        default="rich",
        choices=("rich", "markdown"),
        help="Set the format of standard output. The default is rich, a table. markdown prints "
        "GitHub-flavored Markdown for a pull request comment or a CI job summary, with the "
        "verdicts of --gate in it.",
    )
    p.add_argument(
        "--show-context",
        action="append",
        default=[],
        metavar="<path>",
        help="Show the context field at <path> above the table. A glob shows every field it "
        "matches, and a parent every field below it. May be repeated.",
    )
    _add_where_arg(p, verb="Compare")
    p.set_defaults(_func=compare)


def _add_show_cmd(sub: argparse._SubParsersAction) -> None:
    p = _add_command(sub, "show", help="Print the results in result files.")
    p.add_argument(
        "files",
        nargs="+",
        metavar="<file>",
        help="Print the newest run in each file. With --where, print every matching run, "
        "oldest first.",
    )
    _add_filter_args(p, verb="Show")
    _add_where_arg(p, verb="Show")
    _add_summary_only_arg(p)
    p.set_defaults(_func=show)


def _add_log_cmd(sub: argparse._SubParsersAction) -> None:
    p = _add_command(sub, "log", help="List the runs in result files.")
    p.add_argument(
        "files",
        nargs="+",
        type=Path,
        metavar="<file>",
        help="List the runs in each file, newest first.",
    )
    _add_where_arg(p, verb="List")
    p.set_defaults(_func=log)


def _add_report_cmd(sub: argparse._SubParsersAction) -> None:
    p = _add_command(sub, "report", help="Write an HTML report of a result archive's history.")
    p.add_argument(
        "archive",
        type=Path,
        help="Read results from this JSONL file, as `mew run --append` writes.",
    )
    p.add_argument(
        "-o",
        "--output",
        type=Path,
        metavar="<file>",
        help="Write the report to <file>, which must end in .html. "
        "The default is the archive's name with .html as its extension, "
        "such as history.html for history.jsonl.gz.",
    )
    p.add_argument(
        "-r",
        "--revision",
        metavar="<rev>",
        help="Order runs along the first-parent history of <rev> in the project's repository. "
        "The default is HEAD.",
    )
    p.add_argument(
        "--baseline",
        metavar="<rev>",
        help="Show the suite's index relative to each machine's first run at or after <rev>. "
        "The default is the machine's first run.",
    )
    _add_where_arg(p, verb="Report")
    p.set_defaults(_func=report)


def _add_completions_cmd(sub: argparse._SubParsersAction) -> None:
    p = _add_command(sub, "completions", help="Print a shell completion script.")
    p.add_argument(
        "shell",
        choices=tuple(_completions.GENERATORS),
        help="Print the script for this shell.",
    )
    p.set_defaults(_func=completions)


def _build_parser() -> argparse.ArgumentParser:
    """Build the argparse command tree. Each subparser sets ``_func`` to its handler."""
    parser = _Parser(
        prog="mew",
        description="Microbenchmarking for Python via Google Benchmark.",
        formatter_class=_CommandHelpFormatter,
        add_help=False,
        allow_abbrev=False,
        # git-style, instead of argparse's `{list,ls,run,…} ...` enumeration.
        usage="mew [-h] [--version] <command> [<args>]",
    )
    if sys.version_info >= (3, 14):
        # mew's formatter colors the help itself.
        # Set before add_subparsers(), which hands the setting to each subcommand.
        parser.color = False
    parser.add_argument("-h", "--help", action="help", help="Show this help.")
    parser.add_argument(
        "--version", action="version", version=_VERSION, help="Show version information."
    )
    # Without prog, argparse splices the parent's usage into `mew run …`.
    sub = parser.add_subparsers(dest="_command", title="commands", metavar="<command>", prog="mew")

    _add_list_cmd(sub)
    _add_run_cmd(sub)
    _add_compare_cmd(sub)
    _add_show_cmd(sub)
    _add_log_cmd(sub)
    _add_report_cmd(sub)
    _add_completions_cmd(sub)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse command-line arguments and run the selected command.

    Parameters
    ----------
    argv : list[str], optional
        Arguments after the program name.
        Defaults to ``sys.argv[1:]``.

    Returns
    -------
    int
        The command's exit status.

    Raises
    ------
    SystemExit
        If the parser prints help, reports the version or rejects the arguments.
    """
    parser = _build_parser()
    args_in = list(sys.argv[1:] if argv is None else argv)
    if args_in[:1] == ["compare"]:
        # argparse consumes the next file as an optional value. Keep accepting
        # a separate percentage, and leave filenames after -- untouched.
        for i, arg in enumerate(args_in[:-1]):
            if arg == "--":
                break
            if arg == "--gate" and not args_in[i + 1].endswith("%"):
                args_in[i] = "--gate=default"
    args = parser.parse_args(args_in)
    func = getattr(args, "_func", None)
    if func is None:
        parser.print_help()
        return 0

    kwargs = {k: v for k, v in vars(args).items() if not k.startswith("_")}
    try:
        with warnings.catch_warnings():
            warnings.showwarning = functools.partial(_show_warning, warnings.showwarning)
            func(**kwargs)
    except BrokenPipeError:
        # A reader such as `head` closed stdout, so stop quietly with the status of a SIGPIPE.
        # Discard what stdout still buffers, as flushing it at exit would raise again.
        discard(sys.stdout.fileno())
        return _SIGPIPE_EXIT
    return 0


def _show_warning(
    default: Callable[..., None],
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: TextIO | None = None,
    line: str | None = None,
) -> None:
    """Print mew's own warnings as ``mew: warning: ...``, others with ``default``.

    mew attributes warnings to the caller, so from the CLI the location is its own
    code, which tells the user nothing.
    """
    if Path(filename).is_relative_to(Path(__file__).parent):
        warn(str(message))
    else:
        default(message, category, filename, lineno, file, line)


if __name__ == "__main__":
    raise SystemExit(main())
