"""Register benchmarks: ``@benchmark``, ``@parametrize``, and :func:`grid` for its cases."""

from __future__ import annotations

import ast
import hashlib
import inspect
import itertools
import os
import textwrap
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from functools import lru_cache, wraps
from pathlib import Path
from types import FrameType
from typing import Any, Unpack, overload

from mew._core import State
from mew._options import normalize_options
from mew._registry import REGISTRY, Entry, project_root
from mew._results import encode_param
from mew.typing import BenchmarkFn, BenchmarkOptions


def _format_id_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool | int | float):
        return repr(value)
    return type(value).__name__


def _qualified_name(fn: BenchmarkFn, file: str | None) -> str:
    """Pytest-style nodeid: ``path/to/bench_foo.py::bench_name``.

    The path is relative to the file's project root, the nearest directory
    above it with a ``pyproject.toml``, else its repository root, so a
    benchmark keeps its name, which ``mew compare`` matches by, wherever mew
    runs from. Outside both, it is relative to the working directory. Falls
    back to module + qualname when the source file can't be resolved.
    """
    qualname = fn.__qualname__
    if not file:
        # `or`: code run with empty globals, as by exec(), has a `None` module.
        module = getattr(fn, "__module__", None) or "<unknown>"
        return f"{module}::{qualname}"
    return f"{_relative_file(file, os.getcwd())}::{qualname}"


@lru_cache(maxsize=256)
def _relative_file(file: str, cwd: str) -> str:
    """``file`` relative to its project root, else ``cwd``. Cached: a file's benchmarks
    share it, and finding the root stats every directory above the file."""
    path = Path(file).resolve()
    root = project_root(path.parent) or Path(cwd)
    try:
        # relpath, not relative_to: outside the root it gives `../x.py`, which
        # can't collide as a bare file name would. With `/` on every OS, so
        # results from any OS match in `mew compare`.
        return Path(os.path.relpath(path, root)).as_posix()
    except ValueError:  # on another drive than the root, on Windows
        return path.name


def _source_version(fn: BenchmarkFn) -> str | None:
    """``sha256:`` and a short hash of ``fn``'s code, ``None`` without its source.

    The hash is the first 12 hex digits of a SHA-256 of the function's syntax
    tree, so formatting, comments and its docstring don't change it, and
    neither do its decorators, whose cases rows hold as ``params``. Code it
    calls isn't covered.
    """
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    except (OSError, TypeError, SyntaxError):
        return None
    node = tree.body[0] if tree.body else None
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):  # e.g. a lambda
        return None
    node.decorator_list = []
    first = node.body[0]
    is_docstring = isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
    if is_docstring and isinstance(first.value.value, str):
        node.body = node.body[1:]
    return "sha256:" + hashlib.sha256(_canonical(node).encode()).hexdigest()[:12]


def _canonical(node: Any) -> str:
    """A syntax tree as text, the same on every Python version mew supports.

    Not ``ast.dump``, whose output differs between versions. Empty fields are
    left out, so ones a newer version adds, such as ``type_params``, don't count.
    """
    if isinstance(node, ast.AST):
        fields = ((k, getattr(node, k, None)) for k in node._fields)
        inner = ",".join(f"{k}={_canonical(v)}" for k, v in fields if v is not None and v != [])
        return f"{type(node).__name__}({inner})"
    if isinstance(node, list):
        return "[" + ",".join(map(_canonical, node)) + "]"
    return repr(node)


def _check_version(version: object) -> None:
    """Reject a ``version=`` that isn't a non-empty, single-line string."""
    if not isinstance(version, str):
        raise TypeError(f"version must be a string, got {version!r}")
    if not version.strip() or "\n" in version or "\r" in version:
        raise ValueError(f"version must be a non-empty single line, got {version!r}")


def _body_frame(frame: FrameType) -> tuple[FrameType, State | None]:
    """The benchmark body's frame and its ``State``, from a frame below the loop.

    Profilers start from the body's first loop step, so ``frame`` is a profiler
    hook's caller: the loop's frame, or a frame between, such as a subclass's
    ``start()`` that wraps its parent's. The loop is the nearest frame holding a
    ``State``, and may be in a helper the body calls. The body is the outermost
    frame holding the same ``State``, not counting mew's own family wrapper.
    Without a ``State`` on the stack, ``frame`` stands for the body.
    """
    loop: FrameType | None = frame
    while loop is not None and (state := _state_in(loop)) is None:
        loop = loop.f_back
    if loop is None:
        return frame, None
    body, caller = loop, loop.f_back
    while caller is not None and any(v is state for v in caller.f_locals.values()):
        code = caller.f_code
        if not (code.co_name == "trampoline" and code.co_filename == __file__):
            body = caller
        caller = caller.f_back
    return body, state


def _state_in(frame: FrameType) -> State | None:
    return next((v for v in frame.f_locals.values() if isinstance(v, State)), None)


