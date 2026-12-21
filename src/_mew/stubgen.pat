# nanobind stubgen patterns applied to src/mew/_core.pyi.

# Drop the `__str__ = __repr__` alias stubgen emits for IntFlag enums, which it
# writes *before* the `def __repr__` it aliases (ty: unresolved-reference).
CounterFlags\.__str__:

# The iterator protocol is bound through type slots, which stubgen sees as
# untyped slot wrappers; restore the typed signatures.
State\.__iter__:
    def __iter__(self) -> State: ...

State\.__next__:
    def __next__(self) -> None: ...

BatchIter\.__iter__:
    def __iter__(self) -> BatchIter: ...

BatchIter\.__next__:
    def __next__(self) -> int: ...

# State.pause and PauseScope are bound as plain CPython methods, which stubgen
# sees as untyped method descriptors.
State\.pause:
    def pause(self) -> PauseScope:
        \doc

PauseScope\.__enter__:
    \from typing import Self
    def __enter__(self) -> Self: ...

PauseScope\.__exit__:
    \import types
    def __exit__(self, exc_type: type[BaseException] | None, exc_value: BaseException | None, traceback: types.TracebackType | None) -> None: ...

# Signatures more precise than the bound C++ types. Written here rather than with
# nb::typed or nb::sig, which are verbose, and the latter has stubgen import mew,
# and with it a second _core, to name mew's Python classes.
\bcpu_info$:
    def cpu_info() -> dict[str, int | bool]:
        \doc

\bregister_benchmark$:
    \from collections.abc import Callable
    \from typing import Any
    def register_benchmark(name: str, fn: Callable[[State], None], options: dict[str, Any] = {}, file: str | None = None) -> None:
        \doc

\brun_benchmarks$:
    \from collections.abc import Sequence
    \from typing import Any
    \import mew._reporter
    \import mew._runner
    def run_benchmarks(argv: Sequence[str], reporter: mew._reporter.Reporter, run_context: dict[str, Any] = {}, params: dict[str, dict[str, Any]] = {}, versions: dict[str, str | None] = {}, capture: mew._runner._OutputCapture | None = None, timeout: float = 0.0, stderr_fd: int = -1) -> int:
        \doc

\bregister_memory_manager$:
    \import mew._bases
    def register_memory_manager(manager: mew._bases.MemoryManager) -> None:
        \doc

\bregister_profiler_manager$:
    \import mew._bases
    def register_profiler_manager(manager: mew._bases.ProfilerManager) -> None:
        \doc
