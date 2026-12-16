"""Types and protocols for annotating benchmarks, reading results and writing managers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import (
    Any,
    Literal,
    NotRequired,
    Protocol,
    TypeAlias,
    TypedDict,
    runtime_checkable,
)

from mew._core import BatchIter, PauseScope, State

__all__ = [
    "BatchIter",
    "BenchmarkFn",
    "BenchmarkOptions",
    "BenchmarkResult",
    "MemoryMetrics",
    "PauseScope",
    "ProfilerSummary",
    "RunInfo",
    "SkipInfo",
]


class RunInfo(TypedDict):
    """The identity of the run a result came from: one call of :func:`mew.run`.

    Attributes
    ----------
    id : str
        A time-ordered UUIDv7, unique to the run.
    date : str
        When the run started, in UTC with milliseconds, e.g.
        ``"2026-11-08T12:24:23.559Z"``.
    name : str, optional
        The run's name, from :func:`mew.run`'s ``run_name``.
    """

    id: str
    date: str
    name: NotRequired[str]


class SkipInfo(TypedDict):
    """Why a benchmark's row has no measurement.

    Attributes
    ----------
    reason : {"error", "skipped"}
        ``"error"`` for ``state.skip_with_error()`` and a benchmark that raised,
        ``"skipped"`` for ``state.skip_with_message()``.
    message : str
        The message, or ``Type: message`` for a benchmark that raised.
    """

    reason: Literal["error", "skipped"]
    message: str


class BenchmarkResult(TypedDict):
    """The result of one benchmark repetition: its timings, counters and provenance.

    Every key is present except those marked optional. Result files add
    ``schema`` to each row.

    Attributes
    ----------
    name : str
        The benchmark as mew addresses it: the registered name, ``[case label]``
        for a family case, ``/threads:N`` when the benchmark set ``threads``.
        Shared by all repetitions of one benchmark.
    version : str or None
        The benchmark's ``version=``, else ``sha256:`` and a hash of its function's
        code, or ``None`` when mew can't read the source. ``mew compare`` doesn't
        gate a benchmark whose version differs from the baseline's.
    params : dict
        A family case's parameters, ``{}`` for a plain benchmark. Values JSON
        represents as themselves are kept. Any other is its type's qualified
        name, such as ``"torch.Tensor"``.
    repetition, repetitions : int
        Which repetition this is, from 0, of how many.
    threads : int
        Threads the benchmark ran on.
    iterations : int
        Iterations of the timed loop.
    real_time, cpu_time : float
        Per-iteration times in nanoseconds.
    label : str
        A label the benchmark set with ``state.set_label()``.
    skip : SkipInfo or None
        Why the row has no measurement, or ``None`` for a measured row.
    counters : list of dict
        The run's counters in name order, each with a ``name``, a ``value``
        (Google Benchmark has already applied the counter's flags) and, if the
        console shows it as more than a plain decimal number, a ``format``:
        ``one_k`` (1024 for binary prefixes), ``rate`` (shown per second),
        ``inverted`` (an inverted rate, shown in seconds) and ``exponent``
        (exponent notation).
    run : RunInfo, optional
        Identity of the run that produced this result.
    context : dict, optional
        Provenance: the mew version as ``mew``, :func:`mew.machine_context`,
        and what the run's ``context=``, or a setup file's ``context()`` hook,
        added.
    memory : dict or None
        The memory manager's figures (``peak_bytes``, ``total_allocations``,
        ``iterations``, ``allocations_per_iteration``, and optionally
        ``total_bytes`` and ``net_heap_growth``), or ``None`` when none ran
        or it measured nothing.
    cpu_profile : dict or None
        The profiler manager's summary, or ``None`` when none ran or it
        returned none. The ``mew.cpu`` profilers return a
        :class:`mew.cpu.CpuProfile`.
    """

    name: str
    version: str | None
    params: dict[str, Any]
    repetition: int
    repetitions: int
    threads: int
    iterations: int
    real_time: float
    cpu_time: float
    label: str
    skip: SkipInfo | None
    counters: list[dict[str, Any]]
    schema: NotRequired[str]
    run: NotRequired[RunInfo]
    context: NotRequired[dict[str, Any]]
    memory: dict[str, Any] | None
    cpu_profile: dict[str, Any] | None


class BenchmarkOptions(TypedDict, total=False):
    """Per-benchmark Google Benchmark options.

    All keys are optional. Omit one to fall back to Google Benchmark's default.
    ``min_time`` takes seconds (``0.5``, ``"0.5s"``, ``"500ms"``, ``"1m"``) or,
    as for :func:`mew.run`, a fixed iteration count (``"100x"``), the same as
    ``iterations=100``. ``min_warmup_time`` takes a time, but no count. A fixed
    iteration count cannot be combined with ``min_time`` in seconds or
    ``min_warmup_time``. ``use_real_time`` cannot be combined with
    ``use_manual_time``.

    ``threads`` requires a free-threaded interpreter. On a GIL build,
    :func:`mew.run` skips threaded benchmarks unless ``strict=True``. An
    iterable runs the benchmark once per thread count, e.g. ``[1, 2, 4, 8]``.
    """

    min_time: float | str
    min_warmup_time: float | str
    iterations: int
    repetitions: int
    use_real_time: bool
    use_manual_time: bool
    measure_process_cpu_time: bool
    threads: int | Iterable[int]


class MemoryMetrics(TypedDict):
    """The memory figures of one profiling pass. A float is rounded up, and an
    optional figure set to None counts as omitted.

    Attributes
    ----------
    peak_bytes : int or float
        Maximum live bytes.
    total_allocations : int or float
        Number of allocations.
    total_bytes : int or float or None, optional
        Total allocated bytes.
    net_heap_growth : int or float or None, optional
        Live-byte increase over the measurement.
    """

    peak_bytes: int | float
    total_allocations: int | float
    total_bytes: NotRequired[int | float | None]
    net_heap_growth: NotRequired[int | float | None]


# Mapping, so a TypedDict such as mew.cpu.CpuProfile matches; at runtime, a dict.
ProfilerSummary: TypeAlias = Mapping[str, Any]
"""The summary :meth:`mew.ProfilerManager.get_result` returns.

It lands in each row's ``cpu_profile`` block, an empty one included. It must be a
``dict``, a TypedDict such as :class:`mew.cpu.CpuProfile` included: another mapping
fails the run with ``TypeError``. Keys are strings and values anything
:func:`json.dumps` accepts, ``None`` included. A value it rejects, such as a NumPy
integer, fails the run with ``TypeError``.
"""


@runtime_checkable
class BenchmarkFn(Protocol):
    """A benchmark function, called with a :class:`mew.State` and its case's parameters.

    A case of a family from :func:`mew.parametrize` passes
    its parameters as keyword arguments. A plain benchmark gets none.
    """

    __name__: str
    __qualname__: str

    def __call__(self, state: State, /, *args: Any, **kwargs: Any) -> None: ...
