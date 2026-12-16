"""Regression gating: classify benchmark deltas against thresholds.

A *regression* is a benchmark whose delta against the baseline exceeds a threshold
in the worse direction (larger for times and memory, either way for a
counter with a direction). Per-benchmark allowlist rules replace a benchmark's threshold,
with ``inf`` to exempt it, matched against the full name with ``*`` and ``?``
wildcards.
Counter rules say which direction is an improvement for a counter.
"""

from __future__ import annotations

import fnmatch
import math
from dataclasses import dataclass
from enum import Enum

from mew._options import is_number

__all__ = [
    "AllowRule",
    "BenchmarkVerdict",
    "CounterConfig",
    "CounterRule",
    "RegressionConfig",
    "Verdict",
]


class Verdict(Enum):
    """A regression gate's classification of one benchmark's delta."""

    OK = "ok"
    """Within the active threshold; does not contribute to gate failure."""

    REGRESSED = "regressed"
    """Slower than the active threshold (a rule-supplied one when a rule matches,
    the default otherwise). Fails the gate (exit code 3)."""

    ALLOWED_OVER = "allowed_over"
    """Over the default threshold but inside a rule-supplied one, ``inf`` included;
    listed with the rule's reason, so the allowlist stays visible."""

    CHANGED = "changed"
    """The benchmark's ``version`` differs from the baseline's, so its delta
    compares different code. Listed, but not gated."""

    FAILED = "failed"
    """The baseline measured the benchmark, but it raised or called
    ``state.skip_with_error()`` in the file under test. Fails the gate (exit code 3)."""


def _matches(name: str, pattern: str) -> bool:
    """Case-sensitive ``fnmatch``, with brackets matched literally, as in a case's ``[label]``."""
    return fnmatch.fnmatchcase(name, pattern.replace("[", "[[]"))


def _check_threshold(value: object, field: str, *, infinite: bool = False) -> None:
    """Raise unless ``value`` is a non-negative, non-``bool`` number, finite unless ``infinite``."""
    if (
        not is_number(value)
        or math.isnan(value)
        or (math.isinf(value) and not infinite)
        or value < 0
    ):
        kind = "a non-negative number or inf" if infinite else "a finite, non-negative number"
        raise ValueError(f"{field} must be {kind}")


@dataclass(frozen=True, slots=True)
class AllowRule:
    """An allowlist rule that replaces matching benchmarks' threshold.

    Rules are read from ``[[tool.mew.regressions.allow]]`` entries.

    Attributes
    ----------
    pattern : str
        Pattern matched case-sensitively against the full benchmark name: ``*``
        and ``?`` are wildcards, and brackets match literally, so
        ``"*[algo=bubble]"`` selects that case of every family.
    reason : str
        Why this benchmark is allowlisted. Required, so the file explains itself.
    threshold : float
        Percent threshold replacing the default for matching benchmarks:
        stricter or looser, or ``math.inf`` (``inf`` in TOML) to exempt them.
    """

    pattern: str
    reason: str
    threshold: float

    def __post_init__(self) -> None:
        _check_threshold(self.threshold, "threshold", infinite=True)

    def matches(self, name: str) -> bool:
        """Whether ``name`` falls under this rule's pattern.

        Parameters
        ----------
        name : str
            A full benchmark name.

        Returns
        -------
        bool
            Whether the pattern matches ``name``.
        """
        return _matches(name, self.pattern)


# Throughputs Google Benchmark sets from set_items_processed() and set_bytes_processed().
_THROUGHPUTS = frozenset({"items_per_second", "bytes_per_second"})


@dataclass(frozen=True, slots=True)
class CounterRule:
    """A ``[[tool.mew.counters]]`` rule: which direction is an improvement for matching counters.

    Attributes
    ----------
    pattern : str
        Pattern matched case-sensitively against a counter's name: ``*`` and
        ``?`` are wildcards, and brackets match literally, as in :class:`AllowRule`.
    higher_is_better : bool
        Whether a larger value is an improvement, such as for a transfer rate,
        or a smaller one, such as for a miss count. A counter no rule matches,
        such as an input size, has no direction and can't be gated on.
    """

    pattern: str
    higher_is_better: bool

    def __post_init__(self) -> None:
        if not isinstance(self.higher_is_better, bool):
            raise TypeError("higher-is-better must be a boolean")

    def matches(self, name: str) -> bool:
        """Whether the counter ``name`` falls under this rule's pattern.

        Parameters
        ----------
        name : str
            A counter's name.

        Returns
        -------
        bool
            Whether the pattern matches ``name``.
        """
        return _matches(name, self.pattern)


