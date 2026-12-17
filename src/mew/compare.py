"""Compare benchmark result files and print their differences."""

from __future__ import annotations

import math
import re
import sys
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mew._console import (
    Span,
    Table,
    Terminal,
    error,
    fill,
    fmt_bytes,
    fmt_counter,
    fmt_time,
    overflow,
    plural,
    sgr,
    truncate_right,
    warn,
)
from mew._paths import flatten, matches_glob, parse_where
from mew._registry import compile_name_filter
from mew._results import (
    MEMORY_METRICS,
    METRICS,
    SKEW_FIELDS,
    TIME_METRICS,
    Sample,
    counter_name,
    load_column,
    mannwhitney_p,
)
from mew.regressions import (
    BenchmarkVerdict,
    CounterRule,
    RegressionConfig,
    Verdict,
    _counter_direction,
)

__all__ = ["compare"]

# Widest first, as "auto" picks the first that fits.
LAYOUTS = ("auto", "full", "compact", "long")
FORMATS = ("rich", "markdown")

# Longer context values are cut with an ellipsis.
_CTX_VALUE_WIDTH = 40

# Measurements with a higher coefficient of variation are flagged as noisy.
_CV_UNRELIABLE = 0.25


def _ctx_value(value: Any) -> str:
    """A context value as a person reads it: ``true``, ``a, b``, not Python's repr."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "-"
    if isinstance(value, list | tuple):
        return ", ".join(_ctx_value(v) for v in value)
    return truncate_right(str(value), _CTX_VALUE_WIDTH)


def _ctx_fields(ctx: dict[str, Any], shown: dict[str, str]) -> dict[str, str]:
    """A column's provenance: how many runs it pooled, its run's name and date,
    and the context values asked for.

    An unnamed run goes by its date: a short id would not tell runs apart, as a
    UUIDv7's leading digits are its time to about a minute."""
    run = ctx.get("run") or {}
    fields = {
        "runs": str(ctx.get("runs", 1)),
        "run": run.get("name") or "",
        "date": str(run.get("date") or "")[:19].replace("T", " "),
    }
    return fields | shown


def _shown_context(columns: list[_Column], patterns: Sequence[str]) -> list[dict[str, str]]:
    """Per column, the context values ``patterns`` select, by path, in pattern order.

    A value is shown whether or not it differs between the columns: a small
    change flips many, so a reader names the few that matter.
    """
    flats = [flatten(c.context.get("context") or {}) for c in columns]
    order: dict[str, int] = {}
    for path in set().union(*flats):
        if (i := matches_glob(path, list(patterns))) is not None:
            order[path] = i
    for i, pattern in enumerate(patterns):
        if i not in order.values():
            warn(f"no context field matches {pattern!r}")
    paths = sorted(order, key=lambda p: (order[p], p))
    return [{p: _ctx_value(f[p]) if p in f else "" for p in paths} for f in flats]


def _context_lines(
    columns: list[_Column], shown: list[dict[str, str]], term: Terminal, *, markdown: bool = False
) -> None:
    """Print the columns' provenance, the widest of three forms that fits.

    A line per file, aligned, else a line per field, else each file's fields as
    ``key=value``, wrapped. Markdown always has a line per file. The run count
    shows only if a file pooled runs, and the name only if a run has one.
    """
    rows = {c.label: _ctx_fields(c.context, d) for c, d in zip(columns, shown, strict=True)}
    keys = list(dict.fromkeys(k for fields in rows.values() for k in fields))
    if all(f.get("runs", "1") == "1" for f in rows.values()):
        keys.remove("runs")
    if not any(f.get("run") for f in rows.values()):
        keys.remove("run")

    def cell(text: str) -> list[Span]:
        return [(text or "-", "dim")]

    by_file = Table()
    by_file.add_column("")
    for key in keys:
        by_file.add_column(key)
    for label, fields in rows.items():
        by_file.add_row(label, *(cell(fields.get(k, "")) for k in keys))
    if markdown:
        for line in by_file.markdown():
            term.print(line)
        return
    by_field = Table()
    by_field.add_column("")
    for label in rows:
        by_field.add_column(label)
    for key in keys:
        by_field.add_row(key, *(cell(fields.get(key, "")) for fields in rows.values()))
    for table in (by_file, by_field):
        if table.min_width() <= term.width:
            term.print(table)
            return
    for label, fields in rows.items():
        parts = [f"{label}:", *(f"{k}={fields[k]}" for k in keys if fields.get(k))]
        for line in fill(parts, term.width, indent="", hang="  ", sep=" "):
            term.print(sgr(line, "dim", enabled=term.color))


