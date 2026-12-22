"""`mew report`: the archive's reduction to the page's data, and the command.

The page's JS isn't tested here; the tests check the data blob it draws.
"""

from __future__ import annotations

import base64
import gzip
import json
import math
import os
import random
import re
import subprocess
from pathlib import Path

import pytest
from _helpers import row, write_jsonl

from mew import _report
from mew.cli import main
from mew.config import Config
from mew.regressions import AllowRule, RegressionConfig


def _run_rows(
    n: int,
    value: float,
    *,
    commit: str = "",
    dirty: bool = False,
    host: str = "m1",
    names: tuple[str, ...] = ("b",),
    version: str | None = None,
    reps: int = 3,
) -> list[dict]:
    """The rows of run ``n``: each benchmark at ``value`` ns, ``reps`` repetitions a hair apart."""
    vcs = {"backend": "git", "commit": commit, "dirty": dirty} if commit else None
    context = {"host": host, "cpu_model": "CPU", "num_cpus": 4, "python": {"version": "3.14.0"}}
    if vcs:
        context["vcs"] = vcs
    return [
        row(
            name,
            value * (1 + rep * 1e-4),
            run_id=f"run-{host}-{n:04d}",
            date=f"2026-01-01T00:{n // 60:02d}:{n % 60:02d}Z",
            custom=context,
            version=version,
            repetition=rep,
            repetitions=reps,
        )
        for name in names
        for rep in range(reps)
    ]


def _history(values: list[float], **kw) -> list[dict]:
    return [r for n, v in enumerate(values) for r in _run_rows(n, v, **kw)]


def _noisy(n: int, level: float, sd: float, seed: int = 1) -> list[float]:
    rng = random.Random(seed)
    return [level * (1 + rng.gauss(0, sd)) for _ in range(n)]


def _build(tmp_path: Path, rows: list[dict], cfg: Config | None = None, **kw) -> dict:
    p = tmp_path / "history.jsonl"
    write_jsonl(p, rows)
    return _report.build(p, cfg or Config(project_root=tmp_path), **kw)


def _steps(data: dict, name: str = "b", machine: int = 0) -> list[list]:
    return data["machines"][machine]["bench"][name]["real_time"]["steps"]


def test_a_step_is_found_at_its_point_and_names_the_point_before(tmp_path):
    """+20% from point 15 on: one step, at 15, after 14, with the delta."""
    values = _noisy(15, 100, 0.005) + _noisy(15, 120, 0.005, seed=2)
    [[i, prev, delta, allowed]] = _steps(_build(tmp_path, _history(values)))
    assert (i, prev, allowed) == (15, 14, 0)
    assert delta == pytest.approx(0.2, abs=0.02)


def test_a_step_is_found_where_points_tie():
    """Whole numbers, as of peak memory, tie. A Mann-Whitney test's normal
    approximation puts these windows at p = 0.012, though no point overlaps."""
    meds: list[float | None] = [
        1000.0,
        1000.0,
        1001.0,
        1002.0,
        1003.0,
        3000.0,
        3000.0,
        3001.0,
        3002.0,
        3003.0,
    ]
    steps = _report.find_steps(meds, [0] * 10, [True] * 10, 0.05, None)
    assert steps == [[5, 4, pytest.approx(2.0, abs=0.01)]]


def test_a_step_near_the_newest_points_is_placed_at_its_own_point(tmp_path):
    """-20% from point 9 of 13: only the windows split at 8 are full, and pass,
    as point 8 happens to lie under every point before it. The step is still at 9."""
    values = [
        296,
        300.5,
        309.7,
        303.1,
        303.2,
        298.9,
        304.5,
        298.4,
        295.2,
        243.5,
        243.3,
        237.3,
        243.7,
    ]
    [[i, prev, delta, *_]] = _steps(_build(tmp_path, _history(values)))
    assert (i, prev) == (9, 8)
    assert delta == pytest.approx(-0.2, abs=0.01)


