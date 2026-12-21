"""In-process profiling: the Google Benchmark memory/profiler managers."""

from __future__ import annotations

import contextlib
import importlib
import math
import re
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from typing import Any, cast

import pytest
from _helpers import SAMPLE_TIME, Capture, sample_work

import mew

_MEMORY = {"peak_bytes": 1024, "total_bytes": 2048, "total_allocations": 5, "net_heap_growth": 512}
_REQUIRED_MEMORY = {"peak_bytes": 1024, "total_allocations": 5}
_PROFILE = {
    "profiler": "fake",
    "wall_time": 0.5,
    "sample_count": 500,
    "top_function": {"function": "foo", "file": "bar.py", "line": None, "self_time": 0.3},
}


class FakeMemoryManager(mew.MemoryManager):
    """Memory manager returning ``result`` from stop(), so the stamp path is
    testable without memray. ``calls`` logs each hook."""

    def __init__(self, result: Any = _MEMORY) -> None:
        self.result = result
        self.calls: list[str] = []

    def start(self) -> None:
        self.calls.append("start")

    def stop(self) -> Any:
        self.calls.append("stop")
        return self.result


class FakeProfilerManager(mew.ProfilerManager):
    """Profiler manager returning ``result`` from get_result(), standing in for a
    sampler. ``calls`` logs each hook."""

    def __init__(self, result: Any = _PROFILE) -> None:
        self.result = result
        self.calls: list[str] = []

    def after_setup_start(self) -> None:
        self.calls.append("start")

    def before_teardown_stop(self) -> None:
        self.calls.append("stop")

    def pause(self) -> None:
        self.calls.append("pause")

    def resume(self) -> None:
        self.calls.append("resume")

    def get_result(self) -> Any:
        return self.result


class _BareProfiler(mew.ProfilerManager):
    """A profiler manager with only the hooks its class requires."""

    def after_setup_start(self) -> None:
        pass

    def before_teardown_stop(self) -> None:
        pass


class _BareMemory(mew.MemoryManager):
    """A memory manager with only the hooks its class requires."""

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


def _register_noop(**options: Any) -> None:
    """Register a benchmark that does nothing, for tests about the passes around it."""

    def bench_noop(state):
        for _ in state:
            pass

    mew.benchmark(**options)(bench_noop)


def test_registered_managers_are_released_before_interpreter_teardown():
    """Low-level registrations are released at exit, even without a mew.run() call."""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            textwrap.dedent("""\
                import atexit
                import gc
                import sys
                import weakref

                refs = []

                def verify_cleanup():
                    gc.collect()
                    assert not sys.is_finalizing()
                    assert all(ref() is None for ref in refs)
                    print("managers released")

                # Runs after mew's cleanup: atexit calls handlers in reverse order.
                atexit.register(verify_cleanup)

                from mew import _core

                class Manager:
                    pass

                for register in (
                    _core.register_memory_manager,
                    _core.register_profiler_manager,
                ):
                    manager = Manager()
                    refs.append(weakref.ref(manager))
                    register(manager)
                    del manager
                """),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "managers released\n", result.stderr
    assert result.stderr == ""


def test_registering_a_manager_replaces_the_previous_one():
    """Registering replaces the previous manager. Upstream GB does so for the memory manager,
    but refuses a second profiler manager; mew's binding clears the first one."""
    from mew import _core

    _register_noop(iterations=2)
    first_mem, second_mem = FakeMemoryManager(), FakeMemoryManager()
    first_prof, second_prof = FakeProfilerManager(), FakeProfilerManager()
    _core.register_memory_manager(first_mem)
    _core.register_profiler_manager(first_prof)
    try:
        _core.register_memory_manager(second_mem)
        _core.register_profiler_manager(second_prof)
        mew.run(reporter=Capture())
    finally:
        _core.unregister_memory_manager()
        _core.unregister_profiler_manager()
    assert first_mem.calls == first_prof.calls == []
    assert second_mem.calls == second_prof.calls == ["start", "stop"]


@pytest.mark.parametrize(
    ("metrics", "block"),
    [
        (_MEMORY, {**_MEMORY, "iterations": 1, "allocations_per_iteration": 5.0}),
        # Optional keys the manager leaves out stay out of the row.
        (_REQUIRED_MEMORY, {**_REQUIRED_MEMORY, "iterations": 1, "allocations_per_iteration": 5.0}),
        # Nothing measured gives no block rather than one of zeros.
        (None, None),
    ],
    ids=["all-keys", "required-keys", "none"],
)
def test_memory_manager_is_driven_and_stamped_onto_rows(metrics, block):
    """A memory manager is started and stopped once; its metrics, with `iterations` and
    `allocations_per_iteration`, become the row's `memory` block."""
    _register_noop(iterations=1)
    mgr = FakeMemoryManager(metrics)
    rep = Capture()
    mew.run(reporter=rep, memory_manager=mgr)

    assert mgr.calls == ["start", "stop"]
    # The pass's iterations come from Google Benchmark, and the per-iteration
    # rate is derived from them.
    assert rep.runs[0]["memory"] == block


