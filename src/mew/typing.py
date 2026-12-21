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
    """The identity of the run a result came from, which is one call of :func:`mew.run`.

    Attributes
    ----------
    id : str
        A time-ordered UUIDv7, unique to the run.
    date : str
        When the run started, in UTC with milliseconds, such as ``"2026-11-08T12:24:23.559Z"``.
    name : str, optional
        The run's name, from :func:`mew.run`'s ``run_name``.
    """

    id: str
    date: str
    name: NotRequired[str]


class SkipInfo(TypedDict):
    """Why a benchmark was skipped or failed.

    Attributes
    ----------
    reason : {"error", "skipped"}
        ``"error"`` for ``state.skip_with_error()`` or an exception.
        ``"skipped"`` for ``state.skip_with_message()``.
    message : str
        The message, or ``Type: message`` for a benchmark that raised.
    """

    reason: Literal["error", "skipped"]
    message: str


class BenchmarkResult(TypedDict):
    """The result of one benchmark repetition, with its timings, counters and provenance.

    Every key is present except those marked optional.
    Result files add ``schema`` to each row.

    Attributes
    ----------
    name : str
        The benchmark as mew addresses it.
        Family cases append ``[case label]`` to the registered name.
        Threaded benchmarks append ``/threads:N``.
        All repetitions of one benchmark share it.
    version : str or None
        The explicit ``version=`` or ``sha256:`` followed by a hash of the function's code.
        Without an explicit version or readable source, the value is ``None``.
        ``mew compare`` doesn't gate a benchmark whose version differs from the baseline's.
    params : dict
        A family case's parameters, ``{}`` for a plain benchmark.
        Values JSON represents as themselves are kept.
        Any other is its type's qualified name, such as ``"torch.Tensor"``.
    repetition : int
        Which repetition this is, from 0.
    repetitions : int
        How many repetitions the benchmark ran.
    threads : int
        Threads the benchmark ran on.
    iterations : int
        Iterations of the timed loop.
    real_time : float
        Wall-clock time per iteration, in nanoseconds.
    cpu_time : float
        CPU time per iteration, in nanoseconds.
    label : str
        A label the benchmark set with ``state.set_label()``.
    skip : SkipInfo or None
        The reason for a skip or failure, or ``None`` on success.
        A failed profiling pass leaves the measured times intact.
    counters : list of dict
        The run's counters in name order, each with a ``name`` and a ``value``.
        Google Benchmark has already applied the counter's flags to the value.
        A non-finite counter value reads back from JSON as ``None``.
        A counter the console shows as more than a plain decimal number also has a ``format``.
        ``one_k`` is 1024 for binary prefixes.
        ``rate`` displays a value per second and ``inverted`` an inverted rate in seconds.
        ``exponent`` selects exponent notation.
    run : RunInfo, optional
        Identity of the run that produced this result.
    context : dict, optional
        The mew version under ``mew`` and the fields from :func:`mew.machine_context`.
        The run's ``context=`` or the setup file's ``context()`` hook can add fields.
    memory : dict or None
        The memory manager's figures, or ``None`` when none ran or it measured nothing.
        The fields include ``peak_bytes``, ``total_allocations`` and ``iterations``.
        They also include ``allocations_per_iteration``.
        ``total_bytes`` and ``net_heap_growth`` are optional.
    cpu_profile : dict or None
        The profiler manager's summary, or ``None`` when none ran or it returned none.
        The ``mew.cpu`` profilers return a :class:`mew.cpu.CpuProfile`.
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

    Omit a key to use Google Benchmark's default.

    Attributes
    ----------
    min_time : float or str, optional
        Minimum duration, such as ``0.5``, ``"0.5s"``, ``"500ms"`` or ``"1m"``.
        A count such as ``"100x"`` is equivalent to ``iterations=100``.
    min_warmup_time : float or str, optional
        Minimum warm-up duration before measurement.
    iterations : int, optional
        Fixed iteration count per repetition.
        A fixed count precludes a minimum duration or warm-up.
    repetitions : int, optional
        Number of measurements per benchmark.
    use_real_time : bool, optional
        Use elapsed time to determine the iteration count.
    use_manual_time : bool, optional
        Use times supplied by :meth:`mew.State.set_iteration_time`.
        This option is incompatible with ``use_real_time``.
    measure_process_cpu_time : bool, optional
        Measure CPU time across the entire process.
    threads : int or Iterable[int], optional
        Run the benchmark once per thread count, for example ``[1, 2, 4, 8]``.
        Threaded benchmarks require a free-threaded interpreter.
        On GIL builds, :func:`mew.run` skips them or raises if ``strict=True``.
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
    """The memory figures of one profiling pass.

    A float is rounded up, and an optional figure set to ``None`` counts as omitted.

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


# A Mapping, so a TypedDict such as mew.cpu.CpuProfile matches.
ProfilerSummary: TypeAlias = Mapping[str, Any]
"""The summary :meth:`mew.ProfilerManager.get_result` returns.

The summary populates the row's ``cpu_profile`` block even when empty.
Use a dict or a TypedDict such as :class:`mew.cpu.CpuProfile`.
Keys must be strings and values must be accepted by :func:`json.dumps`.
Other mappings and unsupported values such as NumPy integers raise ``TypeError``.
"""


@runtime_checkable
class BenchmarkFn(Protocol):
    """A benchmark function, called with a :class:`mew.State` and its case's parameters.

    A case of a family from :func:`mew.parametrize` passes its parameters as keyword arguments.
    A plain benchmark gets none.
    """

    __name__: str
    __qualname__: str

    def __call__(self, state: State, /, *args: Any, **kwargs: Any) -> None: ...
