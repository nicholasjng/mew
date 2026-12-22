"""Reporters: JSON/JSONL row shape and streaming, and the RichReporter table."""

from __future__ import annotations

import io
import json
import math
from pathlib import Path
from unittest import mock

import pytest
from _helpers import Capture

import mew
from mew._console import Terminal, human_readable
from mew._reporter import JSONLReporter, JSONReporter, RichReporter, _Fanout
from mew.results import read_results
from mew.typing import BenchmarkResult


def _run_one(reporter):
    @mew.benchmark
    def bench_x(state):
        for _ in state:
            pass

    mew.run(min_time="1x", reporter=reporter)


def _fake_row(name: str, label: str = "") -> BenchmarkResult:
    """A minimal BenchmarkResult row for driving reporters without a run."""
    return {
        "name": name,
        "version": None,
        "params": {},
        "repetition": 0,
        "repetitions": 1,
        "threads": 1,
        "iterations": 1,
        "real_time": 1.0,
        "cpu_time": 1.0,
        "label": label,
        "skip": None,
        "counters": [],
        "memory": None,
        "cpu_profile": None,
    }


def _feed(reporter, *rows: BenchmarkResult) -> None:
    """Drive a reporter through one run of ``rows``, without running anything."""
    reporter.report_context({"run": {}, "context": {}})
    reporter.report_results(list(rows))
    reporter.finalize()


def test_json_reporter_writes_the_documented_shape(tmp_path):
    """Each v1 row starts with its schema and run metadata and stands alone."""
    out = tmp_path / "results.json"
    _run_one(JSONReporter(output=out))

    doc = json.loads(out.read_text())
    assert list(doc) == ["benchmarks"]  # no header, as the rows carry the run themselves
    (bench,) = doc["benchmarks"]
    assert list(bench)[:3] == ["schema", "run", "context"]
    assert bench.keys() == {
        "schema",
        "run",
        "context",
        "name",
        "version",
        "params",
        "repetition",
        "repetitions",
        "threads",
        "iterations",
        "real_time",
        "cpu_time",
        "label",
        "skip",
        "counters",
        "memory",
        "cpu_profile",
    }
    # The blocks are null without a profiler, as `skip` is without a skip.
    assert (bench["schema"], bench["params"], bench["skip"]) == ("v1", {}, None)
    assert bench["memory"] is bench["cpu_profile"] is None


def test_json_reporter_leaves_a_stream_open():
    """`JSONReporter` writes to a stream it was given and leaves it open after `finalize()`."""
    buf = io.StringIO()
    _feed(JSONReporter(output=buf), _fake_row("a::one"))
    assert json.loads(buf.getvalue())["benchmarks"][0]["name"] == "a::one"


def test_json_reporter_closes_its_file_if_finalizing_the_document_fails(tmp_path, monkeypatch):
    """A failed final write must still release the owned file, and allow another run."""
    failed, next_run = io.StringIO(), io.StringIO()
    open_sink = mock.Mock(side_effect=[failed, next_run])
    monkeypatch.setattr("mew._reporter.open_text", open_sink)
    reporter = JSONReporter(output=tmp_path / "results.json")
    reporter.report_context({})
    with (
        mock.patch.object(failed, "write", side_effect=OSError("disk full")),
        pytest.raises(OSError, match="disk full"),
    ):
        reporter.finalize()
    assert failed.closed
    _feed(reporter, _fake_row("a::one"))
    assert next_run.closed


@pytest.mark.parametrize(
    ("reporter", "suffix"), [(JSONReporter, ".json"), (JSONLReporter, ".jsonl")]
)
@pytest.mark.parametrize("path_type", [str, Path])
def test_file_reporter_takes_a_path_or_a_string(tmp_path, reporter, suffix, path_type):
    """`output` may be a `str` or a `Path`."""
    out = tmp_path / f"results{suffix}"
    _feed(reporter(output=path_type(out)), _fake_row("a::one"))
    assert len(read_results(out)) == 1


@pytest.mark.parametrize(
    ("reporter", "suffix"), [(JSONReporter, ".json"), (JSONLReporter, ".jsonl")]
)
def test_file_reporter_can_be_reused(tmp_path, reporter, suffix):
    """A JSON or JSONL reporter used for a second run rewrites its file with that run's rows."""
    # A second run reopens the sink finalize() closed, and starts it over.
    out = tmp_path / f"results{suffix}"
    rep = reporter(output=out)
    for name in ("a::one", "b::two"):
        _feed(rep, _fake_row(name))
        assert [row["name"] for row in read_results(out)] == [name]