def _warn_absent(columns: list[_Column], names: set[str]) -> None:
    """Warn about the benchmarks in ``names`` a column lacks: skipped, with the reason
    its run gave, or missing altogether."""
    for c in columns:
        skipped = sorted(names & c.skipped.keys() - c.samples.keys())
        if skipped:
            why = {n: c.skipped[n].get("message") or c.skipped[n].get("reason") for n in skipped}
            shown = ", ".join(f"{n} ({why[n] or 'skipped'})" for n in skipped[:5])
            warn(f"skipped in {c.source}: {shown}{overflow(len(skipped), 5)}")
        missing = sorted(names - c.samples.keys() - c.skipped.keys())
        if missing:
            preview = ", ".join(missing[:5])
            extra = overflow(len(missing), 5)
            warn(f"{c.source}: missing {plural(len(missing), 'benchmark')}: {preview}{extra}")


def _warn_context_skew(columns: list[_Column]) -> None:
    """Warn when machine-level context differs across columns.

    The deltas then compare environments, not just code.
    """
    for fld in SKEW_FIELDS:
        values = {c.label: (c.context.get("context") or {}).get(fld) for c in columns if c.context}
        if len({v for v in values.values() if v is not None}) > 1:
            detail = ", ".join(f"{label}: {v}" for label, v in values.items())
            warn(f"result files differ in {fld}: {detail}")


def _fmt_value(sample: Sample, metric: str) -> str:
    if counter_name(metric) is not None:
        return fmt_counter(sample.value, sample.counter_format)
    if metric == "memory.allocations_per_iteration":  # fractional per-call count
        return f"{sample.value:,.1f}"
    if metric in MEMORY_METRICS:  # remaining memory metrics are byte-valued
        return fmt_bytes(int(sample.value))
    return fmt_time(sample.value)


# p-value threshold for the Mann-Whitney-U test.
_SIGNIFICANCE_ALPHA = 0.05


@dataclass(frozen=True, slots=True)
class _Comparison:
    delta: float
    #: None where a ratio means nothing, as for a counter that is negative on either side.
    speedup: float | None
    p_value: float | None


def _compare_samples(base: Sample, other: Sample, higher_is_better: bool | None) -> _Comparison:
    """Calculate a comparison independently of table layout and gating policy.

    The ratio is the improvement factor where the metric's direction is known
    (``base / other`` for lower-is-better metrics), else ``other / base``. It is
    ``None`` when either value is negative: such a counter has no true zero, and
    a ratio would jump sign where the values cross zero. The delta stays.
    """
    base_value, other_value = base.value, other.value
    if base_value:
        # A counter can be negative, and -10 -> -5 is a rise, not a fall.
        delta = (other_value - base_value) / abs(base_value)
    else:
        # A zero baseline must not mask a nonzero contender as unchanged.
        delta = math.copysign(math.inf, other_value) if other_value else 0.0
    lower = higher_is_better is False
    num, den = (base_value, other_value) if lower else (other_value, base_value)
    # Fewer than 2 repetitions per side leave the Mann-Whitney test nothing to rank.
    p_value: float | None = None
    if len(base.values) >= 2 and len(other.values) >= 2:
        p_value = mannwhitney_p(list(base.values), list(other.values))
    if base_value < 0 or other_value < 0:
        speedup = None
    elif den:
        speedup = num / den
    else:
        # 0 vs 0 (e.g. allocation-free bodies) is unchanged, not infinitely faster.
        speedup = 1.0 if not num else math.inf
    return _Comparison(delta=delta, speedup=speedup, p_value=p_value)