def test_profiler_manager_is_driven_and_an_empty_summary_is_stamped():
    """An empty summary is a summary too; only None leaves the block null. (A full summary's
    trip through Google Benchmark is the JSON-types test below.)"""
    _register_noop(iterations=1)
    mgr = FakeProfilerManager({})
    rep = Capture()
    mew.run(reporter=rep, profiler_manager=mgr)

    assert mgr.calls == ["start", "stop"]
    assert rep.runs[0]["cpu_profile"] == {}


def test_profiler_manager_result_keeps_its_json_types():
    """The summary crosses Google Benchmark as JSON text, so an int stays an int
    at any depth."""
    result = {"sample_count": 3, "flag": True, "missing": None, "top": [{"line": 7, "x": 0.5}]}
    _register_noop(iterations=1)
    rep = Capture()
    mew.run(reporter=rep, profiler_manager=FakeProfilerManager(result))

    cpu = rep.runs[0]["cpu_profile"]
    assert cpu == result
    assert type(cpu["sample_count"]) is type(cpu["top"][0]["line"]) is int
    assert cpu["flag"] is True


@pytest.mark.parametrize(
    "manager",
    [FakeProfilerManager(None), _BareProfiler()],
    ids=["returns-none", "required-hooks-only"],
)
def test_profiler_manager_without_a_result_leaves_row_unannotated(manager):
    """A profiler manager without a result, or without `get_result()`, leaves `cpu_profile` null."""

    @mew.benchmark(iterations=2)
    def bench_paused(state):
        for _ in state:
            with state.pause():  # pause() and resume() are optional hooks too
                pass

    rep = Capture()
    mew.run(reporter=rep, profiler_manager=manager)
    assert rep.runs[0]["cpu_profile"] is None


def test_optional_manager_hooks_do_nothing_by_default(tmp_path):
    """A manager with only the required hooks runs, reports nothing and writes nothing."""
    _register_noop(iterations=1)
    rep = Capture()
    mew.run(reporter=rep, profiler_manager=_BareProfiler(), memory_manager=_BareMemory())
    assert rep.runs[0]["cpu_profile"] is None and rep.runs[0]["memory"] is None
    for manager in (_BareProfiler(), _BareMemory()):
        manager.write_outputs(tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("base", "provided", "missing"),
    [
        (mew.MemoryManager, "start", "stop"),
        (mew.MemoryManager, "stop", "start"),
        (mew.ProfilerManager, "after_setup_start", "before_teardown_stop"),
        (mew.ProfilerManager, "before_teardown_stop", "after_setup_start"),
    ],
)
def test_managers_require_both_hooks(base, provided, missing):
    incomplete = type("Incomplete", (base,), {provided: lambda self: None})
    with pytest.raises(TypeError, match=missing):
        incomplete()


@pytest.mark.parametrize("reuse_scope", [False, True])
def test_nested_pauses_toggle_the_profiler_only_at_the_outer_scope(reuse_scope):
    """A fresh inner scope does nothing; re-entering the outer one raises (see
    test_runner) without touching the profiler."""
    mgr = FakeProfilerManager()

    @mew.benchmark(iterations=2)
    def bench_nested(state):
        for _ in state:
            outer = state.pause()
            with outer:
                inner = outer if reuse_scope else state.pause()
                with contextlib.suppress(RuntimeError), inner:
                    pass
                mgr.calls.append("inner done")

    mew.run(reporter=Capture(), profiler_manager=mgr)
    # The timed run's pauses never reach the manager.
    # It would suspend nothing there, and worker threads would race on its state.
    timed, profiled = ["inner done"] * 2, ["pause", "inner done", "resume"] * 2
    assert mgr.calls == [*timed, "start", *profiled, "stop"]


def test_a_pause_held_over_the_loop_end_is_resumed_before_the_profiler_stops():
    """mew resumes a pause an `ExitStack` holds open past the loop's end before the
    profiler's teardown hook, so `pause()` and `resume()` still come in pairs."""
    mgr = FakeProfilerManager()

    @mew.benchmark(iterations=2)
    def bench_held(state):
        with contextlib.ExitStack() as stack:
            for _ in state:
                stack.enter_context(state.pause())

    mew.run(reporter=Capture(), profiler_manager=mgr)
    # The second scope is nested in the first, so only one pause reaches the manager.
    assert mgr.calls == ["start", "pause", "resume", "stop"]