@pytest.mark.parametrize("reporter", [JSONReporter, JSONLReporter])
def test_file_reporters_write_each_row_as_it_arrives(tmp_path, reporter):
    """JSON and JSONL reporters write each row to disk in `report_results()`, before
    `finalize()`."""
    # On disk before the run ends, as JSONL is the format that survives an interruption.
    out = tmp_path / "results"
    rep = reporter(output=out)
    rep.report_context({})
    rep.report_results([_fake_row("a::one")])
    assert "a::one" in out.read_text()
    rep.finalize()


def test_jsonl_reporter_gzips_an_uppercase_gz_suffix(tmp_path):
    """`JSONLReporter` gzips a file named `*.JSONL.GZ`, and `read_results` reads it back."""
    # The CLI and the reader match `.jsonl.gz` in any case, so the writer must too.
    out = tmp_path / "results.JSONL.GZ"
    _feed(JSONLReporter(output=out), _fake_row("a::one"))
    assert out.read_bytes()[:2] == b"\x1f\x8b"  # the gzip magic number
    assert [row["name"] for row in read_results(out)] == ["a::one"]


def _rich(width: int = 200, **flags) -> tuple[io.StringIO, RichReporter]:
    buf = io.StringIO()
    rep = RichReporter(terminal=Terminal(file=buf, width=width, color=False), **flags)
    rep.report_context(
        {
            "run": {},
            "context": {"cpu_model": "Apple M2", "num_cpus": 4, "cpu_scaling_enabled": False},
        }
    )
    return buf, rep


def test_rich_reporter_prints_banner_and_header_before_the_first_row():
    """`RichReporter` prints the machine banner and the column header in `report_context()`, before
    any row."""
    buf, _ = _rich()
    banner, header, _rule = buf.getvalue().splitlines()
    assert banner == "mew · cpu=Apple M2 cpus=4 scaling=disabled"
    assert [cell.strip() for cell in header.split(" │ ")] == ["Benchmark", "Iters", "Real", "CPU"]


@pytest.mark.parametrize(
    ("name_width", "column"),
    [
        (25, 25),  # the longest name to come
        (None, 159),  # unknown, so all the width the numbers leave
        (500, 159),  # never past the terminal
        (5, 20),  # never below the floor
    ],
)
def test_rich_reporter_sizes_the_name_column(name_width, column):
    """`RichReporter` makes the name column `name_width` wide (all free width for `None`), at least
    20 columns and at most what the terminal leaves."""
    buf, _ = _rich(width=200, name_width=name_width)
    header = buf.getvalue().splitlines()[1]
    assert len(header.split(" │ ")[0]) == column


def test_rich_reporter_scales_times_to_a_readable_unit():
    """`RichReporter` shows each nanosecond time in a readable unit, such as `ms` or `us`."""
    buf, rep = _rich()
    row = _fake_row("bench.py::bench_x")
    row["real_time"], row["cpu_time"] = 305_028_333.33, 24_763.67
    rep.report_results([row])
    cells = [c.strip() for c in buf.getvalue().splitlines()[-1].split(" │ ")]
    assert cells[2:] == ["305.03 ms", "24.76 us"]


def test_rich_reporter_memory_column_and_profile_line():
    """`show_memory` adds a `Peak Mem` column and `show_cpu` a profile line per row; rows without
    data show `-`, `0 samples` or `no profile`."""
    buf, rep = _rich(show_memory=True, show_cpu=True)
    header = buf.getvalue().splitlines()[1]
    assert header.split(" │ ")[-1].strip() == "Peak Mem"

    row = _fake_row("bench.py::bench_x")
    row["memory"] = {"peak_bytes": 2 * (1 << 20)}  # 2.0 MB
    row["cpu_profile"] = {
        "sample_count": 4200,
        "top_function": {"function": "hot_fn", "file": "mod.py", "line": 10, "self_time": 0.1},
    }
    unsampled = _fake_row("bench.py::bench_y")
    unsampled["cpu_profile"] = {"sample_count": 0, "top_function": None}
    rep.report_results([row, unsampled, _fake_row("bench.py::bench_z")])
    lines = buf.getvalue().splitlines()[-6:]
    assert lines[0].split(" │ ")[-1].strip() == "2.0 MB"
    assert lines[1] == "  4,200 samples · hottest hot_fn (mod.py:10)"
    # Rows without a figure say so rather than leaving a gap.
    assert lines[2].split(" │ ")[-1].strip() == "-"
    assert lines[3] == "  0 samples"
    assert lines[5] == "  no profile"


