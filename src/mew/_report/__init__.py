"""``mew report``: a self-contained HTML page of a result archive's history.

Python reduces the archive to one JSON blob: per machine, metric, benchmark and
point, the median of the repetitions and their range, plus the steps, each
benchmark's noise and a suite index. The page draws it with uPlot, inlined
(MIT, ``licenses/uplot.txt``), and holds the blob gzipped.

A point is the clean runs of one commit, pooled, or one dirty or commit-less run.
In a repository, points follow the first-parent history of a revision rather
than run dates, so runs backfilled at old commits land where their code belongs,
and a step names the commits between the points around it.
"""

from __future__ import annotations

import base64
import bisect
import gzip
import html
import itertools
import json
import math
import re
import shutil
import statistics
import time
import tomllib
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any, cast

from mew._machine import _command_output
from mew._paths import Where, parse_where
from mew._results import (
    MEMORY_METRICS,
    ROW_STAMP_FIELDS,
    iter_rows,
    run_key,
)
from mew.config import Config
from mew.regressions import CounterRule, RegressionConfig, Verdict, _counter_direction

MEMORY_LABELS = {
    "peak_bytes": ("Peak memory", "bytes"),
    "allocations_per_iteration": ("Allocations per iteration", "count"),
}
MEMORY_FIELDS = sorted(m.partition(".")[2] for m in MEMORY_METRICS)

# Medians of WINDOW points on each side differ by the threshold and NOISE_K times the noise.
# Every point must also be past every other.
# For 5 against 5 that is an exact Mann-Whitney p < 0.01, with ties or without.
# mannwhitney_p() approximates p where points tie, and misses such steps.
# Medians of 5 differ with a standard error of about 0.76 noise, so 2x noise is about 2.6 errors.
# 3x would only find steps of 6% on a typical +-2% CI runner.
WINDOW, NOISE_K = 5, 2


def _values(row: Mapping[str, Any]) -> Iterator[tuple[str, Any]]:
    """A row's metrics as ``(key, value)``, only those it has: faster than a lookup per metric."""
    yield "real_time", row.get("real_time")
    yield "cpu_time", row.get("cpu_time")
    for c in _counters(row):
        yield f"counters.{c['name']}", c.get("value")
    if isinstance(mem := row.get("memory"), dict):
        for f in MEMORY_FIELDS:
            yield f"memory.{f}", mem.get(f)