def test_managers_do_not_leak_into_a_later_run():
    """Memory and profiler managers given to one `mew.run()` are not used by the next."""
    _register_noop(iterations=1)
    mem, prof = FakeMemoryManager(), FakeProfilerManager()
    mew.run(reporter=Capture(), memory_manager=mem, profiler_manager=prof)
    rep = Capture()
    mew.run(reporter=rep)

    # GB's manager registration is process-global, so the run must unregister both.
    assert mem.calls == prof.calls == ["start", "stop"]
    assert rep.runs[0]["memory"] is rep.runs[0]["cpu_profile"] is None


def test_memory_manager_stop_exception_propagates_out_of_run():
    """An exception from the memory manager's `stop()` propagates out of `mew.run()`."""

    class Exploding(FakeMemoryManager):
        def stop(self):
            raise RuntimeError("capture unreadable")

    _register_noop(iterations=1)
    with pytest.raises(RuntimeError, match="capture unreadable"):
        mew.run(reporter=Capture(), memory_manager=Exploding())


@pytest.mark.parametrize(
    ("kind", "result", "message"),
    [
        ("memory", {"peak_bytes": 1024}, "memory manager stop(): missing total_allocations"),
        (
            "memory",
            {**_REQUIRED_MEMORY, "peak_bytes": None},
            "memory manager stop(): missing peak_bytes",
        ),
        (
            "memory",
            {**_REQUIRED_MEMORY, "peak_bytes": math.nan},
            "memory manager stop(): peak_bytes: out of range: nan",
        ),
        (
            "memory",
            {**_REQUIRED_MEMORY, "peak_bytes": 1e19},
            "memory manager stop(): peak_bytes: out of range: 1e+19",
        ),
        # Optional keys too.
        (
            "memory",
            {**_REQUIRED_MEMORY, "total_bytes": "2048"},
            "memory manager stop(): total_bytes: expected a number, got str",
        ),
        ("memory", [("peak_bytes", 1)], "memory manager stop(): expected a dict or None, got list"),
        # json.dumps rejects it, at any depth.
        ("profiler", {"top": [object()]}, "profiler manager get_result(): not JSON serializable"),
        (
            "profiler",
            [("sample_count", 1)],
            "profiler manager get_result(): expected a dict or None, got list",
        ),
    ],
)
def test_malformed_manager_result_propagates_out_of_run(kind, result, message):
    """A wrong-shaped manager result fails the run, naming the hook and the problem, instead
    of being dropped silently."""
    _register_noop(iterations=1)
    fake = FakeMemoryManager if kind == "memory" else FakeProfilerManager
    kwargs: dict[str, Any] = {f"{kind}_manager": fake(result)}
    with pytest.raises(TypeError) as info:
        mew.run(reporter=Capture(), **kwargs)
    assert str(info.value) == message


def test_memory_manager_floats_round_up_and_ints_stay_exact():
    """A float, such as a sampler's estimate, rounds up; an int is kept as is."""
    _register_noop(iterations=1)
    rep = Capture()
    result = {
        "peak_bytes": 1024.2,
        "total_allocations": 2**62 + 1,
        "total_bytes": 4096.0,
        "net_heap_growth": -1.5,
    }
    mew.run(reporter=rep, memory_manager=FakeMemoryManager(result))
    memory = rep.runs[0]["memory"]
    assert {key: memory[key] for key in result} == {
        "peak_bytes": 1025,
        "total_allocations": 2**62 + 1,
        "total_bytes": 4096,
        "net_heap_growth": -1,
    }


def test_memory_manager_optional_figure_set_to_none_is_omitted():
    """None stands for a figure the manager didn't measure, as leaving it out does."""
    _register_noop(iterations=1)
    rep = Capture()
    result = {**_REQUIRED_MEMORY, "total_bytes": None, "net_heap_growth": 512}
    mew.run(reporter=rep, memory_manager=FakeMemoryManager(result))
    memory = rep.runs[0]["memory"]
    assert "total_bytes" not in memory
    assert memory["net_heap_growth"] == 512


def test_unserializable_profiler_result_chains_the_json_error():
    """The TypeError keeps json's own error as its cause, with the traceback to it."""
    _register_noop(iterations=1)
    with pytest.raises(TypeError, match="not JSON serializable") as info:
        mew.run(reporter=Capture(), profiler_manager=FakeProfilerManager({"top": {1j}}))
    assert isinstance(info.value.__cause__, TypeError)
    assert "not JSON serializable" in str(info.value.__cause__)


@pytest.mark.parametrize(("iterations", "expected"), [(50, 16), (4, 4)])
def test_memory_pass_runs_at_most_16_iterations(iterations, expected):
    """As in Google Benchmark, the memory pass runs 16 iterations, or fewer if the benchmark
    runs fewer."""
    _register_noop(iterations=iterations)
    rep = Capture()
    mew.run(reporter=rep, memory_manager=FakeMemoryManager())
    assert rep.runs[0]["memory"]["iterations"] == expected


