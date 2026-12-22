"""Shared fixtures and session checks."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from mew._machine import _gil_enabled, _is_free_threaded_build
from mew._registry import REGISTRY


def _require_gil_disabled(when: str) -> None:
    if _is_free_threaded_build() and _gil_enabled():
        pytest.exit(
            f"Free-threaded Python has the GIL enabled ({when})",
            returncode=pytest.ExitCode.TESTS_FAILED,
        )


_attach_error = pytest.StashKey[str]()


def pytest_sessionstart(session: pytest.Session) -> None:
    _require_gil_disabled("before collection")
    if sys.version_info >= (3, 15):
        from mew.cpu import _unwinder

        # Attach before any Memray test, as on macOS Tachyon can't attach once Memray tracked the
        # process.
        # mew.cpu keeps this unwinder.
        try:
            _unwinder(os.getpid())
        except PermissionError as exc:
            session.config.stash[_attach_error] = str(exc)


@pytest.fixture
def live_tachyon(pytestconfig):
    if _attach_error in pytestconfig.stash:
        pytest.skip(pytestconfig.stash[_attach_error])


def pytest_collection_finish() -> None:
    _require_gil_disabled("after collection")


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item: pytest.Item):
    _require_gil_disabled(f"before {item.nodeid}")
    result = yield
    _require_gil_disabled(f"after {item.nodeid}")
    return result


@pytest.fixture(autouse=True)
def _clean_globals():
    REGISTRY.clear()
    yield
    REGISTRY.clear()


@pytest.fixture
def project(tmp_path):
    """Anchor discovery here even when --basetemp is inside another project."""
    (tmp_path / "pyproject.toml").touch()
    return tmp_path


@pytest.fixture
def _isolated_git(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Keep the developer's git config and an enclosing repo's GIT_* variables out."""
    if not shutil.which("git"):
        pytest.skip("git not available")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent.resolve()))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(var, raising=False)
    for var in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(var, "t")
    for var in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(var, "t@t")
    monkeypatch.delenv("DYLD_INSERT_LIBRARIES", raising=False)


@pytest.fixture
def v1_archive() -> Path:
    """Frozen output from mew 0.6.0 (41a02476), independent of today's writer."""
    return Path(__file__).parent / "data" / "mew-0.6.0.jsonl"