@pytest.mark.parametrize(
    ("values", "why"),
    [
        (_noisy(15, 100, 0.005) + _noisy(15, 103, 0.005, seed=2), "under the 5% threshold"),
        (_noisy(27, 100, 0.005) + [130] * 3, "the newest points wait for a full window"),
        # Every point after past every point before, by 9.5%, but neighbours differ by 5%.
        ([100, 95] * 8 + [104, 101] * 8, "under twice the noise"),
    ],
)
def test_no_step(tmp_path, values, why):
    assert _steps(_build(tmp_path, _history(values))) == [], why


def test_a_step_from_zero(tmp_path):
    """A benchmark that starts to allocate steps from 0, which the page reads as a null delta."""
    rows = _history([100] * 30)
    for r in rows:
        n = int(r["run"]["id"][-4:])
        r["memory"] = {"peak_bytes": 1000, "allocations_per_iteration": 0 if n < 15 else 12}
    data = _build(tmp_path, rows)
    steps = data["machines"][0]["bench"]["b"]["memory.allocations_per_iteration"]["steps"]
    assert steps == [[15, 14, None, 0]]


def test_a_step_placed_after_a_zero():
    """Least squares can place a step right after a 0, which used to divide by zero."""
    meds: list[float | None] = [0.0, 5.0, 5.1, 5.2, 5.3, 6.0, 6.1, 6.2, 6.3, 6.4]
    assert _report.find_steps(meds, [0] * 10, [True] * 10, 0.05, None) == [[1, 0, math.inf]]


def test_changed_code_is_not_a_step(tmp_path):
    """A window spanning two versions of the benchmark doesn't count."""
    rows = [
        *(r for n in range(15) for r in _run_rows(n, 100, version="sha256:aaa")),
        *(r for n in range(15, 30) for r in _run_rows(n, 150, version="sha256:bbb")),
    ]
    data = _build(tmp_path, rows)
    assert _steps(data) == []
    assert data["versions"] == ["sha256:aaa", "sha256:bbb"]


def test_noise_is_the_robust_spread_of_neighbouring_points():
    """Neighbours 2% apart: the median difference, scaled from a MAD to a standard
    deviation and by 1/sqrt 2 for a difference of two points; too few points, no estimate."""
    usable = [True] * 40
    assert _report.noise([100.0, 102.0] * 20, [0] * 40, usable) == pytest.approx(
        1.4826 * 0.02 / 2**0.5
    )
    assert _report.noise([100.0, 102.0] * 5, [0] * 10, usable[:10]) is None


def test_band_ends_are_per_mille_of_the_median():
    assert _report._band([100.0, None, 0.0, -50.0], [99.0, 5.0, 0.0, -51.0]) == [10, None, 0, 20]


def test_allowlist_marks_a_worse_step_allowed_and_a_stricter_rule_finds_smaller_ones(tmp_path):
    rules = (
        AllowRule("lax", "known cost", 30.0),
        AllowRule("strict", "hot path", 2.0),
    )
    cfg = Config(project_root=tmp_path, regressions=RegressionConfig(rules=rules))
    up = _noisy(15, 100, 0.002) + _noisy(15, 112, 0.002, seed=2)
    small = _noisy(15, 100, 0.002) + _noisy(15, 103, 0.002, seed=2)
    rows = [
        *(r for n, v in enumerate(up) for r in _run_rows(n, v, names=("lax",))),
        *(r for n, v in enumerate(small) for r in _run_rows(n, v, names=("strict", "plain"))),
    ]
    data = _build(tmp_path, rows, cfg)
    bench = data["machines"][0]["bench"]
    assert [s[3] for s in _steps(data, "lax")] == [1]
    assert bench["lax"]["real_time"]["rule"] == [30.0, "known cost"]
    assert [s[3] for s in _steps(data, "strict")] == [0]
    assert _steps(data, "plain") == []


def test_malformed_counters_are_skipped(tmp_path):
    rows = _history([100] * 3)
    bad = ["x", ["x", {"value": 1.0}], [{"name": "c", "value": 2.0}]]
    for r, counters in zip(rows[::3], bad, strict=True):
        r["counters"] = counters
    data = _build(tmp_path, rows)
    assert [m["key"] for m in data["metrics"]] == ["real_time", "cpu_time", "counters.c"]


