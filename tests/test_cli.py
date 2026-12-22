"""CLI behavior, driven in-process via `mew.cli.main` for speed.

The end-to-end test at the bottom uses a real subprocess: only a fresh
interpreter proves the entry point and real file descriptors.
"""

from __future__ import annotations

import gzip
import inspect
import io
import json
import os
import shutil
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path

import pytest
from _helpers import (
    SAMPLE_TIME,
    counter_row,
    python_env,
    row as _row,
    run_python,
    sample_work,
    write_json as _write_json,
    write_jsonl as _write_jsonl,
    write_pair as _write_pair,
)

import mew

FIXTURE = """
    import mew

    @mew.benchmark(tags=("io",))
    def bench_one(state):
        for _ in state:
            pass

    @mew.parametrize([{"n": 1}, {"n": 2}], tags=("cpu",))
    def bench_two(state, n):
        for _ in state:
            pass

    @mew.benchmark
    def bench_untagged(state):
        for _ in state:
            pass
"""


@pytest.fixture
def benchdir(tmp_path: Path) -> Path:
    d = tmp_path / "benchmarks"
    d.mkdir()
    (d / "bench_fixture.py").write_text(textwrap.dedent(FIXTURE))
    return d


@dataclass
class _Result:
    """Mirrors the `subprocess.CompletedProcess` fields the tests read."""

    returncode: int
    stdout: str
    stderr: str


@pytest.fixture
def invoke_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """Invoke `mew.cli.main` in-process; returns a subprocess-shaped result."""
    from mew.cli import main

    # Output assertions expect plain text, unless a test opts into color.
    # They also expect a fixed width rather than that of pytest's terminal.
    for var in ("FORCE_COLOR", "NO_COLOR", "PYTHON_COLORS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("COLUMNS", "200")

    def invoke(*args: str, cwd: Path, stdin: str | None = None) -> _Result:
        monkeypatch.chdir(cwd)
        if stdin is not None:
            monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        try:
            code = main(list(args))
        except SystemExit as e:
            if e.code is None or isinstance(e.code, int):
                code = e.code or 0
            else:
                # For SystemExit("message"), the interpreter prints the message to stderr and exits
                # 1.
                print(e.code, file=sys.stderr)
                code = 1
        captured = capsys.readouterr()
        return _Result(code or 0, captured.out, captured.err)

    return invoke


@pytest.fixture
def mew_cli(project, invoke_cli):
    """Use a fresh project unless the test exercises root discovery itself."""
    return invoke_cli


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        # A parametrized family lists its cases, as `mew run` runs them.
        ((), ["bench_one", "bench_two[n=1]", "bench_two[n=2]", "bench_untagged"]),
        (("-k", "bench_(one|untagged)"), ["bench_one", "bench_untagged"]),
        (("-k", "n=2"), ["bench_two[n=2]"]),  # a case-only match narrows the family
        # A displayed name needs -F, as a regex reads its brackets as a class.
        (("-k", "bench_two[n=2]", "-F"), ["bench_two[n=2]"]),
        (("-k", "bench_two[n=2]"), []),
        # Tags are ORed and the untagged benchmark matches none, while -k narrows them.
        (("-t", "io", "-t", "cpu"), ["bench_one", "bench_two[n=1]", "bench_two[n=2]"]),
        (("-k", "bench_(one|two)", "-t", "cpu"), ["bench_two[n=1]", "bench_two[n=2]"]),
    ],
)
def test_list_selects_and_expands(mew_cli, benchdir, tmp_path, args, expected):
    """`mew list` selects with `-k`, `-F` and `-t`, lists a family's cases, and exits 1 when
    nothing matches."""
    res = mew_cli("list", str(benchdir), *args, cwd=tmp_path)
    assert res.returncode == (0 if expected else 1), res.stderr
    assert [line.rsplit("::", 1)[-1] for line in res.stdout.splitlines()] == expected


def test_python_m_mew_runs_the_cli(project):
    """`python -m mew` is the `mew` command: the same output, and its exit code."""
    (project / "bench_x.py").write_text(
        "import mew\n\n@mew.benchmark\ndef bench_x(state):\n    for _ in state:\n        pass\n"
    )

    res = run_python("-m", "mew", "list", "bench_x.py", cwd=project)
    assert (res.returncode, res.stdout) == (0, "bench_x.py::bench_x\n"), res.stderr
    res = run_python("-m", "mew", "rnu", cwd=project)
    assert res.returncode == 2
    assert "mew: error: invalid command: 'rnu'" in res.stderr


def test_invalid_filter_fails_before_any_import(mew_cli, tmp_path):
    """An invalid `-k` regex exits 2 with an error before any bench file is imported."""
    (tmp_path / "bench_x.py").write_text("print('imported')\n")
    res = mew_cli("list", "-k", "bench(", "bench_x.py", cwd=tmp_path)
    assert res.returncode == 2
    assert res.stderr.startswith("mew: error: invalid benchmark filter pattern 'bench('")
    assert "imported" not in res.stdout


def test_run_summary_only_leaves_the_repetitions_to_files(mew_cli, benchdir, tmp_path):
    """`--summary-only` prints only aggregates to the console; file sinks keep every repetition."""
    out = tmp_path / "rows.jsonl"
    res = mew_cli(
        "run",
        str(benchdir),
        "--min-time",
        "1x",
        "--repetitions",
        "2",
        "--summary-only",
        "-o",
        str(out),
        cwd=tmp_path,
    )
    assert res.returncode == 0, res.stderr
    # The console sums up the four benchmarks, and the file keeps each repetition.
    assert "Iters" not in res.stdout
    assert "Median of repetitions" in res.stdout
    assert len(out.read_text(encoding="utf-8").splitlines()) == 4 * 2


@pytest.mark.parametrize("args", [("-h",), ("run", "-h")])
def test_help_is_plain_terminal_text(mew_cli, tmp_path, monkeypatch, args):
    """`-h` output contains no ANSI escapes, even with `PYTHON_COLORS=1`."""
    # On 3.14+, argparse would color redirected help under PYTHON_COLORS itself.
    monkeypatch.setenv("PYTHON_COLORS", "1")
    res = mew_cli(*args, cwd=tmp_path)
    assert res.returncode == 0
    assert "usage: mew" in res.stdout
    assert "\x1b[" not in res.stdout


def test_help_honors_force_color(mew_cli, tmp_path, monkeypatch):
    """`FORCE_COLOR` colors `-h` output with mew's own flag styling."""
    # FORCE_COLOR colors even redirected output, as in the reporters and tables.
    from mew._console import sgr

    monkeypatch.setenv("FORCE_COLOR", "1")
    res = mew_cli("run", "-h", cwd=tmp_path)
    assert res.returncode == 0
    # mew's styling, not the theme argparse colors help with on 3.14+.
    assert sgr("--min-time", "cyan") in res.stdout
    assert sgr("(rich | json | jsonl)", "yellow") in res.stdout