def test_memory_pass_counts_batch_overshoot():
    """The memory pass counts whole batches: 16 iterations in batches of 10 count as 20."""

    @mew.benchmark(iterations=20)
    def bench_batch(state):
        for _ in state.batches(10):
            pass

    rep = Capture()
    mew.run(
        reporter=rep,
        memory_manager=FakeMemoryManager({"peak_bytes": 0, "total_allocations": 20}),
    )
    mem = rep.runs[0]["memory"]
    assert (mem["iterations"], mem["allocations_per_iteration"]) == (20, 1.0)


@pytest.mark.skipif(
    mew._machine._gil_enabled(),
    reason="threaded mode requires a free-threaded interpreter",
)
def test_manager_passes_run_a_single_thread():
    """As in Google Benchmark, the memory and profiler passes run thread 0 alone,
    and `state.threads` says so: a barrier sized by it must not wait for absent
    workers."""
    import threading

    seen: list[tuple[int, int]] = []
    # One barrier per reported thread count, as a body sized by it would build.
    barriers = {n: threading.Barrier(n) for n in (1, 2)}

    @mew.benchmark(threads=2, iterations=10)
    def bench_x(state):
        seen.append((state.thread_index, state.threads))
        barriers[state.threads].wait(timeout=10)
        for _ in state:
            pass

    prof, rep = FakeProfilerManager(), Capture()
    mew.run(
        reporter=rep,
        memory_manager=FakeMemoryManager({"peak_bytes": 0, "total_allocations": 10}),
        profiler_manager=prof,
    )
    # In the timed run both threads see 2, and in each pass thread 0 alone sees 1.
    assert sorted(seen[:2]) == [(0, 2), (1, 2)]
    assert seen[2:] == [(0, 1), (0, 1)]
    assert prof.calls == ["start", "stop"]
    mem = rep.runs[0]["memory"]
    assert (mem["iterations"], mem["allocations_per_iteration"]) == (10, 1.0)


@pytest.mark.parametrize("kind", ["memory", "profiler"])
def test_interrupted_pass_still_stops_the_manager(kind):
    """A `KeyboardInterrupt` in a memory or profiler pass still calls the manager's stop hook."""
    calls = 0

    @mew.benchmark(iterations=4)
    def bench_interrupted(state):
        nonlocal calls
        calls += 1
        for _ in state:
            if calls == 2:  # the manager pass, after the timed run
                raise KeyboardInterrupt

    manager = FakeMemoryManager() if kind == "memory" else FakeProfilerManager()
    kwargs: dict[str, Any] = {f"{kind}_manager": manager}
    with pytest.raises(KeyboardInterrupt):
        mew.run(reporter=Capture(), **kwargs)
    assert manager.calls == ["start", "stop"]


@pytest.mark.parametrize("loop", ["state", "batches"])
def test_a_second_loop_ends_at_once_and_stops_the_managers_once(loop):
    """Iterating `state` after its loop has finished yields nothing, and stops neither the
    timer nor the memory and profiler managers again."""
    second: list[object] = []

    @mew.benchmark(iterations=4)
    def bench_twice(state):
        for _ in state:
            pass
        second.extend(state if loop == "state" else state.batches(2))

    mem, prof = FakeMemoryManager(), FakeProfilerManager()
    rep = Capture()
    mew.run(reporter=rep, memory_manager=mem, profiler_manager=prof)
    assert second == []
    (row,) = rep.runs
    assert (row["skip"], row["iterations"]) == (None, 4)
    assert mem.calls == prof.calls == ["start", "stop"]


def test_failed_timed_runs_skip_the_manager_passes():
    """A benchmark whose timed run raises gets no memory or profiler pass, and null blocks."""

    @mew.benchmark(iterations=4)
    def bench_raises(state):
        for _ in state:
            raise ValueError("boom")

    _register_noop(iterations=4)
    mem, prof, rep = FakeMemoryManager(), FakeProfilerManager(), Capture()
    mew.run(reporter=rep, memory_manager=mem, profiler_manager=prof)

    # Only bench_noop gets memory and profiler passes.
    assert mem.calls == prof.calls == ["start", "stop"]
    raises, ok = rep.runs
    assert raises["memory"] is raises["cpu_profile"] is None
    assert ok["memory"] is not None and ok["cpu_profile"] is not None


needs_tachyon = pytest.mark.skipif(
    sys.version_info < (3, 15), reason="Tachyon ships with Python 3.15+"
)

