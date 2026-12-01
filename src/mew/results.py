"""Read result files: their rows as stored, and a summary of each run in them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from mew._paths import parse_where
from mew._results import _group_by_run, _is_measurement_row, _run_block, read_rows
from mew._typing import BenchmarkResult

__all__ = ["RunSummary", "read_results", "run_summaries"]


@dataclass(frozen=True, slots=True)
class RunSummary:
    """A summary of one run in a result file.

    Attributes
    ----------
    id : str or None
        The run's time-ordered id.
    date : str or None
        When the run started, in ISO 8601.
    name : str or None
        Its name, from :func:`mew.run`'s ``run_name``.
    benchmarks : int
        Distinct benchmarks it measured, without skipped rows.
    rows : int
        Rows it stored, of every kind.
    """

    id: str | None
    date: str | None
    name: str | None
    benchmarks: int
    rows: int


def run_summaries(path: str | Path, *, where: Mapping[str, str] | None = None) -> list[RunSummary]:
    """Summarize every run in a result file, newest first.

    ``rows`` counts every stored row of the run, and ``benchmarks`` the
    distinct measured benchmarks, without skipped rows.

    Parameters
    ----------
    path : str or Path
        Result file to read: ``.json``, ``.jsonl``, or ``.jsonl.gz``.
    where : Mapping[str, str], optional
        Summarize only the rows these conditions match, as :func:`read_results`
        takes them. A run none of whose rows match is left out.

    Returns
    -------
    list[RunSummary]
        One summary per run. Runs with the same date are ordered by their
        time-ordered id.

    Raises
    ------
    ValueError
        If the file has another extension or is not a mew result file, if a
        ``where`` path is malformed, or if no row matches ``where``.
    OSError
        If the file can't be read, :class:`FileNotFoundError` if it doesn't exist.
    """
    path = Path(path)
    by_run = _group_by_run(read_rows(path, parse_where(where)))
    out: list[RunSummary] = []
    for (date, run_id), run_rows in reversed(by_run.items()):
        measured = {r["name"] for r in run_rows if _is_measurement_row(r)}
        out.append(
            RunSummary(
                id=run_id or None,
                date=date or None,
                name=_run_block(run_rows[0]).get("name"),
                benchmarks=len(measured),
                rows=len(run_rows),
            )
        )
    return out


def read_results(
    path: str | Path, *, where: Mapping[str, str] | None = None
) -> list[BenchmarkResult]:
    """Read result rows in file order.

    Accepts JSON, JSONL, and gzip-compressed results. Every row carries its own
    ``run`` and ``context``.

    Parameters
    ----------
    path : str or Path
        Result file to read.
    where : Mapping[str, str], optional
        Read only the rows whose value at each path matches its glob, such as
        ``{"context.vcs.commit": "abc*", "run.name": "nightly"}``. A dot
        nests, and a key holding a dot is quoted: ``'context."a.b"'``. A
        string matches as it is, and a number, boolean or null as JSON writes
        it. A path that is missing or holds a list or mapping doesn't match.

    Returns
    -------
    list[BenchmarkResult]
        Stored rows, including skipped rows.

    Raises
    ------
    ValueError
        If the file has another extension or is not a mew result file, if a
        ``where`` path is malformed, or if no row matches ``where``.
    OSError
        If the file can't be read, :class:`FileNotFoundError` if it doesn't exist.
    """
    path = Path(path)
    return cast("list[BenchmarkResult]", read_rows(path, parse_where(where)))
