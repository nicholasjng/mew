"""Shared test helpers: result-file builders, a capture terminal, a capture reporter.

The row/write_* builders keep the on-disk result-file shape in one place.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import mew
from mew._console import Terminal
from mew._registry import Entry, Family


def python_env() -> dict[str, str]:
    """Use the same encoding at both ends of a redirected Python stream."""
    return {**os.environ, "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"}


def run_python(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run the current interpreter with a deadline independent of the code under test."""
    return subprocess.run(
        [sys.executable, *args],
        cwd=cwd,
        env=python_env(),
        capture_output=True,
        encoding="utf-8",
        timeout=15,
    )


class Console(Terminal):
    """A capture terminal: renders into a buffer, color off."""

    def __init__(self, *, width: int = 80) -> None:
        self._buf = io.StringIO()
        super().__init__(file=self._buf, width=width, color=False)

    def export_text(self) -> str:
        return self._buf.getvalue()


class Capture(mew.Reporter):
    """Minimal reporter that records context, rows, and the finalize call."""

    def __init__(self) -> None:
        self.context: dict[str, Any] | None = None
        self.runs: list[Any] = []
        self.finalized = False

    def report_context(self, context: dict[str, Any]) -> None:
        self.context = context

    def report_results(self, runs: list[Any]) -> None:
        self.runs.extend(runs)

    def finalize(self) -> None:
        self.finalized = True


#: Flat kwargs the tests spell, mapped into the row's `run` block.
_RUN_KEYS = {"run_id": "id", "run_name": "name", "date": "date"}


def family(name: str, labels: list[str], **kwargs: Any) -> Entry:
    """A family's entry with one case per label, none of which does anything."""
    cases = Family(labels, [{} for _ in labels], lambda state, case: None)
    return Entry(name=name, fn=lambda s: None, _family=cases, **kwargs)


def row(name: str, real_time: float, **extra: Any) -> dict:
    """A minimal per-repetition result row, as mew's sinks write it.

    Run identity and provenance are spelled flat here (``run_id=``,
    ``custom=``) and folded into the stamped ``run`` /
    ``context`` blocks, so a test reads as one row rather than nested literals.
    """
    run = {dst: extra.pop(src) for src, dst in _RUN_KEYS.items() if src in extra}
    context = extra.pop("custom", None)
    # `skipped=True` for a skipped benchmark's row, as Google Benchmark's own term.
    skip = {"reason": "skipped", "message": ""} if extra.pop("skipped", False) else None
    out: dict[str, Any] = {
        "schema": "v1",
        "name": name,
        "version": None,
        "params": {},
        "repetition": 0,
        "repetitions": 1,
        "threads": 1,
        "iterations": 1000,
        "real_time": real_time,  # in nanoseconds
        "cpu_time": real_time,
        "label": "",
        "skip": skip,
        "counters": [],
    }
    if run:
        out["run"] = run
    if context is not None:
        out["context"] = context
    return {**out, **extra}


def counter_row(name: str, counter: str, value: float, **record: Any) -> dict:
    """A row with the counter ``counter`` (plus ``record`` fields such as ``format``).

    Another counter sorts first, as mew's reporter writes them by name, so a
    lookup has to pick ``counter`` by name.
    """
    counters = [{"name": "aaa", "value": 1.0}, {"name": counter, "value": float(value), **record}]
    return row(name, 1.0, counters=counters)


def _stamp(context: dict | None) -> dict:
    return {k: v for k, v in (context or {}).items() if k in ("run", "context")}


def write_json(path: Path, benches: list[dict], context: dict | None = None) -> None:
    """Write a single-document JSON result file (the JSONReporter shape).

    ``context``'s ``run`` / ``context`` blocks are stamped onto rows that lack them.
    """
    stamp = _stamp(context)
    doc = {"benchmarks": [{**stamp, **b} for b in benches]}
    path.write_text(json.dumps(doc))


def write_jsonl(path: Path, benches: list[dict], context: dict | None = None) -> None:
    """Write a JSONL result file: one self-contained row per line.

    ``context`` plays the role of the JSON document's file-level block: its
    ``run`` / ``context`` keys are stamped onto rows that lack them.
    """
    stamp = _stamp(context)
    text = "".join(json.dumps({**stamp, **b}) + "\n" for b in benches)
    if path.name.endswith(".gz"):
        with gzip.open(path, "wt") as fh:
            fh.write(text)
    else:
        path.write_text(text)


def write_pair(
    tmp_path: Path,
    *,
    other: list[dict],
    base: list[dict],
    other_context: dict | None = None,
    base_context: dict | None = None,
    suffix: str = ".json",
) -> tuple[Path, Path]:
    """Write an ``(other, base)`` result-file pair for two-file compare tests.

    Returned as ``(other, base)``; ``compare([base, other])`` takes them baseline
    first.
    """
    writer = write_jsonl if suffix.startswith(".jsonl") else write_json
    other_path = tmp_path / f"other{suffix}"
    base_path = tmp_path / f"base{suffix}"
    writer(other_path, other, context=other_context)
    writer(base_path, base, context=base_context)
    return other_path, base_path


# Let calibration adapt the sampling workload to the interpreter.
SAMPLE_TIME = "0.1s"


def sample_work() -> int:
    # Self time must land in `sample_work` itself, so loop in Python rather than
    # deferring to a C builtin like sum().
    total = 0
    for i in range(20_000):
        total += i
    return total


def fail_in_helper():
    raise ValueError("invalid input")