# A skip mark, so pytest skips before the test body imports pyinstrument.
_SAMPLERS = [
    pytest.param(
        "pyinstrument",
        marks=pytest.mark.skipif(
            not mew._machine._gil_enabled(),
            reason="pyinstrument's native sampler enables the GIL",
        ),
    ),
    pytest.param("tachyon", marks=needs_tachyon),
]


def _sampled_manager(sampler: str) -> Any:
    """``sampler``'s manager; pyinstrument's samples finer than its default."""
    from mew import cpu as _cpu

    if sampler == "tachyon":
        return _cpu.TachyonManager()
    pytest.importorskip("pyinstrument")
    return _cpu.PyinstrumentManager(interval=1e-5)


def test_memray_captures_the_loop_and_roots_its_flame_graph_at_the_body(tmp_path):
    """Setup allocations stay out of the figures. The flame graph puts back the
    body frame memray drops from a loop-scoped capture, which body-level
    allocations otherwise lack entirely."""
    pytest.importorskip("memray")
    from mew import memory as _memory

    setup_bytes = 50_000_000

    def nested_alloc_helper() -> bytearray:
        return bytearray(600_000)  # allocated one frame below the body

    @mew.benchmark
    def bench_rooted(state):
        fixture = bytearray(setup_bytes)  # setup, outside the capture window
        for _ in state:
            nested = nested_alloc_helper()
            inline = bytearray(400_000)  # allocated directly in the body frame
            del inline, nested
        del fixture

    rep = Capture()
    manager = _memory.MemrayManager()
    mew.run(min_time="20x", reporter=rep, memory_manager=manager)
    manager.write_outputs(tmp_path)

    mem = rep.runs[0]["memory"]
    assert mem["peak_bytes"] < setup_bytes / 10
    assert "total_bytes" not in mem  # read from the capture's metadata alone
    # Named and rooted after the user's benchmark, not a mew internal.
    html = (tmp_path / "0-bench_rooted.html").read_text()
    # The full name is escaped, as a nested function's qualname holds `<locals>`.
    from html import escape

    assert escape(rep.runs[0]["name"]) in html
    # A multi-frame stack renders through memray's real reporter, which pins the
    # attributes `_RootedRecord` must duck-type from `AllocationRecord`.
    assert "nested_alloc_helper" in html


def test_flamegraphs_are_one_file_per_benchmark(tmp_path):
    """Each case gets one report, numbered in run order, however many repetitions it ran; its
    Stats dialog and the index name the case, which the file name can't hold on every
    platform."""
    pytest.importorskip("memray")
    from mew import memory as _memory

    @mew.parametrize([{"n": 1_000}, {"n": 100_000}])
    def bench_buf(state, n):
        for _ in state:
            buf = bytearray(n)
            del buf

    manager = _memory.MemrayManager()
    mew.run(min_time="2x", repetitions=2, reporter=Capture(), memory_manager=manager)
    # Only each case's first repetition keeps its capture file.
    assert len(list(manager._dir.glob("*.bin"))) == 2
    manager.write_outputs(tmp_path)
    files = ["0-bench_buf.html", "1-bench_buf.html", "index.html"]
    assert sorted(p.name for p in tmp_path.iterdir()) == files
    first = (tmp_path / "0-bench_buf.html").read_text()
    assert "bench_buf[n=1000]" in first
    assert "bench_buf[n=100000]" in (tmp_path / "1-bench_buf.html").read_text()
    # The index links every report by the case's full name, in run order.
    index = (tmp_path / "index.html").read_text()
    assert index.index('href="0-bench_buf.html"') < index.index('href="1-bench_buf.html"')
    # Names are escaped, as a nested function's qualname holds `<locals>`.
    assert "&lt;locals&gt;.bench_buf[n=100000]</a>" in index
    # With each case's peak memory, which holds its buffer, and its allocations.
    assert len(re.findall(r"</a></td><td>[\d.]+ [KM]?B</td><td>[\d,]+</td>", index)) == 2


def test_memray_write_outputs_warns_when_nothing_was_captured(tmp_path, capsys):
    """`write_outputs()` writes nothing and warns on stderr when memray captured nothing."""
    pytest.importorskip("memray")
    from mew import memory as _memory

    out = tmp_path / "flames"
    _memory.MemrayManager().write_outputs(out)
    assert not out.exists()
    assert "mew: warning: no memory captures, no flame graphs" in capsys.readouterr().err


@pytest.mark.parametrize("sampler", _SAMPLERS)
def test_sampler_write_outputs_warns_when_nothing_was_sampled(
    tmp_path, capsys, sampler, monkeypatch
):
    """`write_outputs()` writes no report and warns on stderr when the sampler collected nothing."""
    _sampling_nothing(sampler, monkeypatch).write_outputs(tmp_path)
    assert not (tmp_path / "index.html").exists()
    assert "mew: warning: no CPU samples, no HTML report" in capsys.readouterr().err