def test_rich_reporter_lists_what_has_no_column_below_the_row():
    """A label the body set, the counters and the profile go below the row,
    filled to the terminal width without splitting a part."""
    buf, rep = _rich(width=64, show_cpu=True)
    row = _fake_row("bench.py::bench_x", label="warm-cache")
    row["counters"] = [{"name": "items_per_second", "value": 2.5e8, "format": {"rate": True}}]
    row["cpu_profile"] = {"sample_count": 1, "top_function": "work (bench.py:6)"}
    rep.report_results([row])
    assert buf.getvalue().splitlines()[-2:] == [
        "  warm-cache · items_per_second=250M/s · 1 sample",
        "    hottest work (bench.py:6)",
    ]


def test_rich_reporter_wraps_a_skip_message_without_losing_any_of_it():
    """`RichReporter` wraps a long skip message across the timing columns within the terminal width,
    keeping every character and the traceback's indent."""
    buf, rep = _rich(width=60)
    path = "/a/very/long/path/" + "x" * 50 + "/bench.py"
    row = _fake_row("bench.py::bench_x")
    message = f'Traceback (most recent call last):\n  File "{path}", line 6\nValueError: boom'
    row["skip"] = {"reason": "error", "message": message}
    rep.report_results([row])
    lines = buf.getvalue().splitlines()[3:]
    assert all(len(line) <= 60 for line in lines)
    # The reason fills the timing columns, past the 20-column name and the separator.
    body = [line[23:] for line in lines]
    assert body[0] == "Traceback (most recent call last):"
    assert body[1].startswith('  File "/a/very')  # the traceback's own indent stays
    assert "".join(body[1:-1]).replace(" ", "") == f'File"{path}",line6'
    assert body[-1] == "ValueError: boom"


@pytest.mark.parametrize(
    ("top", "shown"),
    [
        ({"function": "f", "file": "b.py", "line": 6, "self_time": 0.1}, "f (b.py:6)"),
        # pyinstrument knows no hottest line, and a synthetic frame has no file.
        ({"function": "f", "file": "b.py", "line": None, "self_time": 0.1}, "f (b.py)"),
        ({"function": "<GC>", "file": None, "line": None, "self_time": 0.1}, "<GC>"),
        # A custom profiler's free-form summary.
        ("custom (x.py:2)", "custom (x.py:2)"),
    ],
)
def test_rich_reporter_renders_the_hottest_frame(top, shown):
    """`RichReporter` shows the hottest frame as `function (file:line)`, leaving out a missing line
    or file, and prints a free-form string as is."""
    buf, rep = _rich(show_cpu=True)
    row = _fake_row("bench.py::bench_x")
    row["cpu_profile"] = {"sample_count": 1, "top_function": top}
    rep.report_results([row])
    assert buf.getvalue().splitlines()[-1] == f"  1 sample · hottest {shown}"


def test_fanout_finalizes_every_sink_in_order_despite_a_failure():
    """One sink failing to finalize (e.g. full disk) must not skip the others."""
    sinks = mock.Mock()
    sinks.boom.finalize.side_effect = RuntimeError("disk full")
    with pytest.raises(RuntimeError, match="disk full"):
        _Fanout([sinks.boom, sinks.ok]).finalize()
    assert sinks.method_calls == [mock.call.boom.finalize(), mock.call.ok.finalize()]


def test_family_rows_are_named_by_their_case_not_their_label():
    """A family's rows carry `name[case]` in `name`, shared by repetitions, and the case's
    `params`; `set_label()` sets only `label`."""

    # `name` is the addressable `name[label]`, which repetitions share.
    # `set_label()` only sets `label`, so cases that set the same one stay apart.
    @mew.parametrize([{"n": 1}, {"n": 2}], iterations=1, repetitions=2)
    def bench_fam(state, n):
        state.set_label("same for every case")
        for _ in state:
            pass

    cap = Capture()
    mew.run(reporter=cap)
    (entry,) = mew.REGISTRY.all()
    assert [r["name"] for r in cap.runs] == 2 * [f"{entry.name}[n=1]"] + 2 * [f"{entry.name}[n=2]"]
    assert {r["label"] for r in cap.runs} == {"same for every case"}
    assert [r["params"] for r in cap.runs] == 2 * [{"n": 1}] + 2 * [{"n": 2}]