def test_list_selects_symlinked_bench_file_in_benchpath(mew_cli, tmp_path):
    """`mew list` selects a symlinked bench file in the benchpath whose target lies outside it."""
    # The link is imported through the benchpath, so it must be selected there
    # even though its target lives outside.
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "impl.py").write_text(textwrap.dedent(FIXTURE))
    bench = tmp_path / "benchmarks"
    bench.mkdir()
    try:
        (bench / "bench_link.py").symlink_to(shared / "impl.py")
    except OSError:
        pytest.skip("symlinks are not available")
    res = mew_cli("list", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "bench_one" in res.stdout


def test_list_works_from_subdirectory(mew_cli, benchdir, tmp_path):
    """`mew list` in a subdirectory finds benchmarks relative to the project root."""
    # Config benchpaths anchor at the project root (pyproject.toml), not cwd.
    (tmp_path / "pyproject.toml").write_text("[tool.mew]\n")
    sub = tmp_path / "src" / "pkg"
    sub.mkdir(parents=True)
    res = mew_cli("list", cwd=sub)
    assert res.returncode == 0, res.stderr
    assert "bench_one" in res.stdout


def test_list_without_the_default_benchpath_finds_nothing(mew_cli, tmp_path):
    """Without a `benchmarks/` directory, `mew list` reports no benchmarks found and exits 1."""
    # A fresh project without benchmarks/ is "nothing found", not a usage error.
    res = mew_cli("list", cwd=tmp_path)
    assert res.returncode == 1
    assert "no benchmarks found" in res.stderr


def test_bench_file_that_fails_to_import_exits_2(mew_cli, tmp_path):
    """A bench file that raises on import exits 2 with its traceback and a `cannot import` line."""
    # Its traceback says what is wrong, and the exit code is 2, not "nothing matched".
    (tmp_path / "bench_bad.py").write_text(
        "import mew\n\n@mew.benchmark(repetitions=0)\ndef bench_x(state):\n    pass\n"
    )
    res = mew_cli("run", "bench_bad.py", cwd=tmp_path)
    assert res.returncode == 2
    assert "ValueError: repetitions must be >= 1, got 0" in res.stderr
    last = res.stderr.splitlines()[-1]
    assert last.startswith("mew: error: cannot import ") and last.endswith("bench_bad.py")


def test_strict_run_of_threaded_benchmarks_on_a_gil_build_exits_2(mew_cli, tmp_path, monkeypatch):
    """`mew run --strict` exits 2 for threaded benchmarks when the GIL is enabled."""
    monkeypatch.setattr("mew._options._gil_enabled", lambda: True)
    (tmp_path / "bench_t.py").write_text(
        "import mew\n\n@mew.benchmark(threads=2)\ndef bench_t(state):\n    for _ in state:\n"
        "        pass\n"
    )
    res = mew_cli("run", "--strict", "bench_t.py", cwd=tmp_path)
    assert res.returncode == 2
    assert res.stderr.startswith("mew: error: 1 threaded benchmark needs")


def test_dry_run_runs_each_benchmark_once_and_exits_4_if_one_fails(mew_cli, tmp_path):
    """`mew run --dry-run` runs one iteration whatever the decorator asks for, and exits 4
    naming the benchmarks that raised or skipped with an error, not those that skipped."""
    (tmp_path / "bench_d.py").write_text(
        textwrap.dedent("""
            import mew

            @mew.benchmark(min_time=10.0, repetitions=3)
            def bench_slow(state):
                for _ in state:
                    pass

            @mew.benchmark
            def bench_raises(state):
                for _ in state:
                    raise ValueError("broken")

            @mew.benchmark
            def bench_skips(state):
                state.skip_with_message("no GPU")
        """)
    )
    res = mew_cli("run", "--dry-run", "--format", "jsonl", "bench_d.py", cwd=tmp_path)
    assert res.returncode == 4
    assert res.stderr.splitlines()[-1] == "mew: error: 1 benchmark failed: bench_d.py::bench_raises"
    rows = {r["name"].split("::")[1]: r for r in map(json.loads, res.stdout.splitlines())}
    assert rows.keys() == {"bench_slow", "bench_raises", "bench_skips"}
    assert rows["bench_slow"]["iterations"] == 1
    assert rows["bench_slow"]["repetitions"] == 1

    res = mew_cli("run", "-n", "-k", "slow|skips", "bench_d.py", cwd=tmp_path)
    assert res.returncode == 0


def test_run_exits_4_when_a_benchmark_fails(mew_cli, tmp_path):
    """A failed benchmark, named once for all its repetitions, sets the exit code only after
    the rest have run and the results are saved. A deliberate skip doesn't."""
    (tmp_path / "bench_f.py").write_text(
        textwrap.dedent("""\
            import mew

            @mew.benchmark
            def bench_raises(state):
                raise ValueError("broken")

            @mew.benchmark
            def bench_errors(state):
                state.skip_with_error("broken")

            @mew.benchmark
            def bench_skips(state):
                state.skip_with_message("no GPU")

            @mew.benchmark
            def bench_ok(state):
                for _ in state:
                    pass
        """)
    )
    args = ("run", "--min-time", "1x", "-r", "2", "bench_f.py")
    res = mew_cli(*args, "-o", "out.json", cwd=tmp_path)
    assert res.returncode == 4
    assert res.stderr.splitlines()[-1] == (
        "mew: error: 2 benchmarks failed: bench_f.py::bench_raises, bench_f.py::bench_errors"
    )
    rows = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["benchmarks"]
    assert [r["name"] for r in rows if r["skip"] is None] == ["bench_f.py::bench_ok"] * 2

    assert mew_cli(*args, "-k", "ok|skips", cwd=tmp_path).returncode == 0


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("list", "nonexistent_dir"), "no such file or directory: "),
        (("run", "-o", "results.txt"), "results.txt: not a .json, .jsonl or .jsonl.gz file"),
        (("run", "-o", "missing/results.json"), "no such file or directory: "),
        # Neither stdout nor a single-document JSON file can be appended to,
        # even next to a JSONL file.
        (("run", "--append"), "--append needs a .jsonl"),
        (("run", "--append", "-o", "out.jsonl", "-o", "out.json"), "--append needs a .jsonl"),
        (("run", "-o", "a.json", "-o", "./a.json"), "duplicate output file: ./a.json"),
        (("run", "-o", "-"), "-o -: results always go to standard output\nhint: --format json"),
        (("run", "--dry-run", "-o", "out.json"), "--dry-run cannot be used with -o"),
        # A value outside a fixed set, as git words it, with the closest one if any.
        (("rnu",), "mew: error: invalid command: 'rnu'\nhint: did you mean 'run'?\n"),
        (("run", "--format", "jsn"), "--format: invalid value 'jsn'\nhint: did you mean 'json'?"),
        # `--flag:` names the flag in argparse's error line.
        # The usage line above it lists every flag.
        (
            ("run", "--min-time", "0x"),
            "--min-time: expected a positive duration or Nx iterations, got '0x'",
        ),
        (("run", "--min-warmup-time", "-1"), "--min-warmup-time: expected a duration, got '-1'"),
        (("run", "--min-time", f"{2**63}x"), "--min-time: iteration count out of range"),
        (("run", "-r", str(2**31)), "--repetitions: must be <= 2147483647"),
        (("run", "--repetitions", "0"), "--repetitions: expected a positive integer"),
        # Checked before reading the result files, which don't exist here.
        # The `=` keeps argparse from taking `-1%` for an option.
        (("compare", "a.json", "b.json", "--gate=5"), "expected <n>%, got '5'"),
        (("compare", "a.json", "b.json", "--gate=-1%"), "got '-1%'"),
        (("compare", "a.json", "b.json", "--gate=nan%"), "got 'nan%'"),
        # What the library raises, as one line rather than a traceback.
        (("compare", "a.json"), "mew: error: expected at least two result files"),
        (("compare", "a.json", "b.json"), "mew: error: no such file or directory: a.json"),
        (("log", "a.json"), "mew: error: no such file or directory: a.json"),
        # Prefixes of long options are not expanded, so a new option can't break them.
        (("run", "--rep", "3"), "unrecognized arguments: --rep"),
        # Checked before the run, not after it.
        (
            ("run", "--cpu-profiler", "sample", "--profile-dir", "benchmarks/bench_fixture.py"),
            # The OS's separators, as the user's shell shows paths.
            f"mew: error: not a directory: {Path('benchmarks/bench_fixture.py')}",
        ),
    ],
)
def test_usage_errors_exit_2(mew_cli, benchdir, args, message):
    """Invalid arguments to `list`, `run`, `compare` and `log` exit 2 with a message."""
    # 2, not the "nothing matched" code 1.
    # Run from the project root, so the sink checks after discovery are reached too.
    res = mew_cli(*args, cwd=benchdir.parent)
    assert res.returncode == 2
    assert message in res.stderr


@pytest.mark.parametrize(
    ("config", "args", "message"),
    [
        # The message names the file.
        ("[tool.mew]\nbenchpaths = 42\n", ("list",), "pyproject.toml: [tool.mew] benchpaths"),
        ('[tool.mew]\nsetup = "nope.py"\n', ("run",), "setup: no such file or directory"),
        # Read before the result files, which don't exist here.
        (
            '[[tool.mew.regressions.allow]]\npattern = "b"\nthreshold = inf\n',
            ("compare", "a.json", "b.json", "--gate=5%"),
            "missing 'reason'",
        ),
    ],
)
def test_config_errors_exit_2(mew_cli, tmp_path, config, args, message):
    """An invalid `[tool.mew]` configuration exits 2 with a message on stderr."""
    (tmp_path / "pyproject.toml").write_text(config)
    res = mew_cli(*args, cwd=tmp_path)
    assert res.returncode == 2
    assert message in res.stderr