def _sampling_nothing(sampler: str, monkeypatch) -> Any:
    from mew import cpu as _cpu

    if sampler == "tachyon":
        monkeypatch.setattr(_cpu, "_unwinder", lambda pid: SimpleNamespace(get_stack_trace=list))
        return _cpu.TachyonManager()
    pytest.importorskip("pyinstrument")
    return _cpu.PyinstrumentManager(interval=60)  # its first sample is a minute away


@pytest.mark.parametrize("sampler", _SAMPLERS)
def test_sampler_reports_a_pass_without_samples(sampler, monkeypatch):
    """A pass too short to sample keeps its row's cpu_profile, with zero samples
    and no hottest function."""
    mgr = _sampling_nothing(sampler, monkeypatch)
    assert mgr.get_result() is None  # before the first pass

    _register_noop(iterations=2)
    rep = Capture()
    mew.run(reporter=rep, profiler_manager=mgr)
    cpu = rep.runs[0]["cpu_profile"]
    assert type(cpu.pop("wall_time")) is float
    assert cpu == {
        "profiler": sampler,
        "sample_count": 0,
        "top_function": None,
    }


@pytest.mark.parametrize("sampler", _SAMPLERS)
def test_pass_that_skips_before_its_loop_has_no_profile(sampler, monkeypatch):
    """Not the profile of the benchmark before it, which the sampler last made."""
    _register_noop(iterations=2)
    calls = 0

    @mew.benchmark(iterations=2)
    def bench_skips_when_profiled(state):
        nonlocal calls
        calls += 1
        if calls > 1:  # the profiling pass, after the timed run
            state.skip_with_message("not when profiled")
            return
        for _ in state:
            pass

    rep = Capture()
    mew.run(reporter=rep, profiler_manager=_sampling_nothing(sampler, monkeypatch))
    assert [row["cpu_profile"] is not None for row in rep.runs] == [True, False]


@pytest.mark.skipif(
    mew._machine._gil_enabled(), reason="needs a free-threaded build with the GIL disabled"
)
def test_pyinstrument_is_rejected_before_import_on_free_threaded():
    """Importing pyinstrument would enable the GIL, which the `_require_gil_disabled`
    hooks in conftest.py turn into a failure."""
    from mew.cpu import PyinstrumentManager

    with pytest.raises(RuntimeError, match="pyinstrument: not supported on free-threaded builds"):
        PyinstrumentManager()


@pytest.mark.parametrize(
    ("module", "create"),
    [
        pytest.param(
            "cpu",
            lambda mod: mod.PyinstrumentManager(),
            marks=pytest.mark.skipif(
                not mew._machine._gil_enabled(), reason="pyinstrument is rejected before the lookup"
            ),
        ),
        ("memory", lambda mod: mod.MemrayManager()),
    ],
)
def test_missing_profiler_package_raises_import_error(monkeypatch, module, create):
    """An exception with the install hint rather than an exit, so a caller such
    as the CLI picks the exit code."""
    mod = importlib.import_module(f"mew.{module}")
    monkeypatch.setattr(mod, "find_spec", lambda name: None)
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(ImportError, match=r"needs .*\nhint: uv add 'mew-bench\["):
        create(mod)


def test_missing_memray_on_windows_names_the_platform(monkeypatch):
    """memray doesn't run on Windows, where the `memory` extra installs nothing, so the hint
    doesn't suggest it."""
    from mew import memory as _memory

    monkeypatch.setattr(_memory, "find_spec", lambda name: None)
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(ImportError, match=r"doesn't run on Windows\nhint: profile memory on"):
        _memory.MemrayManager()


class _PyinstrumentFrame:
    """The attributes `_hottest_frame` reads from a pyinstrument frame."""

    is_synthetic = False
    line_no = 1

    def __init__(self, function, file_path, self_time, children=()):
        self.function = function
        self.file_path = file_path
        self.total_self_time = self_time
        self.children = list(children)


def test_hottest_frame_excludes_pyinstrument_internals(tmp_path):
    """`_hottest_frame` skips pyinstrument's own frames, and is `None` when only those remain."""
    from mew.cpu import _hottest_frame

    Frame = _PyinstrumentFrame
    user = Frame("work", str(tmp_path / "project" / "bench.py"), 0.1)
    sampler = Frame(
        "_start_sampling",
        str(tmp_path / "venv" / "pyinstrument" / "stack_sampler.py"),
        1.0,
        [user],
    )

    assert _hottest_frame(cast("Any", sampler)) == {
        "function": "work",
        "file": "bench.py",
        "line": None,
        "self_time": 0.1,
    }
    # Nothing but pyinstrument's own frames, so there is no hottest frame to name.
    assert _hottest_frame(cast("Any", Frame("_start_sampling", sampler.file_path, 1.0))) is None