def _fmt_delta(
    delta: float, *, higher_is_better: bool | None = False, precision: int = 2
) -> tuple[str, str]:
    pct = delta * 100.0
    text = f"{pct:+.{precision}f}%" if math.isfinite(pct) else "+∞%" if pct > 0 else "-∞%"
    if higher_is_better is None:  # a counter without a direction is neither good nor bad
        return text, ""
    # +20% throughput is green, +20% time is red.
    worse = -delta if higher_is_better else delta
    style = "green" if worse < 0 else "red" if worse > 0 else ""
    return text, style


def _value_cell(sample: Sample, metric: str) -> str | list[Span]:
    """The value and its repetitions' spread, ``±N%`` of their mean: dim, or red with
    ``(!)`` when they scatter too much to trust the value."""
    value = _fmt_value(sample, metric)
    cv = sample.cv
    if cv is None:  # a single repetition has no spread
        return value
    pct = cv * 100.0
    spread = f" ±{pct:.1f}%" if pct < 10 else f" ±{pct:.0f}%"
    if cv < _CV_UNRELIABLE:
        return [(value, None), (spread, "dim")]
    return [(value, None), (spread + " (!)", "red")]


@dataclass(slots=True)
class _Column:
    """One comparison column: a result file, all of its runs as one sample.

    ``source``, its path, identifies the column in warnings. ``label`` heads its
    table column. ``skipped`` maps the benchmarks the file has only as skipped
    to their ``skip`` blocks.
    """

    source: str
    label: str
    samples: dict[str, Sample]
    context: dict[str, Any]
    skipped: dict[str, dict[str, Any]] = field(default_factory=dict)


def _file_and_run(spec: str | Path) -> tuple[Path, str | None]:
    """Split ``file@run`` into the file and a prefix of a run's id.

    A path that exists, ``@`` and all, is a file, and so is one without ``@``.
    """
    path = Path(spec)
    file, at, run = str(spec).rpartition("@")
    if not at or not run or path.exists():
        return path, None
    return Path(file), run


def _shared_file_prefix(names: Collection[str]) -> str:
    """The ``path.py::`` every name starts with, or ``""`` if they don't share one."""
    prefixes = {n.split("::", 1)[0] + "::" if "::" in n else "" for n in names}
    return prefixes.pop() if len(prefixes) == 1 else ""


def _title(prefix: str, metric: str, baseline: str, width: int) -> str:
    """The table's title, naming the shared file if any, within ``width``.

    A long path loses leading directories, then the file name: the metric and
    baseline always show.
    """
    tail = f" ({metric}, baseline {baseline})"
    if path := prefix.removesuffix("::"):
        parts = path.split("/")
        shortened = ("…/" + "/".join(parts[i:]) for i in range(1, len(parts)) if parts[i] != "..")
        for shown in (path, *shortened):
            if len(title := f"Comparison of {shown}{tail}") <= width:
                return title
    return f"Comparison{tail}"


def _summary(firsts: list[_Cmp], *, metric: str, higher_is_better: bool | None) -> str:
    """One line on the first file against the baseline: what changed significantly.

    Benchmarks whose code changed are counted apart, since their deltas compare
    different code.
    """
    new_code = sum(c.new_code for c in firsts)
    compared = [c for c in firsts if not c.new_code]
    tail = f", {new_code} with changed code (≠)" if new_code else ""
    if not compared:
        return f"nothing else to compare{tail}" if new_code else "nothing to compare"
    if all(c.significant is None for c in compared):
        return f"{len(compared)} compared, no significance test (needs 2+ repetitions a side){tail}"
    changed = [c.result.delta for c in compared if c.significant]
    rest = len(compared) - len(changed)
    if higher_is_better is None:
        return f"{len(changed)} changed significantly, {rest} not{tail}"
    worse, better = ("slower", "faster") if metric in TIME_METRICS else ("worse", "better")
    n_worse = sum(1 for d in changed if (d < 0 if higher_is_better else d > 0))
    return (
        f"{n_worse} {worse}, {len(changed) - n_worse} {better}, "
        f"{rest} not significantly different{tail}"
    )