@dataclass(frozen=True, slots=True)
class CounterConfig:
    """Which direction is an improvement for which counter, for :func:`mew.compare.compare`.

    ``[[tool.mew.counters]]`` configures it, as :attr:`mew.config.Config.counters`.

    Attributes
    ----------
    rules : tuple[CounterRule, ...]
        Rules in file order. The first match wins.
    """

    rules: tuple[CounterRule, ...] = ()

    def direction(self, name: str) -> bool | None:
        """Whether a larger value of the counter ``name`` is an improvement.

        Parameters
        ----------
        name : str
            A counter's name, e.g. ``"items_per_second"``.

        Returns
        -------
        bool or None
            The first matching rule's ``higher_is_better``. Without a match,
            ``True`` for ``items_per_second`` and ``bytes_per_second``, else
            ``None``.
        """
        default = True if name in _THROUGHPUTS else None
        return next((r.higher_is_better for r in self.rules if r.matches(name)), default)


@dataclass(frozen=True, slots=True)
class BenchmarkVerdict:
    """One benchmark's gating outcome.

    Attributes
    ----------
    name : str
        The full benchmark name.
    delta_pct : float
        Signed percent change against the baseline, NaN for a failed benchmark.
    verdict : Verdict
        How the gate classified ``delta_pct``.
    rule : AllowRule or None
        The allowlist rule that matched ``name``, if any.
    """

    name: str
    delta_pct: float
    verdict: Verdict
    rule: AllowRule | None


@dataclass(frozen=True, slots=True)
class RegressionConfig:
    """A regression gate: a default threshold and ordered allowlist rules.

    ``[tool.mew.regressions]`` configures it, as :attr:`mew.config.Config.regressions`.

    Attributes
    ----------
    default_threshold : float, default 5.0
        Percent slowdown tolerated by benchmarks no rule matches.
    rules : tuple[AllowRule, ...]
        Allowlist rules in file order. The first match wins.
    """

    default_threshold: float = 5.0
    rules: tuple[AllowRule, ...] = ()

    def __post_init__(self) -> None:
        _check_threshold(self.default_threshold, "default_threshold")

    def find_rule(self, name: str) -> AllowRule | None:
        """Find the rule that applies to a benchmark.

        Parameters
        ----------
        name : str
            A full benchmark name.

        Returns
        -------
        AllowRule or None
            The first rule matching ``name``, or ``None`` if none do.
        """
        return next((r for r in self.rules if r.matches(name)), None)

    def evaluate(
        self, name: str, delta_pct: float, *, higher_is_better: bool = False
    ) -> BenchmarkVerdict:
        """Classify a benchmark's delta against this config.

        Parameters
        ----------
        name : str
            Full benchmark name (matched against ``rule.pattern``).
        delta_pct : float
            Signed percent change vs baseline. Positive means slower for
            ``real_time`` / ``cpu_time``. For a counter where up is better,
            pass ``higher_is_better=True``.
        higher_is_better : bool
            Invert the sign when computing the regression magnitude.

        Returns
        -------
        BenchmarkVerdict
            The verdict, with the matched rule attached (if any).
        """
        rule = self.find_rule(name)
        # Magnitude in the "worse" direction: slower for time metrics, a fall
        # (negative delta) for a counter where up is better.
        magnitude = -delta_pct if higher_is_better else delta_pct
        threshold = self.default_threshold if rule is None else rule.threshold
        if magnitude > threshold:
            return BenchmarkVerdict(name, delta_pct, Verdict.REGRESSED, rule)
        # Past the default but within the threshold: only a looser rule allows that.
        verdict = Verdict.ALLOWED_OVER if magnitude > self.default_threshold else Verdict.OK
        return BenchmarkVerdict(name, delta_pct, verdict, rule)