def test_hottest_frame_sums_self_time_per_function(tmp_path):
    """pyinstrument records a frame per call, so a helper called from two places wins with
    its summed self time over a body whose single frame holds more."""
    from mew.cpu import _hottest_frame

    file = str(tmp_path / "bench.py")
    calls = [_PyinstrumentFrame("helper", file, 0.2), _PyinstrumentFrame("helper", file, 0.2)]
    body = _PyinstrumentFrame("bench_x", file, 0.3, calls)
    top = _hottest_frame(cast("Any", body))
    assert top is not None
    assert (top["function"], top["self_time"]) == ("helper", pytest.approx(0.4))


@pytest.mark.parametrize("interval", [0, float("nan"), float("inf"), True, "fast"])
@pytest.mark.parametrize("factory", ["PyinstrumentManager", "TachyonManager", "manager"])
def test_cpu_profiling_rejects_a_bad_interval(factory, interval):
    """Checked before the sampler is needed, so on every interpreter. `interval = true` in
    TOML is not one second."""
    from mew import cpu as _cpu

    with pytest.raises(ValueError, match="interval must be a positive finite number"):
        getattr(_cpu, factory)(interval=interval)


@needs_tachyon
def test_tachyon_raises_when_it_cannot_read_the_process(monkeypatch):
    """`TachyonManager` raises `RuntimeError`, chained to the `OSError`, when it cannot read the
    process."""
    from mew import cpu as _cpu

    def unreadable(pid):
        raise OSError("operation not permitted")

    monkeypatch.setattr(_cpu, "_unwinder", unreadable)
    with pytest.raises(RuntimeError, match="cannot sample this process") as info:
        _cpu.TachyonManager()
    assert isinstance(info.value.__cause__, OSError)


@needs_tachyon
@pytest.mark.usefixtures("live_tachyon")
def test_tachyon_skips_paused_regions():
    """Tachyon takes no samples inside `state.pause()`, so paused work is never the hottest."""
    from mew.cpu import TachyonManager

    def paused_work() -> int:
        total = 0
        for i in range(60_000):
            total += i
        return total

    @mew.benchmark
    def bench_paused(state):
        for _ in state:
            with state.pause():
                paused_work()  # 3x the work of sample_work, but never sampled
            sample_work()

    rep = Capture()
    mew.run(min_time=SAMPLE_TIME, reporter=rep, profiler_manager=TachyonManager())
    assert rep.runs[0]["cpu_profile"]["top_function"]["function"] == "sample_work"


@needs_tachyon
@pytest.mark.usefixtures("live_tachyon")
def test_tachyon_flame_graph_has_a_root_per_benchmark(tmp_path):
    """Stacks are cut at the body, so none of mew's own call chain above it shows."""
    from mew import cpu as _cpu

    @mew.benchmark
    def bench_first(state):
        for _ in state:
            sample_work()

    @mew.benchmark
    def bench_second(state):
        for _ in state:
            sample_work()

    mgr = _cpu.TachyonManager()
    mew.run(min_time=SAMPLE_TIME, reporter=Capture(), profiler_manager=mgr)
    mgr.write_outputs(tmp_path)
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "bench_first" in html and "bench_second" in html
    assert "runner.py" not in html


@pytest.mark.parametrize("sampler", _SAMPLERS)
def test_samplers_summarize_the_hot_frame_in_one_shape(sampler, request):
    """Each CI interpreter runs this, so a key or type that only one sampler or
    CPython minor writes fails it: archives mixing them keep one schema."""
    from mew import cpu as _cpu

    if sampler == "tachyon":
        request.getfixturevalue("live_tachyon")
    mgr = _sampled_manager(sampler)

    @mew.benchmark
    def bench_hot(state):
        for _ in state:
            sample_work()

    rep = Capture()
    switch_interval = sys.getswitchinterval()
    mew.run(min_time=SAMPLE_TIME, reporter=rep, profiler_manager=mgr)

    cpu = rep.runs[0]["cpu_profile"]
    top = cpu["top_function"]
    assert top is not None, "sampler collected nothing; raise the iteration count"
    assert cpu.keys() == _cpu.CpuProfile.__required_keys__
    assert top.keys() == _cpu.TopFunction.__required_keys__
    assert type(cpu["sample_count"]) is int and cpu["sample_count"] > 0
    assert type(cpu["wall_time"]) is type(top["self_time"]) is float
    assert cpu["profiler"] == sampler
    assert top["function"]
    assert 0 < top["self_time"] <= cpu["wall_time"]
    if sampler == "pyinstrument":
        # pyinstrument's line is the def line, so the summary leaves it out.
        assert top["line"] is None
    else:
        assert top["line"] is None or top["line"] > 0
        # GIL builds lower the switch interval for the pass only.
        assert sys.getswitchinterval() == switch_interval