def _regression_panel(
    verdicts: list[BenchmarkVerdict], *, default_threshold: float, markdown: bool = False
) -> tuple[str, int]:
    """Format the regression panel and compute the exit code.

    Parameters
    ----------
    verdicts : list of BenchmarkVerdict
        One entry per gated benchmark in display order.
    default_threshold : float
        Threshold shown in the panel heading.
    markdown : bool, default False
        Format the verdicts as a Markdown list, with names as code spans.

    Returns
    -------
    (text, exit_code) : tuple[str, int]
        Panel body (empty if nothing to report) and the exit code.
        ``exit_code`` is 3 if any verdict is :attr:`Verdict.REGRESSED` or
        :attr:`Verdict.FAILED`, else 0.
    """
    regressed = [v for v in verdicts if v.verdict is Verdict.REGRESSED]
    allowed_over = [v for v in verdicts if v.verdict is Verdict.ALLOWED_OVER]
    changed = [v for v in verdicts if v.verdict is Verdict.CHANGED]
    failed = [v for v in verdicts if v.verdict is Verdict.FAILED]
    if not (regressed or allowed_over or changed or failed):
        return "", 0

    # A mark, a name and the details of each verdict.
    items: list[tuple[str, str, list[str]]] = []
    for v in regressed:
        details = [f"{v.delta_pct:+.2f}%"]
        if v.rule is not None:
            # A stricter rule failed it, not the threshold in the heading.
            details.append(f"(rule: {v.rule.threshold:.1f}% threshold, {v.rule.reason})")
        items.append(("❌", v.name, details))
    items += [("❌", v.name, ["failed"]) for v in failed]
    for v in allowed_over:
        assert v.rule is not None
        t = v.rule.threshold
        limit = "no threshold" if math.isinf(t) else f"{t:.1f}% threshold"
        details = [f"{v.delta_pct:+.2f}%", f"(allowlisted: {limit}, {v.rule.reason})"]
        items.append(("⚠️ ", v.name, details))
    items += [
        ("≠ ", v.name, [f"{v.delta_pct:+.2f}%", "(code changed, not gated)"]) for v in changed
    ]

    lines = [f"Regressions (threshold +{default_threshold:.1f}%):"]
    if markdown:
        lines.append("")
        lines += [f"- {mark.strip()} `{name}` {' '.join(details)}" for mark, name, details in items]
    else:
        lines += [f"  {mark} {name}   {'   '.join(details)}" for mark, name, details in items]

    summary = f"{plural(len(regressed), 'regression')}, {len(allowed_over)} over-but-allowed."
    if changed:
        summary = f"{summary[:-1]}, {len(changed)} changed."
    if failed:
        summary = f"{summary[:-1]}, {len(failed)} failed."
    lines.append("")
    lines.append(summary)
    # 3 keeps a failed gate apart from 1 (nothing to compare) and 2 (usage errors).
    return "\n".join(lines), (3 if regressed or failed else 0)


@dataclass(frozen=True, slots=True)
class _Cmp:
    """One file's sample of a benchmark, compared against the baseline's."""

    sample: Sample
    result: _Comparison
    #: None without a significance test, which needs 2 repetitions per side.
    significant: bool | None
    #: Whether its version differs from the baseline's, so the delta compares different code.
    new_code: bool = False


@dataclass(frozen=True, slots=True)
class _Row:
    """A benchmark's row: the baseline's sample and each other file's, None where missing."""

    name: str
    #: ``name`` without the file prefix the table's title names.
    shown: str
    base: Sample
    others: list[_Cmp | None]

    @property
    def first(self) -> _Cmp:
        """The first file's comparison, which every row has: rows are the benchmarks
        the baseline and the first file share."""
        assert self.others[0] is not None
        return self.others[0]


def _compare_rows(
    columns: list[_Column], names: Collection[str], *, prefix: str, higher_is_better: bool | None
) -> list[_Row]:
    """A row per benchmark in ``names``, by name: each other column's sample against
    the baseline's."""
    rows = []
    for name in sorted(names):
        base = columns[0].samples[name]
        others: list[_Cmp | None] = []
        for c in columns[1:]:
            if (s := c.samples.get(name)) is None:
                others.append(None)
                continue
            result = _compare_samples(base, s, higher_is_better)
            significant = None if result.p_value is None else result.p_value < _SIGNIFICANCE_ALPHA
            # Rows without a version can't tell.
            changed = bool(base.versions and s.versions and base.versions != s.versions)
            others.append(_Cmp(s, result, significant, new_code=changed))
        rows.append(_Row(name, name.removeprefix(prefix), base, others))
    return rows


