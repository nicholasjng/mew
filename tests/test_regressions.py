"""Tests for `mew.regressions`."""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest
from _helpers import Console, row as _row, write_pair as _write_pair

from mew.compare import _regression_panel, compare
from mew.config import load
from mew.regressions import (
    AllowRule,
    BenchmarkVerdict,
    CounterRule,
    RegressionConfig,
    Verdict,
    _counter_direction,
)

_NOISY = AllowRule(pattern="b*", reason="noisy", threshold=20.0)
_TIGHT = AllowRule(pattern="b*", reason="hot path", threshold=2.0)
_EXEMPT = AllowRule(pattern="b*", reason="flaky", threshold=math.inf)


@pytest.mark.parametrize(
    ("rule", "delta_pct", "higher_is_better", "verdict"),
    [
        # Without a rule, the 5% default gates on strict `>`.
        (None, 5.0, False, Verdict.OK),
        (None, 5.001, False, Verdict.REGRESSED),
        # A rule raises the bar to 20%.
        # A delta within it only warns, but one past it fails, so the allowance has a limit.
        (_NOISY, 5.0, False, Verdict.OK),
        (_NOISY, 20.0, False, Verdict.ALLOWED_OVER),
        (_NOISY, 20.001, False, Verdict.REGRESSED),
        # A rule may tighten below the default.
        (_TIGHT, 3.0, False, Verdict.REGRESSED),
        # An infinite threshold exempts the benchmark however far it moved, and still lists it.
        (_EXEMPT, 50.0, False, Verdict.ALLOWED_OVER),
        (_EXEMPT, 1.0, False, Verdict.OK),
        # Higher-is-better metrics invert the direction.
        (None, -10.0, True, Verdict.REGRESSED),
        (None, 10.0, True, Verdict.OK),
    ],
)
def test_evaluate_verdicts(rule, delta_pct, higher_is_better, verdict) -> None:
    """`evaluate` applies the default threshold, a matching rule, and higher-is-better metrics."""
    cfg = RegressionConfig(default_threshold=5.0, rules=(rule,) if rule else ())
    v = cfg.evaluate("bench_x", delta_pct, higher_is_better=higher_is_better)
    assert v.verdict is verdict
    assert v.rule is rule


def test_first_matching_rule_wins() -> None:
    """When several allow rules match a benchmark, the first one decides the verdict."""
    a = AllowRule(pattern="bench_*", reason="catch-all", threshold=1.0)
    b = AllowRule(pattern="bench_x", reason="more specific", threshold=99.0)
    cfg = RegressionConfig(default_threshold=5.0, rules=(a, b))
    v = cfg.evaluate("bench_x", 50.0)
    assert v.verdict is Verdict.REGRESSED
    assert v.rule is a


def test_load_regressions_from_pyproject(tmp_path: Path) -> None:
    """`[tool.mew.regressions]` in `pyproject.toml` loads the default threshold and allow rules."""
    py = tmp_path / "pyproject.toml"
    py.write_text(
        """
[tool.mew.regressions]
default-threshold = 7.5

[[tool.mew.regressions.allow]]
pattern = "bench_io_*"
threshold = inf
reason = "depends on disk cache"

[[tool.mew.regressions.allow]]
pattern = "bench_cpu_*"
threshold = 25.0
reason = "noisy on shared runners"
"""
    )
    assert load(tmp_path).regressions == RegressionConfig(
        default_threshold=7.5,
        rules=(
            AllowRule(pattern="bench_io_*", reason="depends on disk cache", threshold=math.inf),
            AllowRule(pattern="bench_cpu_*", reason="noisy on shared runners", threshold=25.0),
        ),
    )


def test_allow_rule_brackets_match_literally() -> None:
    """Square brackets in an allow rule's pattern match literally, not as a character class."""
    rule = AllowRule(pattern="*[algo=bubble]", reason="slow on purpose", threshold=math.inf)
    assert rule.matches("bench.py::sort[algo=bubble]")
    assert not rule.matches("bench.py::sort[algo=merge]")
    # As a character class, `[algo=bubble]` would have matched a single letter.
    assert not rule.matches("bench.py::sorta")


