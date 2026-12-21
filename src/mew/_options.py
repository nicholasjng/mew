"""Validate and normalize benchmark and run options.

A wrong type raises :class:`TypeError`, a value out of range :class:`ValueError`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from math import isfinite
from typing import TYPE_CHECKING, Any, TypeGuard, cast

from mew._console import overflow, plural
from mew._machine import _gil_enabled
from mew.typing import BenchmarkOptions

if TYPE_CHECKING:
    from mew._registry import Entry

# Google Benchmark uses int64_t for iterations and int for repetitions and threads.
_MAX_ITERATIONS = 2**63 - 1
_MAX_COUNT = 2**31 - 1

_OPTION_KEYS = BenchmarkOptions.__required_keys__ | BenchmarkOptions.__optional_keys__


def is_number(value: object) -> TypeGuard[int | float]:
    """Whether ``value`` is an ``int`` or a ``float``, and not a ``bool``.

    A ``bool`` is an ``int`` to Python, but ``true`` in a TOML file or a ``True``
    argument is a mistake, not one second or one percent.
    """
    return isinstance(value, int | float) and not isinstance(value, bool)


def parse_seconds(text: str) -> float:
    """Seconds from a duration: ``"0.5"`` or ``"0.5s"``, ``"500ms"``, or ``"1m"``.

    Raises :class:`ValueError` for any other text. Callers check the range.
    """
    text = text.strip()
    if text.endswith("ms"):  # checked first, as "500ms" also ends in "s"
        return float(text[:-2]) / 1000
    if text.endswith("m"):
        return float(text[:-1]) * 60
    return float(text.removesuffix("s"))


def parse_timeout(value: object) -> float:
    """Return a positive wall-clock limit representable in signed nanoseconds."""
    if isinstance(value, str) or is_number(value):
        try:
            seconds = parse_seconds(str(value))
        except ValueError:
            pass
        else:
            if seconds >= 2**63 / 1e9:
                raise ValueError("duration out of range")
            if seconds > 0:
                return seconds
    raise ValueError(f"expected a positive duration, got {value!r}")


def parse_min_time(value: str | float) -> str:
    """Convert a minimum time to Google Benchmark's syntax, ``"0.5s"`` or ``"100x"``.

    The time is a duration that :func:`parse_seconds` reads, or a fixed iteration
    count like ``"100x"``.
    """
    if not (isinstance(value, str) or is_number(value)):
        raise TypeError(f"min_time: expected a duration or Nx iterations, got {value!r}")
    text = str(value).strip()
    # isdigit alone takes other scripts' digits, which Google Benchmark would read as 0 iterations.
    count = text[:-1]
    if text.endswith("x") and count.isascii() and count.isdigit():
        digits = count.lstrip("0")
        if len(digits) > len(str(_MAX_ITERATIONS)) or int(digits or "0") > _MAX_ITERATIONS:
            raise ValueError("min_time: iteration count out of range")
        if digits:
            return f"{digits}x"
    try:
        seconds = parse_seconds(text)
    except ValueError:
        seconds = float("nan")
    if not isfinite(seconds) or seconds <= 0:
        raise ValueError(f"min_time: expected a positive duration or Nx iterations, got {value!r}")
    return f"{seconds}s"


def parse_min_warmup_time(value: str | float) -> float:
    """Convert a warm-up time, a duration that :func:`parse_seconds` reads, to seconds."""
    if not (isinstance(value, str) or is_number(value)):
        raise TypeError(f"min_warmup_time: expected a duration, got {value!r}")
    try:
        seconds = parse_seconds(str(value))
    except ValueError:
        seconds = float("nan")
    if not isfinite(seconds) or seconds < 0:
        raise ValueError(f"min_warmup_time: expected a duration, got {value!r}")
    return seconds


def check_count(value: object, name: str) -> None:
    """Require a positive integer that fits the native count type."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer, got {value!r}")
    limit = _MAX_ITERATIONS if name == "iterations" else _MAX_COUNT
    if value > limit:
        raise ValueError(f"{name} must be <= {limit}")
    if value < 1:
        raise ValueError(f"{name} must be >= 1, got {value!r}")


def check_instance(value: object, cls: type, name: str) -> None:
    """Reject a value that isn't an instance of one of mew's classes, ``cls``."""
    if not isinstance(value, cls):
        raise TypeError(f"{name} must be a mew.{cls.__name__}, got {type(value).__name__}")


