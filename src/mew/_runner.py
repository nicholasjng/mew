"""Run registered benchmarks through Google Benchmark.

Also captures what benchmarks print, native writes included, for the run's
duration (:class:`_OutputCapture`).
"""

from __future__ import annotations

import functools
import os
import sys
import tempfile
import threading
import time
import uuid
import warnings
from collections.abc import Generator, Iterable, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from typing import Any, BinaryIO

from mew import _core
from mew._bases import MemoryManager, ProfilerManager
from mew._console import discard, plural
from mew._machine import machine_context, vcs_context
from mew._options import (
    check_count,
    check_instance,
    check_run_name,
    check_strict,
    is_threaded,
    names_of,
    parse_min_time,
    parse_min_warmup_time,
    threaded_on_gil,
)
from mew._registry import REGISTRY, Entry, longest_row_name, selected_cases
from mew._reporter import Reporter, RichReporter, _Fanout
from mew._results import encode_context

__all__ = ["run"]


_last_run_id = 0
_run_id_lock = threading.Lock()


def _new_run_id() -> str:
    """Return a time-ordered UUIDv7 string, later than any this process made before.

    Sub-millisecond time fills ``rand_a`` (RFC 9562, method 3). An id that
    wouldn't sort after the previous one takes its successor instead, so runs
    that start within one clock tick, such as two short runs that append to
    one file, keep their order in ``mew log``.
    """
    global _last_run_id
    unix_ms, sub_ms_ns = divmod(time.time_ns(), 1_000_000)
    rand_a = sub_ms_ns * 4096 // 1_000_000
    rand_b = int.from_bytes(os.urandom(8)) & 0x3FFF_FFFF_FFFF_FFFF
    value = (
        ((unix_ms & 0xFFFF_FFFF_FFFF) << 80)  # unix_ts_ms
        | (0x7 << 76)  # version 7
        | (rand_a << 64)
        | (0b10 << 62)  # RFC 4122/9562 variant
        | rand_b
    )
    with _run_id_lock:
        value = max(value, _last_run_id + 1)
        _last_run_id = value
    return str(uuid.UUID(int=value))


_DEFAULT_MIN_TIME = "0.5s"


def _gb_argv(
    min_time: str | float | None,
    min_warmup_time: str | float | None,
    repetitions: int | None,
    random_interleaving: bool,
    dry_run: bool,
) -> list[str]:
    """Validate the global run options and render them as Google Benchmark flags.

    Pure, so :func:`run` calls it before the run has any side effects. All values
    are emitted because Google Benchmark flags persist across runs in the same
    process. Decorator options take precedence, except that an ``Nx`` min_time
    also overrides a decorator's min_time.
    """
    if repetitions is not None:
        check_count(repetitions, "repetitions")
    warmup = parse_min_warmup_time(min_warmup_time) if min_warmup_time is not None else 0
    mt = parse_min_time(min_time) if min_time is not None else _DEFAULT_MIN_TIME
    return [
        "mew",
        f"--benchmark_min_time={mt}",
        f"--benchmark_min_warmup_time={warmup}",
        f"--benchmark_repetitions={repetitions if repetitions is not None else 1}",
        f"--benchmark_enable_random_interleaving={'true' if random_interleaving else 'false'}",
        f"--benchmark_dry_run={'true' if dry_run else 'false'}",
    ]


# Google Benchmark shares its registry and managers across all runs.
_run_lock = threading.Lock()


@contextmanager
def _exclusive_run() -> Generator[None]:
    if not _run_lock.acquire(blocking=False):
        raise RuntimeError("a benchmark run is already in progress")
    try:
        yield
    finally:
        _run_lock.release()