_ALLOW = '[[tool.mew.regressions.allow]]\npattern = "b*"\n'


@pytest.mark.parametrize(
    ("body", "match"),
    [
        (_ALLOW + "threshold = inf", "missing 'reason'"),
        # A rule's threshold is required, a number, and not negative or NaN.
        (_ALLOW + 'reason = "r"', "missing 'threshold'"),
        (_ALLOW + 'reason = "r"\nthreshold = "10"', "a non-negative number or inf"),
        (_ALLOW + 'reason = "r"\nthreshold = -1.0', "a non-negative number or inf"),
        (_ALLOW + 'reason = "r"\nthreshold = nan', "a non-negative number or inf"),
        ('[tool.mew.regressions]\nallow = "b*"', "allow must be an array of tables"),
        # The table and its rules both reject typos (test_config covers the rest).
        (
            "[tool.mew.regressions]\ndefault-treshold = 7.5",
            "in [tool.mew.regressions]\nhint: did you mean 'default-threshold'?",
        ),
        (
            _ALLOW + 'reason = "r"\ntreshold = 10.0',
            (
                "unknown key 'treshold' in [[tool.mew.regressions.allow]]\n"
                "hint: did you mean 'threshold'?"
            ),
        ),
    ],
)
def test_load_rejects_invalid_regressions_config(tmp_path: Path, body: str, match: str) -> None:
    """An invalid regressions config raises a `ValueError` prefixed with the config file path."""
    # Every row names its error, as a TOML syntax error is a ValueError too.
    source = tmp_path / "pyproject.toml"
    source.write_text(body + "\n")
    with pytest.raises(ValueError, match=re.escape(match)) as exc:
        load(tmp_path)
    assert str(exc.value).startswith(f"{source.resolve()}: ")


@pytest.mark.parametrize("threshold", [-1, float("nan"), True, math.inf])
def test_regression_config_rejects_invalid_default_threshold(threshold) -> None:
    """`RegressionConfig` rejects a negative, NaN, boolean or infinite `default_threshold`:
    exempting everything is no gate."""
    with pytest.raises(ValueError, match="default_threshold"):
        RegressionConfig(default_threshold=threshold)


def test_regression_panel_exit_codes() -> None:
    """The regression panel is empty when all pass, exits 3 on a regression, lists allowed rows."""
    rule = AllowRule(pattern="x", reason="r", threshold=99.0)
    text, code = _regression_panel(
        [BenchmarkVerdict("x", 1.0, Verdict.OK, None)], default_threshold=5.0
    )
    assert text == ""
    assert code == 0
    text, code = _regression_panel(
        [BenchmarkVerdict("x", 10.0, Verdict.REGRESSED, None)], default_threshold=5.0
    )
    assert "❌" in text
    assert code == 3
    text, code = _regression_panel(
        [BenchmarkVerdict("x", 30.0, Verdict.ALLOWED_OVER, rule)], default_threshold=5.0
    )
    assert "⚠️" in text
    assert code == 0
    assert "(allowlisted: 99.0% threshold, r)" in text
    # An exempt benchmark still shows, so the allowlist stays visible.
    text, code = _regression_panel(
        [BenchmarkVerdict("x", 50.0, Verdict.ALLOWED_OVER, _EXEMPT)], default_threshold=5.0
    )
    assert "(allowlisted: no threshold, flaky)" in text
    assert text.endswith("0 regressions, 1 over-but-allowed.")
    assert code == 0


def test_compare_config_allow_rule_passes_the_gate(tmp_path: Path) -> None:
    """An allow rule from `pyproject.toml` lets a delta over the default threshold pass the gate."""
    # +20% is over the default 5% but within the rule's 50%.
    other, base = _write_pair(tmp_path, other=[_row("b", 120.0)], base=[_row("b", 100.0)])
    (tmp_path / "pyproject.toml").write_text(
        '[[tool.mew.regressions.allow]]\npattern = "b"\nthreshold = 50.0\nreason = "noisy"\n'
    )
    cfg = load(tmp_path).regressions
    assert compare([base, other], regressions=cfg, terminal=Console(width=200)) == 0


