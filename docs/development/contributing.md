# Contributing

All contributions are welcome.

## Suggested workflow

1. Fork and clone the `nicholasjng/mew` repository on GitHub.
2. Run `uv sync --all-extras --all-groups` to set up the editable install with all dev deps.
3. Make your changes, add tests under `tests/` if necessary.
4. Run `uv run pytest tests/ -q` and `uvx prek run --all-files` before pushing.
5. Open a pull request.

## Style

- **Code**: `ruff` for lint + format, `ty` for type-checking.
- **Docstrings**: NumPy style.
- **Comments**: Add one only when the _why_ is non-obvious.

## Tests, lint, type-check

```console
$ uv run pytest tests/ -q
$ uvx prek run --all-files
```

These steps run in CI (`.github/workflows/ci.yml`) on Python 3.11–3.15 on Linux, and on 3.11 and 3.15 on macOS and Windows.
The ASAN and UBSAN [sanitizer builds](building.md#sanitizer-builds) run in `.github/workflows/asan.yml` and `ubsan.yml` when native code or its build changes, and weekly.
The TSAN build in `tsan.yml` runs weekly.

When adding a public API, please add a test covering the happy path and one for any documented error cases.
The `test` dependency group contains the core test dependencies.
On GIL builds, add `--group duckdb` to enable the SQL archive integration tests.
Free-threaded and TSAN environments should omit that group, since duckDB does not yet ship free-threaded wheels.

To see which lines of the Python package the tests leave out, run them under coverage:

```console
$ uv run coverage run -m pytest tests/ -q
$ uv run coverage report
```

`uv run coverage html` writes a browsable report to `htmlcov/`.
Coverage measures the Python package only, not the C++ bindings.

## Changelog

% TODO: how to add an entry under the unreleased section, written for users.

## Docs

If your change touches public API or CLI surface, update the corresponding guide under `docs/guide/` or page under `docs/reference/`.
Keep one sentence per source line in documentation prose, including list items.

Build the docs locally with:

```console
$ uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

The docs CI job mirrors readthedocs' `fail_on_warning: true`.
Broken cross references and unresolved intersphinx links will fail the build.

## Reporting bugs

Please open a GitHub issue, ideally with:

- `mew --version` output (includes the bundled Google Benchmark commit).
- Minimal reproduction: a `bench_*.py` and the exact `mew run` invocation.
- What you expected vs. what actually happened.