def _verdicts(
    rows: list[_Row], regressions: RegressionConfig, *, higher_is_better: bool | None
) -> list[BenchmarkVerdict]:
    """The gate's verdict on each row's first file against the baseline."""
    verdicts = []
    for r in rows:
        delta_pct = r.first.result.delta * 100.0
        if r.first.new_code:  # a gate would judge the new code against the old
            verdicts.append(BenchmarkVerdict(r.name, delta_pct, Verdict.CHANGED, None))
        else:  # compare() refuses a gate without a direction
            verdicts.append(
                regressions.evaluate(r.name, delta_pct, higher_is_better=bool(higher_is_better))
            )
    return verdicts


def _failures(
    base: _Column, other: _Column, names: set[str], regressions: RegressionConfig
) -> list[BenchmarkVerdict]:
    """A verdict on each benchmark in ``names`` that ``base`` measured and that failed in
    ``other``, unless a rule exempts it."""
    verdicts = []
    for name in sorted(names & base.samples.keys() & other.skipped.keys()):
        if other.skipped[name].get("reason") != "error":  # skipped on purpose
            continue
        rule = regressions.find_rule(name)
        if rule is None or not math.isinf(rule.threshold):
            verdicts.append(BenchmarkVerdict(name, math.nan, Verdict.FAILED, rule))
    return verdicts


def _ratio_text(result: _Comparison) -> str:
    return "—" if result.speedup is None else f"×{result.speedup:.3f}"


def _delta_cell(c: _Cmp, higher_is_better: bool | None) -> list[Span]:
    cell: list[Span] = [_fmt_delta(c.result.delta, higher_is_better=higher_is_better)]
    if c.significant:
        cell.append((" (signif.)", "bold"))
    if c.new_code:
        cell.append((" ≠", "yellow"))
    return cell


def _full_table(
    title: str,
    labels: list[str],
    rows: list[_Row],
    *,
    metric: str,
    higher_is_better: bool | None,
    ratio_label: str,
) -> Table:
    """Every file's value, delta and ratio side by side: about 37 columns a file."""
    table = Table(title=title)
    table.add_column("Benchmark", flex=True)
    table.add_column(labels[0], justify="right")
    for lbl in labels[1:]:
        table.add_column(lbl, justify="right")
        table.add_column("Δ%", justify="right")
        table.add_column(ratio_label, justify="right")
    for r in rows:
        cells: list[Any] = [r.shown, _value_cell(r.base, metric)]
        for c in r.others:
            if c is None:
                cells.extend(["-"] * 3)
                continue
            cells.append(_value_cell(c.sample, metric))
            cells.append(_delta_cell(c, higher_is_better))
            cells.append(_ratio_text(c.result))
        table.add_row(*cells)
    return table


def _compact_cell(c: _Cmp, *, higher_is_better: bool | None) -> list[Span]:
    """A file's delta in one short cell.

    A significant change is colored and marked ``▲`` or ``▼``, the way the shown
    number moved. One that isn't is dim. Without a test the cell is colored as
    in the full table. A spread too wide to trust adds a red ``(!)``.
    """
    text, style = _fmt_delta(c.result.delta, higher_is_better=higher_is_better, precision=1)
    up = c.result.delta > 0
    if c.significant is False:
        style = "dim"
    cell: list[Span] = [(text, style or None)]
    if c.significant:
        cell.append(("▲" if up else "▼", style or None))
    if c.sample.cv is not None and c.sample.cv >= _CV_UNRELIABLE:
        cell.append((" (!)", "red"))
    if c.new_code:
        cell.append((" ≠", "yellow"))
    return cell