_COUNTER_RULES = [
    CounterRule("l1_misses", True),
    CounterRule("*_misses", False),
    CounterRule("*_hits", True),
]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("l1_misses", True),  # a specific rule ahead of its family's
        ("tlb_misses", False),
        ("cache_hits", True),
        ("items_per_second", True),  # a throughput, without a rule
        ("input_size", None),  # no rule, so no direction
    ],
)
def test_counter_rules_apply_in_order(name: str, expected: bool | None) -> None:
    """The first matching rule gives a counter its direction."""
    assert _counter_direction(_COUNTER_RULES, name) is expected


def test_regression_panel_names_the_stricter_rule_a_regression_failed() -> None:
    """A row over a stricter rule's threshold, though under the heading's, shows that rule."""
    verdict = RegressionConfig(rules=(_TIGHT,)).evaluate("bench", 3.0)
    assert verdict.verdict is Verdict.REGRESSED
    text, code = _regression_panel([verdict], default_threshold=5.0)
    assert "❌ bench   +3.00%   (rule: 2.0% threshold, hot path)" in text
    assert code == 3


@pytest.mark.parametrize(
    ("head", "rules", "code"),
    [
        ([_row("b", 0.0, skip={"reason": "error", "message": "boom"})], (), 3),
        # A threshold tolerates a delta but not a failure, which only an exemption covers.
        (
            [_row("b", 0.0, skip={"reason": "error", "message": "boom"})],
            (AllowRule(pattern="b", reason="noisy", threshold=50.0),),
            3,
        ),
        (
            [_row("b", 0.0, skip={"reason": "error", "message": "boom"})],
            (AllowRule(pattern="b", reason="flaky", threshold=math.inf),),
            0,
        ),
        ([_row("b", 0.0, skip={"reason": "skipped", "message": "no GPU"})], (), 0),
        ([], (), 0),
    ],
    ids=["failed", "failed-with-threshold", "failed-but-exempt", "skipped", "missing"],
)
def test_gate_fails_on_a_newly_failed_benchmark(tmp_path: Path, capsys, head, rules, code) -> None:
    """A benchmark the baseline measured and that failed since fails the gate, unless a rule
    exempts it. One skipped on purpose or missing only warns."""
    ok = _row("a", 100.0)
    other, base = _write_pair(tmp_path, other=[ok, *head], base=[ok, _row("b", 100.0)])
    config = RegressionConfig(rules=rules)
    assert compare([base, other], regressions=config, terminal=Console()) == code
    err = capsys.readouterr().err
    assert ("❌ b   failed" in err) is (code == 3)
    assert ("0 regressions, 0 over-but-allowed, 1 failed." in err) is (code == 3)
    assert compare([base, other], terminal=Console()) == 0  # no gate, no verdict


def test_gate_ignores_failures_the_baseline_shares_or_the_pattern_leaves_out(
    tmp_path: Path,
) -> None:
    """Only benchmarks that worked in the baseline, and that the pattern selects, can newly fail."""
    ok, failed = _row("a", 100.0), _row("b", 0.0, skip={"reason": "error", "message": "boom"})
    gate = RegressionConfig()
    other, base = _write_pair(tmp_path, other=[ok, failed], base=[ok, failed])
    assert compare([base, other], regressions=gate, terminal=Console()) == 0
    other, base = _write_pair(tmp_path, other=[ok, failed], base=[ok, _row("b", 100.0)])
    assert compare([base, other], pattern="a", regressions=gate, terminal=Console()) == 0


@pytest.mark.parametrize("extra", [[], [_row("other", 1.0)], [_row("b", 200.0)]])
@pytest.mark.parametrize("output", ["rich", "markdown"])
def test_gate_keeps_failures_without_a_shared_sample_or_with_a_success(
    tmp_path, capsys, extra, output
):
    failed = _row("b", 0.0, skip={"reason": "error", "message": "boom"})
    other, base = _write_pair(tmp_path, other=[failed, *extra], base=[_row("b", 100.0)])
    term = Console()
    assert compare([base, other], regressions=RegressionConfig(), terminal=term, format=output) == 3
    panel = term.export_text() if output == "markdown" else capsys.readouterr().err
    assert "0 regressions, 0 over-but-allowed, 1 failed." in panel
