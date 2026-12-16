"""The abstract classes of memory and profiler managers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from mew.typing import MemoryMetrics, ProfilerSummary


class MemoryManager(ABC):
    """Measures the memory a benchmark body allocates.

    :func:`mew.run` calls :meth:`start` and :meth:`stop`, which a subclass must
    define, around the timing loop of an extra, untimed pass per benchmark and
    repetition. The figures go into the row's ``memory`` block.
    """

    @abstractmethod
    def start(self) -> None:
        """Start measuring, at the first step of the memory pass's timing loop."""

    @abstractmethod
    def stop(self) -> MemoryMetrics | None:
        """Stop measuring, after the pass's last loop step.

        Returns
        -------
        MemoryMetrics or None
            The figures, or ``None`` when nothing was measured, which leaves the
            row's ``memory`` block ``None``.
        """

    def write_outputs(self, directory: Path) -> None:
        """Write the manager's files, such as an HTML report, to ``directory``.

        ``mew run --profile-dir`` calls it once the run is over. Writes nothing
        unless overridden.

        Parameters
        ----------
        directory : Path
            Where to write. It may not exist yet.
        """
        return


class ProfilerManager(ABC):
    """Profiles a benchmark body.

    :func:`mew.run` calls :meth:`after_setup_start` and :meth:`before_teardown_stop`,
    which a subclass must define, around the timing loop of an extra, untimed pass
    per benchmark and repetition. The other hooks do nothing unless overridden.
    """

    @abstractmethod
    def after_setup_start(self) -> None:
        """Start profiling, at the first step of the profiling pass's timing loop."""

    @abstractmethod
    def before_teardown_stop(self) -> None:
        """Stop profiling, after the pass's last loop step."""

    def get_result(self) -> ProfilerSummary | None:
        """Summarize the pass that just ended.

        Returns
        -------
        ProfilerSummary or None
            The row's ``cpu_profile`` block, which ``None`` leaves ``None``.
            ``None`` unless overridden.
        """
        return None

    def pause(self) -> None:
        """Suspend profiling when the body enters a ``state.pause()`` scope.

        Does nothing unless overridden, so the paused region is profiled. Calls come
        from the profiling thread only, and each is followed by a :meth:`resume`
        before :meth:`before_teardown_stop`.
        """
        return

    def resume(self) -> None:
        """Resume profiling when the ``state.pause()`` scope exits.

        Does nothing unless overridden.
        """
        return

    def write_outputs(self, directory: Path) -> None:
        """Write the manager's files, such as an HTML report, to ``directory``.

        ``mew run --profile-dir`` calls it once the run is over. Writes nothing
        unless overridden.

        Parameters
        ----------
        directory : Path
            Where to write. It may not exist yet.
        """
        return
