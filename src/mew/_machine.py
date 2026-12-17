"""Provenance for a run's context: the machine, the interpreter and source control.

:func:`machine_context` describes the CPU and interpreter, and
:func:`vcs_context` the working copy's commit, from jj or git. Every run
records both. For code under test in another checkout, a setup file's
``context()`` hook records that one's commit instead::

    import mew

    def context():
        return {"vcs": mew.vcs_context(path)}
"""

from __future__ import annotations

import os
import platform
import sys
import sysconfig
import time
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mew import _core
from mew._console import discard

__all__ = ["machine_context", "vcs_context"]


def _is_free_threaded_build() -> bool:
    """Return whether this interpreter was built with free-threading support.

    This stays true when a free-threaded build runs with the GIL enabled.
    Use :func:`_gil_enabled` to check the current runtime state.

    Returns
    -------
    bool
        Whether ``Py_GIL_DISABLED`` is set in the interpreter's build configuration.
    """
    return bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


def _gil_enabled() -> bool:
    """Return whether the GIL is enabled.

    ``True`` on a stock interpreter. ``False`` on a free-threaded build, unless
    something enabled the GIL at run time, such as importing an extension module
    that doesn't declare free-threading support.
    Use :func:`_is_free_threaded_build` to check the interpreter's build configuration.

    Returns
    -------
    bool
        Whether the GIL is enabled right now.
    """
    return getattr(sys, "_is_gil_enabled", lambda: True)()


@contextmanager
def _silence_native_stderr() -> Generator[None]:
    """Redirect OS-level fd 2 to /dev/null within the context.

    It silences native writes that bypass ``sys.stderr``, such as Google
    Benchmark's CPU probes. Never wrap the run itself: user output and GB
    run-time diagnostics must stay visible.
    """
    sys.stderr.flush()
    saved = os.dup(2)
    try:
        discard(2)
        yield
    finally:
        sys.stderr.flush()
        os.dup2(saved, 2)
        os.close(saved)


def _sysctl_string(name: bytes) -> str | None:
    import ctypes

    libc = ctypes.CDLL(None)
    size = ctypes.c_size_t()
    if libc.sysctlbyname(name, None, ctypes.byref(size), None, 0):
        return None
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctlbyname(name, buf, ctypes.byref(size), None, 0):
        return None
    return buf.value.decode() or None


def _cpuinfo_model(lines: Iterable[str]) -> str | None:
    """``model name`` from /proc/cpuinfo, which Arm64 kernels leave out."""
    for line in lines:
        key, _, value = line.partition(":")
        if key.strip() == "model name":
            return value.strip() or None
    return None


def _cpu_model() -> str | None:
    """The name the OS gives the CPU, or ``None`` where it gives none."""
    try:
        if sys.platform == "darwin":
            return _sysctl_string(b"machdep.cpu.brand_string")
        if sys.platform == "win32":
            import winreg

            path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip() or None
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            return _cpuinfo_model(f)
    except OSError:
        return None


def machine_context() -> dict[str, Any]:
    """Describe the machine and interpreter this process runs on.

    Returns
    -------
    dict[str, Any]
        The machine and interpreter, under the keys below.

        - ``os`` is the platform, as :data:`sys.platform` names it, such as
          ``"linux"``.
        - ``arch`` is the machine's architecture, as :func:`platform.machine`
          names it, such as ``"x86_64"`` or ``"arm64"``, or ``None`` where
          Python can't tell.
        - ``cpu_model`` is the name the OS gives the CPU, such as
          ``"Apple M2"``, or ``None`` where it gives none, as on Linux on Arm.
        - ``num_cpus`` is the number of CPUs.
        - ``cpu_scaling_enabled`` is ``True`` only when frequency scaling was
          detected.
        - ``python`` holds the interpreter's ``version``, ``implementation``,
          ``free_threaded_build`` and ``gil_enabled``.
    """
    with _silence_native_stderr():
        info = _core.cpu_info()
    return {
        "os": sys.platform,
        "arch": platform.machine() or None,
        "cpu_model": _cpu_model(),
        "num_cpus": info["num_cpus"],
        "cpu_scaling_enabled": info["cpu_scaling_enabled"],
        "python": {
            "version": platform.python_version(),
            "implementation": sys.implementation.name,
            "free_threaded_build": _is_free_threaded_build(),
            "gil_enabled": _gil_enabled(),
        },
    }