def test_machines_are_separate_views_largest_first(tmp_path):
    rows = [*_history([100] * 3, host="small"), *_history([100] * 5, host="big")]
    labels = [m["label"] for m in _build(tmp_path, rows)["machines"]]
    assert labels == ["big · CPU · 4 CPUs · Python 3.14", "small · CPU · 4 CPUs · Python 3.14"]


def test_without_a_repository_a_point_has_its_recorded_commit_date(tmp_path):
    rows = _run_rows(0, 100, commit="a" * 40)
    for r in rows:
        r["context"]["vcs"]["commit_date"] = "2026-05-18T16:42:07Z"
    points = _build(tmp_path, [*rows, *_run_rows(1, 100, commit="b" * 40)])["machines"][0]["points"]
    assert [p["t"] for p in points] == ["2026-05-18 16:42", None]


def test_reruns_of_a_commit_pool_and_dirty_runs_stay_apart(tmp_path):
    rows = [
        *_run_rows(0, 100, commit="a" * 40),
        *_run_rows(1, 101, commit="a" * 40),
        *_run_rows(2, 150, commit="a" * 40, dirty=True),
    ]
    points = _build(tmp_path, rows)["machines"][0]["points"]
    assert [(p["k"], p["dirty"]) for p in points] == [(2, False), (1, True)]
    assert points[0]["ids"] == ["run-m1-0000", "run-m1-0001"]