def _compact_table(
    title: str,
    labels: list[str],
    rows: list[_Row],
    *,
    metric: str,
    higher_is_better: bool | None,
) -> Table:
    """The baseline's values, then one cell a file: about 9 columns a file.

    The title names the metric and each cell its unit, so there is no ratio label.
    """
    table = Table(title=title)
    table.add_column("Benchmark", flex=True)
    table.add_column(labels[0], justify="right")
    for lbl in labels[1:]:
        table.add_column(lbl, justify="right")
    for r in rows:
        cells: list[Any] = [r.shown, _value_cell(r.base, metric)]
        cells += [
            "-" if c is None else _compact_cell(c, higher_is_better=higher_is_better)
            for c in r.others
        ]
        table.add_row(*cells)
    return table


def _long_table(
    title: str,
    labels: list[str],
    rows: list[_Row],
    *,
    metric: str,
    higher_is_better: bool | None,
    ratio_label: str,
) -> Table:
    """A line per benchmark and file, the full table's figures: as wide for any count."""
    table = Table(title=title)
    table.add_column("Benchmark", flex=True)
    table.add_column("File")
    table.add_column("Value", justify="right")
    table.add_column("Δ%", justify="right")
    table.add_column(ratio_label, justify="right")
    for r in rows:
        table.add_row(r.shown, labels[0], _value_cell(r.base, metric), "", "")
        for lbl, c in zip(labels[1:], r.others, strict=True):
            if c is None:
                table.add_row("", lbl, "-", "-", "-")
            else:
                table.add_row(
                    "",
                    lbl,
                    _value_cell(c.sample, metric),
                    _delta_cell(c, higher_is_better),
                    _ratio_text(c.result),
                )
    return table


def _render(
    columns: list[_Column],
    *,
    metric: str,
    pattern: re.Pattern[str] | None,
    regressions: RegressionConfig | None,
    terminal: Terminal | None,
    higher_is_better: bool | None,
    layout: str = "auto",
    show_context: Sequence[str] = (),
    markdown: bool = False,
) -> int:
    """Compare the first column against the rest and render the table.

    Column-shaped on purpose: anything producing labelled sample sets with contexts
    (files, or anything else) compares the same way. ``higher_is_better``
    is the metric's direction. ``None`` leaves deltas uncolored and can't be gated.
    Markdown renders the full layout, and the gate's verdicts join the document.
    """
    counter = counter_name(metric)
    all_names: set[str] = set().union(*(c.samples.keys() for c in columns))
    if pattern is not None:
        all_names = {n for n in all_names if pattern.search(n)}
        if not all_names:
            error(f"no benchmarks match {pattern.pattern!r}")
            return 1

    # Rows are what the baseline and the candidate share, gated or not.
    # A benchmark missing from an extra column, such as an older run, shows dashes there.
    shared = all_names.intersection(columns[0].samples, columns[1].samples)
    failures = _failures(columns[0], columns[1], all_names, regressions) if regressions else []
    if not shared and failures and regressions is not None:
        return _print_gate(failures, regressions, terminal or Terminal(), markdown)
    if not shared:
        what = "benchmarks" if metric in TIME_METRICS else f"benchmarks with {metric}"
        msg = f"no {what} in both {columns[0].source} and {columns[1].source}"
        if metric in MEMORY_METRICS:
            msg += "\nhint: memory metrics need --memory-profiler memray"
        elif counter is not None:
            msg += "\nhint: benchmarks set counters with state.set_counter()"
        error(msg)
        return 1

    _warn_absent(columns, all_names)
    _warn_context_skew(columns)
    shown = _shown_context(columns, show_context)
    term = terminal or Terminal()
    if any(c.context for c in columns):
        _context_lines(columns, shown, term, markdown=markdown)
        term.print("")

    # Benchmarks from one file share its `path.py::` prefix, so only the title shows it.
    prefix = _shared_file_prefix(shared)
    labels = [c.label for c in columns]
    # Markdown wraps, so its title keeps the whole path.
    title = _title(prefix, metric, labels[0], sys.maxsize if markdown else term.width)

    rows = _compare_rows(columns, shared, prefix=prefix, higher_is_better=higher_is_better)

    # Less memory or a smaller counter isn't "faster".
    ratio_label = "ratio" if metric in MEMORY_METRICS or counter is not None else "speedup"
    hib = higher_is_better
    tables = {
        "full": _full_table(
            title, labels, rows, metric=metric, higher_is_better=hib, ratio_label=ratio_label
        ),
        "compact": _compact_table(title, labels, rows, metric=metric, higher_is_better=hib),
        "long": _long_table(
            title, labels, rows, metric=metric, higher_is_better=hib, ratio_label=ratio_label
        ),
    }
    summary = _summary([r.first for r in rows], metric=metric, higher_is_better=higher_is_better)
    summary = f"{labels[1]} against {labels[0]}: {summary}"
    note = None
    if any(c is not None and c.new_code for r in rows for c in r.others):
        note = "≠ the version differs from the baseline's: the delta compares changed code"
    if markdown:
        for line in [*tables["full"].markdown(), "", summary]:
            term.print(line)
        if note:
            term.print("")
            term.print(note)
    else:
        if layout == "auto":
            # "long" grows down rather than across, so it is the last resort.
            fits = (t for t in tables.values() if t.min_width() <= term.width)
            table = next(fits, tables["long"])
        else:
            table = tables[layout]
        term.print(table)
        term.print(sgr(summary, "dim", enabled=term.color))
        if note:
            term.print(sgr(note, "dim", enabled=term.color))

    if regressions is not None:
        failed = {v.name for v in failures}
        measured = [r for r in rows if r.name not in failed]
        verdicts = _verdicts(measured, regressions, higher_is_better=higher_is_better)
        return _print_gate(verdicts + failures, regressions, term, markdown)
    return 0