def test_repetitions_report_only_their_own_rows(tmp_path):
    """mew reduces repetitions itself: files keep each repetition, and none of
    Google Benchmark's aggregate rows; the console sums them up at the end."""

    @mew.benchmark(iterations=100)
    def bench_rep(state):
        for _ in state:
            pass

    out, buf = tmp_path / "out.json", io.StringIO()
    console = RichReporter(terminal=Terminal(file=buf, width=200, color=False))
    mew.run(repetitions=3, reporter=[JSONReporter(output=out), console])
    rows = json.loads(out.read_text())["benchmarks"]
    assert [r["repetition"] for r in rows] == [0, 1, 2]
    lines = buf.getvalue().splitlines()
    summary = lines.index("Median of repetitions")
    assert sum("bench_rep" in line for line in lines[:summary]) == 3
    assert [cell.strip() for cell in lines[-1].split(" │ ")][:2] == [rows[0]["name"], "3"]


def _repetitions(name: str, reals: tuple[float, ...]) -> list[BenchmarkResult]:
    runs = []
    for i, real in enumerate(reals):
        row = _fake_row(name)
        row.update(real_time=real, repetition=i, repetitions=len(reals))
        runs.append(row)
    return runs


def test_rich_reporter_sums_up_repetitions_at_the_end_like_mew_compare():
    """`finalize()` prints a `Median of repetitions` table, in the order the benchmarks first
    reported, for benchmarks with more than one repetition."""
    buf, rep = _rich()
    # Random interleaving reports benchmarks as they finish, so here b comes before a.
    rep.report_results(_repetitions("bench.py::bench_b", (20.0, 30.0)))
    rep.report_results([_fake_row("bench.py::bench_once")])  # one run has nothing to sum up
    rep.report_results(_repetitions("bench.py::bench_a", (10.0, 11.0, 15.0)))
    assert "Median of repetitions" not in buf.getvalue()
    rep.finalize()

    lines = buf.getvalue().splitlines()
    assert lines[-6:-4] == ["", "Median of repetitions"]
    rows = [[cell.strip() for cell in line.split(" │ ")] for line in lines[-2:]]
    # The median times, the real time's stddev and stddev / mean.
    assert rows == [
        ["bench.py::bench_b", "2", "25.00 ns", "7.07 ns", "28.28%", "1.00 ns"],
        ["bench.py::bench_a", "3", "11.00 ns", "2.65 ns", "22.05%", "1.00 ns"],
    ]


def test_rich_reporter_can_leave_repetitions_to_the_summary():
    """With `show_repetitions=False`, repeated rows appear only in the summary; single runs still
    stream."""
    buf, rep = _rich(show_repetitions=False)
    # No header yet, as every row may end up in the summary, leaving an empty table.
    assert "Benchmark" not in buf.getvalue()
    rep.report_results(_repetitions("bench.py::bench_a", (10.0, 14.0, 12.0)))
    assert "bench_a" not in buf.getvalue()
    rep.report_results([_fake_row("bench.py::bench_once")])  # a single run still streams
    rep.finalize()
    lines = buf.getvalue().splitlines()
    assert lines[1].startswith("Benchmark") and lines[3].startswith("bench.py::bench_once")
    assert [line for line in lines if "bench_a" in line] == [lines[-1]]  # its summary only


def test_rich_reporter_reads_the_terminal_width_once_per_run(monkeypatch):
    """`RichReporter` probes the terminal width once per run, not once per row."""
    # Piped, the width comes from /dev/tty, which isn't worth opening for every row.
    probes = []
    monkeypatch.setattr("mew._console._terminal_width", lambda: probes.append(1) or 60)
    rep = RichReporter(terminal=Terminal(file=io.StringIO(), color=False))
    rep.report_context({})
    rep.report_results(_repetitions("bench.py::bench_a", (10.0, 11.0)))
    rep.finalize()
    assert len(probes) == 1


def test_rich_reporter_prints_no_summary_without_repetitions():
    """`finalize()` prints nothing when no benchmark ran more than one repetition."""
    buf, rep = _rich()
    rep.report_results([_fake_row("bench.py::bench_x")])
    before = buf.getvalue()
    rep.finalize()
    assert buf.getvalue() == before


@pytest.mark.parametrize(
    ("value", "one_k", "exponent", "expected"),
    [
        (42, 1000, False, "42"),
        (1500, 1000, False, "1.5k"),
        (1e6, 1000, False, "1M"),
        (1288490188.8, 1024, False, "1.2Gi"),
        (0.5, 1000, False, "0.5"),
        (0.005, 1000, False, "5m"),
        (-1500, 1000, False, "-1.5k"),
        (3.5e12, 1000, True, "3.5e12"),
        (1024**2, 1024, True, "1*2^20"),
    ],
)
def test_human_readable_matches_google_benchmark(value, one_k, exponent, expected):
    """Expected strings are Google Benchmark's own `HumanReadableNumber` output."""
    assert human_readable(value, one_k, exponent) == expected