def run(
    entries: Sequence[Entry] | None = None,
    *,
    reporter: Reporter | Iterable[Reporter] | None = None,
    min_time: str | float | None = None,
    min_warmup_time: str | float | None = None,
    repetitions: int | None = None,
    random_interleaving: bool = False,
    run_name: str | None = None,
    context: Mapping[str, Any] | None = None,
    strict: bool = False,
    memory_manager: MemoryManager | None = None,
    profiler_manager: ProfilerManager | None = None,
    capture_output: bool = True,
    dry_run: bool = False,
) -> int:
    """Run benchmarks, by default every registered one.

    Each call is one run, whose time-ordered ID every row carries, so several
    runs can share a result file.

    A memory or profiler pass can raise or call ``skip_with_error()``.
    The row reports the error and retains its measured times.
    A failed memory pass skips the profiler pass for that repetition.

    Parameters
    ----------
    entries : Sequence[Entry], optional
        Benchmarks to run, such as those :meth:`Registry.filter` returns. ``None``
        runs every registered benchmark.
    reporter : Reporter, Iterable[Reporter], or None, optional
        One reporter or several, and none for an empty list. ``None`` prints
        mew's console table with a :class:`mew.RichReporter`.
    min_time : str or float, optional
        Minimum time per benchmark, such as ``0.5``, ``"0.5s"``, ``"500ms"`` or
        ``"1m"``, or a fixed iteration count, such as ``"100x"``. A benchmark's
        own ``iterations`` wins over both, and its own ``min_time`` only over a
        time.
    min_warmup_time : str or float, optional
        How long each benchmark warms up before it is measured, as a time like
        ``min_time``'s.
    repetitions : int, optional
        Runs per benchmark. Statistics across runs need at least 2.
    random_interleaving : bool, default False
        Shuffle repetitions across benchmarks, so drift in load or temperature
        spreads over all of them. Needs ``repetitions > 1``.
    run_name : str, optional
        A name for the run, such as ``"before"``, stored with its ID in every
        row's ``run`` block.
    context : Mapping[str, Any], optional
        What to record about the run beside the machine and the working copy's
        commit, such as a dataset, in every row's ``context``. Its keys win over
        mew's own, so ``{"vcs": mew.vcs_context(path)}`` records another
        checkout's commit, and ``{"vcs": None}`` none. Nested mappings and lists
        are kept. A value JSON can't hold is stored as its type's qualified
        name, a path as its string.
    strict : bool, default False
        Raise when threaded benchmarks are selected on a GIL build, where they
        can't run. Otherwise mew warns and leaves them out of the results, which
        in CI can hide a misconfiguration.
    memory_manager : MemoryManager, optional
        Measures memory in an extra, untimed pass of at most 16 iterations, as
        Google Benchmark does, such as :class:`mew.memory.MemrayManager`. Its
        figures land in each row's ``memory`` block.
    profiler_manager : ProfilerManager, optional
        Profiles an extra, untimed pass, such as :class:`mew.cpu.TachyonManager`.
        Its summary lands in each row's ``cpu_profile`` block.
    capture_output : bool, default True
        Hold back what benchmarks write to stdout and stderr, native code
        included, and print it to stderr after the run, so it can't break up
        the console table or JSON on stdout. Disable it to see output live,
        such as when debugging a crash, which would lose what was held back.
    dry_run : bool, default False
        Run each benchmark for one iteration, without warm-up or repetitions,
        whatever its options say, to check that the suite runs. Its rows
        measure nothing worth keeping.

    Returns
    -------
    int
        How many benchmarks ran, ``0`` if none were selected.

    Raises
    ------
    TypeError
        If a run option has the wrong type, such as a reporter or manager that
        doesn't subclass mew's class.
    ValueError
        If a run option is out of range, or ``run_name`` is empty.
    RuntimeError
        If a run is in progress or strict mode selects threaded benchmarks on a GIL build.
    """
    return _run(
        entries,
        reporter=reporter,
        min_time=min_time,
        min_warmup_time=min_warmup_time,
        repetitions=repetitions,
        random_interleaving=random_interleaving,
        run_name=run_name,
        context=context,
        strict=strict,
        memory_manager=memory_manager,
        profiler_manager=profiler_manager,
        capture_output=capture_output,
        dry_run=dry_run,
        timeout=None,
    )


