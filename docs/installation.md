# Installation

mew is published as `mew-bench` on PyPI.
Install it in the environment that contains the code you want to measure:

```console
$ pip install mew-bench
```

For a `uv` project, add it as a development dependency and prefix commands with `uv run`:

```console
$ uv add --group dev mew-bench
```

The package imports as `mew` and provides the `mew` command. It requires Python 3.11 or later.

Wheels are available for macOS ARM, Linux ARM64 and x86, and Windows ARM64 and x86.

Other platforms need CMake 3.21 or later, and a C++20 compiler to build from source.

## Optional profilers

Install an extra to use the built-in profiler integrations:

| Extra | Enables |
| --- | --- |
| `cpu` | pyinstrument sampling on Python 3.11–3.14 |
| `memory` | Memray allocation tracking on Linux and macOS |

See [profiling](advanced/profiling.md) for usage and Python-version support.

## Verify the installation

```console
$ mew --version
```

The output includes the Google Benchmark revision used to build the extension. Include it when reporting a bug; see [Google Benchmark patches](development/building.md#google-benchmark-patches).

## Shell completion

Generate a completion script for Bash, Zsh, or Fish:

```console
$ mew completions fish > ~/.config/fish/completions/mew.fish
```

Completions cover commands, flags, paths, and fixed choices.
They do not import benchmarks, so benchmark names are not completed.

## Build from source

Installing from a source checkout or source distribution builds the C++ extension:

```console
$ pip install .
```

The build requires CMake 3.21 or later and a C++20 compiler, and fetches Google Benchmark from GitHub. See [building from source](development/building.md) for developer setup and offline builds.