def test_counters_carry_a_format_only_when_they_need_one():
    """A counter has a `format` only for non-default flags or `one_k`; a plain counter has just
    `name` and `value`."""
    from mew._core import CounterFlags, CounterOneK

    @mew.benchmark(iterations=10)
    def bench_counters(state):
        for _ in state:
            pass
        state.set_bytes_processed(10 * 1024**3)
        state.set_counter("hits", 42)
        state.set_counter("latency", 10, flags=CounterFlags.kIsRate | CounterFlags.kInvert)
        state.set_counter("big", 3.5e12, flags=CounterFlags.kStringifyExponent)
        state.set_counter("mem", 2**20, one_k=CounterOneK.kIs1024)

    cap = Capture()
    mew.run(reporter=cap)
    (row,) = cap.runs
    assert [{k: v for k, v in c.items() if k != "value"} for c in row["counters"]] == [
        {"name": "big", "format": {"exponent": True}},
        {"name": "bytes_per_second", "format": {"one_k": 1024, "rate": True}},
        {"name": "hits"},
        {"name": "latency", "format": {"rate": True, "inverted": True}},
        {"name": "mem", "format": {"one_k": 1024}},
    ]


def test_rich_reporter_shows_counters_like_google_benchmark():
    """`RichReporter` lists counters below the row in Google Benchmark's notation, with `/s` for
    rates and inverted rates as times."""
    buf, rep = _rich()
    row = _fake_row("a::counted")
    row["counters"] = [
        {
            "name": "bytes_per_second",
            "value": 1288490188.8,
            "format": {"one_k": 1024, "rate": True},
        },
        {"name": "hits", "value": 42.0},
        {"name": "latency", "value": 2e-7, "format": {"rate": True, "inverted": True}},
    ]
    rep.report_results([row])
    assert buf.getvalue().splitlines()[-1] == "  bytes_per_second=1.2Gi/s · hits=42 · latency=200ns"


@pytest.mark.parametrize("reporter", [JSONReporter, JSONLReporter])
def test_file_reporters_write_a_non_finite_value_as_null(tmp_path, reporter):
    """NaN and infinities, which a counter can hold, are `null`: JSON has no number for them."""
    out = tmp_path / ("r.json" if reporter is JSONReporter else "r.jsonl")
    row = _fake_row("a::one")
    row["counters"] = [
        {"name": "nan", "value": math.nan, "format": None},
        {"name": "inf", "value": -math.inf, "format": None},
        {"name": "ok", "value": 1.5, "format": None},
    ]
    _feed(reporter(output=out), row)

    def reject(constant: str) -> None:
        raise AssertionError(f"{constant} is not JSON")

    text = out.read_text()
    doc = json.loads(text, parse_constant=reject) if reporter is JSONReporter else None
    rows = (
        doc["benchmarks"]
        if doc
        else [json.loads(line, parse_constant=reject) for line in text.splitlines()]
    )
    assert [c["value"] for c in rows[0]["counters"]] == [None, None, 1.5]


@pytest.mark.parametrize("suffix", [".json", ".jsonl", ".jsonl.gz"])
def test_show_non_finite_measurements(tmp_path, suffix):
    path = tmp_path / ("r" + suffix)
    reporter = JSONReporter if suffix == ".json" else JSONLReporter
    row = _fake_row("a::one")
    row["counters"] = [{"name": "rate", "value": math.inf, "format": {"rate": True}}]
    row["real_time"] = math.nan
    row["repetitions"] = 2
    _feed(reporter(output=path), row, row)

    buf, rich = _rich()
    rich.report_results(read_results(path))
    rich.finalize()
    assert "rate=—" in buf.getvalue()
    assert "Median of repetitions" in buf.getvalue()
    cells = buf.getvalue().splitlines()[-1].split("│")
    assert [cell.strip() for cell in cells] == ["a::one", "2", "—", "—", "-", "1.00 ns"]


def test_read_v1_archive(v1_archive):
    measured, skipped = read_results(v1_archive, where={"run.name": "base"})
    assert measured["context"]["mew"] == "0.6.0"
    assert measured["name"] == "decode[n=8]"
    assert measured["params"] == {"n": 8}
    assert measured["real_time"] == 1_000_000
    assert skipped["skip"] == {"reason": "skipped", "message": "no device"}
