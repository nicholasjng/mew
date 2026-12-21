"""Session identity: UUIDv7 generation, VCS and machine provenance, reporter persistence."""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
import sysconfig
import time
import uuid
from pathlib import Path

import pytest

import mew
from mew import _runner as runner
from mew._machine import _cpuinfo_model, vcs_context
from mew._reporter import JSONLReporter, JSONReporter
from mew._runner import _new_run_id
from mew.results import read_results, run_summaries


@pytest.fixture
def _isolated_vcs(_isolated_git, tmp_path_factory, monkeypatch):
    # Keep the config outside the work tree so jj never snapshots it.
    config = tmp_path_factory.mktemp("jj") / "config.toml"
    config.touch()
    monkeypatch.setenv("JJ_CONFIG", str(config))
    monkeypatch.setenv("JJ_USER", "t")
    monkeypatch.setenv("JJ_EMAIL", "t@t")


def test_new_run_id_is_a_uuid7_led_by_the_unix_ms(monkeypatch: pytest.MonkeyPatch):
    """The 48-bit millisecond timestamp leads, so ids sort by creation time."""
    monkeypatch.setattr(time, "time_ns", lambda: 1_750_000_000_123_456_789)
    monkeypatch.setattr(runner, "_last_run_id", 0)  # forget earlier tests' ids
    first, second = uuid.UUID(_new_run_id()), uuid.UUID(_new_run_id())
    assert (first.version, first.variant) == (7, uuid.RFC_4122)
    assert first.int >> 80 == 1_750_000_000_123
    # On the same clock reading, the second id still sorts after the first.
    assert second.version == 7
    assert str(first) < str(second)


def _commit_date(repo: Path) -> str:
    """HEAD's committer date as `vcs_context` writes it: UTC, to the second."""
    out = subprocess.run(
        timeout=15,
        args=["git", "log", "-1", "--format=%ct"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(out.stdout)))


def test_vcs_context_without_a_repository(tmp_path, monkeypatch):
    monkeypatch.setattr("mew._machine._command_output", lambda *args, **kwargs: None)
    assert vcs_context(cwd=tmp_path) is None