@pytest.mark.usefixtures("_isolated_git")
def test_points_follow_the_history_not_the_run_dates(tmp_path):
    """A backfilled run lands at its commit; a run on a merged branch is off the history,
    and a run at a commit the repository lacks, as in a shallow clone, isn't."""

    def git(*args: str, at: int = 0) -> str:
        # A branch run goes after the history's commit made just before its own.
        env = {**os.environ, "GIT_COMMITTER_DATE": f"{1_700_000_000 + at} +0000"}
        return subprocess.run(
            timeout=15,
            args=["git", *args],
            cwd=tmp_path,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    main_commits = []
    for i in range(3):
        git("commit", "-q", "--allow-empty", "-m", f"main {i}", at=1000 * i)
        main_commits.append(git("rev-parse", "HEAD"))
    git("checkout", "-q", "-b", "feature", main_commits[0])
    git("commit", "-q", "--allow-empty", "-m", "on the branch", at=500)
    branch = git("rev-parse", "HEAD")
    git("checkout", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "merge feature", "feature", at=3000)
    merge = git("rev-parse", "HEAD")
    # Recorded newest first, then a backfill, then the branch.
    rows = [
        *_run_rows(0, 100, commit=merge),
        *_run_rows(1, 100, commit=main_commits[0]),
        *_run_rows(2, 100, commit=branch),
        *_run_rows(3, 100, commit=main_commits[2]),
        *_run_rows(4, 100, commit="f" * 40),
    ]
    data = _build(tmp_path, rows, repo=_report.Repo.find(tmp_path))
    points = data["machines"][0]["points"]
    # The unknown commit goes by its run's date, the newest.
    assert [p["c"] for p in points] == [main_commits[0], branch, main_commits[2], merge, "f" * 40]
    assert [p["off"] for p in points] == [False, True, False, False, False]
    assert [p["miss"] for p in points] == [False, False, False, False, True]
    assert [s for _, s in data["chain"]] == ["main 0", "main 1", "main 2", "merge feature"]
    assert points[0]["s"] == "main 0"
    # Commit dates are the repository's, 1_700_000_000 and 500 s later, in UTC.
    assert [p["t"] for p in points[:2]] == ["2023-11-14 22:13", "2023-11-14 22:21"]
    assert points[4]["t"] is None


@pytest.mark.usefixtures("_isolated_git")
def test_a_commit_dated_too_early_does_not_cut_the_history(tmp_path):
    """A commit made on a machine whose clock was a year behind, between runs.
    The history before the oldest run counts too, for a baseline."""
    commits = []
    subprocess.run(timeout=15, args=["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    for i in range(4):
        at = 1_700_000_000 + (i - 400 if i == 2 else i) * 86400
        env = {**os.environ, "GIT_COMMITTER_DATE": f"{at} +0000"}
        args = ["--allow-empty", "-m", f"c{i}"]
        subprocess.run(
            timeout=15, args=["git", "commit", "-q", *args], cwd=tmp_path, env=env, check=True
        )
        commits.append(_report.Repo(tmp_path).resolve("HEAD") or "")
    rows = [r for n in (1, 3) for r in _run_rows(n, 100, commit=commits[n])]
    repo = _report.Repo.find(tmp_path)
    data = _build(tmp_path, rows, repo=repo, baseline=commits[0])
    assert [s for _, s in data["chain"]] == ["c1", "c2", "c3"]
    assert [p["off"] for p in data["machines"][0]["points"]] == [False] * 2
    assert data["machines"][0]["base"]["real_time"] == 0


@pytest.mark.usefixtures("_isolated_git")
def test_subjects_with_line_breaks(tmp_path):
    """git's subject joins a message's lines, but keeps a form feed or a carriage return."""
    subjects = ["form\ffeed", "carriage\rreturn", "line\u2028separator", "", "plain"]
    commits = []
    subprocess.run(timeout=15, args=["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    for subject in subjects:
        args = ["--allow-empty", "--allow-empty-message", "--cleanup=verbatim", "-m", subject]
        subprocess.run(timeout=15, args=["git", "commit", "-q", *args], cwd=tmp_path, check=True)
        commits.append(_report.Repo(tmp_path).resolve("HEAD") or "")
    rows = [r for n, c in enumerate(commits) for r in _run_rows(n, 100, commit=c)]
    data = _build(tmp_path, rows, repo=_report.Repo.find(tmp_path))
    # Python's universal newlines read a lone \r as \n.
    assert [s for _, s in data["chain"]] == [
        "form\ffeed",
        "carriage\nreturn",
        "line\u2028separator",
        "",
        "plain",
    ]


@pytest.mark.parametrize(
    ("url", "commit"),
    [
        ("git@github.com:o/r.git", "https://github.com/o/r/commit/{commit}"),
        ("https://github.com/o/r", "https://github.com/o/r/commit/{commit}"),
        ("ssh://git@gitlab.com/g/sub/r.git", "https://gitlab.com/g/sub/r/-/commit/{commit}"),
        ("https://codeberg.org/o/r.git/", "https://codeberg.org/o/r/commit/{commit}"),
        ("git@bitbucket.org:o/r.git", None),
    ],
)
def test_forge_links_from_the_project_urls(tmp_path, url, commit):
    (tmp_path / "pyproject.toml").write_text(f'[project]\nurls = {{ "Source Code" = "{url}" }}\n')
    assert _report.forge_links(tmp_path, None)[0] == commit


def _page_data(page: str) -> dict:
    blob = re.search(r'<script id="data" type="application/gzip;base64">([^<]*)</script>', page)
    assert blob
    return json.loads(gzip.decompress(base64.b64decode(blob[1])))


@pytest.mark.usefixtures("project")
def test_report_writes_a_reproducible_self_contained_page(tmp_path, monkeypatch, capsys):
    values = _noisy(15, 100, 0.005) + _noisy(15, 120, 0.005, seed=2)
    write_jsonl(tmp_path / "history.jsonl.gz", _history(values))
    monkeypatch.chdir(tmp_path)
    assert main(["report", "history.jsonl.gz", "-o", "a.html"]) == 0
    assert main(["report", "history.jsonl.gz", "-o", "b.html"]) == 0
    out, err = capsys.readouterr()
    assert "30 runs on 1 machine, 1 step in real time" in out
    assert "mew: warning: no run recorded a commit, so the page orders runs by date" in err
    page = (tmp_path / "a.html").read_text(encoding="utf-8")
    assert page == (tmp_path / "b.html").read_text(encoding="utf-8")
    assert "<title>history.jsonl.gz · mew report</title>" in page
    assert not re.search(r"__[A-Z_]+__", page.replace("__proto__", ""))
    assert not re.search(r"<(script|link|img)\b[^>]*\b(src|href)=", page)  # nothing to fetch
    data = _page_data(page)
    assert data["chain"] == [] and data["commitUrl"] is None
    assert len(data["machines"][0]["points"]) == 30


@pytest.mark.usefixtures("project")
def test_report_where_selects_rows(tmp_path, monkeypatch):
    write_jsonl(
        tmp_path / "h.jsonl", [*_history([100] * 3, host="a"), *_history([100] * 4, host="b")]
    )
    monkeypatch.chdir(tmp_path)
    assert main(["report", "h.jsonl", "--where", "context.host=b"]) == 0
    machines = _page_data((tmp_path / "h.html").read_text(encoding="utf-8"))["machines"]
    assert [len(m["points"]) for m in machines] == [4]


def test_the_suite_index_is_relative_to_the_first_point(tmp_path):
    """Two benchmarks, one 21% slower from point 2 on: the suite is 10% up, from 1 at point 0.
    A benchmark that joins at point 3, at another magnitude, doesn't move it."""
    rows = [
        *(r for n in range(4) for r in _run_rows(n, 100, names=("flat",))),
        *(r for n, v in enumerate([100, 100, 121, 121]) for r in _run_rows(n, v, names=("slow",))),
        *_run_rows(3, 5000, names=("new",)),
    ]
    machine = _build(tmp_path, rows)["machines"][0]
    assert machine["index"]["real_time"] == pytest.approx([1, 1, 1.1, 1.1], rel=1e-3)
    assert machine["base"]["real_time"] == 0


@pytest.mark.usefixtures("_isolated_git")
@pytest.mark.usefixtures("project")
def test_baseline_sets_the_point_the_suite_index_is_relative_to(tmp_path, monkeypatch, capsys):
    def git(*args: str) -> str:
        return subprocess.run(
            timeout=15,
            args=["git", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    commits = []
    for i in range(4):
        git("commit", "-q", "--allow-empty", "-m", f"c{i}")
        commits.append(git("rev-parse", "HEAD"))
    # No run at commit 2, so the baseline is the first point at or after it, commit 3's.
    rows = [
        r for n, v in ((0, 100), (1, 110), (3, 121)) for r in _run_rows(n, v, commit=commits[n])
    ]
    write_jsonl(tmp_path / "h.jsonl", rows)
    monkeypatch.chdir(tmp_path)
    assert main(["report", "h.jsonl", "--baseline", commits[2][:12]]) == 0
    machine = _page_data((tmp_path / "h.html").read_text(encoding="utf-8"))["machines"][0]
    assert machine["index"]["real_time"] == pytest.approx([1 / 1.21, 1 / 1.1, 1], rel=1e-3)
    assert machine["base"]["real_time"] == 2

    with pytest.raises(SystemExit) as e:
        main(["report", "h.jsonl", "--baseline", "nope"])
    assert e.value.code == 2
    assert "--baseline: no commit 'nope'" in capsys.readouterr().err


@pytest.mark.usefixtures("_isolated_git")
@pytest.mark.usefixtures("project")
def test_report_warns_of_commits_the_repository_lacks(tmp_path, monkeypatch, capsys):
    """As in a shallow clone, which CI checks out by default."""
    subprocess.run(timeout=15, args=["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        timeout=15,
        args=["git", "commit", "-q", "--allow-empty", "-m", "x"],
        cwd=tmp_path,
        check=True,
    )
    head = _report.Repo(tmp_path).resolve("HEAD")
    rows = [*_run_rows(0, 100, commit="f" * 40), *_run_rows(1, 100, commit=head or "")]
    write_jsonl(tmp_path / "h.jsonl", rows)
    monkeypatch.chdir(tmp_path)
    assert main(["report", "h.jsonl"]) == 0
    assert capsys.readouterr().err == (
        "mew: warning: the page places 1 run by date, as the repository lacks their commits\n"
        "hint: fetch a shallow clone's history with git fetch --unshallow\n"
    )


@pytest.mark.usefixtures("_isolated_git")
@pytest.mark.usefixtures("project")
def test_report_rejects_an_unknown_revision(tmp_path, monkeypatch, capsys):
    subprocess.run(timeout=15, args=["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        timeout=15,
        args=["git", "commit", "-q", "--allow-empty", "-m", "x"],
        cwd=tmp_path,
        check=True,
    )
    write_jsonl(tmp_path / "h.jsonl", _history([100] * 3))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        main(["report", "h.jsonl", "-r", "nope"])
    assert e.value.code == 2
    assert "--revision: no commit 'nope'" in capsys.readouterr().err


@pytest.mark.usefixtures("project")
def test_report_names_an_unwritable_output(tmp_path, monkeypatch, capsys):
    write_jsonl(tmp_path / "h.jsonl", _history([100] * 3))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        main(["report", "h.jsonl", "-o", "missing/r.html"])
    assert e.value.code == 2
    out = Path("missing", "r.html")
    assert capsys.readouterr().err == f"mew: error: no such file or directory: {out}\n"


@pytest.mark.parametrize(
    ("archive", "page"),
    [("history.jsonl.gz", "history.html"), ("H.JSONL", "H.html"), ("dir/r.json", "r.html")],
)
def test_the_page_is_named_after_the_archive(archive, page):
    assert _report.page_path(Path(archive)) == Path(page)


@pytest.mark.usefixtures("project")
def test_report_writes_only_an_html_file(tmp_path, monkeypatch, capsys):
    """So that -o can't overwrite the archive."""
    write_jsonl(tmp_path / "h.jsonl", _history([100] * 3))
    before = (tmp_path / "h.jsonl").read_bytes()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        main(["report", "h.jsonl", "-o", "./h.jsonl"])
    assert e.value.code == 2
    assert capsys.readouterr().err == "mew: error: h.jsonl: not an .html file\n"
    assert (tmp_path / "h.jsonl").read_bytes() == before
    assert main(["report", "h.jsonl", "-o", "R.HTML"]) == 0


@pytest.mark.usefixtures("_isolated_git")
@pytest.mark.usefixtures("project")
def test_report_rejects_a_revision_outside_a_repository(tmp_path, monkeypatch, capsys):
    write_jsonl(tmp_path / "h.jsonl", _history([100]))
    monkeypatch.chdir(tmp_path)
    assert main(["report", "h.jsonl"]) == 0
    assert "1 run on 1 machine" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        main(["report", "h.jsonl", "-r", "HEAD"])
    assert e.value.code == 2
    assert capsys.readouterr().err == "mew: error: --revision: not in a git repository\n"


@pytest.mark.parametrize(
    ("context", "label"),
    [
        ({"cpu_model": "Apple M2", "arch": "arm64", "num_cpus": 8}, "Apple M2 · 8 CPUs · Python"),
        # Linux on Arm names no CPU, so the architecture keeps it apart from other machines.
        ({"cpu_model": None, "arch": "aarch64", "num_cpus": 4}, "aarch64 CPU · 4 CPUs · Python"),
        ({"num_cpus": 4}, "unknown CPU · 4 CPUs · Python"),
        # CI runners of different OSes share CPU models.
        ({"os": "win32", "cpu_model": "EPYC", "num_cpus": 4}, "Windows · EPYC · 4 CPUs · Python"),
        ({"os": "freebsd14", "cpu_model": "EPYC"}, "freebsd14 · EPYC · Python"),
    ],
)
def test_machine_label(context, label):
    """A machine goes by its OS and CPU, or its architecture where the OS names no CPU."""
    assert _report.machine_label(context) == label


def test_report_v1_archive(v1_archive, project, monkeypatch):
    monkeypatch.chdir(project)
    page = project / "history.html"
    assert main(["report", str(v1_archive), "-o", str(page)]) == 0
    (machine,) = _page_data(page.read_text(encoding="utf-8"))["machines"]
    assert set(machine["bench"]) == {"decode[n=8]"}
    metrics = machine["bench"]["decode[n=8]"]
    assert metrics["real_time"]["m"] == [1_000_000, 1_500_000]
    assert metrics["memory.allocations_per_iteration"]["m"] == [2, 2]
