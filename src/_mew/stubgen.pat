# Match the build-tree module imported by nanobind.stubgen.

# Stubgen emits __str__ = __repr__ before the definition of __repr__.
^_core\.CounterFlags\.__str__$:

# Both iterators use PyObject_SelfIter. Slot wrappers carry no annotations.
^_core\.(?:State|BatchIter)\.__iter__$:
    \from typing import Self
    def __iter__(self, /) -> Self: ...

^_core\.State\.__next__$:
    def __next__(self, /) -> None: ...

^_core\.BatchIter\.__next__$:
    def __next__(self, /) -> int: ...

# The pause methods are positional-only CPython method descriptors.
^_core\.State\.pause$:
    def pause(self, /) -> PauseScope:
        \doc

^_core\.PauseScope\.__enter__$:
    \from typing import Self
    def __enter__(self, /) -> Self: ...

^_core\.PauseScope\.__exit__$:
    \from types import TracebackType
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
        /,
    ) -> None: ...

# Refine the C++ types here. Resolving mew classes in nb::sig would import
# the installed mew package and load a second copy of _core during generation.
^_core\.cpu_info$:
    \from typing import TypedDict
    class _CPUInfo(TypedDict):
        num_cpus: int
        cpu_scaling_enabled: bool

    def cpu_info() -> _CPUInfo:
        \doc

^_core\.register_benchmark$:
    \from collections.abc import Callable
    \from typing import Any
    def register_benchmark(
        name: str,
        fn: Callable[[State], None],
        options: dict[str, Any] = ...,
        file: str | None = None,
    ) -> None:
        \doc

^_core\.run_benchmarks$:
    \from collections.abc import Sequence
    \from typing import Any
    \import mew._reporter, mew._runner
    def run_benchmarks(
        argv: Sequence[str],
        reporter: mew._reporter.Reporter,
        run_context: dict[str, Any] = ...,
        params: dict[str, dict[str, Any]] = ...,
        versions: dict[str, str | None] = ...,
        capture: mew._runner._OutputCapture | None = None,
        timeout: float = 0.0,
        stderr_fd: int = -1,
    ) -> int:
        \doc

^_core\.register_memory_manager$:
    \import mew._bases
    def register_memory_manager(manager: mew._bases.MemoryManager) -> None:
        \doc

^_core\.register_profiler_manager$:
    \import mew._bases
    def register_profiler_manager(manager: mew._bases.ProfilerManager) -> None:
        \doc