def _command_output(
    cwd: Path | None, *args: str, stdin: str | None = None, timeout: float = 5
) -> str | None:
    """Stripped stdout of the command ``args``, ``""`` if it prints nothing, None on failure."""
    import subprocess

    # A missing program raises FileNotFoundError, an OSError.
    # git and jj print UTF-8 whatever the locale, as on Windows.
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            input=stdin,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


# Commit dates are in UTC, like a run's date.
_DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_JJ_DATE = f'timestamp().utc().format("{_DATE_FORMAT}")'


def _jj(cwd: Path | None) -> dict[str, Any] | None:
    # One process for all fields.
    # jj snapshots the working copy first, so uncommitted edits show up as dirty.
    out = _command_output(
        cwd,
        "jj",
        "log",
        "--no-graph",
        "-r",
        "@",
        "-T",
        f'commit_id ++ " " ++ change_id.short(12) ++ " " ++ committer.{_JJ_DATE}'
        ' ++ " " ++ if(empty, "clean", "dirty") ++ "\\n"'
        ' ++ parents.map(|c| c.commit_id() ++ " " ++ c.change_id().short(12)'
        f' ++ " " ++ c.committer().{_JJ_DATE}).join("\\n")',
    )
    if not out:
        return None
    lines = out.splitlines()
    head = lines[0].split()
    if len(head) != 4 or any(len(p.split()) != 3 for p in lines[1:]):
        return None
    commit, change_id, date, state = head
    dirty = state == "dirty"
    parents = [p.split() for p in lines[1:]]
    # @'s commit ID changes with every snapshot, and `jj new` abandons an empty @.
    # Record the parent instead, like git's HEAD, with the parent's change if @ adds nothing.
    # A merge or a child of the root has no such parent, so @ stands for itself.
    if len(parents) == 1 and parents[0][0].strip("0"):  # the root commit is all zeros
        base, base_change, date = parents[0]
        commit, change_id = base, change_id if dirty else base_change
    return {
        "backend": "jj",
        "change_id": change_id,
        "commit": commit,
        "commit_date": date,
        "dirty": dirty,
    }


def _git(cwd: Path | None) -> dict[str, Any] | None:
    out = _command_output(cwd, "git", "rev-parse", "HEAD", "--abbrev-ref", "HEAD")
    if not out:
        return None
    commit, _, branch = out.partition("\n")
    info: dict[str, Any] = {"backend": "git", "commit": commit}
    date = _command_output(cwd, "git", "log", "-1", "--format=%ct", commit)
    if date and date.isdigit():
        info["commit_date"] = time.strftime(_DATE_FORMAT, time.gmtime(int(date)))
    # Untracked results or build artifacts don't change what was benchmarked.
    # A failed status, e.g. after a timeout, leaves the state unknown rather than clean.
    status = _command_output(cwd, "git", "status", "--porcelain", "--untracked-files=no")
    if status is not None:
        info["dirty"] = bool(status)
    # Detached HEAD reports the literal "HEAD", which names nothing.
    if branch and branch != "HEAD":
        info["branch"] = branch
    return info


def vcs_context(cwd: Path | None = None) -> dict[str, Any] | None:
    """Return source-control provenance for a working directory.

    Tries jj, then git. Returns ``None`` outside a work tree or when neither
    tool is installed. :func:`mew.run` records it for the current directory as
    ``context.vcs``.

    Parameters
    ----------
    cwd : Path, optional
        Directory to inspect. The default is the current directory.

    Returns
    -------
    dict[str, Any] or None
        The backend, commit and dirty state, or ``None``.
        ``commit`` is the last commit the working copy builds on, ``HEAD`` in
        git and ``@-`` in jj, and ``dirty`` says whether it has edits on top.
        ``commit_date`` is when that commit was committed, in UTC.
        jj also records the ``change_id``, which survives rewrites. It is the
        parent's for a clean working copy, else the working copy's own.
        ``dirty`` is left out when ``git status`` fails, such as when it times
        out.
    """
    return _jj(cwd) or _git(cwd) or None
