"""The mew C++ core (Google Benchmark bindings)."""

import enum
import types
from collections.abc import Callable, Sequence
from typing import Any, Self

import mew._typing
import mew.reporter
import mew.runner

BENCHMARK_COMMIT: str = "7a233d1c4d1525c91e81ec05b0928694b146585a"

BENCHMARK_VERSION: str = "v1.10.0-56-g7a233d1c+mew"

def warmup_free_threading() -> None:
    """Attach one native thread to initialize free-threaded CPython state."""

def cpu_info() -> dict[str, int | bool]:
    """
    CPU count, and whether frequency scaling was detected (sysfs on Linux, sysctl on macOS).
    """

def run_benchmarks(
    argv: Sequence[str],
    reporter: mew.reporter.Reporter,
    run_context: dict[str, Any] = {},
    params: dict[str, dict[str, Any]] = {},
    versions: dict[str, str | None] = {},
    capture: mew.runner.OutputCapture | None = None,
) -> int:
    """
    Initialize Google Benchmark with `argv` and run all registered benchmarks,
    reporting through `reporter`.
    `params` maps a registered name to its case's parameters, and `versions` to
    its version, both stamped on its rows.
    `capture` (an active mew.runner.OutputCapture) is suspended around every
    reporter callback, so reporters write to the real stdout/stderr.
    Returns the number of benchmarks run.
    """

class CounterFlags(enum.IntFlag):
    """
    Flags that set how Google Benchmark normalizes and shows a counter.

    Combine them with ``|``, e.g. ``kIsRate | kInvert``.
    """

    def __repr__(self, /):
        """Return repr(self)."""

    kDefaults = 0

    kIsRate = 1

    kAvgThreads = 2

    kAvgThreadsRate = 3

    kIsIterationInvariant = 4

    kIsIterationInvariantRate = 5

    kAvgIterations = 8

    kAvgIterationsRate = 9

    kStringifyExponent = 16

    kInvert = -2147483648

class CounterOneK(enum.Enum):
    """The base, 1000 or 1024, of a counter's displayed prefixes."""

    kIs1000 = 1000

    kIs1024 = 1024

class BatchIter:
    """Iterator yielding batch sizes from `State.batches`."""

    def __iter__(self) -> BatchIter: ...
    def __next__(self) -> int: ...

class PauseScope:
    """Context manager that pauses State timing within a scope."""

    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: types.TracebackType | None,
    ) -> None: ...

class State:
    """
    The state of a running benchmark. Iterating it runs the timed loop.

    Only the body of ``for _ in state:`` is timed. Code before and after the
    loop is setup and teardown.

    Warnings
    --------
    A State, and the pause scopes and batch iterators it returns, are valid
    only while the benchmark function runs. Using one kept past its return,
    such as in a global or a closure, is undefined behavior: it reads freed
    memory, and may return garbage or crash the interpreter.
    """

    def __iter__(self) -> State: ...
    def __next__(self) -> None: ...
    def pause(self) -> PauseScope:
        """
        Return a context manager that pauses timing for its ``with`` block.

        Inside another pause it does nothing. Entering it outside the benchmark
        loop, or again while it is active, raises :class:`RuntimeError`.

        Returns
        -------
        AbstractContextManager
            The pause scope.
        """

    def batches(self, n: int) -> BatchIter:
        """
        Iterate in batches of ``n``, reducing dispatch overhead for fast bodies.

        Parameters
        ----------
        n : int
            Iterations per batch.

        Yields
        ------
        int
            ``n`` at each step. The final batch may exceed the iteration budget.

        Raises
        ------
        ValueError
            If ``n`` is less than 1.
        """

    def skip_with_error(self, msg: str) -> None:
        """
        Abort this benchmark and mark it failed. The row reports as skipped.

        Parameters
        ----------
        msg : str
            The reason, reported as the row's ``skip.message``.
        """

    def skip_with_message(self, msg: str) -> None:
        """
        Abort this benchmark without marking it an error (e.g. an unmet precondition).

        Parameters
        ----------
        msg : str
            The reason, reported as the row's ``skip.message``.
        """

    def set_label(self, label: str) -> None:
        """
        Attach a free-form label to this benchmark's reported row.

        Parameters
        ----------
        label : str
            The label. It replaces one set before.
        """

    def set_iteration_time(self, seconds: float) -> None:
        """
        Report the elapsed time of one iteration yourself.

        Only honored when the benchmark sets ``use_manual_time``.

        Parameters
        ----------
        seconds : float
            The iteration's elapsed time in seconds.
        """

    def set_items_processed(self, items: int) -> None:
        """
        Record how many items the body handled, reported as items/second.

        Parameters
        ----------
        items : int
            Items handled over all iterations.
        """

    def set_bytes_processed(self, n_bytes: int) -> None:
        """
        Record how many bytes the body handled, reported as bytes/second.

        Parameters
        ----------
        n_bytes : int
            Bytes handled over all iterations.
        """

    def set_counter(
        self,
        name: str,
        value: float,
        flags: CounterFlags = CounterFlags.kDefaults,
        one_k: CounterOneK = CounterOneK.kIs1000,
    ) -> None:
        """
        Attach a user-defined counter, surfaced in the row's ``counters``.

        Parameters
        ----------
        name : str
            The counter's name.
        value : float
            Its value, before ``flags`` apply.
        flags : CounterFlags, default CounterFlags.kDefaults
            How Google Benchmark normalizes the value, e.g. as a rate, and
            whether the console shows it in exponent notation.
        one_k : CounterOneK, default CounterOneK.kIs1000
            Whether the console scales the value with decimal or binary prefixes.
        """

    @property
    def iterations(self) -> int:
        """
        Iterations completed so far, equal to the total iteration count once the loop finishes.
        """

    @property
    def threads(self) -> int:
        """
        Threads used in this run, 1 without threaded mode or in a profiling pass.
        """

    @property
    def thread_index(self) -> int:
        """Index of the thread owning this State, in ``[0, threads)``."""

    @property
    def name(self) -> str:
        """The registered benchmark name."""

    @property
    def skipped(self) -> bool:
        """Whether this benchmark was skipped, by either ``skip_with_*`` call."""

    @property
    def error_occurred(self) -> bool:
        """
        Whether :meth:`skip_with_error`, not :meth:`skip_with_message`, skipped it.
        """

    @property
    def max_iterations(self) -> int:
        """Iteration count Google Benchmark budgeted for this run."""

def register_benchmark(
    name: str, fn: Callable[[State], None], options: dict[str, Any] = {}, file: str | None = None
) -> None:
    """
    Register `fn` as a benchmark under `name`, with mew's normalized benchmark options.
    `file` is its source file, whose line a raised exception's skip message names.
    """

def clear_registered_benchmarks() -> None:
    """Drop all previously registered benchmarks from the global registry."""

def register_memory_manager(manager: mew._typing.MemoryManager) -> None:
    """
    Register `manager` as Google Benchmark's memory manager, replacing any other.
    Requires `start()` and `stop()`. `stop()` returns memory metrics or None.
    Pair with `unregister_memory_manager`.
    """

def unregister_memory_manager() -> None: ...
def register_profiler_manager(manager: mew._typing.ProfilerManager) -> None:
    """
    Register `manager` as Google Benchmark's profiler manager, replacing any other.
    Requires `after_setup_start()` and `before_teardown_stop()`. Supports optional
    `get_result()`, `pause()`, and `resume()` hooks.
    Pair with `unregister_profiler_manager`.
    """

def unregister_profiler_manager() -> None: ...
