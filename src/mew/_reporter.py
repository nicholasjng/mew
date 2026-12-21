"""The abstract class of reporters, and the built-in ones."""

from __future__ import annotations

import contextlib
import json
import math
import statistics
import sys
import textwrap
from abc import ABC, abstractmethod
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

from mew._console import (
    COL_SEP,
    Table,
    Terminal,
    fill,
    fmt_bytes,
    fmt_counter,
    fmt_time,
    plural,
    sgr,
    truncate_left,
)
from mew._results import ROW_STAMP_FIELDS, SCHEMA, open_text
from mew.typing import BenchmarkResult


class Reporter(ABC):
    """Receives benchmark results during a run.

    A subclass must define :meth:`report_context` and :meth:`report_results`. All
    callbacks run on the main thread. One that raises aborts the remaining
    benchmarks, and the exception propagates out of :func:`mew.run`.
    """

    @abstractmethod
    def report_context(self, context: dict[str, Any], /) -> None:
        """Receive the run's provenance.

        Called once, before any result.

        Parameters
        ----------
        context : dict[str, Any]
            The run's ``run`` block, a :class:`mew.typing.RunInfo`, and its
            ``context`` block.
        """

    @abstractmethod
    def report_results(self, results: list[BenchmarkResult], /) -> None:
        """Receive result rows.

        Called as results arrive, with the rows since the last call.

        Parameters
        ----------
        results : list[BenchmarkResult]
            The new result rows.
        """

    def finalize(self) -> None:
        """Finish the report, such as by closing a file.

        Called once after the last result, also when the run aborts. Does nothing
        unless overridden.
        """
        return


def _fmt_profile(cpu: Mapping[str, Any] | None) -> list[str]:
    """``42 samples`` and ``hottest work (bench.py:6)``."""
    if cpu is None:  # the pass ended before its loop, or the profiler had nothing to say
        return ["no profile"]
    parts = []
    if (count := cpu.get("sample_count")) is not None:
        parts.append(plural(count, "sample"))
    if top := cpu.get("top_function"):
        # A TopFunction shows as `work (bench.py:6)`, and a custom profiler's as is.
        if isinstance(top, Mapping):
            where = ":".join(str(part) for part in (top["file"], top["line"]) if part is not None)
            top = f"{top['function']} ({where})" if where else top["function"]
        parts.append(f"hottest {top}")
    return parts


_JSON_CLOSER = "\n  ]\n}\n"


def _stamp(context: dict[str, Any]) -> dict[str, Any]:
    """What a file reporter writes ahead of each row: the format version, then provenance."""
    return {"schema": SCHEMA} | {k: context[k] for k in ROW_STAMP_FIELDS if k in context}


def _dumps(obj: Any, **kwargs: Any) -> str:
    """``obj`` as JSON, with a NaN or infinity as ``null``, which JSON has no number for.

    Python writes them as ``NaN`` and ``Infinity``, which strict parsers, such as
    JavaScript's ``JSON.parse``, reject. A counter can hold one.
    """
    try:
        return json.dumps(obj, allow_nan=False, **kwargs)
    except ValueError:
        return json.dumps(_finite(obj), allow_nan=False, **kwargs)