def check_run_name(name: object) -> None:
    """Reject a run name that isn't a non-empty string."""
    if not isinstance(name, str):
        raise TypeError(f"run_name must be a string, got {name!r}")
    if not name.strip():
        raise ValueError("run_name must not be empty")


def thread_counts(opts: BenchmarkOptions) -> tuple[int, ...]:
    """The thread counts a benchmark asked for, ``(1,)`` when unspecified."""
    v = opts.get("threads")
    if v is None:
        return (1,)
    return (v,) if isinstance(v, int) else tuple(v)


def is_threaded(opts: BenchmarkOptions) -> bool:
    """Whether ``opts`` asks Google Benchmark to spawn more than one worker thread."""
    return max(thread_counts(opts)) > 1


def threaded_on_gil(entries: Iterable[Entry]) -> list[Entry]:
    """The threaded benchmarks this build can't run.

    Threaded mode would deadlock on Google Benchmark's start barrier with the GIL.
    """
    return [e for e in entries if is_threaded(e.options)] if _gil_enabled() else []


def names_of(entries: list[Entry]) -> str:
    """The first three names of ``entries``, and how many more there are."""
    return ", ".join(e.name for e in entries[:3]) + overflow(len(entries), 3)


def check_strict(entries: Iterable[Entry]) -> None:
    """Raise :class:`RuntimeError` if this build can't run some of the threaded ``entries``."""
    if threaded := threaded_on_gil(entries):
        count = plural(len(threaded), "threaded benchmark")
        need = "needs" if len(threaded) == 1 else "need"
        raise RuntimeError(f"{count} {need} a free-threaded build: {names_of(threaded)}")


def _normalize_threads(value: Any) -> tuple[int, ...]:
    """Coerce ``threads`` (an int or an iterable of ints) to a tuple of distinct counts.

    Google Benchmark accumulates thread counts, so each count runs the benchmark
    once. Duplicates are dropped and the given order is kept.
    """
    if isinstance(value, bool) or not isinstance(value, int | Iterable):
        raise TypeError(f"threads must be an int or an iterable of ints, got {value!r}")
    counts = (value,) if isinstance(value, int) else tuple(dict.fromkeys(value))
    if not counts:
        raise ValueError("threads must name at least one thread count")
    for n in counts:
        check_count(n, "threads")
    return counts


def normalize_options(options: Mapping[str, Any]) -> BenchmarkOptions:
    """Validate benchmark options and normalize them.

    Unset (``None``) options are dropped, times become seconds, or
    ``iterations`` for a ``min_time`` of ``"Nx"``, and ``threads`` becomes a tuple.
    """
    extra = set(options) - _OPTION_KEYS
    if extra:
        raise TypeError(f"{plural(len(extra), 'unknown option')}: {', '.join(sorted(extra))}")
    opts = {k: v for k, v in options.items() if v is not None}
    # Fail at decoration time, as GB guards many of these only with asserts.
    # Release builds compile those out, so bad values would misbehave silently.
    for key in ("iterations", "repetitions"):
        if key in opts:
            check_count(opts[key], key)
    if "min_warmup_time" in opts:
        opts["min_warmup_time"] = parse_min_warmup_time(opts["min_warmup_time"])
    for key in ("use_real_time", "use_manual_time", "measure_process_cpu_time"):
        if key in opts and not isinstance(opts[key], bool):
            raise TypeError(f"{key} must be a bool, got {opts[key]!r}")
    if "threads" in opts:
        opts["threads"] = _normalize_threads(opts["threads"])

    fixed = "iterations"
    if "min_time" in opts:
        min_time = parse_min_time(opts["min_time"])
        if min_time.endswith("x"):
            # "Nx" fixes the iteration count, as it does for mew.run().
            fixed = f"min_time={opts.pop('min_time')!r}"
            if "iterations" in opts:
                raise ValueError(f"{fixed} cannot be combined with iterations")
            opts["iterations"] = int(min_time[:-1])
        else:
            opts["min_time"] = float(min_time[:-1])
    # GB checks these combinations only in debug builds.
    # Release builds silently drop the time budget, or use_real_time for manual time.
    if "iterations" in opts:
        for key in ("min_time", "min_warmup_time"):
            if key in opts:
                raise ValueError(f"{fixed} cannot be combined with {key}")
    if opts.get("use_real_time") and opts.get("use_manual_time"):
        raise ValueError("use_real_time cannot be combined with use_manual_time")
    return cast(BenchmarkOptions, opts)
