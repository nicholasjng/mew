# Contributing

All contributions are welcome.
Open an issue first if you want to submit larger changes, otherwise, just open a pull request.

## Set up the project

Fork and clone `nicholasjng/mew`, then install the development environment:

```console
$ uv sync --all-extras --all-groups
```

See [building from source](building.md) for native builds, free-threaded Python, and sanitizers.

## Make and check a change

Add or update tests when behavior changes, then run the test suite and repository checks:

```console
$ uv run pytest tests/ -q
$ uvx prek run --all-files
```

CI runs these checks across supported Python versions and operating systems.
When adding a public API, cover its normal use and documented errors.

Use Ruff for Python linting and formatting, `ty` for type checking, NumPy style for docstrings, and comments only when they explain a non-obvious reason.

## Documentation

Update the relevant guide or reference page when changing public Python or CLI behavior.
Use NumPy style for public API docstrings.
Keep prose to one sentence per source line.
Avoid mid-sentence colons and semicolons unless the syntax requires them.
A colon can introduce a code example.

Build the docs with warnings treated as errors:

```console
$ uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

## Report a bug

Open a GitHub issue with the output of `mew --version`, a minimal benchmark file, the exact command, and the expected and observed behavior.