def _check_addressable(text: str, what: str) -> None:
    """Reject names and labels that conflict with selector syntax."""
    if not text.strip():
        raise ValueError(f"{what} must not be empty")
    for bad, why in (
        ("\n", "mew list and mew run - are line-oriented"),
        ("\r", "mew list and mew run - are line-oriented"),
        ("::", "'::' separates a file from its benchmarks"),
        ("[", "'[...]' addresses family cases"),
        ("]", "'[...]' addresses family cases"),
    ):
        if bad in text:
            raise ValueError(f"{what} {text!r} must not contain {bad!r}\nhint: {why}")


def _normalize_tags(tags: Iterable[str] | str | None) -> frozenset[str]:
    if not tags:
        return frozenset()
    if isinstance(tags, str):
        return frozenset((tags,))
    return frozenset(tags)


def _register(
    target: BenchmarkFn,
    fn: BenchmarkFn,
    *,
    name: str | None,
    options: BenchmarkOptions,
    tags: frozenset[str],
    version: str | None,
    case_labels: list[str] | None = None,
    case_params: list[dict[str, Any]] | None = None,
) -> BenchmarkFn:
    """Add ``target`` to the registry as ``fn``, versioned by its source unless ``version``."""
    try:
        file = inspect.getsourcefile(target)
    except TypeError:
        file = None
    REGISTRY.add(
        Entry(
            name=name or _qualified_name(target, file),
            fn=fn,
            file=file,
            options=options,
            tags=tags,
            version=version if version is not None else _source_version(target),
            case_labels=case_labels,
            case_params=case_params,
        )
    )
    return target


@overload
def benchmark(fn: BenchmarkFn, /) -> BenchmarkFn: ...
@overload
def benchmark(
    *,
    name: str | None = None,
    tags: Iterable[str] | str | None = None,
    version: str | None = None,
    **options: Unpack[BenchmarkOptions],
) -> Callable[[BenchmarkFn], BenchmarkFn]: ...


def benchmark(
    fn: BenchmarkFn | None = None,
    /,
    *,
    name: str | None = None,
    tags: Iterable[str] | str | None = None,
    version: str | None = None,
    **options: Unpack[BenchmarkOptions],
) -> BenchmarkFn | Callable[[BenchmarkFn], BenchmarkFn]:
    """Register a function as a benchmark.

    Use :func:`parametrize` for a family of cases, with :func:`grid` for combinations.

    Parameters
    ----------
    fn : BenchmarkFn, optional
        The function, when used bare (``@benchmark``). Omitted when options are
        given (``@benchmark(min_time=...)``).
    name : str, optional
        Replaces the default name, ``path/to/file.py::qualname``. It can't
        contain ``::``, brackets or newlines, which mew's selectors use.
    tags : Iterable[str] or str, optional
        Tags to select the benchmark by, as :meth:`Registry.filter` does. A string
        is one tag.
    version : str, optional
        The rows' ``version``, which ``mew compare`` checks to tell a changed
        benchmark from a slower one. It compares versions only for equality,
        so any string will do. By default ``sha256:`` and a short hash of the
        function's code, without its formatting, comments, docstring and
        decorators. Set it to keep history across a refactor, or to mark a
        change in code the function calls, which the hash doesn't cover.
    **options
        Google Benchmark options, see :class:`~mew.typing.BenchmarkOptions`.

    Returns
    -------
    BenchmarkFn or Callable[[BenchmarkFn], BenchmarkFn]
        The function itself when used bare, otherwise a decorator.

    Raises
    ------
    TypeError
        If an option is unknown or has the wrong type, or ``version`` isn't a string.
    ValueError
        If an option is out of range or contradicts another, ``name``
        contains ``::``, brackets or a newline, ``version`` is empty or
        spans lines, or a benchmark of that name is
        already registered, as when another decorator registered the function.

    Examples
    --------
    >>> @mew.benchmark
    ... def bench_sort(state):
    ...     for _ in state:
    ...         sorted([3, 1, 2])
    """
    norm_options = normalize_options(options)
    if name is not None:
        _check_addressable(name, "benchmark name")
    if version is not None:
        _check_version(version)
    norm_tags = _normalize_tags(tags)

    def deco(target: BenchmarkFn) -> BenchmarkFn:
        return _register(
            target, target, name=name, options=norm_options, tags=norm_tags, version=version
        )

    if fn is not None:
        if not callable(fn):  # e.g. @mew.benchmark("name")
            raise TypeError(f"@benchmark takes its options as keywords, got {fn!r}")
        return deco(fn)
    return deco


