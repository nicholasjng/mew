"""Timeouts end the process. Bound every test independently of mew's watchdog."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap

import pytest

from mew._machine import _gil_enabled


def _run(root, source, *args):
    (root / "bench_a.py").write_text("import mew, time\n" + textwrap.dedent(source))
    return subprocess.run(
        [sys.executable, "-m", "mew", "run", "bench_a.py", *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=15,
    )


@pytest.mark.parametrize("args", [(), ("--no-capture",), ("--dry-run",)])
def test_timeout_names_the_case(tmp_path, args):
    res = _run(
        tmp_path,
        """
        @mew.parametrize([{"n": 2}])
        def bench_spin(state, n):
            for _ in state:
                while True:
                    pass
        """,
        "--timeout",
        "50ms",
        *args,
    )
    assert res.returncode == 5, res.stderr
    assert res.stderr.strip() == "mew: error: bench_a.py::bench_spin[n=2]: timed out after 0.05s"


@pytest.mark.parametrize("limit", ["0", "-1", "nan", "inf", "1e50", "2x", "bad"])
def test_invalid_timeout_precedes_discovery(tmp_path, limit):
    res = _run(tmp_path, "raise AssertionError", "--timeout", limit)
    assert res.returncode == 2
    assert "--timeout:" in res.stderr
    assert "AssertionError" not in res.stderr


def test_timeout_preserves_flushed_rows(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[tool.mew]\ntimeout = "100ms"\n')
    res = _run(
        tmp_path,
        """
        @mew.benchmark(iterations=1)
        def bench_first(state):
            for _ in state:
                pass

        @mew.benchmark(iterations=1)
        def bench_paused(state):
            for _ in state:
                with state.pause():
                    time.sleep(30)
        """,
        "-o",
        "out.jsonl",
    )
    assert res.returncode == 5, res.stderr
    assert "bench_paused" in res.stderr
    assert json.loads((tmp_path / "out.jsonl").read_text())["name"].endswith("bench_first")


def test_timeout_resets_on_each_repetition(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[tool.mew]\ntimeout = "1ms"\n')
    res = _run(
        tmp_path,
        """
        @mew.benchmark(iterations=1, repetitions=4)
        def bench_short(state):
            time.sleep(.08)
            for _ in state:
                pass
        """,
        "--timeout",
        ".25",
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sleep")
def test_native_call_holding_gil(tmp_path):
    res = _run(
        tmp_path,
        """
        import ctypes
        sleep = ctypes.PyDLL(None).sleep

        @mew.benchmark
        def bench_native(state):
            sleep(30)
        """,
        "--timeout",
        ".05",
    )
    assert res.returncode == 5, res.stderr
    assert "bench_native" in res.stderr


@pytest.mark.skipif(_gil_enabled(), reason="requires free-threaded Python")
def test_one_stuck_worker(tmp_path):
    res = _run(
        tmp_path,
        """
        @mew.benchmark(threads=2)
        def bench_workers(state):
            if state.thread_index:
                time.sleep(30)
            for _ in state:
                pass
        """,
        "--timeout",
        ".1",
    )
    assert res.returncode == 5, res.stderr
    assert "bench_workers" in res.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="nonblocking POSIX pipe")
def test_blocked_stderr_does_not_prevent_exit(tmp_path):
    read, write = os.pipe()
    try:
        os.set_blocking(write, False)
        try:
            while True:
                os.write(write, b"x" * 4096)
        except BlockingIOError:
            pass
        os.set_blocking(write, True)
        (tmp_path / "bench_a.py").write_text(
            "import mew, time\n@mew.benchmark\ndef bench_stuck(state): time.sleep(30)\n"
        )
        res = subprocess.run(
            [sys.executable, "-m", "mew", "run", "bench_a.py", "--timeout=.05"],
            cwd=tmp_path,
            stderr=write,
            timeout=15,
        )
        assert res.returncode == 5
    finally:
        os.close(write)
        os.close(read)


@pytest.mark.parametrize("slot", ["cpu", "memory"])
def test_timeout_covers_auxiliary_pass(tmp_path, slot):
    (tmp_path / "manager.py").write_text(
        "import mew\nclass Manager(mew.MemoryManager, mew.ProfilerManager):\n"
        "    def start(self): pass\n    def stop(self): pass\n"
        "    def after_setup_start(self): pass\n    def before_teardown_stop(self): pass\n"
    )
    res = _run(
        tmp_path,
        """
        calls = 0

        @mew.benchmark(iterations=1)
        def bench_profile(state):
            global calls
            calls += 1
            for _ in state:
                if calls == 2:
                    time.sleep(30)
        """,
        "--timeout=.1",
        f"--{slot}-profiler",
        "manager.py:Manager",
    )
    assert res.returncode == 5, res.stderr
    assert "bench_profile" in res.stderr


def test_cli_timeout_does_not_leak_into_python_runs(tmp_path):
    (tmp_path / "bench_a.py").write_text(
        "import mew\n@mew.benchmark(iterations=1)\ndef bench_error(state): raise ValueError\n"
    )
    script = """
        import mew, time
        from mew.cli import main
        for _ in range(2):
            try:
                main(["run", "--timeout=.2", "bench_a.py"])
            except SystemExit as e:
                assert e.code == 4
            else:
                raise AssertionError("missing benchmark failure")

        @mew.benchmark(iterations=1)
        def bench_ok(state):
            time.sleep(.3)
            for _ in state:
                pass

        assert mew.run() == 1
    """
    res = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("args", [("--min-warmup-time", "1ms"), ("--timeout=1e-10",)])
def test_setup_overrun(tmp_path, args):
    res = _run(
        tmp_path,
        """
        @mew.benchmark
        def bench_setup(state):
            time.sleep(.15)
            for _ in state:
                pass
        """,
        "--timeout=.05",
        *args,
    )
    assert res.returncode == 5, res.stderr
    assert "bench_setup" in res.stderr