def test_run_promoted_gb_flags_accepted(mew_cli, benchdir, tmp_path):
    """`run`'s promoted Google Benchmark flags reach GB as valid flags and take effect."""
    # The options become GB flags, and a bad one would make benchmark::Initialize exit before any
    # run.
    out = tmp_path / "results.json"
    res = mew_cli(
        "run",
        str(benchdir),
        "--min-time",
        "1x",
        "--min-warmup-time",
        "0",
        "--repetitions",
        "2",
        "--random-interleaving",
        "-o",
        str(out),
        cwd=tmp_path,
    )
    assert res.returncode == 0, res.stderr
    # 4 benchmarks x 2 repetitions, of one iteration each.
    assert [b["iterations"] for b in json.loads(out.read_text(encoding="utf-8"))["benchmarks"]] == [
        1
    ] * 8


def test_run_stdin_selects_one_case_literally(mew_cli, benchdir):
    """A `name[label]` line from `mew list` on `mew run -` runs exactly that case."""
    # Matched literally, without -F or escaped brackets, so exactly that one case runs.
    listing = mew_cli("list", ".", "-k", "n=2", cwd=benchdir)
    res = mew_cli(
        "run", "-", "--min-time", "1x", "--format", "json", stdin=listing.stdout, cwd=benchdir
    )
    assert res.returncode == 0, res.stderr
    (row,) = json.loads(res.stdout)["benchmarks"]
    assert row["name"] == "benchmarks/bench_fixture.py::bench_two[n=2]"


def test_run_stdin_empty_runs_nothing(mew_cli, benchdir):
    """`mew run -` with empty input selects nothing and exits 1 instead of using benchpaths."""
    # Empty stdin selects nothing and doesn't fall back to benchpaths.
    res = mew_cli("run", "-", "--min-time", "1x", stdin="", cwd=benchdir)
    assert res.returncode == 1
    assert "no benchmarks found" in res.stderr


def test_run_format_jsonl_streams_every_row_to_stdout_and_files(mew_cli, benchdir, tmp_path):
    """`--format jsonl` writes one row per stdout line, the same rows as a gzipped JSONL file."""
    # Every stdout line is a row (no console banner), so it pipes into `jq`.
    out = tmp_path / "results.jsonl.gz"
    res = mew_cli(
        "run",
        str(benchdir),
        "--min-time",
        "1x",
        "--format",
        "jsonl",
        "-o",
        str(out),
        cwd=tmp_path,
    )
    assert res.returncode == 0, res.stderr
    names = [json.loads(line)["name"] for line in res.stdout.splitlines()]
    with gzip.open(out, "rt") as fh:
        assert [json.loads(line)["name"] for line in fh] == names
    assert len(names) == 4