def _register_family(
    target: BenchmarkFn,
    cases: list[dict[str, Any]],
    *,
    name: str | None,
    ids: Sequence[str] | None,
    options: BenchmarkOptions,
    tags: frozenset[str],
    version: str | None,
) -> BenchmarkFn:
    # `cases` holds fresh dicts from parametrize, only ever unpacked
    # by the trampoline.
    if ids is not None:
        # A string would split into one-character labels.
        if isinstance(ids, str) or not all(isinstance(i, str) for i in ids):
            raise TypeError(f"ids must be a sequence of strings, got {ids!r}")
        labels = list(ids)
    else:
        labels = ["-".join(f"{k}={_format_id_value(v)}" for k, v in kw.items()) for kw in cases]
    if len(labels) != len(cases):
        raise ValueError(f"ids has {len(labels)} entries but parameters has {len(cases)}")
    if not cases:
        raise ValueError("parametrize needs at least one case")
    if name is not None:
        _check_addressable(name, "benchmark name")

    # Labels are spliced into `name[label]`, so they share the name constraints.
    for label in labels:
        _check_addressable(label, "case label")
    if len(set(labels)) != len(labels):
        dupes = sorted(label for label, n in Counter(labels).items() if n > 1)
        # Ambiguous labels break `name[label]` addressing (-k filters, compare merging).
        raise ValueError(
            f"duplicate case labels: {', '.join(dupes)}\n"
            "hint: non-scalar values are labelled by their type name\n"
            "hint: pass ids= to tell them apart"
        )

    # The runner registers each case on its own, with its index bound as `case`.
    @wraps(target)
    def trampoline(state, case, _fn=target, _cases=cases, _labels=labels):
        # A default the body may override; the registered name carries the case.
        state.set_label(_labels[case])
        return _fn(state, **_cases[case])

    params = [{k: encode_param(v) for k, v in case.items()} for case in cases]
    return _register(
        target,
        trampoline,
        name=name,
        options=options,
        tags=tags,
        version=version,
        case_labels=labels,
        case_params=params,
    )


def parametrize(
    parameters: Iterable[dict[str, Any]],
    *,
    name: str | None = None,
    ids: Sequence[str] | None = None,
    tags: Iterable[str] | str | None = None,
    version: str | None = None,
    **options: Unpack[BenchmarkOptions],
) -> Callable[[BenchmarkFn], BenchmarkFn]:
    """Register a family of benchmark cases, one per parameter dict.

    Each case calls the function with its dict as keyword arguments, and is
    named after the family plus ``[label]``.

    Parameters
    ----------
    parameters : Iterable[dict[str, Any]]
        One dict of keyword arguments per case, read once, so a generator works.
        :func:`grid` makes the dicts for every combination of some values.
    name : str, optional
        Replaces the family's default name.
    ids : Sequence[str], optional
        One label per case, instead of labels made from the values
        (``n=10-algo=merge``).
    tags : Iterable[str] or str, optional
        Tags for every case.
    version : str, optional
        Every case's ``version``, as for :func:`benchmark`. The default hash
        leaves out the decorator, so adding a case doesn't change the others'.
    **options
        Google Benchmark options for every case, as for :func:`benchmark`.

    Returns
    -------
    Callable[[BenchmarkFn], BenchmarkFn]
        A decorator that registers the family and returns the function unchanged.

    Raises
    ------
    ValueError
        If there are no cases, ``ids`` doesn't have one label per case, two
        labels are equal, a name or label contains ``::``, brackets or a
        newline, ``version`` is empty or spans lines, an option is out of
        range or contradicts another, or a benchmark of that name is already
        registered.
    TypeError
        If an option is unknown or has the wrong type, or ``version`` isn't a string.

    Examples
    --------
    >>> @mew.parametrize([
    ...     {"n": 10, "algo": "merge"},
    ...     {"n": 100, "algo": "quick"},
    ... ], min_time=0.05, tags=("sort",))
    ... def bench_sort(state, n, algo):
    ...     data = list(range(n, 0, -1))
    ...     for _ in state:
    ...         sorted(data)
    """
    norm_options = normalize_options(options)
    norm_tags = _normalize_tags(tags)
    if version is not None:
        _check_version(version)
    cases = [dict(p) for p in parameters]  # snapshot, allow generators
    return lambda target: _register_family(
        target, cases, name=name, ids=ids, options=norm_options, tags=norm_tags, version=version
    )


def grid(**axes: Iterable[Any]) -> list[dict[str, Any]]:
    """Every combination of the axes' values, as cases for :func:`parametrize`.

    Cases follow :func:`itertools.product`: the last axis varies fastest. A grid
    is a plain list, so ``+`` joins grids and a comprehension filters one, for
    when only some combinations make sense.

    Parameters
    ----------
    **axes : Iterable
        Each parameter's values, by name. Generators are read once, here.

    Returns
    -------
    list[dict[str, Any]]
        One parameter dict per combination.

    Raises
    ------
    TypeError
        If no axis is given, or an axis is a string or not iterable. A string
        would split into its characters.

    Examples
    --------
    >>> @mew.parametrize(mew.grid(n=[10, 100], algo=["merge", "quick"]), tags="sort")
    ... def bench_sort(state, n, algo):
    ...     ...

    Linux on every version, the other platforms on the oldest and newest only:

    >>> cases = mew.grid(os=["linux"], py=["3.11", "3.13", "3.15"]) + mew.grid(
    ...     os=["macos", "windows"], py=["3.11", "3.15"]
    ... )
    """
    if not axes:
        raise TypeError("grid() needs at least one axis")
    for name, values in axes.items():
        if isinstance(values, str) or not isinstance(values, Iterable):
            raise TypeError(f"grid axis {name!r} must be an iterable, got {values!r}")
    return [dict(zip(axes, combo, strict=True)) for combo in itertools.product(*axes.values())]