def _counters(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A row's counter records, without any that aren't a record with a name."""
    counters = row.get("counters")
    if not isinstance(counters, list):
        return []
    return [c for c in counters if isinstance(c, dict) and isinstance(c.get("name"), str)]


def _band(meds: list[float | None], ends: list[float | None]) -> list[int | None]:
    """Each band end as per-mille of its median away from it, which gzips far better
    than the absolute value. The page turns it back."""
    return [
        None if m is None or e is None else (round(abs(e - m) / abs(m) * 1000) if m else 0)
        for m, e in zip(meds, ends, strict=True)
    ]


def _sig(v: float | None) -> float | None:
    """``v`` to 4 significant digits, which keeps the blob small."""
    return None if v is None else float(f"{v:.4g}")


# sys.platform's names, as people know them.
_OS_NAMES = {"linux": "Linux", "darwin": "macOS", "win32": "Windows"}


def machine_label(ctx: Mapping[str, Any]) -> str:
    """Machine and interpreter: the context results shouldn't be pooled across.

    The OS counts, as CI runners of different OSes often share a CPU model.
    Where the OS names no CPU, as Linux on Arm, the architecture stands in, so
    that an Arm machine isn't pooled with every other machine of its CPU count.
    """
    py = ctx.get("python") or {}
    impl = py.get("implementation")
    impl = {"cpython": "CPython", "pypy": "PyPy"}.get(impl, impl or "Python")
    minor = ".".join(str(py.get("version", "")).split(".")[:2])
    ft = " free-threaded" if py.get("free_threaded_build") else ""
    parts = [
        ctx.get("host"),
        _OS_NAMES.get(ctx.get("os"), ctx.get("os")),
        ctx.get("cpu_model") or (f"{ctx['arch']} CPU" if ctx.get("arch") else "unknown CPU"),
        f"{ctx['num_cpus']} CPUs" if ctx.get("num_cpus") else None,
        " ".join(p for p in (impl, minor) if p) + ft,
    ]
    return " · ".join(str(p) for p in parts if p)


def _metric_meta(
    key: str, formats: Mapping[str, Any], counters: Iterable[CounterRule]
) -> dict[str, Any]:
    if key in ("real_time", "cpu_time"):
        label = "Real time" if key == "real_time" else "CPU time"
        return {"key": key, "label": label, "kind": "time", "dir": "lower"}
    head, _, tail = key.partition(".")
    if head == "memory":
        label, kind = MEMORY_LABELS.get(tail, (tail, "count"))
        return {"key": key, "label": label, "kind": kind, "dir": "lower"}
    rate = bool((formats.get(tail) or {}).get("rate"))
    kind = ("bytes_rate" if rate else "bytes") if "bytes" in tail else ("rate" if rate else "count")
    d = _counter_direction(counters, tail)
    return {
        "key": key,
        "label": tail,
        "kind": kind,
        "dir": None if d is None else ("higher" if d else "lower"),
    }


class Repo:
    """Read-only questions to git (and jj, for rewritten commits) about a project."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.jj = shutil.which("jj") is not None and self._run("jj", "root") is not None

    @classmethod
    def find(cls, path: Path) -> Repo | None:
        """The repository ``path`` is in, or ``None`` outside one, or without git."""
        repo = cls(path)
        return repo if repo._run("git", "rev-parse", "--git-dir") is not None else None

    def _run(self, *args: str, stdin: str | None = None) -> str | None:
        return _command_output(self.path, *args, stdin=stdin, timeout=60)

    def resolve(self, rev: str) -> str | None:
        """The full hash of the commit ``rev`` names, or ``None``."""
        out = self._run("git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
        return out or None

    def remote_url(self) -> str | None:
        return self._run("git", "remote", "get-url", "origin") or None

    def existing(self, commits: set[str]) -> set[str]:
        """The commits the repository has: a shallow clone or a rebase loses some."""
        stdin = "\n".join(commits) + "\n"
        out = self._run("git", "cat-file", "--batch-check=%(objectname) %(objecttype)", stdin=stdin)
        return {line.split()[0] for line in (out or "").splitlines() if line.endswith(" commit")}

    def by_change_id(self, change_ids: set[str]) -> dict[str, str]:
        """jj only: the current commit of each change, which survives rewrites."""
        if not self.jj or not change_ids:
            return {}
        revset = " | ".join(f"present(change_id({c}))" for c in sorted(change_ids))
        template = 'change_id.short(12) ++ " " ++ commit_id ++ "\\n"'
        out = self._run(
            "jj", "log", "--no-graph", "--ignore-working-copy", "-r", revset, "-T", template
        )
        return dict(line.split() for line in (out or "").splitlines() if len(line.split()) == 2)

    def describe(self, commits: set[str]) -> dict[str, tuple[int, str]]:
        """Commit time and subject of each commit, in one process. Each must exist."""
        if not commits:
            return {}
        log = self._log("--no-walk=unsorted", "--stdin", stdin="\n".join(commits) + "\n")
        return {h: (t, s) for h, t, s in log}

    def history(self, rev: str) -> list[tuple[str, int, str]]:
        """The first-parent chain from ``rev``, oldest first.

        First-parent keeps a merged branch as one commit, the merge, which is how a
        main branch reads; a run on the branch itself is off this history.
        All of it, as ``--since`` stops at the first commit a wrong clock dated too early.
        """
        return self._log("--first-parent", rev)[::-1]

    def _log(self, *args: str, stdin: str | None = None) -> list[tuple[str, int, str]]:
        """Hash, commit time and subject of each commit ``git log args`` lists."""
        # NUL ends each commit, as a subject can hold a line break such as \f or \r.
        out = self._run("git", "log", "-z", "--format=%H %ct %s", *args, stdin=stdin)
        log = []
        for record in filter(None, (out or "").split("\0")):
            h, _, rest = record.partition(" ")
            t, _, subject = rest.partition(" ")
            log.append((h, int(t), subject))
        return log


# Hosts whose commit and compare URLs mew knows.
_GITHUB_STYLE = ("/commit/{commit}", "/compare/{base}...{head}")
_GITLAB_STYLE = ("/-/commit/{commit}", "/-/compare/{base}...{head}")


def forge_links(root: Path, repo: Repo | None) -> tuple[str | None, str | None]:
    """Commit and compare URL templates for the project's forge, if it's a known one.

    The repository URL is ``[project.urls]``'s ``Source`` or ``Repository`` entry,
    labels normalized as PEP 753 says, else the ``origin`` remote.
    """
    try:
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8")).get(
            "project"
        )
        urls = project.get("urls") if isinstance(project, dict) else None
    except (OSError, ValueError):
        urls = None
    if not isinstance(urls, dict):
        urls = {}
    norm = {re.sub(r"[^a-z]", "", str(k).lower()): v for k, v in urls.items() if isinstance(v, str)}
    url = next((norm[k] for k in ("source", "sourcecode", "repository", "code") if k in norm), None)
    if url is None and repo is not None:
        url = repo.remote_url()
    # git@host:o/r.git, ssh://git@host/o/r.git, https://host/o/r(.git) -> host, o/r
    m = re.match(r"^(?:[a-z+]+://)?(?:[^@/]+@)?([^/:]+)[:/](.+?)(?:\.git)?/?$", url or "")
    if not m:
        return None, None
    host, path = m.groups()
    if host in ("github.com", "codeberg.org") or "gitea" in host or "forgejo" in host:
        style = _GITHUB_STYLE
    elif "gitlab" in host:
        style = _GITLAB_STYLE
    else:
        return None, None
    base = f"https://{host}/{path}"
    return base + style[0], base + style[1]


@dataclass
class _Run:
    """What placing a run needs: its commit as recorded and as the repository knows it now."""

    recorded: str
    change_id: str | None
    dirty: bool
    date: str
    ts: int
    name: str
    id: str
    commit: str = ""
    subject: str = ""
    rewritten: bool = False
    ci: int | None = None  # index in the history, None if off it or unknown
    off: bool = False  # a commit the repository has, but not in the history
    missing: bool = False  # a commit the repository lacks, as a shallow clone does
    key: tuple = ()
    committed: int | None = None  # the repository's commit time, else the recorded one


@dataclass
class _Point:
    runs: list[int]
    commit: str
    subject: str
    dirty: bool
    off: bool
    missing: bool
    ci: int | None
    key: tuple
    committed: int | None
    names: list[str] = field(default_factory=list)


def _timestamp(date: str) -> int:
    try:
        return int(datetime.fromisoformat(date).timestamp())
    except ValueError:
        return 0


def _place(
    runs: list[dict[str, Any]],
    repo: Repo | None,
    rev: str,
    baseline: str | None = None,
) -> tuple[list[_Run], list[list[str]], int, int | None]:
    """Each run's commit, subject and order key.

    Returns the runs, the slice of ``rev``'s history they span ([hash, subject],
    oldest first), the history index of that slice's first commit, and that of
    the commit ``baseline``, which must be in the history.
    """
    infos = []
    for prov in runs:
        vcs = (prov.get("context") or {}).get("vcs") or {}
        run = prov.get("run") or {}
        date = run.get("date") or ""
        infos.append(
            _Run(
                recorded=vcs.get("commit") or "",
                change_id=vcs.get("change_id"),
                dirty=bool(vcs.get("dirty")),
                date=date,
                ts=_timestamp(date),
                name=run.get("name") or "",
                id=run.get("id") or "",
                committed=_timestamp(vcs.get("commit_date") or "") or None,
            )
        )
    if repo is None:
        for n, info in enumerate(infos):
            info.commit, info.key = info.recorded, (info.ts, n)
        return infos, [], 0, None

    recorded = {i.recorded for i in infos if i.recorded}
    have = repo.existing(recorded)
    lost = {i.change_id for i in infos if i.recorded and i.recorded not in have and i.change_id}
    moved = repo.by_change_id(lost)
    for info in infos:
        c = info.recorded
        info.commit = c if c in have else moved.get(info.change_id or "", c)
        info.rewritten = info.commit != c
    # git log fails as a whole if it lacks one of the commits.
    desc = repo.describe({i.commit for i in infos if i.commit in have or i.rewritten})
    chain = repo.history(rev)
    index = {h: k for k, (h, _, _) in enumerate(chain)}
    times = [t for _, t, _ in chain]
    for n, info in enumerate(infos):
        info.subject = desc.get(info.commit, (0, ""))[1]
        if info.commit in desc:
            info.committed = desc[info.commit][0]
        elif info.rewritten:
            info.committed = None  # recorded for the commit before its rewrite
        info.ci = index.get(info.commit)
        # A commit unknown to the repository, as in a shallow clone, isn't off the history.
        info.off = info.ci is None and info.commit in desc
        info.missing = bool(info.commit) and info.commit not in desc
        if info.ci is not None:
            # In the history, commits sort by position and their reruns by date.
            info.key = (info.ci, 0, info.ts, n)
        else:
            # Others, as on a branch, sort after the history's commit made just before them.
            t = desc[info.commit][0] if info.commit in desc else info.ts
            info.key = (bisect.bisect_right(times, t) - 1, 1, info.ts, n)
    cis = [i.ci for i in infos if i.ci is not None]
    lo, hi = (min(cis), max(cis)) if cis else (0, -1)
    base = None
    if baseline is not None:
        if baseline not in index:
            raise ValueError(
                f"--baseline: {baseline[:10]} is not in the first-parent history of {rev}"
            )
        base = index[baseline]
    return infos, [[h, s] for h, _, s in chain[lo : hi + 1]], lo, base


def _points(members: list[int], infos: list[_Run]) -> list[_Point]:
    """Order a machine's runs, pooling the clean runs of one commit into one point.

    Reruns of a commit measure the same code, and the x axis is commits; the
    point's min-max band still shows how far the reruns spread. A dirty run is
    its own code, so it stays its own point.
    """
    pts: dict[tuple, _Point] = {}
    for g in sorted(members, key=lambda g: infos[g].key):
        info = infos[g]
        k = ("c", info.commit) if info.commit and not info.dirty else ("r", g)
        if k not in pts:
            pts[k] = _Point(
                runs=[],
                commit=info.commit,
                subject=info.subject,
                dirty=info.dirty,
                off=info.off,
                missing=info.missing,
                ci=info.ci,
                key=info.key,
                committed=info.committed,
            )
        pts[k].runs.append(g)
        if info.name and info.name not in pts[k].names:
            pts[k].names.append(info.name)
    return sorted(pts.values(), key=lambda p: p.key)


def noise(meds: list[float | None], vers: list[Any], usable: list[bool]) -> float | None:
    """The relative standard deviation of a benchmark's point medians, robustly.

    From the differences between neighbouring usable points of one version: a
    step or a drift moves few of them, so their median absolute value still
    measures the noise (MAD scaled to a standard deviation, over sqrt 2, since a
    difference holds two points' noise). ``None`` with too few points to say.
    """
    vals = {i: m for i, m in enumerate(meds) if m and usable[i]}
    diffs = [abs(vals[j] / vals[i] - 1) for i, j in itertools.pairwise(vals) if vers[i] == vers[j]]
    if len(diffs) < 2 * WINDOW:
        return None
    return 1.4826 * statistics.median(diffs) / math.sqrt(2)


def find_steps(
    meds: list[float | None],
    vers: list[Any],
    usable: list[bool],
    threshold: float,
    sd: float | None,
) -> list[list[Any]]:
    """Steps between the ``WINDOW`` points before each point and the ``WINDOW`` from it on.

    The test runs on point medians, not repetitions: a run's repetitions share its
    noise (load, thermal state), so pooling them overstates significance. Both
    windows must be full and within one version, so the newest points wait for
    confirmation. Dirty points and points off the history don't take part. A step
    must clear ``threshold`` and ``NOISE_K`` times the noise ``sd``, and every
    point on one side must be past every point on the other.

    A window can pass one point off the step, so each step is then placed by
    least squares within its two windows.

    Returns ``[point, previous usable point, delta]`` per step: the step lies
    in the commits after the previous point, up to the point. A step from 0 has
    an infinite delta.
    """
    least = max(threshold, NOISE_K * (sd or 0))
    pts = [i for i, m in enumerate(meds) if m is not None and usable[i]]
    cands = []
    for k in range(WINDOW, len(pts) - WINDOW + 1):
        left, right = pts[k - WINDOW : k], pts[k : k + WINDOW]
        if len({vers[j] for j in left + right}) > 1:
            continue
        a = [m for j in left if (m := meds[j]) is not None]
        b = [m for j in right if (m := meds[j]) is not None]
        if not (max(a) < min(b) or max(b) < min(a)):
            continue
        ml = statistics.median(a)
        if abs(_change(ml, statistics.median(b))) >= least:
            # Unlike a median, a mean moves when a window holds a point from the other side.
            gap = abs(statistics.fmean(b) - statistics.fmean(a))
            cands.append((k, (-gap / abs(ml) if ml else -math.inf, k)))
    # A step shows in every window straddling it, so keep the split that separates best.
    keep = [c for c in cands if all(c[1] <= o[1] for o in cands if abs(o[0] - c[0]) < WINDOW)]
    steps: dict[int, list[Any]] = {}
    for k, _ in keep:
        seg = pts[k - WINDOW : k + WINDOW]
        vals = [m for j in seg if (m := meds[j]) is not None]
        s = min(range(1, len(vals)), key=lambda s: _sse(vals[:s]) + _sse(vals[s:]))
        delta = _change(statistics.median(vals[:s]), statistics.median(vals[s:]))
        # Two windows can place the same step, so keep the first.
        steps.setdefault(seg[s], [seg[s], seg[s - 1], round(delta, 4)])
    return [steps[i] for i in sorted(steps)]


def _change(before: float, after: float) -> float:
    """The relative change from ``before`` to ``after``, infinite from 0 to anything else."""
    if before:
        return after / before - 1
    return math.copysign(math.inf, after) if after else 0.0


def _sse(vals: list[float]) -> float:
    """The sum of squared distances from the mean."""
    return statistics.pvariance(vals) * len(vals)


def _gate(steps: list[list[Any]], name: str, direction: str | None, gate: RegressionConfig) -> None:
    """Append to each step whether the gate allows it: worse, but within an allowlist rule."""
    for st in steps:
        verdict = None
        if direction is not None:
            verdict = gate.evaluate(
                name, st[2] * 100, higher_is_better=direction == "higher"
            ).verdict
        st.append(1 if verdict is Verdict.ALLOWED_OVER else 0)


def suite_index(
    series: list[tuple[list[float | None], list[Any]]],
    n: int,
    direction: str | None,
    usable: list[bool],
    base: int | None = None,
) -> tuple[list[float | None], int | None]:
    """Per point, the suite's level over its level at ``base``, and the base used.

    Chained: each usable point adds the geometric mean of every benchmark's
    change since its last measurement of the same version, so a new or changed
    benchmark joins at the suite's level. Without a measurement at ``base``, the
    base is the first point with one. Inverted for higher-is-better metrics, so
    up is always worse.
    """
    levels: list[float | None] = [None] * n
    last: dict[int, tuple[float, Any]] = {}
    level = 0.0
    for i in range(n):
        if not usable[i]:
            continue
        logs, measured = [], False
        for k, (meds, vers) in enumerate(series):
            m = meds[i]
            if not m or m <= 0:
                continue
            measured = True
            if k in last and last[k][1] == vers[i]:
                logs.append(math.log(m / last[k][0]))
            last[k] = (m, vers[i])
        if logs:
            level += statistics.fmean(logs)
        if measured:
            levels[i] = level
    if base is None or levels[base] is None:
        base = next((i for i, x in enumerate(levels) if x is not None), None)
    if base is None:
        return levels, None
    ref, sign = cast("float", levels[base]), -1 if direction == "higher" else 1
    return [None if x is None else _sig(math.exp(sign * (x - ref))) for x in levels], base


@dataclass
class _RunData:
    """What the page needs of one run's rows."""

    provenance: dict[str, Any]  # its `run` and `context`
    versions: dict[str, Any] = field(default_factory=dict)  # per benchmark it measured
    values: dict[str, dict[str, list[float]]] = field(default_factory=dict)  # then per metric


def _read(path: Path, where: Where) -> tuple[list[_RunData], dict[str, Any], set[str]]:
    """Reduce the archive a row at a time, so its rows are never all in memory.

    Returns the runs, oldest first, each counter's format and the memory fields measured.
    """
    runs: dict[tuple[str, str], _RunData] = {}
    formats: dict[str, Any] = {}
    memory: set[str] = set()
    for r in iter_rows(path, where):
        key = run_key(r)
        if (run := runs.get(key)) is None:
            # A run's rows share its key, so any of them speaks for it.
            run = runs[key] = _RunData({k: r[k] for k in ROW_STAMP_FIELDS if k in r})
        if r.get("skip"):
            continue
        name = r["name"]
        run.versions[name] = r.get("version")
        for c in _counters(r):
            formats.setdefault(c["name"], c.get("format"))
        if isinstance(mem := r.get("memory"), dict):
            memory |= {f for f in MEMORY_FIELDS if isinstance(mem.get(f), int | float)}
        by_metric = run.values.setdefault(name, {})
        for metric, x in _values(r):
            if isinstance(x, int | float) and math.isfinite(x):
                by_metric.setdefault(metric, []).append(float(x))
    if not runs:  # a file with rows that `where` all misses raised already
        raise ValueError(f"{path}: no measurements in file")
    return [runs[k] for k in sorted(runs)], formats, memory


def _base_point(points: list[_Point], usable: list[bool], base_ci: int | None) -> int | None:
    """The machine's first usable point at or after the history index ``base_ci``,
    else its newest usable one on the history, or ``None`` without ``base_ci``."""
    if base_ci is None:
        return None
    on = [(i, ci) for i, p in enumerate(points) if usable[i] and (ci := p.ci) is not None]
    return next((i for i, ci in on if ci >= base_ci), on[-1][0] if on else None)


def _gather(
    points: list[_Point],
    runs: list[_RunData],
    metrics: list[dict[str, Any]],
    versions: dict[str, int],
) -> tuple[dict[str, dict[str, list[list[float]]]], dict[str, list[int | None]]]:
    """Per benchmark, its values per metric and point, and its version per point.

    A version is its index in ``versions``, which this adds the new ones to.
    """
    n = len(points)
    raw: dict[str, dict[str, list[list[float]]]] = {}
    vers: dict[str, list[int | None]] = {}
    for pos, p in enumerate(points):
        for g in p.runs:
            for name, v in runs[g].versions.items():
                if name not in vers:
                    vers[name] = [None] * n
                    raw[name] = {m["key"]: [[] for _ in range(n)] for m in metrics}
                vers[name][pos] = None if v is None else versions.setdefault(v, len(versions))
                for key, xs in runs[g].values.get(name, {}).items():
                    raw[name][key][pos].extend(xs)
    return raw, vers


def _series(
    name: str,
    vals: list[list[float]],
    vers: list[int | None],
    usable: list[bool],
    gate: RegressionConfig,
    direction: str | None,
) -> tuple[dict[str, Any], list[float | None]]:
    """One benchmark's series of one metric, as the page draws it, and its point medians."""
    meds = [statistics.median(v) if v else None for v in vals]
    sd = noise(meds, vers, usable)
    # A stricter allowlist rule finds smaller steps, and a looser one marks them allowed.
    threshold = gate.default_threshold / 100
    rule = gate.find_rule(name)
    least = min(threshold, rule.threshold / 100) if rule else threshold
    steps = find_steps(meds, vers, usable, least, sd)
    _gate(steps, name, direction, gate)
    # JSON has no infinity, so the page takes the sign of a step from 0 from its median.
    for st in steps:
        st[2] = st[2] if math.isfinite(st[2]) else None
    entry: dict[str, Any] = {
        "m": [_sig(x) for x in meds],
        "lo": _band(meds, [min(v) if v else None for v in vals]),
        "hi": _band(meds, [max(v) if v else None for v in vals]),
        "v": vers,
        "steps": steps,
        "noise": None if sd is None else round(sd, 4),
    }
    if rule:
        limit = rule.threshold if math.isfinite(rule.threshold) else None
        entry["rule"] = [limit, rule.reason]
    return entry, meds


def _point_data(p: _Point, infos: list[_Run], chain_start: int) -> dict[str, Any]:
    """A point as the page reads it. ``ci`` counts from the history slice's first commit."""
    return {
        "c": p.commit,
        "s": p.subject,
        "d": infos[p.runs[-1]].date[:16].replace("T", " "),
        "t": None
        if p.committed is None
        else time.strftime("%Y-%m-%d %H:%M", time.gmtime(p.committed)),
        "n": ", ".join(p.names),
        "k": len(p.runs),
        "dirty": p.dirty,
        "ci": None if p.ci is None else p.ci - chain_start,
        "off": p.off,
        "miss": p.missing,
        "rw": any(infos[g].rewritten for g in p.runs),
        "ids": [infos[g].id for g in p.runs],
    }


def build(
    path: Path,
    cfg: Config,
    *,
    repo: Repo | None = None,
    rev: str = "HEAD",
    baseline: str | None = None,
    where: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Reduce an archive to the page's data.

    The suite index is relative to each machine's first point at or after the
    commit ``baseline``, a full hash, else to its first point.
    """
    runs, formats, memory = _read(path, parse_where(where))
    keys = [
        "real_time",
        "cpu_time",
        *(f"counters.{c}" for c in sorted(formats)),
        *(f"memory.{f}" for f in MEMORY_FIELDS if f in memory),
    ]
    metrics = [_metric_meta(k, formats, cfg.counters) for k in keys]
    gate = cfg.regressions
    threshold = gate.default_threshold / 100

    infos, chain, chain_start, base_ci = _place([r.provenance for r in runs], repo, rev, baseline)
    by_machine: dict[str, list[int]] = {}
    for g, r in enumerate(runs):
        by_machine.setdefault(machine_label(r.provenance.get("context") or {}), []).append(g)

    versions: dict[str, int] = {}
    machines = []
    for label, members in sorted(by_machine.items(), key=lambda kv: -len(kv[1])):
        points = _points(members, infos)
        # Dirty points and those off the history are drawn, but take no part in its steps.
        usable = [not p.dirty and not p.off for p in points]
        base = _base_point(points, usable, base_ci)
        raw, vers = _gather(points, runs, metrics, versions)
        bench: dict[str, dict[str, Any]] = {}
        index: dict[str, list[float | None]] = {}
        bases: dict[str, int | None] = {}
        for m in metrics:
            for_index = []
            for name in sorted(raw):
                vals = raw[name][m["key"]]
                if not any(vals):
                    continue
                entry, meds = _series(name, vals, vers[name], usable, gate, m["dir"])
                for_index.append((meds, vers[name]))
                bench.setdefault(name, {})[m["key"]] = entry
            index[m["key"]], bases[m["key"]] = suite_index(
                for_index, len(points), m["dir"], usable, base
            )
        machines.append(
            {
                "label": label,
                "points": [_point_data(p, infos, chain_start) for p in points],
                "bench": bench,
                "index": index,
                "base": bases,
            }
        )
    commit_url, compare_url = forge_links(cfg.project_root, repo)
    return {
        "title": path.name,
        "machines": machines,
        "chain": chain,
        "versions": list(versions),
        "metrics": metrics,
        "threshold": threshold,
        "window": WINDOW,
        "noiseK": NOISE_K,
        "rev": rev,
        "commitUrl": commit_url,
        "compareUrl": compare_url,
    }


def encode(data: Mapping[str, Any]) -> str:
    """The page's data as base64 of gzipped JSON. ``mtime=0`` keeps a page reproducible.

    Level 6: level 9 takes 12 times as long for 2% less.
    """
    raw = json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
    return base64.b64encode(gzip.compress(raw, compresslevel=6, mtime=0)).decode()


def render(data: Mapping[str, Any]) -> str:
    """The page: the template with uPlot, the page's CSS and JS and the data inlined."""
    files = resources.files(__name__)
    parts = {
        "TITLE": html.escape(str(data["title"])),
        "UPLOT_CSS": (files / "uPlot.min.css").read_text(encoding="utf-8"),
        "CSS": (files / "report.css").read_text(encoding="utf-8"),
        "UPLOT_JS": (files / "uPlot.iife.min.js").read_text(encoding="utf-8"),
        "JS": (files / "report.js").read_text(encoding="utf-8"),
        "DATA": encode(data),
    }
    # Replaced in one pass, so a placeholder-like string inside an inlined file stays as it is.
    page = (files / "page.html").read_text(encoding="utf-8")
    return re.sub(r"__([A-Z_]+)__", lambda m: parts.get(m[1], m[0]), page)


@dataclass(frozen=True, slots=True)
class Summary:
    """What :func:`write` wrote, for the command's closing line."""

    machines: int
    runs: int
    committed: int  # runs that recorded a commit
    missing: int  # runs at a commit the repository lacks
    steps: int  # in real time
    size: int  # bytes


def page_path(archive: Path) -> Path:
    """The page's default path: the archive's name with .html for its extension, here."""
    name = archive.name
    for ext in (".jsonl.gz", ".jsonl", ".json"):
        if name.lower().endswith(ext):
            name = name[: -len(ext)]
            break
    return Path(name + ".html")


def write(
    archive: Path,
    output: Path,
    cfg: Config,
    *,
    revision: str | None = None,
    baseline: str | None = None,
    where: Mapping[str, str] | None = None,
) -> Summary:
    """Write ``archive``'s report to ``output``.

    The repository is the one ``cfg.project_root`` is in; outside one, or before
    its first commit, points follow run dates. ``revision`` defaults to ``HEAD``;
    one given explicitly raises ``ValueError`` outside a repository or for a
    commit the repository lacks, as does ``baseline``.
    """
    if not output.name.lower().endswith(".html"):
        raise ValueError(f"{output}: not an .html file")
    if output.exists() and output.samefile(archive):
        raise ValueError(f"{output}: would overwrite {archive}")
    repo = Repo.find(cfg.project_root)
    if revision is not None and repo is None:
        raise ValueError("--revision: not in a git repository")
    rev = revision or "HEAD"
    if repo is not None and repo.resolve(rev) is None:
        if revision is not None:
            raise ValueError(f"--revision: no commit {revision!r} in {repo.path}")
        repo = None  # a repository without commits yet
    base = None
    if baseline is not None:
        if repo is None:
            raise ValueError("--baseline: not in a git repository")
        base = repo.resolve(baseline)
        if base is None:
            raise ValueError(f"--baseline: no commit {baseline!r} in {repo.path}")
    data = build(archive, cfg, repo=repo, rev=rev, baseline=base, where=where)
    page = render(data)
    try:
        output.write_text(page, encoding="utf-8")
    except OSError as e:
        reason = e.strerror.lower() if e.strerror else f"cannot write ({e})"
        raise type(e)(f"{reason}: {output}") from e
    steps = sum(
        len(b["real_time"]["steps"])
        for m in data["machines"]
        for b in m["bench"].values()
        if "real_time" in b
    )
    points = [p for m in data["machines"] for p in m["points"]]
    runs = sum(p["k"] for p in points)
    committed = sum(p["k"] for p in points if p["c"])
    missing = sum(p["k"] for p in points if p["miss"])
    return Summary(len(data["machines"]), runs, committed, missing, steps, len(page.encode()))