def _finite(value: Any) -> Any:
    """``value`` with every non-finite float, at any depth, as ``None``."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_finite(v) for v in value]
    return value


def _open_sink(
    output: str | Path | TextIO | None, mode: str = "w"
) -> contextlib.AbstractContextManager[TextIO]:
    """Close paths after the run, while leaving caller-owned streams open."""
    if isinstance(output, str | Path):
        return open_text(Path(output), mode)
    return contextlib.nullcontext(sys.stdout if output is None else output)


class JSONReporter(Reporter):
    """Write results as one JSON document, ``{"benchmarks": [...]}``.

    Its rows are the ones :class:`JSONLReporter` writes, each carrying the
    ``run`` and ``context`` itself. The document is valid JSON only once the
    run finishes, so prefer :class:`JSONLReporter` where a run may be
    interrupted.

    Parameters
    ----------
    output : str, Path, TextIO, or None, optional
        A path is opened for the run and closed after it. A stream is written
        as is, and ``None`` writes to ``sys.stdout``.
    """

    def __init__(self, *, output: str | Path | TextIO | None = None) -> None:
        self._output = output
        self._fh: TextIO | None = None
        self._stack = contextlib.ExitStack()
        self._first_row = True
        self._stamp: dict[str, Any] = {}

    def report_context(self, context: dict[str, Any]) -> None:
        self._fh = self._stack.enter_context(_open_sink(self._output))
        # The reporter may be reused.
        self._first_row = True
        self._stamp = _stamp(context)
        # No header, as every row carries the run and its context.
        self._fh.write('{\n  "benchmarks": [')
        self._fh.flush()

    def report_results(self, results: list[BenchmarkResult]) -> None:
        assert self._fh is not None  # report_context always runs first
        for row in results:
            prefix = "" if self._first_row else ","
            self._first_row = False
            # mew made the values JSON-ready when it built the row, so json.dumps can encode them.
            rendered = textwrap.indent(_dumps({**self._stamp, **row}, indent=2), "    ")
            self._fh.write(f"{prefix}\n{rendered}")
        self._fh.flush()

    def finalize(self) -> None:
        """Close the JSON document, and the output file if this reporter opened it."""
        try:
            if self._fh is not None:
                self._fh.write(_JSON_CLOSER)
                self._fh.flush()
        finally:
            self._fh = None
            self._stack.close()


class JSONLReporter(Reporter):
    """Write results as JSON Lines, one object per row, flushed as rows arrive.

    Every line stands alone, so the file works on pipes and survives an
    interrupted run.

    Parameters
    ----------
    output : str, Path, TextIO, or None, optional
        A path is opened for the run and closed after it, gzip-compressed for
        ``.gz``. A stream is written as is, and ``None`` writes to ``sys.stdout``.
    append : bool, default False
        Append to a path instead of replacing it, adding the run to those
        already in the file.
    """

    def __init__(
        self,
        *,
        output: str | Path | TextIO | None = None,
        append: bool = False,
    ) -> None:
        self._output = output
        self._append = append
        self._fh: TextIO | None = None
        self._stack = contextlib.ExitStack()
        self._stamp: dict[str, Any] = {}

    def report_context(self, context: dict[str, Any]) -> None:
        self._fh = self._stack.enter_context(_open_sink(self._output, "a" if self._append else "w"))
        self._stamp = _stamp(context)

    def report_results(self, results: list[BenchmarkResult]) -> None:
        assert self._fh is not None  # report_context always runs first
        for row in results:
            # The row comes last, as one merged from another process carries its own context.
            self._fh.write(_dumps({**self._stamp, **row}) + "\n")
        self._fh.flush()

    def finalize(self) -> None:
        """Close the output file if this reporter opened it."""
        self._fh = None
        self._stack.close()


class RichReporter(Reporter):
    """Print results as a table, a row per result as it arrives.

    The header prints before the first result, so the columns are chosen up
    front. Below a row, an indented line lists what has no column, which is a
    label the benchmark set, its counters and, with ``show_cpu``, its CPU
    profile. When the run ends, a second table sums up each repeated benchmark
    with its median times and the stddev and cv of its real time. The cv is the
    stddev over the mean. The terminal width is read once per run.

    Parameters
    ----------
    terminal : mew.Terminal, optional
        Where to print, colored when it is a terminal. The default is stdout.
    show_memory : bool, default False
        Add a ``Peak Mem`` column.
    show_cpu : bool, default False
        List each row's sample count and hottest function.
    name_width : int, optional
        Width of the name column, such as the longest name the run will report.
        The default is all the width the other columns leave.
    show_repetitions : bool, default True
        Print each repetition of a repeated benchmark. Without them, it appears
        only in the closing summary. Result files keep every repetition either way.
    """

    def __init__(
        self,
        *,
        terminal: Terminal | None = None,
        show_memory: bool = False,
        show_cpu: bool = False,
        name_width: int | None = None,
        show_repetitions: bool = True,
    ) -> None:
        self._term = terminal or Terminal()
        self._show_memory = show_memory
        self._show_cpu = show_cpu
        self._name_width = name_width
        self._show_repetitions = show_repetitions
        # Set once per run, so a piped run doesn't probe the terminal for every row.
        self._width = 0
        self._widths: dict[str, int] = {}
        self._header_printed = False
        # Each repeated benchmark's rows, for the summary at the end.
        self._repeated: dict[str, list[BenchmarkResult]] = {}

    def report_context(self, context: dict[str, Any]) -> None:
        self._repeated = {}
        self._width = self._term.width
        self._print_banner(context)
        widths = {"Iters": 12, "Real": 10, "CPU": 10}
        if self._show_memory:
            widths["Peak Mem"] = 10
        # The name takes what's left, but no more than its longest name needs.
        # It gets at least 20 columns, even if rows then overflow.
        spare = self._width - sum(widths.values()) - len(widths) * len(COL_SEP)
        if self._name_width is not None:
            spare = min(spare, self._name_width)
        self._widths = {"Benchmark": max(20, spare), **widths}
        self._header_printed = False
        # Without repetitions, every row may go to the summary, which would leave this table empty.
        if self._show_repetitions:
            self._print_header()

    def _print_header(self) -> None:
        line = self._join(list(self._widths))
        color = self._term.color
        self._term.print(sgr(line, "bold", enabled=color))
        self._term.print(sgr("─" * len(line), "dim", enabled=color))
        self._header_printed = True

    def report_results(self, results: list[BenchmarkResult]) -> None:
        for row in results:
            repeated = row["repetitions"] > 1 and not row["skip"]
            if repeated:
                self._repeated.setdefault(row["name"], []).append(row)
            if self._show_repetitions or not repeated:
                if not self._header_printed:
                    self._print_header()
                self._print_row(row)

    def finalize(self) -> None:
        """Sum up the repeated benchmarks in a second table.

        The table lists them in the order they first reported, which random
        interleaving shuffles.
        """
        groups = [rows for rows in self._repeated.values() if len(rows) > 1]
        self._repeated = {}
        if not groups:
            return
        table = Table(title="Median of repetitions")
        table.add_column("Benchmark", flex=True)
        for header in ("Reps", "Real", "± stddev", "CV", "CPU"):
            table.add_column(header, justify="right")
        for rows in groups:
            # JSON stores non-finite times as null. Each clock can be missing independently.
            real = [r["real_time"] for r in rows if r["real_time"] is not None]
            cpu = [r["cpu_time"] for r in rows if r["cpu_time"] is not None]
            mean = statistics.fmean(real) if real else None
            stddev = statistics.stdev(real) if len(real) > 1 else None
            table.add_row(
                rows[0]["name"],
                str(len(rows)),
                fmt_time(statistics.median(real) if real else None),
                fmt_time(stddev),
                f"{stddev / abs(mean):.2%}" if mean and stddev is not None else "-",
                fmt_time(statistics.median(cpu) if cpu else None),
            )
        self._term.print()
        for line in table.render(self._width, color=self._term.color):
            self._term.print(line)

    def _print_banner(self, context: dict[str, Any]) -> None:
        machine = context.get("context", {})
        scaling = machine.get("cpu_scaling_enabled")
        fields = {
            "cpu": machine.get("cpu_model") or "?",
            "cpus": machine.get("num_cpus", "?"),
            "scaling": "enabled" if scaling is True else "disabled" if scaling is False else "?",
        }
        color = self._term.color
        self._term.print(
            f"{sgr('mew', 'bold', enabled=color)} {sgr('·', 'dim', enabled=color)} "
            + " ".join(f"{k}={sgr(str(v), 'cyan', enabled=color)}" for k, v in fields.items())
        )

    def _join(self, cells: list[str]) -> str:
        """Pad the name on the right and the numbers on the left, to their columns."""
        widths = self._widths.values()
        padded = [
            cell.ljust(width) if i == 0 else cell.rjust(width)
            for i, (cell, width) in enumerate(zip(cells, widths, strict=True))
        ]
        return COL_SEP.join(padded)

    def _print_row(self, row: BenchmarkResult) -> None:
        width = self._widths["Benchmark"]
        color = self._term.color
        # Cut from the left, as the end of a name tells benchmarks apart.
        full_name = row["name"]
        name = truncate_left(full_name, width)

        # A skipped row has no timing, so its reason fills the timing columns.
        # Its lines wrap rather than truncate, as a cut path would no longer locate anything.
        if skip := row["skip"]:
            lead = name.ljust(width) + COL_SEP
            avail = max(10, self._width - len(lead))
            lines: list[str] = []
            for text in (skip["message"] or skip["reason"]).splitlines():
                body = text.lstrip(" ")
                pad = text[: len(text) - len(body)][: avail // 2]
                lines += textwrap.wrap(
                    body, avail, initial_indent=pad, subsequent_indent=pad, break_on_hyphens=False
                ) or [""]
            for i, line in enumerate(lines):
                prefix = " " * len(lead) if i else lead
                self._term.print(sgr(prefix + line, "dim", enabled=color))
            return

        real, cpu_time = fmt_time(row["real_time"]), fmt_time(row["cpu_time"])
        cells = [name, f"{row['iterations']:,}", real, cpu_time]
        if self._show_memory:
            mem = row.get("memory")
            cells.append(fmt_bytes(mem["peak_bytes"]) if mem else "-")
        self._term.print(self._join(cells))

        # A family case's own label is part of its name already.
        label = row["label"]
        details = [label] if label and f"[{label}]" not in full_name else []
        # Formatted like Google Benchmark's console, as `name=1.2Gi/s`.
        details += [
            f"{c['name']}={fmt_counter(c['value'], c.get('format'))}" for c in row["counters"]
        ]
        if self._show_cpu:
            details += _fmt_profile(row.get("cpu_profile"))
        for line in fill(details, self._width, indent="  ", hang="    ", sep=" · "):
            self._term.print(sgr(line, "dim", enabled=color))


class _Fanout(Reporter):
    """Pass every callback on to several reporters, in order, for ``run(reporter=[...])``.

    A callback that raises propagates before the reporters after it get the
    call. ``finalize()`` still reaches every reporter.

    Parameters
    ----------
    reporters : list[Reporter]
        The reporters, called in list order.
    """

    def __init__(self, reporters: list[Reporter]) -> None:
        self._reporters = list(reporters)

    def report_context(self, context: dict[str, Any]) -> None:
        for r in self._reporters:
            r.report_context(context)

    def report_results(self, results: list[BenchmarkResult]) -> None:
        for r in self._reporters:
            r.report_results(results)

    def finalize(self) -> None:
        """Finalize the reporters in order, even if one raises."""
        # ExitStack unwinds LIFO, so register in reverse to finalize in call order.
        with contextlib.ExitStack() as stack:
            for r in reversed(self._reporters):
                stack.callback(r.finalize)


__all__ = [
    "JSONLReporter",
    "JSONReporter",
    "Reporter",
    "RichReporter",
]