def test_body_frame_finds_the_benchmark_when_the_loop_is_in_a_helper():
    """Profilers name and cut at the benchmark body, also when a helper runs the loop and
    when mew's family wrapper calls the body."""
    import sys

    from mew._api import _body_frame

    class Probe(mew.MemoryManager):
        def __init__(self):
            self.seen = []

        def start(self):
            body, state = _body_frame(sys._getframe(1))
            assert state is not None
            self.seen.append((body.f_code.co_name, state.name.rsplit(".", 1)[-1]))

        def stop(self):
            return None

    def _loop(state):
        for _ in state:
            pass

    @mew.benchmark(min_time="1x")
    def bench_direct(state):
        for _ in state:
            pass

    @mew.benchmark(min_time="1x")
    def bench_helper(state):
        _loop(state)

    @mew.parametrize([{"n": 1}], min_time="1x")
    def bench_family(state, n):
        _loop(state)

    class Wrapped(Probe):
        """A subclass whose start() wraps its parent's: one more frame below the loop."""

        def start(self):
            super().start()

    for probe in (Probe(), Wrapped()):
        mew.run(reporter=Capture(), memory_manager=probe)
        assert probe.seen == [
            ("bench_direct", "bench_direct"),
            ("bench_helper", "bench_helper"),
            ("bench_family", "bench_family[n=1]"),
        ]


def test_memray_captures_go_with_the_manager_quietly():
    """The capture directory is removed when the manager is collected, without the
    ResourceWarning an implicitly cleaned TemporaryDirectory raises."""
    pytest.importorskip("memray")
    import gc
    import warnings

    from mew import memory as _memory

    @mew.benchmark(min_time="1x")
    def bench_alloc(state):
        for _ in state:
            bytearray(1_000)

    manager = _memory.MemrayManager()
    mew.run(reporter=Capture(), memory_manager=manager)
    captures = manager._dir
    assert any(captures.iterdir())
    # Recorded rather than raised, as a warning from a finalizer would only be printed.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        del manager
        gc.collect()
    assert not captures.exists()
    assert [w.message for w in caught if issubclass(w.category, ResourceWarning)] == []


def test_memray_counts_python_objects(tmp_path):
    """Python's allocator is traced on every build: without it, a body building thousands of
    small objects showed only the arenas pymalloc newly requested, a ~35x lower peak."""
    pytest.importorskip("memray")
    from mew import memory as _memory

    @mew.benchmark(min_time="1x")
    def bench_rows(state):
        for _ in state:
            rows = [{"id": i, "name": f"row-{i}"} for i in range(5_000)]
            del rows

    rep = Capture()
    mew.run(reporter=rep, memory_manager=_memory.MemrayManager())
    memory = rep.runs[0]["memory"]
    # 5,000 dicts and strings are well over 500 KiB, but untraced the peak was ~40 KiB.
    assert memory["peak_bytes"] > 500 * 1024
    assert memory["allocations_per_iteration"] > 5_000


@pytest.mark.parametrize("kind", ["memory", "profiler"])
@pytest.mark.parametrize("raises", [True, False])
def test_failed_pass_keeps_measured_times(kind, raises):
    calls = 0

    @mew.benchmark(iterations=4, use_manual_time=True)
    def bench_failed_pass(state):
        nonlocal calls
        calls += 1
        for _ in state:
            if calls == 2:
                if raises:
                    raise ValueError("unavailable")
                state.skip_with_error("unavailable")
                return
            state.set_iteration_time(0.001)

    cap = Capture()
    profiler = FakeProfilerManager()
    memory = FakeMemoryManager() if kind == "memory" else None
    mew.run(reporter=cap, memory_manager=memory, profiler_manager=profiler)
    (row,) = cap.runs
    assert row["skip"]["reason"] == "error"
    assert row["skip"]["message"].startswith(f"{kind} pass: ")
    assert row["skip"]["message"].endswith("unavailable")
    assert row["real_time"] == pytest.approx(1e6)
    assert row["iterations"] == 4
    assert row["memory"] is row["cpu_profile"] is None
    assert calls == 2


def test_hottest_function_combines_lines_before_picking_a_location():
    from mew.cpu import _hottest_function

    lines = {("pkg/a.py", "work", 7): 2.0, ("pkg/a.py", "work", 9): 3.0, ("b.py", "work", 4): 4.0}
    assert _hottest_function(lines, 18.0) == {
        "function": "work",
        "file": "a.py",
        "line": 9,
        "self_time": 10.0,
    }
    assert _hottest_function({("~", "<GC>", 0): 1.0}, 2.0) == {
        "function": "<GC>",
        "file": None,
        "line": None,
        "self_time": 2.0,
    }
    assert _hottest_function({}, 1.0) is None
