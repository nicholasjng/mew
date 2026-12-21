"""`mew._console` truncation and fill helpers, `Table` layout and the terminal width."""

from __future__ import annotations

import io
import os
import shutil

import pytest

from mew._console import Table, Terminal, _terminal_width, fill, truncate_left, truncate_right


@pytest.mark.parametrize(
    ("truncate", "width", "expected"),
    [
        (truncate_left, 6, "abcdef"),
        (truncate_left, 4, "…def"),
        (truncate_left, 1, "a"),  # too narrow for an ellipsis, so a bare slice
        (truncate_right, 6, "abcdef"),
        (truncate_right, 4, "abc…"),
        (truncate_right, 1, "a"),
    ],
)
def test_truncate(truncate, width, expected) -> None:
    """`truncate_left` and `truncate_right` fit the width with an ellipsis, or a bare slice."""
    assert truncate("abcdef", width) == expected


def test_table_narrows_the_flex_column_keeping_its_tail() -> None:
    """A table wider than the width cuts the flex column from the left, keeping its tail."""
    table = Table()
    table.add_column("Benchmark", flex=True)
    table.add_column("Iters", justify="right")
    table.add_row("benchmarks/some/deeply/nested/bench_the_actual_function", "1,000")
    assert table.render(width=40, color=False)[-1] == "…ested/bench_the_actual_function │ 1,000"


def test_table_too_narrow_keeps_fixed_columns_whole_and_a_floor_of_the_name() -> None:
    """Fixed columns stay whole and the flex column keeps 20 characters, even if rows overflow."""
    # Only the flex column gives way.
    # It keeps 20 columns rather than vanish, even if the table then overflows.
    table = Table()
    table.add_column("Benchmark", flex=True)
    table.add_column("Variant")
    table.add_column("Delta", justify="right")
    table.add_row("bench.py::bench_with_a_long_name[n=1]", "x" * 30, [("+123.45%", "red")])
    name, variant, delta = table.render(width=10, color=False)[-1].split(" │ ")
    assert (name, variant, delta) == ("…th_a_long_name[n=1]", "x" * 30, "+123.45%")


def test_fill_lays_out_whole_parts_within_the_width() -> None:
    """`fill` packs whole parts into indented lines, and cuts a part too long for a line."""
    parts = ["alpha=1", "beta=22", "gamma=333", "delta=4444"]
    lines = fill(parts, 24, indent="  ", hang="    ", sep=" · ")
    assert lines == ["  alpha=1 · beta=22", "    gamma=333", "    delta=4444"]
    # A part too long for a line of its own is cut, and no parts give no lines.
    assert fill(["x" * 30], 12, indent="", hang="  ", sep=" ") == ["xxxxxxxxxxx…"]
    assert fill([], 80, indent="  ", hang="    ", sep=" · ") == []


def test_terminal_prints_a_table_line_by_line() -> None:
    """`Terminal.print` writes the title, header, rule and rows; with color the header is bold."""
    buf = io.StringIO()
    table = Table(title="My Table")
    table.add_column("A")
    table.add_row("x")
    Terminal(file=buf, width=40, color=False).print(table)
    assert buf.getvalue() == "My Table\nA\n─\nx\n"
    colored = io.StringIO()
    Terminal(file=colored, width=40, color=True).print(table)
    assert colored.getvalue().splitlines()[1] == "\x1b[1mA\x1b[0m"  # a bold header


@pytest.mark.parametrize(
    ("sizes", "width"),
    [
        ({1: 120, 2: 132}, 120),  # COLUMNS, else stdout, comes first
        ({2: 132, 99: 140}, 132),  # stdout piped (`| tee`), stderr still the terminal
        ({99: 140}, 140),  # both redirected, so the controlling terminal, opened as fd 99
        ({}, 80),  # no terminal at all, as in CI
    ],
)
def test_terminal_width_asks_stdout_then_stderr_then_the_tty(monkeypatch, sizes, width):
    """`_terminal_width` takes `COLUMNS` or stdout, then stderr, then `/dev/tty`, else 80."""

    def get_terminal_size(fd):
        if fd not in sizes:
            raise OSError("not a terminal")
        return os.terminal_size((sizes[fd], 24))

    def open_tty(path, flags):
        if 99 not in sizes:
            raise OSError("no controlling terminal")
        return 99

    # shutil answers for COLUMNS and stdout, else with the fallback it is given.
    monkeypatch.setattr(
        shutil,
        "get_terminal_size",
        lambda fallback: os.terminal_size((sizes.get(1, fallback[0]), 24)),
    )
    monkeypatch.setattr(os, "get_terminal_size", get_terminal_size)
    monkeypatch.setattr(os, "open", open_tty)
    monkeypatch.setattr(os, "close", lambda fd: None)
    assert _terminal_width() == width


def test_table_on_a_redirected_windows_stream():
    with io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as stream:
        table = Table()
        table.add_column("Name")
        table.add_column("Time")
        table.add_row("café[λ]", "1 ns")
        Terminal(file=stream, width=80, color=False).print(table)
        stream.flush()
        text = stream.buffer.getvalue().decode("cp1252")
        assert "Name" in text and "Time" in text
        assert r"café[\u03bb] | 1 ns" in text
        assert stream.errors == "strict"