def _print_gate(
    verdicts: list[BenchmarkVerdict], config: RegressionConfig, term: Terminal, markdown: bool
) -> int:
    text, code = _regression_panel(
        verdicts, default_threshold=config.default_threshold, markdown=markdown
    )
    if text and markdown:
        term.print("")
        term.print(text)
    elif text:
        print(text, file=sys.stderr)
    return code


def compare(
    files: Sequence[str | Path],
    *,
    metric: str = "real_time",
    pattern: str | None = None,
    literal: bool = False,
    regressions: RegressionConfig | None = None,
    counters: Iterable[CounterRule] = (),
    layout: str = "auto",
    format: str = "rich",
    show_context: Sequence[str] = (),
    where: Mapping[str, str] | None = None,
    terminal: Terminal | None = None,
) -> int:
    """Print a table comparing result files against the first one, the baseline.

    Each value shows its repetitions' spread, ``±N%`` of their mean. Each other
    file's column shows its value, the delta and the speedup. The rows are the
    benchmarks the baseline and the second file share. Another file that lacks
    one shows dashes in its row. A line under the table sums up the second file
    against the baseline.

    Parameters
    ----------
    files : Sequence[str or Path]
        JSON, JSONL or gzipped JSONL result files, the baseline first.
        ``compare(["base.json", "head.json"])`` compares head against base. A
        file is one sample, so the runs appended to it pool as repetitions,
        with a warning when they differ in machine, interpreter, mew version
        or commit. ``file@id`` is the one run of ``file`` whose id starts with
        ``id``, as ``mew log`` shows it, so two runs of an archive compare as
        ``["history.jsonl@01a2329", "history.jsonl@01a2331"]``.
    metric : str, default "real_time"
        ``"real_time"``, ``"cpu_time"``, or, for results with
        memory figures, ``"memory.peak_bytes"`` or
        ``"memory.allocations_per_iteration"``. The latter compares
        implementations of different speed. ``"counters.<name>"`` compares the
        counter ``<name>``, such as ``"counters.items_per_second"``, in the
        direction ``counters`` gives it. Without one, the delta is neither
        good nor bad, and the counter can't be gated on.
    pattern : str, optional
        Regex searched for in benchmark names.
    literal : bool, default False
        Match ``pattern`` as plain text, so that a ``name[label]``'s brackets match themselves.
    regressions : RegressionConfig, optional
        Gate the second file against the baseline, and print a regression panel.
        A benchmark that the baseline measured and that failed in the second file
        fails the gate even if another repetition succeeded. A missing benchmark
        or an intentional skip only produces a warning.
    counters : Iterable[CounterRule], default ()
        Which direction is an improvement per counter, as ``[[tool.mew.counters]]``
        configures it. The first matching rule wins. Without one, only
        ``items_per_second`` and ``bytes_per_second`` have a direction, in which
        higher is better.
    layout : {"auto", "full", "compact", "long"}, default "auto"
        ``"full"`` shows each file's value, delta and ratio. ``"compact"`` shows
        one cell per file, its delta marked ``▲`` or ``▼`` where significant
        and dim where not. ``"long"`` gives each file its own line under each
        benchmark. ``"auto"`` picks the first of these that fits the width.
    format : {"rich", "markdown"}, default "rich"
        ``"markdown"`` writes GitHub-flavored Markdown for a PR comment or CI summary.
        It includes the context table, full results table and summary.
        Regression verdicts appear inline instead of on standard error.
        It ignores ``layout``.
    show_context : Sequence[str], default ()
        Context fields to show above the table, by path or glob, such as
        ``"vcs.commit"`` or ``"jax.*"``. A path selects every field below it.
        Without one, only each file's run name, date and run count show.
    where : Mapping[str, str], optional
        Compare only the rows these conditions match in every file, as
        :func:`mew.results.read_results` takes them.
    terminal : mew.Terminal, optional
        Where to print. The default is stdout.

    Returns
    -------
    int
        ``0``, or ``1`` when the baseline and the second file share no
        benchmark, or ``3`` when the regression gate fails.

    Raises
    ------
    ValueError
        If an argument, such as ``pattern`` or a ``where`` path, is invalid,
        if no row of a file matches ``where``, if a ``file@id`` names no run
        or several, if a file is not a
        mew result file or holds no measurements, or if ``regressions`` gates
        on a counter without a direction.
    OSError
        If a file can't be read, :class:`FileNotFoundError` if it doesn't exist.
    """
    counter = counter_name(metric)
    if metric not in METRICS and counter is None:
        raise ValueError(
            f"unknown metric {metric!r}\nhint: use {', '.join(sorted(METRICS))} or counters.<name>"
        )
    # Lower is better for times and memory.
    higher_is_better = False if counter is None else _counter_direction(counters, counter)
    if regressions is not None and higher_is_better is None:
        # A gate that skipped the counter would pass without checking anything.
        raise ValueError(
            f"{metric}: no direction to gate on\n"
            "hint: add a [[tool.mew.counters]] rule with higher-is-better"
        )
    conditions = parse_where(where)
    if layout not in LAYOUTS:
        raise ValueError(f"unknown layout {layout!r}\nhint: use {', '.join(LAYOUTS)}")
    if format not in FORMATS:
        raise ValueError(f"unknown format {format!r}\nhint: use {', '.join(FORMATS)}")
    name_filter = compile_name_filter(pattern, literal=literal) if pattern else None

    if len(files) < 2:
        raise ValueError(f"expected at least two result files, got {len(files)}")
    specs = [_file_and_run(f) for f in files]
    shorts = [path.stem + (f"@{run}" if run else "") for path, run in specs]
    counts = Counter(shorts)

    columns = []
    for (path, run), short in zip(specs, shorts, strict=True):  # the baseline first
        source = f"{path}@{run}" if run else str(path)
        selected = conditions if run is None else [*conditions, (("run", "id"), f"{run}*")]
        samples, ctx, skipped = load_column(
            path, metric, selected, gated_candidate=regressions is not None and len(columns) == 1
        )
        if run is not None and (runs := ctx.get("runs", 1)) > 1:
            raise ValueError(
                f"{source}: {runs} runs have an id starting with {run!r}\n"
                f"hint: mew log {path} lists their ids"
            )
        columns.append(
            _Column(
                source=source,
                # Files that share a stem are told apart by their full path.
                label=source if counts[short] > 1 else short,
                samples=samples,
                context=ctx,
                skipped=skipped,
            )
        )
    return _render(
        columns,
        metric=metric,
        pattern=name_filter,
        regressions=regressions,
        terminal=terminal,
        higher_is_better=higher_is_better,
        layout=layout,
        show_context=show_context,
        markdown=format == "markdown",
    )