@pytest.mark.usefixtures("_isolated_git")
def test_vcs_context_in_a_git_repo(tmp_path: Path, monkeypatch):
    """Only tracked edits make a committed Git work tree dirty."""
    # An enclosing jj workspace can extend beyond the temporary Git repository.
    monkeypatch.setattr("mew._machine._jj", lambda cwd: None)

    def git(*args: str) -> str:
        proc = subprocess.run(
            timeout=15,
            args=["git", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        )
        return proc.stdout.strip()

    tracked = tmp_path / "tracked.txt"
    tracked.write_text("v1")
    git("init", "-q", "-b", "main")
    # Without a commit, HEAD names nothing to record.
    assert vcs_context(cwd=tmp_path) is None
    git("add", "tracked.txt")
    git("commit", "-q", "-m", "x")
    # Untracked files don't change what was benchmarked.
    # A results file or build artifact in the tree must not mark every run dirty.
    (tmp_path / "results.jsonl").write_text("{}")
    # The full commit ID, as an abbreviation can collide as history grows.
    head = git("rev-parse", "HEAD")
    expected = {
        "backend": "git",
        "commit": head,
        "commit_date": _commit_date(tmp_path),
        "branch": "main",
        "dirty": False,
    }
    assert vcs_context(cwd=tmp_path) == expected

    # A modified tracked file is.
    tracked.write_text("v2")
    info = vcs_context(cwd=tmp_path)
    assert info is not None and info["dirty"] is True

    # A detached HEAD is on no branch.
    git("checkout", "-q", "--detach")
    info = vcs_context(cwd=tmp_path)
    assert info is not None and "branch" not in info


@pytest.mark.usefixtures("_isolated_vcs")
def test_vcs_context_prefers_jj(tmp_path: Path):
    """In a colocated jj and git repo, `vcs_context` reports jj. Its commit is the one the
    working copy builds on, git's HEAD, since @'s own id changes with every snapshot; the
    change id is the parent's until @ has edits, then @'s, which survives rewrites."""
    if not shutil.which("jj"):
        pytest.skip("jj not available")

    def jj(*args: str) -> str:
        proc = subprocess.run(
            timeout=15, args=["jj", *args], cwd=tmp_path, capture_output=True, text=True, check=True
        )
        return proc.stdout.strip()

    # Colocated with one commit, git has a HEAD too, so only the order picks jj.
    jj("git", "init", "--colocate")
    jj("commit", "-m", "x")
    head = subprocess.run(
        timeout=15,
        args=["git", "rev-parse", "HEAD"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    parent_change = jj("log", "--no-graph", "-r", "@-", "-T", "change_id.short(12)")
    assert vcs_context(cwd=tmp_path) == {
        "backend": "jj",
        "change_id": parent_change,
        "commit": head,
        "commit_date": _commit_date(tmp_path),
        "dirty": False,
    }

    # Not yet snapshotted, so only a fresh snapshot shows the edit.
    (tmp_path / "f.txt").write_text("x")
    info = vcs_context(cwd=tmp_path)
    own_change = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(12)")
    assert info == {
        "backend": "jj",
        "change_id": own_change,
        "commit": head,
        "commit_date": _commit_date(tmp_path),
        "dirty": True,
    }


def test_machine_context_names_the_cpu_or_none():
    """The OS may withhold the CPU name on any platform."""
    context = mew.machine_context()
    assert (context["os"], context["arch"]) == (sys.platform, platform.machine() or None)
    model = context["cpu_model"]
    if model is not None:
        assert model == model.strip() != ""


def test_machine_context_keeps_an_unknown_cpu(monkeypatch):
    monkeypatch.setattr("mew._machine._cpu_model", lambda: None)
    assert mew.machine_context()["cpu_model"] is None


def test_machine_context_tells_a_free_threaded_build_with_the_gil_enabled(
    monkeypatch: pytest.MonkeyPatch,
):
    """A free-threaded build stays identifiable when an extension enabled the GIL at runtime."""
    original_get_config_var = sysconfig.get_config_var

    def get_config_var(key: str) -> int | str | None:
        return 1 if key == "Py_GIL_DISABLED" else original_get_config_var(key)

    monkeypatch.setattr(sysconfig, "get_config_var", get_config_var)
    monkeypatch.setattr(sys, "_is_gil_enabled", lambda: True, raising=False)
    python = mew.machine_context()["python"]
    assert (python["free_threaded_build"], python["gil_enabled"]) == (True, True)


@pytest.mark.parametrize(
    ("lines", "model"),
    [
        (
            ["vendor_id\t: AuthenticAMD", "model name\t: AMD EPYC 7763 64-Core Processor"],
            "AMD EPYC 7763 64-Core Processor",
        ),
        # Arm64 kernels list implementer and part numbers instead.
        (["BogoMIPS\t: 50.00", "CPU implementer\t: 0x41", "CPU part\t: 0xd0c"], None),
    ],
)
def test_cpuinfo_model(lines: list[str], model: str | None):
    """`_cpuinfo_model` takes the `model name` from /proc/cpuinfo lines, else `None`."""
    assert _cpuinfo_model(line + "\n" for line in lines) == model


@pytest.mark.parametrize(
    ("reporter", "suffix"), [(JSONReporter, ".json"), (JSONLReporter, ".jsonl")]
)
def test_run_stamps_its_identity_on_every_row(tmp_path: Path, reporter, suffix: str):
    """JSON and JSONL rows alike carry the run's `run` and `context` blocks."""

    @mew.benchmark
    def bench_s(state):
        for _ in state:
            pass

    out = tmp_path / f"out{suffix}"
    rep = reporter(output=out)
    mew.run(
        min_time="1x", repetitions=2, reporter=rep, run_name="before", context={"build": "asan"}
    )
    # read_results rejects anything but rows, such as a JSONL context line.
    first, second = read_results(out)
    run = first["run"]
    assert uuid.UUID(run["id"]).version == 7
    assert run["name"] == "before"
    assert run["date"].endswith("Z")
    # The host name often names a person, so mew doesn't record it.
    assert "host" not in run and "host" not in first["context"]
    assert first["context"]["build"] == "asan"
    assert (second["run"], second["context"]) == (run, first["context"])


@pytest.mark.parametrize("suffix", [".jsonl", ".jsonl.gz"])
def test_jsonl_append_keeps_both_runs(tmp_path: Path, suffix: str):
    """Two runs appending to one JSONL file, plain or gzipped, stay two distinct runs."""

    # The gzip sink appends too, instead of starting the archive over.
    @mew.benchmark
    def bench_s(state):
        for _ in state:
            pass

    out = tmp_path / f"acc{suffix}"
    mew.run(min_time="1x", reporter=JSONLReporter(output=out), run_name="before")
    mew.run(min_time="1x", reporter=JSONLReporter(output=out, append=True), run_name="after")

    runs = run_summaries(out)
    assert [r.name for r in runs] == ["after", "before"]  # newest first
    assert len({r.id for r in runs}) == 2


def test_git_dirty_state_is_unknown_when_status_fails(monkeypatch):
    """A failed `git status`, e.g. a timeout, leaves `dirty` out rather than recording clean.
    Clean and dirty trees are covered with a real repository above."""
    from mew import _machine as vcs

    def fake_run(cwd, program, *args):
        if program == "jj":
            return None
        return "abc123\nmain" if args[0] == "rev-parse" else None  # status failed

    monkeypatch.setattr(vcs, "_command_output", fake_run)
    assert vcs.vcs_context() == {"backend": "git", "commit": "abc123", "branch": "main"}