def test_run_prints_the_table_beside_an_output_file(mew_cli, benchdir, tmp_path):
    """A `-o` file adds to standard output, which still gets the table, as in Google Benchmark."""
    out = tmp_path / "r.json"
    res = mew_cli("run", str(benchdir), "--min-time", "1x", "-o", str(out), cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "bench_fixture.py::bench_one" in res.stdout
    assert len(json.loads(out.read_text(encoding="utf-8"))["benchmarks"]) == 4


@pytest.mark.parametrize(("flag", "captured"), [(None, True), ("--no-capture", False)])
@pytest.mark.usefixtures("project")
def test_capture_flag(monkeypatch, capfd: pytest.CaptureFixture[str], tmp_path, flag, captured):
    """Benchmark output is captured and printed after the run by default; `--no-capture` shows
    it live."""
    # `main()` directly, as the uncaptured body writes to the real fd 2, which only capfd sees.
    # `mew_cli` uses capsys, which can't share a test with capfd.
    from mew.cli import main

    (tmp_path / "bench_noisy.py").write_text(
        textwrap.dedent(
            """
            import os

            import mew

            @mew.benchmark(iterations=1)
            def noisy(state):
                os.write(2, b"from the benchmark\\n")
                for _ in state:
                    pass
            """
        )
    )
    monkeypatch.chdir(tmp_path)
    assert main(["run", "bench_noisy.py", *([flag] if flag else [])]) == 0
    err = capfd.readouterr().err
    assert ("output from benchmarks:" in err) == captured
    assert "from the benchmark" in err


# Each body holds only what its profiler measures.
# A buffer next to `spin` would compete with it for CPU self time on a loaded machine.
_SAMPLED = (
    "import mew\n\n"
    + inspect.getsource(sample_work)
    + """
@mew.benchmark
def bench_hot(state):
    for _ in state:
        sample_work()
"""
)

_ALLOCATING = """
    import mew

    @mew.benchmark
    def bench_hot(state):
        for _ in state:
            buf = bytearray(1 << 20)
            del buf
"""


def test_run_profile_memray_renders_the_run_and_annotates_rows(mew_cli, tmp_path):
    """`--memory-profiler memray --profile-dir` writes a memray report per benchmark to
    `<dir>/memory`, and the rows and console table show peak memory."""
    pytest.importorskip("memray")
    from mew._console import fmt_bytes

    (tmp_path / "bench_profiled.py").write_text(textwrap.dedent(_ALLOCATING))
    reports, out = tmp_path / "flames", tmp_path / "rows.json"
    res = mew_cli(
        "run",
        "bench_profiled.py",
        "--min-time",
        "20x",
        "--memory-profiler",
        "memray",
        "--profile-dir",
        str(reports),
        "-o",
        str(out),
        cwd=tmp_path,
    )
    assert res.returncode == 0, res.stderr
    # Numbered in run order and named after the function, with the benchmark in the header.
    assert "bench_profiled.py::bench_hot" in (reports / "memory" / "0-bench_hot.html").read_text(
        encoding="utf-8"
    )
    assert not (reports / "cpu").exists()
    # The row carries the profile, and the console table shows it.
    (row,) = json.loads(out.read_text(encoding="utf-8"))["benchmarks"]
    assert row["memory"]["peak_bytes"] >= 1 << 20  # the loop's 1 MiB buffer
    assert fmt_bytes(row["memory"]["peak_bytes"]) in res.stdout


@pytest.mark.skipif(
    sys.version_info < (3, 15) and not mew._machine._gil_enabled(),
    reason="pyinstrument's native sampler enables the GIL",
)
@pytest.mark.usefixtures("live_tachyon")
def test_run_sample_renders_the_run_and_annotates_rows(mew_cli, tmp_path):
    """A preset from `[tool.mew.profilers]` samples the run: `--profile-dir` gets its report in
    `<dir>/cpu`, the rows and console table the hottest function, and the context the
    preset that ran."""
    pytest.importorskip("profiling.sampling" if sys.version_info >= (3, 15) else "pyinstrument")

    (tmp_path / "bench_profiled.py").write_text(textwrap.dedent(_SAMPLED))
    sampler = "TachyonManager" if sys.version_info >= (3, 15) else "PyinstrumentManager"
    (tmp_path / "pyproject.toml").write_text(
        f'[tool.mew.profilers.fine]\nclass = "mew.cpu:{sampler}"\ninterval = 1e-5\n'
    )
    reports, out = tmp_path / "profiles", tmp_path / "rows.json"
    res = mew_cli(
        "run",
        "bench_profiled.py",
        "--min-time",
        SAMPLE_TIME,
        "--cpu-profiler",
        "fine",
        "--profile-dir",
        str(reports),
        "-o",
        str(out),
        cwd=tmp_path,
    )
    assert res.returncode == 0, res.stderr
    assert "bench_hot" in (reports / "cpu" / "index.html").read_text(encoding="utf-8")
    # The row carries the profile, and the console table shows it.
    (row,) = json.loads(out.read_text(encoding="utf-8"))["benchmarks"]
    top = row["cpu_profile"]["top_function"]
    assert f"{top['function']} ({top['file']}" in res.stdout
    assert row["context"]["profilers"] == {
        "cpu": {"preset": "fine", "class": f"mew.cpu:{sampler}", "options": {"interval": 1e-5}}
    }


def test_run_profile_dir_needs_a_profiler(mew_cli, benchdir, tmp_path):
    """`--profile-dir` alone exits 2 before running anything: no manager would write to it."""
    res = mew_cli("run", str(benchdir), "--profile-dir", str(tmp_path / "out"), cwd=tmp_path)
    assert res.returncode == 2
    assert "--profile-dir needs --cpu-profiler or --memory-profiler" in res.stderr
    assert not (tmp_path / "out").exists()


_USER_MEMORY_MANAGER = """
from mew import MemoryManager

class Fixed(MemoryManager):
    def __init__(self, peak, *, tag):
        self.peak, self.tag, self.passes = peak, tag, 0

    def start(self):
        pass

    def stop(self):
        self.passes += 1
        return {"peak_bytes": self.peak, "total_allocations": 1}

    def write_outputs(self, directory):
        directory.mkdir(parents=True)
        (directory / "passes.txt").write_text(f"{self.tag}:{self.passes}")
"""


def test_run_profiles_with_a_user_preset(mew_cli, benchdir, tmp_path):
    """A project's preset fills the rows' memory block, the context records it, and
    `--profile-dir` gets the files of the manager that ran."""
    (tmp_path / "profilers.py").write_text(_USER_MEMORY_MANAGER)
    (tmp_path / "pyproject.toml").write_text(
        '[tool.mew.profilers.fixed]\nclass = "profilers.py:Fixed"\npeak = 42\ntag = "hi"\n'
    )
    out, profiles = tmp_path / "rows.json", tmp_path / "profiles"
    res = mew_cli(
        "run", str(benchdir), "-k", "bench_one", "--min-time", "2x", "--memory-profiler", "fixed",
        "--profile-dir", str(profiles), "-o", str(out), cwd=tmp_path,
    )  # fmt: skip
    assert res.returncode == 0, res.stderr
    (row,) = json.loads(out.read_text(encoding="utf-8"))["benchmarks"]
    assert row["memory"]["peak_bytes"] == 42
    record = {
        "preset": "fixed",
        "class": "profilers.py:Fixed",
        "options": {"peak": 42, "tag": "hi"},
    }
    assert row["context"]["profilers"] == {"memory": record}
    assert (profiles / "memory" / "passes.txt").read_text(encoding="utf-8") == "hi:1"


def test_run_profile_dir_skips_a_manager_without_write_outputs(mew_cli, benchdir, tmp_path):
    """Without its own `write_outputs()`, `--profile-dir` writes nothing for a manager."""
    (tmp_path / "prof.py").write_text(
        "import mew\n\n"
        "class Prof(mew.ProfilerManager):\n"
        "    def after_setup_start(self): ...\n"
        "    def before_teardown_stop(self): ...\n"
    )
    profiles = tmp_path / "profiles"
    res = mew_cli(
        "run", str(benchdir), "-k", "bench_one", "--min-time", "2x", "--cpu-profiler",
        "prof.py:Prof",
        "--profile-dir", str(profiles), cwd=tmp_path,
    )  # fmt: skip
    assert res.returncode == 0, res.stderr
    assert not (profiles / "cpu").exists()


def test_run_exits_2_on_a_missing_option(mew_cli, benchdir, tmp_path):
    """A constructor's TypeError, here a required option the preset leaves out, is a usage error."""
    (tmp_path / "profilers.py").write_text(_USER_MEMORY_MANAGER)
    res = mew_cli("run", str(benchdir), "--memory-profiler", "profilers.py:Fixed", cwd=tmp_path)
    assert res.returncode == 2
    assert "mew: error: profilers.py:Fixed: " in res.stderr
    assert "Traceback" not in res.stderr


@pytest.mark.skipif(sys.version_info >= (3, 15), reason="Tachyon runs here")
def test_run_rejects_tachyon_before_python_3_15(mew_cli, benchdir, tmp_path):
    """Tachyon exits 2 on Python versions before 3.15."""
    res = mew_cli("run", str(benchdir), "--cpu-profiler", "mew.cpu:TachyonManager", cwd=tmp_path)
    assert res.returncode == 2
    assert "mew: error: Tachyon needs Python 3.15" in res.stderr


@pytest.mark.parametrize(
    ("flag", "preset", "factory", "error"),
    [
        ("--cpu-profiler", "sample", "mew.cpu.manager", RuntimeError),  # can't run here
        ("--cpu-profiler", "sample", "mew.cpu.manager", ImportError),  # its package is missing
        ("--cpu-profiler", "sample", "mew.cpu.manager", ValueError),  # a bad setting for it
        ("--memory-profiler", "memray", "mew.memory.MemrayManager", ImportError),
    ],
)
def test_run_unusable_profiler_exits_2(
    mew_cli, benchdir, tmp_path, monkeypatch, flag, preset, factory, error
):
    """A sampler or memory profiler that fails to set up exits 2 with its error before any run."""

    # An environment error, not the "nothing matched" code 1, and before any run.
    def unusable(*args, **kwargs):
        raise error("unusable here")

    monkeypatch.setattr(factory, unusable)
    res = mew_cli("run", str(benchdir), flag, preset, cwd=tmp_path)
    assert (res.returncode, res.stdout, res.stderr) == (2, "", "mew: error: unusable here\n")


@pytest.mark.skipif(sys.version_info < (3, 15), reason="pyinstrument is the default here")
@pytest.mark.skipif(
    not mew._machine._gil_enabled(),
    reason="pyinstrument's native sampler enables the GIL",
)
def test_run_samples_with_pyinstrument_on_python_3_15(mew_cli, tmp_path):
    """One sampler across a suite's interpreter range: pyinstrument on 3.15 too."""
    pytest.importorskip("pyinstrument")
    (tmp_path / "bench_profiled.py").write_text(textwrap.dedent(_SAMPLED))
    out = tmp_path / "rows.json"
    res = mew_cli(
        "run",
        "bench_profiled.py",
        "--min-time",
        "1x",  # a row gets a profile, sampled or not
        "--cpu-profiler",
        "mew.cpu:PyinstrumentManager",
        "-o",
        str(out),
        cwd=tmp_path,
    )
    assert res.returncode == 0, res.stderr
    (row,) = json.loads(out.read_text(encoding="utf-8"))["benchmarks"]
    assert row["cpu_profile"]["profiler"] == "pyinstrument"


@pytest.mark.parametrize(
    ("flags", "code"),
    [
        # Without --gate there is no verdict, and no gate.
        ((), 0),
        # 3, apart from 1 (nothing to compare) and 2 (usage errors).
        (("--gate=5%",), 3),
        # A bare --gate gates at the default threshold.
        (("--gate",), 3),
    ],
)
def test_compare_gate_exits_3_on_a_regression(mew_cli, tmp_path, flags, code):
    """A regression exits 3 with `--gate`, which gates at the default threshold without a
    percent, and prints its verdicts to stderr."""
    # +20% is well over both the 5% threshold and the 5% default.
    other, base = _write_pair(tmp_path, other=[_row("b", 120.0)], base=[_row("b", 100.0)])
    res = mew_cli("compare", str(base), str(other), *flags, cwd=tmp_path)
    assert res.returncode == code, res.stderr
    assert ("❌" in res.stderr) is bool(flags)


@pytest.mark.parametrize(("flags", "code"), [(("--gate",), 3), (("--gate", "30%"), 0)])
def test_gate_before_files(mew_cli, tmp_path, flags, code):
    other, base = _write_pair(tmp_path, other=[_row("b", 120.0)], base=[_row("b", 100.0)])
    res = mew_cli("compare", *flags, str(base), str(other), cwd=tmp_path)
    assert res.returncode == code, res.stderr


def test_compare_format_markdown_prints_the_verdicts_to_stdout(mew_cli, tmp_path):
    """`--format markdown` prints a Markdown table, and the gate's verdicts join it on stdout."""
    other, base = _write_pair(tmp_path, other=[_row("b", 120.0)], base=[_row("b", 100.0)])
    res = mew_cli("compare", str(base), str(other), "--format", "markdown", "--gate", cwd=tmp_path)
    assert res.returncode == 3, res.stderr
    assert "| `b` | 100.00 ns | 120.00 ns | +20.00% | ×0.833 |" in res.stdout
    assert "- ❌ `b` +20.00%" in res.stdout
    assert "❌" not in res.stderr


def test_compare_gate_threshold_wins_over_the_configured_default(mew_cli, tmp_path):
    """`--gate=<n>%` overrides `default-threshold` from `[tool.mew.regressions]`."""
    # +20% is within the file's 50% default but over the flag's 5%.
    other, base = _write_pair(tmp_path, other=[_row("b", 120.0)], base=[_row("b", 100.0)])
    (tmp_path / "pyproject.toml").write_text("[tool.mew.regressions]\ndefault-threshold = 50.0\n")
    args = ("compare", str(base), str(other))
    assert mew_cli(*args, "--gate", cwd=tmp_path).returncode == 0
    res = mew_cli(*args, "--gate=5%", cwd=tmp_path)
    assert res.returncode == 3, res.stderr


@pytest.mark.parametrize(
    ("pyproject", "code", "message"),
    [
        # Without a rule there is no direction, which is a usage error.
        ("", 2, "no direction to gate on"),
        ('[[tool.mew.counters]]\npattern = "*_misses"\nhigher-is-better = false\n', 3, "❌"),
    ],
)
def test_compare_gates_on_a_counter_in_its_configured_direction(
    mew_cli, tmp_path, pyproject, code, message
):
    """A `[[tool.mew.counters]]` rule gives a counter its direction; without one, gating fails."""
    other, base = _write_pair(
        tmp_path,
        other=[counter_row("b", "tlb_misses", 120.0)],
        base=[counter_row("b", "tlb_misses", 100.0)],
    )
    (tmp_path / "pyproject.toml").write_text(pyproject)
    args = ("-m", "counters.tlb_misses", "--gate")
    res = mew_cli("compare", str(base), str(other), *args, cwd=tmp_path)
    assert res.returncode == code, res.stderr
    assert message in res.stderr


@pytest.mark.parametrize(
    ("args", "shown", "hidden"),
    [
        ((), "+0.00%", "+900.00%"),  # the median of 1, 1, 10 is 1
        (("-k", "bench_a"), "bench_a", "bench_b"),
    ],
)  # fmt: skip
def test_compare_options_reach_the_comparison(mew_cli, tmp_path, args, shown, hidden):
    """`mew compare` compares medians, and `-k` changes what it prints, not only what it
    accepts."""
    other, base = _write_pair(
        tmp_path,
        # bench_b moves +20%, so +0.00% can only be bench_a's median.
        other=[*(_row("x.py::bench_a", t) for t in (1.0, 1.0, 10.0)), _row("x.py::bench_b", 6.0)],
        base=[*(_row("x.py::bench_a", 1.0) for _ in range(3)), _row("x.py::bench_b", 5.0)],
    )
    res = mew_cli("compare", str(base), str(other), *args, cwd=tmp_path)
    output = res.stdout + res.stderr
    assert shown in output
    assert hidden not in output


def test_log_lists_runs_newest_first(mew_cli, tmp_path):
    """`mew log` lists a result file's runs with their names, newest first."""
    p = tmp_path / "r.json"
    _write_json(
        p,
        [
            _row("b", 1.0, date="2026-01-01T00:00:00", run_id="aaaaaaaa-1", run_name="before"),
            _row("b", 2.0, date="2026-02-01T00:00:00", run_id="bbbbbbbb-2", run_name="after"),
        ],
    )
    res = mew_cli("log", str(p), cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    assert lines[0].startswith("Id")
    assert lines[2].startswith("bbbbbbbb") and "after" in lines[2]
    assert lines[3].startswith("aaaaaaaa") and "before" in lines[3]


def _commits(tmp_path):
    """An archive of a run per commit, with `b` slower on the second."""
    p = tmp_path / "history.jsonl"
    _write_jsonl(
        p,
        [
            *(
                _row("x.py::b", v, date="2026-01-01T00:00:00", run_id="aaaaaaaa-1",
                     run_name="before", custom={"vcs": {"commit": "abc1"}, "engine": "duck"})
                for v in (100.0, 101.0)
            ),
            *(
                _row("x.py::b", v, date="2026-02-01T00:00:00", run_id="bbbbbbbb-2",
                     run_name="after", custom={"vcs": {"commit": "def2"}, "engine": "duck"})
                for v in (200.0, 201.0)
            ),
        ],
    )  # fmt: skip
    return p


@pytest.mark.parametrize("flag", ["-w", "--where"])
@pytest.mark.parametrize("command", ["log", "show"])
def test_where_narrows_log_and_show_to_matching_runs(mew_cli, tmp_path, command, flag):
    """`--where` keeps the rows whose value at a path matches a glob."""
    p = _commits(tmp_path)
    res = mew_cli(command, str(p), flag, "context.vcs.commit=def*", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert ("after" if command == "log" else "200.00 ns") in res.stdout
    assert ("before" if command == "log" else "100.00 ns") not in res.stdout


def test_where_selects_the_rows_compare_pools(mew_cli, tmp_path):
    """With `--where`, each file pools only its matching runs, without a skew warning."""
    p = _commits(tmp_path)
    base = tmp_path / "base.json"  # the condition applies to every file, the baseline too
    _write_json(base, [_row("x.py::b", v, run_name="after") for v in (100.0, 101.0)])
    args = ("compare", str(base), str(p), "--where", "run.name=after")
    res = mew_cli(*args, "--show-context", "engine", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "+99.50%" in res.stdout
    assert "engine" in res.stdout and "duck" in res.stdout
    assert "pooled runs differ" not in res.stderr


@pytest.mark.parametrize(
    ("value", "code", "message"),
    [
        ("run.name=nope", 1, "no rows match run.name=nope"),
        ("vcs.commit=abc1", 1, "hint: paths start at the row, such as context.vcs.commit"),
        ("run..name=x", 2, "empty key in path"),
        ("run.name", 2, "expected <path>=<value>"),
    ],
)
def test_where_without_matches_or_with_a_bad_path_fails(mew_cli, tmp_path, value, code, message):
    """No matching row exits 1, as `-k` matching nothing does. A malformed condition exits 2."""
    res = mew_cli("log", str(_commits(tmp_path)), "--where", value, cwd=tmp_path)
    assert res.returncode == code
    assert message in res.stderr


def test_where_given_twice_for_a_path_is_a_usage_error(mew_cli, tmp_path):
    """A second `--where` for a path exits 2, rather than replacing the first one unseen."""
    p = str(_commits(tmp_path))
    res = mew_cli("log", p, "--where", "run.name=a", "--where", "run.name=b", cwd=tmp_path)
    assert res.returncode == 2
    assert "--where: run.name given twice" in res.stderr


def test_log_ids_tell_runs_from_the_same_minute_apart(mew_cli, tmp_path):
    """UUIDv7s of runs from the same minute share 8 digits, so `mew log` shows enough to tell
    them apart, without ending on a hyphen."""
    p = tmp_path / "r.jsonl"
    ids = ["01a1bf92-b3c4-7000-8000-000000000001", "01a1bf92-b3d9-7000-8000-000000000002"]
    # 8 digits collide, and a 9th would end on the hyphen.
    _write_jsonl(
        p, [_row("b", 1.0, date=f"2026-01-01T00:00:0{i}", run_id=id_) for i, id_ in enumerate(ids)]
    )
    res = mew_cli("log", str(p), cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert {line.split()[0] for line in res.stdout.splitlines()[2:]} == {
        "01a1bf92-b3c",
        "01a1bf92-b3d",
    }


def _two_runs(path: Path) -> None:
    """`before` with `old`, then `after` with `new` (counted) and `broken` (skipped)."""
    before = {"date": "2026-01-01T00:00:00", "run_id": "a-1", "run_name": "before"}
    after = {"date": "2026-02-01T00:00:00", "run_id": "b-2", "run_name": "after"}
    hits = [{"name": "hits", "value": 42.0}]
    _write_json(
        path,
        [
            _row("old", 1.0, **before),
            _row("new", 2.0, counters=hits, **after),
            _row("broken", 0.0, skip={"reason": "skipped", "message": "no GPU"}, **after),
        ],
    )


def test_show_prints_the_newest_run_as_mew_run_printed_it(mew_cli, tmp_path):
    """`mew show` prints the newest run with its banner, and its rows, counters and skips like
    `mew run`; `-k` narrows the rows, as in `mew compare`, and `--where` prints every run it
    selects, oldest first."""
    _two_runs(tmp_path / "r.json")
    res = mew_cli("show", "r.json", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert res.stdout.startswith("mew · ")
    assert res.stdout.count("mew · ") == 1
    assert "old" not in res.stdout
    assert "hits=42" in res.stdout
    assert "no GPU" in res.stdout
    res = mew_cli("show", "r.json", "-k", "new", cwd=tmp_path)
    assert res.stdout.count("mew · ") == 1
    assert "old" not in res.stdout and "broken" not in res.stdout
    # The newest run with a match, which isn't the newest run.
    res = mew_cli("show", "r.json", "-k", "old", cwd=tmp_path)
    assert "old" in res.stdout and "new" not in res.stdout
    res = mew_cli("show", "r.json", "--where", "run.id=*", cwd=tmp_path)
    assert res.stdout.count("mew · ") == 2
    assert res.stdout.index("old") < res.stdout.index("new")


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        (("r.json", "-k", "nothing"), 1, "no benchmarks match 'nothing'"),
        (("missing.json",), 2, "no such file or directory: missing.json"),
    ],
)
def test_show_errors(mew_cli, tmp_path, args, code, message):
    """No match exits 1; a missing file is a usage error."""
    _two_runs(tmp_path / "r.json")
    res = mew_cli("show", *args, cwd=tmp_path)
    assert res.returncode == code
    assert message in res.stderr


def test_show_heads_each_of_several_files_with_its_name(mew_cli, tmp_path):
    """Several files print in order, each after its name; one the filter empties is left out."""
    _write_json(tmp_path / "a.json", [_row("alpha", 1.0)])
    _write_json(tmp_path / "b.json", [_row("beta", 2.0)])
    res = mew_cli("show", "a.json", "b.json", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    assert lines[0] == "a.json"
    assert lines[lines.index("b.json") - 1] == ""  # a blank line apart
    assert res.stdout.index("alpha") < res.stdout.index("b.json") < res.stdout.index("beta")
    res = mew_cli("show", "a.json", "b.json", "-k", "beta", cwd=tmp_path)
    assert res.stdout.splitlines()[0] == "b.json"
    assert "a.json" not in res.stdout


def test_show_summarizes_repetitions(mew_cli, tmp_path):
    """`--summary-only` leaves repetitions, and their counters, to the summary."""
    hits = [{"name": "hits", "value": 7.0}]
    reps = [
        _row("rep", t, repetitions=3, repetition=i, counters=hits)
        for i, t in enumerate((1.0, 2.0, 3.0))
    ]
    _write_json(tmp_path / "r.json", reps)
    res = mew_cli("show", "r.json", cwd=tmp_path)
    assert res.stdout.count("hits=7") == 3
    res = mew_cli("show", "r.json", "--summary-only", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "hits=7" not in res.stdout
    assert "Median of repetitions" in res.stdout


@pytest.mark.parametrize(
    ("shell", "marker"),
    [
        ("bash", "complete -o filenames -F _mew mew"),
        ("zsh", "compdef _mew mew"),
        ("fish", "complete -c mew"),
    ],
)
def test_completions_generate(mew_cli, shell, marker, tmp_path):
    """`mew completions` emits bash, zsh and fish scripts with subcommands, options and choices."""
    res = mew_cli("completions", shell, cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert marker in res.stdout
    # fish renders long opts as `-l pattern`, so match the stem.
    assert "pattern" in res.stdout
    assert "rich json jsonl" in res.stdout  # --format's choices
    # Help text appears as argparse renders it, with "%%" unescaped.
    assert "%%" not in res.stdout


def test_completions_zsh_repeatable_options_star_form(mew_cli, tmp_path):
    """zsh completions let `-t/--tag` repeat; other multi-flag options keep exclusion groups."""
    zsh = mew_cli("completions", "zsh", cwd=tmp_path).stdout
    # Repeatable -t/--tag gets a `*` prefix and braces outside the quotes.
    # An exclusion list would stop zsh from offering it a second time.
    assert "'*'{-t,--tag}'" in zsh
    assert "(-t --tag)" not in zsh
    # Non-repeatable multi-flag options keep the exclusion group.
    assert "'(-k --pattern)'{-k,--pattern}'" in zsh


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_completions_parse_in_their_shell(mew_cli, tmp_path, shell):
    """Each generated completion script parses without syntax errors in its own shell."""
    exe = _BASH if shell == "bash" else shutil.which(shell)
    if exe is None:
        pytest.skip(f"{shell} not installed")
    script = tmp_path / f"mew.{shell}"
    script.write_text(
        mew_cli("completions", shell, cwd=tmp_path).stdout, encoding="utf-8", newline="\n"
    )
    assert (
        subprocess.run([exe, "-n", script.name], cwd=tmp_path, timeout=15).returncode == 0
    )  # parse only


def test_setup_file_context_hook_applies_to_a_single_file_run(mew_cli, benchdir, tmp_path):
    """The setup file's `context()` gives every run its context, whichever benchmark files are
    selected. (The CLI's own `profilers` entry is checked with the user preset above.)"""
    (tmp_path / "pyproject.toml").write_text('[tool.mew]\nsetup = "benchmarks/conf.py"\n')
    (benchdir / "conf.py").write_text('def context():\n    return {"team": "perf"}\n')
    out = tmp_path / "one.json"
    res = mew_cli(
        "run", "benchmarks/bench_fixture.py", "--min-time=1x", "-o", str(out), cwd=tmp_path
    )
    assert res.returncode == 0, res.stderr
    assert json.loads(out.read_text(encoding="utf-8"))["benchmarks"][0]["context"]["team"] == "perf"


@pytest.mark.parametrize(
    ("hook", "message"),
    [
        ("def context():\n    raise RuntimeError('no VCS')\n", "context() in"),
        ("def context():\n    return ['team', 'perf']\n", "must return a dict with string keys"),
    ],
)
def test_a_failing_context_hook_exits_2_before_any_benchmark(
    mew_cli, benchdir, tmp_path, hook, message
):
    """A hook that raises, or returns anything but a dict, stops `mew run` before it runs."""
    (tmp_path / "pyproject.toml").write_text('[tool.mew]\nsetup = "benchmarks/conf.py"\n')
    (benchdir / "conf.py").write_text(hook)
    out = tmp_path / "out.json"
    res = mew_cli("run", "--min-time=1x", "-o", str(out), cwd=tmp_path)
    assert res.returncode == 2
    assert message in res.stderr
    assert not out.exists()


def test_context_option_adds_to_and_overrides_the_hook(mew_cli, benchdir, tmp_path):
    """`--context path=value` records strings over the hook's `context()`: a later repeat wins,
    a value may hold `=`, a dot nests into the hook's mappings, and a quoted key keeps its dot."""
    (tmp_path / "pyproject.toml").write_text('[tool.mew]\nsetup = "benchmarks/conf.py"\n')
    (benchdir / "conf.py").write_text(
        "def context():\n"
        '    return {"engine": "from the hook", "team": "perf", "jax": {"version": "0.4"}}\n'
    )
    out = tmp_path / "out.json"
    args = ["--context", "engine=alpha 1.5.3", "--context", "n=8", "--context", "n=16"]
    args += ["--context", "expr=a=b", "--context", "ci.job=42", "--context", "jax.backend=gpu"]
    args += ["--context", '"a.b"=literal']
    res = mew_cli("run", "-k", "bench_one", "--min-time=1x", *args, "-o", str(out), cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    context = json.loads(out.read_text(encoding="utf-8"))["benchmarks"][0]["context"]
    assert context["engine"] == "alpha 1.5.3"
    assert context["team"] == "perf"
    assert context["n"] == "16"  # a string, as --context doesn't guess types
    assert context["expr"] == "a=b"
    assert context["ci"] == {"job": "42"}
    assert context["jax"] == {"version": "0.4", "backend": "gpu"}
    assert context["a.b"] == "literal"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("no-equals", "expected <path>=<value>"),
        ("=value", "expected <path>=<value>"),
        ("a..b=1", "empty key in path 'a..b'"),
        ('"a=1', "expected <path>=<value>"),
    ],
)
def test_context_option_needs_a_path_and_a_value(mew_cli, benchdir, tmp_path, value, message):
    """A `--context` without `=`, without a path, or with a malformed path is a usage error."""
    res = mew_cli("run", str(benchdir), "--context", value, cwd=tmp_path)
    assert res.returncode == 2
    assert message in res.stderr


def test_list_never_calls_the_context_hook(mew_cli, benchdir, tmp_path):
    """`mew list` imports the setup file but not its `context()`, which may shell out."""
    (tmp_path / "pyproject.toml").write_text('[tool.mew]\nsetup = "benchmarks/conf.py"\n')
    (benchdir / "conf.py").write_text("def context():\n    raise AssertionError('called')\n")
    res = mew_cli("list", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "bench_one" in res.stdout


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        ("bench_b.py::bench_two", {"bench_b.py::bench_two[n=1]", "bench_b.py::bench_two[n=2]"}),
        # An unfiltered file selects all of itself, and nothing more of a.py.
        (
            "bench_b.py",
            {
                "bench_b.py::bench_one",
                "bench_b.py::bench_two[n=1]",
                "bench_b.py::bench_two[n=2]",
                "bench_b.py::bench_untagged",
            },
        ),
    ],
)
def test_path_filters_are_scoped_to_their_files(mew_cli, tmp_path, second, expected):
    """A `file::name` selector filters only its own file; a bare file selector selects all of it."""
    for name in ("a", "b"):
        (tmp_path / f"bench_{name}.py").write_text(textwrap.dedent(FIXTURE))
    res = mew_cli("list", "bench_a.py::bench_one", second, cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert set(res.stdout.splitlines()) == {"bench_a.py::bench_one", *expected}


def test_stdin_path_selectors_do_not_cross_select_family_cases(mew_cli, tmp_path):
    """Path-qualified case lines on `mew run -` select only that file's case of a family."""
    for name in ("a", "b"):
        (tmp_path / f"bench_{name}.py").write_text(textwrap.dedent(FIXTURE))
    res = mew_cli(
        "run",
        "-",
        "--min-time",
        "1x",
        "--format",
        "json",
        stdin="bench_a.py::bench_two[n=1]\nbench_b.py::bench_two[n=2]\n",
        cwd=tmp_path,
    )
    assert res.returncode == 0, res.stderr
    rows = json.loads(res.stdout)["benchmarks"]
    assert [(r["name"], r["label"]) for r in rows] == [
        ("bench_a.py::bench_two[n=1]", "n=1"),
        ("bench_b.py::bench_two[n=2]", "n=2"),
    ]


def test_directory_selectors_keep_filters_scoped_with_global_pattern(mew_cli, tmp_path):
    """Directory `::name` selectors keep their own filters when combined with a global `-k`."""
    for directory in ("a", "b"):
        nested = tmp_path / directory / "nested"
        nested.mkdir(parents=True)
        (nested / "bench_fixture.py").write_text(textwrap.dedent(FIXTURE))
    res = mew_cli("list", "a::bench_one", "b::bench_two", "-k", "bench_two", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    # Names use `/` on every OS.
    assert res.stdout.splitlines() == [
        "b/nested/bench_fixture.py::bench_two[n=1]",
        "b/nested/bench_fixture.py::bench_two[n=2]",
    ]


@pytest.mark.usefixtures("project")
def test_e2e_benchmark_output_cannot_corrupt_json_on_stdout(tmp_path):
    """Benchmark output from `print` and fd 1 goes to stderr, so JSON on stdout stays valid."""
    (tmp_path / "bench_noisy.py").write_text(
        textwrap.dedent(
            """
            import os

            import mew

            @mew.benchmark(iterations=1)
            def noisy(state):
                print("from print")
                os.write(1, b"from fd 1\\n")
                for _ in state:
                    pass
            """
        )
    )
    res = run_python("-m", "mew.cli", "run", "bench_noisy.py", "--format", "json", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert len(json.loads(res.stdout)["benchmarks"]) == 1
    assert "from print" in res.stderr and "from fd 1" in res.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGPIPE to mirror")
@pytest.mark.parametrize("fmt", ["rich", "jsonl"])
def test_e2e_run_stops_quietly_when_stdout_closes(project, fmt):
    """Closing the pipe stops the run, but both result files keep the same complete rows."""
    import select

    (project / "bench_pipe.py").write_text(
        textwrap.dedent("""
        import sys
        import mew

        @mew.parametrize(mew.grid(n=[1, 2, 3]), iterations=1)
        def bench_pipe(state, n):
            if n == 2:
                sys.stdin.read()  # EOF only after the parent has closed stdout.
            for _ in state:
                pass
    """)
    )
    args = ["run", "bench_pipe.py", "--format", fmt, "-o", "r.json", "-o", "r.jsonl.gz"]
    with subprocess.Popen(
        [sys.executable, "-m", "mew.cli", *args],
        cwd=project,
        env=python_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
    ) as proc:
        try:
            assert proc.stdout and proc.stdin and proc.stderr
            assert select.select([proc.stdout], [], [], 15)[0], "no output from mew"
            assert os.read(proc.stdout.fileno(), 4096)
            proc.stdout.close()
            proc.stdin.close()
            assert proc.wait(timeout=15) == 141
            assert proc.stderr.read() == ""
        finally:
            if proc.poll() is None:
                proc.kill()

    rows = json.loads((project / "r.json").read_text(encoding="utf-8"))["benchmarks"]
    with gzip.open(project / "r.jsonl.gz", "rt", encoding="utf-8") as fh:
        assert [json.loads(line) for line in fh] == rows
    # The rich banner can be visible before the first row.
    assert 1 <= len(rows) <= 2
    assert [r["params"]["n"] for r in rows] == list(range(1, len(rows) + 1))


def test_run_leaves_the_registry_as_it_found_it(mew_cli, benchdir, tmp_path):
    """A run doesn't drop benchmarks registered before it, as in a notebook, nor leave its
    suite's benchmarks registered."""
    from mew._registry import REGISTRY

    @mew.benchmark
    def bench_mine(state):
        for _ in state:
            pass

    before = REGISTRY.all()
    res = mew_cli("run", str(benchdir), "-k", "bench_one", "--min-time", "1x", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert REGISTRY.all() == before


def test_usage_errors_are_colored_by_stderr_not_stdout(monkeypatch, capsys):
    """argparse prints usage errors to stderr, so a terminal on stdout doesn't color them."""
    from mew.cli import main

    for var in ("FORCE_COLOR", "NO_COLOR", "PYTHON_COLORS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "\x1b[" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exc:
        main(["run", "--bogus"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "unrecognized arguments: --bogus" in err
    assert "\x1b[" not in err


def _bash() -> str | None:
    """bash; on Windows, Git's. There a bare `bash` finds System32's WSL launcher before
    PATH, which fails without a Linux distribution installed."""
    if sys.platform != "win32":
        return shutil.which("bash")
    git = shutil.which("git")
    if git is None:
        return None
    candidates = (p / "bin" / "bash.exe" for p in Path(git).resolve().parents)
    return next((str(c) for c in candidates if c.is_file()), None)


_BASH = _bash()


@pytest.mark.skipif(_BASH is None, reason="needs bash (Git Bash on Windows)")
def test_bash_completion_keeps_file_names_with_spaces_whole(mew_cli, tmp_path):
    """File completion splits on newlines only, while choice lists still split on spaces."""
    script = tmp_path / "mew.bash"
    # "\n" line ends on every platform, as bash reads a "\r" as part of the line.
    script.write_text(
        mew_cli("completions", "bash", cwd=tmp_path).stdout, encoding="utf-8", newline="\n"
    )
    (tmp_path / "my benches").mkdir()
    probe = (
        # Relative, as bash runs in tmp_path and a Windows path's backslashes are escapes.
        "source ./mew.bash\n"
        't() { COMP_WORDS=("$@"); COMP_CWORD=$(( ${#COMP_WORDS[@]} - 1 )); COMPREPLY=(); _mew; '
        'printf "[%s]" "${COMPREPLY[@]}"; echo; }\n'
        't mew run my\nt mew run --format ""\nt mew --v\nt mew -h\nt mew completions ""\n'
    )
    assert _BASH is not None  # for the type checker, as the test is skipped without bash
    res = subprocess.run(
        [_BASH, "-c", probe], cwd=tmp_path, capture_output=True, encoding="utf-8", timeout=15
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.splitlines() == [
        "[my benches]",
        "[rich][json][jsonl]",
        "[--version]",
        "[-h]",
        "[bash][zsh][fish]",
    ]


def test_zsh_and_fish_offer_top_level_options_and_choices(mew_cli, tmp_path):
    zsh = mew_cli("completions", "zsh", cwd=tmp_path).stdout
    assert "--version[" in zsh
    fish = mew_cli("completions", "fish", cwd=tmp_path).stdout
    assert "complete -c mew -n __fish_use_subcommand -l version" in fish
    assert (
        "complete -c mew -n '__fish_seen_subcommand_from completions' -xa 'bash zsh fish'" in fish
    )


def test_benchmark_names_are_relative_to_the_project_root(mew_cli, tmp_path):
    """A benchmark's name, which `mew compare` matches by, doesn't depend on the working
    directory; two same-named files can't collide from outside the project."""
    proj = tmp_path / "proj"
    for sub in ("x", "y"):
        (proj / sub).mkdir(parents=True)
        (proj / sub / "bench_sort.py").write_text(
            "import mew\n\n@mew.benchmark\n"
            "def bench_sort(state):\n    for _ in state:\n        pass\n"
        )
    (proj / "pyproject.toml").write_text("")
    (tmp_path / "other").mkdir()
    expected = ["x/bench_sort.py::bench_sort", "y/bench_sort.py::bench_sort"]
    for cwd, target in ((proj, "."), (proj / "x", ".."), (tmp_path / "other", "../proj")):
        res = mew_cli("list", target, cwd=cwd)
        assert res.returncode == 0, res.stderr
        assert res.stdout.split() == expected  # with `/` on every OS


def _write_bench(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "import mew\n\n@mew.benchmark\ndef bench_sort(state):\n    for _ in state:\n        pass\n"
    )


@pytest.mark.parametrize("marker", ["pyproject.toml", ".git", ".jj"])
def test_names_from_list_select_from_a_subdirectory(invoke_cli, tmp_path, marker, monkeypatch):
    """Names relative to the project, else the repository, root select from below it,
    as `mew run -` lines and as positional selectors."""
    if marker == "pyproject.toml":
        (tmp_path / marker).write_text("")
    else:
        (tmp_path / marker).mkdir()
        # A parent pyproject.toml takes precedence over a repository marker.
        ancestors = {parent / "pyproject.toml" for parent in tmp_path.parents}
        is_file = Path.is_file
        monkeypatch.setattr(Path, "is_file", lambda p: p not in ancestors and is_file(p))
    _write_bench(tmp_path / "x" / "sub" / "bench_sort.py")
    expected = ["x/sub/bench_sort.py::bench_sort"]
    for cwd in (tmp_path, tmp_path / "x" / "sub"):
        listing = invoke_cli("list", str(tmp_path / "x"), cwd=cwd)
        assert listing.stdout.split() == expected
    sub = tmp_path / "x" / "sub"
    for args, stdin in ((("-",), listing.stdout), (tuple(expected), None)):
        res = invoke_cli("run", *args, "--min-time", "1x", "--format", "json", stdin=stdin, cwd=sub)
        assert res.returncode == 0, res.stderr
        assert [r["name"] for r in json.loads(res.stdout)["benchmarks"]] == expected


def test_a_selector_found_from_the_cwd_wins_over_the_root(mew_cli, tmp_path):
    """The project root is only the fallback: a path that exists from the cwd is the one run."""
    (tmp_path / "pyproject.toml").write_text("")
    _write_bench(tmp_path / "bench_sort.py")
    _write_bench(tmp_path / "sub" / "bench_sort.py")
    res = mew_cli("list", "bench_sort.py", cwd=tmp_path / "sub")
    assert res.stdout.split() == ["sub/bench_sort.py::bench_sort"]


def test_output_directory_is_rejected_before_opening_files(mew_cli, benchdir, tmp_path):
    (tmp_path / "bad.json").mkdir()
    res = mew_cli("run", str(benchdir), "-o", "first.json", "-o", "bad.json", cwd=tmp_path)
    assert res.returncode == 2
    assert res.stderr.strip() == "mew: error: bad.json: is a directory"
    assert not (tmp_path / "first.json").exists()


@pytest.mark.parametrize("callback", ["report_context", "report_results", "finalize"])
def test_output_error_exits_2(mew_cli, benchdir, tmp_path, monkeypatch, callback):
    finalize = mew.JSONLReporter.finalize

    def fail(self, *args):
        if callback == "finalize":
            finalize(self)
        raise OSError(28, "No space left on device", "results.jsonl")

    monkeypatch.setattr(mew.JSONLReporter, callback, fail)
    res = mew_cli("run", str(benchdir), "--min-time", "1x", "-o", "results.jsonl", cwd=tmp_path)
    assert res.returncode == 2
    assert res.stderr.strip() == "mew: error: results.jsonl: no space left on device"


@pytest.mark.filterwarnings("always:skipped 1 threaded benchmark")
def test_run_without_runnable_benchmarks_exits_1(mew_cli, tmp_path, monkeypatch):
    monkeypatch.setattr("mew._options._gil_enabled", lambda: True)
    (tmp_path / "bench_t.py").write_text(
        "import mew\n@mew.benchmark(threads=2)\ndef bench_t(state): pass\n"
    )
    res = mew_cli("run", "bench_t.py", cwd=tmp_path)
    assert res.returncode == 1
    assert res.stderr.startswith("mew: warning: skipped 1 threaded benchmark")


def test_exact_selectors_round_trip_custom_names(mew_cli, tmp_path):
    directory = tmp_path / "café benches"
    directory.mkdir()
    path = directory / "bench_a.py"
    path.write_text(
        "import mew\n"
        "@mew.benchmark(name='sort')\ndef a(state):\n    for _ in state: pass\n"
        "@mew.benchmark(name='sorting')\ndef b(state):\n    for _ in state: pass\n"
        "@mew.parametrize([{'n': 1}, {'n': 2}], name='a+b')\n"
        "def c(state, n):\n    for _ in state: pass\n"
    )
    listing = mew_cli("list", "--selectors", str(path), cwd=tmp_path)
    assert listing.returncode == 0, listing.stderr
    lines = listing.stdout.splitlines()
    assert len(lines) == 4
    result = mew_cli(
        "run",
        "-",
        "--min-time",
        "1x",
        "--format",
        "json",
        stdin=f"{lines[0]}\n{lines[-1]}\n",
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    rows = json.loads(result.stdout)["benchmarks"]
    assert [(r["name"], r["params"]) for r in rows] == [("sort", {}), ("a+b[n=2]", {"n": 2})]


@pytest.fixture(params=["hardlink", "symlink"])
def link_output(request):
    def link(path, target):
        try:
            if request.param == "hardlink":
                path.hardlink_to(target)
            else:
                path.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"{request.param} unavailable: {exc}")

    return link


def test_run_rejects_linked_outputs_before_truncation(mew_cli, tmp_path, benchdir, link_output):
    first = tmp_path / "first.jsonl"
    first.write_bytes(b"keep me")
    link_output(tmp_path / "second.jsonl", first)
    res = mew_cli(
        "run",
        str(benchdir),
        "--min-time=1x",
        "-o",
        "first.jsonl",
        "-o",
        "second.jsonl",
        cwd=tmp_path,
    )
    assert res.returncode == 2
    assert res.stderr.strip() == "mew: error: duplicate output file: second.jsonl"
    assert first.read_bytes() == b"keep me"


def test_report_rejects_default_output_linked_to_archive(mew_cli, tmp_path, link_output):
    archive = tmp_path / "history.jsonl"
    _write_jsonl(archive, [_row("bench", 1.0)])
    original = archive.read_bytes()
    link_output(tmp_path / "history.html", archive)
    res = mew_cli("report", archive.name, cwd=tmp_path)
    assert res.returncode == 2
    assert res.stderr.strip() == "mew: error: history.html: would overwrite history.jsonl"
    assert archive.read_bytes() == original


def test_show_v1_archive(mew_cli, tmp_path, v1_archive):
    res = mew_cli("show", str(v1_archive), "--where", "run.name=head", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "decode[n=8]" in res.stdout
    assert "1.50 ms" in res.stdout
    assert "items=8" in res.stdout
    assert "no device" in res.stdout


def test_gate_v1_archive_by_run_id(mew_cli, tmp_path, v1_archive):
    res = mew_cli(
        "compare",
        f"{v1_archive}@01a29d25-a8df",
        f"{v1_archive}@01a29d25-a8fe",
        "--gate",
        cwd=tmp_path,
    )
    assert res.returncode == 3, res.stderr
    assert "decode[n=8]" in res.stderr
    assert "+50.00%" in res.stderr