@_exclusive_run()
def _run(
    entries: Sequence[Entry] | None = None,
    *,
    timeout: float | None,
    reporter: Reporter | Iterable[Reporter] | None = None,
    min_time: str | float | None = None,
    min_warmup_time: str | float | None = None,
    repetitions: int | None = None,
    random_interleaving: bool = False,
    run_name: str | None = None,
    context: Mapping[str, Any] | None = None,
    strict: bool = False,
    memory_manager: MemoryManager | None = None,
    profiler_manager: ProfilerManager | None = None,
    capture_output: bool = True,
    dry_run: bool = False,
) -> int:
    """Run the suite. Only the CLI can opt into process termination."""
    cli = _gb_argv(min_time, min_warmup_time, repetitions, random_interleaving, dry_run)
    if run_name is not None:
        check_run_name(run_name)
    if context is not None and (
        not isinstance(context, Mapping) or not all(isinstance(k, str) for k in context)
    ):
        raise TypeError(f"context must be a mapping with string keys, got {context!r}")
    if memory_manager is not None:
        check_instance(memory_manager, MemoryManager, "memory_manager")
    if profiler_manager is not None:
        check_instance(profiler_manager, ProfilerManager, "profiler_manager")
    selected = list(entries) if entries is not None else REGISTRY.all()
    if not selected:
        return 0

    if strict:
        check_strict(selected)
    if skipped := threaded_on_gil(selected):
        # Dropped without rows, as they never ran.
        warnings.warn(
            f"skipped {plural(len(skipped), 'threaded benchmark')} on a GIL build: "
            f"{names_of(skipped)}\n"
            "hint: threads need a free-threaded interpreter",
            RuntimeWarning,
            stacklevel=4,  # Skip _run(), contextlib and the public or CLI wrapper.
        )
        selected = [e for e in selected if not is_threaded(e.options)]
        if not selected:
            return 0
    threaded = any(is_threaded(e.options) for e in selected)

    rep: Reporter
    if reporter is None:
        rep = RichReporter(
            show_memory=memory_manager is not None,
            show_cpu=profiler_manager is not None,
            name_width=longest_row_name(selected),
        )
    elif isinstance(reporter, Reporter):
        rep = reporter  # even if iterable
    else:
        # A value that isn't iterable fails the check below as a single reporter of the wrong type.
        reps = list(reporter) if isinstance(reporter, Iterable) else [reporter]
        for r in reps:
            check_instance(r, Reporter, "reporter")
        rep = reps[0] if len(reps) == 1 else _Fanout(reps)  # an empty one reports nothing

    from mew import __version__  # deferred, as mew imports this module

    run: dict[str, Any] = {
        "id": _new_run_id(),
        # Fixed width (UTC, milliseconds, "Z"), so dates sort as strings.
        "date": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    if run_name is not None:
        run["name"] = run_name
    # The suite's own values come last, so they can override mew's.
    # machine_context() also loads GB's CPU info before the run, with its probes' output silenced.
    provenance = {
        "mew": __version__,
        **machine_context(),
        "vcs": vcs_context(),
        **encode_context(context or {}),
    }
    run_context = {"run": run, "context": provenance}

    # Otherwise a second mew.run() in the same process would register the entries twice.
    _core.clear_registered_benchmarks()
    # By registered name, for the rows' `params` and `version`.
    params: dict[str, dict[str, Any]] = {}
    versions: dict[str, str | None] = {}
    for entry in selected:
        if (family := entry._family) is None:
            _core.register_benchmark(entry.name, entry.fn, dict(entry.options), entry.file)
            versions[entry.name] = entry.version
            continue
        # Each case is a benchmark of its own, with its index bound.
        for i, case_name in selected_cases(entry):
            fn = functools.partial(family.run_case, case=i)
            _core.register_benchmark(case_name, fn, dict(entry.options), entry.file)
            versions[case_name] = entry.version
            params[case_name] = family.params[i]

    # On free-threaded builds, the first second-thread creation runs a stop-the-world pass.
    # It would deadlock GB's attaching workers, so trigger it here.
    if threaded:
        _core.warmup_free_threading()

    # GB keeps a raw pointer to each manager.
    # One left registered would silently profile the next run() in this process.
    with ExitStack() as stack:
        if memory_manager is not None:
            _core.register_memory_manager(memory_manager)
            stack.callback(_core.unregister_memory_manager)
        if profiler_manager is not None:
            _core.register_profiler_manager(profiler_manager)
            stack.callback(_core.unregister_profiler_manager)
        stderr_fd = -1
        if timeout is not None:
            stderr_fd = os.dup(2)
            stack.callback(os.close, stderr_fd)
        capture = None
        if capture_output:
            capture = _OutputCapture(stack.enter_context(tempfile.TemporaryFile()))
            stack.callback(capture.close)
        return _core.run_benchmarks(
            cli, rep, run_context, params, versions, capture, timeout or 0.0, stderr_fd
        )


class _OutputCapture:
    """Redirect fds 1 and 2 into ``file`` until :meth:`close`. The caller owns ``file``."""

    def __init__(self, file: BinaryIO) -> None:
        self._file = file
        self._saved = (os.dup(1), os.dup(2))
        self.resume()

    def resume(self) -> None:
        # Runs after a reporter's callback, where a broken pipe ends the run.
        self._flush(reraise=True)
        os.dup2(self._file.fileno(), 1)
        os.dup2(self._file.fileno(), 2)

    def suspend(self) -> None:
        # Runs before a callback, or before finalize() closes the reporters' files.
        # A broken pipe here comes from a callback that already raised it.
        self._flush(reraise=False)
        os.dup2(self._saved[0], 1)
        os.dup2(self._saved[1], 2)

    def _flush(self, *, reraise: bool) -> None:
        """Flush Python's streams. Once stdout's reader leaves, as ``| head`` does,
        stdout and its saved copy go to the null device, so later writes go nowhere
        instead of raising :class:`BrokenPipeError` again."""
        try:
            sys.stdout.flush()
        except BrokenPipeError:
            discard(1, self._saved[0])
            sys.stdout.flush()  # what it held, to the null device
            if reraise:
                raise
        finally:
            sys.stderr.flush()

    def close(self) -> None:
        """Restore the streams, then print everything captured to stderr."""
        # A no-op if already suspended.
        self.suspend()
        for fd in self._saved:
            os.close(fd)
        self._file.seek(0)
        if captured := self._file.read().decode(errors="replace"):
            sys.stderr.write(f"\noutput from benchmarks:\n{captured}")
            sys.stderr.flush()
